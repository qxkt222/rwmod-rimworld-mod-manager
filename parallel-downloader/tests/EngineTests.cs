using System.Text.Json;
using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class EngineTests
{
    private sealed class Harness : IDisposable
    {
        public TempDir Tmp { get; } = new();
        public MemoryStream EventStream { get; } = new();
        public List<string> Logs { get; } = new();
        public EventWriter Events { get; }
        public FakeContentSource Content { get; } = new();
        public Dictionary<string, ManifestIdResult> MetadataResults { get; } = new();

        public Harness()
        {
            Events = new EventWriter(EventStream);
        }

        public ParallelEngine NewEngine() =>
            new(Events, msg => Logs.Add(msg), new FakeMetadata(MetadataResults), Content);

        public TaskSpec Spec(string cacheName, params ModSpec[] mods) => new()
        {
            AppId = 294100,
            ConnectionsPerMod = 4,
            MaxTotalConnections = 8,
            MaxConcurrentMods = 2,
            CacheDir = Tmp.Combine(cacheName),
            Mods = mods.ToList(),
        };

        public List<JsonElement> EventsList() => TestData.ParseEvents(EventStream);

        public List<JsonElement> EventsFor(string workshopId) =>
            EventsList().Where(e => e.TryGetProperty("workshop_id", out var w) && w.GetString() == workshopId).ToList();

        public void Dispose() => Tmp.Dispose();
    }

    [Fact]
    public async Task SingleMod_DownloadsAssemblesWritesManifestAndEmitsEvents()
    {
        using var h = new Harness();
        var data1 = TestData.Pattern(1000, 1);
        var data2 = TestData.Pattern(300, 2);
        h.Content.AddMod("111", new FakeMod().AddFile("Data/One.txt", data1, chunkSize: 400).AddFile("Data/Sub/Two.txt", data2, chunkSize: 150));
        h.MetadataResults["111"] = ManifestIdResult.Success("777");

        var outDir = h.Tmp.Combine("out");
        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.True(r.Ok);
        Assert.Equal(1300, r.DownloadedBytes);
        Assert.Equal(0, r.ReusedBytes);
        Assert.Equal(0, r.Conflicts);
        Assert.Equal(data1, File.ReadAllBytes(Path.Combine(outDir, "Data", "One.txt")));
        Assert.Equal(data2, File.ReadAllBytes(Path.Combine(outDir, "Data", "Sub", "Two.txt")));

        var manifestPath = Path.Combine(outDir, ".rwmod-manifest.json");
        Assert.True(File.Exists(manifestPath));
        var manifest = ManifestStore.Read(manifestPath);
        Assert.Equal("111", manifest.WorkshopId);
        Assert.Equal("777", manifest.ManifestId);
        Assert.Equal(2, manifest.Files.Count);
        Assert.Equal(TestData.Sha1(data1), manifest.Files[0].Sha1);

        var events = h.EventsList();
        Assert.Equal("mod_start", events[0].GetProperty("event").GetString());
        Assert.Equal("777", events[0].GetProperty("manifest_id").GetString());
        Assert.Equal(2, events[0].GetProperty("files").GetInt32());
        Assert.Equal(1300, events[0].GetProperty("bytes").GetInt64());

        var progress = events.Where(e => e.GetProperty("event").GetString() == "progress").ToList();
        Assert.NotEmpty(progress);
        var lastProgress = progress[^1];
        Assert.Equal(1300, lastProgress.GetProperty("downloaded").GetInt64());
        Assert.Equal(1300, lastProgress.GetProperty("total").GetInt64());
        Assert.Equal(lastProgress.GetProperty("chunks_total").GetInt32(), lastProgress.GetProperty("chunks_done").GetInt32());
        Assert.Equal(5, lastProgress.GetProperty("chunks_total").GetInt32());

        var manifestEvent = events.Single(e => e.GetProperty("event").GetString() == "manifest");
        Assert.Equal("777", manifestEvent.GetProperty("manifest_id").GetString());
        Assert.Equal(2, manifestEvent.GetProperty("files").GetInt32());
        Assert.Equal(1300, manifestEvent.GetProperty("bytes").GetInt64());
        Assert.EndsWith("/.rwmod-manifest.json", manifestEvent.GetProperty("manifest_path").GetString());
        Assert.Equal(manifestPath, Path.GetFullPath(manifestEvent.GetProperty("manifest_path").GetString()!));
        // manifest event comes before mod_done
        Assert.Equal("mod_done", events[^1].GetProperty("event").GetString());
        Assert.Equal("manifest", events[^2].GetProperty("event").GetString());
        var done = events[^1];
        Assert.True(done.GetProperty("ok").GetBoolean());
        Assert.Equal(1300, done.GetProperty("downloaded_bytes").GetInt64());
        Assert.Equal(0, done.GetProperty("reused_bytes").GetInt64());
        Assert.Equal(0, done.GetProperty("conflicts").GetInt32());
    }

    [Fact]
    public async Task ZeroByteFile_WithSteamPlaceholderSha1_VerifiesAndIsInstalledEmpty()
    {
        using var h = new Harness();
        var data = TestData.Pattern(500, 3);
        var mod = new FakeMod()
            .AddFile("Data/One.txt", data, chunkSize: 250)
            .AddFile("Source/obj/Debug/a.csproj.Up2Date", Array.Empty<byte>());
        // Steam's depot manifest stores a placeholder hash for zero-byte files
        // instead of sha1(""), which used to fail file verification forever.
        mod.Files[^1].Sha1 = new string('0', 40);
        h.Content.AddMod("111", mod);
        h.MetadataResults["111"] = ManifestIdResult.Success("888");

        var outDir = h.Tmp.Combine("out");
        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.True(r.Ok);
        var emptyPath = Path.Combine(outDir, "Source", "obj", "Debug", "a.csproj.Up2Date");
        Assert.True(File.Exists(emptyPath));
        Assert.Equal(0, new FileInfo(emptyPath).Length);
        Assert.Equal(data, File.ReadAllBytes(Path.Combine(outDir, "Data", "One.txt")));

        var manifest = ManifestStore.Read(Path.Combine(outDir, ".rwmod-manifest.json"));
        var emptyEntry = Assert.Single(manifest.Files, f => f.Size == 0);
        Assert.Equal(Hashing.EmptyFileSha1, emptyEntry.Sha1);
        Assert.DoesNotContain(h.Logs, l => l.Contains("verification failed", StringComparison.Ordinal));
        Assert.DoesNotContain(h.EventsList(), e => e.GetProperty("event").GetString() == "mod_error");
    }

    [Fact]
    public async Task ResolvesBackslashManifestPathsUnderOutDir()
    {
        using var h = new Harness();
        var data = TestData.Pattern(64, 7);
        h.Content.AddMod("111", new FakeMod().AddFile(@"Data\Nested\file.bin", data, chunkSize: 32));
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        Assert.True(results[0].Ok);
        Assert.Equal(data, File.ReadAllBytes(Path.Combine(outDir, "Data", "Nested", "file.bin")));
        var manifest = ManifestStore.Read(Path.Combine(outDir, ".rwmod-manifest.json"));
        Assert.Equal("Data/Nested/file.bin", manifest.Files[0].Path);
    }

    [Fact]
    public async Task SecondRun_HitsChunkCache_CountsReusedBytes()
    {
        using var h = new Harness();
        var data1 = TestData.Pattern(500, 1);
        var data2 = TestData.Pattern(250, 2);
        h.Content.AddMod("111", new FakeMod().AddFile("a.bin", data1, 200).AddFile("b.bin", data2, 100));
        var meta = new FakeMetadata(new Dictionary<string, ManifestIdResult> { ["111"] = ManifestIdResult.Success("1") });
        var cacheDir = h.Tmp.Combine("cache");

        var engine1 = new ParallelEngine(new EventWriter(new MemoryStream()), _ => { }, meta, h.Content);
        var r1 = await engine1.RunAsync(new TaskSpec
        {
            CacheDir = cacheDir,
            Mods = new List<ModSpec> { new() { WorkshopId = "111", OutDir = h.Tmp.Combine("out1") } },
        });
        Assert.True(r1[0].Ok);
        Assert.Equal(750, r1[0].DownloadedBytes);
        Assert.Equal(0, r1[0].ReusedBytes);

        var engine2 = new ParallelEngine(new EventWriter(new MemoryStream()), _ => { }, meta, h.Content);
        var out2 = h.Tmp.Combine("out2");
        var r2 = await engine2.RunAsync(new TaskSpec
        {
            CacheDir = cacheDir,
            Mods = new List<ModSpec> { new() { WorkshopId = "111", OutDir = out2 } },
        });
        Assert.True(r2[0].Ok);
        Assert.Equal(0, r2[0].DownloadedBytes);
        Assert.Equal(750, r2[0].ReusedBytes);
        Assert.Equal(data1, File.ReadAllBytes(Path.Combine(out2, "a.bin")));
        Assert.Equal(data2, File.ReadAllBytes(Path.Combine(out2, "b.bin")));
    }

    [Fact]
    public async Task IncrementalReuse_CopiesUnchangedFileFromLocalDir()
    {
        using var h = new Harness();
        var same = TestData.Pattern(400, 3);
        var updated = TestData.Pattern(300, 4);
        var localDir = h.Tmp.Combine("local");
        Directory.CreateDirectory(Path.Combine(localDir, "Data"));
        File.WriteAllBytes(Path.Combine(localDir, "Data", "same.bin"), same);

        var prevDir = h.Tmp.Combine("prev");
        ManifestStore.WriteManifest(prevDir, new ModManifest
        {
            WorkshopId = "111",
            ManifestId = "100",
            Files = new List<ManifestFileEntry>
            {
                new() { Path = "Data/same.bin", Size = same.Length, Sha1 = TestData.Sha1(same), Chunks = new List<ChunkEntry>() },
                new() { Path = "Data/updated.bin", Size = 10, Sha1 = TestData.Sha1(TestData.Pattern(10, 9)), Chunks = new List<ChunkEntry>() },
            },
        });

        h.Content.AddMod("111", new FakeMod()
            .AddFile("Data/same.bin", same, 200)
            .AddFile("Data/updated.bin", updated, 150));
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec
        {
            WorkshopId = "111",
            OutDir = outDir,
            PrevManifest = Path.Combine(prevDir, ".rwmod-manifest.json"),
            LocalDir = localDir,
        }));

        var r = Assert.Single(results);
        Assert.True(r.Ok);
        Assert.Equal(updated.Length, r.DownloadedBytes);
        Assert.Equal(same.Length, r.ReusedBytes);
        Assert.Equal(0, r.Conflicts);
        Assert.Equal(same, File.ReadAllBytes(Path.Combine(outDir, "Data", "same.bin")));
        Assert.Equal(updated, File.ReadAllBytes(Path.Combine(outDir, "Data", "updated.bin")));
        // No conflict event because the local file is the pristine previous version.
        Assert.DoesNotContain(h.EventsList(), e => e.GetProperty("event").GetString() == "conflict");
    }

    [Fact]
    public async Task Conflicts_ModifiedAndAdded_EmittedOnceAndDownloadContinues()
    {
        using var h = new Harness();
        var newA = TestData.Pattern(220, 11);
        var newB = TestData.Pattern(130, 12);
        var editedA = TestData.Pattern(200, 99); // local edit, differs from new
        var extra = TestData.Pattern(50, 98);

        var localDir = h.Tmp.Combine("local");
        Directory.CreateDirectory(localDir);
        File.WriteAllBytes(Path.Combine(localDir, "a.bin"), editedA);
        File.WriteAllBytes(Path.Combine(localDir, "extra.bin"), extra);
        File.WriteAllText(Path.Combine(localDir, ".rwmod-local-note"), "ignored");
        var missingLocalFile = Path.Combine(localDir, "b.bin"); // absent locally -> missing, not a conflict

        h.Content.AddMod("111", new FakeMod().AddFile("a.bin", newA, 100).AddFile("b.bin", newB, 65));
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec
        {
            WorkshopId = "111",
            OutDir = outDir,
            LocalDir = localDir,
        }));

        var r = Assert.Single(results);
        Assert.True(r.Ok);
        Assert.Equal(2, r.Conflicts);
        Assert.Equal(newA.Length + newB.Length, r.DownloadedBytes);
        Assert.Equal(newA, File.ReadAllBytes(Path.Combine(outDir, "a.bin")));
        Assert.Equal(newB, File.ReadAllBytes(Path.Combine(outDir, "b.bin")));
        Assert.False(File.Exists(missingLocalFile));

        var conflictEvents = h.EventsList().Where(e => e.GetProperty("event").GetString() == "conflict").ToList();
        var conflictEvent = Assert.Single(conflictEvents);
        var files = conflictEvent.GetProperty("files");
        Assert.Equal(2, files.GetArrayLength());
        Assert.Equal("a.bin", files[0].GetProperty("path").GetString());
        Assert.Equal("modified", files[0].GetProperty("reason").GetString());
        Assert.Equal(TestData.Sha1(editedA), files[0].GetProperty("old_sha1").GetString());
        Assert.Equal(TestData.Sha1(newA), files[0].GetProperty("new_sha1").GetString());
        Assert.Equal("extra.bin", files[1].GetProperty("path").GetString());
        Assert.Equal("added", files[1].GetProperty("reason").GetString());
        Assert.Equal(TestData.Sha1(extra), files[1].GetProperty("old_sha1").GetString());
        Assert.Equal(JsonValueKind.Null, files[1].GetProperty("new_sha1").ValueKind);

        // conflict event is emitted after mod_start and before mod_done
        var all = h.EventsList();
        var conflictIdx = all.ToList().FindIndex(e => e.GetProperty("event").GetString() == "conflict");
        Assert.True(conflictIdx > 0);
        Assert.Equal("mod_start", all[0].GetProperty("event").GetString());
        Assert.Equal("mod_done", all[^1].GetProperty("event").GetString());
        Assert.Equal(2, all[^1].GetProperty("conflicts").GetInt32());
    }

    [Fact]
    public async Task Conflicts_WithPrevManifest_PristineOldLocalIsNotConflict()
    {
        using var h = new Harness();
        var old = TestData.Pattern(200, 21);
        var updated = TestData.Pattern(210, 22);
        var localDir = h.Tmp.Combine("local");
        Directory.CreateDirectory(localDir);
        File.WriteAllBytes(Path.Combine(localDir, "a.bin"), old);
        var prevDir = h.Tmp.Combine("prev");
        ManifestStore.WriteManifest(prevDir, new ModManifest
        {
            WorkshopId = "111",
            ManifestId = "1",
            Files = new List<ManifestFileEntry>
            {
                new() { Path = "a.bin", Size = old.Length, Sha1 = TestData.Sha1(old) },
            },
        });
        h.Content.AddMod("111", new FakeMod().AddFile("a.bin", updated, 100));
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec
        {
            WorkshopId = "111",
            OutDir = outDir,
            PrevManifest = Path.Combine(prevDir, ".rwmod-manifest.json"),
            LocalDir = localDir,
        }));

        Assert.True(results[0].Ok);
        Assert.Equal(0, results[0].Conflicts);
        Assert.Equal(updated.Length, results[0].DownloadedBytes);
        Assert.Equal(0, results[0].ReusedBytes);
        Assert.DoesNotContain(h.EventsList(), e => e.GetProperty("event").GetString() == "conflict");
        Assert.Equal(updated, File.ReadAllBytes(Path.Combine(outDir, "a.bin")));
    }

    [Fact]
    public async Task VerifyFailure_RedownloadsFileOnceAndSucceeds()
    {
        using var h = new Harness();
        var good = TestData.Pattern(100, 31);
        var fake = new FakeMod().AddFile("a.bin", good, 100);
        fake.OnDownload = (chunk, attempt, buffer, ct) =>
        {
            if (attempt == 1)
            {
                Array.Fill(buffer, (byte)0xEE, 0, good.Length);
                return Task.FromResult(good.Length); // corrupted bytes counted as a successful download
            }
            return Task.FromResult(0); // fall through to the real chunk data
        };
        h.Content.AddMod("111", fake);
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.True(r.Ok);
        Assert.Equal(good.Length * 2, r.DownloadedBytes);
        Assert.Equal(good, File.ReadAllBytes(Path.Combine(outDir, "a.bin")));
        Assert.Equal("mod_done", h.EventsList()[^1].GetProperty("event").GetString());
    }

    [Fact]
    public async Task VerifyFailure_Persistent_EmitsModErrorVerify()
    {
        using var h = new Harness();
        var good = TestData.Pattern(80, 32);
        var fake = new FakeMod().AddFile("a.bin", good, 80);
        fake.OnDownload = (chunk, attempt, buffer, ct) =>
        {
            Array.Fill(buffer, (byte)0xDD, 0, good.Length);
            return Task.FromResult(good.Length);
        };
        h.Content.AddMod("111", fake);
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.False(r.Ok);
        Assert.Equal("verify", r.Code);
        var errors = h.EventsList().Where(e => e.GetProperty("event").GetString() == "mod_error").ToList();
        var err = Assert.Single(errors);
        Assert.Equal("verify", err.GetProperty("code").GetString());
        Assert.DoesNotContain(h.EventsList(), e => e.GetProperty("event").GetString() == "mod_done");
        Assert.False(File.Exists(Path.Combine(outDir, ".rwmod-manifest.json")));
    }

    [Fact]
    public async Task ChunkDownload_RetriesThreeTimesThenSucceeds()
    {
        using var h = new Harness();
        var good = TestData.Pattern(120, 33);
        var fake = new FakeMod().AddFile("a.bin", good, 120);
        fake.OnDownload = (chunk, attempt, buffer, ct) =>
        {
            if (attempt <= 2) throw new IOException("flaky network");
            return Task.FromResult(0);
        };
        h.Content.AddMod("111", fake);
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.True(r.Ok);
        Assert.Equal(good.Length, r.DownloadedBytes);
        Assert.Equal(good, File.ReadAllBytes(Path.Combine(outDir, "a.bin")));
        Assert.Equal(3, fake.DownloadCount);
    }

    [Fact]
    public async Task ChunkDownload_FailsAfterThreeAttempts_EmitsModErrorNetwork()
    {
        using var h = new Harness();
        var good = TestData.Pattern(60, 34);
        var fake = new FakeMod().AddFile("a.bin", good, 60);
        fake.OnDownload = (chunk, attempt, buffer, ct) => throw new IOException("dead network");
        h.Content.AddMod("111", fake);
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.False(r.Ok);
        Assert.Equal("network", r.Code);
        Assert.Equal(3, fake.DownloadCount);
        var err = Assert.Single(h.EventsList(), e => e.GetProperty("event").GetString() == "mod_error");
        Assert.Equal("network", err.GetProperty("code").GetString());
    }

    [Fact]
    public async Task Cancel_StopsTargetMod_KeepsCachedChunks_OtherModsUnaffected()
    {
        using var h = new Harness();
        var dataA = TestData.Pattern(200, 41);
        var dataB = TestData.Pattern(150, 42);
        var fakeA = new FakeMod().AddFile("a.bin", dataA, chunkSize: 100);
        var chunk2 = fakeA.Files[0].Chunks[1];
        var aBlocked = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        fakeA.OnDownload = async (chunk, attempt, buffer, ct) =>
        {
            if (chunk.Hash == chunk2.Hash)
            {
                aBlocked.TrySetResult(true);
                await Task.Delay(Timeout.Infinite, ct);
            }
            return 0;
        };
        var fakeB = new FakeMod().AddFile("b.bin", dataB, chunkSize: 150);
        h.Content.AddMod("A", fakeA);
        h.Content.AddMod("B", fakeB);

        var spec = new TaskSpec
        {
            AppId = 294100,
            ConnectionsPerMod = 1,
            MaxTotalConnections = 2,
            MaxConcurrentMods = 2,
            CacheDir = h.Tmp.Combine("cache"),
            Mods = new List<ModSpec>
            {
                new() { WorkshopId = "A", OutDir = h.Tmp.Combine("outA") },
                new() { WorkshopId = "B", OutDir = h.Tmp.Combine("outB") },
            },
        };
        var engine = h.NewEngine();
        var runTask = engine.RunAsync(spec);
        await aBlocked.Task.WaitAsync(TimeSpan.FromSeconds(10));
        engine.RequestCancel("A");
        var results = await runTask.WaitAsync(TimeSpan.FromSeconds(10));

        var a = results.Single(r => r.WorkshopId == "A");
        var b = results.Single(r => r.WorkshopId == "B");
        Assert.True(a.Cancelled);
        Assert.Equal("cancelled", a.Code);
        Assert.True(b.Ok);

        var eventsA = h.EventsFor("A");
        var errA = Assert.Single(eventsA, e => e.GetProperty("event").GetString() == "mod_error");
        Assert.Equal("cancelled", errA.GetProperty("code").GetString());
        Assert.DoesNotContain(eventsA, e => e.GetProperty("event").GetString() == "mod_done");

        var eventsB = h.EventsFor("B");
        Assert.Contains(eventsB, e => e.GetProperty("event").GetString() == "mod_done");
        Assert.Equal(dataB, File.ReadAllBytes(Path.Combine(h.Tmp.Combine("outB"), "b.bin")));

        // The chunk A finished before cancellation stays in the cache.
        var cache = new ChunkCache(h.Tmp.Combine("cache"));
        Assert.True(File.Exists(cache.GetPath(fakeA.Files[0].Chunks[0].Hash)));
        Assert.True(File.Exists(cache.GetPath(fakeB.Files[0].Chunks[0].Hash)));
        // A did not reach manifest/mod_done.
        Assert.False(File.Exists(Path.Combine(h.Tmp.Combine("outA"), ".rwmod-manifest.json")));
    }

    [Fact]
    public async Task CancelBeforeStart_EmitsCancelledWithoutOpeningManifest()
    {
        using var h = new Harness();
        var fakeA = new FakeMod().AddFile("a.bin", TestData.Pattern(40, 51), 40);
        var fakeB = new FakeMod().AddFile("b.bin", TestData.Pattern(50, 52), 50);
        h.Content.AddMod("A", fakeA);
        h.Content.AddMod("B", fakeB);
        var engine = h.NewEngine();
        engine.RequestCancel("A");

        var results = await engine.RunAsync(h.Spec("cache",
            new ModSpec { WorkshopId = "A", OutDir = h.Tmp.Combine("outA") },
            new ModSpec { WorkshopId = "B", OutDir = h.Tmp.Combine("outB") }));

        var a = results.Single(r => r.WorkshopId == "A");
        var b = results.Single(r => r.WorkshopId == "B");
        Assert.True(a.Cancelled);
        Assert.Equal(0, fakeA.OpenCount);
        Assert.True(b.Ok);
        Assert.Equal(1, fakeB.OpenCount);
    }

    [Fact]
    public async Task CancelAll_CancelsEveryQueuedMod()
    {
        using var h = new Harness();
        h.Content.AddMod("A", new FakeMod().AddFile("a.bin", TestData.Pattern(40, 61), 40));
        h.Content.AddMod("B", new FakeMod().AddFile("b.bin", TestData.Pattern(50, 62), 50));
        var engine = h.NewEngine();
        engine.RequestCancel("all");

        var results = await engine.RunAsync(h.Spec("cache",
            new ModSpec { WorkshopId = "A", OutDir = h.Tmp.Combine("outA") },
            new ModSpec { WorkshopId = "B", OutDir = h.Tmp.Combine("outB") }));

        Assert.All(results, r =>
        {
            Assert.False(r.Ok);
            Assert.True(r.Cancelled);
            Assert.Equal("cancelled", r.Code);
        });
        Assert.Equal(2, h.EventsList().Count(e => e.GetProperty("event").GetString() == "mod_error" &&
                                                   e.GetProperty("code").GetString() == "cancelled"));
    }

    [Fact]
    public async Task MetadataFailure_IsolatedPerMod_OthersContinue()
    {
        using var h = new Harness();
        h.MetadataResults["bad"] = ManifestIdResult.Fail("published file bad result=9", ErrorCodes.Manifest);
        h.Content.AddMod("good", new FakeMod().AddFile("ok.bin", TestData.Pattern(70, 71), 35));
        h.Content.AddMod("bad", new FakeMod().AddFile("never.bin", TestData.Pattern(10, 72)));

        var results = await h.NewEngine().RunAsync(h.Spec("cache",
            new ModSpec { WorkshopId = "bad", OutDir = h.Tmp.Combine("outBad") },
            new ModSpec { WorkshopId = "good", OutDir = h.Tmp.Combine("outGood") }));

        var bad = results.Single(r => r.WorkshopId == "bad");
        var good = results.Single(r => r.WorkshopId == "good");
        Assert.False(bad.Ok);
        Assert.Equal("manifest", bad.Code);
        Assert.True(good.Ok);

        var badErr = Assert.Single(h.EventsFor("bad"));
        Assert.Equal("mod_error", badErr.GetProperty("event").GetString());
        Assert.Equal("manifest", badErr.GetProperty("code").GetString());
        Assert.Contains(h.EventsFor("good"), e => e.GetProperty("event").GetString() == "mod_done");
        Assert.Equal(0, h.Content.Mods["bad"].OpenCount);
    }

    [Fact]
    public async Task ManifestOpenFailure_IsolatedPerMod_CodeNetwork()
    {
        using var h = new Harness();
        h.Content.FailOpen.Add("bad");
        h.Content.AddMod("good", new FakeMod().AddFile("ok.bin", TestData.Pattern(70, 81), 35));
        h.Content.AddMod("bad", new FakeMod().AddFile("x.bin", TestData.Pattern(10, 82)));

        var results = await h.NewEngine().RunAsync(h.Spec("cache",
            new ModSpec { WorkshopId = "bad", OutDir = h.Tmp.Combine("outBad") },
            new ModSpec { WorkshopId = "good", OutDir = h.Tmp.Combine("outGood") }));

        var bad = results.Single(r => r.WorkshopId == "bad");
        Assert.False(bad.Ok);
        Assert.Equal("network", bad.Code);
        Assert.True(results.Single(r => r.WorkshopId == "good").Ok);
        var err = Assert.Single(h.EventsFor("bad"));
        Assert.Equal("mod_error", err.GetProperty("event").GetString());
        Assert.Equal("network", err.GetProperty("code").GetString());
    }

    [Fact]
    public async Task UnsafeManifestPath_EmitsModErrorPathAndWritesNothingOutsideOutDir()
    {
        using var h = new Harness();
        h.Content.AddMod("111", new FakeMod().AddFile("../escape.txt", TestData.Pattern(20, 91), 20));
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec { WorkshopId = "111", OutDir = outDir }));

        var r = Assert.Single(results);
        Assert.False(r.Ok);
        Assert.Equal("path", r.Code);
        Assert.False(File.Exists(h.Tmp.Combine("escape.txt")));
        Assert.False(File.Exists(Path.Combine(outDir, "escape.txt")));
        var events = h.EventsList();
        var err = Assert.Single(events);
        Assert.Equal("mod_error", err.GetProperty("event").GetString());
        Assert.Equal("path", err.GetProperty("code").GetString());
    }

    [Fact]
    public async Task EmptyModsList_ReturnsImmediatelyWithoutEvents()
    {
        using var h = new Harness();
        var results = await h.NewEngine().RunAsync(h.Spec("cache"));
        Assert.Empty(results);
        Assert.Empty(h.EventsList());
    }

    [Fact]
    public async Task MissingLocalDir_IsTreatedAsNoLocalFiles()
    {
        using var h = new Harness();
        var data = TestData.Pattern(90, 95);
        h.Content.AddMod("111", new FakeMod().AddFile("a.bin", data, 30));
        var outDir = h.Tmp.Combine("out");

        var results = await h.NewEngine().RunAsync(h.Spec("cache", new ModSpec
        {
            WorkshopId = "111",
            OutDir = outDir,
            LocalDir = h.Tmp.Combine("no-such-local-dir"),
        }));

        Assert.True(results[0].Ok);
        Assert.Equal(0, results[0].Conflicts);
        Assert.Equal(data.Length, results[0].DownloadedBytes);
        Assert.Equal(data, File.ReadAllBytes(Path.Combine(outDir, "a.bin")));
    }
}

using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;

namespace Rwmod.Parallel;

/// <summary>
/// Offline self-check invoked with `rwmod-parallel.exe --selftest`.
/// Touches only a fresh temp directory, never Steam or any user path. Prints exactly one JSON line.
/// </summary>
public static class SelfTest
{
    public static async Task<int> RunAsync()
    {
        var checks = 0;
        var tempRoot = Path.Combine(Path.GetTempPath(), "rwmod-parallel-selftest-" + Guid.NewGuid().ToString("N"));
        try
        {
            Directory.CreateDirectory(tempRoot);

            // 1. SteamKit2 assembly present.
            var skVersion = typeof(SteamKit2.SteamClient).Assembly.GetName().Version?.ToString() ?? "unknown";
            Check(skVersion.StartsWith("3.5", StringComparison.Ordinal), $"SteamKit2 version {skVersion}");
            checks++;

            // 2. Task JSON + cancel command parsing.
            var taskJson = "{\"app_id\":294100,\"connections_per_mod\":4,\"max_total_connections\":8,\"max_concurrent_mods\":2," +
                           "\"cache_dir\":" + JsonSerializer.Serialize(Path.Combine(tempRoot, "cache")) + ",\"mods\":[]}";
            var spec = TaskParser.ParseTask(taskJson);
            Check(spec.AppId == 294100 && spec.ConnectionsPerMod == 4 && spec.MaxTotalConnections == 8 && spec.MaxConcurrentMods == 2,
                "task json parsed");
            var cmd = TaskParser.ParseCommand("{\"cmd\":\"cancel\",\"workshop_id\":\"all\"}");
            Check(cmd != null && cmd.IsCancelAll, "cancel all parsed");
            checks++;

            // 3. Path safety.
            var outDir = Path.Combine(tempRoot, "out");
            Check(PathSafety.TryResolveUnder(outDir, "Data/About.xml", out var full, out var rel, out _) && rel == "Data/About.xml" &&
                  full.StartsWith(Path.GetFullPath(outDir), StringComparison.OrdinalIgnoreCase), "safe path accepted");
            Check(!PathSafety.TryResolveUnder(outDir, "../escape.txt", out _, out _, out _), ".. rejected");
            Check(!PathSafety.TryResolveUnder(outDir, "C:\\Windows\\evil.txt", out _, out _, out _), "absolute rejected");
            checks++;

            // 4. Diff / conflict semantics.
            var shaNewA = Hashing.Sha1Hex("new-a"u8);
            var shaNewB = Hashing.Sha1Hex("new-b"u8);
            var shaLocalA = Hashing.Sha1Hex("local-a"u8);
            var newFiles = new List<ManifestFileEntry>
            {
                new() { Path = "a.txt", Size = 5, Sha1 = shaNewA },
                new() { Path = "b.txt", Size = 5, Sha1 = shaNewB },
            };
            var local = new Dictionary<string, LocalFileInfo>(PathKey.Comparer)
            {
                ["a.txt"] = new LocalFileInfo("a.txt", 7, shaLocalA),
                ["extra.txt"] = new LocalFileInfo("extra.txt", 3, Hashing.Sha1Hex("xyz"u8)),
            };
            var diff = DiffCalculator.Compute(newFiles, null, local);
            Check(diff.Conflicts.Count == 2 &&
                  diff.Conflicts.Exists(c => c.Path == "a.txt" && c.Reason == "modified" && c.OldSha1 == shaLocalA && c.NewSha1 == shaNewA) &&
                  diff.Conflicts.Exists(c => c.Path == "extra.txt" && c.Reason == "added" && c.NewSha1 == null) &&
                  diff.StatusByPath["b.txt"] == DiffCalculator.StatusMissing, "diff computed");
            checks++;

            // 5. Chunk cache write/read + cleanup.
            var cacheDir = Path.Combine(tempRoot, "cache");
            var cache = new ChunkCache(cacheDir);
            var payload = "hello-chunk"u8.ToArray();
            var chunkHash = Hashing.Sha1Hex(payload);
            cache.Write(chunkHash, payload);
            Check(cache.TryRead(chunkHash, payload.Length, out var readBack) && readBack.AsSpan().SequenceEqual(payload), "cache roundtrip");
            var oldFile = cache.GetPath(Hashing.Sha1Hex("old"u8));
            Directory.CreateDirectory(Path.GetDirectoryName(oldFile)!);
            File.WriteAllBytes(oldFile, new byte[] { 1, 2, 3 });
            File.SetLastWriteTimeUtc(oldFile, DateTime.UtcNow.AddDays(-8));
            var deletedCount = ChunkCache.Cleanup(cacheDir, DateTime.UtcNow, TimeSpan.FromDays(7));
            Check(deletedCount == 1 && !File.Exists(oldFile) && File.Exists(cache.GetPath(chunkHash)), "cache cleanup");
            checks++;

            // 6. Manifest roundtrip.
            var manifestOut = Path.Combine(tempRoot, "manifest-out");
            var written = new ModManifest
            {
                WorkshopId = "123",
                ManifestId = "456",
                Files = new List<ManifestFileEntry>
                {
                    new() { Path = "a.txt", Size = 5, Sha1 = shaNewA, Chunks = new List<ChunkEntry> { new() { Hash = chunkHash, Offset = 0, Compressed = 11, Uncompressed = 11 } } },
                },
            };
            var writtenPath = ManifestStore.WriteManifest(manifestOut, written);
            var read = ManifestStore.Read(writtenPath);
            Check(read.WorkshopId == "123" && read.ManifestId == "456" && read.Files.Count == 1 && read.Files[0].Chunks[0].Hash == chunkHash,
                "manifest roundtrip");
            checks++;

            // 7. Event JSON fields.
            var conflictJson = EventWriter.Serialize(new ConflictEvent
            {
                WorkshopId = "123",
                Files = new List<ConflictFileInfo> { new() { Path = "a.txt", Reason = "added", OldSha1 = shaLocalA, NewSha1 = null } },
            });
            using (var doc = JsonDocument.Parse(conflictJson))
            {
                var root = doc.RootElement;
                Check(root.GetProperty("event").GetString() == "conflict" &&
                      root.GetProperty("workshop_id").GetString() == "123" &&
                      root.GetProperty("files")[0].GetProperty("reason").GetString() == "added" &&
                      root.GetProperty("files")[0].TryGetProperty("new_sha1", out var ns) && ns.ValueKind == JsonValueKind.Null,
                    "event json fields");
            }
            checks++;

            // 8. Offline end-to-end engine run against fake content source.
            var fakeBytes1 = Enumerable.Range(0, 1000).Select(i => (byte)((i * 7 + 1) % 251)).ToArray();
            var fakeBytes2 = Enumerable.Range(0, 700).Select(i => (byte)((i * 13 + 5) % 251)).ToArray();
            var fake = new FakeContentSource();
            fake.AddFile("999", "Data/One.txt", fakeBytes1, chunkSize: 400);
            fake.AddFile("999", "Data/Two.txt", fakeBytes2, chunkSize: 700);
            var metadata = new FakeMetadata(new Dictionary<string, ManifestIdResult> { ["999"] = ManifestIdResult.Success("777") });
            var eventBuffer = new MemoryStream();
            var events = new EventWriter(eventBuffer);
            var engine = new ParallelEngine(events, _ => { }, metadata, fake);
            var engineCache = Path.Combine(tempRoot, "engine-cache");
            var engineOut = Path.Combine(tempRoot, "engine-out");
            var engineSpec = new TaskSpec
            {
                CacheDir = engineCache,
                MaxTotalConnections = 4,
                ConnectionsPerMod = 4,
                MaxConcurrentMods = 2,
                Mods = new List<ModSpec>
                {
                    new() { WorkshopId = "999", OutDir = engineOut, PrevManifest = null, LocalDir = null },
                },
            };
            var results = await engine.RunAsync(engineSpec).ConfigureAwait(false);
            var diag = results.Count > 0 ? $"ok={results[0].Ok} code={results[0].Code} err={results[0].Error} dl={results[0].DownloadedBytes} reused={results[0].ReusedBytes}" : "no results";
            Check(results.Count == 1 && results[0].Ok && results[0].DownloadedBytes == fakeBytes1.Length + fakeBytes2.Length &&
                  results[0].ReusedBytes == 0, $"engine run result ({diag})");
            Check(File.ReadAllBytes(Path.Combine(engineOut, "Data", "One.txt")).AsSpan().SequenceEqual(fakeBytes1) &&
                  File.ReadAllBytes(Path.Combine(engineOut, "Data", "Two.txt")).AsSpan().SequenceEqual(fakeBytes2), "engine output files");
            Check(File.Exists(Path.Combine(engineOut, ".rwmod-manifest.json")), "engine manifest written");
            var eventLines = Encoding.UTF8.GetString(eventBuffer.ToArray()).Split('\n', StringSplitOptions.RemoveEmptyEntries);
            Check(eventLines.Length >= 4 &&
                  eventLines[0].Contains("\"event\":\"mod_start\"", StringComparison.Ordinal) &&
                  eventLines[^2].Contains("\"event\":\"manifest\"", StringComparison.Ordinal) &&
                  eventLines[^1].Contains("\"event\":\"mod_done\"", StringComparison.Ordinal), "engine event sequence");
            var lastProgress = Array.FindLast(eventLines, l => l.Contains("\"event\":\"progress\"", StringComparison.Ordinal));
            Check(lastProgress != null, "progress emitted");
            if (lastProgress != null)
            {
                using var pdoc = JsonDocument.Parse(lastProgress);
                Check(pdoc.RootElement.GetProperty("downloaded").GetInt64() == pdoc.RootElement.GetProperty("total").GetInt64(),
                    "final progress downloaded == total");
            }
            checks++;

            var okJson = JsonSerializer.Serialize(new Dictionary<string, object?>
            {
                ["ok"] = true,
                ["checks"] = checks,
                ["version"] = Program.Version,
                ["steamkit"] = skVersion,
                ["runtime"] = Environment.Version.ToString(),
            }, new JsonSerializerOptions { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping });
            Console.Out.Write(okJson + "\n");
            Console.Out.Flush();
            return 0;
        }
        catch (Exception ex)
        {
            var failJson = JsonSerializer.Serialize(new Dictionary<string, object?>
            {
                ["ok"] = false,
                ["checks"] = checks,
                ["error"] = ex.Message,
            }, new JsonSerializerOptions { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping });
            Console.Out.Write(failJson + "\n");
            Console.Out.Flush();
            return 1;
        }
        finally
        {
            try { if (Directory.Exists(tempRoot)) Directory.Delete(tempRoot, recursive: true); } catch { /* best effort */ }
        }
    }

    private static void Check(bool condition, string label)
    {
        if (!condition) throw new InvalidOperationException($"selftest check failed: {label}");
    }

    private sealed class FakeMetadata : IWorkshopMetadata
    {
        private readonly Dictionary<string, ManifestIdResult> _ids;
        public FakeMetadata(Dictionary<string, ManifestIdResult> ids) => _ids = ids;
        public Task<IReadOnlyDictionary<string, ManifestIdResult>> GetManifestIdsAsync(IReadOnlyList<string> workshopIds, CancellationToken ct) =>
            Task.FromResult<IReadOnlyDictionary<string, ManifestIdResult>>(_ids);
    }

    private sealed class FakeContentSource : IContentSource
    {
        private readonly Dictionary<string, List<(ManifestFileEntry Entry, byte[] Data)>> _mods = new();

        public void AddFile(string workshopId, string path, byte[] data, int chunkSize)
        {
            if (!_mods.TryGetValue(workshopId, out var files)) _mods[workshopId] = files = new();
            var entry = new ManifestFileEntry { Path = path, Size = data.Length, Sha1 = Hashing.Sha1Hex(data), Chunks = new() };
            for (var off = 0; off < data.Length; off += chunkSize)
            {
                var len = Math.Min(chunkSize, data.Length - off);
                var slice = data.AsSpan(off, len).ToArray();
                entry.Chunks.Add(new ChunkEntry { Hash = Hashing.Sha1Hex(slice), Offset = off, Compressed = len, Uncompressed = len });
            }
            files.Add((entry, data));
        }

        public Task<IContentSession> OpenModAsync(ModSpec mod, string manifestId, CancellationToken ct)
        {
            var files = _mods[mod.WorkshopId];
            var chunks = new Dictionary<string, byte[]>();
            var entries = new List<ManifestFileEntry>();
            long total = 0;
            foreach (var (entry, data) in files)
            {
                entries.Add(entry);
                total += data.Length;
                for (var i = 0; i < entry.Chunks.Count; i++)
                {
                    var c = entry.Chunks[i];
                    chunks[c.Hash] = data.AsSpan((int)c.Offset, (int)c.Uncompressed).ToArray();
                }
            }
            IContentSession session = new FakeSession(entries, chunks, total);
            return Task.FromResult(session);
        }

        private sealed class FakeSession : IContentSession
        {
            private readonly Dictionary<string, byte[]> _chunks;
            public IReadOnlyList<ManifestFileEntry> Files { get; }
            public long TotalBytes { get; }
            public FakeSession(List<ManifestFileEntry> files, Dictionary<string, byte[]> chunks, long total)
            {
                Files = files;
                _chunks = chunks;
                TotalBytes = total;
            }
            public Task<int> DownloadChunkAsync(ChunkEntry chunk, byte[] buffer, CancellationToken ct)
            {
                var data = _chunks[chunk.Hash];
                data.CopyTo(buffer, 0);
                return Task.FromResult(data.Length);
            }
            public void Dispose() { }
        }
    }
}

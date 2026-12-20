using System.Text;
using System.Text.Json;
using Rwmod.Parallel;

namespace Rwmod.Parallel.Tests;

/// <summary>Fresh per-test temp directory; never touches repo/steamcmd/user paths.</summary>
public sealed class TempDir : IDisposable
{
    public string Path { get; }

    public TempDir()
    {
        Path = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "rwmod-parallel-tests-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(Path);
    }

    public string Combine(params string[] parts) =>
        System.IO.Path.Combine(new[] { Path }.Concat(parts).ToArray());

    public void Dispose()
    {
        try
        {
            if (Directory.Exists(Path)) Directory.Delete(Path, true);
        }
        catch
        {
            // best effort cleanup of temp dir
        }
    }
}

public static class TestData
{
    public static byte[] Pattern(int length, int seed = 1)
    {
        var bytes = new byte[length];
        for (var i = 0; i < length; i++) bytes[i] = (byte)((i * 31 + seed * 17 + (i >> 3)) % 251);
        return bytes;
    }

    public static string Sha1(byte[] data) => Hashing.Sha1Hex(data);

    public static string Sha1(string text) => Hashing.Sha1Hex(Encoding.UTF8.GetBytes(text));

    public static ManifestFileEntry Entry(string path, byte[] data, int chunkSize = int.MaxValue)
    {
        var chunks = new List<ChunkEntry>();
        for (var off = 0; off < data.Length; off += chunkSize)
        {
            var len = Math.Min(chunkSize, data.Length - off);
            var slice = data.AsSpan(off, len).ToArray();
            chunks.Add(new ChunkEntry
            {
                Hash = Hashing.Sha1Hex(slice),
                Offset = off,
                Compressed = len,
                Uncompressed = len,
            });
        }
        return new ManifestFileEntry
        {
            Path = path,
            Size = data.Length,
            Sha1 = Hashing.Sha1Hex(data),
            Chunks = chunks,
        };
    }

    public static List<JsonElement> ParseEvents(MemoryStream stream)
    {
        var text = Encoding.UTF8.GetString(stream.ToArray());
        var list = new List<JsonElement>();
        foreach (var line in text.Split('\n', StringSplitOptions.RemoveEmptyEntries))
        {
            var doc = JsonDocument.Parse(line);
            list.Add(doc.RootElement.Clone());
        }
        return list;
    }
}

public sealed class FakeMod
{
    public List<ManifestFileEntry> Files { get; } = new();
    public Dictionary<string, byte[]> Chunks { get; } = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>(chunk, attemptNumber starting at 1, buffer, ct) -> bytes written.</summary>
    public Func<ChunkEntry, int, byte[], CancellationToken, Task<int>>? OnDownload { get; set; }

    /// <summary>Optional hook invoked when the mod's manifest session is opened.</summary>
    public Func<ModSpec, string, CancellationToken, Task>? OnOpen { get; set; }

    public int OpenCount;
    public int DownloadCount;

    public FakeMod AddFile(string path, byte[] data, int chunkSize = 100000)
    {
        var entry = TestData.Entry(path, data, chunkSize);
        foreach (var c in entry.Chunks)
        {
            var off = (int)c.Offset;
            var len = (int)c.Uncompressed;
            Chunks[c.Hash] = data.AsSpan(off, len).ToArray();
        }
        Files.Add(entry);
        return this;
    }

    public FakeMod SetOnDownload(Func<ChunkEntry, int, byte[], CancellationToken, Task<int>> onDownload)
    {
        OnDownload = onDownload;
        return this;
    }
}

public sealed class FakeMetadata : IWorkshopMetadata
{
    private readonly Dictionary<string, ManifestIdResult> _results;

    public FakeMetadata(Dictionary<string, ManifestIdResult> results) => _results = results;

    public Task<IReadOnlyDictionary<string, ManifestIdResult>> GetManifestIdsAsync(IReadOnlyList<string> workshopIds, CancellationToken ct)
    {
        var dict = new Dictionary<string, ManifestIdResult>(StringComparer.Ordinal);
        foreach (var id in workshopIds)
        {
            dict[id] = _results.TryGetValue(id, out var r)
                ? r
                : ManifestIdResult.Success("1000");
        }
        return Task.FromResult<IReadOnlyDictionary<string, ManifestIdResult>>(dict);
    }
}

public sealed class FakeContentSource : IContentSource
{
    public Dictionary<string, FakeMod> Mods { get; } = new(StringComparer.Ordinal);
    public HashSet<string> FailOpen { get; } = new(StringComparer.Ordinal);

    public FakeContentSource AddMod(string workshopId, FakeMod mod)
    {
        Mods[workshopId] = mod;
        return this;
    }

    public Task<IContentSession> OpenModAsync(ModSpec mod, string manifestId, CancellationToken ct)
    {
        if (FailOpen.Contains(mod.WorkshopId))
            return Task.FromException<IContentSession>(new ModException($"manifest unavailable for {mod.WorkshopId}", ErrorCodes.Network));
        if (!Mods.TryGetValue(mod.WorkshopId, out var fake))
            return Task.FromException<IContentSession>(new ModException($"no fake mod {mod.WorkshopId}", ErrorCodes.Manifest));
        Interlocked.Increment(ref fake.OpenCount);
        if (fake.OnOpen != null) return OpenAfterHookAsync(fake, mod, manifestId, ct);
        return Task.FromResult<IContentSession>(new FakeSession(fake));
    }

    private static async Task<IContentSession> OpenAfterHookAsync(FakeMod fake, ModSpec mod, string manifestId, CancellationToken ct)
    {
        await fake.OnOpen!(mod, manifestId, ct).ConfigureAwait(false);
        return new FakeSession(fake);
    }

    private sealed class FakeSession : IContentSession
    {
        private readonly FakeMod _fake;

        public IReadOnlyList<ManifestFileEntry> Files => _fake.Files;
        public long TotalBytes => _fake.Files.Sum(f => f.Size);

        public FakeSession(FakeMod fake) => _fake = fake;

        public async Task<int> DownloadChunkAsync(ChunkEntry chunk, byte[] buffer, CancellationToken ct)
        {
            var attempt = Interlocked.Increment(ref _fake.DownloadCount);
            if (_fake.OnDownload != null)
            {
                var n = await _fake.OnDownload(chunk, attempt, buffer, ct).ConfigureAwait(false);
                if (n > 0) return n;
            }
            var data = _fake.Chunks[chunk.Hash];
            data.CopyTo(buffer, 0);
            return data.Length;
        }

        public void Dispose() { }
    }
}

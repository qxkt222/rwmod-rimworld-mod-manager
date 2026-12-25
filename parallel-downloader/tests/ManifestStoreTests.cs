using System.Text;
using System.Text.Json;
using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class ManifestStoreTests
{
    private static ModManifest SampleManifest() => new()
    {
        WorkshopId = "3540066516",
        ManifestId = "987654321",
        Files = new List<ManifestFileEntry>
        {
            new()
            {
                Path = "About/About.xml",
                Size = 123,
                Sha1 = new string('a', 40),
                Chunks = new List<ChunkEntry>
                {
                    new() { Hash = new string('b', 40), Offset = 0, Compressed = 12, Uncompressed = 20 },
                    new() { Hash = new string('c', 40), Offset = 20, Compressed = 50, Uncompressed = 103 },
                },
            },
            new()
            {
                Path = "Textures/中文.png",
                Size = 0,
                Sha1 = new string('d', 40),
                Chunks = new List<ChunkEntry>(),
            },
        },
    };

    [Fact]
    public void WriteThenReadRoundTrips()
    {
        using var tmp = new TempDir();
        var outDir = tmp.Combine("out");
        var path = ManifestStore.WriteManifest(outDir, SampleManifest());

        Assert.Equal(Path.Combine(outDir, ".rwmod-manifest.json"), path);
        Assert.True(File.Exists(path));
        var read = ManifestStore.Read(path);

        Assert.Equal("3540066516", read.WorkshopId);
        Assert.Equal("987654321", read.ManifestId);
        Assert.Equal(2, read.Files.Count);
        var f0 = read.Files[0];
        Assert.Equal("About/About.xml", f0.Path);
        Assert.Equal(123, f0.Size);
        Assert.Equal(new string('a', 40), f0.Sha1);
        Assert.Equal(2, f0.Chunks.Count);
        Assert.Equal(new string('b', 40), f0.Chunks[0].Hash);
        Assert.Equal(0, f0.Chunks[0].Offset);
        Assert.Equal(12, f0.Chunks[0].Compressed);
        Assert.Equal(20, f0.Chunks[0].Uncompressed);
        Assert.Equal(20, f0.Chunks[1].Offset);
        Assert.Equal(50, f0.Chunks[1].Compressed);
        Assert.Equal(103, f0.Chunks[1].Uncompressed);
        Assert.Equal("Textures/中文.png", read.Files[1].Path);
        Assert.Empty(read.Files[1].Chunks);
    }

    [Fact]
    public void ReadNormalizesZeroByteFilePlaceholderHash()
    {
        using var tmp = new TempDir();
        var path = ManifestStore.WriteManifest(tmp.Combine("out"), SampleManifest());

        var read = ManifestStore.Read(path);

        Assert.Equal(Hashing.EmptyFileSha1, read.Files[1].Sha1);
    }

    [Fact]
    public void ZeroByteFile_WithLegacyPlaceholderPrevSha_IsUnchangedNotConflict()
    {
        using var tmp = new TempDir();
        var path = ManifestStore.WriteManifest(tmp.Combine("out"), SampleManifest());
        var prev = ManifestStore.Read(path).ToSha1Map();
        var local = new Dictionary<string, LocalFileInfo>(PathKey.Comparer)
        {
            ["Textures/中文.png"] = new LocalFileInfo("Textures/中文.png", 0, Hashing.EmptyFileSha1),
        };
        var newFiles = new[]
        {
            new ManifestFileEntry { Path = "Textures/中文.png", Size = 0, Sha1 = Hashing.EmptyFileSha1 },
        };

        var diff = DiffCalculator.Compute(newFiles, prev, local);

        Assert.Empty(diff.Conflicts);
        Assert.Equal(DiffCalculator.StatusUnchanged, diff.StatusByPath["Textures/中文.png"]);
    }

    [Fact]
    public void WrittenJsonUsesFrozenFieldNamesAndUtf8NoBom()
    {
        using var tmp = new TempDir();
        var outDir = tmp.Combine("out");
        var path = ManifestStore.WriteManifest(outDir, SampleManifest());

        var bytes = File.ReadAllBytes(path);
        Assert.False(bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF);
        using var doc = JsonDocument.Parse(bytes);
        var root = doc.RootElement;
        Assert.Equal(new[] { "workshop_id", "manifest_id", "files" }, root.EnumerateObject().Select(p => p.Name).ToArray());
        var file = root.GetProperty("files")[0];
        Assert.Equal(new[] { "path", "size", "sha1", "chunks" }, file.EnumerateObject().Select(p => p.Name).ToArray());
        var chunk = file.GetProperty("chunks")[0];
        Assert.Equal(new[] { "hash", "offset", "compressed", "uncompressed" }, chunk.EnumerateObject().Select(p => p.Name).ToArray());
        Assert.Contains("中文", Encoding.UTF8.GetString(bytes));
    }

    [Fact]
    public void WriteIsAtomicOverExistingAndLeavesNoTempFiles()
    {
        using var tmp = new TempDir();
        var outDir = tmp.Combine("out");
        ManifestStore.WriteManifest(outDir, SampleManifest());
        var updated = SampleManifest();
        updated.ManifestId = "111";
        ManifestStore.WriteManifest(outDir, updated);

        var files = Directory.GetFiles(outDir);
        Assert.Single(files);
        Assert.Equal("111", ManifestStore.Read(files[0]).ManifestId);
    }

    [Fact]
    public void TryReadPrevReturnsNullForNullEmptyAndMissing()
    {
        using var tmp = new TempDir();
        Assert.Null(ManifestStore.TryReadPrev(null));
        Assert.Null(ManifestStore.TryReadPrev(""));
        Assert.Null(ManifestStore.TryReadPrev(tmp.Combine("missing.json")));
    }

    [Fact]
    public void TryReadPrevReturnsNullForCorruptManifest()
    {
        using var tmp = new TempDir();
        var p = tmp.Combine("bad.json");
        File.WriteAllText(p, "{not json");
        Assert.Null(ManifestStore.TryReadPrev(p));
    }

    [Fact]
    public void TryReadPrevReadsValidManifest()
    {
        using var tmp = new TempDir();
        var p = ManifestStore.WriteManifest(tmp.Combine("prev"), SampleManifest());
        var prev = ManifestStore.TryReadPrev(p);
        Assert.NotNull(prev);
        Assert.Equal("987654321", prev!.ManifestId);
        Assert.Equal(2, prev.Files.Count);
    }

    [Fact]
    public void ToSha1MapNormalizesBackslashPaths()
    {
        var manifest = new ModManifest
        {
            Files = new List<ManifestFileEntry> { new() { Path = @"Sub\Dir\File.xml", Sha1 = new string('A', 40) } },
        };
        var map = manifest.ToSha1Map();
        Assert.Equal(new string('A', 40), map["sub/dir/file.xml"]);
    }
}

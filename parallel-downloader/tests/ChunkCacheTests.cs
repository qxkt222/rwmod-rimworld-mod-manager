using System.Text;
using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class ChunkCacheTests
{
    [Fact]
    public void PathUsesFirstTwoHashCharsAsDirectory()
    {
        using var tmp = new TempDir();
        var cache = new ChunkCache(tmp.Combine("cache"));
        var hash = Hashing.Sha1Hex(Encoding.UTF8.GetBytes("chunk"));
        var path = cache.GetPath(hash);
        Assert.Equal(Path.Combine(tmp.Combine("cache"), hash[..2], hash), path);
    }

    [Fact]
    public void WriteAndTryReadRoundTrip()
    {
        using var tmp = new TempDir();
        var cache = new ChunkCache(tmp.Combine("cache"));
        var data = TestData.Pattern(777, 3);
        var hash = Hashing.Sha1Hex(data);

        cache.Write(hash, data);
        Assert.True(File.Exists(cache.GetPath(hash)));
        Assert.True(cache.TryRead(hash, data.Length, out var read));
        Assert.Equal(data, read);
    }

    [Fact]
    public void AtomicWriteLeavesNoTempFiles()
    {
        using var tmp = new TempDir();
        var cache = new ChunkCache(tmp.Combine("cache"));
        var data = TestData.Pattern(123, 4);
        var hash = Hashing.Sha1Hex(data);
        cache.Write(hash, data);
        cache.Write(hash, data); // overwrite is allowed

        var files = Directory.GetFiles(tmp.Combine("cache"), "*", SearchOption.AllDirectories);
        Assert.Single(files);
        Assert.DoesNotContain(".tmp", files[0]);
    }

    [Fact]
    public void TryReadSizeMismatchIsAMissAndDiscardsEntry()
    {
        using var tmp = new TempDir();
        var cache = new ChunkCache(tmp.Combine("cache"));
        var data = TestData.Pattern(100, 5);
        var hash = Hashing.Sha1Hex(data);
        cache.Write(hash, data);

        Assert.False(cache.TryRead(hash, 99, out _));
        Assert.False(File.Exists(cache.GetPath(hash)));

        // negative expected length accepts any size
        cache.Write(hash, data);
        Assert.True(cache.TryRead(hash, -1, out var read));
        Assert.Equal(data, read);
    }

    [Fact]
    public void TryReadMissingIsAMiss()
    {
        using var tmp = new TempDir();
        var cache = new ChunkCache(tmp.Combine("cache"));
        Assert.False(cache.TryRead(Hashing.Sha1Hex("nope"u8), 1, out _));
    }

    [Theory]
    [InlineData("")]
    [InlineData("abc")]
    [InlineData("zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz")]
    [InlineData("../aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")]
    [InlineData("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/")]
    public void InvalidHashesAreRejected(string hash)
    {
        using var tmp = new TempDir();
        var cache = new ChunkCache(tmp.Combine("cache"));
        Assert.False(ChunkCache.IsValidHash(hash));
        Assert.Throws<ArgumentException>(() => cache.GetPath(hash));
        Assert.False(cache.TryRead(hash, 1, out _));
        Assert.Throws<ArgumentException>(() => cache.Write(hash, new byte[] { 1 }));
    }

    [Fact]
    public void CleanupDeletesFilesOlderThanSevenDaysAndKeepsNewer()
    {
        using var tmp = new TempDir();
        var root = tmp.Combine("cache");
        var now = new DateTime(2026, 12, 20, 12, 0, 0, DateTimeKind.Utc);

        var oldFile = Path.Combine(root, "aa", "old");
        var boundaryOld = Path.Combine(root, "bb", "boundary");
        var recentFile = Path.Combine(root, "cc", "recent");
        var freshFile = Path.Combine(root, "dd", "fresh");
        foreach (var f in new[] { oldFile, boundaryOld, recentFile, freshFile })
        {
            Directory.CreateDirectory(Path.GetDirectoryName(f)!);
            File.WriteAllText(f, "x");
        }
        File.SetLastWriteTimeUtc(oldFile, now.AddDays(-8));
        File.SetLastWriteTimeUtc(boundaryOld, now.AddDays(-7).AddSeconds(-1));
        File.SetLastWriteTimeUtc(recentFile, now.AddDays(-6).AddHours(23));
        File.SetLastWriteTimeUtc(freshFile, now.AddMinutes(-1));

        var deleted = ChunkCache.Cleanup(root, now, TimeSpan.FromDays(7));

        Assert.Equal(2, deleted);
        Assert.False(File.Exists(oldFile));
        Assert.False(File.Exists(boundaryOld));
        Assert.True(File.Exists(recentFile));
        Assert.True(File.Exists(freshFile));
        // Directories are ignored (not counted/deleted).
        Assert.True(Directory.Exists(Path.Combine(root, "aa")));
    }

    [Fact]
    public void CleanupIgnoresMissingRootAndEmptyDirs()
    {
        using var tmp = new TempDir();
        Assert.Equal(0, ChunkCache.Cleanup(tmp.Combine("does-not-exist"), DateTime.UtcNow, TimeSpan.FromDays(7)));

        var root = tmp.Combine("cache");
        var oldEmptyDir = Path.Combine(root, "xx");
        Directory.CreateDirectory(oldEmptyDir);
        Directory.SetLastWriteTimeUtc(oldEmptyDir, DateTime.UtcNow.AddDays(-30));
        Assert.Equal(0, ChunkCache.Cleanup(root, DateTime.UtcNow, TimeSpan.FromDays(7)));
        Assert.True(Directory.Exists(oldEmptyDir));
    }
}

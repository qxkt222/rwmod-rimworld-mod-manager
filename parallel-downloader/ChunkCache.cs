using System.Collections.Concurrent;

namespace Rwmod.Parallel;

/// <summary>
/// Content-addressed chunk cache: &lt;cache_dir&gt;/&lt;hash[..2]&gt;/&lt;hash&gt; stores decompressed chunk bytes.
/// Writes are atomic (temp file + move). Files older than maxAge are removed at startup.
/// </summary>
public sealed class ChunkCache
{
    private readonly string _root;
    private readonly Action<string>? _log;
    private readonly ConcurrentDictionary<string, SemaphoreSlim> _locks = new(StringComparer.Ordinal);

    public ChunkCache(string root, Action<string>? log = null)
    {
        if (string.IsNullOrWhiteSpace(root)) throw new ArgumentException("cache_dir is required", nameof(root));
        _root = Path.GetFullPath(root);
        _log = log;
    }

    public string Root => _root;

    public static bool IsValidHash(string? hash) => Hashing.IsHex(hash, 40);

    public string GetPath(string hash)
    {
        if (!IsValidHash(hash)) throw new ArgumentException($"invalid chunk hash '{hash}'", nameof(hash));
        var h = hash!.ToLowerInvariant();
        return Path.Combine(_root, h[..2], h);
    }

    /// <summary>Per-hash async lock so concurrent mods never download/write the same chunk twice.</summary>
    public SemaphoreSlim GetLock(string hash)
    {
        var h = hash.ToLowerInvariant();
        return _locks.GetOrAdd(h, _ => new SemaphoreSlim(1, 1));
    }

    /// <summary>Returns cached bytes only when the file exists and (if expectedLength >= 0) matches the expected size.</summary>
    public bool TryRead(string hash, long expectedLength, out byte[] data)
    {
        data = Array.Empty<byte>();
        if (!IsValidHash(hash)) return false;
        var path = GetPath(hash);
        try
        {
            if (!File.Exists(path)) return false;
            var length = new FileInfo(path).Length;
            if (expectedLength >= 0 && length != expectedLength)
            {
                _log?.Invoke($"cache entry {hash} size mismatch ({length} != {expectedLength}); discarding");
                TryDelete(path);
                return false;
            }
            var bytes = File.ReadAllBytes(path);
            if (expectedLength >= 0 && bytes.Length != expectedLength)
            {
                TryDelete(path);
                return false;
            }
            Touch(path);
            data = bytes;
            return true;
        }
        catch (Exception ex)
        {
            _log?.Invoke($"cache read failed for {hash}: {ex.Message}");
            return false;
        }
    }

    /// <summary>Overload for callers that cannot hold a Span across an await (async methods).</summary>
    public void Write(string hash, byte[] data, int length) => Write(hash, data.AsSpan(0, length));

    /// <summary>Atomically writes a chunk into the cache (temp file in the same directory, then move+overwrite).</summary>
    public void Write(string hash, ReadOnlySpan<byte> data)
    {
        var path = GetPath(hash);
        var dir = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(dir);
        var tmp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var fs = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                fs.Write(data);
                fs.Flush(flushToDisk: true);
            }
            File.Move(tmp, path, overwrite: true);
            Touch(path);
        }
        catch
        {
            TryDelete(tmp);
            throw;
        }
    }

    /// <summary>Deletes every file under root whose mtime (UTC) is older than maxAge. Directories are ignored.</summary>
    public static int Cleanup(string root, DateTime utcNow, TimeSpan maxAge, Action<string>? log = null)
    {
        if (string.IsNullOrWhiteSpace(root)) return 0;
        string full;
        try
        {
            full = Path.GetFullPath(root);
        }
        catch
        {
            return 0;
        }
        if (!Directory.Exists(full)) return 0;

        var cutoff = utcNow - maxAge;
        var deleted = 0;
        var options = new EnumerationOptions
        {
            RecurseSubdirectories = true,
            IgnoreInaccessible = true,
            AttributesToSkip = FileAttributes.ReparsePoint,
            MatchCasing = MatchCasing.CaseInsensitive,
        };
        try
        {
            foreach (var file in Directory.EnumerateFiles(full, "*", options))
            {
                try
                {
                    if (File.GetLastWriteTimeUtc(file) < cutoff)
                    {
                        File.Delete(file);
                        deleted++;
                    }
                }
                catch (Exception ex)
                {
                    log?.Invoke($"cache cleanup: failed to delete {file}: {ex.Message}");
                }
            }
        }
        catch (Exception ex)
        {
            log?.Invoke($"cache cleanup failed: {ex.Message}");
        }
        return deleted;
    }

    private static void Touch(string path)
    {
        try
        {
            File.SetLastWriteTimeUtc(path, DateTime.UtcNow);
        }
        catch
        {
            // best effort: mtime refresh only keeps hot chunks from being evicted
        }
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (File.Exists(path)) File.Delete(path);
        }
        catch
        {
            // best effort
        }
    }
}

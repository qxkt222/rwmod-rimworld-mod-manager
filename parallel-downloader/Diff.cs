namespace Rwmod.Parallel;

public sealed record LocalFileInfo(string Path, long Size, string Sha1);

/// <summary>Outcome of comparing the new manifest against prev manifest + local_dir.</summary>
public sealed class DiffResult
{
    /// <summary>Conflict files (modified + added), sorted by path. Never includes "missing".</summary>
    public List<ConflictFileInfo> Conflicts { get; } = new();

    /// <summary>Files whose path+sha1 match both prev manifest and local_dir: copy from local_dir, skip download.</summary>
    public List<ManifestFileEntry> ReuseFromLocal { get; } = new();

    /// <summary>All new-manifest files that are not reused from local_dir (including modified ones).</summary>
    public List<ManifestFileEntry> ToDownload { get; } = new();

    /// <summary>Per-path classification: unchanged | update | modified | missing | added.</summary>
    public Dictionary<string, string> StatusByPath { get; } = new(PathKey.Comparer);
}

public static class DiffCalculator
{
    public const string StatusUnchanged = "unchanged";
    public const string StatusUpdate = "update";
    public const string StatusModified = "modified";
    public const string StatusMissing = "missing";
    public const string StatusAdded = "added";

    public static bool IsInternalPath(string path)
    {
        var normalized = PathKey.Normalize(path);
        var name = normalized[(normalized.LastIndexOf('/') + 1)..];
        return name.StartsWith(".rwmod", StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>
    /// Pure diff/conflict computation.
    /// - modified: local exists and local sha1 differs from new sha1 and (no prev, prev lacks path, or prev sha1 != local sha1).
    /// - added: local file (not .rwmod*) missing from the new manifest.
    /// - missing: new file not present locally (not a conflict; downloaded normally).
    /// - reuse: prev has the same path+sha1 as the new manifest and local sha1 matches it.
    /// </summary>
    public static DiffResult Compute(
        IReadOnlyList<ManifestFileEntry> newFiles,
        IReadOnlyDictionary<string, string>? prevSha1ByPath,
        IReadOnlyDictionary<string, LocalFileInfo> localFiles)
    {
        var result = new DiffResult();
        var newPaths = new HashSet<string>(PathKey.Comparer);
        var local = new Dictionary<string, LocalFileInfo>(PathKey.Comparer);
        foreach (var kv in localFiles) local[PathKey.Normalize(kv.Key)] = kv.Value;

        foreach (var f in newFiles)
        {
            var path = PathKey.Normalize(f.Path);
            if (!newPaths.Add(path)) continue; // duplicate manifest path: first entry wins for diffing

            var newSha = PathKey.Sha1Key(f.Sha1);

            string? prevSha = null;
            var hasPrev = prevSha1ByPath != null &&
                          prevSha1ByPath.TryGetValue(path, out prevSha) &&
                          !string.IsNullOrWhiteSpace(prevSha);

            var localExists = local.TryGetValue(path, out var localInfo);
            var localSha = localExists ? PathKey.Sha1Key(localInfo!.Sha1) : string.Empty;

            if (!localExists)
            {
                result.StatusByPath[path] = StatusMissing;
            }
            else if (localSha == newSha)
            {
                result.StatusByPath[path] = StatusUnchanged;
            }
            else if (hasPrev && PathKey.Sha1Key(prevSha) == localSha)
            {
                // Local file is the untouched previous version: a normal update, not a conflict.
                result.StatusByPath[path] = StatusUpdate;
            }
            else
            {
                result.StatusByPath[path] = StatusModified;
                result.Conflicts.Add(new ConflictFileInfo
                {
                    Path = path,
                    Reason = "modified",
                    OldSha1 = localSha,
                    NewSha1 = newSha,
                });
            }

            var reuseFromLocal = hasPrev && PathKey.Sha1Key(prevSha) == newSha && localExists && localSha == newSha;
            if (reuseFromLocal)
                result.ReuseFromLocal.Add(f);
            else
                result.ToDownload.Add(f);
        }

        foreach (var kv in local)
        {
            var path = kv.Key;
            if (IsInternalPath(path)) continue;
            if (newPaths.Contains(path)) continue;
            result.StatusByPath[path] = StatusAdded;
            result.Conflicts.Add(new ConflictFileInfo
            {
                Path = path,
                Reason = "added",
                OldSha1 = PathKey.Sha1Key(kv.Value.Sha1),
                NewSha1 = null,
            });
        }

        result.Conflicts.Sort((a, b) => string.CompareOrdinal(a.Path, b.Path));
        return result;
    }
}

/// <summary>Scans local_dir for conflict detection and incremental reuse. Never follows reparse points.</summary>
public static class LocalScanner
{
    public static Dictionary<string, LocalFileInfo> Scan(string? localDir, Action<string>? log = null)
    {
        var result = new Dictionary<string, LocalFileInfo>(PathKey.Comparer);
        if (string.IsNullOrWhiteSpace(localDir)) return result;

        string root;
        try
        {
            root = Path.GetFullPath(localDir);
        }
        catch (Exception ex)
        {
            throw new ModException($"invalid local_dir '{localDir}': {ex.Message}", ErrorCodes.Path, ex);
        }
        if (!Directory.Exists(root)) return result;

        var stack = new Stack<string>();
        stack.Push(root);
        while (stack.Count > 0)
        {
            var dir = stack.Pop();
            string[] subDirs;
            string[] files;
            try
            {
                subDirs = Directory.GetDirectories(dir);
                files = Directory.GetFiles(dir);
            }
            catch (Exception ex)
            {
                throw new ModException($"cannot scan local_dir '{dir}': {ex.Message}", ErrorCodes.Io, ex);
            }

            foreach (var sub in subDirs)
            {
                var name = Path.GetFileName(sub);
                if (name.StartsWith(".rwmod", StringComparison.OrdinalIgnoreCase)) continue;
                if (PathSafety.IsReparsePoint(sub))
                {
                    log?.Invoke($"local scan: skipping reparse directory {sub}");
                    continue;
                }
                stack.Push(sub);
            }

            foreach (var file in files)
            {
                var name = Path.GetFileName(file);
                if (name.StartsWith(".rwmod", StringComparison.OrdinalIgnoreCase)) continue;
                if (PathSafety.IsReparsePoint(file))
                {
                    log?.Invoke($"local scan: skipping reparse file {file}");
                    continue;
                }
                var rel = Path.GetRelativePath(root, file).Replace('\\', '/');
                string sha1;
                long size;
                try
                {
                    size = new FileInfo(file).Length;
                    sha1 = Hashing.Sha1HexFile(file);
                }
                catch (Exception ex)
                {
                    throw new ModException($"cannot hash local file '{rel}': {ex.Message}", ErrorCodes.Io, ex);
                }
                result[rel] = new LocalFileInfo(rel, size, sha1);
            }
        }

        return result;
    }
}

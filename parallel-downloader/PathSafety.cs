namespace Rwmod.Parallel;

/// <summary>
/// Resolves manifest paths under an output directory and rejects anything that could escape it
/// (absolute paths, drive/stream specifiers, '..' segments, prefix tricks, case tricks).
/// </summary>
public static class PathSafety
{
    public static string NormalizeOutDir(string outDir)
    {
        var full = Path.GetFullPath(outDir);
        return Path.TrimEndingDirectorySeparator(full);
    }

    /// <summary>
    /// Validates <paramref name="manifestPath"/> and resolves it under <paramref name="outDir"/>.
    /// On success <paramref name="relativePath"/> uses forward slashes and <paramref name="fullPath"/> is absolute.
    /// </summary>
    public static bool TryResolveUnder(string outDir, string manifestPath, out string fullPath, out string relativePath,
        out string error)
    {
        fullPath = string.Empty;
        relativePath = string.Empty;
        error = string.Empty;

        if (string.IsNullOrWhiteSpace(manifestPath))
        {
            error = "empty path";
            return false;
        }

        if (manifestPath.IndexOf('\0') >= 0)
        {
            error = "nul character in path";
            return false;
        }

        // Drive letters ("C:\x"), drive-relative ("C:x") and NTFS alternate data streams ("a:b") all contain ':'.
        if (manifestPath.IndexOf(':') >= 0)
        {
            error = "drive or stream specifier in path";
            return false;
        }

        var normalized = manifestPath.Replace('\\', '/');
        if (normalized.StartsWith('/') || Path.IsPathRooted(manifestPath) || Path.IsPathRooted(normalized))
        {
            error = "absolute or rooted path";
            return false;
        }

        var segments = new List<string>();
        foreach (var raw in normalized.Split('/'))
        {
            if (raw.Length == 0 || raw == ".") continue;
            if (raw == "..")
            {
                error = "parent traversal segment '..'";
                return false;
            }
            // Windows strips trailing dots/spaces from names; catch ".. ", "...", ". ." style tricks as well.
            var trimmed = raw.TrimEnd(' ', '.');
            if (raw.Trim().Length == 0 || trimmed.Length == 0)
            {
                // A segment made only of dots/spaces (e.g. ".. ", "...") is never a legitimate manifest name.
                error = "invalid path segment";
                return false;
            }
            if (trimmed == "." || trimmed == "..")
            {
                error = "parent traversal segment '..'";
                return false;
            }
            segments.Add(raw);
        }

        if (segments.Count == 0)
        {
            error = "empty path";
            return false;
        }

        var outFull = NormalizeOutDir(outDir);
        var prefix = outFull.EndsWith(Path.DirectorySeparatorChar) ? outFull : outFull + Path.DirectorySeparatorChar;
        string combined;
        try
        {
            combined = Path.GetFullPath(Path.Combine(outFull, string.Join(Path.DirectorySeparatorChar, segments)));
        }
        catch (Exception ex)
        {
            error = $"invalid path: {ex.Message}";
            return false;
        }

        var comparison = OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal;
        if (!combined.StartsWith(prefix, comparison) || combined.Length <= prefix.Length)
        {
            error = "path escapes out_dir";
            return false;
        }

        fullPath = combined;
        relativePath = string.Join('/', segments);
        return true;
    }

    /// <summary>True when the path or any existing ancestor between <paramref name="outDir"/> and it is a reparse point (symlink/junction).</summary>
    public static bool IsReparseOnPath(string outDir, string fullPath)
    {
        var outFull = NormalizeOutDir(outDir);
        string relative;
        try
        {
            relative = Path.GetRelativePath(outFull, fullPath);
        }
        catch
        {
            return false;
        }
        if (relative.StartsWith("..", StringComparison.Ordinal) || Path.IsPathRooted(relative)) return true;

        var current = outFull;
        foreach (var part in relative.Split(Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries))
        {
            current = Path.Combine(current, part);
            try
            {
                var attrs = File.GetAttributes(current);
                if ((attrs & FileAttributes.ReparsePoint) != 0) return true;
            }
            catch (FileNotFoundException)
            {
                return false;
            }
            catch (DirectoryNotFoundException)
            {
                return false;
            }
            catch (IOException)
            {
                return false;
            }
            catch (UnauthorizedAccessException)
            {
                return false;
            }
        }
        return false;
    }

    public static bool IsReparsePoint(string path)
    {
        try
        {
            return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0;
        }
        catch
        {
            return false;
        }
    }

    /// <summary>Shortcut used by tests/callers that already hold a full path.</summary>
    public static string ResolveRelativeTo(string outDir, string relativeForwardSlash)
    {
        var native = relativeForwardSlash.Replace('/', Path.DirectorySeparatorChar);
        return Path.GetFullPath(Path.Combine(NormalizeOutDir(outDir), native));
    }
}

using System.Text.Json.Serialization;

namespace Rwmod.Parallel;

/// <summary>One stdin task line (frozen protocol v0.10, see .scratch/v010/BRIEF.md).</summary>
public sealed class TaskSpec
{
    public uint AppId { get; set; } = 294100;
    public int ConnectionsPerMod { get; set; } = 8;
    public int MaxTotalConnections { get; set; } = 16;
    public int MaxConcurrentMods { get; set; } = 2;
    public string CacheDir { get; set; } = string.Empty;
    public List<ModSpec> Mods { get; set; } = new();
}

public sealed class ModSpec
{
    public string WorkshopId { get; set; } = string.Empty;
    public string OutDir { get; set; } = string.Empty;
    public string? PrevManifest { get; set; }
    public string? LocalDir { get; set; }
}

/// <summary>Chunk entry stored inside .rwmod-manifest.json (frozen schema).</summary>
public sealed class ChunkEntry
{
    [JsonPropertyName("hash")] public string Hash { get; set; } = string.Empty;
    [JsonPropertyName("offset")] public long Offset { get; set; }
    [JsonPropertyName("compressed")] public long Compressed { get; set; }
    [JsonPropertyName("uncompressed")] public long Uncompressed { get; set; }
}

/// <summary>File entry stored inside .rwmod-manifest.json (frozen schema).</summary>
public sealed class ManifestFileEntry
{
    [JsonPropertyName("path")] public string Path { get; set; } = string.Empty;
    [JsonPropertyName("size")] public long Size { get; set; }
    [JsonPropertyName("sha1")] public string Sha1 { get; set; } = string.Empty;
    [JsonPropertyName("chunks")] public List<ChunkEntry> Chunks { get; set; } = new();
}

/// <summary>.rwmod-manifest.json document (frozen schema).</summary>
public sealed class ModManifest
{
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; set; } = string.Empty;
    [JsonPropertyName("manifest_id")] public string ManifestId { get; set; } = string.Empty;
    [JsonPropertyName("files")] public List<ManifestFileEntry> Files { get; set; } = new();

    /// <summary>Map of normalized path -> lowercase sha1. Used for prev-manifest lookups.</summary>
    public Dictionary<string, string> ToSha1Map()
    {
        var map = new Dictionary<string, string>(PathKey.Comparer);
        foreach (var f in Files)
        {
            if (string.IsNullOrEmpty(f.Path)) continue;
            map[PathKey.Normalize(f.Path)] = f.Sha1 ?? string.Empty;
        }
        return map;
    }
}

/// <summary>A command line that may arrive on stdin after the task line.</summary>
public sealed record StdinCommand(string Cmd, string WorkshopId)
{
    public const string Cancel = "cancel";
    public bool IsCancel => Cmd == Cancel;
    public bool IsCancelAll => Cmd == Cancel && WorkshopId == "all";
}

/// <summary>Path key helpers. Paths inside manifests/staging are compared case-insensitively on Windows.</summary>
public static class PathKey
{
    public static readonly StringComparer Comparer = StringComparer.OrdinalIgnoreCase;

    public static string Normalize(string path) => path.Replace('\\', '/');

    public static string Sha1Key(string? sha1) => (sha1 ?? string.Empty).Trim().ToLowerInvariant();

    public static bool Sha1Equals(string? a, string? b) =>
        string.Equals(Sha1Key(a), Sha1Key(b), StringComparison.Ordinal);
}

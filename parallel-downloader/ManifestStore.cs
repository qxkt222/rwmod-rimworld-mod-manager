using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;

namespace Rwmod.Parallel;

/// <summary>Reads/writes .rwmod-manifest.json (and prev manifests, same schema).</summary>
public static class ManifestStore
{
    public const string ManifestFileName = ".rwmod-manifest.json";

    public static readonly JsonSerializerOptions Options = new()
    {
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        WriteIndented = false,
        PropertyNameCaseInsensitive = true,
    };

    /// <summary>Writes the manifest atomically into outDir and returns the full path.</summary>
    public static string WriteManifest(string outDir, ModManifest manifest)
    {
        var outFull = Path.GetFullPath(outDir);
        Directory.CreateDirectory(outFull);
        var path = Path.Combine(outFull, ManifestFileName);
        var tmp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        var json = JsonSerializer.Serialize(manifest, Options);
        try
        {
            File.WriteAllText(tmp, json, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
            File.Move(tmp, path, overwrite: true);
        }
        catch
        {
            try { if (File.Exists(tmp)) File.Delete(tmp); } catch { /* best effort */ }
            throw;
        }
        return path;
    }

    public static ModManifest Read(string path)
    {
        var json = File.ReadAllText(path, Encoding.UTF8);
        var manifest = JsonSerializer.Deserialize<ModManifest>(json, Options)
                       ?? throw new InvalidDataException("manifest JSON is empty");
        manifest.Files ??= new List<ManifestFileEntry>();
        foreach (var f in manifest.Files)
        {
            f.Chunks ??= new List<ChunkEntry>();
            // Manifests written before the zero-byte fix kept Steam's placeholder
            // hash; normalise on read so prev-manifest diffing matches the real
            // (empty) local file instead of reporting a conflict.
            if (f.Size == 0) f.Sha1 = Hashing.EmptyFileSha1;
        }
        return manifest;
    }

    /// <summary>Reads prev_manifest; missing or corrupt prev manifests degrade to null (full download).</summary>
    public static ModManifest? TryReadPrev(string? path, Action<string>? log = null)
    {
        if (string.IsNullOrWhiteSpace(path)) return null;
        try
        {
            if (!File.Exists(path))
            {
                log?.Invoke($"prev manifest not found: {path}; treating as full download");
                return null;
            }
            return Read(path);
        }
        catch (Exception ex)
        {
            log?.Invoke($"prev manifest unreadable ({path}): {ex.Message}; treating as full download");
            return null;
        }
    }
}

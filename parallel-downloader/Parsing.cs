using System.Globalization;
using System.Text.Json;

namespace Rwmod.Parallel;

public sealed class TaskFormatException : Exception
{
    public TaskFormatException(string message) : base(message) { }
}

/// <summary>Parses the stdin task JSON and subsequent stdin commands.</summary>
public static class TaskParser
{
    public static TaskSpec ParseTask(string json)
    {
        if (string.IsNullOrWhiteSpace(json)) throw new TaskFormatException("empty task input");
        JsonDocument doc;
        try
        {
            doc = JsonDocument.Parse(json);
        }
        catch (JsonException ex)
        {
            throw new TaskFormatException($"invalid task JSON: {ex.Message}");
        }

        using (doc)
        {
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) throw new TaskFormatException("task must be a JSON object");

            var spec = new TaskSpec();
            if (root.TryGetProperty("app_id", out var appEl)) spec.AppId = ReadAppId(appEl);
            if (root.TryGetProperty("connections_per_mod", out var cpmEl))
                spec.ConnectionsPerMod = ReadPositiveInt(cpmEl, "connections_per_mod");
            if (root.TryGetProperty("max_total_connections", out var mtcEl))
                spec.MaxTotalConnections = ReadPositiveInt(mtcEl, "max_total_connections");
            if (root.TryGetProperty("max_concurrent_mods", out var mcmEl))
                spec.MaxConcurrentMods = ReadPositiveInt(mcmEl, "max_concurrent_mods");

            if (!root.TryGetProperty("cache_dir", out var cacheEl) || cacheEl.ValueKind != JsonValueKind.String ||
                string.IsNullOrWhiteSpace(cacheEl.GetString()))
                throw new TaskFormatException("cache_dir is required");
            spec.CacheDir = cacheEl.GetString()!;

            if (!root.TryGetProperty("mods", out var modsEl) || modsEl.ValueKind != JsonValueKind.Array)
                throw new TaskFormatException("mods must be an array");

            var index = 0;
            foreach (var m in modsEl.EnumerateArray())
            {
                if (m.ValueKind != JsonValueKind.Object) throw new TaskFormatException($"mods[{index}] must be an object");
                var mod = new ModSpec();
                if (!m.TryGetProperty("workshop_id", out var widEl) || !TryReadIdString(widEl, out var wid) || wid.Length == 0)
                    throw new TaskFormatException($"mods[{index}].workshop_id is required");
                mod.WorkshopId = wid;
                if (!m.TryGetProperty("out_dir", out var odEl) || odEl.ValueKind != JsonValueKind.String ||
                    string.IsNullOrWhiteSpace(odEl.GetString()))
                    throw new TaskFormatException($"mods[{index}].out_dir is required");
                mod.OutDir = odEl.GetString()!;
                mod.PrevManifest = ReadOptionalString(m, "prev_manifest", index);
                mod.LocalDir = ReadOptionalString(m, "local_dir", index);
                spec.Mods.Add(mod);
                index++;
            }

            return spec;
        }
    }

    /// <summary>Parses one stdin command line. Returns null for blank, unknown or malformed lines (they are ignored).</summary>
    public static StdinCommand? ParseCommand(string? line)
    {
        if (string.IsNullOrWhiteSpace(line)) return null;
        try
        {
            using var doc = JsonDocument.Parse(line);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return null;
            if (!root.TryGetProperty("cmd", out var cmdEl) || cmdEl.ValueKind != JsonValueKind.String) return null;
            var cmd = cmdEl.GetString();
            if (cmd != StdinCommand.Cancel) return null;
            if (!root.TryGetProperty("workshop_id", out var widEl) || !TryReadIdString(widEl, out var wid) || wid.Length == 0)
                return null;
            return new StdinCommand(cmd, wid);
        }
        catch (JsonException)
        {
            return null;
        }
    }

    private static uint ReadAppId(JsonElement el)
    {
        if (el.ValueKind != JsonValueKind.Number || !el.TryGetUInt32(out var v) || v == 0)
            throw new TaskFormatException("app_id must be a positive integer");
        return v;
    }

    private static int ReadPositiveInt(JsonElement el, string name)
    {
        if (el.ValueKind != JsonValueKind.Number || !el.TryGetInt32(out var v) || v < 1)
            throw new TaskFormatException($"{name} must be a positive integer");
        return v;
    }

    private static string? ReadOptionalString(JsonElement obj, string name, int index)
    {
        if (!obj.TryGetProperty(name, out var el) || el.ValueKind == JsonValueKind.Null) return null;
        if (el.ValueKind != JsonValueKind.String) throw new TaskFormatException($"mods[{index}].{name} must be a string or null");
        var s = el.GetString();
        return string.IsNullOrWhiteSpace(s) ? null : s;
    }

    private static bool TryReadIdString(JsonElement el, out string value)
    {
        if (el.ValueKind == JsonValueKind.String)
        {
            value = el.GetString() ?? string.Empty;
            return true;
        }
        if (el.ValueKind == JsonValueKind.Number)
        {
            value = el.GetRawText();
            return true;
        }
        value = string.Empty;
        return false;
    }
}

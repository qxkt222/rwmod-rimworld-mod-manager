using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Rwmod.Parallel;

/// <summary>Marker base type for all stdout events. Field names are frozen by the v0.10 protocol.</summary>
public abstract class EngineEvent
{
}

public sealed class ModStartEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "mod_start";
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; init; } = string.Empty;
    [JsonPropertyName("manifest_id")] public string ManifestId { get; init; } = string.Empty;
    [JsonPropertyName("files")] public int Files { get; init; }
    [JsonPropertyName("bytes")] public long Bytes { get; init; }
}

public sealed class ProgressEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "progress";
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; init; } = string.Empty;
    [JsonPropertyName("downloaded")] public long Downloaded { get; init; }
    [JsonPropertyName("total")] public long Total { get; init; }
    [JsonPropertyName("speed_bps")] public long SpeedBps { get; init; }
    [JsonPropertyName("chunks_done")] public int ChunksDone { get; init; }
    [JsonPropertyName("chunks_total")] public int ChunksTotal { get; init; }
}

public sealed class ConflictFileInfo
{
    [JsonPropertyName("path")] public string Path { get; init; } = string.Empty;
    [JsonPropertyName("reason")] public string Reason { get; init; } = string.Empty;
    [JsonPropertyName("old_sha1")] public string? OldSha1 { get; init; }
    [JsonPropertyName("new_sha1")] public string? NewSha1 { get; init; }
}

public sealed class ConflictEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "conflict";
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; init; } = string.Empty;
    [JsonPropertyName("files")] public List<ConflictFileInfo> Files { get; init; } = new();
}

public sealed class ManifestEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "manifest";
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; init; } = string.Empty;
    [JsonPropertyName("manifest_id")] public string ManifestId { get; init; } = string.Empty;
    [JsonPropertyName("manifest_path")] public string ManifestPath { get; init; } = string.Empty;
    [JsonPropertyName("files")] public int Files { get; init; }
    [JsonPropertyName("bytes")] public long Bytes { get; init; }
}

public sealed class ModDoneEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "mod_done";
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; init; } = string.Empty;
    [JsonPropertyName("ok")] public bool Ok { get; init; } = true;
    [JsonPropertyName("downloaded_bytes")] public long DownloadedBytes { get; init; }
    [JsonPropertyName("reused_bytes")] public long ReusedBytes { get; init; }
    [JsonPropertyName("conflicts")] public int Conflicts { get; init; }
}

public sealed class ModErrorEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "mod_error";
    [JsonPropertyName("workshop_id")] public string WorkshopId { get; init; } = string.Empty;
    [JsonPropertyName("error")] public string Error { get; init; } = string.Empty;
    [JsonPropertyName("code")] public string Code { get; init; } = ErrorCodes.Unknown;
}

public sealed class FatalEvent : EngineEvent
{
    [JsonPropertyName("event")] public string Event => "fatal";
    [JsonPropertyName("error")] public string Error { get; init; } = string.Empty;
}

/// <summary>Writes events as UTF-8 JSON lines (no BOM), one line per event, flushed immediately. Thread-safe.</summary>
public sealed class EventWriter
{
    public static readonly JsonSerializerOptions Options = new()
    {
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        WriteIndented = false,
        DefaultIgnoreCondition = JsonIgnoreCondition.Never,
    };

    private readonly Stream _stream;
    private readonly object _gate = new();

    public EventWriter(Stream stream)
    {
        _stream = stream;
    }

    public void Emit(EngineEvent ev)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(ev, ev.GetType(), Options);
        lock (_gate)
        {
            _stream.Write(bytes, 0, bytes.Length);
            _stream.WriteByte((byte)'\n');
            _stream.Flush();
        }
    }

    public static string Serialize(EngineEvent ev) => JsonSerializer.Serialize(ev, ev.GetType(), Options);
}

using System.Text;
using System.Text.Json;
using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class EventTests
{
    private static string[] PropertyNames(JsonElement el) =>
        el.EnumerateObject().Select(p => p.Name).ToArray();

    [Fact]
    public void ModStartEvent_FieldsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new ModStartEvent
        {
            WorkshopId = "3540066516",
            ManifestId = "123456789",
            Files = 123,
            Bytes = 456,
        }));
        var root = doc.RootElement;
        Assert.Equal(new[] { "event", "workshop_id", "manifest_id", "files", "bytes" }, PropertyNames(root));
        Assert.Equal("mod_start", root.GetProperty("event").GetString());
        Assert.Equal("3540066516", root.GetProperty("workshop_id").GetString());
        Assert.Equal("123456789", root.GetProperty("manifest_id").GetString());
        Assert.Equal(123, root.GetProperty("files").GetInt32());
        Assert.Equal(456, root.GetProperty("bytes").GetInt64());
    }

    [Fact]
    public void ProgressEvent_FieldsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new ProgressEvent
        {
            WorkshopId = "42",
            Downloaded = 100,
            Total = 200,
            SpeedBps = 50,
            ChunksDone = 3,
            ChunksTotal = 7,
        }));
        var root = doc.RootElement;
        Assert.Equal(new[] { "event", "workshop_id", "downloaded", "total", "speed_bps", "chunks_done", "chunks_total" },
            PropertyNames(root));
        Assert.Equal("progress", root.GetProperty("event").GetString());
        Assert.Equal(100, root.GetProperty("downloaded").GetInt64());
        Assert.Equal(200, root.GetProperty("total").GetInt64());
        Assert.Equal(50, root.GetProperty("speed_bps").GetInt64());
        Assert.Equal(3, root.GetProperty("chunks_done").GetInt32());
        Assert.Equal(7, root.GetProperty("chunks_total").GetInt32());
    }

    [Fact]
    public void ConflictEvent_FieldsAndNullsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new ConflictEvent
        {
            WorkshopId = "42",
            Files = new List<ConflictFileInfo>
            {
                new() { Path = "a/b.xml", Reason = "modified", OldSha1 = "old", NewSha1 = "new" },
                new() { Path = "extra.txt", Reason = "added", OldSha1 = "local", NewSha1 = null },
            },
        }));
        var root = doc.RootElement;
        Assert.Equal(new[] { "event", "workshop_id", "files" }, PropertyNames(root));
        Assert.Equal("conflict", root.GetProperty("event").GetString());
        Assert.Equal("42", root.GetProperty("workshop_id").GetString());
        var files = root.GetProperty("files");
        Assert.Equal(2, files.GetArrayLength());
        Assert.Equal(new[] { "path", "reason", "old_sha1", "new_sha1" }, PropertyNames(files[0]));
        Assert.Equal("a/b.xml", files[0].GetProperty("path").GetString());
        Assert.Equal("modified", files[0].GetProperty("reason").GetString());
        Assert.Equal("old", files[0].GetProperty("old_sha1").GetString());
        Assert.Equal("new", files[0].GetProperty("new_sha1").GetString());
        Assert.Equal(JsonValueKind.Null, files[1].GetProperty("new_sha1").ValueKind);
        Assert.Equal("local", files[1].GetProperty("old_sha1").GetString());
    }

    [Fact]
    public void ManifestEvent_FieldsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new ManifestEvent
        {
            WorkshopId = "42",
            ManifestId = "99",
            ManifestPath = "D:/staging/42/.rwmod-manifest.json",
            Files = 5,
            Bytes = 1000,
        }));
        var root = doc.RootElement;
        Assert.Equal(new[] { "event", "workshop_id", "manifest_id", "manifest_path", "files", "bytes" }, PropertyNames(root));
        Assert.Equal("manifest", root.GetProperty("event").GetString());
        Assert.Equal("D:/staging/42/.rwmod-manifest.json", root.GetProperty("manifest_path").GetString());
    }

    [Fact]
    public void ModDoneEvent_FieldsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new ModDoneEvent
        {
            WorkshopId = "42",
            Ok = true,
            DownloadedBytes = 10,
            ReusedBytes = 20,
            Conflicts = 2,
        }));
        var root = doc.RootElement;
        Assert.Equal(new[] { "event", "workshop_id", "ok", "downloaded_bytes", "reused_bytes", "conflicts" }, PropertyNames(root));
        Assert.Equal("mod_done", root.GetProperty("event").GetString());
        Assert.True(root.GetProperty("ok").GetBoolean());
        Assert.Equal(10, root.GetProperty("downloaded_bytes").GetInt64());
        Assert.Equal(20, root.GetProperty("reused_bytes").GetInt64());
        Assert.Equal(2, root.GetProperty("conflicts").GetInt32());
    }

    [Fact]
    public void ModErrorEvent_FieldsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new ModErrorEvent
        {
            WorkshopId = "42",
            Error = "boom",
            Code = ErrorCodes.Network,
        }));
        var root = doc.RootElement;
        Assert.Equal(new[] { "event", "workshop_id", "error", "code" }, PropertyNames(root));
        Assert.Equal("mod_error", root.GetProperty("event").GetString());
        Assert.Equal("boom", root.GetProperty("error").GetString());
        Assert.Equal("network", root.GetProperty("code").GetString());
    }

    [Fact]
    public void FatalEvent_FieldsMatchContract()
    {
        using var doc = JsonDocument.Parse(EventWriter.Serialize(new FatalEvent { Error = "login failed" }));
        Assert.Equal(new[] { "event", "error" }, PropertyNames(doc.RootElement));
        Assert.Equal("fatal", doc.RootElement.GetProperty("event").GetString());
        Assert.Equal("login failed", doc.RootElement.GetProperty("error").GetString());
    }

    [Fact]
    public void EventWriter_WritesUtf8NoBomNewlineTerminatedLinesAndKeepsUnicodeReadable()
    {
        using var stream = new MemoryStream();
        var writer = new EventWriter(stream);
        writer.Emit(new ModErrorEvent { WorkshopId = "1", Error = "中文错误", Code = ErrorCodes.Io });
        writer.Emit(new FatalEvent { Error = "x" });

        var bytes = stream.ToArray();
        Assert.False(bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF);
        Assert.Equal((byte)'\n', bytes[^1]);
        var text = Encoding.UTF8.GetString(bytes);
        var lines = text.Split('\n', StringSplitOptions.RemoveEmptyEntries);
        Assert.Equal(2, lines.Length);
        Assert.Contains("中文错误", lines[0]);
        using var doc = JsonDocument.Parse(lines[0]);
        Assert.Equal("中文错误", doc.RootElement.GetProperty("error").GetString());
    }

    [Fact]
    public void AllErrorCodesMatchFrozenSet()
    {
        Assert.Equal("network", ErrorCodes.Network);
        Assert.Equal("manifest", ErrorCodes.Manifest);
        Assert.Equal("verify", ErrorCodes.Verify);
        Assert.Equal("io", ErrorCodes.Io);
        Assert.Equal("path", ErrorCodes.Path);
        Assert.Equal("unknown", ErrorCodes.Unknown);
        Assert.Equal("cancelled", ErrorCodes.Cancelled);
    }
}

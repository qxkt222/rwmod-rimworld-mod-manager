using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class ParsingTests
{
    private const string FullTask = """
    {
      "app_id": 294100,
      "connections_per_mod": 8,
      "max_total_connections": 16,
      "max_concurrent_mods": 2,
      "cache_dir": "D:/tmp/.rwmod/chunk-cache",
      "mods": [
        {
          "workshop_id": "3540066516",
          "out_dir": "D:/tmp/.rwmod/staging/inst/3540066516",
          "prev_manifest": "D:/tmp/prev.json",
          "local_dir": "D:/RimWorld/Mods/FolderName"
        },
        {
          "workshop_id": "1234",
          "out_dir": "D:/tmp/out2",
          "prev_manifest": null
        }
      ]
    }
    """;

    [Fact]
    public void ParsesFullTask()
    {
        var spec = TaskParser.ParseTask(FullTask);
        Assert.Equal(294100u, spec.AppId);
        Assert.Equal(8, spec.ConnectionsPerMod);
        Assert.Equal(16, spec.MaxTotalConnections);
        Assert.Equal(2, spec.MaxConcurrentMods);
        Assert.Equal("D:/tmp/.rwmod/chunk-cache", spec.CacheDir);
        Assert.Equal(2, spec.Mods.Count);

        var m0 = spec.Mods[0];
        Assert.Equal("3540066516", m0.WorkshopId);
        Assert.Equal("D:/tmp/.rwmod/staging/inst/3540066516", m0.OutDir);
        Assert.Equal("D:/tmp/prev.json", m0.PrevManifest);
        Assert.Equal("D:/RimWorld/Mods/FolderName", m0.LocalDir);

        var m1 = spec.Mods[1];
        Assert.Equal("1234", m1.WorkshopId);
        Assert.Null(m1.PrevManifest);
        Assert.Null(m1.LocalDir);
    }

    [Fact]
    public void NumericFieldDefaultsApplied()
    {
        var spec = TaskParser.ParseTask("""{"cache_dir":"C:/c","mods":[]}""");
        Assert.Equal(294100u, spec.AppId);
        Assert.Equal(8, spec.ConnectionsPerMod);
        Assert.Equal(16, spec.MaxTotalConnections);
        Assert.Equal(2, spec.MaxConcurrentMods);
        Assert.Empty(spec.Mods);
    }

    [Fact]
    public void EmptyOrAbsentOptionalPathsBecomeNull()
    {
        var spec = TaskParser.ParseTask("""{"cache_dir":"C:/c","mods":[{"workshop_id":"1","out_dir":"C:/o","prev_manifest":"","local_dir":null}]}""");
        var mod = Assert.Single(spec.Mods);
        Assert.Null(mod.PrevManifest);
        Assert.Null(mod.LocalDir);
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData("not json")]
    [InlineData("[]")]
    [InlineData("{}")] // cache_dir + mods missing
    [InlineData("""{"cache_dir":"","mods":[]}""")]
    [InlineData("""{"cache_dir":"C:/c"}""")]
    [InlineData("""{"cache_dir":"C:/c","mods":{}}""")]
    [InlineData("""{"cache_dir":"C:/c","mods":[{"out_dir":"C:/o"}]}""")]
    [InlineData("""{"cache_dir":"C:/c","mods":[{"workshop_id":"1"}]}""")]
    [InlineData("""{"cache_dir":"C:/c","connections_per_mod":0,"mods":[]}""")]
    [InlineData("""{"cache_dir":"C:/c","max_total_connections":-1,"mods":[]}""")]
    [InlineData("""{"cache_dir":"C:/c","app_id":"294100","mods":[]}""")]
    [InlineData("""{"cache_dir":"C:/c","mods":[{"workshop_id":"1","out_dir":"C:/o","prev_manifest":123}]}""")]
    public void InvalidTaskThrowsTaskFormatException(string json)
    {
        Assert.Throws<TaskFormatException>(() => TaskParser.ParseTask(json));
    }

    [Fact]
    public void ParsesCancelCommandForSingleWorkshop()
    {
        var cmd = TaskParser.ParseCommand("""{"cmd":"cancel","workshop_id":"3540066516"}""");
        Assert.NotNull(cmd);
        Assert.Equal("cancel", cmd!.Cmd);
        Assert.Equal("3540066516", cmd.WorkshopId);
        Assert.True(cmd.IsCancel);
        Assert.False(cmd.IsCancelAll);
    }

    [Fact]
    public void ParsesCancelAllCommand()
    {
        var cmd = TaskParser.ParseCommand("""{"cmd":"cancel","workshop_id":"all"}""");
        Assert.NotNull(cmd);
        Assert.True(cmd!.IsCancel);
        Assert.True(cmd.IsCancelAll);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData("garbage")]
    [InlineData("[]")]
    [InlineData("""{"cmd":"unknown","workshop_id":"1"}""")]
    [InlineData("""{"cmd":"cancel"}""")]
    [InlineData("""{"cmd":"cancel","workshop_id":""}""")]
    [InlineData("""{"cmd":"cancel","workshop_id":null}""")]
    [InlineData("""{"workshop_id":"1"}""")]
    public void InvalidOrUnknownCommandsAreIgnored(string? line)
    {
        Assert.Null(TaskParser.ParseCommand(line));
    }
}

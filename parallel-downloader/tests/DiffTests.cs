using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class DiffTests
{
    private static ManifestFileEntry Entry(string path, string sha, long size = 10) =>
        new() { Path = path, Sha1 = sha, Size = size };

    private static Dictionary<string, LocalFileInfo> Local(params (string Path, string Sha)[] files)
    {
        var dict = new Dictionary<string, LocalFileInfo>(PathKey.Comparer);
        foreach (var (path, sha) in files) dict[path] = new LocalFileInfo(path, 10, sha);
        return dict;
    }

    private static Dictionary<string, string> Prev(params (string Path, string Sha)[] files)
    {
        var dict = new Dictionary<string, string>(PathKey.Comparer);
        foreach (var (path, sha) in files) dict[path] = sha;
        return dict;
    }

    [Fact]
    public void NoPrevNoLocal_AllMissing_DownloadAll()
    {
        var newFiles = new[] { Entry("a.txt", "aaaa"), Entry("b.txt", "bbbb") };
        var diff = DiffCalculator.Compute(newFiles, null, Local());

        Assert.Empty(diff.Conflicts);
        Assert.Equal(2, diff.ToDownload.Count);
        Assert.Empty(diff.ReuseFromLocal);
        Assert.Equal(DiffCalculator.StatusMissing, diff.StatusByPath["a.txt"]);
        Assert.Equal(DiffCalculator.StatusMissing, diff.StatusByPath["b.txt"]);
    }

    [Fact]
    public void LocalMissing_IsMissingNotConflict()
    {
        var newFiles = new[] { Entry("a.txt", "newsha") };
        var local = Local(("other.txt", "othersha"));
        var diff = DiffCalculator.Compute(newFiles, null, local);

        Assert.Equal(DiffCalculator.StatusMissing, diff.StatusByPath["a.txt"]);
        Assert.Single(diff.Conflicts);
        Assert.Equal("added", diff.Conflicts[0].Reason);
        Assert.Equal("other.txt", diff.Conflicts[0].Path);
    }

    [Fact]
    public void LocalSameAsNew_UnchangedAndNotConflict()
    {
        var newFiles = new[] { Entry("a.txt", "same") };
        var diff = DiffCalculator.Compute(newFiles, null, Local(("a.txt", "same")));

        Assert.Empty(diff.Conflicts);
        Assert.Equal(DiffCalculator.StatusUnchanged, diff.StatusByPath["a.txt"]);
        Assert.Single(diff.ToDownload); // first install without prev manifest: still materialized (cache may skip network)
        Assert.Empty(diff.ReuseFromLocal);
    }

    [Fact]
    public void LocalDifferent_NoPrev_IsModifiedConflict()
    {
        var newFiles = new[] { Entry("a.txt", "newsha") };
        var diff = DiffCalculator.Compute(newFiles, null, Local(("a.txt", "localsha")));

        var conflict = Assert.Single(diff.Conflicts);
        Assert.Equal("a.txt", conflict.Path);
        Assert.Equal("modified", conflict.Reason);
        Assert.Equal("localsha", conflict.OldSha1);
        Assert.Equal("newsha", conflict.NewSha1);
        Assert.Equal(DiffCalculator.StatusModified, diff.StatusByPath["a.txt"]);
        // Modified files are still downloaded to staging.
        Assert.Single(diff.ToDownload);
    }

    [Fact]
    public void LocalDifferent_PrevMatchesLocal_IsNormalUpdate_NotConflict()
    {
        var newFiles = new[] { Entry("a.txt", "newsha") };
        var diff = DiffCalculator.Compute(newFiles, Prev(("a.txt", "oldsha")), Local(("a.txt", "oldsha")));

        Assert.Empty(diff.Conflicts);
        Assert.Equal(DiffCalculator.StatusUpdate, diff.StatusByPath["a.txt"]);
        Assert.Single(diff.ToDownload);
    }

    [Fact]
    public void LocalDifferent_PrevMatchesNew_LocalWasEdited_IsModifiedConflict()
    {
        var newFiles = new[] { Entry("a.txt", "newsha") };
        var diff = DiffCalculator.Compute(newFiles, Prev(("a.txt", "newsha")), Local(("a.txt", "edited")));

        var conflict = Assert.Single(diff.Conflicts);
        Assert.Equal("modified", conflict.Reason);
        Assert.Equal("edited", conflict.OldSha1);
        Assert.Equal("newsha", conflict.NewSha1);
    }

    [Fact]
    public void LocalDifferent_PrevLacksPath_IsModifiedConflict()
    {
        var newFiles = new[] { Entry("a.txt", "newsha") };
        var diff = DiffCalculator.Compute(newFiles, Prev(("other.txt", "x")), Local(("a.txt", "localsha")));

        var conflict = Assert.Single(diff.Conflicts);
        Assert.Equal("modified", conflict.Reason);
        Assert.Equal("localsha", conflict.OldSha1);
        Assert.Equal("newsha", conflict.NewSha1);
    }

    [Fact]
    public void LocalDifferent_PrevDiffersFromBoth_IsModifiedConflict()
    {
        var newFiles = new[] { Entry("a.txt", "newsha") };
        var diff = DiffCalculator.Compute(newFiles, Prev(("a.txt", "older")), Local(("a.txt", "localsha")));

        var conflict = Assert.Single(diff.Conflicts);
        Assert.Equal("modified", conflict.Reason);
    }

    [Fact]
    public void LocalExtraFiles_AreAddedConflicts()
    {
        var newFiles = new[] { Entry("a.txt", "shaA") };
        var local = Local(("a.txt", "shaA"), ("extra.txt", "shaE"), ("Sub/extra2.txt", "shaE2"));
        var diff = DiffCalculator.Compute(newFiles, null, local);

        Assert.Equal(2, diff.Conflicts.Count);
        Assert.All(diff.Conflicts, c =>
        {
            Assert.Equal("added", c.Reason);
            Assert.Null(c.NewSha1);
            Assert.NotNull(c.OldSha1);
        });
        Assert.Equal(new[] { "Sub/extra2.txt", "extra.txt" }, diff.Conflicts.Select(c => c.Path).ToArray());
        Assert.Equal(DiffCalculator.StatusAdded, diff.StatusByPath["extra.txt"]);
        Assert.Equal("shae2", diff.Conflicts.Single(c => c.Path == "Sub/extra2.txt").OldSha1);
    }

    [Fact]
    public void InternalRwmodFilesInLocalDir_AreNotAddedConflicts()
    {
        var newFiles = new[] { Entry("a.txt", "shaA") };
        var local = Local(("a.txt", "shaA"), (".rwmod-manifest.json", "m"), (".rwmod-prev.json", "p"), ("Sub/.rwmod-cache", "c"));
        var diff = DiffCalculator.Compute(newFiles, null, local);

        Assert.Empty(diff.Conflicts);
        Assert.False(diff.StatusByPath.ContainsKey(".rwmod-manifest.json"));
    }

    [Fact]
    public void PrevHasSamePathAndSha_LocalMatches_ReusesFromLocal()
    {
        var newFiles = new[] { Entry("a.txt", "same"), Entry("b.txt", "newB") };
        var prev = Prev(("a.txt", "same"), ("b.txt", "oldB"));
        var local = Local(("a.txt", "same"), ("b.txt", "oldB"));
        var diff = DiffCalculator.Compute(newFiles, prev, local);

        Assert.Empty(diff.Conflicts); // b.txt is a pristine old version -> normal update
        var reused = Assert.Single(diff.ReuseFromLocal);
        Assert.Equal("a.txt", reused.Path);
        var download = Assert.Single(diff.ToDownload);
        Assert.Equal("b.txt", download.Path);
        Assert.Equal(DiffCalculator.StatusUnchanged, diff.StatusByPath["a.txt"]);
        Assert.Equal(DiffCalculator.StatusUpdate, diff.StatusByPath["b.txt"]);
    }

    [Fact]
    public void PrevSameAsNew_LocalMissing_DoesNotReuse_Downloads()
    {
        var newFiles = new[] { Entry("a.txt", "same") };
        var diff = DiffCalculator.Compute(newFiles, Prev(("a.txt", "same")), Local());

        Assert.Empty(diff.ReuseFromLocal);
        Assert.Single(diff.ToDownload);
        Assert.Equal(DiffCalculator.StatusMissing, diff.StatusByPath["a.txt"]);
    }

    [Fact]
    public void PrevAbsent_LocalMatchesNew_DoesNotReuseFromLocal()
    {
        var newFiles = new[] { Entry("a.txt", "same") };
        var diff = DiffCalculator.Compute(newFiles, null, Local(("a.txt", "same")));

        Assert.Empty(diff.ReuseFromLocal);
        Assert.Single(diff.ToDownload);
    }

    [Fact]
    public void PrevSameAsNew_LocalEdited_DownloadsAndConflicts()
    {
        var newFiles = new[] { Entry("a.txt", "same") };
        var diff = DiffCalculator.Compute(newFiles, Prev(("a.txt", "same")), Local(("a.txt", "edited")));

        Assert.Empty(diff.ReuseFromLocal);
        Assert.Single(diff.ToDownload);
        var conflict = Assert.Single(diff.Conflicts);
        Assert.Equal("modified", conflict.Reason);
    }

    [Fact]
    public void PathKeysAreCaseInsensitiveAndBackslashNormalized()
    {
        var newFiles = new[] { Entry("Data/About.xml", "same") };
        var local = new Dictionary<string, LocalFileInfo>(PathKey.Comparer)
        {
            ["data\\about.xml"] = new LocalFileInfo("data/about.xml", 10, "same"),
        };
        var prev = new Dictionary<string, string>(PathKey.Comparer) { ["Data/About.xml"] = "same" };
        var diff = DiffCalculator.Compute(newFiles, prev, local);

        Assert.Empty(diff.Conflicts);
        Assert.Single(diff.ReuseFromLocal);
        Assert.Equal(DiffCalculator.StatusUnchanged, diff.StatusByPath["Data/About.xml"]);
    }

    [Fact]
    public void ManifestToSha1MapNormalizesPaths()
    {
        var manifest = new ModManifest
        {
            WorkshopId = "1",
            ManifestId = "2",
            Files = new List<ManifestFileEntry> { new() { Path = @"A\B.txt", Sha1 = "ABC", Size = 1 } },
        };
        var map = manifest.ToSha1Map();
        Assert.True(map.ContainsKey("A/B.txt"));
        Assert.Equal("ABC", map["a/b.txt"]);
    }
}

using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class PathSafetyTests
{
    private static readonly string OutDir = Path.Combine(Path.GetTempPath(), "rwmod-path-tests", "Out");

    [Theory]
    [InlineData("About/About.xml")]
    [InlineData("a/b/c.txt")]
    [InlineData("Data\\Languages\\ChineseSimplified\\Keyed.xml")] // backslashes are separators, not escapes
    [InlineData("single.txt")]
    [InlineData("./Data/About.xml")] // harmless "." segment is normalized away
    public void AcceptsRelativePathsInsideOutDir(string manifestPath)
    {
        var ok = PathSafety.TryResolveUnder(OutDir, manifestPath, out var full, out var rel, out var error);
        Assert.True(ok, error);
        Assert.Equal(string.Empty, error);
        Assert.StartsWith(PathSafety.NormalizeOutDir(OutDir) + Path.DirectorySeparatorChar, full);
        Assert.DoesNotContain('\\', rel);
        Assert.DoesNotContain("..", rel);
    }

    [Fact]
    public void BackslashPathResolvesToNativePathAndForwardSlashRelative()
    {
        var ok = PathSafety.TryResolveUnder(OutDir, @"Data\Sub\file.txt", out var full, out var rel, out _);
        Assert.True(ok);
        Assert.Equal("Data/Sub/file.txt", rel);
        Assert.Equal(Path.Combine(PathSafety.NormalizeOutDir(OutDir), "Data", "Sub", "file.txt"), full);
    }

    [Theory]
    [InlineData("../evil.txt")]
    [InlineData("..\\evil.txt")]
    [InlineData("a/../../evil.txt")]
    [InlineData("a\\..\\..\\evil.txt")]
    [InlineData("a/../b.txt")] // any '..' segment is rejected, even if it would stay inside
    [InlineData("..")]
    [InlineData(".. ")]
    [InlineData(".../evil.txt")]
    public void RejectsParentTraversal(string manifestPath)
    {
        Assert.False(PathSafety.TryResolveUnder(OutDir, manifestPath, out _, out _, out var error));
        Assert.NotEqual(string.Empty, error);
    }

    [Theory]
    [InlineData("C:\\Windows\\System32\\evil.dll")]
    [InlineData("C:/Windows/evil.dll")]
    [InlineData("c:evil.txt")]
    [InlineData("\\\\server\\share\\evil.txt")]
    [InlineData("//server/share/evil.txt")]
    [InlineData("/etc/passwd")]
    [InlineData("\\etc\\passwd")]
    public void RejectsAbsolutePathsAndDriveSpecifiers(string manifestPath)
    {
        Assert.False(PathSafety.TryResolveUnder(OutDir, manifestPath, out _, out _, out var error));
        Assert.NotEqual(string.Empty, error);
    }

    [Fact]
    public void RejectsNtfsAlternateDataStreams()
    {
        Assert.False(PathSafety.TryResolveUnder(OutDir, "file.txt:hidden", out _, out _, out var error));
        Assert.Contains("specifier", error);
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData(".")]
    [InlineData("./")]
    public void RejectsEmptyOrCurrentDirOnly(string manifestPath)
    {
        Assert.False(PathSafety.TryResolveUnder(OutDir, manifestPath, out _, out _, out _));
    }

    [Fact]
    public void RejectsNulCharacter()
    {
        Assert.False(PathSafety.TryResolveUnder(OutDir, "a\0b.txt", out _, out _, out _));
    }

    [Fact]
    public void SiblingDirectoryWithSharedPrefixIsNotInsideOutDir()
    {
        // Classic prefix bug: OutEvil must not count as being under Out.
        var ok = PathSafety.TryResolveUnder(OutDir, "..\\OutEvil\\x.txt", out _, out _, out _);
        Assert.False(ok);
    }

    [Fact]
    public void PrefixAndCaseHandling()
    {
        // out_dir given with different casing and trailing separator still resolves inside it.
        var upper = OutDir.ToUpperInvariant();
        var ok = PathSafety.TryResolveUnder(upper + Path.DirectorySeparatorChar, "Sub/File.TXT", out var full, out var rel, out var error);
        Assert.True(ok, error);
        Assert.Equal("Sub/File.TXT", rel);
        Assert.StartsWith(PathSafety.NormalizeOutDir(OutDir) + Path.DirectorySeparatorChar, full, StringComparison.OrdinalIgnoreCase);

        // A different drive-letter casing in the output directory is still honoured.
        if (OutDir.Length > 2 && OutDir[1] == ':')
        {
            var lowerDrive = char.ToLowerInvariant(OutDir[0]) + OutDir[1..];
            var ok2 = PathSafety.TryResolveUnder(lowerDrive, "a/b.txt", out _, out var rel2, out var err2);
            Assert.True(ok2, err2);
            Assert.Equal("a/b.txt", rel2);
        }
    }

    [Fact]
    public void ForwardSlashAndBackslashRelativePathsAreEquivalent()
    {
        Assert.True(PathSafety.TryResolveUnder(OutDir, "A/B/c.txt", out var fullA, out var relA, out _));
        Assert.True(PathSafety.TryResolveUnder(OutDir, @"A\B\c.txt", out var fullB, out var relB, out _));
        Assert.Equal(relA, relB);
        Assert.Equal(fullA, fullB, ignoreCase: true);
    }

    [Fact]
    public void NormalizeOutDirTrimsTrailingSeparator()
    {
        var normalized = PathSafety.NormalizeOutDir(OutDir + Path.DirectorySeparatorChar);
        Assert.DoesNotContain(Path.DirectorySeparatorChar + "Out" + Path.DirectorySeparatorChar + Path.DirectorySeparatorChar, normalized);
        Assert.False(normalized.EndsWith(Path.DirectorySeparatorChar.ToString()));
    }

    [Fact]
    public void IsReparseOnPathIsFalseForMissingAndNormalPaths()
    {
        using var tmp = new TempDir();
        var outDir = tmp.Combine("out");
        Directory.CreateDirectory(outDir);
        File.WriteAllText(tmp.Combine("out", "plain.txt"), "x");
        Assert.False(PathSafety.IsReparseOnPath(outDir, tmp.Combine("out", "plain.txt")));
        Assert.False(PathSafety.IsReparseOnPath(outDir, tmp.Combine("out", "missing", "file.txt")));
    }
}

using System.Security.Cryptography;

namespace Rwmod.Parallel;

public static class Hashing
{
    private const string HexLower = "0123456789abcdef";

    public static string BytesToHex(ReadOnlySpan<byte> bytes)
    {
        if (bytes.Length == 0) return string.Empty;
        var chars = new char[bytes.Length * 2];
        for (var i = 0; i < bytes.Length; i++)
        {
            chars[i * 2] = HexLower[bytes[i] >> 4];
            chars[i * 2 + 1] = HexLower[bytes[i] & 0x0F];
        }
        return new string(chars);
    }

    /// <summary>SHA-1 of an empty byte sequence (da39a3ee…).</summary>
    public static readonly string EmptyFileSha1 = Sha1Hex(ReadOnlySpan<byte>.Empty);

    public static string Sha1Hex(ReadOnlySpan<byte> data) => BytesToHex(SHA1.HashData(data));

    public static string Sha1HexFile(string path)
    {
        using var fs = new FileStream(
            path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 1 << 16, FileOptions.SequentialScan);
        return BytesToHex(SHA1.HashData(fs));
    }

    /// <summary>True when the string is exactly <paramref name="length"/> hex characters (lowercase or uppercase).</summary>
    public static bool IsHex(string? s, int length = 40)
    {
        if (s == null || s.Length != length) return false;
        foreach (var c in s)
        {
            var ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            if (!ok) return false;
        }
        return true;
    }
}

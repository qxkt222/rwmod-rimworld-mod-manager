using SteamKit2;

namespace Rwmod.Parallel;

/// <summary>Error codes carried by mod_error events (frozen by BRIEF + cancel command).</summary>
public static class ErrorCodes
{
    public const string Network = "network";
    public const string Manifest = "manifest";
    public const string Verify = "verify";
    public const string Io = "io";
    public const string Path = "path";
    public const string Unknown = "unknown";
    public const string Cancelled = "cancelled";
}

/// <summary>Per-mod failure with an explicit protocol error code.</summary>
public sealed class ModException : Exception
{
    public string Code { get; }

    public ModException(string message, string code, Exception? inner = null) : base(message, inner)
    {
        Code = code;
    }
}

/// <summary>Internal signal: the mod was cancelled via stdin (emits mod_error code=cancelled).</summary>
public sealed class ModCancelledException : Exception
{
    public ModCancelledException() : base("cancelled") { }
}

public static class ExceptionClassifier
{
    public static string Classify(Exception ex) => ex switch
    {
        ModException me => me.Code,
        ModCancelledException => ErrorCodes.Cancelled,
        OperationCanceledException => ErrorCodes.Cancelled,
        SteamKitWebRequestException => ErrorCodes.Network,
        HttpRequestException => ErrorCodes.Network,
        IOException => ErrorCodes.Io,
        UnauthorizedAccessException => ErrorCodes.Io,
        _ => ErrorCodes.Unknown,
    };
}

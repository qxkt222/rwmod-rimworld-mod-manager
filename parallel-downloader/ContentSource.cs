namespace Rwmod.Parallel;

/// <summary>Result of resolving workshop_id -> manifest id (hcontent_file) via Steam Web API.</summary>
public sealed record ManifestIdResult(string? ManifestId, string? Error, string? ErrorCode)
{
    public bool Ok => ManifestId != null;

    public static ManifestIdResult Success(string manifestId) => new(manifestId, null, null);

    public static ManifestIdResult Fail(string error, string code) => new(null, error, code);
}

/// <summary>Resolves workshop ids to manifest ids (production: WorkshopClient; tests: fake).</summary>
public interface IWorkshopMetadata
{
    Task<IReadOnlyDictionary<string, ManifestIdResult>> GetManifestIdsAsync(IReadOnlyList<string> workshopIds, CancellationToken ct);
}

/// <summary>Opens a manifest session per mod (production: SteamContentSource; tests: fake).</summary>
public interface IContentSource
{
    Task<IContentSession> OpenModAsync(ModSpec mod, string manifestId, CancellationToken ct);
}

/// <summary>Per-mod manifest + chunk download handle.</summary>
public interface IContentSession : IDisposable
{
    /// <summary>Non-directory manifest files. Paths may use '/' or '\\' (engine normalizes and validates them).</summary>
    IReadOnlyList<ManifestFileEntry> Files { get; }

    long TotalBytes { get; }

    /// <summary>Downloads one chunk into buffer and returns the number of decompressed bytes written.</summary>
    Task<int> DownloadChunkAsync(ChunkEntry chunk, byte[] buffer, CancellationToken ct);
}

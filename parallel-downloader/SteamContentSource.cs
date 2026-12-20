using System.Collections.Concurrent;
using System.Net;
using SteamKit2;
using SteamKit2.CDN;

namespace Rwmod.Parallel;

/// <summary>
/// Production IContentSource backed by a connected SteamSession.
/// Handles manifest request codes, CDN auth tokens (403 refresh), and failover across up to 2 alternate servers.
/// </summary>
public sealed class SteamContentSource : IContentSource
{
    private const int MaxServerAttempts = 3; // initial server + up to 2 alternates
    private static readonly TimeSpan RequestTimeout = TimeSpan.FromSeconds(60);
    private static readonly TimeSpan TokenTimeout = TimeSpan.FromSeconds(20);
    private static readonly TimeSpan RequestCodeTimeout = TimeSpan.FromSeconds(30);

    private readonly SteamSession _session;
    private readonly uint _appId;
    private readonly Action<string> _log;
    private readonly Client _cdn;
    private readonly ConcurrentDictionary<string, string> _tokens = new(StringComparer.OrdinalIgnoreCase);
    private readonly SemaphoreSlim _tokenGate = new(1, 1);
    private int _preferredServer;

    public SteamContentSource(SteamSession session, uint appId, Action<string> log)
    {
        _session = session;
        _appId = appId;
        _log = log;
        _cdn = new Client(session.Client);
    }

    public async Task<IContentSession> OpenModAsync(ModSpec mod, string manifestId, CancellationToken ct)
    {
        if (!ulong.TryParse(manifestId, out var manifestIdValue) || manifestIdValue == 0)
            throw new ModException($"invalid manifest id '{manifestId}'", ErrorCodes.Manifest);

        ulong reqCode;
        try
        {
            reqCode = await _session.Content
                .GetManifestRequestCode(_session.DepotId, _appId, manifestIdValue, "public")
                .WaitAsync(RequestCodeTimeout, ct);
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (TimeoutException)
        {
            throw new ModException($"GetManifestRequestCode timed out for manifest {manifestId}", ErrorCodes.Network);
        }
        catch (Exception ex)
        {
            throw new ModException($"GetManifestRequestCode failed for manifest {manifestId}: {ex.Message}", ErrorCodes.Network, ex);
        }

        var manifest = await DownloadManifestWithFailoverAsync(manifestIdValue, reqCode, ct);
        _log($"[{mod.WorkshopId}] manifest {manifestId} loaded: reqCode={reqCode} files={manifest.Files?.Count ?? 0}");
        return BuildSession(manifest);
    }

    private SteamContentSession BuildSession(DepotManifest manifest)
    {
        var entries = new List<ManifestFileEntry>();
        var chunkData = new Dictionary<string, DepotManifest.ChunkData>(StringComparer.OrdinalIgnoreCase);

        foreach (var file in manifest.Files ?? new List<DepotManifest.FileData>())
        {
            // Skipped entries: Directory and Symlink flags (path safety handled by the engine for the rest).
            if (file.Flags.HasFlag(EDepotFileFlag.Directory)) continue;
            if (file.Flags.HasFlag(EDepotFileFlag.Symlink)) continue;

            var entry = new ManifestFileEntry
            {
                Path = (file.FileName ?? string.Empty).Replace('\\', '/'),
                Size = (long)file.TotalSize,
                Sha1 = Hashing.BytesToHex(file.FileHash ?? Array.Empty<byte>()),
                Chunks = new List<ChunkEntry>(),
            };

            if (file.Chunks != null)
            {
                foreach (var c in file.Chunks)
                {
                    var hash = Hashing.BytesToHex(c.ChunkID ?? Array.Empty<byte>());
                    entry.Chunks.Add(new ChunkEntry
                    {
                        Hash = hash,
                        Offset = (long)c.Offset,
                        Compressed = c.CompressedLength,
                        Uncompressed = c.UncompressedLength,
                    });
                    if (hash.Length > 0 && !chunkData.ContainsKey(hash)) chunkData[hash] = c;
                }
                entry.Chunks.Sort((a, b) => a.Offset.CompareTo(b.Offset));
            }

            entries.Add(entry);
        }

        var totalBytes = entries.Sum(e => e.Size);
        return new SteamContentSession(this, entries, chunkData, totalBytes, _log);
    }

    private async Task<DepotManifest> DownloadManifestWithFailoverAsync(ulong manifestId, ulong reqCode, CancellationToken ct)
    {
        var servers = _session.Servers;
        var start = Volatile.Read(ref _preferredServer);
        var attempts = Math.Min(MaxServerAttempts, servers.Count);
        Exception? last = null;

        for (var a = 0; a < attempts; a++)
        {
            var idx = (start + a) % servers.Count;
            var server = servers[idx];
            try
            {
                var manifest = await DownloadManifestOnServerAsync(manifestId, reqCode, server, ct);
                Volatile.Write(ref _preferredServer, idx);
                return manifest;
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception ex)
            {
                last = ex;
                _log($"manifest {manifestId} failed on {server.Host}:{server.Port} ({ex.Message})");
            }
        }

        throw new ModException($"manifest {manifestId} download failed: {last?.Message}", ErrorCodes.Network, last);
    }

    private async Task<DepotManifest> DownloadManifestOnServerAsync(ulong manifestId, ulong reqCode, Server server,
        CancellationToken ct)
    {
        var token = await GetCdnTokenAsync(server.Host ?? string.Empty, forceRefresh: false, ct);
        try
        {
            return await _cdn.DownloadManifestAsync(_session.DepotId, manifestId, reqCode, server, _session.DepotKey, null, token)
                .WaitAsync(RequestTimeout, ct);
        }
        catch (SteamKitWebRequestException ex) when (ex.StatusCode == HttpStatusCode.Forbidden)
        {
            _log($"manifest {manifestId} got 403 on {server.Host}; refreshing CDN auth token");
            token = await GetCdnTokenAsync(server.Host ?? string.Empty, forceRefresh: true, ct);
            return await _cdn.DownloadManifestAsync(_session.DepotId, manifestId, reqCode, server, _session.DepotKey, null, token)
                .WaitAsync(RequestTimeout, ct);
        }
    }

    private async Task<int> DownloadChunkWithFailoverAsync(DepotManifest.ChunkData chunkData, byte[] buffer,
        CancellationToken ct)
    {
        var servers = _session.Servers;
        var start = Volatile.Read(ref _preferredServer);
        var attempts = Math.Min(MaxServerAttempts, servers.Count);
        Exception? last = null;

        for (var a = 0; a < attempts; a++)
        {
            var idx = (start + a) % servers.Count;
            var server = servers[idx];
            try
            {
                var written = await DownloadChunkOnServerAsync(chunkData, buffer, server, ct);
                if (written > 0)
                {
                    if (idx != Volatile.Read(ref _preferredServer)) Volatile.Write(ref _preferredServer, idx);
                    return written;
                }
                last = new IOException("chunk download returned 0 bytes");
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception ex)
            {
                last = ex;
                _log($"chunk {Hashing.BytesToHex(chunkData.ChunkID)} failed on {server.Host}:{server.Port} ({ex.Message})");
            }
        }

        throw new ModException($"chunk download failed: {last?.Message}", ErrorCodes.Network, last);
    }

    private async Task<int> DownloadChunkOnServerAsync(DepotManifest.ChunkData chunkData, byte[] buffer, Server server,
        CancellationToken ct)
    {
        var token = await GetCdnTokenAsync(server.Host ?? string.Empty, forceRefresh: false, ct);
        try
        {
            return await _cdn.DownloadDepotChunkAsync(_session.DepotId, chunkData, server, buffer, _session.DepotKey, null, token)
                .WaitAsync(RequestTimeout, ct);
        }
        catch (SteamKitWebRequestException ex) when (ex.StatusCode == HttpStatusCode.Forbidden)
        {
            _log($"chunk got 403 on {server.Host}; refreshing CDN auth token");
            token = await GetCdnTokenAsync(server.Host ?? string.Empty, forceRefresh: true, ct);
            return await _cdn.DownloadDepotChunkAsync(_session.DepotId, chunkData, server, buffer, _session.DepotKey, null, token)
                .WaitAsync(RequestTimeout, ct);
        }
    }

    private async Task<string?> GetCdnTokenAsync(string host, bool forceRefresh, CancellationToken ct)
    {
        if (!forceRefresh && _tokens.TryGetValue(host, out var cached)) return cached;

        await _tokenGate.WaitAsync(ct);
        try
        {
            if (!forceRefresh && _tokens.TryGetValue(host, out cached)) return cached;
            try
            {
                var auth = await _session.Content.GetCDNAuthToken(_appId, _session.DepotId, host).WaitAsync(TokenTimeout, ct);
                if (auth.Result == EResult.OK && !string.IsNullOrEmpty(auth.Token))
                {
                    _tokens[host] = auth.Token;
                    return auth.Token;
                }
                _log($"GetCDNAuthToken for {host} returned {auth.Result}");
                return null;
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception ex)
            {
                _log($"GetCDNAuthToken for {host} failed: {ex.Message}");
                return null;
            }
        }
        finally
        {
            _tokenGate.Release();
        }
    }

    private sealed class SteamContentSession : IContentSession
    {
        private readonly SteamContentSource _source;
        private readonly Dictionary<string, DepotManifest.ChunkData> _chunkData;
        private readonly Action<string> _log;

        public IReadOnlyList<ManifestFileEntry> Files { get; }
        public long TotalBytes { get; }

        public SteamContentSession(SteamContentSource source, List<ManifestFileEntry> files,
            Dictionary<string, DepotManifest.ChunkData> chunkData, long totalBytes, Action<string> log)
        {
            _source = source;
            Files = files;
            _chunkData = chunkData;
            TotalBytes = totalBytes;
            _log = log;
        }

        public Task<int> DownloadChunkAsync(ChunkEntry chunk, byte[] buffer, CancellationToken ct)
        {
            if (!_chunkData.TryGetValue(chunk.Hash, out var data))
            {
                _log($"chunk {chunk.Hash} missing from manifest chunk table");
                return Task.FromException<int>(new ModException($"unknown chunk {chunk.Hash}", ErrorCodes.Manifest));
            }
            return _source.DownloadChunkWithFailoverAsync(data, buffer, ct);
        }

        public void Dispose()
        {
            // Per-session state only; the shared SteamSession stays alive for all mods.
        }
    }
}

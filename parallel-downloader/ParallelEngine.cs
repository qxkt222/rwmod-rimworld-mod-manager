using Microsoft.Win32.SafeHandles;

namespace Rwmod.Parallel;

public sealed class ModRunResult
{
    public string WorkshopId { get; init; } = string.Empty;
    public bool Ok { get; init; }
    public bool Cancelled { get; init; }
    public long DownloadedBytes { get; init; }
    public long ReusedBytes { get; init; }
    public int Conflicts { get; init; }
    public string? Error { get; init; }
    public string? Code { get; init; }
}

/// <summary>
/// Orchestrates all mods of one task: shared connection/chunk semaphores, per-mod cancellation,
/// manifest fetch, path validation, diff/conflict detection, incremental local reuse,
/// chunk cache + 3-attempt downloads, file-level SHA-1 verification (one retry), manifest write, events.
/// </summary>
public sealed class ParallelEngine
{
    private sealed class FileAccounting
    {
        public long NetworkBytes;
        public long ReusedBytes;
    }

    private sealed class ChunkWork
    {
        public required ManifestFileEntry File { get; init; }
        public required ChunkEntry Chunk { get; init; }
        public required SafeFileHandle Handle { get; init; }
        public required bool BypassCache { get; init; }
        public required FileAccounting Accounting { get; init; }
    }

    private readonly EventWriter _events;
    private readonly Action<string> _log;
    private readonly IWorkshopMetadata _metadata;
    private readonly IContentSource _content;
    private readonly Func<DateTime> _utcNow;

    private readonly object _cancelGate = new();
    private readonly Dictionary<string, CancellationTokenSource> _modCts = new(StringComparer.Ordinal);
    private readonly HashSet<string> _cancelledIds = new(StringComparer.Ordinal);
    private bool _cancelAll;

    private TaskSpec _spec = new();
    private ChunkCache _cache = null!;
    private SemaphoreSlim _globalConnections = new(1);
    private SemaphoreSlim _modSlots = new(1);

    public ParallelEngine(EventWriter events, Action<string> log, IWorkshopMetadata metadata, IContentSource content,
        Func<DateTime>? utcNow = null)
    {
        _events = events;
        _log = log;
        _metadata = metadata;
        _content = content;
        _utcNow = utcNow ?? (() => DateTime.UtcNow);
    }

    /// <summary>Thread-safe; called from the stdin command thread. workshopId == "all" cancels every mod.</summary>
    public void RequestCancel(string workshopId)
    {
        if (string.IsNullOrWhiteSpace(workshopId)) return;
        lock (_cancelGate)
        {
            if (workshopId == "all")
            {
                _cancelAll = true;
                foreach (var cts in _modCts.Values)
                {
                    try { cts.Cancel(); } catch { /* already disposed/cancelled */ }
                }
            }
            else
            {
                _cancelledIds.Add(workshopId);
                if (_modCts.TryGetValue(workshopId, out var cts))
                {
                    try { cts.Cancel(); } catch { /* already disposed/cancelled */ }
                }
            }
        }
    }

    public async Task<List<ModRunResult>> RunAsync(TaskSpec spec, CancellationToken ct = default)
    {
        _spec = spec;
        _cache = new ChunkCache(spec.CacheDir, _log);
        _globalConnections = new SemaphoreSlim(Math.Max(1, spec.MaxTotalConnections), Math.Max(1, spec.MaxTotalConnections));
        _modSlots = new SemaphoreSlim(Math.Max(1, spec.MaxConcurrentMods), Math.Max(1, spec.MaxConcurrentMods));

        try
        {
            var deleted = ChunkCache.Cleanup(spec.CacheDir, _utcNow(), TimeSpan.FromDays(7), _log);
            if (deleted > 0) _log($"chunk cache cleanup removed {deleted} file(s) older than 7 days");
        }
        catch (Exception ex)
        {
            _log($"chunk cache cleanup failed (ignored): {ex.Message}");
        }

        if (spec.Mods.Count == 0) return new List<ModRunResult>();

        IReadOnlyDictionary<string, ManifestIdResult> ids;
        try
        {
            ids = await _metadata.GetManifestIdsAsync(spec.Mods.Select(m => m.WorkshopId).ToList(), ct);
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            _log($"manifest id lookup failed: {ex.Message}");
            var failed = new Dictionary<string, ManifestIdResult>(StringComparer.Ordinal);
            foreach (var m in spec.Mods)
                failed[m.WorkshopId] = ManifestIdResult.Fail($"manifest id lookup failed: {ex.Message}", ErrorCodes.Network);
            ids = failed;
        }

        try
        {
            var tasks = spec.Mods.Select(m => RunOneModAsync(m, ids)).ToList();
            var results = await Task.WhenAll(tasks);
            return results.ToList();
        }
        finally
        {
            lock (_cancelGate)
            {
                foreach (var cts in _modCts.Values)
                {
                    try { cts.Dispose(); } catch { /* ignore */ }
                }
                _modCts.Clear();
            }
        }
    }

    private CancellationTokenSource GetOrCreateModCts(string workshopId)
    {
        lock (_cancelGate)
        {
            if (!_modCts.TryGetValue(workshopId, out var cts))
            {
                cts = new CancellationTokenSource();
                _modCts[workshopId] = cts;
                if (_cancelAll || _cancelledIds.Contains(workshopId)) cts.Cancel();
            }
            return cts;
        }
    }

    private async Task<ModRunResult> RunOneModAsync(ModSpec mod, IReadOnlyDictionary<string, ManifestIdResult> ids)
    {
        var cts = GetOrCreateModCts(mod.WorkshopId);
        var ct = cts.Token;
        var slotHeld = false;
        try
        {
            if (ct.IsCancellationRequested) return EmitCancelled(mod);

            if (!ids.TryGetValue(mod.WorkshopId, out var idRes) || !idRes.Ok || string.IsNullOrEmpty(idRes.ManifestId))
            {
                if (ct.IsCancellationRequested) return EmitCancelled(mod);
                var code = idRes?.ErrorCode ?? ErrorCodes.Manifest;
                var error = idRes?.Error ?? $"no manifest id for {mod.WorkshopId}";
                return EmitError(mod, error, code);
            }

            try
            {
                await _modSlots.WaitAsync(ct).ConfigureAwait(false);
                slotHeld = true;
            }
            catch (OperationCanceledException)
            {
                return EmitCancelled(mod);
            }
            if (ct.IsCancellationRequested) return EmitCancelled(mod);

            IContentSession session;
            try
            {
                session = await _content.OpenModAsync(mod, idRes.ManifestId!, ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                return EmitCancelled(mod);
            }
            catch (ModCancelledException)
            {
                return EmitCancelled(mod);
            }
            catch (Exception ex)
            {
                if (ct.IsCancellationRequested) return EmitCancelled(mod);
                return EmitError(mod, SafeMessage(ex), ExceptionClassifier.Classify(ex));
            }

            using (session)
            {
                try
                {
                    return await ProcessModAsync(mod, idRes.ManifestId!, session, ct).ConfigureAwait(false);
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    return EmitCancelled(mod);
                }
                catch (ModCancelledException)
                {
                    return EmitCancelled(mod);
                }
                catch (Exception ex)
                {
                    if (ct.IsCancellationRequested) return EmitCancelled(mod);
                    return EmitError(mod, SafeMessage(ex), ExceptionClassifier.Classify(ex));
                }
            }
        }
        finally
        {
            if (slotHeld) _modSlots.Release();
        }
    }

    private async Task<ModRunResult> ProcessModAsync(ModSpec mod, string manifestId, IContentSession session,
        CancellationToken ct)
    {
        string outDirFull;
        try
        {
            outDirFull = PathSafety.NormalizeOutDir(mod.OutDir);
        }
        catch (Exception ex)
        {
            throw new ModException($"invalid out_dir '{mod.OutDir}': {ex.Message}", ErrorCodes.Path, ex);
        }

        // 1. Validate paths; skip reparse points on disk; Directory/Symlink entries were already dropped by the source.
        var manifestEntries = new List<ManifestFileEntry>();
        var workEntries = new List<ManifestFileEntry>();
        var targetPathByPath = new Dictionary<string, string>(PathKey.Comparer);
        var seenPaths = new HashSet<string>(PathKey.Comparer);

        foreach (var raw in session.Files)
        {
            var rawPath = raw.Path ?? string.Empty;
            if (!PathSafety.TryResolveUnder(outDirFull, rawPath, out var fullPath, out var relPath, out var pathError))
                throw new ModException($"unsafe manifest path '{rawPath}': {pathError}", ErrorCodes.Path);
            if (!seenPaths.Add(relPath))
                throw new ModException($"duplicate manifest path '{relPath}'", ErrorCodes.Manifest);

            var entry = new ManifestFileEntry
            {
                Path = relPath,
                Size = raw.Size,
                Sha1 = raw.Sha1 ?? string.Empty,
                Chunks = raw.Chunks ?? new List<ChunkEntry>(),
            };
            // Steam depot manifests carry a placeholder hash for zero-byte files
            // (not sha1("")), so the on-disk empty file would never verify and
            // re-downloading cannot produce different bytes. Use the real
            // empty-file hash so verification and local diffing both match.
            if (entry.Size == 0) entry.Sha1 = Hashing.EmptyFileSha1;
            manifestEntries.Add(entry);

            if (PathSafety.IsReparseOnPath(outDirFull, fullPath))
            {
                _log($"[{mod.WorkshopId}] skipping reparse-point path '{relPath}'");
                continue;
            }

            ValidateEntry(entry);
            workEntries.Add(entry);
            targetPathByPath[relPath] = fullPath;
        }

        var totalBytes = manifestEntries.Sum(e => e.Size);
        _events.Emit(new ModStartEvent
        {
            WorkshopId = mod.WorkshopId,
            ManifestId = manifestId,
            Files = manifestEntries.Count,
            Bytes = totalBytes,
        });

        try
        {
            Directory.CreateDirectory(outDirFull);
        }
        catch (Exception ex)
        {
            throw new ModException($"cannot create out_dir '{outDirFull}': {ex.Message}", ErrorCodes.Io, ex);
        }

        // 2. Local scan + diff + conflicts.
        var localFiles = LocalScanner.Scan(mod.LocalDir, _log);
        var prevManifest = ManifestStore.TryReadPrev(mod.PrevManifest, _log);
        var prevShaMap = prevManifest?.ToSha1Map();
        var diff = DiffCalculator.Compute(workEntries, prevShaMap, localFiles);
        if (diff.Conflicts.Count > 0)
        {
            _events.Emit(new ConflictEvent { WorkshopId = mod.WorkshopId, Files = diff.Conflicts });
        }

        var accounting = new Dictionary<string, FileAccounting>(PathKey.Comparer);
        foreach (var f in workEntries) accounting[f.Path] = new FileAccounting();

        // 3. Incremental reuse: copy unchanged files straight from local_dir.
        var needDownload = new List<ManifestFileEntry>(diff.ToDownload);
        long copiedBytes = 0;
        foreach (var f in diff.ReuseFromLocal)
        {
            ct.ThrowIfCancellationRequested();
            try
            {
                var localRoot = Path.GetFullPath(mod.LocalDir!);
                var src = Path.Combine(localRoot, f.Path.Replace('/', Path.DirectorySeparatorChar));
                var dst = targetPathByPath[f.Path];
                Directory.CreateDirectory(Path.GetDirectoryName(dst)!);
                File.Copy(src, dst, overwrite: true);
                accounting[f.Path].ReusedBytes = f.Size;
                copiedBytes += f.Size;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                _log($"[{mod.WorkshopId}] incremental copy of '{f.Path}' failed ({ex.Message}); downloading instead");
                needDownload.Add(f);
            }
        }

        var chunksTotal = needDownload.Sum(f => f.Chunks.Count);
        var tracker = new ProgressTracker(_events, mod.WorkshopId, totalBytes, chunksTotal, _utcNow);
        if (copiedBytes > 0) tracker.AddBytes(copiedBytes, 0);

        // 4. Download chunks into staged files (cache hits count as reused bytes).
        await DownloadEntriesAsync(session, needDownload, targetPathByPath, accounting, tracker, bypassCache: false, ct).ConfigureAwait(false);

        // 5. File-level SHA-1 verification; mismatch -> re-download that file once (bypassing cache) and re-verify.
        var failedFiles = new List<ManifestFileEntry>();
        foreach (var f in workEntries)
        {
            ct.ThrowIfCancellationRequested();
            if (!VerifyFile(f, targetPathByPath[f.Path])) failedFiles.Add(f);
        }
        if (failedFiles.Count > 0)
        {
            _log($"[{mod.WorkshopId}] file verification failed for {failedFiles.Count} file(s); re-downloading once");
            foreach (var f in failedFiles)
            {
                // A failed verification disqualifies previously "reused" bytes (cache/local copy);
                // bytes already fetched from the network stay counted as downloaded.
                accounting[f.Path].ReusedBytes = 0;
            }
            await DownloadEntriesAsync(session, failedFiles, targetPathByPath, accounting, tracker, bypassCache: true, ct).ConfigureAwait(false);
            foreach (var f in failedFiles)
            {
                ct.ThrowIfCancellationRequested();
                if (!VerifyFile(f, targetPathByPath[f.Path]))
                    throw new ModException($"sha1 mismatch for '{f.Path}' after re-download", ErrorCodes.Verify);
            }
        }

        var downloadedBytes = workEntries.Sum(f => accounting[f.Path].NetworkBytes);
        var reusedBytes = workEntries.Sum(f => accounting[f.Path].ReusedBytes);

        // 6. Write .rwmod-manifest.json, emit manifest + final progress + mod_done.
        var modManifest = new ModManifest
        {
            WorkshopId = mod.WorkshopId,
            ManifestId = manifestId,
            Files = manifestEntries,
        };
        string manifestFsPath;
        try
        {
            manifestFsPath = ManifestStore.WriteManifest(outDirFull, modManifest);
        }
        catch (Exception ex)
        {
            throw new ModException($"cannot write manifest file: {ex.Message}", ErrorCodes.Io, ex);
        }
        _ = manifestFsPath;

        var manifestEventPath = outDirFull.Replace('\\', '/').TrimEnd('/') + "/" + ManifestStore.ManifestFileName;
        tracker.EmitFinal();
        _events.Emit(new ManifestEvent
        {
            WorkshopId = mod.WorkshopId,
            ManifestId = manifestId,
            ManifestPath = manifestEventPath,
            Files = manifestEntries.Count,
            Bytes = totalBytes,
        });
        _events.Emit(new ModDoneEvent
        {
            WorkshopId = mod.WorkshopId,
            Ok = true,
            DownloadedBytes = downloadedBytes,
            ReusedBytes = reusedBytes,
            Conflicts = diff.Conflicts.Count,
        });
        _log($"[{mod.WorkshopId}] done: files={workEntries.Count} downloaded={downloadedBytes} reused={reusedBytes} conflicts={diff.Conflicts.Count}");

        return new ModRunResult
        {
            WorkshopId = mod.WorkshopId,
            Ok = true,
            DownloadedBytes = downloadedBytes,
            ReusedBytes = reusedBytes,
            Conflicts = diff.Conflicts.Count,
        };
    }

    private static void ValidateEntry(ManifestFileEntry entry)
    {
        if (entry.Size < 0) throw new ModException($"negative size for '{entry.Path}'", ErrorCodes.Manifest);
        if (!Hashing.IsHex(entry.Sha1, 40)) throw new ModException($"invalid sha1 for '{entry.Path}'", ErrorCodes.Manifest);
        foreach (var c in entry.Chunks)
        {
            if (!ChunkCache.IsValidHash(c.Hash))
                throw new ModException($"invalid chunk hash for '{entry.Path}'", ErrorCodes.Manifest);
            if (c.Offset < 0 || c.Uncompressed < 0 || c.Uncompressed > int.MaxValue)
                throw new ModException($"invalid chunk range for '{entry.Path}'", ErrorCodes.Manifest);
            if (c.Offset + c.Uncompressed > entry.Size)
                throw new ModException($"chunk out of bounds for '{entry.Path}'", ErrorCodes.Manifest);
        }
    }

    private async Task DownloadEntriesAsync(IContentSession session, List<ManifestFileEntry> entries,
        Dictionary<string, string> targetPathByPath, Dictionary<string, FileAccounting> accounting,
        ProgressTracker tracker, bool bypassCache, CancellationToken ct)
    {
        if (entries.Count == 0) return;
        ct.ThrowIfCancellationRequested();

        var handles = new List<SafeFileHandle>();
        var items = new List<ChunkWork>();
        try
        {
            foreach (var f in entries)
            {
                var full = targetPathByPath[f.Path];
                SafeFileHandle handle;
                try
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(full)!);
                    handle = File.OpenHandle(full, FileMode.Create, FileAccess.Write, FileShare.ReadWrite);
                    RandomAccess.SetLength(handle, f.Size);
                }
                catch (Exception ex)
                {
                    throw new ModException($"cannot open output file '{f.Path}': {ex.Message}", ErrorCodes.Io, ex);
                }
                handles.Add(handle);
                foreach (var c in f.Chunks)
                {
                    items.Add(new ChunkWork
                    {
                        File = f,
                        Chunk = c,
                        Handle = handle,
                        BypassCache = bypassCache,
                        Accounting = accounting[f.Path],
                    });
                }
            }

            if (items.Count == 0) return;

            using var runCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            Exception? firstError = null;
            var nextIndex = -1;
            var workerCount = Math.Min(Math.Max(1, _spec.ConnectionsPerMod), items.Count);
            var workers = new List<Task>(workerCount);
            for (var w = 0; w < workerCount; w++)
            {
                workers.Add(Task.Run(async () =>
                {
                    while (true)
                    {
                        var i = Interlocked.Increment(ref nextIndex);
                        if (i >= items.Count) break;
                        if (runCts.IsCancellationRequested) break;
                        var item = items[i];
                        try
                        {
                            await _globalConnections.WaitAsync(runCts.Token).ConfigureAwait(false);
                            try
                            {
                                if (runCts.IsCancellationRequested) break;
                                await ProcessChunkAsync(session, item, tracker, runCts.Token).ConfigureAwait(false);
                            }
                            finally
                            {
                                _globalConnections.Release();
                            }
                        }
                        catch (OperationCanceledException)
                        {
                            break;
                        }
                        catch (Exception ex)
                        {
                            Interlocked.CompareExchange(ref firstError, ex, null);
                            try { runCts.Cancel(); } catch { /* ignore */ }
                            break;
                        }
                    }
                }));
            }

            await Task.WhenAll(workers).ConfigureAwait(false);

            if (firstError != null)
            {
                if (ct.IsCancellationRequested) throw new ModCancelledException();
                if (firstError is ModException) throw firstError;
                throw new ModException(SafeMessage(firstError), ExceptionClassifier.Classify(firstError), firstError);
            }
            if (ct.IsCancellationRequested) throw new ModCancelledException();
        }
        finally
        {
            foreach (var h in handles)
            {
                try { h.Dispose(); } catch { /* ignore */ }
            }
        }
    }

    private async Task ProcessChunkAsync(IContentSession session, ChunkWork item, ProgressTracker tracker, CancellationToken ct)
    {
        var chunk = item.Chunk;
        var hash = chunk.Hash;
        var written = 0;
        var fromCache = false;

        var gate = _cache.GetLock(hash);
        await gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            if (!item.BypassCache && _cache.TryRead(hash, chunk.Uncompressed, out var cached))
            {
                written = cached.Length;
                RandomAccess.Write(item.Handle, cached, chunk.Offset);
                fromCache = true;
            }
            else
            {
                var buf = new byte[Math.Max(1, (int)chunk.Uncompressed)];
                Exception? last = null;
                for (var attempt = 0; attempt < 3; attempt++)
                {
                    ct.ThrowIfCancellationRequested();
                    try
                    {
                        var n = await session.DownloadChunkAsync(chunk, buf, ct).ConfigureAwait(false);
                        if (n <= 0) throw new IOException("chunk download returned 0 bytes");
                        written = n;
                        last = null;
                        break;
                    }
                    catch (OperationCanceledException)
                    {
                        throw;
                    }
                    catch (Exception ex)
                    {
                        last = ex;
                        _log($"chunk {hash} attempt {attempt + 1}/3 failed: {ex.Message}");
                        if (attempt < 2) await Task.Delay(200 * (attempt + 1), ct).ConfigureAwait(false);
                    }
                }
                if (last != null)
                    throw new ModException($"chunk {hash} failed after 3 attempts: {last.Message}", ErrorCodes.Network, last);
                if (written > buf.Length || written < 0)
                    throw new ModException($"chunk {hash} returned invalid length {written}", ErrorCodes.Unknown);

                _cache.Write(hash, buf, written);
                WriteToHandle(item.Handle, buf, written, chunk.Offset);
            }
        }
        finally
        {
            gate.Release();
        }

        var acc = item.Accounting;
        if (fromCache) Interlocked.Add(ref acc.ReusedBytes, written);
        else Interlocked.Add(ref acc.NetworkBytes, written);
        tracker.AddBytes(written, 1);
    }

    private static void WriteToHandle(SafeFileHandle handle, byte[] data, int length, long offset)
    {
        RandomAccess.Write(handle, data.AsSpan(0, length), offset);
    }

    private static bool VerifyFile(ManifestFileEntry f, string fullPath)
    {
        try
        {
            if (!File.Exists(fullPath)) return false;
            if (f.Size == 0) return new FileInfo(fullPath).Length == 0;
            var actual = Hashing.Sha1HexFile(fullPath);
            return PathKey.Sha1Equals(actual, f.Sha1);
        }
        catch
        {
            return false;
        }
    }

    private ModRunResult EmitError(ModSpec mod, string error, string code)
    {
        _log($"[{mod.WorkshopId}] mod_error ({code}): {error}");
        _events.Emit(new ModErrorEvent { WorkshopId = mod.WorkshopId, Error = error, Code = code });
        return new ModRunResult { WorkshopId = mod.WorkshopId, Ok = false, Error = error, Code = code };
    }

    private ModRunResult EmitCancelled(ModSpec mod)
    {
        _log($"[{mod.WorkshopId}] cancelled");
        _events.Emit(new ModErrorEvent { WorkshopId = mod.WorkshopId, Error = "cancelled", Code = ErrorCodes.Cancelled });
        return new ModRunResult
        {
            WorkshopId = mod.WorkshopId,
            Ok = false,
            Cancelled = true,
            Error = "cancelled",
            Code = ErrorCodes.Cancelled,
        };
    }

    private static string SafeMessage(Exception ex) =>
        string.IsNullOrWhiteSpace(ex.Message) ? ex.GetType().Name : ex.Message;
}

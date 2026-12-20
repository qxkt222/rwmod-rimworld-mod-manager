namespace Rwmod.Parallel;

/// <summary>
/// Per-mod progress throttling + sliding-window speed estimation.
/// Emits a progress event when at least 200ms or 512KB passed since the last emission,
/// and always emits one final event with downloaded == total.
/// </summary>
public sealed class ProgressTracker
{
    public const long ThrottleBytes = 512 * 1024;
    public const double ThrottleMs = 200.0;
    public static readonly TimeSpan SpeedWindow = TimeSpan.FromSeconds(3);

    private readonly EventWriter _events;
    private readonly string _workshopId;
    private readonly long _totalBytes;
    private readonly int _chunksTotal;
    private readonly Func<DateTime> _utcNow;
    private readonly object _gate = new();
    private readonly Queue<(DateTime Time, long Bytes)> _samples = new();

    private long _doneBytes;
    private int _chunksDone;
    private DateTime _lastEmit = DateTime.MinValue;
    private long _lastEmitBytes;
    private bool _finalEmitted;

    public ProgressTracker(EventWriter events, string workshopId, long totalBytes, int chunksTotal, Func<DateTime> utcNow)
    {
        _events = events;
        _workshopId = workshopId;
        _totalBytes = Math.Max(0, totalBytes);
        _chunksTotal = Math.Max(0, chunksTotal);
        _utcNow = utcNow;
        _samples.Enqueue((utcNow(), 0));
    }

    public long TotalBytes => _totalBytes;
    public int ChunksTotal => _chunksTotal;
    public int EmittedCount { get; private set; }

    /// <summary>Call after a chunk (or locally copied file bytes) has been materialized.</summary>
    public void AddBytes(long bytes, int chunks)
    {
        lock (_gate)
        {
            if (_finalEmitted) return;
            var now = _utcNow();
            _doneBytes += Math.Max(0, bytes);
            _chunksDone += Math.Max(0, chunks);
            _samples.Enqueue((now, _doneBytes));

            var first = _lastEmit == DateTime.MinValue;
            var dueToBytes = _doneBytes - _lastEmitBytes >= ThrottleBytes;
            var dueToTime = !first && (now - _lastEmit).TotalMilliseconds >= ThrottleMs;
            if (first || dueToBytes || dueToTime)
            {
                _lastEmit = now;
                _lastEmitBytes = _doneBytes;
                EmitLocked(now, _doneBytes, _chunksDone);
            }
        }
    }

    /// <summary>Forces the final progress event: downloaded == total, chunks_done == chunks_total.</summary>
    public void EmitFinal()
    {
        lock (_gate)
        {
            if (_finalEmitted) return;
            _finalEmitted = true;
            var now = _utcNow();
            _samples.Enqueue((now, _doneBytes));
            _lastEmit = now;
            _lastEmitBytes = _doneBytes;
            EmitLocked(now, _totalBytes, _chunksTotal);
        }
    }

    private long ComputeSpeedLocked(DateTime now, long currentBytes)
    {
        var cutoff = now - SpeedWindow;
        while (_samples.Count > 1 && _samples.Peek().Time < cutoff)
            _samples.Dequeue();
        var oldest = _samples.Peek();
        var elapsed = (now - oldest.Time).TotalSeconds;
        var delta = currentBytes - oldest.Bytes;
        if (elapsed <= 0.001 || delta <= 0) return 0;
        return (long)Math.Round(delta / elapsed);
    }

    private void EmitLocked(DateTime now, long downloaded, int chunksDone)
    {
        EmittedCount++;
        if (!_finalEmitted)
        {
            downloaded = Math.Min(downloaded, _totalBytes);
            chunksDone = Math.Min(chunksDone, _chunksTotal);
        }
        _events.Emit(new ProgressEvent
        {
            WorkshopId = _workshopId,
            Downloaded = downloaded,
            Total = _totalBytes,
            SpeedBps = ComputeSpeedLocked(now, _doneBytes),
            ChunksDone = chunksDone,
            ChunksTotal = _chunksTotal,
        });
    }
}

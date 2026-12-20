using System.Text.Json;
using Rwmod.Parallel;
using Xunit;

namespace Rwmod.Parallel.Tests;

public class ProgressTrackerTests
{
    [Fact]
    public void ThrottlesByTimeAndBytes_ThenFinalForcesTotal()
    {
        using var stream = new MemoryStream();
        var events = new EventWriter(stream);
        var now = new DateTime(2026, 12, 20, 0, 0, 0, DateTimeKind.Utc);
        var tracker = new ProgressTracker(events, "42", totalBytes: 10_000_000, chunksTotal: 20, utcNow: () => now);

        tracker.AddBytes(100, 1); // first emission is immediate
        Assert.Equal(1, tracker.EmittedCount);

        now = now.AddMilliseconds(50);
        tracker.AddBytes(100, 1); // neither 200ms nor 512KB elapsed -> suppressed
        Assert.Equal(1, tracker.EmittedCount);

        now = now.AddMilliseconds(50);
        tracker.AddBytes(100, 1); // 100ms since last, 200 bytes -> suppressed
        Assert.Equal(1, tracker.EmittedCount);

        tracker.AddBytes(512 * 1024, 1); // >= 512KB delta -> emit
        Assert.Equal(2, tracker.EmittedCount);

        now = now.AddMilliseconds(250);
        tracker.AddBytes(10, 1); // >= 200ms -> emit
        Assert.Equal(3, tracker.EmittedCount);

        tracker.EmitFinal();
        tracker.EmitFinal(); // idempotent
        Assert.Equal(4, tracker.EmittedCount);

        var parsed = TestData.ParseEvents(stream);
        Assert.Equal(4, parsed.Count);
        Assert.All(parsed, e => Assert.Equal("progress", e.GetProperty("event").GetString()));
        var final = parsed[^1];
        Assert.Equal(10_000_000, final.GetProperty("downloaded").GetInt64());
        Assert.Equal(10_000_000, final.GetProperty("total").GetInt64());
        Assert.Equal(20, final.GetProperty("chunks_done").GetInt32());
        Assert.Equal(20, final.GetProperty("chunks_total").GetInt32());
    }

    [Fact]
    public void SpeedIsEstimatedOverSlidingWindow()
    {
        using var stream = new MemoryStream();
        var events = new EventWriter(stream);
        var now = new DateTime(2026, 12, 20, 0, 0, 0, DateTimeKind.Utc);
        var tracker = new ProgressTracker(events, "42", totalBytes: 10_000_000, chunksTotal: 100, utcNow: () => now);

        now = now.AddSeconds(1);
        tracker.AddBytes(1_000_000, 1); // first emission: 1MB in 1s -> ~1,000,000 B/s
        var first = TestData.ParseEvents(stream)[0];
        var speed = first.GetProperty("speed_bps").GetInt64();
        Assert.InRange(speed, 900_000, 1_100_000);

        // After an idle gap longer than the window, speed drops back to ~0 for the new sample window.
        now = now.AddSeconds(10);
        tracker.AddBytes(10, 1);
        tracker.EmitFinal();
        var final = TestData.ParseEvents(stream)[^1];
        Assert.True(final.GetProperty("speed_bps").GetInt64() >= 0);
    }

    [Fact]
    public void IntermediateProgressNeverExceedsTotal()
    {
        using var stream = new MemoryStream();
        var events = new EventWriter(stream);
        var now = new DateTime(2026, 12, 20, 0, 0, 0, DateTimeKind.Utc);
        var tracker = new ProgressTracker(events, "42", totalBytes: 1000, chunksTotal: 2, utcNow: () => now);
        tracker.AddBytes(900, 1);
        tracker.AddBytes(900, 1); // e.g. retry bytes beyond total
        var parsed = TestData.ParseEvents(stream);
        Assert.All(parsed, e => Assert.True(e.GetProperty("downloaded").GetInt64() <= 1000));
    }
}

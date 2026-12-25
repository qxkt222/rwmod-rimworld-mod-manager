using System.Text;

namespace Rwmod.Parallel;

/// <summary>
/// Entry point. Normal mode: stdin line 1 = task JSON, later lines = commands; stdout = event JSON lines only;
/// stderr = free-form logs. --selftest runs offline internal checks and prints one JSON line.
/// </summary>
public static class Program
{
    public const string Version = "0.10.1";

    public static async Task<int> Main(string[] args)
    {
        if (args.Any(a => string.Equals(a, "--selftest", StringComparison.OrdinalIgnoreCase)))
            return await SelfTest.RunAsync().ConfigureAwait(false);

        var err = new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false)) { AutoFlush = true };
        void Log(string msg)
        {
            try { err.WriteLine($"[rwmod-parallel] {msg}"); } catch { /* ignore */ }
        }

        try { ProxyEnv.Clear(); } catch { /* ignore */ }

        var events = new EventWriter(Console.OpenStandardOutput());
        var stdin = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false), detectEncodingFromByteOrderMarks: true);

        string? firstLine;
        try
        {
            firstLine = stdin.ReadLine();
        }
        catch (Exception ex)
        {
            events.Emit(new FatalEvent { Error = $"cannot read stdin: {ex.Message}" });
            return 1;
        }
        if (firstLine == null)
        {
            events.Emit(new FatalEvent { Error = "empty task input (stdin closed)" });
            return 1;
        }

        TaskSpec spec;
        try
        {
            spec = TaskParser.ParseTask(firstLine);
        }
        catch (Exception ex)
        {
            Log($"invalid task: {ex.Message}");
            events.Emit(new FatalEvent { Error = $"invalid task: {ex.Message}" });
            return 1;
        }

        if (spec.Mods.Count == 0)
        {
            Log("task has no mods; nothing to do");
            return 0;
        }

        SteamSession session;
        try
        {
            session = await SteamSession.ConnectAsync(spec.AppId, TimeSpan.FromSeconds(40), Log).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            var msg = string.IsNullOrWhiteSpace(ex.Message) ? ex.GetType().Name : ex.Message;
            Log($"fatal: {msg}");
            events.Emit(new FatalEvent { Error = msg });
            return 1;
        }

        var exitCode = 0;
        try
        {
            using var metadata = new WorkshopClient(Log);
            var content = new SteamContentSource(session, spec.AppId, Log);
            var engine = new ParallelEngine(events, Log, metadata, content);

            var cmdThread = new Thread(() =>
            {
                try
                {
                    string? line;
                    while ((line = stdin.ReadLine()) != null)
                    {
                        var cmd = TaskParser.ParseCommand(line);
                        if (cmd != null && cmd.IsCancel)
                        {
                            Log($"stdin cancel requested: {cmd.WorkshopId}");
                            engine.RequestCancel(cmd.WorkshopId);
                        }
                        else if (!string.IsNullOrWhiteSpace(line))
                        {
                            Log($"ignoring unrecognized stdin line: {line}");
                        }
                    }
                    // stdin EOF is explicitly NOT a cancellation: mods keep running until done.
                }
                catch (Exception ex)
                {
                    Log($"stdin command reader stopped: {ex.Message}");
                }
            })
            {
                IsBackground = true,
                Name = "rwmod-stdin-commands",
            };
            cmdThread.Start();

            try
            {
                await engine.RunAsync(spec).ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                var msg = string.IsNullOrWhiteSpace(ex.Message) ? ex.GetType().Name : ex.Message;
                Log($"fatal: {msg}");
                events.Emit(new FatalEvent { Error = msg });
                exitCode = 1;
            }
        }
        finally
        {
            try { await session.DisposeAsync().ConfigureAwait(false); } catch (Exception ex) { Log($"session dispose failed: {ex.Message}"); }
        }
        return exitCode;
    }
}

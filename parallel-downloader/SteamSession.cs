using System.Net.Http;
using SteamKit2;
using SteamKit2.CDN;

namespace Rwmod.Parallel;

/// <summary>
/// One shared anonymous Steam CM session: connect, LogOnAnonymous, depot decryption key, CDN server list.
/// Session-level failures throw ModException (treated by Program as fatal, exit code 1).
/// </summary>
public sealed class SteamSession : IAsyncDisposable
{
    private readonly SteamClient _client;
    private readonly CallbackManager _manager;
    private readonly CancellationTokenSource _pumpCts = new();
    private readonly Task _pump;
    private readonly Action<string> _log;

    private SteamUser? _user;

    public SteamContent Content { get; private set; } = null!;
    public byte[] DepotKey { get; private set; } = Array.Empty<byte>();
    public uint DepotId { get; private set; }
    public uint AppId { get; private set; }
    public List<Server> Servers { get; private set; } = new();
    public SteamClient Client => _client;

    private SteamSession(SteamClient client, Action<string> log)
    {
        _client = client;
        _log = log;
        _manager = new CallbackManager(client);
        _pump = Task.Run(PumpLoop);
    }

    public static async Task<SteamSession> ConnectAsync(uint appId, TimeSpan timeout, Action<string> log,
        CancellationToken ct = default)
    {
        var config = SteamConfiguration.Create(b => b
            .WithProtocolTypes(ProtocolTypes.WebSocket | ProtocolTypes.Tcp)
            .WithHttpClientFactory(_ => new HttpClient(new SocketsHttpHandler { UseProxy = false })));
        var client = new SteamClient(config);
        var session = new SteamSession(client, log) { AppId = appId, DepotId = appId };
        try
        {
            await session.DoConnectAsync(appId, timeout, ct);
            return session;
        }
        catch
        {
            await session.DisposeAsync();
            throw;
        }
    }

    private void PumpLoop()
    {
        while (!_pumpCts.IsCancellationRequested)
        {
            try
            {
                _manager.RunWaitCallbacks(TimeSpan.FromMilliseconds(100));
            }
            catch (Exception ex)
            {
                if (!_pumpCts.IsCancellationRequested) _log($"callback pump stopped: {ex.Message}");
                break;
            }
        }
    }

    private async Task DoConnectAsync(uint appId, TimeSpan timeout, CancellationToken ct)
    {
        var user = _client.GetHandler<SteamUser>() ?? throw new ModException("SteamUser handler unavailable", ErrorCodes.Unknown);
        var apps = _client.GetHandler<SteamApps>() ?? throw new ModException("SteamApps handler unavailable", ErrorCodes.Unknown);
        var content = _client.GetHandler<SteamContent>() ?? throw new ModException("SteamContent handler unavailable", ErrorCodes.Unknown);

        var connected = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        var loggedOn = new TaskCompletionSource<SteamUser.LoggedOnCallback>(TaskCreationOptions.RunContinuationsAsynchronously);
        _manager.Subscribe<SteamClient.ConnectedCallback>(_ =>
        {
            _log("connected to Steam CM");
            connected.TrySetResult(true);
        });
        _manager.Subscribe<SteamClient.DisconnectedCallback>(cb =>
        {
            _log($"disconnected from Steam CM (userInitiated={cb.UserInitiated})");
            connected.TrySetResult(false);
        });
        _manager.Subscribe<SteamUser.LoggedOnCallback>(cb => loggedOn.TrySetResult(cb));

        _client.Connect();
        bool ok;
        try
        {
            ok = await connected.Task.WaitAsync(timeout, ct);
        }
        catch (TimeoutException)
        {
            throw new ModException("timed out connecting to a Steam CM server", ErrorCodes.Network);
        }
        if (!ok) throw new ModException("could not connect to a Steam CM server", ErrorCodes.Network);

        user.LogOnAnonymous();
        SteamUser.LoggedOnCallback logon;
        try
        {
            logon = await loggedOn.Task.WaitAsync(timeout, ct);
        }
        catch (TimeoutException)
        {
            throw new ModException("timed out during anonymous logon", ErrorCodes.Network);
        }
        if (logon.Result != EResult.OK)
            throw new ModException($"anonymous logon failed: {logon.Result}", ErrorCodes.Network);

        SteamApps.DepotKeyCallback key;
        try
        {
            key = await apps.GetDepotDecryptionKey(appId, appId).ToTask().WaitAsync(timeout, ct);
        }
        catch (TimeoutException)
        {
            throw new ModException("timed out requesting depot decryption key", ErrorCodes.Network);
        }
        if (key.Result != EResult.OK)
            throw new ModException($"depot decryption key request failed: {key.Result}", ErrorCodes.Network);

        IReadOnlyCollection<Server> serverList;
        try
        {
            serverList = await content.GetServersForSteamPipe().WaitAsync(timeout, ct);
        }
        catch (TimeoutException)
        {
            throw new ModException("timed out requesting CDN servers", ErrorCodes.Network);
        }

        var sorted = serverList
            .OrderByDescending(s => s.Protocol == Server.ConnectionProtocol.HTTPS &&
                                    string.Equals(s.Type, "CDN", StringComparison.OrdinalIgnoreCase))
            .ThenByDescending(s => s.Protocol == Server.ConnectionProtocol.HTTPS)
            .ToList();
        if (sorted.Count == 0) throw new ModException("no CDN servers returned by Steam", ErrorCodes.Network);

        _user = user;
        Content = content;
        DepotKey = key.DepotKey;
        Servers = sorted;
        _log($"anonymous logon ok; depot key ok; {sorted.Count} CDN servers; preferred {sorted[0].Host}:{sorted[0].Port} ({sorted[0].Protocol})");
    }

    public async ValueTask DisposeAsync()
    {
        try { _user?.LogOff(); } catch (Exception ex) { _log($"LogOff failed: {ex.Message}"); }
        try { _client.Disconnect(); } catch (Exception ex) { _log($"Disconnect failed: {ex.Message}"); }
        try { _pumpCts.Cancel(); } catch { /* ignore */ }
        try { await _pump.WaitAsync(TimeSpan.FromSeconds(5)); } catch { /* ignore */ }
        _pumpCts.Dispose();
    }
}

namespace Rwmod.Parallel;

/// <summary>
/// SteamKit2's HttpClient uses default handlers which inherit proxy environment variables.
/// A dead HTTP(S)_PROXY/ALL_PROXY pointing at a closed port breaks CM/CDN connections, so the
/// engine clears them in-process and sets NO_PROXY=* before creating any HttpClient/SteamClient.
/// (SteamKit2 is additionally configured with WithHttpClientFactory(UseProxy=false).)
/// </summary>
public static class ProxyEnv
{
    public static readonly string[] ProxyVariables =
    {
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
    };

    public static readonly string[] NoProxyVariables = { "NO_PROXY", "no_proxy" };

    public static void Clear()
    {
        foreach (var name in ProxyVariables)
        {
            try { Environment.SetEnvironmentVariable(name, null); } catch { /* best effort */ }
        }
        foreach (var name in NoProxyVariables)
        {
            try { Environment.SetEnvironmentVariable(name, "*"); } catch { /* best effort */ }
        }
    }
}

using System.Globalization;
using System.Net.Http;
using System.Text.Json;

namespace Rwmod.Parallel;

/// <summary>
/// Resolves workshop ids to manifest ids (hcontent_file) via the public Steam Web API
/// (ISteamRemoteStorage/GetPublishedFileDetails/v1, no API key required).
/// </summary>
public sealed class WorkshopClient : IWorkshopMetadata, IDisposable
{
    public const string Endpoint = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/";

    private readonly HttpClient _http;
    private readonly Action<string> _log;

    public WorkshopClient(Action<string> log, HttpMessageHandler? handler = null)
    {
        _log = log;
        handler ??= new SocketsHttpHandler { UseProxy = false };
        _http = new HttpClient(handler, disposeHandler: true) { Timeout = TimeSpan.FromSeconds(30) };
    }

    public async Task<IReadOnlyDictionary<string, ManifestIdResult>> GetManifestIdsAsync(
        IReadOnlyList<string> workshopIds, CancellationToken ct)
    {
        var results = new Dictionary<string, ManifestIdResult>(StringComparer.Ordinal);
        if (workshopIds.Count == 0) return results;

        try
        {
            using var form = new FormUrlEncodedContent(BuildForm(workshopIds));
            using var resp = await _http.PostAsync(Endpoint, form, ct);
            resp.EnsureSuccessStatusCode();
            var body = await resp.Content.ReadAsStringAsync(ct);
            using var doc = JsonDocument.Parse(body);
            if (!doc.RootElement.TryGetProperty("response", out var responseEl) ||
                !responseEl.TryGetProperty("publishedfiledetails", out var detailsEl) ||
                detailsEl.ValueKind != JsonValueKind.Array)
                throw new InvalidDataException("response.publishedfiledetails missing");

            var byId = new Dictionary<string, JsonElement>(StringComparer.Ordinal);
            foreach (var d in detailsEl.EnumerateArray())
            {
                if (d.ValueKind == JsonValueKind.Object &&
                    d.TryGetProperty("publishedfileid", out var pidEl) &&
                    TryIdString(pidEl, out var pid) &&
                    !byId.ContainsKey(pid))
                    byId[pid] = d;
            }

            foreach (var id in workshopIds)
            {
                if (results.ContainsKey(id)) continue;
                if (!byId.TryGetValue(id, out var detail))
                {
                    results[id] = ManifestIdResult.Fail($"published file details missing for {id}", ErrorCodes.Manifest);
                    continue;
                }
                results[id] = ParseDetail(id, detail);
            }
            return results;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            _log($"GetPublishedFileDetails failed: {ex.Message}");
            var code = ex is HttpRequestException or TaskCanceledException or JsonException
                ? ErrorCodes.Network
                : ErrorCodes.Manifest;
            foreach (var id in workshopIds)
            {
                if (!results.ContainsKey(id))
                    results[id] = ManifestIdResult.Fail($"GetPublishedFileDetails failed: {ex.Message}", code);
            }
            return results;
        }
    }

    public static IEnumerable<KeyValuePair<string, string>> BuildForm(IReadOnlyList<string> ids)
    {
        yield return new KeyValuePair<string, string>("itemcount", ids.Count.ToString(CultureInfo.InvariantCulture));
        for (var i = 0; i < ids.Count; i++)
            yield return new KeyValuePair<string, string>($"publishedfileids[{i}]", ids[i]);
    }

    public static ManifestIdResult ParseDetail(string workshopId, JsonElement detail)
    {
        if (detail.TryGetProperty("result", out var resultEl))
        {
            if (resultEl.ValueKind != JsonValueKind.Number || !resultEl.TryGetInt32(out var r))
                return ManifestIdResult.Fail($"published file {workshopId} has non-numeric result", ErrorCodes.Manifest);
            if (r != 1)
                return ManifestIdResult.Fail($"published file {workshopId} result={r}", ErrorCodes.Manifest);
        }

        if (!detail.TryGetProperty("hcontent_file", out var hc) || hc.ValueKind != JsonValueKind.String ||
            !ulong.TryParse(hc.GetString(), NumberStyles.None, CultureInfo.InvariantCulture, out var manifestId) ||
            manifestId == 0)
            return ManifestIdResult.Fail($"published file {workshopId} has no valid hcontent_file", ErrorCodes.Manifest);

        return ManifestIdResult.Success(manifestId.ToString(CultureInfo.InvariantCulture));
    }

    private static bool TryIdString(JsonElement el, out string value)
    {
        if (el.ValueKind == JsonValueKind.String)
        {
            value = el.GetString() ?? string.Empty;
            return value.Length > 0;
        }
        if (el.ValueKind == JsonValueKind.Number)
        {
            value = el.GetRawText();
            return true;
        }
        value = string.Empty;
        return false;
    }

    public void Dispose() => _http.Dispose();
}

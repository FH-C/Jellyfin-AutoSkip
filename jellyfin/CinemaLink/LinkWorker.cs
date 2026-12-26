using System.Net.Http.Json;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.CinemaLink;

public sealed class Relay : IDisposable
{
    private readonly HttpClient _client;
    public Relay(HttpMessageHandler? handler = null)
    {
        _client = new HttpClient(handler ?? new SocketsHttpHandler
        {
            UseCookies = false, AllowAutoRedirect = false, UseProxy = false,
            PooledConnectionLifetime = TimeSpan.FromMinutes(5)
        }) { Timeout = TimeSpan.FromSeconds(3) };
    }

    public static bool Valid(string url) => Uri.TryCreate(url, UriKind.Absolute, out var uri)
        && (uri.Scheme == "http" || uri.Scheme == "https") && uri.UserInfo.Length == 0
        && uri.Fragment.Length == 0 && !url.Any(char.IsWhiteSpace);

    public async Task<string> SendAsync(PluginConfiguration cfg, Signal signal, CancellationToken ct)
    {
        if (!cfg.Enabled || cfg.Preview) return "";
        if (!Valid(cfg.WebhookUrl)) return "请设置有效的接收地址";
        var payload = new
        {
            schema = 1, @event = "cinema." + signal.Name, id = Guid.NewGuid().ToString("N"),
            sent_at = DateTimeOffset.UtcNow.ToUnixTimeSeconds(), brightness_pct = signal.Percent
        };
        for (var attempt = 0; ; attempt++)
        {
            try
            {
                using var response = await _client.PostAsJsonAsync(cfg.WebhookUrl, payload, ct).ConfigureAwait(false);
                if (response.IsSuccessStatusCode) return "";
                if ((int)response.StatusCode < 500 || attempt > 0) return $"接收端返回 HTTP {(int)response.StatusCode}";
            }
            catch (Exception e) when (!ct.IsCancellationRequested && (e is HttpRequestException or OperationCanceledException))
            {
                if (attempt > 0) return "接收端超时或连接失败";
            }
            await Task.Delay(500, ct).ConfigureAwait(false);
        }
    }

    public void Dispose() => _client.Dispose();
}

public sealed class LinkWorker(PlaybackSource source, BridgeInbox bridge, LinkStatus status, ILogger<LinkWorker> log) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        using var relay = new Relay();
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
        var session = new CinemaSession();
        PluginConfiguration? previous = null;
        IReadOnlyDictionary<string, string> folders = new Dictionary<string, string>();
        var expires = DateTimeOffset.MinValue;
        var failed = false;
        while (await timer.WaitForNextTickAsync(stoppingToken).ConfigureAwait(false))
        {
            try
            {
                if (Plugin.Instance?.Configuration is not { } cfg) continue;
                var mode = !cfg.Enabled ? "未启用" : cfg.Preview ? "仅预览" : "正式联动";
                var invalid = !cfg.Enabled ? "" : string.IsNullOrWhiteSpace(cfg.DeviceId) || cfg.DeviceId.Contains('*') ||
                    (!string.IsNullOrWhiteSpace(cfg.BridgeDeviceId) && (cfg.BridgeDeviceId.Contains('*') || cfg.BridgeDeviceId.Trim() == cfg.DeviceId.Trim()))
                    ? "请指定播放器" : !cfg.Preview && !Relay.Valid(cfg.WebhookUrl) ? "请设置有效的接收地址" : "";
                if (!ReferenceEquals(previous, cfg) || failed)
                {
                    if (previous?.Preview != cfg.Preview || previous.DeviceId != cfg.DeviceId ||
                        previous.BridgeDeviceId != cfg.BridgeDeviceId || previous.Enabled != cfg.Enabled || previous.WebhookUrl != cfg.WebhookUrl)
                        session = new CinemaSession();
                    status.Update(mode, invalid);
                    expires = DateTimeOffset.MinValue;
                    previous = cfg;
                    failed = false;
                }
                if (!cfg.Enabled || invalid.Length > 0) continue;
                var now = DateTimeOffset.UtcNow;
                if (expires <= now)
                {
                    folders = source.Libraries();
                    expires = now.AddMinutes(5);
                }
                var native = await source.ReadAsync(stoppingToken).ConfigureAwait(false);
                var external = bridge.Current(cfg, now);
                // A bridge progress report supersedes the external player's idle Android TV shell.
                IReadOnlyList<Playback> playing = external == null
                    ? native.Where(p => p.DeviceId == cfg.DeviceId.Trim()).ToArray() : [external];
                if (Plugin.Instance.Configuration != cfg) continue;
                var next = session.Next(cfg, playing, folders, now);
                if (next == null) continue;
                var error = await relay.SendAsync(cfg, next, stoppingToken).ConfigureAwait(false);
                var label = next.Name switch
                {
                    "start" => "开始电影", "credits" => "进入片尾", "stop" => "结束播放",
                    "pause" => "暂停", "resume" => "继续播放", "kids" => "儿童模式", _ => "心跳"
                };
                if (error.Length != 0)
                {
                    status.Update(mode, error, $"{label} · {error}");
                    log.LogWarning("CinemaLink {Event} failed ({Reason})", next.Name, error);
                }
                else if (next.Name != "heartbeat")
                {
                    status.Update(mode, entry: $"{label} · {(cfg.Preview ? "预览" : "接收端已响应")}");
                    log.LogInformation("CinemaLink {Event}, preview={Preview}", next.Name, cfg.Preview);
                }
            }
            catch (Exception e) when (!stoppingToken.IsCancellationRequested)
            {
                if (!failed)
                    log.LogWarning("CinemaLink monitoring error ({Error})", e.GetType().Name);
                status.Update("正在重试", "读取播放状态失败");
                failed = true;
                await Task.Delay(4000, stoppingToken).ConfigureAwait(false);
            }
        }
    }
}

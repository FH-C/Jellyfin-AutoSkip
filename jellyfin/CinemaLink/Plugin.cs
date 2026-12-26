using MediaBrowser.Common.Api;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.CinemaLink;

public sealed class PluginConfiguration : BasePluginConfiguration
{
    public bool Enabled { get; set; }
    public bool Preview { get; set; } = true;
    public string DeviceId { get; set; } = "";
    public string BridgeDeviceId { get; set; } = "";
    public string User { get; set; } = "";
    public string KidsLibraries { get; set; } = "";
    public string WebhookUrl { get; set; } = "";
    public int PausePercent { get; set; } = 20;
    public int KidsPercent { get; set; } = 35;
    public int StopDelaySeconds { get; set; } = 5;
}

public sealed class Plugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    public Plugin(IApplicationPaths paths, IXmlSerializer serializer) : base(paths, serializer) => Instance = this;
    public static Plugin? Instance { get; private set; }
    public override Guid Id => new("7207b691-c753-46ac-9865-750ed0f43a25");
    public override string Name => "CinemaLink";
    public override string Description => "按指定播放器的电影、儿童媒体库和片尾标记联动客厅灯光与窗帘。";

    public IEnumerable<PluginPageInfo> GetPages()
    {
        yield return new PluginPageInfo
        {
            Name = Name, DisplayName = "客厅影院联动",
            EmbeddedResourcePath = typeof(Plugin).Namespace + ".config.html"
        };
    }
}

public sealed class Registration : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection services, IServerApplicationHost applicationHost)
    {
        services.AddSingleton<PlaybackSource>();
        services.AddSingleton<BridgeInbox>();
        services.AddSingleton<LinkStatus>();
        services.AddHostedService<LinkWorker>();
    }
}

public sealed class LinkStatus
{
    private readonly Queue<string> _history = new();
    private string _lastError = "";
    private string _mode = "等待服务启动";

    public void Update(string mode, string error = "", string? entry = null)
    {
        lock (_history)
        {
            _mode = mode;
            _lastError = error;
            if (entry == null) return;
            _history.Enqueue($"{DateTimeOffset.Now:MM-dd HH:mm:ss zzz}  {entry}");
            if (_history.Count > 30) _history.Dequeue();
        }
    }

    public object Read(PlaybackSource source)
    {
        static object[] Choices(IReadOnlyDictionary<string, string> values)
            => values.Select(p => new { Id = p.Key, Name = p.Value }).ToArray();
        var devices = Choices(source.Devices());
        var libraries = Choices(source.Libraries());
        lock (_history)
        {
            return new { Mode = _mode, LastError = _lastError, Devices = devices, Libraries = libraries,
                History = _history.Reverse().ToArray() };
        }
    }
}

[ApiController]
[Authorize(Policy = Policies.RequiresElevation)]
[Route("CinemaLink")]
public sealed class CinemaLinkController(LinkStatus status, PlaybackSource source) : ControllerBase
{
    [HttpGet("Status")]
    public IActionResult Status() => Ok(status.Read(source));
}

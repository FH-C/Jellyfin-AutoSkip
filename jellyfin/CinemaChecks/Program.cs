#nullable enable
using System.Net;
using System.Text.Json;
using Jellyfin.Plugin.CinemaLink;
using Jellyfin.Plugin.CinemaLink.Checks;

await PlaybackChecks.RunAsync();
int assertions = 0;
void Expect(bool ok, string name)
{
    if (!ok) throw new Exception("Failed " + name);
    assertions++;
}

var cfg = new PluginConfiguration { DeviceId = "tv", BridgeDeviceId = "bridge", KidsLibraries = "儿童" };
var clock = DateTimeOffset.UnixEpoch;
var session = new CinemaSession();
var movie = new Playback("s", "tv", "TV", "user", "i", "Title", true, ["films"], 0, 1000, false, ["动画"]);
var child = movie with { LibraryIds = ["kids"], IsMovie = false };
var paused = movie with { Paused = true };
var end = movie with { PositionTicks = 1000 };
Dictionary<string, string> folders = new() { ["kids"] = "儿童", ["films"] = "电影" };
void Step(int sec, string? name, params Playback[] items)
{
    var signal = session.Next(cfg, items, folders, clock.AddSeconds(sec));
    Expect(signal?.Name == name, $"at {sec} expected {name} got {signal}");
    if (name == "pause") Expect(signal!.Percent == 20, "pause level");
    if (name == "kids") Expect(signal!.Percent == 35, "kids level");
}

Expect(!cfg.Enabled && cfg.Preview, "safe default");
Step(0, null, movie);
cfg.Enabled = true;
Step(1, null, movie with { DeviceId = "TV" }, movie with { IsMovie = false });
cfg.User = "someone";
Step(2, null, movie);
cfg.User = "";
Step(3, "start", movie);
Step(4, null, movie);
Step(5, "pause", paused);
Step(6, null, paused);
Step(7, "resume", movie);
Step(8, "credits", end);
Step(9, null, end);
Step(10, "pause", end with { Paused = true });
Step(11, "credits", end);
Step(12, "resume", movie);
Step(13, null);
Step(16, "kids", child);
Step(17, null, child with { PositionTicks = 5000 });
Step(18, "pause", child with { Paused = true });
Step(19, "kids", child);
Step(20, "kids", child with { ItemId = "next" });
Step(21, "start", movie);
Step(62, "pause", paused);
Step(63, "heartbeat", paused);
Step(64, null, paused);
Step(123, "heartbeat", paused);
Step(124, null);
Step(128, null);
Step(129, "stop");
Step(130, null);
cfg.KidsLibraries = "kids";
cfg.StopDelaySeconds = 0;
Step(131, "kids", movie with { LibraryIds = ["kids"] });
Step(132, "stop");
Step(133, "start", paused);
Step(134, "pause", paused);
Step(135, "stop");
Step(136, "start", movie with { DeviceId = "bridge" });
Step(137, "stop");
var bridge = new BridgeInbox();
var item = Guid.NewGuid();
var external = movie with { DeviceId = "bridge" };
var report = new BridgeReport(Guid.NewGuid(), item.ToString("N"), null, 800, false, false, 1);
void Post(BridgeReport r) => bridge.Publish(r, item, Guid.Empty, external, clock);
Post(report);
Expect(bridge.Current(cfg, clock)?.PositionTicks == 800, "bridge ticks");
Expect(bridge.Current(cfg, clock.AddSeconds(21)) == null, "expire bridge");
Post(report with { Sequence = 3, Paused = true });
Post(report with { Sequence = 2 });
Expect(bridge.Current(cfg, clock.AddSeconds(55))?.Paused == true, "ignore stale reports");
Expect(bridge.Current(cfg, clock.AddSeconds(91)) == null, "stale pause");
Post(report with { Sequence = 4, Stopped = true });
Post(report with { Sequence = 5 });
Expect(bridge.Current(cfg, clock) == null, "no resurrection");
Post(report with { SessionId = Guid.NewGuid(), PositionTicks = 123 });
Post(report with { Sequence = 6, Stopped = true });
Expect(bridge.Current(cfg, clock)?.PositionTicks == 123, "isolate sessions");

var handler = new CaptureHandler();
using var relay = new Relay(handler);
cfg.WebhookUrl = "https://example.invalid/api/webhook/private";
await relay.SendAsync(cfg, new Signal("start"), default);
Expect(handler.Bodies.Count == 0, "preview sends nothing");
Expect(!Relay.Valid("file:///tmp/foo") && !Relay.Valid("http://user:secret@example.invalid/"), "url");
cfg.Preview = false;
Expect(await relay.SendAsync(cfg, new Signal("pause", 20), default) == "", "send");
Expect(handler.Bodies.Count == 2 && handler.Bodies[0] == handler.Bodies[1], "stable retry");
using var body = JsonDocument.Parse(handler.Bodies[0]);
var json = body.RootElement;
Expect(json.GetProperty("event").GetString() == "cinema.pause" &&
       json.GetProperty("brightness_pct").GetInt32() == 20 && json.EnumerateObject().Count() == 5, "payload");
Expect(!handler.Bodies[0].Contains("private") && !handler.Bodies[0].Contains("Title"), "privacy");
Expect((await relay.SendAsync(cfg, new Signal("resume"), default)).Contains("403") && handler.Bodies.Count == 3,
    "reject without retry");
Expect(typeof(Plugin).Assembly.GetManifestResourceNames().Contains("Jellyfin.Plugin.CinemaLink.config.html"), "settings");
Console.WriteLine($"PlaybackChecks passed. CinemaLink passed {assertions} checks.");

sealed class CaptureHandler : HttpMessageHandler
{
    public List<string> Bodies { get; } = [];
    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        Bodies.Add(await request.Content!.ReadAsStringAsync(cancellationToken));
        return new HttpResponseMessage(Bodies.Count switch
        {
            1 => HttpStatusCode.ServiceUnavailable, 2 => HttpStatusCode.NoContent, _ => HttpStatusCode.Forbidden
        });
    }
}

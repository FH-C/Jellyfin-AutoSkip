using Jellyfin.Data.Queries;
using MediaBrowser.Controller.Devices;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.CinemaLink;

public sealed record BridgeReport(Guid SessionId, string ItemId, string? MediaSourceId, long PositionTicks,
    bool Paused, bool Stopped, long Sequence);

/// <summary>Volatile, per-television mailbox. Do not modify Jellyfin's watched state or control playback.</summary>
public sealed class BridgeInbox
{
    private sealed record Entry(Guid SessionId, Guid Item, Guid Source, long Sequence, Playback? Play, DateTimeOffset At);
    private readonly HashSet<Guid> _retired = [];
    private Entry? _latest;
    private readonly object _gate = new();

    public Playback? Current(PluginConfiguration cfg, DateTimeOffset now)
    {
        lock (_gate)
        {
            if (_latest?.Play is not { } p || cfg.BridgeDeviceId?.Trim() != p.DeviceId ||
                now - _latest.At > TimeSpan.FromSeconds(p.Paused ? 90 : 20)) return null;
            return p;
        }
    }

    public Playback? Lookup(Guid session, Guid itemId, Guid sourceId, string user, string device)
    {
        lock (_gate)
        {
            return _latest is { Play: { } p } e && e.SessionId == session && e.Item == itemId &&
                e.Source == sourceId && p.User == user && p.DeviceId == device ? p : null;
        }
    }

    public void Publish(BridgeReport report, Guid itemId, Guid sourceId, Playback? play, DateTimeOffset now)
    {
        lock (_gate)
        {
            if (_retired.Contains(report.SessionId)) return;
            if (_latest is { } prior)
            {
                if (prior.SessionId == report.SessionId)
                {
                    if (prior.Sequence >= report.Sequence || prior.Item != itemId || prior.Source != sourceId ||
                        prior.Play == null) return;
                }
                else
                {
                    if (report.Stopped) return;
                    if (_retired.Count >= 64) _retired.Remove(_retired.First());
                    _retired.Add(prior.SessionId);
                }
            }
            _latest = new(report.SessionId, itemId, sourceId, report.Sequence, report.Stopped ? null :
                play! with { PositionTicks = report.PositionTicks, Paused = report.Paused }, now);
        }
    }
}

[ApiController]
[Authorize]
[Route("CinemaLink")]
public sealed class BridgeController(IDeviceManager devices, IUserManager users, ILibraryManager library,
    PlaybackSource source, BridgeInbox inbox) : ControllerBase
{
    [HttpPost("Playback")]
    public async Task<IActionResult> Report([FromBody] BridgeReport report, CancellationToken ct)
    {
        // Jellyfin 12.4 authenticated claims. Bind to the stored login, never trust a body device identifier.
        var cfg = Plugin.Instance?.Configuration;
        var bridge = cfg?.BridgeDeviceId?.Trim();
        var token = User.FindFirst("Jellyfin-Token")?.Value;
        if (cfg?.Enabled != true || string.IsNullOrWhiteSpace(bridge) || bridge.Contains('*') ||
            bridge == cfg.DeviceId?.Trim() || bridge != User.FindFirst("Jellyfin-DeviceId")?.Value ||
            string.IsNullOrWhiteSpace(token) || !Guid.TryParse(User.FindFirst("Jellyfin-UserId")?.Value, out var uid) ||
            uid == Guid.Empty || users.GetUserById(uid) is not { } user ||
            (!string.IsNullOrWhiteSpace(cfg.User) && !string.Equals(cfg.User.Trim(), user.Username, StringComparison.OrdinalIgnoreCase)))
            return Forbid();
        var known = devices.GetDevices(new DeviceQuery { UserId = uid, DeviceId = bridge, AccessToken = token });
        if (!known.Items.Any(d => d.DeviceId == bridge && d.UserId == uid && d.AccessToken == token)) return Forbid();
        var media = Guid.Empty;
        if (report.SessionId == Guid.Empty || report.PositionTicks < 0 || report.Sequence < 1 ||
            !Guid.TryParse(report.ItemId, out var id) || id == Guid.Empty ||
            (!string.IsNullOrWhiteSpace(report.MediaSourceId) && !Guid.TryParse(report.MediaSourceId, out media)))
            return BadRequest();
        var p = inbox.Lookup(report.SessionId, id, media, user.Username, bridge);
        if (!report.Stopped && p == null)
        {
            if (library.GetItemById(id) is not Video video || !video.IsVisible(user)) return NotFound();
            p = await source.DescribeBridgeAsync(video, media, bridge, user.Username, report, ct).ConfigureAwait(false);
        }
        inbox.Publish(report, id, media, p, DateTimeOffset.UtcNow);
        return NoContent();
    }
}

namespace Jellyfin.Plugin.CinemaLink;

public sealed record Signal(string Name, int? Percent = null);

/// <summary>One room, one owner. Use the latest phase only, never replay an old queue of actions.</summary>
public sealed class CinemaSession
{
    private string? _session;
    private string? _item;
    private string? _phase;
    private bool _kids;
    private bool _opening;
    private DateTimeOffset? _missing;
    private DateTimeOffset _lastSignal;

    public Signal? Next(PluginConfiguration cfg, IReadOnlyList<Playback> all,
        IReadOnlyDictionary<string, string> libraries, DateTimeOffset now)
    {
        var selection = (cfg.KidsLibraries ?? "").Split([',', '，'],
            StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);
        var kids = libraries.Where(p => selection.Contains(p.Value, StringComparer.OrdinalIgnoreCase))
            .Select(p => p.Key).Concat(selection.Select(s => Guid.TryParse(s, out var id) ? id.ToString("N") : s))
            .ToHashSet(StringComparer.OrdinalIgnoreCase);
        var current = all
            .Where(p => cfg.Enabled && !string.IsNullOrWhiteSpace(cfg.DeviceId) && cfg.DeviceId != "*" &&
                (p.DeviceId == cfg.DeviceId.Trim() || (!string.IsNullOrWhiteSpace(cfg.BridgeDeviceId) &&
                    p.DeviceId == cfg.BridgeDeviceId.Trim())) && (string.IsNullOrWhiteSpace(cfg.User) ||
                    string.Equals(cfg.User.Trim(), p.User, StringComparison.OrdinalIgnoreCase)))
            .Where(p => p.IsMovie || p.LibraryIds.Any(kids.Contains))
            .OrderByDescending(p => p.SessionId == _session).FirstOrDefault();
        if (current == null)
        {
            if (_session == null) return null;
            _missing ??= now;
            if ((now - _missing.Value).TotalSeconds < Math.Clamp(cfg.StopDelaySeconds, 0, 60))
                return null;
            _session = _item = _phase = null;
            return new("stop");
        }

        _missing = null;
        var child = current.LibraryIds.Any(kids.Contains);
        if (_session != current.SessionId || _item != current.ItemId || _kids != child)
        {
            if (_session == null) _lastSignal = now;
            _session = current.SessionId;
            _item = current.ItemId;
            _kids = child;
            _opening = true;
            _phase = null;
        }
        var phase = current.Paused ? "pause" : child ? "kids" :
            current.OutroTicks is > 0 && current.PositionTicks >= current.OutroTicks ? "credits" : "movie";
        if (_opening || phase != _phase)
        {
            // Enter first so the hub takes exactly one snapshot even on a paused start / seek to credits.
            var name = _opening ? (child ? "kids" : "start") : phase == "movie" ? "resume" : phase;
            _phase = _opening ? (child ? "kids" : "movie") : phase;
            _opening = false;
            return new(name, name switch
            {
                "kids" => Math.Clamp(cfg.KidsPercent, 1, 100),
                "pause" => Math.Clamp(cfg.PausePercent, 1, 100),
                _ => null
            });
        }
        if (now - _lastSignal < TimeSpan.FromSeconds(60)) return null;
        _lastSignal = now;
        return new("heartbeat");
    }
}

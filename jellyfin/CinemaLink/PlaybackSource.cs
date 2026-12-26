using Jellyfin.Database.Implementations.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.MediaSegments;
using MediaBrowser.Controller.Session;
using MediaBrowser.Model.Entities;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.CinemaLink;

public sealed record Playback(
    string SessionId, string DeviceId, string DeviceName, string User,
    string ItemId, string Title, bool IsMovie, string[] LibraryIds,
    long PositionTicks, long? OutroTicks, bool Paused, string[] Genres);

/// <summary>Reads Jellyfin's live video sessions and existing markers without starting a scan.</summary>
public sealed class PlaybackSource(
    ISessionManager sessions,
    ILibraryManager library,
    IMediaSegmentManager segments,
    ILogger<PlaybackSource> log,
    TimeProvider? clock = null)
{
    private readonly TimeProvider _clock = clock ?? TimeProvider.System;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private readonly Dictionary<Key, Metadata> _cache = [];

    private readonly record struct Key(Guid Item, Guid Source);
    private sealed record Metadata(
        DateTime Expires, string ItemId, bool IsMovie, string[] Libraries, string[] Genres, long? Outro);

    public IReadOnlyDictionary<string, string> Libraries()
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var folder in library.GetVirtualFolders())
        {
            if (folder.LibraryOptions?.Enabled == false ||
                folder.CollectionType is CollectionTypeOptions.music or CollectionTypeOptions.books or CollectionTypeOptions.boxsets ||
                !Guid.TryParse(folder.ItemId, out var id) || id == Guid.Empty)
                continue;

            result[id.ToString("N")] = folder.Name;
        }

        return result;
    }

    public IReadOnlyDictionary<string, string> Devices()
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        var since = _clock.GetUtcNow().UtcDateTime.AddMinutes(-30);
        foreach (var s in sessions.Sessions)
        {
            if (s.IsActive && s.LastActivityDate >= since && !string.IsNullOrWhiteSpace(s.DeviceId))
                result.TryAdd(s.DeviceId, string.IsNullOrWhiteSpace(s.Client) ? s.DeviceName : $"{s.DeviceName} ({s.Client})");
        }

        return result;
    }

    private static Key? Playing(SessionInfo session, DateTime now)
    {
        if (session.NowPlayingItem is not { } dto || dto.Id == Guid.Empty ||
            session.PlayState is not { } state || !session.IsActive)
            return null;

        // Jellyfin extrapolates position once a second, even for a silent client.
        // Only LastPlaybackCheckIn distinguishes a player report from that timer.
        var age = now - session.LastPlaybackCheckIn;
        if (age > TimeSpan.FromSeconds(state.IsPaused ? 300 : 90))
            return null;

        Guid.TryParse(state.MediaSourceId, out var source);
        return new Key(dto.Id, source == Guid.Empty ? dto.Id : source);
    }

    public async Task<IReadOnlyList<Playback>> ReadAsync(CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            var now = _clock.GetUtcNow().UtcDateTime;
            var active = new HashSet<Key>();
            foreach (var session in sessions.Sessions)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (Playing(session, now) is not { } key || !active.Add(key))
                    continue;
                if (_cache.TryGetValue(key, out var metadata) && metadata.Expires > now)
                    continue;

                var item = session.FullNowPlayingItem;
                if (item?.Id != key.Item)
                    item = library.GetItemById(key.Item);
                if (item is Video video)
                    _cache[key] = await DescribeAsync(video, key, now, cancellationToken).ConfigureAwait(false);
            }

            foreach (var key in _cache.Keys.Where(k => !active.Contains(k)).ToArray())
                _cache.Remove(key);

            // A stop, disconnect, seek, pause or title change can occur while the DB is queried.
            cancellationToken.ThrowIfCancellationRequested();
            now = _clock.GetUtcNow().UtcDateTime;
            var result = new List<Playback>();
            foreach (var session in sessions.Sessions)
            {
                if (Playing(session, now) is not { } key || !_cache.TryGetValue(key, out var metadata) ||
                    session.NowPlayingItem is not { } dto || dto.Id != key.Item)
                    continue;

                var state = session.PlayState;
                result.Add(new Playback(
                    session.Id, session.DeviceId ?? "", session.DeviceName ?? "", session.UserName ?? "",
                    metadata.ItemId, dto.Name ?? "", metadata.IsMovie, [.. metadata.Libraries],
                    Math.Max(0, state.PositionTicks ?? 0), metadata.Outro, state.IsPaused, [.. metadata.Genres]));
            }

            return result;
        }
        finally
        {
            _gate.Release();
        }
    }

    public async Task<Playback> DescribeBridgeAsync(Video video, Guid sourceId, string deviceId, string user,
        BridgeReport report, CancellationToken token)
    {
        var key = new Key(video.Id, sourceId == Guid.Empty ? video.Id : sourceId);
        var info = await DescribeAsync(video, key, _clock.GetUtcNow().UtcDateTime, token).ConfigureAwait(false);
        return new Playback("bridge-" + report.SessionId.ToString("N"), deviceId, "续播桥", user,
            info.ItemId, "", info.IsMovie, info.Libraries, report.PositionTicks, info.Outro, report.Paused, info.Genres);
    }

    private async Task<Metadata> DescribeAsync(Video video, Key key, DateTime now, CancellationToken token)
    {
        // A physical parent chain need not contain the user-facing CollectionFolder.
        var ids = library.GetCollectionFolders(video).Select(f => f.Id).ToHashSet();
        var genres = new HashSet<string>(video.Genres ?? [], StringComparer.OrdinalIgnoreCase);
        var parentId = video.ParentId;
        while (parentId != Guid.Empty && ids.Add(parentId))
        {
            var parent = library.GetItemById(parentId);
            if (parent is null)
                break;
            genres.UnionWith(parent.Genres ?? []);
            parentId = parent.ParentId;
        }

        // A client can report the displayed Movie ID but play another cut of it.
        var playing = key.Item == key.Source ? video : video.GetAlternateVersion(key.Source);
        long? outro = null;
        if (playing is not null)
        {
            try
            {
                var markers = await segments.GetSegmentsAsync(playing, [MediaSegmentType.Outro],
                        library.GetLibraryOptions(playing), filterByProvider: true)
                    .WaitAsync(token).ConfigureAwait(false);
                outro = markers.Where(m => m.ItemId == playing.Id && m.Type == MediaSegmentType.Outro &&
                                           m.StartTicks > 0 && m.EndTicks > m.StartTicks &&
                                           (playing.RunTimeTicks is not > 0 || m.StartTicks < playing.RunTimeTicks))
                    .Min(m => (long?)m.StartTicks);
            }
            catch (Exception ex) when (!token.IsCancellationRequested)
            {
                // A missing provider or unavailable marker database must not imply playback stopped.
                log.LogWarning("Cannot read Outro for {ItemId} ({Error})", playing.Id, ex.GetType().Name);
            }
        }

        return new Metadata(now.AddSeconds(outro.HasValue ? 300 : 60), (playing ?? video).Id.ToString("N"),
            video is Movie, ids.Where(id => id != Guid.Empty).Select(id => id.ToString("N")).ToArray(),
            [.. genres], outro);
    }
}

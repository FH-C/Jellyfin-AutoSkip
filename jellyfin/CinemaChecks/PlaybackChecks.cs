#nullable enable

using System.Reflection;
using Jellyfin.Database.Implementations.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.MediaSegments;
using MediaBrowser.Controller.Session;
using MediaBrowser.Model.Configuration;
using MediaBrowser.Model.Dto;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.MediaSegments;
using Microsoft.Extensions.Logging.Abstractions;

namespace Jellyfin.Plugin.CinemaLink.Checks;

public static class PlaybackChecks
{
    public static async Task RunAsync()
    {
        var clock = new FakeTime();
        var folder = new Folder { Id = Guid.NewGuid(), Name = "家庭影院" };
        var parent = new Folder { Id = Guid.NewGuid(), Name = "儿童", Genres = ["家庭"] };
        var video = new Movie
        {
            Id = Guid.NewGuid(), ParentId = parent.Id, Name = "影院电影",
            RunTimeTicks = 2000, Genres = ["动画"]
        };
        var current = new List<SessionInfo>();
        var sessions = Stub.For<ISessionManager>((name, _) => name == "get_Sessions"
            ? current.ToArray() : throw new NotSupportedException(name));
        var library = Stub.For<ILibraryManager>((name, args) => name switch
        {
            nameof(ILibraryManager.GetCollectionFolders) => new List<Folder> { folder },
            nameof(ILibraryManager.GetVirtualFolders) => new List<VirtualFolderInfo>
            {
                new() { ItemId = folder.Id.ToString(), Name = folder.Name, CollectionType = CollectionTypeOptions.movies }
            },
            nameof(ILibraryManager.GetItemById) => (Guid)args[0]! == parent.Id ? parent : video,
            nameof(ILibraryManager.GetLibraryOptions) => new LibraryOptions(),
            _ => throw new NotSupportedException(name)
        });

        var calls = 0;
        var outage = false;
        var stoppedDuringLookup = false;
        var segments = Stub.For<IMediaSegmentManager>((name, args) =>
        {
            if (name != nameof(IMediaSegmentManager.GetSegmentsAsync))
                throw new NotSupportedException(name);
            calls++;
            if (outage)
                throw new IOException("Marker database unavailable");
            if (stoppedDuringLookup)
                current.Clear();
            var id = ((BaseItem)args[0]!).Id;
            return Task.FromResult<IEnumerable<MediaSegmentDto>>(
            [
                new() { ItemId = id, Type = MediaSegmentType.Outro, StartTicks = 1800, EndTicks = 1999 },
                new() { ItemId = id, Type = MediaSegmentType.Intro, StartTicks = 10, EndTicks = 100 },
                new() { ItemId = id, Type = MediaSegmentType.Outro, StartTicks = 1850, EndTicks = 2000 },
                new() { ItemId = id, Type = MediaSegmentType.Outro, StartTicks = 20, EndTicks = 10 },
                new() { ItemId = Guid.NewGuid(), Type = MediaSegmentType.Outro, StartTicks = 5, EndTicks = 10 }
            ]);
        });

        var source = new PlaybackSource(sessions, library, segments, NullLogger<PlaybackSource>.Instance, clock);
        await using var client = new SessionInfo(sessions, NullLogger.Instance)
        {
            Id = "s1", DeviceId = "abc", DeviceName = "客厅电视", Client = "Jellyfin", UserName = "家人",
            LastActivityDate = clock.Time.UtcDateTime, LastPlaybackCheckIn = clock.Time.UtcDateTime,
            NowPlayingItem = new BaseItemDto { Id = video.Id, Name = video.Name }, FullNowPlayingItem = video
        };
        current.Add(client);
        Task<IReadOnlyList<Playback>> Read() => source.ReadAsync(CancellationToken.None);

        var first = (await Read()).Single();
        Assert(first.IsMovie && first.ItemId == video.Id.ToString("N") && !first.Paused, "Playing movie");
        Assert(first.LibraryIds.Length == 2 && first.LibraryIds.Contains(folder.Id.ToString("N")) &&
               first.LibraryIds.Contains(parent.Id.ToString("N")), "Ancestor and collection IDs");
        Assert(first.Genres.Contains("动画") && first.Genres.Contains("家庭"), "Inherited genres");
        Assert(first.OutroTicks == 1800, "Earliest valid Outro");
        Assert(source.Libraries()[folder.Id.ToString("N")] == folder.Name &&
               source.Devices()[client.DeviceId].Contains(client.DeviceName), "Admin options");

        first.Genres[0] = "变更";
        client.PlayState.IsPaused = true;
        client.PlayState.PositionTicks = 100;
        var paused = (await Read()).Single();
        Assert(paused.Paused && paused.PositionTicks == 100 && !paused.Genres.Contains("变更") && calls == 1,
            "Pause, cache hit and isolated metadata");
        client.PlayState.IsPaused = false;
        client.PlayState.PositionTicks = 1840;
        var resumed = (await Read()).Single();
        Assert(!resumed.Paused && resumed.PositionTicks > resumed.OutroTicks, "Resume in Outro");

        client.SessionControllers = [Stub.For<ISessionController>((_, _) => false)];
        Assert((await Read()).Count == 0, "Disconnected controller");
        client.SessionControllers = [];
        clock.Time = clock.Time.AddSeconds(91);
        client.LastActivityDate = clock.Time.UtcDateTime;
        Assert((await Read()).Count == 0, "Automatic progress cannot refresh client check-in");
        client.PlayState.IsPaused = true;
        Assert((await Read()).Single().Paused, "Recent pause");
        clock.Time = clock.Time.AddMinutes(4);
        Assert((await Read()).Count == 0, "Expired paused session");
        client.LastPlaybackCheckIn = clock.Time.UtcDateTime;
        client.NowPlayingItem = null;
        Assert((await Read()).Count == 0, "Stopped session");

        var episode = new Episode { Id = Guid.NewGuid(), ParentId = parent.Id, Name = "儿童剧" };
        client.FullNowPlayingItem = episode;
        client.NowPlayingItem = new BaseItemDto { Id = episode.Id, Name = episode.Name };
        outage = true;
        var series = (await Read()).Single();
        Assert(!series.IsMovie && series.OutroTicks is null, "Episode survives marker failure");
        outage = false;
        clock.Time = clock.Time.AddSeconds(61);
        Assert((await Read()).Single().OutroTicks == 1800, "Expired negative cache");
        clock.Time = clock.Time.AddMinutes(6);
        client.LastPlaybackCheckIn = clock.Time.UtcDateTime;
        stoppedDuringLookup = true;
        Assert((await Read()).Count == 0, "Session disappeared during lookup");
        try
        {
            await source.ReadAsync(new CancellationToken(true));
            throw new InvalidOperationException("Playback read did not observe cancellation");
        }
        catch (OperationCanceledException)
        {
            Console.WriteLine("PlaybackSource checks passed");
        }
    }

    private static void Assert(bool value, string message)
    {
        if (!value)
            throw new InvalidOperationException(message);
    }

    private sealed class FakeTime : TimeProvider
    {
        public DateTimeOffset Time { get; set; } = DateTimeOffset.UnixEpoch.AddDays(1);
        public override DateTimeOffset GetUtcNow() => Time;
    }

    // DispatchProxy exercises the installed SDK contracts without loading a Jellyfin server.
    public class Stub : DispatchProxy
    {
        private Func<string, object?[], object?> _handler = null!;

        public static T For<T>(Func<string, object?[], object?> handler) where T : class
        {
            var proxy = Create<T, Stub>();
            ((Stub)(object)proxy)._handler = handler;
            return proxy;
        }

        protected override object? Invoke(MethodInfo? method, object?[]? args) => _handler(method!.Name, args ?? []);
    }
}

using System.Globalization;
using Jellyfin.Database.Implementations.Enums;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.MediaSegments;
using MediaBrowser.Controller.Persistence;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Model;
using MediaBrowser.Model.MediaSegments;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.AutoSkip;

public sealed class Plugin : BasePlugin
{
    public Plugin()
    {
        // Jellyfin reads Version and CanUninstall during discovery, before registration.
        var assembly = typeof(Plugin).Assembly;
        var directory = Path.GetDirectoryName(assembly.Location)!;
        SetAttributes(assembly.Location, directory, assembly.GetName().Version!);
    }

    public override Guid Id => new("b10a93d8-0649-4da3-b45f-14b6da3ae683");
    public override string Name => "MoviePilot AutoSkip";
    public override string Description => "读取 MoviePilot 生成的片头、片尾时间。";
}

public sealed class Registration : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection services, IServerApplicationHost host)
        => services.AddSingleton<IMediaSegmentProvider, AutoSkipProvider>();
}

public sealed class AutoSkipProvider(IItemRepository items, ILogger<AutoSkipProvider> log)
    : IMediaSegmentProvider
{
    public string Name => "MoviePilot AutoSkip";

    private static string? Sidecar(BaseItem? item)
        => item is Video && Path.IsPathFullyQualified(item.Path ?? "")
            ? Path.ChangeExtension(item.Path, ".edl") : null;

    public ValueTask<bool> Supports(BaseItem item) => new(File.Exists(Sidecar(item)));

    public async Task<IReadOnlyList<MediaSegmentDto>> GetMediaSegments(
        MediaSegmentGenerationRequest request, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        var video = items.RetrieveItem(request.ItemId);
        if (video is null || Sidecar(video) is not { } path)
            return [];
        try
        {
            return await ReadAsync(path, video.Id, video.RunTimeTicks, cancellationToken);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            log.LogWarning(ex, "Cannot read AutoSkip markers for {ItemId}", request.ItemId);
            return [];
        }
    }

    public static async Task<IReadOnlyList<MediaSegmentDto>> ReadAsync(
        string path, Guid id, long? duration, CancellationToken token)
    {
        const int limit = 65536;
        await using var stream = File.OpenRead(path);
        if (stream.Length > limit) return [];
        var buffer = new byte[limit + 1];
        int count = await stream.ReadAtLeastAsync(buffer, buffer.Length, false, token);
        if (count > limit) return [];
        var text = System.Text.Encoding.UTF8.GetString(buffer, 0, count).TrimStart('\uFEFF');
        var result = new List<MediaSegmentDto>();
        foreach (var line in text.Split('\n'))
        {
            token.ThrowIfCancellationRequested();
            var fields = line.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
            if (fields.Length != 3 || fields[2] is not ("0" or "4")
                || !Ticks(fields[0], out long start) || !Ticks(fields[1], out long end)
                || end <= start || (duration > 0 && end > duration))
                continue;
            result.Add(new MediaSegmentDto
            {
                Id = Guid.NewGuid(), ItemId = id,
                Type = fields[2] == "0" ? MediaSegmentType.Intro : MediaSegmentType.Outro,
                StartTicks = start, EndTicks = end
            });
        }
        result.Sort((x, y) => x.StartTicks.CompareTo(y.StartTicks));
        for (int i = 1; i < result.Count; i++)
            if (result[i].StartTicks < result[i-1].EndTicks) return [];
        return result;
    }

    private static bool Ticks(string value, out long ticks)
    {
        ticks = 0;
        if (!decimal.TryParse(value, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var seconds)
            || seconds > long.MaxValue / (decimal)TimeSpan.TicksPerSecond)
            return false;
        ticks = (long)(seconds * TimeSpan.TicksPerSecond);
        return true;
    }

    // The files belong to MoviePilot or the user, even after Jellyfin removes an item.
    public Task CleanupExtractedData(Guid itemId, CancellationToken cancellationToken) => Task.CompletedTask;
}

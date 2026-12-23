using System.Globalization;
using Jellyfin.Database.Implementations.Enums;
using Jellyfin.Plugin.AutoSkip;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.MediaSegments;
using Microsoft.Extensions.DependencyInjection;

CultureInfo.CurrentCulture = new CultureInfo("fr-FR");
var plugin = new Plugin();
if (plugin.Version != typeof(Plugin).Assembly.GetName().Version || !File.Exists(plugin.AssemblyFilePath))
    throw new Exception("Plugin metadata");
_ = plugin.GetPluginInfo();
var services = new ServiceCollection();
new Registration().RegisterServices(services, null);
if (!services.Any(x => x.ServiceType == typeof(IMediaSegmentProvider)
    && x.ImplementationType == typeof(AutoSkipProvider))) throw new Exception("Registration");
var id = Guid.NewGuid();
var path = Path.Combine(Path.GetTempPath(), $"{id}.edl");
var provider = new AutoSkipProvider(null, null);
try
{
    File.WriteAllText(path, "\uFEFF90 110 4\r\n1.125\t25.3 0\n-1 10 0\n3 2 4\n0 99 3\n1 130 4\nNaN 10 0");
    foreach (var ext in new[] { ".strm", ".mkv" })
        if (!await provider.Supports(new Video { Path = Path.ChangeExtension(path, ext) }))
            throw new Exception(ext);
    var marks = await AutoSkipProvider.ReadAsync(path, id, 1200000000, default);
    if (marks.Count != 2 || marks[0].ItemId != id || marks[0].StartTicks != 11250000
        || marks[0].EndTicks != 253000000 || marks[0].Type != MediaSegmentType.Intro
        || marks[1].Type != MediaSegmentType.Outro) throw new Exception("Markers");
    foreach (var bad in new[] { "0 45 0\n40 80 4", new string(' ', 65536)+"1 2 0" })
    {
        File.WriteAllText(path, bad);
        if ((await AutoSkipProvider.ReadAsync(path, id, null, default)).Count != 0)
            throw new Exception("Invalid input");
    }
    await provider.CleanupExtractedData(id, default);
    if (!File.Exists(path)) throw new Exception("Deleted sidecar");
    Console.WriteLine("AutoSkip checks passed");
}
finally { File.Delete(path); }

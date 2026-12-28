"""从整理成功事件到 Jellyfin 回读的离线联调。禁止全库查询和任何真实服务调用。"""

import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / "plugins.v3/episodeartwork"
package = ModuleType("episode_robot")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
robot = importlib.import_module("episode_robot.automatic")
provider = importlib.import_module("episode_robot.provider")
ui = importlib.import_module("episode_robot.ui")
START = 1_800_000_000


class FakeJellyfin:
    def __init__(self, path):
        self.main = dict(
            Id="a" * 32,
            Type="Episode",
            Name="New Wind",
            SeriesId="b" * 32,
            SeriesName="剧集",
            Path="/tv/" + path.name,
            IndexNumber=1,
            ParentIndexNumber=1,
            RunTimeTicks=30 * 600_000_000,
            LockData=False,
            ProviderIds={},
        )
        self.items = {}
        self.lookups = []
        self.refreshes = []
        self.since = []
        self.saved = START

    def changed(self, since):
        self.since.append(since)
        if self.saved >= since:
            yield from self.items.values()

    def item(self, key):
        self.lookups.append(key)
        if key not in self.items:
            raise ValueError
        return self.items[key]

    def index(self):
        self.items = {self.main["Id"]: self.main}

    def refresh(self, key, title, *, images):
        assert title is True and images is False
        self.refreshes.append(key)

    def series(self, key):
        return "99"

    def season(self, series, season):
        assert series == "99" and season == 1
        return {1: {"id": 7001, "name": "新风", "runtime": 30}}

    def embedded(self, video):
        return ""


@pytest.fixture
def setup(tmp_path, monkeypatch):
    parent = tmp_path / "shows"
    parent.mkdir()
    video = parent / "剧集 S01E01.mkv"
    video.write_bytes(b"fake")
    cfg = {
        **ui.DEFAULTS,
        "enabled": True,
        "auto_titles": True,
        "auto_preview": False,
        "roots": str(parent),
        "chinese_roots": str(parent),
        "mapping": "/tv => " + str(parent),
    }
    source = FakeJellyfin(video)
    queue = robot.Queue(tmp_path, cfg)
    monkeypatch.setattr(robot, "history_since", lambda c: (998, set()))

    def run(seconds, current=queue):
        return robot.run(cfg, current, source, tmp_path / "backup", now=START + seconds)

    run(0)
    return video, cfg, source, queue, run


def test_delay_reboot_replay_and_refresh(setup, tmp_path):
    video, cfg, src, q, run = setup
    assert q.get("history") == 998
    assert q.enqueue([str(video)] * 2 + [str(tmp_path / "x.mp4")], START + 1) == 1
    assert run(80) is None
    assert run(92)["counts"] == {"retry": 1}
    assert len(src.since) == 2 and not src.lookups
    src.index()
    q = robot.Queue(tmp_path, cfg)
    assert run(275, q)["counts"] == {"updated": 1}
    nfo = video.with_suffix(".nfo")
    assert "<title>新风</title>" in nfo.read_text() and len(src.refreshes) == 1
    stamp = nfo.stat().st_mtime_ns
    src.main["Name"] = "新风"
    assert run(345, q)["counts"] == {"verified": 1}
    assert nfo.stat().st_mtime_ns == stamp and len(src.refreshes) == 1
    assert not q.status()["queued"]
    assert run(1000, q) is None and len(src.since) == 3
    q.request()
    assert run(86400, q)["discovery"]["matched"] == 0
    assert len(src.lookups) == 2


def test_recover_missed_event_and_delayed_jellyfin(setup, monkeypatch):
    video, cfg, src, q, run = setup
    monkeypatch.setattr(robot, "history_since", lambda c: (999, {str(video)}) if c == 998 else (999, set()))
    q.request()
    assert run(86400)["counts"] == {"retry": 1}
    assert q.get("history") == 999
    src.index()
    src.saved = START + 86400
    assert run(86600)["counts"] == {"updated": 1}
    assert src.since[-1] > START + 85000
    assert run(86700)["counts"] == {"sync": 1}
    assert len(src.refreshes) == 2
    src.main["Name"] = "新风"
    assert run(86800)["counts"] == {"verified": 1}


def test_preview_and_manual_independent(setup, tmp_path):
    video, cfg, src, q, run = setup
    cfg["auto_preview"] = True
    cfg["preview"] = False
    src.index()
    new = robot.Queue(tmp_path, cfg)
    assert new.db != q.db and run(5, new)["counts"] == {"ready": 1}
    assert not video.with_suffix(".nfo").exists() and not src.refreshes
    assert ui.automatic({**new.status(), "preview": True})


def test_pending_version_and_failure(setup, monkeypatch):
    video, cfg, src, q, run = setup
    path = str(video)
    q.enqueue([path], START)
    old = q.pending(START + 91)[0]
    q.enqueue([path], START + 100)
    q.finish(old, "", dict(status="keep"), START + 102)
    assert q.status()["queued"] == 1

    def fail(since):
        raise OSError

    monkeypatch.setattr(src, "changed", fail)
    q.request()
    with pytest.raises(OSError):
        run(1000)
    assert q.get("daily") and q.get("since") == START and q.status()["queued"] == 1


def test_retry_reacquires_changed_id(setup):
    video, cfg, src, q, run = setup
    src.index()
    q.request()
    assert run(2)["counts"] == {"updated": 1}
    src.main["Id"] = "e" * 32
    src.main["Name"] = "新风"
    src.saved = START + 40
    src.index()
    assert run(70)["counts"] == {"retry": 1}
    assert q.unindexed()
    assert run(1000)["counts"] == {"keep": 1}
    assert src.lookups[-1] == "e" * 32


def test_only_changes_and_pending_after_long_downtime(setup):
    video, cfg, src, q, run = setup
    paths = []
    for i in range(3 * robot.BATCH + 2):
        p = video.with_name(f"剧集 S01E{i + 2:02d}.mkv")
        p.write_bytes(b"test")
        paths.append(str(p))
        key = f"{i + 100:032x}"
        src.items[key] = {**src.main, "Path": "/tv/" + p.name, "Id": key, "Name": "无需更新"}
    q.enqueue(paths, START)
    q.request()
    assert run(86400 * 4)["counts"] == {"keep": robot.BATCH}
    assert not q.unindexed()
    for i in range(3):
        run(86400 * 4 + 60 * (i + 1))
    assert q.status()["queued"] == 0 and len(src.since) == 2
    assert len(src.lookups) == len(paths)


def test_incremental_query_only():
    obj = object.__new__(provider.Provider)
    calls = []

    def get(route, **params):
        assert route == "Items" and params["IncludeItemTypes"] == "Episode,Movie"
        assert params["MinDateLastSaved"].endswith("+00:00")
        pos = params["StartIndex"]
        calls.append(pos)
        return {"Items": [{"Id": f"{pos:032x}"}], "TotalRecordCount": 3}

    obj._get = get
    assert len(list(obj.changed(START))) == 3 and calls == [0, 1, 2]


@pytest.fixture
def plugin(setup, monkeypatch, tmp_path):
    video, cfg, src, q, run = setup
    for name in (
        "app",
        "app.sdk",
        "app.schemas",
        "app.schemas.types",
        "app.sdk.events",
        "app.sdk.security",
        "app.sdk.plugin",
        "app.sdk.logging",
    ):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sdk = sys.modules["app.sdk"]
    sdk.scheduler = SimpleNamespace()
    registry = {}
    sys.modules["app.schemas.types"].EventType = SimpleNamespace(TransferComplete="transfer")
    sys.modules["app.sdk.events"].eventmanager = SimpleNamespace(
        register=lambda e: lambda f: registry.setdefault(e, f)
    )
    sys.modules["app.sdk.plugin"]._PluginBase = object
    sys.modules["app.sdk.logging"].logger = SimpleNamespace(info=lambda x: None, warning=lambda x: None)
    sys.modules["app.sdk.security"].verify_token = lambda: None
    spec = importlib.util.spec_from_file_location("ep_entry", ROOT / "__init__.py")
    entry = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, entry)
    spec.loader.exec_module(entry)
    clock = [START]
    entry.time = lambda: clock[0]
    entry.automatic.time = SimpleNamespace(time=entry.time)
    entry.automatic.history_since = lambda n: (998, set())
    entry.Provider = lambda name: src
    unit = entry.EpisodeArtwork()
    saved = {}
    unit.get_data = saved.get
    unit.save_data = lambda k, v: saved.update({k: v})
    unit.get_data_path = lambda: tmp_path
    return unit, registry, clock, sdk


def test_host_event_and_cron_routes(setup, plugin):
    video, cfg, src, q, run = setup
    unit, events, clock, sdk = plugin
    unit.init_plugin({**cfg, "auto_titles": False})
    assert unit.get_service() == []
    unit.init_plugin(cfg)
    services = {v["id"]: v for v in unit.get_service()}
    assert set(services) == {"TitleQueue", "TitleDaily"}
    assert "hour='4'" in str(services["TitleDaily"]["trigger"])
    src.index()
    events["transfer"](
        unit,
        SimpleNamespace(
            event_data={
                "transferinfo": {
                    "success": True,
                    "target_item": {"type": "file", "storage": "local", "path": str(video)},
                }
            }
        ),
    )
    assert unit.report()["automatic"]["queued"] == 1 and not src.since[1:]
    clock[0] += 100
    services["TitleQueue"]["func"]()
    assert unit.report()["automatic"]["last"]["counts"] == {"updated": 1}
    assert src.refreshes == ["a" * 32]
    src.main["Name"] = "新风"
    clock[0] += 100
    services["TitleDaily"]["func"]()
    assert unit.report()["automatic"]["last"]["counts"] == {"verified": 1}
    assert unit.get_page()
    unit.stop_service()
    assert not unit.get_service()


def test_history_sdk_paging_and_watermark(setup, plugin, monkeypatch):
    video, cfg, src, q, run = setup
    _, _, _, sdk = plugin
    pages = []

    def records(filters, page):
        assert filters == {"status": True}
        assert page["sort"] == {"field": "id", "direction": "desc"}
        pages.append(page["page"])
        n = 98 - page["page"]
        return SimpleNamespace(
            has_next=True, items=[SimpleNamespace(id=n, status=True, dest=str(video), dest_storage="local")]
        )

    sdk.queries = SimpleNamespace(list_transfer_history=records)
    original = importlib.reload(robot)
    try:
        assert original.history_since(None) == (97, set())
        assert original.history_since(95) == (97, {str(video)})
        assert pages == [1, 1, 2, 3]
    finally:
        monkeypatch.setattr(robot, "history_since", lambda x: (998, set()))


def test_refresh_one_without_images():
    from contextlib import nullcontext
    from urllib.parse import parse_qs, urlparse

    def request(req, timeout):
        parts = urlparse(req.full_url)
        assert parts.path == "/Items/" + "b" * 32 + "/Refresh"
        assert req.get_method() == "POST" and timeout > 0
        assert parse_qs(parts.query) == {
            "MetadataRefreshMode": ["Default"],
            "ImageRefreshMode": ["None"],
            "Recursive": ["false"],
            "ReplaceAllImages": ["false"],
            "ReplaceAllMetadata": ["false"],
        }
        return nullcontext()

    obj = object.__new__(provider.Provider)
    obj.base, obj.headers, obj.opener = "http://localhost", {}, SimpleNamespace(open=request)
    obj.refresh("b" * 32, True, images=False)


def test_refresh_failure_recovers_from_nfo(setup, monkeypatch):
    video, cfg, src, q, run = setup
    src.index()
    q.request()
    with monkeypatch.context() as context:

        def offline(*args, **kwargs):
            raise OSError

        context.setattr(src, "refresh", offline)
        assert run(2)["counts"] == {"retry": 1}
    nfo = video.with_suffix(".nfo")
    stamp = nfo.stat().st_mtime_ns
    assert run(200)["counts"] == {"sync": 1}
    assert src.refreshes == [src.main["Id"]] and stamp == nfo.stat().st_mtime_ns
    src.main["Name"] = "新风"
    assert run(300)["counts"] == {"verified": 1}

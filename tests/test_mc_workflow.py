"""Run the plugin entry points, scheduler callbacks and HTTP contracts with isolated services."""

import importlib.util
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace, ModuleType

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins.v3/moviecollection"


def load_plugin(monkeypatch, jobs):
    def schedule(plugin, job, func, name, delay_seconds, func_kwargs):
        jobs[job] = (delay_seconds, lambda: func(**func_kwargs))
        return True

    def verify():
        return SimpleNamespace(super_user=True)

    def module(name, **attrs):
        mod = ModuleType(name)
        vars(mod).update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    module("app")
    module("app.schemas")
    module(
        "app.schemas.types",
        EventType=SimpleNamespace(TransferComplete="transfer", SubscribeDeleted="cancel"),
    )
    module("app.sdk", scheduler=SimpleNamespace(add_plugin_once_job=schedule))
    module("app.sdk.events", eventmanager=SimpleNamespace(register=lambda event: lambda fn: fn))
    module("app.sdk.plugin", _PluginBase=object)
    module("app.sdk.security", verify_token=verify)
    module(
        "app.sdk.logging",
        logger=SimpleNamespace(info=lambda s: None, warning=lambda s: None, error=lambda s: None),
    )
    spec = importlib.util.spec_from_file_location("mc_test", PLUGIN / "__init__.py")
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "mc_test", plugin)
    spec.loader.exec_module(plugin)
    return plugin


def item(mid, filename, library="local"):
    return dict(
        Id=filename,
        Name=f"远航 {mid}",
        Path="/films/" + filename,
        ProviderIds={"Tmdb": str(mid)},
        LibraryId=library,
    )


class Library:
    server_id = "test"

    def __init__(self):
        self.items = [
            item(1, "film-4k.mkv"),
            item(1, "film-1080p.mkv", "cloud"),
            item(2, "B.Part1.mkv"),
            item(2, "B.Part2.mkv"),
            item(3, "C.strm", "cloud"),
        ]

    def movies(self, ids):
        assert set(ids) == {"local", "cloud"}
        return list(self.items)

    def libraries(self):
        return dict(local="本地", cloud="云端")


class MP:
    def __init__(self):
        self.state = {4: dict(subscribed=True)}
        self.calls = []
        self.posts = []
        self.broken = False

    def detail(self, mid):
        self.calls.append(("detail", mid))
        return dict(id=mid, collection_id=42, collection_name="远航系列", poster="")

    def members(self, cid):
        self.calls.append(("members", cid))
        if self.broken:
            raise RuntimeError("sensitive URL must not be logged")
        return [
            dict(
                id=i,
                title=f"远航 {i}",
                date={7: "2999-01-01", 8: ""}.get(i, "2000-01-01"),
                poster="",
                original="",
            )
            for i in range(1, 9)
        ]

    def status(self, rows):
        return {row["id"]: self.state.get(row["id"], {}) for row in rows}

    def settings(self):
        return dict(rules=["客厅影院"], download="/downloads", library="/movies")

    def subscribe(self, movie):
        self.posts.append(movie["id"])
        self.state[movie["id"]] = dict(subscribed=True, sid="777")
        return "777"


@pytest.fixture
def fixture(monkeypatch, tmp_path):
    jobs, notes = {}, []
    mod = load_plugin(monkeypatch, jobs)
    jf, mp = Library(), MP()
    monkeypatch.setattr(mod.jelly, "connect", lambda name: jf)
    monkeypatch.setattr(mod.pilot, "connect", lambda config: mp)
    inst = mod.MovieCollection()
    inst.get_data_path = lambda name: tmp_path
    inst.post_message = lambda **kw: notes.append(kw["text"])
    inst.init_plugin(dict(enabled=True, libraries=["local", "cloud"]))
    app = FastAPI()
    for route in inst.get_api():
        assert route.pop("auth") == "bear"
        app.add_api_route(**route)
    with TestClient(app) as http:

        def act(action, **kwargs):
            return http.post("/action", json=dict(action=action, **kwargs)).raise_for_status().json()

        def series():
            return http.get("/state").json()["report"]["series"][0]

        yield SimpleNamespace(**locals())


def init(f):
    assert f.act("scan")["message"]
    assert f.inst.state()["busy"]
    f.jobs.pop("scan")[1]()
    assert f.act("flag", key="ignored", cid=42, mid=6, value=True)["message"]
    return f.series()


def test_manifest_authorization_and_config(fixture):
    f = fixture
    manifest = json.loads((ROOT / "package.v3.json").read_text())["MovieCollection"]
    assert manifest["version"] == f.inst.plugin_version and manifest["name"] == f.inst.plugin_name
    mode, path = f.inst.get_render_mode()
    assert mode == "vue" and (PLUGIN / path / "remoteEntry.js").is_file()
    assert f.http.get("/libraries").json()["libraries"] == f.jf.libraries()
    assert len(f.inst.get_service()) == 1
    assert f.inst.get_form()[1]["auto"] is f.inst.get_form()[1]["sync"] is False
    assert f.http.post("/action", json={"action": "flag", "value": "false"}).status_code == 422
    f.app.dependency_overrides[f.mod.verify_token] = lambda: SimpleNamespace(super_user=False)
    assert f.http.get("/state").status_code == 403
    assert f.http.post("/action", json={"action": "scan"}).status_code == 403


def test_voyage_to_library_with_transfer_and_no_duplicate(fixture):
    f = fixture
    s = init(f)
    assert (s["owned"], s["total"], s["missing"], s["available"]) == (3, 6, 3, 1)
    assert [m["id"] for m in s["movies"] if m["available"]] == [5]
    assert len(s["movies"][1]["versions"]) == 2
    assert "STRM" in s["movies"][2]["versions"][0]
    assert not f.mp.posts and len(f.mp.calls) == 4
    assert f.act("flag", cid=42, key="follow", value=True)["message"]
    assert f.act("preview", cid=42, ids=[4, 5]).get("error")
    preview = f.act("preview", cid=42, ids=[5])
    assert preview["settings"]["rules"] == ["客厅影院"]
    token = preview["token"]
    assert f.act("subscribe", token=token, ids=[5])["results"] == [dict(title="远航 5", message="新增")]
    assert f.act("subscribe", token=token, ids=[5]).get("error")
    assert f.mp.posts == [5] and len(f.mp.calls) == 4
    assert f.series()["owned"] == 3
    event = SimpleNamespace(event_data=dict(mediainfo=dict(type="电影", tmdb_id=5)))
    f.inst.transferred(event)
    f.inst.transferred(event)
    assert list(f.jobs) == ["transfer"] and f.jobs["transfer"][0] == 60
    f.jobs.pop("transfer")[1]()
    assert f.series()["owned"] == 3 and "待入库" in f.series()["movies"][4]["reasons"]
    f.jf.items.append(item(5, "E.mkv"))
    f.inst.run("scheduled")
    assert f.series()["owned"] == 4 and f.series()["available"] == 0
    assert len(f.notes) == 1 and "已入库" in f.notes[0]
    f.jf.items.append(item(4, "D.mkv"))
    f.inst.run("scheduled")
    assert f.series()["owned"] == 5 and not f.series()["complete"]
    f.inst.run("scheduled")
    assert len(f.notes) == 2 and f.mp.posts == [5]
    f.jf.items.append(item(6, "F.mkv"))
    f.inst.run("scheduled")
    assert "已收齐" in f.notes[-1] and f.series()["complete"]


@pytest.mark.parametrize(
    "condition", ["in_library", "downloading", "change", "cancel", "concurrent", "lost"]
)
def test_before_post_recheck_and_durable_ticket(fixture, condition):
    f = fixture
    init(f)
    tx = f.act("preview", cid=42, ids=[5])["token"]

    def submit():
        return f.inst.action(f.mod.Command(action="subscribe", token=tx, ids=[5]))

    if condition == "in_library":
        f.jf.items.append(item(5, "E.mkv"))
    elif condition == "downloading":
        f.mp.state[5] = dict(downloading=True)
    elif condition == "change":
        f.mp.settings = lambda: dict(rules=["changed"])
    elif condition == "cancel":
        f.inst.deleted(
            SimpleNamespace(
                event_data=dict(subscribe_info=dict(type="电影", media_source="themoviedb", media_id="5"))
            )
        )
    elif condition == "concurrent":
        arrival = Barrier(3)

        def parallel():
            arrival.wait()
            return submit()

        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: parallel(), range(3)))
        assert len([x for x in results if "results" in x]) == 1
        assert f.mp.posts == [5]
        return
    elif condition == "lost":

        def post(row):
            f.mp.posts.append(row["id"])
            raise TimeoutError()

        f.mp.subscribe = post
        assert submit()["results"][0]["message"] == "结果待确认"
        f.inst.run("scheduled")
        assert f.series()["movies"][4]["held"]
        assert "error" in f.act("preview", cid=42, ids=[5])
        assert f.mp.posts == [5]
        return
    submit()
    assert not f.mp.posts


def test_old_report_on_failure_and_choice_survives_clear(fixture):
    f = fixture
    old = init(f)
    f.mp.broken = True
    f.inst.run("force")
    assert f.inst.state()["error"] and "sensitive" not in f.inst.state()["error"]
    assert f.series() == old
    assert f.act("preview", cid=42, ids=[5]).get("error")
    f.mp.broken = False
    f.act("clear")
    f.inst.run()
    assert f.series()["movies"][5]["ignored"] and not f.mp.posts
    f.jf.items.clear()
    f.inst.run()
    assert f.inst.state()["error"] and f.series() == old


def test_manual_identity_fix_and_removed_movie_hold(fixture):
    f = fixture
    f.jf.items.append(dict(Id="id-5", Name="远航 5", Path="/movies/other.mkv", ProviderIds={}))
    init(f)
    assert f.series()["movies"][4]["review"]
    assert f.act("fix", item="id-5", mid=5).get("message")
    assert f.series()["owned"] == 4 and not f.jf.items[-1]["ProviderIds"]
    f.jf.items.pop()
    f.inst.run()
    assert f.series()["movies"][4]["held"]
    assert f.act("flag", cid=42, mid=5, key="resume", value=True)["message"]
    assert f.series()["movies"][4]["available"]


def test_other_library_transfer_never_introduces_unrelated_series(fixture):
    f = fixture
    old = init(f)
    f.mp.calls.clear()
    f.inst.transferred(SimpleNamespace(event_data=dict(mediainfo=dict(type="电影", tmdb_id=999))))
    f.jobs.pop("transfer")[1]()
    assert f.series() == old
    assert not f.mp.calls
    assert not f.mp.posts


def test_forced_recheck_of_nonempty_drop_keeps_removal_hold(fixture):
    f = fixture
    init(f)
    f.jf.items = f.jf.items[:2]
    f.inst.run()
    assert f.inst.state()["error"]
    f.inst.run("scheduled")
    assert f.inst.state()["error"]
    f.inst.run("force")
    assert not f.inst.state()["error"]
    s = f.series()
    assert s["owned"] == 1 and all(m["held"] for m in s["movies"][1:3])
    assert not f.mp.posts


def test_error_not_reset_by_partial_event_and_queue_recovered(fixture):
    f = fixture
    init(f)
    f.mp.broken = True
    f.inst.run("force")
    f.inst.transferred(SimpleNamespace(event_data=dict(mediainfo=dict(type="电影", tmdb_id=5))))
    f.mp.broken = False
    f.jobs.pop("transfer")[1]()
    assert f.inst.state()["error"]
    f.inst.run("force")
    assert not f.inst.state()["error"]
    f.jobs.pop("transfer")[1]()
    assert f.series()["movies"][4]["status"] == "待入库"


def test_confirmed_processing_without_subscription_is_not_resubmitted(fixture):
    f = fixture
    init(f)

    def post(row):
        f.mp.posts.append(row["id"])
        f.mp.state[5] = dict(subscribed=False, downloading=True)
        return "42"

    f.mp.subscribe = post
    token = f.act("preview", cid=42, ids=[5])["token"]
    assert f.act("subscribe", token=token, ids=[5])["results"][0]["message"] == "已在处理"
    f.mp.state.pop(5)
    f.inst.run("scheduled")
    assert f.series()["movies"][4]["held"]
    assert f.act("preview", cid=42, ids=[5]).get("error")
    assert f.mp.posts == [5]


def test_new_installment_invalidates_only_affected_collection(fixture):
    f = fixture
    init(f)
    members = f.mp.members
    f.mp.calls.clear()
    f.mp.members = lambda cid: members(cid) + [dict(id=9, title="远航 9", date="2022-06-01")]
    f.jf.items.append(item(9, "movie-9.mkv"))
    f.inst.transferred(SimpleNamespace(event_data=dict(mediainfo=dict(type="电影", tmdb_id=9))))
    f.jobs.pop("transfer")[1]()
    assert f.series()["owned"] == 4 and f.series()["total"] == 7
    assert f.mp.calls == [("detail", 9), ("members", 42)]
    assert not f.mp.posts


def test_incomplete_series_page_stops_writes_until_full_scan(fixture):
    f = fixture
    old = init(f)
    members = f.mp.members
    f.mp.members = lambda cid: members(cid)[:3]
    f.inst.run("force")
    assert f.inst.state()["error"]
    assert f.series() == old and not f.series()["complete"]
    assert "error" in f.act("preview", cid=42, ids=[5])


def test_acknowledged_history_never_bypasses_active_task_check(fixture):
    f = fixture
    f.mp.state[5] = dict(historical=True, uncertain="仅有历史记录")
    init(f)
    assert f.series()["movies"][4]["held"]
    assert f.act("flag", cid=42, mid=5, key="resume", value=True)["message"]
    token = f.act("preview", cid=42, ids=[5])["token"]
    f.mp.state[5] = dict(downloading=True)
    assert f.act("subscribe", token=token, ids=[5])["results"][0]["message"] == "下载中"
    assert not f.mp.posts

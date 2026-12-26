"""Phase 3 and 4 acceptance with the real reconciliation service and SQLite journal."""

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

# The plugin initializer requires a running MP host. Load only the service package.
package = ModuleType("mc_automation")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "plugins.v3/moviecollection")]
sys.modules[package.__name__] = package
from mc_automation import service
from mc_automation.store import Refusal, Store


class Clock(datetime):
    offset = 0

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 26, 9, tzinfo=tz) + timedelta(days=cls.offset)


def item(mid):
    return dict(
        Type="Movie",
        Id=f"jf{mid}",
        Name=f"电影{mid}",
        LibraryId="lib",
        ProviderIds={"Tmdb": str(mid)},
        Path=f"/films/movie-{mid}.mkv",
    )


class Jellyfin:
    server_id = "test-server"

    def __init__(self):
        self.rows = {mid: item(mid) for mid in (1, 2, 3)}
        self.boxes = {}
        self.contents = {}
        self.writes = []

    def movies(self, library_ids, movie_id=None):
        assert library_ids == ["lib"]
        return [dict(row) for mid, row in self.rows.items() if movie_id is None or mid == movie_id]

    def collections(self):
        return list(self.boxes.values())

    def members(self, key):
        return list(self.contents[key])

    def create(self, name, ids):
        self.writes.append(("create", name, ids))
        self.boxes["new"] = dict(Type="BoxSet", Id="new", Name=name, LockData=False)
        self.contents["new"] = [dict(Id=k) for k in ids]
        return "new"

    def append(self, key, ids):
        self.writes.append(("append", key, ids))
        self.contents[key].extend(dict(Id=k) for k in ids)


class Pilot:
    zone = timezone(timedelta(hours=8))

    def __init__(self, target):
        self.groups = {42: list(range(1, 9))}
        self.targets = dict(download=str(target), library=str(target), rules=["客厅影院"])
        self.active = {}
        self.states = {}
        self.theatrical = set()
        self.posts = []
        self.timeouts = set()

    def detail(self, mid):
        cid = next(k for k, ids in self.groups.items() if mid in ids)
        return dict(id=mid, collection_id=cid, collection_name=f"系列{cid}", poster="")

    def members(self, cid):
        return [dict(id=mid, title=f"电影{mid}", date=f"2020-01-{mid:02}") for mid in self.groups[cid]]

    def settings(self):
        return dict(self.targets)

    def released(self, mid):
        return mid not in self.theatrical

    def status(self, movies):
        return {
            mid: dict(
                subscribed=mid in self.active, sid=self.active.get(mid, ""), **self.states.get(mid, {})
            )
            for mid in (m["id"] for m in movies)
        }

    def subscribe(self, movie):
        mid = movie["id"]
        self.posts.append(mid)
        if mid in self.timeouts:
            raise TimeoutError
        self.active[mid] = str(mid + 100)
        return self.active[mid]


class Automation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "operations.db"
        self.jf = Jellyfin()
        self.mp = Pilot(self.db.parent)
        self.cfg = dict(service.DEFAULTS, enabled=True, libraries=["lib"])
        Clock.offset = 0
        clock = patch.object(service, "datetime", Clock)
        clock.start()
        self.addCleanup(clock.stop)
        space = patch.object(service.shutil, "disk_usage", return_value=SimpleNamespace(free=500 * 10**9))
        self.usage = space.start()
        self.addCleanup(space.stop)

    def manager(self, **kwargs):
        # Simulate a new plugin invocation. Preferences, bindings and quotas must survive.
        return service.Manager(Store(self.db), dict(self.cfg, **kwargs), self.jf, self.mp)

    def authorize(self):
        self.cfg["auto"] = True
        first = self.manager().scan(automate=True)
        for series in first["series"]:
            self.manager().flag(series["id"], 0, "automatic", True)
        self.assertFalse(self.mp.posts)

    def test_five_eligible_across_two_series_share_three_slots_per_day(self):
        self.mp.groups = {42: list(range(1, 8)), 43: [21, 22, 23]}
        self.jf.rows.update({mid: item(mid) for mid in (21, 22)})
        self.authorize()
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [23, 4, 5])  # complete the one-away series first
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [23, 4, 5])
        Clock.offset = 1
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [23, 4, 5, 6, 7])

    def test_global_toggle_series_authorization_and_thresholds(self):
        m = self.manager()
        m.scan()
        with self.assertRaises(Refusal):
            m.flag(42, 0, "automatic", True)
        m.flag(42, 0, "follow", True)
        self.manager(auto=True).scan(automate=True)
        self.manager(auto=True).flag(42, 0, "automatic", True)
        self.manager().scan(automate=True)
        self.manager(auto=True, min_owned=4).scan(automate=True)
        self.manager(auto=True, percent=38).scan(automate=True)
        self.manager(auto=True).scan()  # ordinary inventory must remain read-only
        self.assertFalse(self.mp.posts)
        self.manager(auto=True, percent=37).scan(automate=True)
        self.assertEqual(self.mp.posts, [4, 5, 6])

    def test_storage_and_rule_configuration_fail_closed(self):
        self.mp.groups[42] = [1, 2, 3, 4]
        self.authorize()
        good = self.mp.settings()
        for bad in (dict(download=""), dict(library=str(self.db.parent / "missing")), dict(rules=[])):
            with self.subTest(bad=bad):
                self.mp.targets = dict(good, **bad)
                self.manager().scan(automate=True)
                self.assertFalse(self.mp.posts)
        self.mp.targets = good
        self.usage.side_effect = OSError("unmounted")
        self.manager().scan(automate=True)
        self.usage.side_effect = None
        self.usage.return_value = SimpleNamespace(free=500 * 10**9 - 1)
        self.manager().scan(automate=True)
        self.assertFalse(self.mp.posts)
        self.usage.reset_mock()
        self.usage.return_value = SimpleNamespace(free=500 * 10**9)
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [4])
        self.usage.assert_called_once()  # download and library share one volume

    def test_ignored_theatrical_and_inflight_movies_do_not_spend_slots(self):
        self.authorize()
        self.manager().flag(42, 0, "ignored", True)
        self.manager().scan(automate=True)
        self.assertFalse(self.mp.posts)
        self.manager().flag(42, 0, "ignored", False)
        self.manager().flag(42, 4, "ignored", True)
        self.mp.theatrical.add(5)
        self.mp.states[6] = dict(downloading=True)
        self.mp.states[7] = dict(pending=True)
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [8])

    def test_cancelled_subscription_requires_manual_release_and_reauthorization(self):
        self.mp.groups[42] = [1, 2, 3, 4]
        self.mp.active[4] = "existing"
        self.authorize()
        del self.mp.active[4]
        result = self.manager().scan(automate=True)
        movie = result["series"][0]["movies"][-1]
        self.assertTrue(movie["held"])
        self.manager().flag(42, 4, "resume", True)
        self.manager().scan(automate=True)
        self.assertFalse(self.mp.posts)
        self.manager().flag(42, 0, "automatic", True)
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [4])

    def test_timeout_occupies_a_slot_and_survives_restart(self):
        self.authorize()
        self.mp.timeouts.add(4)
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [4, 5, 6])
        self.assertEqual(Store(self.db).holds()[4], "结果待确认")
        self.manager().scan(automate=True)
        self.assertEqual(self.mp.posts, [4, 5, 6])

    def test_transfer_event_waits_for_index_even_after_restart(self):
        self.mp.groups[42] = [1, 2, 3, 4]
        self.authorize()
        self.manager().scan(affected={4}, automate=True)
        report = self.manager().scan(automate=True)
        self.assertEqual(report["series"][0]["movies"][-1]["status"], "待入库")
        self.jf.rows[4] = item(4)
        report = self.manager().scan(automate=True)
        self.assertTrue(report["series"][0]["complete"])
        self.assertFalse(self.mp.posts)

    def preview_box(self, **kwargs):
        m = self.manager()
        return m.box(m.require(42)[1], m.source(False), **kwargs)

    def test_preview_apply_incremental_sync_then_disable_and_subscribe(self):
        self.cfg["sync"] = True
        self.manager().scan()
        preview = self.preview_box()
        self.assertEqual(preview["add"], ["电影1", "电影2", "电影3"])
        self.assertFalse(self.jf.writes)
        self.manager().apply_box(preview["token"])
        self.assertEqual(self.jf.writes, [("create", "系列42", ["jf1", "jf2", "jf3"])])
        with self.assertRaises(Refusal):
            self.manager().apply_box(preview["token"])
        self.jf.rows[4] = item(4)
        self.manager().scan(affected={4}, automate=True)
        self.manager().scan(automate=True)
        self.assertEqual(self.jf.writes[1:], [("append", "new", ["jf4"])])
        self.cfg["sync"] = False
        self.jf.rows[5] = item(5)
        report = self.manager().scan(automate=True)
        self.assertEqual(report["series"][0]["owned"], 5)
        with self.assertRaises(Refusal):
            self.preview_box()
        ticket = self.manager().preview(42, [6])
        self.manager().subscribe(ticket["token"], [6])
        self.assertEqual(self.mp.posts, [6])
        self.assertEqual(len(self.jf.writes), 2)

    def test_disputed_new_member_never_reaches_bound_collection(self):
        self.cfg["sync"] = True
        self.mp.groups = {42: [1, 2, 3, 4], 43: [21, 22, 23]}
        self.jf.rows.update({mid: item(mid) for mid in (21, 22)})
        self.manager().scan()
        self.manager().apply_box(self.preview_box()["token"])
        self.mp.groups[43].append(4)
        self.jf.rows[4] = item(4)
        report = self.manager().scan(force=True, automate=True)
        self.assertEqual({s["id"] for s in report["series"] if s["review"]}, {42, 43})
        self.assertEqual(self.jf.writes, [("create", "系列42", ["jf1", "jf2", "jf3"])])
        with self.assertRaises(Refusal):
            self.preview_box()

    def test_named_manual_collection_requires_binding_and_rechecks_preview(self):
        self.cfg["sync"] = True
        self.jf.boxes["manual"] = dict(Type="BoxSet", Id="manual", Name="系列42", LockData=False)
        self.jf.contents["manual"] = [item(1), item(99)]
        self.manager().scan()
        self.assertNotIn("token", self.preview_box())
        plan = self.preview_box(bind="manual")
        self.assertEqual(plan["add"], ["电影2", "电影3"])
        self.jf.contents["manual"].append(item(2))
        with self.assertRaises(Refusal):
            self.manager().apply_box(plan["token"])
        self.assertFalse(self.jf.writes)
        plan = self.preview_box(bind="manual")
        self.manager().apply_box(plan["token"])
        self.assertEqual(self.jf.writes, [("append", "manual", ["jf3"])])
        self.assertIn(item(99), self.jf.contents["manual"])


if __name__ == "__main__":
    unittest.main()

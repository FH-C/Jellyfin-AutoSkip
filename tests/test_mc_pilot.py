"""Offline MoviePilot v3 contracts. No live credentials, sockets or MP runtime required."""

import io
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins.v3/moviecollection"))
import pilot


def media(mid, **kwargs):
    return dict(media_source="themoviedb", media_id=str(mid), type="电影", title=f"远航 {mid}", **kwargs)


def member(mid):
    return dict(id=mid, title=f"远航 {mid}", original=f"Voyage {mid}", date="2001-02-03")


def response(data, msg="", success=True):
    return io.BytesIO(json.dumps(dict(success=success, data=data, message=msg)).encode())


def query(rows=()):
    def fetch(filters, page):
        assert filters["media_types"] == ["电影"]
        assert page["count"] <= 200 and page["sort"]["field"] == "id"
        found = [r for r in rows if "media_id" not in filters or r.media_id == filters["media_id"]]
        start = (page["page"] - 1) * page["count"]
        return Obj(total=len(found), items=found[start : start + page["count"]], page=page["page"])

    return Mock(side_effect=fetch)


def record(mid, **kwargs):
    return Obj(id=mid, media_id=str(mid), media_source="themoviedb", **kwargs)


class PilotTest(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.sdk = Obj(
            list_subscriptions=query(),
            list_download_history=query(),
            list_subscription_history=query(),
            list_transfer_history=query(),
        )
        self.client = pilot.Client(self.api, self.sdk, timezone.utc)
        self.settings = Obj(PORT=3001, API_V1_STR="/api/v1", API_TOKEN="secret", TZ="Asia/Shanghai")
        self.settings.TMDB_IMAGE_URL = lambda path, size: f"https://mirror.invalid/t/p/{size}{path}"

    def test_sdk_native_collection_and_release(self):
        tmdb = Mock(
            return_value=dict(
                id=11,
                title="远航",
                poster_path="/poster.jpg",
                belongs_to_collection={"id": 10, "name": "远航系列"},
                release_dates={
                    "results": [
                        {"release_dates": [{"release_date": "2011-02-01T00:00:00.000Z", "type": 5}]}
                    ]
                },
            )
        )
        modules = {
            "app.sdk": Obj(queries=self.sdk),
            "app.sdk.config": Obj(settings=self.settings),
            "app.schemas.types": Obj(MediaType=Obj(MOVIE="电影")),
            "app.sdk.plugin": Obj(PluginChain=lambda: Obj(tmdb_info=tmdb)),
        }
        with patch.dict(sys.modules, modules), patch.object(pilot, "build_opener") as opener:
            client = pilot.connect({"host": "https://ignored.invalid/"})
            self.assertEqual(
                client.detail(11),
                dict(
                    id=11,
                    title="远航",
                    collection_id=10,
                    collection_name="远航系列",
                    poster="https://mirror.invalid/t/p/w500/poster.jpg",
                ),
            )
            tmdb.assert_called_once_with(tmdbid=11, mtype="电影")
            self.assertTrue(client.released(11))
            tmdb.return_value["belongs_to_collection"] = None
            self.assertEqual(client.detail(11)["collection_id"], 0)
            tmdb.return_value["belongs_to_collection"] = {}
            with self.assertRaises(RuntimeError):
                client.detail(11)
            opener.return_value.open.assert_not_called()

    def test_detail_fallback_must_distinguish_missing_from_null(self):
        self.api.return_value = media(11, collection_id=None, tmdb_info=None)
        with self.assertRaises(RuntimeError):
            self.client.detail(11)
        self.api.return_value = media(
            11, collection_id=99, poster_path="https://img.invalid/a?token=secret"
        )
        self.assertEqual(self.client.detail(11)["poster"], "https://img.invalid/a")
        self.api.assert_called_with("/media/11", media_source="themoviedb", type_name="movie")
        self.api.return_value = media(
            11, collection_id=99, tmdb_info={"belongs_to_collection": {"id": 23}}
        )
        with self.assertRaises(RuntimeError):
            self.client.detail(11)
        with self.assertRaises(RuntimeError):
            self.client.detail(12)

    def test_release_gate(self):
        for kind, day, allowed in [
            (3, "2010-01-01", False),
            (4, "9999-01-01", False),
            (5, "2019-02-29", False),
            (4, "2001-01-01T00:00:00.000Z", True),
        ]:
            self.api.return_value = media(9, release_dates=[dict(type=kind, date=day)])
            self.assertIs(self.client.released(9), allowed)

    def test_unexpanded_native_release_data_uses_mp_date(self):
        self.client.tmdb = lambda mid: dict(id=mid, title="远航", belongs_to_collection=None)
        self.api.return_value = media(9, release_dates=[dict(type=4, date="2011-01-01")])
        self.assertTrue(self.client.released(9))
        self.api.return_value = media(8, release_dates=[dict(type=4, date="2011-01-01")])
        self.assertFalse(self.client.released(9))

    def test_paginated_and_repeated_collections(self):
        first = [media(i) for i in range(1, 21)]
        self.api.side_effect = [first, [media(21, original_title="Voyage", release_date="unknown")]]
        movies = self.client.members(8)
        self.assertEqual(len(movies), 21)
        self.assertEqual(movies[-1], dict(id=21, title="远航 21", original="Voyage", date="", poster=""))
        self.api.assert_called_with("/tmdb/collection/8", page=2, count=20)
        for pages in [[first, first], [first, [], []], [[]], [[media(1, collection_id=5)]]]:
            self.api.side_effect = pages
            with self.assertRaises(RuntimeError):
                self.client.members(8)
        self.api.side_effect = [first, [], first]
        self.assertEqual(len(self.client.members(8)), 20)

    def test_status_batches_and_sdk_identity(self):
        self.sdk.list_subscriptions = query([record(i) for i in range(1, 202)])
        batches = []

        def fetch(route, **kwargs):
            if route == "/media/status":
                batch = kwargs["body"]
                batches.append(len(batch))
                self.assertEqual(batch[0]["mtype"], "电影")
                return [dict(subscribed=False, item_id="item", server="家庭影院") for _ in batch]
            if route == "/transfer/queue/page":
                return {"total": 0, "pending_total": 0}
            return []

        self.api.side_effect = fetch
        result = self.client.status([member(i) for i in range(151, 202)])
        self.assertEqual(batches, [50, 1])
        self.assertEqual(self.sdk.list_subscriptions.call_count, 2)
        self.assertEqual(result[201]["other"], "家庭影院")
        self.assertEqual(result[201]["sid"], "201")
        self.assertTrue(result[201]["subscribed"])

    def test_status_does_not_invent_active_tasks_or_cancellations(self):
        self.sdk.list_subscription_history = query([record(4)])
        self.sdk.list_download_history = query(
            [record(1, download_hash="ABC"), record(2, download_hash="old")]
        )
        self.sdk.list_transfer_history = query(
            [
                record(3, status=True, date=datetime.now(timezone.utc).isoformat()),
                record(5, status=True, date="2012-01-01 00:00:00"),
            ]
        )
        self.api.side_effect = [
            [dict(subscribed=False) for _ in range(9)],
            [
                {"hash": "abc"},
                {"media": media(6)},
                {"media": {**media(9), "type": "电视剧"}},
                {"name": "Voyage.8.4K"},
            ],
            {"total": 1, "pending_total": 0},
            [{"media": media(7)}],
        ]
        result = self.client.status([member(i) for i in range(1, 10)])
        self.assertEqual([i for i, state in result.items() if state["downloading"]], [1, 6])
        self.assertEqual([i for i, state in result.items() if state["pending"]], [3, 7])
        self.assertEqual([i for i, state in result.items() if state["uncertain"]], [2, 4, 5, 8])
        self.assertFalse(any(state["cancelled"] for state in result.values()))
        self.assertFalse(any(result[9].values()))

    def test_status_fails_closed(self):
        for pages in [[[]], [[dict(subscribed=False)], [], {"total": 1, "pending_total": 0}, []]]:
            self.api.side_effect = pages
            with self.assertRaises(RuntimeError):
                self.client.status([member(1)])
        self.api.side_effect = [[dict(subscribed=False)], [], {"total": 0, "pending_total": 3}]
        self.assertTrue(self.client.status([member(1)])[1]["uncertain"])
        self.api.side_effect = [[dict(subscribed=False)], [], {"total": 0, "pending_total": 0}]
        self.sdk.list_transfer_history.side_effect = RuntimeError("secret")
        with self.assertRaises(RuntimeError) as error:
            self.client.status([member(1)])
        self.assertEqual(self.sdk.list_transfer_history.call_args.kwargs["filters"]["media_id"], "1")
        self.assertNotIn("secret", str(error.exception))

    def test_rule_and_path_precedence(self):
        dirs = [
            dict(name="兜底", priority=3, media_type="", download_path="/all", library_path="/other"),
            dict(name="电影", priority=1, media_type="电影", download_path="/dl", library_path="/films"),
            dict(name="剧集", priority=0, media_type="电视剧", download_path="/tv"),
        ]
        settings = {
            "DefaultMovieSubscribeConfig": {},
            "Directories": dirs,
            "SubscribeFilterRuleGroups": ["客厅影院"],
        }

        def fetch(route, **kwargs):
            if route == "/rule/groups":
                return {"rule_groups": [dict(name=g, syntax_valid=True) for g in ("客厅影院", "模板")]}
            return {"value": settings[route.split("/")[-1]]}

        self.api.side_effect = fetch
        self.assertEqual(
            self.client.settings(), dict(rules=["客厅影院"], download="/dl", library="/films")
        )
        settings["DefaultMovieSubscribeConfig"] = dict(filter_groups=["模板"], save_path="/all/custom")
        self.assertEqual(
            self.client.settings(), dict(rules=["模板"], download="/all/custom", library="/other")
        )
        settings["DefaultMovieSubscribeConfig"] = dict(filter_groups=["已删除"])
        dirs[1]["media_category"] = "动画"
        self.assertEqual(self.client.settings(), dict(rules=[], download="", library=""))
        dirs[1]["storage"] = "cloud"
        self.assertEqual(pilot._targets(dirs, "电影"), ("", ""))

    def test_local_transport_and_single_write_contract(self):
        opener = Mock()
        with patch.object(pilot, "build_opener", return_value=opener):
            self.client.api = pilot._LocalAPI(self.settings)
        opener.open.return_value = response({"id": 73})
        self.assertEqual(self.client.subscribe(member(8)), "73")
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:3001/api/v1/subscribe/")
        self.assertEqual(req.get_header("X-api-key"), "secret")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(
            json.loads(req.data),
            dict(
                type="电影",
                media_source="themoviedb",
                media_id="8",
                best_version=0,
                best_version_full=0,
                name="远航 8",
                year="2001",
            ),
        )
        opener.open.return_value = response({"id": 73}, msg="订阅已存在")
        with self.assertRaises(pilot.AlreadySubscribed) as error:
            self.client.subscribe(member(8))
        self.assertEqual(error.exception.sid, "73")
        for failure in [
            TimeoutError("secret"),
            HTTPError(req.full_url, 403, "secret", {}, io.BytesIO()),
            response({}, "secret", False),
            response({"id": None}),
            io.BytesIO(b"secret"),
        ]:
            opener.open.reset_mock()
            opener.open.side_effect = [failure]
            with self.assertRaises(RuntimeError) as error:
                self.client.subscribe(member(8))
            self.assertNotIn("secret", str(error.exception))
            opener.open.assert_called_once()


if __name__ == "__main__":
    unittest.main()

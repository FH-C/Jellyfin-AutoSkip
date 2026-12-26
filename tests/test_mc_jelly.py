"""Exercise the Jellyfin adapter with in-memory transports only."""

import io
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins.v3/moviecollection"))
import jelly


def page(rows, offset=0, total=None):
    return dict(Items=rows, StartIndex=offset, TotalRecordCount=len(rows) if total is None else total)


def item(mid, suffix="", ext="mkv"):
    return dict(
        Id=f"m{mid}{suffix}",
        Type="Movie",
        Name=f"远航{mid}",
        ProviderIds={"Tmdb": str(mid)},
        Path=f"/电影/远航{mid}{suffix}.{ext}",
    )


def box(key="b", **fields):
    return dict(dict(Id=key, Type="BoxSet", Name="远航", LockData=False), **fields)


MOVIES = page(
    [
        dict(Id="a", Name="本地", CollectionType="movies"),
        dict(Id="b", Name="云盘", CollectionType="movies"),
        dict(Id="tv", Name="剧集", CollectionType="tvshows"),
    ]
)


class Adapter(unittest.TestCase):
    def setUp(self):
        self.opener = Mock()
        self.calls = []
        self.responses = [{"Id": "server-1"}]

        def request(req, timeout):
            self.assertNotIn("secret", req.full_url)
            self.assertIn('Token="secret"', req.get_header("Authorization"))
            url = urlsplit(req.full_url)
            self.calls.append((req.get_method(), url.path, parse_qs(url.query)))
            body = self.responses.pop(0)
            if isinstance(body, int):
                raise HTTPError(req.full_url, body, "private detail", {}, io.BytesIO())
            response = io.BytesIO(json.dumps(body).encode())
            response.status = 204 if body is None else 200
            return response

        self.opener.open.side_effect = request
        cfg = dict(host="jelly.invalid/jf/", apikey="secret")
        configs = dict(
            ok=SimpleNamespace(config=cfg, type="jellyfin", enabled=True),
            off=SimpleNamespace(config=cfg, type="jellyfin", enabled=False),
            other=SimpleNamespace(config=cfg, type="emby", enabled=True),
        )
        sdk = SimpleNamespace(MediaServerHelper=lambda: SimpleNamespace(get_configs=lambda: configs))
        with (
            patch.dict(sys.modules, {"app.sdk.services": sdk}),
            patch.object(jelly, "build_opener", return_value=self.opener),
        ):
            self.client = jelly.connect("")
            with self.assertRaises(ValueError):
                jelly.connect("off")

    def test_pagination_scoped_and_exact_id(self):
        self.assertEqual(self.client.server_id, "server-1")
        self.responses.extend(
            [MOVIES, page([item(1)], 0, 2), page([item(2)], 1, 2), page([item(2), item(2, "x", "strm")])]
        )
        rows = self.client.movies(["a", "b", "a"])
        self.assertEqual(
            [(r["Id"], r["LibraryName"]) for r in rows], [("m1", "本地"), ("m2", "本地"), ("m2x", "云盘")]
        )
        params = [p for method, route, p in self.calls if route == "/jf/Items"]
        self.assertEqual([p["ParentId"][0] for p in params], ["a", "a", "b"])
        self.assertEqual([p["StartIndex"][0] for p in params], ["0", "1", "0"])
        self.assertTrue(all(p["CollapseBoxSetItems"] == ["false"] for p in params))
        self.responses.extend([MOVIES, page([item(12), item(2)])])
        self.assertEqual([r["Id"] for r in self.client.movies(["b"], 2)], ["m2"])
        self.responses.append(MOVIES)
        with self.assertRaises(ValueError):
            self.client.movies(["tv"])

    def test_reject_bad_pages_without_partial_inventory(self):
        for bad in [
            None,
            {},
            {"Items": []},
            page([], 1, 2),
            page([item(1)], 1, 2),
            page([item(2)], 1, 3),
            page([item(2)], 0, 2),
            page([box()], 1, 2),
        ]:
            self.responses.extend([MOVIES, page([item(1)], 0, 2), bad])
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                self.client.movies(["a"])
        self.responses.extend([page([], 0, 1), 403, 401, 503])
        with self.assertRaises(RuntimeError):
            self.client.libraries()
        with self.assertRaises(PermissionError):
            self.client.members("b")
        with self.assertRaises(PermissionError):
            self.client.collections()
        with self.assertRaisesRegex(RuntimeError, "503"):
            self.client.movies(["a"])

    def test_collection_routes(self):
        self.responses.extend([page([box()]), page([item(1)]), {"Id": "new"}, None])
        self.assertEqual(self.client.collections(), [box()])
        self.assertIn("Settings", self.calls[-1][2]["Fields"][0])
        self.assertEqual(self.client.members("b"), [item(1)])
        self.assertEqual(self.calls[-1][2]["ParentId"], ["b"])
        self.assertEqual(self.calls[-1][2]["Recursive"], ["true"])
        self.assertEqual(self.client.create("远航", ["x", "y"]), "new")
        self.client.append("new", ["z"])
        self.assertEqual(
            self.calls[-2:],
            [
                ("POST", "/jf/Collections", {"name": ["远航"], "ids": ["x,y"]}),
                ("POST", "/jf/Collections/new/Items", {"ids": ["z"]}),
            ],
        )


def movie(mid, *copies):
    return dict(id=mid, title=f"远航{mid}", owned=True, items=list(copies or [item(mid)]))


class Sync(unittest.TestCase):
    def setUp(self):
        self.series = dict(id=9, name="远航", movies=[movie(1), movie(2), dict(movie(3), owned=False)])
        self.state = {}
        self.saved = []
        self.boxes = {}
        self.contents = {}
        self.posts = []
        self.jf = SimpleNamespace(
            collections=lambda: list(self.boxes.values()),
            members=lambda key: list(self.contents[key]),
            create=self.create,
            append=self.append,
        )

    def append(self, key, ids):
        self.assertEqual(self.saved[-1]["pending"]["box_id"], key)
        self.posts.append(("append", key, ids))
        self.contents[key].extend(dict(Id=k) for k in ids)

    def create(self, name, ids):
        self.assertTrue(self.saved[-1]["pending"])
        self.posts.append(("create", name, ids))
        self.boxes["new"] = box("new")
        self.contents["new"] = [dict(Id=k) for k in ids]
        return "new"

    def sync(self, apply=True, **kwargs):
        return jelly.sync(
            self.jf,
            self.series,
            self.state,
            lambda s: self.saved.append(deepcopy(s)),
            apply=apply,
            **kwargs,
        )

    def test_dry_run_then_create_and_append_once(self):
        preview = self.sync(False)
        self.assertEqual(preview["add"], ["远航1", "远航2"])
        self.assertTrue(preview["create"])
        self.assertFalse(self.posts or self.saved or self.state)
        self.sync()
        self.assertEqual(self.state["box_id"], "new")
        self.series["movies"][2]["owned"] = True
        self.sync()
        self.sync()
        self.assertEqual(self.posts, [("create", "远航", ["m1", "m2"]), ("append", "new", ["m3"])])

    def test_matching_box_requires_explicit_authorization(self):
        self.boxes["b"] = box()
        self.boxes["c"] = box("c", Name="英文名", ProviderIds={"Tmdb": "9"})
        self.contents["b"] = [item(1, "alt"), item(99)]
        self.assertEqual(self.sync()["options"], {"b": "远航", "c": "英文名"})
        self.assertEqual(self.sync(False, bind="b")["add"], ["远航2"])
        self.assertFalse(self.posts or self.saved or self.state)
        self.sync(bind="b")
        self.assertEqual(self.posts, [("append", "b", ["m2"])])
        self.assertIn(item(99), self.contents["b"])
        self.contents["b"].pop(0)
        self.assertIn("1", self.sync()["versions"])
        self.assertEqual(len(self.posts), 1)
        self.sync(choices={"1": "m1"})
        self.assertEqual(self.posts[-1], ("append", "b", ["m1"]))

    def test_no_takeover_if_locked_conflicting_or_stale(self):
        self.state.update(box_id="b")
        for fields in (dict(LockData=True), dict(LockData=None), dict(ProviderIds={"Tmdb": "88"})):
            self.boxes["b"] = box(**fields)
            self.assertTrue(self.sync()["blocked"])
        self.boxes.clear()
        self.assertTrue(self.sync()["blocked"])
        self.assertFalse(self.posts or self.saved)

    def test_one_local_preferred_and_ambiguous_versions_wait(self):
        self.series["movies"] = [
            movie(1, item(1, "s", "STRM"), item(1)),
            movie(2, item(2), item(2, "hd")),
            movie(3, dict(item(3), IsPlaceHolder=True)),
        ]
        result = self.sync()
        self.assertTrue(result["blocked"])
        self.assertEqual(set(result["versions"]["2"]), {"m2", "m2hd"})
        self.assertTrue(self.sync(choices={"2": "unrelated"})["blocked"])
        self.sync(choices={"2": "m2hd"})
        self.assertEqual(self.posts, [("create", "远航", ["m1", "m2hd"])])

    def test_creation_response_lost_wait_for_manual_recovery(self):
        def timeout(name, ids):
            self.create(name, ids)
            raise TimeoutError

        self.jf.create = timeout
        self.assertIn("new", self.sync()["options"])
        self.assertTrue(self.sync()["blocked"])
        self.assertTrue(self.state["pending"])
        self.sync(bind="new")
        self.assertFalse(self.state.get("pending"))
        self.sync()
        self.assertEqual(len(self.posts), 1)

    def test_timeout_and_delayed_visibility_do_not_replay(self):
        self.sync()
        self.series["movies"][2]["owned"] = True
        self.jf.append = Mock(side_effect=TimeoutError)
        self.assertTrue(self.sync()["blocked"])
        self.assertTrue(self.sync()["blocked"])
        self.contents["new"].append(item(3))
        self.sync()
        self.assertFalse(self.state.get("pending"))
        self.assertEqual(self.jf.append.call_count, 1)

    def test_append_timeout_already_applied(self):
        self.sync()
        self.series["movies"][2]["owned"] = True

        def timeout(key, ids):
            self.append(key, ids)
            raise TimeoutError

        self.jf.append = timeout
        self.assertFalse(self.sync()["blocked"])
        self.sync()
        self.assertEqual(len(self.posts), 2)

    def test_no_write_on_incomplete_read_or_missing_permission(self):
        self.boxes["b"] = box()
        self.jf.members = Mock(side_effect=RuntimeError)
        with self.assertRaises(RuntimeError):
            self.sync(bind="b")
        self.assertFalse(self.posts or self.saved)
        self.jf.members = lambda key: []
        self.jf.append = Mock(side_effect=PermissionError)
        self.assertTrue(self.sync(bind="b")["blocked"])
        self.assertNotIn("pending", self.state)


if __name__ == "__main__":
    unittest.main()

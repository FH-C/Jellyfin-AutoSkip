"""用合成对象验证 MP v3 整理完成事件和增量历史的本地目标边界。"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj

package = types.ModuleType("episode_transfers_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "plugins.v3/episodeartwork")]
sys.modules[package.__name__] = package
transfers = importlib.import_module(package.__name__ + ".transfers")

A = "/库/样例 S01E03-part1.MKV"
B = "/库/样例 S01E03-part2.mp4"
SOURCE = "/下载/原名.mp4"


class Transfers(unittest.TestCase):
    def test_native_snapshot(self):
        info = Obj(
            success=True,
            target_item=Obj(path=A, type="file", storage="local"),
            target_diritem=Obj(path="/库", type="dir", storage="local"),
            file_list=[SOURCE],
            file_list_new=[A, B, A, "/库/封面.jpg", "/库/样例.strm", "/库/字幕.srt"],
        )
        snapshot = Obj(valid=True, payload=Obj(transferinfo=info, fileitem=Obj(path=SOURCE)))
        event = Obj(snapshot=lambda: snapshot, event_data={"transferinfo": {"target_item": {"path": SOURCE}}})
        self.assertEqual(transfers.destinations(event), [A, B])

    def test_legacy_and_raw(self):
        raw = {"transferinfo": {"target_item": {"path": A}}}
        for event in (
            raw,
            Obj(event_data=raw),
            {"event_data": raw},
            Obj(snapshot=lambda: Obj(valid=False), event_data=raw),
        ):
            self.assertEqual(transfers.destinations(event), [A])
        self.assertEqual(transfers.destinations({"file_list_new": [B], "target_item": {"path": A}}), [B, A])

    def test_no_source_or_failed_files(self):
        info = {"file_list": [SOURCE], "file_list_new": [A, SOURCE, B], "fail_list": [A]}
        self.assertEqual(transfers.destinations({"transferinfo": info}), [B])
        for fields in ({"success": False}, {"success": 0}, {"overwrite_skipped": True}):
            self.assertEqual(transfers.destinations({"transferinfo": {**info, **fields}}), [])
        self.assertEqual(
            transfers.destinations({"transferinfo": {"file_list": [SOURCE]}, "fileitem": {"path": SOURCE}}),
            [],
        )

    def test_only_local_video(self):
        for key in ("target_item", "target_diritem"):
            self.assertEqual(transfers.destinations({key: {"storage": "remote"}, "file_list_new": [A]}), [])
        bad = [
            "https://invalid.example/a.mp4",
            "cloud:/a.ts",
            "//server/a.mp4",
            "../file.mkv",
            "/a/../x.mkv",
            "/a.mkv/",
            "/a\x00.mp4",
            "/a.STRM",
            {"type": "dir", "path": A},
            Obj(storage="cloud", path=B),
            None,
        ]
        self.assertEqual(transfers.destinations({"file_list_new": bad}), [])
        self.assertEqual(transfers.destinations({"target_diritem": {"path": "/库", "type": "dir"}}), [])

    def test_history_target_fields(self):
        row = dict(
            status=True, dest_storage="local", dest=A, dest_fileitem={"path": A}, src=SOURCE, files=[SOURCE]
        )
        self.assertEqual(transfers.history_destinations(row), [A])
        self.assertEqual(transfers.history_destinations(Obj(**row)), [A])
        self.assertEqual(transfers.history_destinations({"status": True, "dest": B}), [B])
        self.assertEqual(transfers.history_destinations({"status": True, "dest_fileitem": {"path": B}}), [B])
        for change in (
            {"dest": B},
            {"status": False},
            {"dest_storage": "remote"},
            {"dest_fileitem": {"storage": "remote", "path": A}},
            {"dest_fileitem": {"type": "dir", "path": A}},
            {"src": A},
            {"dest": None, "dest_fileitem": {}},
        ):
            self.assertEqual(transfers.history_destinations({**row, **change}), [])


if __name__ == "__main__":
    unittest.main()

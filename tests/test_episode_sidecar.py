"""临时目录内运行。不含真实片名、片库路径或网络请求。"""

import hashlib
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "episode_sidecar", Path(__file__).resolve().parents[1] / "plugins.v3/episodeartwork/sidecar.py"
)
sidecar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sidecar)

_START = b'\xef\xbb\xbf<?xml version="1.0" encoding="UTF-8"?>\r\n'
_ROOT = (
    "<episodedetails>\r\n  <!-- <title>第 2 集</title> -->\r\n"
    "  <name><title>第 2 集</title></name>\r\n"
    '  <title lang="zh">{}</title>\r\n'
    "  <season>01</season><episode>02</episode>\r\n"
    "  <plot><![CDATA[第 2 集]]></plot>\r\n</episodedetails>\r\n"
)
_TITLE = "沙滩与日出"


def sample(value):
    return _START + _ROOT.format(value).encode()


class TestSidecar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.video = self.folder / "a.b.strm"
        self.video.write_bytes(b"ignored")
        self.path = self.video.with_suffix(".nfo")
        self.backup = self.folder / "backup"
        self.put(sample("第 2 集"))

    def put(self, data):
        self.path.write_bytes(data)
        self.raw = data
        self.sha = hashlib.sha256(data).hexdigest()
        self.copy = self.backup / (self.sha + ".nfo")

    def edit(self, apply=True, title=_TITLE, season=1, number=2):
        return sidecar.patch_title(self.video, season, number, title, self.sha, self.backup, apply)

    def test_preview_and_atomic(self):
        self.path.chmod(0o640)
        old = self.path.stat()
        self.assertEqual(self.edit(False), "ready")
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual(self.path.stat().st_mtime_ns, old.st_mtime_ns)
        self.assertEqual(self.edit(title="山 <海> & 湖"), "updated")
        self.assertEqual(self.path.read_bytes(), sample("山 &lt;海&gt; &amp; 湖"))
        self.assertEqual(self.video.read_bytes(), b"ignored")
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)
        self.assertNotEqual(self.path.stat().st_ino, old.st_ino)
        self.assertEqual(self.edit(), "changed")
        self.put(self.path.read_bytes())
        self.assertEqual(self.edit(), "keep")

    def test_preserve(self):
        for old in ("第 02 集", "第２話", "第 二 集", "Episode 2", "ePisoDe 002", "&#x7B2C;2集"):
            with self.subTest(old=old):
                self.put(sample("\r\n " + old + " \t"))
                self.assertEqual(self.edit(), "updated")
                self.assertEqual(self.path.read_bytes(), sample("\r\n " + _TITLE + " \t"))
        self.put(sample("\r\n <![CDATA[ \r\n第 2 集  ]]>  "))
        self.assertEqual(self.edit(title="景 <1> & 2 ]]>"), "updated")
        self.assertEqual(
            self.path.read_bytes(), sample("\r\n <![CDATA[ \r\n景 <1> & 2 ]]]]><![CDATA[>  ]]>  ")
        )

    def test_not_a_placeholder(self):
        for value in ("2", "02", "第 3 集", "Episode 1", "E02", "第 2 集 开端", "第 2-3 集", "特别篇"):
            with self.subTest(old=value):
                self.put(sample(value))
                self.assertEqual(self.edit(), "keep")
        self.put(sample("第 2 集"))
        self.assertEqual(self.edit(season=0), "mismatch")
        self.assertEqual(self.edit(number=1), "mismatch")
        for title in (
            "",
            "02",
            "Episode 3",
            "第 1 期",
            "第二集",
            "S01E03",
            "EP02",
            "未命名",
            "TBD",
            "https://example.invalid/x",
        ):
            with self.subTest(new=title):
                self.assertEqual(self.edit(title=title), "bad_title")
        self.assertFalse(self.backup.exists())

    def test_reject_xml(self):
        for value in (
            sample("<span>第 2 集</span>"),
            sample("第 2 <!--注-->集"),
            sample("<![CDATA[第 ]]><![CDATA[2 集]]>"),
            self.raw.replace(b"UTF-8", b"GBK"),
            self.raw.replace(b"episodedetails", b"movie"),
            self.raw.replace(b"</episode>", b"</episode><title>Episode 2</title>"),
            self.raw.replace(b"</episode>", b"</episode><episode>3</episode>"),
            self.raw.replace(
                b"<episodedetails>",
                b'<!DOCTYPE episodetails [<!ENTITY e SYSTEM "file:///no">]><episodedetails>',
            ),
            self.raw.replace(
                b"<episodedetails>", b'<!DOCTYPE episodetails [<!ENTITY a "Episode 2">]><episodedetails>'
            ),
            b"\xff",
            b"<episodedetails/>",
            b"",
        ):
            with self.subTest(size=len(value)):
                self.put(value)
                self.assertEqual(self.edit(), "invalid")
                self.assertEqual(self.path.read_bytes(), value)
        self.assertFalse(self.backup.exists())

    def test_size_links_backup(self):
        self.put(b"X" * (2 * 1024 * 1024 + 1))
        self.assertEqual(self.edit(), "large")
        self.path.unlink()
        self.assertEqual(self.edit(), "missing")
        self.path.symlink_to(self.video)
        self.assertEqual(self.edit(), "unsafe")
        self.path.unlink()
        os.link(self.video, self.path)
        self.assertEqual(self.edit(), "unsafe")
        self.path.unlink()
        self.put(sample("第 2 集"))
        self.backup.mkdir()
        self.copy.write_bytes(b"conflict")
        self.assertEqual(self.edit(), "backup_error")
        self.assertEqual(self.copy.read_bytes(), b"conflict")
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.copy.write_bytes(self.raw)
        self.assertEqual(self.edit(), "updated")

    def test_user_change(self):
        original = sidecar._backup

        def concurrently(*args):
            original(*args)
            self.path.write_bytes(sample("改过了"))

        with patch.object(sidecar, "_backup", concurrently):
            self.assertEqual(self.edit(), "changed")
        self.assertEqual(self.path.read_bytes(), sample("改过了"))
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.assertFalse(list(self.folder.glob(".mp-title-*")))

    def test_backup_and_write_error(self):
        with patch.object(os, "replace", side_effect=OSError("error")):
            self.assertEqual(self.edit(), "io_error")
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(list(self.folder.glob(".mp-title-*")))


if __name__ == "__main__":
    unittest.main()

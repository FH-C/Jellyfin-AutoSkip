"""临时目录内运行。不含真实片名、片库路径或网络请求。"""

import hashlib
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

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
_MOVIE = (
    _START + b"<movie>\r\n<actor><tmdbid>99</tmdbid><title>Sky &amp; Sun</title></actor>"
    b"<title>Sky &amp; Sun</title>\r\n<originaltitle>Sky &amp; Sun</originaltitle>"
    b"<country>China</country><year>2020</year><tmdbid>123</tmdbid><lockdata>false</lockdata></movie>\r\n"
)
_IMDB_ID = b"<imdbid>tt0123456</imdbid>"
_IMDB_TAG = b'<uniqueid type="imdb" default="true">tt0123456</uniqueid>'
_TMDB_TAG = b'<uniqueid type="tmdb" default="false"> 123 </uniqueid>'
_IDENTIFIED = (
    _MOVIE.replace(b"<movie>", b"<movie>" + _TMDB_TAG + b"\r\n" + _IMDB_ID)
    .replace(b"<actor>", b"<actor>" + _TMDB_TAG + _IMDB_TAG)
    .replace(b"</movie>", _IMDB_TAG + b'<uniqueid type="other">123</uniqueid></movie>')
    .replace(b"<tmdbid>123</tmdbid>", b"<tmdbid><![CDATA[123]]></tmdbid>")
)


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

    def test_create_title(self):
        self.path.unlink()
        title = "晨光 & <日出> ]]>"
        self.assertEqual(sidecar.create_title(self.video, 1, 0, title), "ready")
        self.assertFalse(self.path.exists())
        self.assertEqual(sidecar.create_title(self.video, 1, 0, title, True), "updated")
        data = self.path.read_bytes()
        self.assertIn(b"&amp; &lt;", data)
        root = ElementTree.fromstring(data)
        self.assertEqual(root.tag, "episodedetails")
        self.assertEqual(
            [(n.tag, n.text) for n in root], [("title", title), ("season", "1"), ("episode", "0")]
        )
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)
        self.assertEqual(sidecar.create_title(self.video, 1, 0, _TITLE, True), "keep")
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(self.video.read_bytes(), b"ignored")
        self.assertFalse(list(self.folder.glob(".mp-title-*")))

    def test_create_title_protects_existing(self):
        self.path.unlink()
        other = self.folder / "A.B.NfO"
        other.write_bytes(b"custom")
        self.assertEqual(sidecar.create_title(self.video, 1, 2, _TITLE, True), "keep")
        self.assertEqual(other.read_bytes(), b"custom")
        other.unlink()
        self.path.symlink_to(self.folder / "absent")
        self.assertEqual(sidecar.create_title(self.video, 1, 2, _TITLE, True), "keep")
        self.assertTrue(self.path.is_symlink())
        self.assertFalse(self.path.exists())

    def test_create_title_rejects_unsafe_inputs(self):
        self.path.unlink()
        for name in (
            "",
            None,
            "EP02",
            "English",
            "第 0 集",
            "第０集",
            "暂无标题",
            "第 X 集",
            "无标题",
            "http://example.invalid/片",
            "标题\x00",
            "标题\n",
            "标题\u200b",
            "标题\u007f",
        ):
            with self.subTest(name=name):
                self.assertEqual(sidecar.create_title(self.video, 0, 0, name, True), "bad_title")
        for season, number in ((True, 0), (1, False), (-1, 0), (1, -1), ("1", 1), (1, 3.5)):
            self.assertEqual(sidecar.create_title(self.video, season, number, _TITLE, True), "mismatch")
        self.video.unlink()
        self.assertEqual(sidecar.create_title(self.video, 1, 0, _TITLE, True), "missing")
        self.video.touch()
        self.assertEqual(sidecar.create_title(self.video, 1, 0, _TITLE, True), "unsafe")
        self.video.unlink()
        txt = self.folder / "data.txt"
        txt.write_bytes(b"ignored")
        self.assertEqual(sidecar.create_title(txt, 1, 0, _TITLE, True), "unsafe")
        self.video.symlink_to(txt)
        self.assertEqual(sidecar.create_title(self.video, 1, 0, _TITLE, True), "unsafe")
        self.assertFalse(self.path.exists())

    def test_create_title_race_and_io(self):
        self.path.unlink()
        link = os.link

        def concurrent_writer(src, dest):
            Path(dest).write_bytes(b"new user data")
            link(src, dest)

        with patch.object(os, "link", side_effect=concurrent_writer):
            self.assertEqual(sidecar.create_title(self.video, 1, 2, _TITLE, True), "keep")
        self.assertEqual(self.path.read_bytes(), b"new user data")
        self.path.unlink()
        with patch.object(os, "link", side_effect=OSError("error")):
            self.assertEqual(sidecar.create_title(self.video, 1, 2, _TITLE, True), "io_error")
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.folder.glob(".mp-title-*")))

    def release_edit(self, release_name, title=_TITLE, apply=True):
        return sidecar.patch_title(
            self.video, 1, 2, title, self.sha, self.backup, apply, release_name=release_name
        )

    def test_patch_release_exact(self):
        label = "EP02.HD1080p"
        self.put(sample("<![CDATA[" + label + "]]>"))
        self.assertEqual(self.edit(), "keep")
        self.assertEqual(self.release_edit(label, apply=False), "ready")
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.release_edit(label), "updated")
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.assertEqual(self.path.read_bytes(), sample("<![CDATA[" + _TITLE + "]]>"))
        self.assertEqual(self.release_edit(label), "changed")

    def test_patch_release_rejects(self):
        label = "EP02.HD1080p"
        for name in (
            "Episode 2",
            "第 2 集",
            "EP03.HD1080p",
            "EP02.HD1080p extra",
            "EP02XHD1080p",
            "EP02.HD1080",
            "EP02",
            "A title",
            "ep02.hd1080p",
        ):
            self.put(sample(name))
            self.assertEqual(self.release_edit(name), "keep")
            self.assertEqual(self.path.read_bytes(), self.raw)
        for old in (label + " ", " " + label, "EP2.HD1080p", "Other", "第 2 集"):
            self.put(sample(old))
            self.assertEqual(self.release_edit(label), "keep")
        self.put(sample(label))
        for name in ("English", "第 2 集", "第二集", "待定", "标题\u202e", "新标题\n"):
            self.assertEqual(self.release_edit(label, name), "bad_title")
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.put(sample("Episode 2"))
        self.assertEqual(self.edit(title="A normal English title"), "updated")

    def movie(self, old="Sky & Sun", title=_TITLE, tmdb="123", year=2020, apply=True, **ids):
        return sidecar.patch_movie(self.video, tmdb, year, old, title, self.sha, self.backup, apply, **ids)

    def test_movie_new_tmdb(self):
        self.put(_IDENTIFIED)
        ids = {"imdb": "tt0123456", "new_tmdb": "987654"}
        self.assertEqual(self.movie(apply=False, **ids), "ready")
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.movie(**ids), "updated")
        expected = (
            self.raw.replace(_TMDB_TAG, _TMDB_TAG.replace(b"123", b"987654"), 1)
            .replace(b"<![CDATA[123]]>", b"<![CDATA[987654]]>")
            .replace(b"</actor><title>Sky &amp; Sun", ("</actor><title>" + _TITLE).encode())
        )
        self.assertEqual(self.path.read_bytes(), expected)
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.assertEqual(self.movie(**ids), "changed")
        self.put(_MOVIE.replace(b"<movie>", b"<movie>" + _IMDB_ID))
        self.assertEqual(self.movie(**ids), "updated")
        self.assertIn(b"<tmdbid>987654</tmdbid>", self.path.read_bytes())
        self.assertNotIn(b"<uniqueid", self.path.read_bytes())

    def test_movie_new_tmdb_requires_identity(self):
        self.put(_IDENTIFIED)
        for ids in (
            {"new_tmdb": "999"},
            {"imdb": "tt0123456", "new_tmdb": "0"},
            {"imdb": "tt0123456", "new_tmdb": "-1"},
            {"imdb": "tt0123456", "new_tmdb": "9x"},
            {"imdb": "tt0123456", "new_tmdb": 999},
            {"imdb": "tt1234567"},
            {"imdb": "0123456"},
        ):
            self.assertEqual(self.movie(**ids), "mismatch")
        for before, after in (
            (_IMDB_ID, b""),
            (_IMDB_ID, _IMDB_ID + _IMDB_ID),
            (_IMDB_ID, _IMDB_ID + b"<TMDBID>456</TMDBID>"),
            (_IMDB_ID, b"<actor>" + _IMDB_ID + b"</actor>"),
            (_IMDB_TAG, _IMDB_TAG.replace(b"tt0123456", b"tt9999999")),
            (_IMDB_TAG, _IMDB_TAG * 2),
            (_TMDB_TAG, _TMDB_TAG * 2),
            (_TMDB_TAG, _TMDB_TAG.replace(b"123", b"999")),
            (_TMDB_TAG, _TMDB_TAG + _TMDB_TAG.replace(b"tmdb", b"TMDB")),
            (b"<![CDATA[123]]>", b"999"),
        ):
            self.put(_IDENTIFIED.replace(before, after))
            self.assertIn(self.movie(imdb="tt0123456", new_tmdb="987654"), {"invalid", "mismatch"})
            self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(self.backup.exists())
        self.put(_IDENTIFIED)
        self.assertEqual(self.movie(imdb="tt0123456"), "updated")
        self.assertEqual(
            self.path.read_bytes(),
            self.raw.replace(b"</actor><title>Sky &amp; Sun", ("</actor><title>" + _TITLE).encode()),
        )

    def test_movie_exact(self):
        for country in ("China", "中国", "中国大陆", "CN"):
            self.put(_MOVIE.replace(b"China", country.encode()))
            self.assertEqual(self.movie(apply=False), "ready")
            self.assertEqual(self.path.read_bytes(), self.raw)
            self.assertEqual(self.movie(title="山 & 水"), "updated")
            expected = self.raw.replace(
                b"</actor><title>Sky &amp; Sun", "</actor><title>山 &amp; 水".encode()
            )
            self.assertEqual(self.path.read_bytes(), expected)
            self.assertEqual(self.copy.read_bytes(), self.raw)
            self.assertEqual(self.movie(), "changed")

    def test_movie_protections(self):
        self.put(_MOVIE)
        self.assertEqual(self.movie(tmdb="99"), "mismatch")  # 演员编号不能用作电影编号。
        self.assertEqual(self.movie(year=2021), "mismatch")
        self.assertEqual(self.movie(old="Sky & SUN"), "keep")
        self.assertEqual(self.movie(title="Untitled"), "bad_title")
        for old in ("晨光", "Sky 晨光", "123", "Étoile", " Sky"):
            self.put(_MOVIE.replace(b"Sky &amp; Sun", old.encode()))
            self.assertEqual(self.movie(old=old), "keep")
        for before, after, code in (
            (b"false", b"True", "keep"),
            (b"China", b"FR", "mismatch"),
            (b">123<", b">0<", "mismatch"),
            (b"</movie>", b"<year>2020</year></movie>", "invalid"),
            (b"<tmdbid>123</tmdbid>", b"", "invalid"),
            (b"</movie>", b"<tmdbid>99</tmdbid></movie>", "invalid"),
            (b"<title>Sky &amp; Sun", b"<title><b>Sky</b> &amp; Sun", "invalid"),
        ):
            self.put(_MOVIE.replace(before, after))
            self.assertEqual(self.movie(), code)
            self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(self.backup.exists())

    def test_movie_cdata_and_race(self):
        data = _MOVIE.replace(b"Sky &amp; Sun", b"<![CDATA[Sky & Sun]]>").replace(
            b"<lockdata>false</lockdata>", b""
        )
        self.put(data)
        with patch.object(sidecar, "_backup", side_effect=lambda *_: self.path.write_bytes(b"changed")):
            self.assertEqual(self.movie(), "changed")
        self.assertEqual(self.path.read_bytes(), b"changed")
        self.put(data)
        self.assertEqual(self.movie(), "updated")
        self.assertEqual(
            self.path.read_bytes(),
            data.replace(
                b"</actor><title><![CDATA[Sky & Sun", ("</actor><title><![CDATA[" + _TITLE).encode()
            ),
        )
        self.path.unlink()
        self.path.symlink_to(self.copy)
        self.assertEqual(self.movie(), "unsafe")


if __name__ == "__main__":
    unittest.main()

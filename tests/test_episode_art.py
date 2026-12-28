"""只用临时文件、合成图片和模拟 FFmpeg 测试剧照处理。"""

import errno
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

spec = importlib.util.spec_from_file_location(
    "episode_art", Path(__file__).resolve().parents[1] / "plugins.v3/episodeartwork/art.py"
)
art = importlib.util.module_from_spec(spec)
spec.loader.exec_module(art)


def sample(fmt="JPEG", size=(320, 180), color="orange"):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


class ArtTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.video = Path(tmp.name) / "剧名.第 1 集.mkv"
        self.video.write_bytes(b"fixture")
        self.jpeg = sample()

    def test_exact_bytes_and_extensions(self):
        for fmt, suffix in (("JPEG", ".jpg"), ("WEBP", ".webp"), ("PNG", ".png")):
            video = self.video.with_name(fmt + ".mp4")
            video.touch()
            body = sample(fmt)
            self.assertEqual(art.put(video, body), "written")
            self.assertEqual(art.put(video, self.jpeg), "exists")
            self.assertEqual(video.with_suffix(suffix).read_bytes(), body)
        self.assertFalse(list(self.video.parent.glob(".episode-art-*")))

    def test_broken_or_link_protected(self):
        for tag in (".JpG", "-THUMB.JPEG", "-poster.PNG", ".thumb.webp", "-landscape.avif"):
            existing = self.video.parent / (self.video.stem + tag)
            existing.write_bytes(b"broken file")
            self.assertTrue(art.has_art(self.video))
            self.assertEqual(art.put(self.video, self.jpeg), "exists")
            self.assertEqual(existing.read_bytes(), b"broken file")
            existing.unlink()
        self.video.with_suffix(".jpg").symlink_to("missing.jpg")
        self.assertTrue(art.has_art(self.video))
        self.assertEqual(art.put(self.video, self.jpeg), "exists")
        self.assertFalse((self.video.parent / "missing.jpg").exists())

    def test_reject_invalid(self):
        for data in (
            b"",
            b"http error",
            self.jpeg[:-20],
            sample("BMP"),
            sample(size=(128, 72)),
            sample(size=(320, 480)),
            sample(size=(900, 180)),
            sample(color="black"),
            b"x" * (16 * 1024 * 1024 + 1),
        ):
            self.assertEqual(art.put(self.video, data), "bad_image")
        self.assertFalse(art.has_art(self.video))
        link = self.video.with_name("link.mp4")
        link.symlink_to(self.video)
        self.assertEqual(art.put(link, self.jpeg), "io_error")
        self.assertEqual(self.video.read_bytes(), b"fixture")

    def test_conflict_and_no_hardlinks(self):
        target = self.video.with_suffix(".jpg")
        real_link = os.link

        def competitor(src, dst):
            target.write_bytes(b"other")
            real_link(src, dst)

        with patch.object(art.os, "link", side_effect=competitor):
            self.assertEqual(art.put(self.video, self.jpeg), "exists")
            self.assertEqual(target.read_bytes(), b"other")
        target.unlink()
        with patch.object(art.os, "link", side_effect=OSError(errno.EOPNOTSUPP, "unsupported")):
            self.assertEqual(art.put(self.video, self.jpeg), "written")
            self.assertEqual(target.read_bytes(), self.jpeg)
        self.assertFalse(list(self.video.parent.glob(".episode-art-*")))

    def test_grab_retry_and_timeout(self):
        with patch.object(art.subprocess, "run") as run:
            run.side_effect = [
                subprocess.CompletedProcess([], 0, data)
                for data in (sample(color="black"), b"bad", self.jpeg)
            ]
            self.assertEqual(art.grab(self.video, 100), self.jpeg)
            self.assertEqual(run.call_count, 3)
            for call, stamp in zip(run.call_args_list, ("31.000", "43.000", "22.000")):
                args = call.args[0]
                self.assertEqual(args[args.index("-ss") + 1], stamp)
                self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
                self.assertEqual(args[args.index("-i") + 1], str(self.video))
                self.assertIn("1280", args[args.index("-vf") + 1])
                self.assertEqual(args[args.index("-threads") + 1], "2")
                self.assertLessEqual(call.kwargs["timeout"], 15)
            run.side_effect = subprocess.TimeoutExpired("ffmpeg", 15)
            self.assertEqual(art.grab(self.video, 100), b"")

    def test_grab_local_only(self):
        pointer = self.video.with_suffix(".strm")
        pointer.touch()
        link = self.video.with_name("link.mp4")
        link.symlink_to(self.video)
        with patch.object(art.subprocess, "run") as run:
            for bad in (pointer, link, self.video.parent, self.video.with_name("missing.ts")):
                self.assertEqual(art.grab(bad, 100), b"")
            for invalid in (None, "invalid", -1, 0, float("inf"), float("nan")):
                self.assertEqual(art.grab(self.video, invalid), b"")
            run.assert_not_called()

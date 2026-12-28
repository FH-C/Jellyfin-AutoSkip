"""只新增单集剧照。校验网络图片，缺图时可从本地视频抽帧。"""

import errno
import io
import math
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".jpe", ".png", ".webp", ".avif", ".gif", ".bmp", ".tif", ".tiff"}
_ART_STEMS = ("", "-thumb", "-poster", "-landscape", "-still", ".thumb", ".poster", "-fanart")
_VIDEO_SUFFIXES = {
    ".mkv",
    ".mp4",
    ".ts",
    ".m2ts",
    ".mov",
    ".avi",
    ".m4v",
    ".flv",
    ".webm",
    ".mpg",
    ".mpeg",
    ".wmv",
}
_NO_LINK = {errno.EPERM, errno.EACCES, errno.ENOSYS, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK}
_MAX_BYTES = 16 * 1024 * 1024


def has_art(video: Path) -> bool:
    """按目录项名称检查，坏图和断开的软链接也要保留。"""
    stems = {video.stem.casefold() + suffix for suffix in _ART_STEMS}
    try:
        with os.scandir(video.parent) as entries:
            for entry in entries:
                stem, suffix = os.path.splitext(entry.name.casefold())
                if suffix in _IMAGE_SUFFIXES and stem in stems:
                    return True
    except OSError:
        # 看不全目录时，不能断定没有图片。
        return True
    return False


def _suffix(data: bytes) -> str:
    if not isinstance(data, bytes) or not 0 < len(data) <= _MAX_BYTES:
        return ""
    try:
        with Image.open(io.BytesIO(data), formats=list(_EXTENSIONS)) as im:
            w, h = im.size
            if (
                w < 240
                or h < 120
                or w * h > 24_000_000
                or max(w, h) > 8192
                or not 1.1 <= w / h <= 3.25
                or getattr(im, "is_animated", False)
            ):
                return ""
            suffix = _EXTENSIONS[im.format]
            im.verify()
        # verify 不解码全部 JPEG，重新读取可发现截断的图片。
        with Image.open(io.BytesIO(data), formats=list(_EXTENSIONS)) as im:
            im.load()
            im.thumbnail((128, 96))
            if "A" in im.getbands() or "transparency" in im.info:
                rgba = im.convert("RGBA")
                sample = Image.new("RGB", rgba.size, "black")
                sample.paste(rgba, mask=rgba.getchannel("A"))
            else:
                sample = im
            hist = sample.convert("L").histogram()
            return suffix if sum(hist[23:]) * 20 >= sum(hist) else ""
    except (OSError, ValueError, TypeError, SyntaxError, Image.DecompressionBombError):
        return ""


def _exclusive(path: Path, data: bytes) -> None:
    """部分网络文件系统禁用硬链接。以独占创建回退，失败只清理本次所建文件。"""
    with path.open("xb") as fh:
        identity = os.fstat(fh.fileno())
        try:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        except OSError:
            if os.path.samestat(identity, path.lstat()):
                path.unlink()
            raise


def put(video: Path, data: bytes) -> str:
    """保留原始图片编码，不改写、不替换任何已有图片。"""
    try:
        if video.is_symlink() or not video.is_file():
            return "io_error"
        if has_art(video):
            return "exists"
        suffix = _suffix(data)
        if not suffix:
            return "bad_image"
        target = video.with_suffix(suffix)
        with tempfile.NamedTemporaryFile(dir=video.parent, prefix=".episode-art-", suffix=".tmp") as fh:
            fh.write(data)
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)
            os.fsync(fh.fileno())
            if has_art(video):
                return "exists"
            try:
                os.link(fh.name, target)
            except OSError as exc:
                if exc.errno not in _NO_LINK:
                    raise
                _exclusive(target, data)
        return "written"
    except FileExistsError:
        return "exists"
    except OSError:
        return "io_error"


def grab(video: Path, duration: float) -> bytes:
    """仅允许本地普通视频文件。按秒定位，黑场改选另一个时间点。"""
    try:
        seconds = float(duration)
        if (
            not math.isfinite(seconds)
            or not 3 <= seconds <= 86400
            or video.suffix.lower() not in _VIDEO_SUFFIXES
            or video.is_symlink()
            or not video.is_file()
        ):
            return b""
        for fraction in (0.31, 0.43, 0.22):
            args = [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-v",
                "error",
                "-n",
                "-protocol_whitelist",
                "file",
                "-ss",
                f"{seconds * fraction:.3f}",
                "-threads",
                "2",
                "-i",
                str(video.absolute()),
                "-map",
                "0:V:0",
                "-an",
                "-sn",
                "-dn",
                "-frames:v",
                "1",
                "-filter_threads",
                "2",
                "-vf",
                "scale=w='min(1280,iw)':h=-2:flags=area",
                "-threads",
                "2",
                "-c:v",
                "mjpeg",
                "-q:v",
                "3",
                "-f",
                "image2pipe",
                "pipe:1",
            ]
            result = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            if result.returncode == 0 and _suffix(result.stdout) == ".jpg":
                return result.stdout
    except (ValueError, TypeError, OverflowError, OSError, subprocess.SubprocessError):
        pass
    return b""

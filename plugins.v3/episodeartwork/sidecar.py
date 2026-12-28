"""按盘点哈希修补单集 NFO 的占位标题，不重排 XML，也不改视频和图片。"""

import hashlib
import os
import re
import stat
import tempfile
import unicodedata
from contextlib import contextmanager, suppress
from pathlib import Path
from xml.parsers import expat
from xml.sax.saxutils import escape

_LIMIT = 2 * 1024 * 1024
_FIELDS = {"title", "season", "episode"}
_DIGITS = "零一二三四五六七八九"
_NUMBER = r"[0-9零〇一二三四五六七八九十百千两兩]+"
_GENERIC = re.compile(
    rf"(?:{_NUMBER}|第?{_NUMBER}[集话話回期]|(?:episode|ep\.?|e)#?{_NUMBER}|s\d+e\d+|待定|暂无标题|未命名|untitled|tba|tbd)",
    re.I,
)


class _Skip(Exception):
    pass


def _norm(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def _chinese(number):
    if number < 10:
        return _DIGITS[number]
    if number < 100:
        a, b = divmod(number, 10)
        return ("" if a == 1 else _DIGITS[a]) + "十" + (_DIGITS[b] if b else "")
    if number < 1000:
        a, b = divmod(number, 100)
        mid = "零" if 0 < b < 10 else "一" if 10 <= b < 20 else ""
        return _DIGITS[a] + "百" + mid + (_chinese(b) if b else "")
    return ""


def _placeholder(old, number):
    old = _norm(old)
    match = re.fullmatch(r"(?:第([0-9]{1,9})[集话話回]|episode#?([0-9]{1,9}))", old, re.I)
    if match:
        return int(match[1] or match[2]) == number
    cn = _chinese(number)
    return bool(cn and old in {"第" + cn + unit for unit in "集话話回"})


def _fields(raw):
    # Expat 的字节偏移按原始输入计数，包含 BOM、换行和多字节字符。
    raw.decode("utf-8")
    if b"\x00" in raw:
        raise _Skip("invalid")
    p = expat.ParserCreate("UTF-8")
    stack, values, bounds = [], {}, []

    def reject(*args):
        raise _Skip("invalid")

    def declaration(version, encoding, standalone):
        if encoding and encoding.lower() not in ("utf-8", "utf8"):
            reject()

    def start(tag, attrs):
        if (not stack and tag != "episodedetails") or len(stack) >= 96:
            reject()
        if len(stack) > 1 and stack[1] in _FIELDS:
            reject()
        if len(stack) == 1 and tag in _FIELDS:
            if tag in values:
                reject()
            values[tag] = []
        stack.append(tag)

    def characters(text):
        if len(stack) == 2 and stack[-1] in _FIELDS:
            values[stack[-1]].append(text)
            if stack[-1] == "title" and not bounds:
                bounds.append(p.CurrentByteIndex)

    def end(tag):
        if len(stack) == 2 and tag == "title":
            bounds.append(p.CurrentByteIndex)
        stack.pop()

    def markup(*args):
        if len(stack) == 2 and stack[-1] in _FIELDS:
            reject()

    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ExternalEntityRefHandler = reject
    p.XmlDeclHandler = declaration
    p.CommentHandler = p.ProcessingInstructionHandler = markup
    p.StartElementHandler, p.EndElementHandler = start, end
    p.CharacterDataHandler = characters
    p.StartCdataSectionHandler = lambda: characters("")
    p.Parse(raw, True)
    if set(values) != _FIELDS or len(bounds) != 2:
        reject()
    return {k: "".join(v).strip() for k, v in values.items()}, bounds


def _edit(raw, season, number, title):
    fields, (start, end) = _fields(raw)
    for field, expected in (("season", season), ("episode", number)):
        value = fields[field]
        if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) != expected:
            raise _Skip("mismatch")
    if not _placeholder(fields["title"], number):
        raise _Skip("keep")
    if not isinstance(title, str):
        raise _Skip("bad_title")
    title = title.strip()
    if (
        not title
        or len(title) > 1024
        or _GENERIC.fullmatch(_norm(title))
        or not any(c.isalnum() for c in title)
        or "://" in title
        or any(ord(c) < 32 or c in "\ufffe\uffff" for c in title)
    ):
        raise _Skip("bad_title")

    # 只替换文本本身。不同 CDATA 段拼接的标题含义不明确，交由人工处理。
    text = raw[start:end].decode("utf-8")
    inner = text.strip()
    start += len(text[: len(text) - len(text.lstrip())].encode())
    if inner.startswith("<![CDATA[") and inner.endswith("]]>"):
        content = inner[9:-3]
        if "]]>" in content:
            raise _Skip("invalid")
        start += 9 + len(content[: len(content) - len(content.lstrip())].encode())
        inner = content.strip()
        replacement = title.replace("]]>", "]]]]><![CDATA[>")
    else:
        if "<" in inner:
            raise _Skip("invalid")
        replacement = escape(title)
    out = raw[:start] + replacement.encode() + raw[start + len(inner.encode()) :]
    if len(out) > _LIMIT:
        raise _Skip("large")
    if _fields(out)[0] != {**fields, "title": title}:
        raise _Skip("invalid")
    return out


def _stamp(s):
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink)


@contextmanager
def _source(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.parent.is_symlink():
        raise _Skip("unsafe")
    if info.st_size > _LIMIT:
        raise _Skip("large")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        if _stamp(os.fstat(src.fileno())) != _stamp(info):
            raise _Skip("changed")
        yield src, info


@contextmanager
def _staged(directory, contents, info=None):
    fd, name = tempfile.mkstemp(dir=directory, prefix=".mp-title-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as dst:
            dst.write(contents)
            dst.flush()
            if info is not None:
                with suppress(PermissionError):
                    os.fchown(fd, info.st_uid, info.st_gid)
                os.fchmod(fd, stat.S_IMODE(info.st_mode) & 0o777)
            os.fsync(fd)
        yield name
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name)


def _backup(directory, digest, raw):
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest = directory / (digest + ".nfo")
        if directory.is_symlink():
            raise _Skip("unsafe")
        if not dest.exists():
            with _staged(directory, raw) as staged:
                with suppress(FileExistsError):
                    os.link(staged, dest)
        with _source(dest) as (file, _):
            if file.read(_LIMIT + 1) != raw:
                raise _Skip("backup_error")
    except (OSError, _Skip):
        raise _Skip("backup_error") from None


def patch_title(
    video: Path, season: int, number: int, title: str, expected_sha256: str, backup: Path, apply: bool = False
) -> str:
    """预览只读。提交前复核原始数据和文件身份，绝不覆盖已变化的文件。"""
    if any(type(i) is not int or i < 0 for i in (season, number)):
        return "mismatch"
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[A-Fa-f0-9]{64}", expected_sha256):
        return "changed"
    try:
        path = video.with_suffix(".nfo")
        with _source(path) as (src, info):
            if apply is True:
                import fcntl

                fcntl.flock(src, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raw = src.read(_LIMIT + 1)
            digest = hashlib.sha256(raw).hexdigest()
            if digest != expected_sha256.lower() or _stamp(info) != _stamp(path.lstat()):
                return "changed"
            out = _edit(raw, season, number, title)
            if apply is not True:
                return "ready"
            _backup(backup, digest, raw)
            with _staged(path.parent, out, info) as staged:
                src.seek(0)
                if src.read(_LIMIT + 1) != raw or _stamp(path.lstat()) != _stamp(info):
                    return "changed"
                os.replace(staged, path)
            return "updated"
    except _Skip as e:
        return str(e)
    except FileNotFoundError:
        return "missing"
    except BlockingIOError:
        return "busy"
    except (UnicodeError, expat.ExpatError, ValueError):
        return "invalid"
    except OSError:
        return "io_error"

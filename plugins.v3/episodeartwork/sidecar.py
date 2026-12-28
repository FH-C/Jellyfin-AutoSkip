"""按盘点哈希修补单集、电影标题，或仅为没有 NFO 的单集新建同名附属文件。"""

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
_VIDEO = {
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
    ".strm",
}
_RELEASE = re.compile(r"EP([0-9]{1,5})\.HD1080p")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")
_DIGITS = "零一二三四五六七八九"
_NUMBER = r"[0-9零〇一二三四五六七八九十百千两兩]+"
_GENERIC = re.compile(
    rf"(?:{_NUMBER}|第?{_NUMBER}[集话話回期]|(?:episode|ep\.?|e)#?{_NUMBER}|s\d+e\d+|待定|暂无标题|未命名|untitled|tba|tbd)",
    re.IGNORECASE,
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
    match = re.fullmatch(r"(?:第([0-9]{1,9})[集话話回]|episode#?([0-9]{1,9}))", old, re.IGNORECASE)
    if match:
        return int(match[1] or match[2]) == number
    cn = _chinese(number)
    return bool(cn and old in {"第" + cn + unit for unit in "集话話回"})


def _fields(raw, *, exact_title=False, movie=False, check_ids=False):
    # Expat 的字节偏移按原始输入计数，包含 BOM、换行和多字节字符。
    raw.decode("utf-8")
    if b"\x00" in raw:
        raise _Skip("invalid")
    p = expat.ParserCreate("UTF-8")
    stack, values, bounds = [], {}, {}
    root = "movie" if movie else "episodedetails"
    required = {"title", "tmdbid", "year", "country"} if movie else _FIELDS
    wanted = required | {"lockdata"} if movie else required
    if check_ids:
        wanted = wanted | {"imdbid", "@imdb", "@tmdb"}

    def reject(*args):
        raise _Skip("invalid")

    def declaration(version, encoding, standalone):
        if encoding and encoding.lower() not in ("utf-8", "utf8"):
            reject()

    def start(tag, attrs):
        if (not stack and tag != root) or len(stack) >= 96:
            reject()
        if len(stack) > 1 and stack[1] in wanted:
            reject()
        if check_ids and len(stack) == 1 and tag not in wanted and tag.casefold() in wanted:
            reject()
        if check_ids and len(stack) == 1 and tag.casefold() == "uniqueid":
            # 仅映射电影本身的两个编号。内部键以 @ 开头，不与合法 XML 元素名冲突。
            types = [v.strip().casefold() for k, v in attrs.items() if k.casefold() == "type"]
            if len(types) > 1:
                reject()
            if types and types[0] in {"imdb", "tmdb"}:
                tag = "@" + types[0]
        if len(stack) == 1 and tag in wanted:
            if tag in values:
                reject()
            values[tag] = []
            if tag in {"title", "tmdbid", "@tmdb"}:
                bounds[tag] = []
        stack.append(tag)

    def characters(text):
        if len(stack) == 2 and stack[-1] in wanted:
            values[stack[-1]].append(text)
            if stack[-1] in bounds and not bounds[stack[-1]]:
                bounds[stack[-1]].append(p.CurrentByteIndex)

    def end(tag):
        if len(stack) == 2 and stack[-1] in bounds:
            bounds[stack[-1]].append(p.CurrentByteIndex)
        stack.pop()

    def markup(*args):
        if len(stack) == 2 and stack[-1] in wanted:
            reject()

    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ExternalEntityRefHandler = reject
    p.XmlDeclHandler = declaration
    p.CommentHandler = p.ProcessingInstructionHandler = markup
    p.StartElementHandler, p.EndElementHandler = start, end
    p.CharacterDataHandler = characters
    p.StartCdataSectionHandler = lambda: characters("")
    p.Parse(raw, True)
    if not required.issubset(values) or any(len(span) != 2 for span in bounds.values()):
        reject()
    result = {k: "".join(v).strip() for k, v in values.items()}
    if exact_title or movie:
        result["title"] = "".join(values["title"])
    return result, bounds


def _validate_title(title, *, chinese=False):
    if not isinstance(title, str):
        raise _Skip("bad_title")
    if chinese and (
        not _HAN.search(title)
        or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in title)
        or re.fullmatch(r"(?:无标题|暂无|标题待定|第[xX?]+[集话話回期])", _norm(title))
    ):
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
    return title


def _edit(raw, season, number, title, *, release_name=""):
    fields, bounds = _fields(raw, exact_title=bool(release_name))
    for field, expected in (("season", season), ("episode", number)):
        value = fields[field]
        if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) != expected:
            raise _Skip("mismatch")
    if release_name != "":
        # 此模式只允许逐字相同、集号一致的发行标记，不能用来改写任意英文标题。
        match = _RELEASE.fullmatch(release_name) if isinstance(release_name, str) else None
        if not match or fields["title"] != release_name or int(match[1]) != number:
            raise _Skip("keep")
    elif not _placeholder(fields["title"], number):
        raise _Skip("keep")
    return _replace(raw, fields, bounds, _validate_title(title, chinese=bool(release_name)))


def _splice(raw, bounds, value):
    # 只替换文本本身。不同 CDATA 段拼接的字段含义不明确，交由人工处理。
    start, end = bounds
    text = raw[start:end].decode("utf-8")
    inner = text.strip()
    start += len(text[: len(text) - len(text.lstrip())].encode())
    if inner.startswith("<![CDATA[") and inner.endswith("]]>"):
        content = inner[9:-3]
        if "]]>" in content:
            raise _Skip("invalid")
        start += 9 + len(content[: len(content) - len(content.lstrip())].encode())
        inner = content.strip()
        replacement = value.replace("]]>", "]]]]><![CDATA[>")
    else:
        if "<" in inner:
            raise _Skip("invalid")
        replacement = escape(value)
    return raw[:start] + replacement.encode() + raw[start + len(inner.encode()) :]


def _replace(raw, fields, bounds, title, *, movie=False, new_tmdb=""):
    changes = {"title": title}
    if new_tmdb:
        changes["tmdbid"] = new_tmdb
        if "@tmdb" in fields:
            changes["@tmdb"] = new_tmdb
    # 从文件尾向前替换，后面的长度变化不会影响前面字段的原始偏移量。
    out = raw
    for key in sorted(changes, key=bounds.get, reverse=True):
        out = _splice(out, bounds[key], changes[key])
    if len(out) > _LIMIT:
        raise _Skip("large")
    if _fields(out, movie=movie, check_ids="imdbid" in fields)[0] != {**fields, **changes}:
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
def _staged(directory, contents, info=None, *, mode=None):
    fd, name = tempfile.mkstemp(dir=directory, prefix=".mp-title-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as dst:
            dst.write(contents)
            dst.flush()
            if info is not None:
                with suppress(PermissionError):
                    os.fchown(fd, info.st_uid, info.st_gid)
                os.fchmod(fd, stat.S_IMODE(info.st_mode) & 0o777)
            elif mode is not None:
                os.fchmod(fd, mode)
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
            with _staged(directory, raw) as staged, suppress(FileExistsError):
                os.link(staged, dest)
        with _source(dest) as (file, _):
            if file.read(_LIMIT + 1) != raw:
                raise _Skip("backup_error")
    except (OSError, _Skip):
        raise _Skip("backup_error") from None


def _exists(path):
    # 扫描目录项而非跟随链接，保留大小写不同的扩展名及失效软链。
    key = unicodedata.normalize("NFC", path.name).casefold()
    return any(unicodedata.normalize("NFC", p.name).casefold() == key for p in path.parent.iterdir())


def create_title(video: Path, season: int, number: int, title: str, apply: bool = False) -> str:
    """仅在不存在同名 NFO 时创建。先落盘再原子新增，绝不覆盖并发创建的文件。"""
    if any(type(i) is not int or not 0 <= i <= 999_999_999 for i in (season, number)):
        return "mismatch"
    if not isinstance(video, Path) or video.suffix.lower() not in _VIDEO:
        return "unsafe"
    try:
        info = video.lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size or video.parent.is_symlink():
            return "unsafe"
        path = video.with_suffix(".nfo")
        if _exists(path):
            return "keep"
        clean = _validate_title(title, chinese=True)
        raw = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<episodedetails>\n"
            f"  <title>{escape(clean)}</title>\n"
            f"  <season>{season}</season>\n"
            f"  <episode>{number}</episode>\n"
            "</episodedetails>\n"
        ).encode()
        if apply is not True:
            return "ready"
        with _staged(path.parent, raw, mode=0o644) as staged:
            if _stamp(video.lstat()) != _stamp(info):
                return "changed"
            if _exists(path):
                return "keep"
            os.link(staged, path)
        return "updated"
    except _Skip as e:
        return str(e)
    except FileExistsError:
        return "keep"
    except FileNotFoundError:
        return "missing"
    except (UnicodeError, ValueError):
        return "invalid"
    except OSError:
        return "io_error"


def patch_title(
    video: Path,
    season: int,
    number: int,
    title: str,
    expected_sha256: str,
    backup: Path,
    apply: bool = False,
    *,
    release_name: str = "",
) -> str:
    """预览只读。提交前复核原始数据和文件身份，绝不覆盖已变化的文件。"""
    if any(type(i) is not int or i < 0 for i in (season, number)):
        return "mismatch"
    return _commit(
        video,
        expected_sha256,
        backup,
        apply,
        lambda raw: _edit(raw, season, number, title, release_name=release_name),
    )


def patch_movie(
    video: Path,
    tmdb: str,
    year: int,
    old: str,
    title: str,
    expected_sha256: str,
    backup: Path,
    apply: bool = False,
    *,
    imdb: str = "",
    new_tmdb: str = "",
) -> str:
    """核对中国电影英文标题。只有 IMDb 身份一致时，才可一并更正 TMDB 编号。"""
    if (
        not isinstance(tmdb, str)
        or not re.fullmatch(r"[1-9][0-9]*", tmdb)
        or not isinstance(imdb, str)
        or (imdb and not re.fullmatch(r"tt(?!0+$)[0-9]{7,10}", imdb))
        or not isinstance(new_tmdb, str)
        or (new_tmdb and (not imdb or not re.fullmatch(r"[1-9][0-9]*", new_tmdb)))
        or type(year) is not int
        or not 1000 <= year <= 9999
    ):
        return "mismatch"
    if (
        not isinstance(old, str)
        or not re.match(r"[!-~]", old)
        or not re.search(r"[A-Za-z]", old)
        or _HAN.search(old)
    ):
        return "keep"
    if (
        not isinstance(video, Path)
        or video.suffix.lower() not in _VIDEO
        or video.is_symlink()
        or not video.is_file()
    ):
        return "unsafe"

    def edit(raw):
        fields, bounds = _fields(raw, movie=True, check_ids=bool(imdb))
        if (
            fields["tmdbid"] != tmdb
            or (imdb and (fields.get("imdbid") != imdb or fields.get("@imdb", imdb) != imdb))
            or (new_tmdb and fields.get("@tmdb", tmdb) != tmdb)
            or fields["year"] != str(year)
            or fields["country"] not in {"China", "中国", "中国大陆", "CN"}
        ):
            raise _Skip("mismatch")
        if fields["title"] != old or fields.get("lockdata", "false").lower() not in {"false", "0"}:
            raise _Skip("keep")
        return _replace(
            raw, fields, bounds, _validate_title(title, chinese=True), movie=True, new_tmdb=new_tmdb
        )

    return _commit(video, expected_sha256, backup, apply, edit)


def _commit(video, expected_sha256, backup, apply, edit):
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
            out = edit(raw)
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

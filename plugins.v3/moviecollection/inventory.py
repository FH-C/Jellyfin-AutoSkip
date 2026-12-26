"""Reconcile a Jellyfin movie snapshot with optional local sidecars, never opening media."""

import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

_VIDEO = {
    ".mkv",
    ".mp4",
    ".mov",
    ".m4v",
    ".avi",
    ".ts",
    ".m2ts",
    ".webm",
    ".iso",
    ".mpg",
    ".mpeg",
    ".wmv",
    ".flv",
    ".rmvb",
    ".strm",
}
_SKIP = {"@eadir", "#recycle", "trailers", "extras", "samples", "featurettes", "special features"}
_EXTRA = re.compile(r"(?:^|[ ._-])(?:trailer|sample|extras?|behindthescenes)$", re.I)
_PART = re.compile(
    r"(?<![a-z])(?:part|pt|cd|disc|disk)[ ._-]*0*([1-9]\d?)(?![a-z\d])"
    r"|(?:^|[（(【\[ ._-])([上中下])(?:篇|集|部|半集)?(?=[）)】\] ._-]|$)",
    re.I,
)
_DISC = re.compile(r"(?<![a-z])(?:cd|disc|disk)[ ._-]*\d+", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_TAG = re.compile(r"[ ._\[(-]+(?:\d{3,4}p|4k|uhd|bluray|web-dl|tmdb(?:id)?[-=])", re.I)


def _number(value):
    digits = str(value).strip()
    return int(digits) if re.fullmatch(r"[0-9]{1,10}", digits) else 0


def _key(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _segment(path):
    match = _PART.search(path.stem)
    if not match:
        return _key(path.stem), ""
    return _key(_PART.sub("", path.stem)), match[2] or str(int(match[1]))


def _folders(roots, mapping):
    def folder(value):
        path = Path(value.strip())
        if not path.is_absolute() or path == Path("/") or not path.is_dir():
            raise ValueError("请检查 MP 电影目录和映射目标是否为可读的绝对目录")
        return path

    dirs = [folder(line) for line in roots.splitlines() if line.strip()]
    pairs = {}
    for line in mapping.splitlines():
        if not line.strip():
            continue
        parts = [Path(p.strip()) for p in line.split("=>")]
        if len(parts) != 2 or not parts[0].is_absolute() or parts[0] in pairs:
            raise ValueError("映射应逐行填写唯一的 Jellyfin 绝对路径 => MP 绝对路径")
        pairs[parts[0]] = folder(str(parts[1]))
    return dirs, sorted(pairs.items(), key=lambda pair: len(pair[0].parts), reverse=True)


def _mapped(path, pairs):
    if path.is_absolute() and ".." not in path.parts:
        for remote, local in pairs:
            if path.is_relative_to(remote):
                target = local / path.relative_to(remote)
                if not target.parent.resolve().is_relative_to(local.resolve()):
                    raise ValueError("Jellyfin 条目超出了本地映射目录")
                return target
    return None


def _sidecars(folder, names):
    paths = [folder / n for n in sorted(names) if not n.startswith(".")]
    sidecars = {p.stem: p for p in paths if p.suffix.lower() == ".nfo"}
    videos = [p for p in paths if p.suffix.lower() in _VIDEO and not _EXTRA.search(p.stem)]
    # A folder-level movie.nfo cannot identify several unrelated films.
    common = sidecars.get("movie") if len({_segment(p)[0] for p in videos}) == 1 else None
    return {p: sidecars.get(p.stem, common) for p in videos}


def _walk(roots):
    def failed(error):
        # Do not publish a partial inventory if a NAS mount goes away.
        raise error

    files = {}
    for root in roots:
        for folder, dirs, names in os.walk(root, onerror=failed):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d.casefold() not in _SKIP)
            files.update(_sidecars(Path(folder), names))
    return files


def _nfo(path):
    """Trust explicit movie TMDB fields only. Never use IMDb IDs, actor or set IDs."""
    if not path:
        return set(), {}
    if path.is_symlink() or not path.is_file():
        raise ValueError("请检查电影 NFO 是否为有效的本地文件")
    with path.open("rb") as stream:
        data = stream.read(2 * 1024 * 1024 + 1)
    try:
        if len(data) > 2 * 1024 * 1024 or b"<!DOCTYPE" in data or b"\0" in data:
            raise ValueError
        xml = ET.fromstring(data)
        if xml.tag.lower() != "movie":
            raise ValueError
    except (ET.ParseError, ValueError, LookupError):
        return set(), {"error": "NFO 格式异常"}
    ids = {
        _number(node.text)
        for node in xml
        if node.tag.lower() == "tmdbid"
        or (node.tag.lower() == "uniqueid" and node.get("type", "").lower() == "tmdb")
    }
    return ids - {0}, {tag: xml.findtext(tag) or "" for tag in ("title", "originaltitle", "year")}


def _title(item, path, meta):
    stem = path.stem if "://" not in (item.get("Path") or "") else ""
    year = _YEAR.search(stem, 1)
    title = _TAG.split(stem[: year.start()] if year else stem, 1)[0].strip(" ._-[(")
    return (
        item.get("Name") or meta.get("title") or title or "无片名",
        item.get("OriginalTitle") or meta.get("originaltitle") or "",
        str(item.get("ProductionYear") or meta.get("year") or (year[0] if year else "")),
    )


def _continuous(parts):
    if len(parts) < 2 or len(set(parts)) != len(parts):
        return False
    if all(part.isdigit() for part in parts):
        return sorted(map(int, parts)) == list(range(1, len(parts) + 1))
    return set(parts) in ({"上", "下"}, {"上", "中", "下"})


def index(items, roots="", mapping="", overrides=None):
    """Return verified TMDB groups, pending files and evidence for manual review."""
    dirs, pairs = _folders(roots, mapping)
    local = _walk(dirs)
    seen, matched, mapped_folders = set(), set(), {}
    owned, blocked, pending, issues = defaultdict(list), {}, set(), []
    unresolved, segments, releases = defaultdict(list), defaultdict(list), defaultdict(set)

    def examine(item, path, sidecar):
        jid = str(item.get("Id") or "")
        manual = _number((overrides or {}).get(jid)) if jid else 0
        ids, meta = _nfo(sidecar)
        ids.update(_number(v) for k, v in (item.get("ProviderIds") or {}).items() if k.lower() == "tmdb")
        ids.discard(0)
        if manual:
            ids = {manual}
        title, original, year = _title(item, path, meta)
        if len(ids) != 1:
            reason = (
                "TMDB ID 冲突 · " + " / ".join(map(str, sorted(ids)))
                if ids
                else meta.get("error") or "缺少可信的 TMDB ID"
            )
            issues.append(dict(item=jid, title=title, reason=reason))
            for mid in ids:
                blocked[mid] = reason
            for name in {title, original} - {""}:
                unresolved[_key(name)].append(dict(year=year, reason=reason, item=jid))
            return
        mid = next(iter(ids))
        if not jid:
            pending.add(mid)
            return
        if item.get("IsMissing") or item.get("IsPlaceHolder") or item.get("LocationType") == "Virtual":
            blocked[mid] = "Jellyfin 仅有占位条目"
            issues.append(dict(item=jid, title=title, reason=blocked[mid]))
            return
        body, part = _segment(path)
        if not part or _number(item.get("PartCount")) > 1:
            # Jellyfin may already have stacked the parts under one real ItemId.
            owned[mid].append(item)
            return
        segments[mid, path.parent, body].append((part, item))
        if body and not _DISC.search(path.stem):
            # Two independently released Part 1 / Part 2 films have distinct IDs.
            series = _key(_YEAR.sub("", _PART.sub("", path.stem)))
            releases[series].add((part, mid))

    for item in items:
        jid = str(item.get("Id") or "")
        if not jid:
            raise ValueError("Jellyfin 电影条目缺少 ID")
        if jid in seen:
            continue
        seen.add(jid)
        raw = Path(item.get("Path") or "")
        mapped = _mapped(raw, pairs)
        path = mapped or raw
        matched.add(path)
        if mapped and not dirs:
            # Mapping alone permits adjacent NFOs, without a recursive scan.
            if path.parent not in mapped_folders:
                mapped_folders[path.parent] = _sidecars(path.parent, os.listdir(path.parent))
            examine(item, path, mapped_folders[path.parent].get(path))
        else:
            examine(item, path, local.get(path))
    for path, sidecar in local.items():
        if path not in matched:
            examine({}, path, sidecar)

    for (mid, _, body), group in segments.items():
        parts = [part for part, _ in group]
        stem = Path(group[0][1]["Path"]).stem
        family = releases.get(_key(_YEAR.sub("", _PART.sub("", stem))), set()) if body else set()
        separate = (
            len(group) == 1
            and (parts[0], mid) in family
            and _continuous([part for part, _ in family])
            and len({tmdb for _, tmdb in family}) == len(family)
        )
        if _continuous(parts) or separate:
            owned[mid].extend(item for _, item in group)
            continue
        reason = "分段重复" if len(set(parts)) < len(parts) else "分段缺失或编号不连续"
        blocked[mid] = reason
        for _, item in group:
            issues.append(dict(item=str(item["Id"]), title=item.get("Name") or stem, reason=reason))

    # A broken second copy cannot disqualify a complete, verified edition.
    for mid, copies in owned.items():
        copies.sort(key=_version_key)
        blocked.pop(mid, None)
        pending.discard(mid)
    return dict(
        owned=dict(owned), blocked=blocked, pending=pending, issues=issues, unresolved=dict(unresolved)
    )


def ambiguity(index, movie):
    """Titles can block a subscription, never establish ownership by themselves."""
    year = str(movie.get("date") or "")[:4]
    for title in (movie.get("title"), movie.get("original")):
        for match in index.get("unresolved", {}).get(_key(title or ""), []):
            if not year or not match["year"] or match["year"] == year:
                return "同名影片待核对 · " + match["reason"]
    return ""


def _version_key(item):
    path = (item.get("Path") or "").lower()
    return path.endswith(".strm") or "://" in path, path


def versions(items):
    result = []
    for item in sorted(items, key=_version_key):
        path = item.get("Path") or ""
        kind = (
            "STRM（未验证播放）"
            if path.lower().endswith(".strm")
            else ("远程（未验证播放）" if "://" in path else "本地")
        )
        name = Path(path).name if "://" not in path else item.get("Name")
        fields = [kind, item.get("LibraryName") or item.get("LibraryId"), name]
        for key, unit in (("PartCount", "段"), ("MediaSourceCount", "版本")):
            if _number(item.get(key)) > 1:
                fields.append(f"{item[key]} {unit}")
        result.append(" · ".join(str(value) for value in fields if value))
    return result

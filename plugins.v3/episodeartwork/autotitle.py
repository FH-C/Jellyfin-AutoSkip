"""自动纠正国产片名，按 Jellyfin 单条目核对来源及文件，不扫描片库。"""

import re
from pathlib import Path

from . import repair, sidecar

# 期数、版本和分段是独立的维度。例如第 3 期纯享下集不能采用第 3 期正片的标题。
_ISSUE = re.compile(
    r"(?P<issue>第[零〇一二三四五六七八九十百两\d]+期|先导片?)"
    r"(?P<edition>纯享版?|加更版?|会员版?|精编版?|正片)?"
    r"(?:[（(](?P<label>[一二三四五六七八九十上中下\d]+)[）)]|"
    r"(?i:part[._-]*)?(?P<part>[上中下]|\d+|[一二三四五六七八九十])(?:集|篇)?)?"
)
_MULTI = re.compile(r"(?i)s\d+[ ._-]*e\d+(?:[- ]+e?\d+|e\d+)(?![a-z0-9])")
_EXTRA = re.compile(r"(?i)(?:第\s*\d+\s*[集话]|[ ._-]*part[._ -]*\d+|[ ._-])*$")


def _result(status, note, title=""):
    return {"status": status, "note": note, "title": title}


def _simplified(text):
    # MP 的来源配置可能返回繁体。只处理新采纳的片名，避免改写已有中文标题。
    try:
        from app.sdk.utilities import convert
    except ImportError:
        return text
    return convert(text, "zh-hans") or text


def _chinese(text):
    return bool(sidecar._HAN.search(text) and not sidecar._GENERIC.fullmatch(sidecar._norm(text)))


def _label(text):
    """提取片源的中文内容。片源的发布序号绝不用于查询本地集号。"""
    prefix = repair._PREFIX.fullmatch(text)
    if prefix:
        return " ".join((prefix[2] or "").split())
    return text if _chinese(text) and not repair.TAG.search(text) else ""


def _filename_title(item, text):
    # Jellyfin 有时采用整个中文文件名作为占位。
    tag = repair.TAG.search(text)
    return bool(tag and text == Path(item.get("Path") or "").stem and _EXTRA.fullmatch(text[tag.end() :]))


def candidate(item):
    text = (item.get("Name") or "").strip()
    if text.isdecimal():
        return False
    return bool(
        repair.PART.search(Path(item.get("Path") or "").stem)
        or repair.chinese_candidate(item)
        or _filename_title(item, text)
        or sidecar._GENERIC.fullmatch(sidecar._norm(text))
        or (not sidecar._HAN.search(text) and re.search("[a-z]", text, re.I))
    )


def _issue(text):
    m = _ISSUE.match(sidecar._norm(text))
    if not m:
        return None
    return (
        "先导片" if m["issue"].startswith("先导") else m["issue"],
        (m["edition"] or "").removesuffix("版"),
        m["label"] or m["part"] or "",
    )


def _segment(text, part, size):
    issue = _issue(text)
    if not issue:
        return False
    index = issue[2]
    if index in ("上", "中", "下"):
        return part == {"上": 1, "中": 2, "下": size}[index] and (index != "中" or size == 3)
    return bool(index) and (index == sidecar._chinese(part) or (index.isdecimal() and int(index) == part))


def _cn(data):
    return "CN" in (data.get("origin_country") or []) or any(
        c.get("iso_3166_1") == "CN" for c in data.get("production_countries") or []
    )


def _probe(source, video, season=None):
    text = (source.embedded(video) or "").strip()
    prefix = repair._PREFIX.fullmatch(text)
    if prefix and int(prefix[1]) != season:
        return ""
    if text == video.stem and not prefix:
        return ""
    return _label(text)


def _files(item, scope, movie):
    primary = scope.locate(item, movie=movie)
    if not primary:
        return []
    files = [primary]
    if len(item.get("MediaSources") or []) > 1:
        # 复用手动补图的分段识别，只接受目录和主名相同、段号各不相同的本地文件。
        files.extend(scope.locate(sub) for _, sub in repair.parts(item))
        if movie or len(files) != len(item["MediaSources"]) or not all(files):
            return []
    for video in files:
        if (
            sum(
                p.stem.casefold() == video.stem.casefold() and p.suffix.lower() in sidecar._VIDEO
                for p in video.parent.iterdir()
            )
            != 1
        ):
            return []
    return files


def _ids(item, records):
    ids = item.get("ProviderIds") or {}
    result = {}
    for key in ("tmdb", "imdb"):
        values = {ids.get(key.title())}
        for fields, _ in records:
            values.update((fields.get(key + "id"), fields.get("@" + key)))
        values -= {None, "", "0"}
        if len(values) > 1:
            raise ValueError("来源编号冲突")
        result[key] = next(iter(values), "")
    return result


def _parts(files, source, season, previous, display):
    # 同一条目的每个 NFO 使用共同集名，不能拿第一段的内嵌标题覆盖其他段。
    tags = [repair.PART.findall(p.stem) for p in files]
    if not all(len(t) == 1 for t in tags):
        return ""
    parts = [int(t[0]) for t in tags]
    if len(files) == 1:
        text = previous or _label(display) or _probe(source, files[0], season)
        return text if _segment(text, parts[0], max(2, parts[0])) else ""
    if sorted(parts) != list(range(1, len(files) + 1)):
        return ""
    # 已核对的中文共同显示名可以沿用，但不复制分段标题。
    common = previous or ("" if repair._PREFIX.fullmatch(display) else _label(display))
    issue = _issue(common)
    if issue and not issue[2] and not any(x in common for x in ("上集", "下集", "上篇", "下篇")):
        return common
    signatures = []
    for video, part in zip(files, parts):
        text = _probe(source, video, season)
        if not _segment(text, part, len(files)):
            return ""
        signatures.append(_issue(text)[:2])
    if len(set(signatures)) != 1:
        return ""
    issue, edition = signatures[0]
    return f"{issue}{edition}（共{len(parts)}段）"


def _movie(item, video, source, ids, previous):
    tmdb, imdb = ids["tmdb"], ids["imdb"]
    year = item.get("ProductionYear")
    if not tmdb.isdigit() or not year:
        return _result("review", "缺少电影编号或年份")
    data = source.movie(tmdb)
    if not data:
        return _result("retry", "等待电影资料")
    if str(data.get("id")) != tmdb or (imdb and data.get("imdb_id") != imdb):
        return _result("review", "电影编号冲突")
    if not _cn(data):
        return _result("keep", "非国产电影")
    runtime = data.get("runtime")
    length = (item.get("RunTimeTicks") or 0) / 600_000_000
    if (data.get("release_date") or "")[:4] != str(year) or not runtime or abs(length - runtime) > 2:
        return _result("review", "电影年份或时长不符")
    name = previous or next(
        (_label(s) for s in (data.get("title"), data.get("original_title")) if s and _label(s)), ""
    )
    return {"title": name or _probe(source, video), "year": year}


def _episode(item, files, source, ids, previous, records):
    video = files[0]
    season, number = item.get("ParentIndexNumber"), item.get("IndexNumber")
    if (
        type(season) is not int
        or season < 1
        or type(number) is not int
        or number < 0
        or item.get("IndexNumberEnd") not in (None, number)
        or not item.get("SeriesId")
    ):
        return _result("review", "季集信息不完整或多集合并")
    tags = [(int(s), int(n)) for s, n in repair.TAG.findall(video.stem)]
    if (tags and tags != [(season, number)]) or _MULTI.search(video.stem):
        return _result("review", "本地文件季集号不符")
    display = (item.get("Name") or "").strip()
    if any(
        fields and (int(fields["season"]), int(fields["episode"])) != (season, number)
        for fields, _ in records
    ):
        return _result("review", "NFO 季集号不符")
    if re.fullmatch(
        r"(?i)(?:第[0-9]+[集话回]|episode#?[0-9]+)", sidecar._norm(display)
    ) and not sidecar._placeholder(display, number):
        return _result("review", "占位标题集号冲突")
    names = [display] + [f.get("title", "").strip() for f, _ in records]
    prefixes = [m for s in names if (m := repair._PREFIX.fullmatch(s))]
    if any(int(m[1]) != season for m in prefixes):
        return _result("review", "片源季号不符")
    if len(files) > 1 or repair.PART.search(video.stem):
        text = _parts(files, source, season, previous, display) if tags else ""
        return {"title": text, "season": season, "number": number}
    if previous:
        return {"title": previous, "season": season, "number": number}
    suffixes = [_label(m[0]) for m in prefixes if m[2]]
    tagged = bool(tags and item.get("SeriesName") and video.stem.startswith(item["SeriesName"]))
    local = next(iter(suffixes), "") if tagged else ""
    if len({_issue(t) for t in suffixes}) > 1:
        return _result("review", "片源期次或版本冲突")
    release = repair._RELEASE.fullmatch(video.stem)
    if release and int(release[1]) != number:
        return _result("review", "文件集号不符")
    if not local and tags:
        local = _probe(source, video, season)
        if local == item.get("SeriesName"):
            local = ""
    check = {**item, "ProviderIds": {"Tmdb": ids["tmdb"]}}
    if local or _filename_title(item, display):
        check["Name"] = ""
    try:
        record = repair.match(check, video, source, release=bool(release))
    except InterruptedError:
        raise
    except Exception:
        if not local:
            raise
        record = {}
    official = _label(record.get("name") or "")
    if local and _issue(local):
        # 时长、版本和分段不完全一致时，只保留本文件自己的中文期名。
        if not record.get("runtime") or not item.get("RunTimeTicks") or _issue(local) != _issue(official):
            official = ""
    if "纯享" in video.stem or "纯享" in (item.get("SeriesName") or ""):
        if "纯享" not in official:
            official = ""
        if "纯享" not in local:
            local = ""
    elif "纯享" in official and "纯享" not in local:
        official = ""
    if not local and not tags and not ids["tmdb"] and not release:
        return _result("review", "缺少可靠的本地季集标识")
    return {"title": official or local, "season": season, "number": number}


def process(item, cfg, source, scope, backup: Path, preview: bool, stopped=lambda: False):
    if stopped():
        raise InterruptedError
    if item.get("LockData") or item.get("LockedFields"):
        return _result("keep", "元数据已锁定")
    if not candidate(item):
        return _result("keep", "保留现有标题")
    movie = item.get("Type") == "Movie"
    try:
        files = _files(item, scope, movie)
        if not files:
            return _result("keep", "目录或版本不适用")
        video = files[0]
        if movie:
            if not any(video.is_relative_to(p) for p in scope.movies):
                return _result("keep", "未指定电影目录")
        elif not any(video.is_relative_to(p) for p in scope.chinese):
            if not any(video.is_relative_to(p) for p in scope.mixed):
                return _result("keep", "未指定中文或混合目录")
            series = source.series(item["SeriesId"])
            if not str(series).isdigit():
                return _result("review", "缺少剧集来源编号")
            data = source.tv(series)
            if not data:
                return _result("retry", "等待剧集产地资料")
            if str(data.get("id")) != str(series) or not _cn(data):
                return _result("keep", "未确认国产剧集")
        records = [sidecar.auto_read(p, movie=movie) for p in files]
        if any(
            f.get("lockdata", "false").lower() not in ("false", "0") or f.get("lockedfields")
            for f, _ in records
        ):
            return _result("keep", "原始文件已锁定")
        ids = _ids(item, records)
        names = {
            f["title"].strip()
            for f, _ in records
            if _chinese(f.get("title", "")) and not repair._PREFIX.fullmatch(f["title"].strip())
        }
        if len(names) > 1:
            return _result("review", "各分段已有不同中文标题")
        previous = next(iter(names), "")
        if movie:
            if any(f and f["year"] != str(item.get("ProductionYear")) for f, _ in records):
                return _result("review", "NFO 年份不符")
            plan = _movie(item, video, source, ids, previous)
        else:
            plan = _episode(item, files, source, ids, previous, records)
        if "status" in plan:
            return plan
        title = plan["title"]
        if not title:
            return _result("review", "缺少可靠的中文标题")
        display = (item.get("Name") or "").strip()
        if _label(display) and not repair._PREFIX.fullmatch(display) and display != title:
            return _result("keep", "保留现有中文标题")
        if not previous and title != display:
            title = _simplified(title)
        changes = [(p, d) for p, (f, d) in zip(files, records) if f.get("title", "").strip() != title]
        if not changes:
            if item.get("Name") != title:
                return _result("sync", "已有中文 NFO，待刷新", title)
            return _result("keep", "中文标题已同步")
        # 所有分段先做无副作用预检，任何文件存在歧义都不进行本批写入。
        for apply in [False] if preview is not False else [False, True]:
            for path, digest in changes:
                if stopped():
                    raise InterruptedError
                status = sidecar.auto_write(
                    path, digest=digest, backup=backup, movie=movie, apply=apply, **plan, **ids
                )
                if status != ("updated" if apply else "ready"):
                    retry = status in ("busy", "io_error", "backup_error", "changed", "missing")
                    return _result("retry" if retry else "review", "保留原始文件（" + status + "）")
        return _result(status, f"中文标题「{title}」", title)
    except InterruptedError:
        raise
    except (ValueError, TypeError, KeyError):
        return _result("review", "元数据不完整或身份冲突")
    except Exception as exc:
        return _result("retry", "等待来源或文件可用（" + type(exc).__name__ + "）")

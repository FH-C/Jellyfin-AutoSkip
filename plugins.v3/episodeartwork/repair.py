"""先核对媒体身份与路径，再逐集补图或更新 NFO。"""

import re
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from . import art
from .sidecar import (
    _HAN,
    _RELEASE,
    _VIDEO,
    _placeholder,
    _source,
    create_title,
    patch_movie,
    patch_title,
)

VIDEO = _VIDEO - {".strm"}
TAG = re.compile(r"(?i)(?<![a-z\d])s(\d{1,3})[. _-]*e(\d{1,5})(?!\d)")
KEYS = ("official", "frames", "titles", "skipped", "errors")


PART = re.compile(r"(?i)(?<![a-z0-9])part[._ -]*0*([1-9]\d?)(?![a-z0-9])")


def parts(item):
    """只处理 Jellyfin 明确归入同条目的本地分段，不猜相邻的下集。"""
    current = Path(item.get("Path") or "")
    seen = {current}
    for media in item.get("MediaSources") or []:
        video = Path(media.get("Path") or "")
        if video in seen or video.parent != current.parent or media.get("Protocol") != "File":
            continue
        tag = PART.search(video.stem)
        if not tag or not TAG.search(video.stem):
            continue

        def signature(p):
            return re.sub(r"[ ._-]+", "", PART.sub("", p.stem)).casefold()

        if signature(current) != signature(video):
            continue
        seen.add(video)
        yield (
            tag.group(1),
            {
                **item,
                "Path": str(video),
                "RunTimeTicks": media.get("RunTimeTicks") or 0,
                "MediaSources": [],
                "ImageTags": {},
            },
        )


class Scope:
    def __init__(self, cfg):
        self.roots = [self.absolute(s.strip()) for s in cfg["roots"].splitlines() if s.strip()]
        if not self.roots or any(not p.is_dir() or p.resolve() != p for p in self.roots):
            raise ValueError("请填写可访问的电视剧目录")
        self.chinese = [
            self.absolute(s.strip()) for s in (cfg.get("chinese_roots") or "").splitlines() if s.strip()
        ]
        if any(not any(p.is_relative_to(root) for root in self.roots) for p in self.chinese):
            raise ValueError("中文剧集目录需要在电视剧目录内")
        self.mixed = [
            self.absolute(s.strip()) for s in (cfg.get("mixed_roots") or "").splitlines() if s.strip()
        ]
        if any(not any(p.is_relative_to(root) for root in self.roots) for p in self.mixed):
            raise ValueError("混合剧集目录需要在电视剧目录内")
        self.movies = [
            self.absolute(s.strip()) for s in (cfg.get("movie_roots") or "").splitlines() if s.strip()
        ]
        self.mapping = []
        for line in cfg["mapping"].splitlines():
            if not line.strip():
                continue
            a, b = line.split("=>")
            self.mapping.append((self.absolute(a.strip()), self.absolute(b.strip())))
        self.mapping.sort(key=lambda v: len(v[0].parts), reverse=True)

    @staticmethod
    def absolute(raw):
        p = Path(raw)
        if not p.is_absolute() or ".." in p.parts or len(p.parts) < 2:
            raise ValueError("路径必须为绝对目录")
        return p

    def local(self, raw):
        """只做路径变换。自动任务收集候选时无需逐个访问文件系统。"""
        path = Path(raw or "")
        if not path.is_absolute() or ".." in path.parts or path.suffix.lower() not in VIDEO:
            return None
        for original, local in self.mapping:
            if path.is_relative_to(original):
                return local / path.relative_to(original)
        return path

    def locate(self, item, *, movie=False):
        kind = "Movie" if movie else "Episode"
        if item.get("Type") != kind or item.get("LocationType") not in (None, "FileSystem"):
            return None
        path = self.local(item.get("Path"))
        roots = self.roots + self.movies if movie else self.roots
        if not path or not any(path.is_relative_to(root) for root in roots):
            return None
        if not path.is_file() or path.resolve() != path or not path.stat().st_size:
            return None
        return path


def match(item, video, source, *, release=False):
    """有效单集 ID 冲突时拒绝。没有 ID 时还要核对文件名、季集和时长。"""
    season, number = item.get("ParentIndexNumber"), item.get("IndexNumber")
    if not all(type(n) is int and n > 0 for n in (season, number)):
        return {}
    if item.get("IndexNumberEnd") not in (None, number) or not item.get("SeriesId"):
        return {}
    tags = TAG.findall(video.stem)
    if len(tags) > 1 or re.search(r"(?i)s\d+e\d+(?:-|\s*)e\d+", video.stem):
        return {}
    for s, e in tags + TAG.findall(item.get("Name") or ""):
        if (int(s), int(e)) != (season, number):
            return {}
    series = source.series(item["SeriesId"])
    if not str(series).isdigit():
        return {}
    record = source.season(series, season).get(number) or {}
    if not record.get("id"):
        return {}
    old = str((item.get("ProviderIds") or {}).get("Tmdb") or "")
    same_id = old.isdigit() and old == str(record["id"])
    if old not in ("", "None", "0") and not same_id:
        return {}
    minutes = (item.get("RunTimeTicks") or 0) / 600_000_000
    expected = record.get("runtime") or 0
    if release:
        # 旧式 EP 文件名未标季号，额外核对季目录和完整剧情，不能仅凭时长认领。
        folder = re.fullmatch(r"(?i)s(?:eason)?[ ._-]*([0-9]{1,3})", video.parent.name)
        plot = (item.get("Overview") or "").strip()
        if not (
            folder
            and int(folder[1]) == season
            and expected
            and minutes
            and len(plot) >= 20
            and plot == (record.get("overview") or "").strip()
        ):
            return {}
    elif not same_id and not (len(tags) == 1 and expected and minutes):
        return {}
    if minutes and expected and abs(minutes - expected) > 2:
        return {}
    return record


def primary(item):
    return bool((item.get("ImageTags") or {}).get("Primary"))


def placeholder(item):
    number = item.get("IndexNumber")
    return type(number) is int and number > 0 and _placeholder(item.get("Name") or "", number)


_PREFIX = re.compile(
    r"(?i)[a-z][a-z0-9 .,'’:&!-]*?\s+S([0-9]{1,3})E[0-9]{1,5}(?:\s+((?:第\s*\d+\s*期|先导).*))?"
)
_ISSUE = re.compile(r"第\s*(\d+)\s*期\s*(纯享)?\s*(?:[（(]([一二三四五六七八九十上下\d]+)[）)]|([上下])集?)?")


def chinese_candidate(item):
    name = item.get("Name") or ""
    return bool(_RELEASE.fullmatch(name) or _PREFIX.fullmatch(name))


def chinese_title(video, item, source, confirmed_prelude):
    """仅使用本地季集号。片源可能把多种版本混排，片源序号不作为单集身份。"""
    season, number = item.get("ParentIndexNumber"), item.get("IndexNumber")
    if not (type(season) is int and season > 0 and type(number) is int and number >= 0):
        return "", ""
    if item.get("IndexNumberEnd") not in (None, number) or len(item.get("MediaSources") or []) > 1:
        return "", ""
    series = item.get("SeriesName") or ""
    if not item.get("SeriesId") or not _HAN.search(series):
        return "", ""
    name = item.get("Name") or ""
    release = _RELEASE.fullmatch(name)
    if release and int(release[1]) == number and video.stem == name:
        record = match(item, video, source, release=True)
        text = record.get("name") or ""
        return (text, name) if _HAN.search(text) else ("", "")

    prefix = _PREFIX.fullmatch(name)
    if not prefix or int(prefix[1]) != season or not video.stem.startswith(series):
        return "", ""
    if [(int(s), int(e)) for s, e in TAG.findall(video.stem)] != [(season, number)]:
        return "", ""
    if re.search(r"(?i)s\d+e\d+[- ]+e?\d+", video.stem):
        return "", ""
    suffix = prefix[2]
    if not suffix:
        # 第零集可能是花絮，只有管理员已从外部确认的单个条目才写先导片。
        return ("先导片", "") if number == 0 and confirmed_prelude is True else ("", "")
    suffix = " ".join(suffix.split())
    issue = _ISSUE.match(suffix)
    if issue and number > 0:
        # 只在本地文件身份、时长、期次、版本和上下集均相符时采用精简的中文来源名。
        try:
            record = match({**item, "Name": suffix}, video, source)
        except Exception:
            record = {}
        official = record.get("name") or ""
        other = _ISSUE.match(official)
        if other and other.groups() == issue.groups() and record.get("runtime") and item.get("RunTimeTicks"):
            return official, ""
    return suffix, ""


def title(video, item, record, backup, preview, expected, release_name=""):
    if not record.get("name") or not (release_name or placeholder(item)):
        return "keep"
    nfo = video.with_suffix(".nfo")
    if not nfo.is_file() or nfo.is_symlink():
        return "missing"
    if not expected:
        with _source(nfo) as (f, _):
            expected = sha256(f.read(2 * 1024 * 1024 + 1)).hexdigest()
    return patch_title(
        video,
        item["ParentIndexNumber"],
        item["IndexNumber"],
        record["name"],
        expected,
        backup,
        apply=not preview,
        release_name=release_name,
    )


def picture(video, item, record, source, mode, allow_frames, preview):
    if mode == "none" or art.has_art(video):
        return ""
    if primary(item):
        if mode != "copy":
            return ""
        if preview or art.put(video, source.primary(item["Id"])) == "written":
            return "copy"
        return "error"
    if mode == "copy":
        return ""
    still = record.get("still_path")
    if mode == "auto" and still:
        if preview:
            return "official"
        try:
            status = art.put(video, source.official(still))
            if status == "written":
                return "official"
            if status == "exists":
                return ""
        except (OSError, ValueError):
            pass
    if not allow_frames:
        return "error" if mode == "auto" and still else ""
    seconds = (item.get("RunTimeTicks") or 0) / 10_000_000
    if seconds < 3:
        return "error"
    if preview:
        return "frames"
    return "frames" if art.put(video, art.grab(video, seconds)) == "written" else "error"


def movie_title(video, item, source, backup, preview, expected, target, correct_id):
    """电影仅处理管理员点选、带原始文件摘要且已通过独立 IMDb 编号验证的条目。"""
    ids = item.get("ProviderIds") or {}
    imdb, old = ids.get("Imdb") or "", ids.get("Tmdb") or ""
    year = item.get("ProductionYear")
    minutes = (item.get("RunTimeTicks") or 0) / 600_000_000
    if (
        not expected
        or not re.fullmatch(r"tt[0-9]{6,12}", imdb)
        or not old.isdigit()
        or (target != old and correct_id is not True)
        or not year
        or not minutes
        or len(item.get("MediaSources") or []) > 1
    ):
        return [], "电影身份或原始摘要未确认"
    data = source.movie(target)
    countries = {c.get("iso_3166_1") for c in data.get("production_countries") or []}
    if (
        str(data.get("id")) != target
        or data.get("imdb_id") != imdb
        or "CN" not in countries
        or (data.get("release_date") or "")[:4] != str(year)
        or abs(minutes - (data.get("runtime") or 0)) > 2
        or not data.get("runtime")
    ):
        return [], "电影来源的编号、年份、出品地或片长不符"
    text = next((s for s in (data.get("title"), data.get("original_title")) if s and _HAN.search(s)), "")
    if not text:
        return [], "来源缺少中文电影名"
    result = patch_movie(
        video,
        old,
        year,
        item["Name"],
        text,
        expected,
        backup,
        apply=not preview,
        imdb=imdb,
        new_tmdb=target if target != old else "",
    )
    if result in ("ready", "updated"):
        note = "标题「" + text + "」"
        if target != old:
            note += " · TMDB " + old + " → " + target
        # 纠正编号不可触发整部电影的自动重刮，避免其他元数据被替换。
        return ["titles"], note + " · 仅处理 NFO"
    return (
        [] if result in ("keep", "mismatch", "missing", "bad_title") else ["errors"]
    ), "保留电影 NFO（" + result + "）"


def process(
    item,
    cfg,
    source,
    scope,
    backup,
    preview,
    mode="auto",
    titles=True,
    expected="",
    confirmed_prelude=False,
    movie_tmdb="",
    correct_movie_id=False,
):
    video = scope.locate(item, movie=bool(movie_tmdb))
    if not video:
        return [], "目录不可访问或不在范围内"
    if item.get("LockData") or item.get("LockedFields"):
        return [], "元数据已锁定"
    if (
        sum(
            1
            for f in video.parent.iterdir()
            if f.stem.casefold() == video.stem.casefold() and f.suffix.lower() in VIDEO
        )
        != 1
    ):
        return [], "同名视频共用附属文件，需人工核对"
    if PART.search(video.stem):
        titles = False
        if mode == "auto":
            mode = "frame"
    can_title = titles and cfg["titles"] is True
    chinese = any(video.is_relative_to(p) for p in scope.chinese)
    if movie_tmdb:
        if not can_title or not chinese or mode != "none":
            return [], "电影仅限中文目录内明确点选的标题操作"
        return movie_title(video, item, source, backup, preview, expected, movie_tmdb, correct_movie_id)
    localize = can_title and chinese and chinese_candidate(item)
    want_title = can_title and placeholder(item)
    want_art = mode != "none" and not (primary(item) and mode != "copy") and not art.has_art(video)
    record = {}
    notes = []
    if want_title or (want_art and mode == "auto"):
        try:
            record = match(item, video, source)
        except Exception:
            notes.append("TMDB 查询失败")
    changes = []
    if want_art:
        try:
            result = picture(video, item, record, source, mode, cfg["frames"] is True, preview)
        except Exception:
            result = "error"
        if result:
            notes.append(
                {
                    "frames": "本集截图",
                    "official": "TMDB 剧照",
                    "error": "图片处理失败",
                    "copy": "保存 Jellyfin 单集图",
                }[result]
            )
            changes.append("errors" if result == "error" else result)
    if want_title or localize:
        text = record.get("name")
        try:
            if localize:
                text, release = chinese_title(video, item, source, confirmed_prelude)
                if not text or (expected and not release):
                    status = "keep"
                elif release:
                    status = title(video, item, {"name": text}, backup, preview, expected, release)
                else:
                    status = create_title(
                        video, item["ParentIndexNumber"], item["IndexNumber"], text, apply=not preview
                    )
            elif chinese and not _HAN.search(text or ""):
                status = "keep"
            else:
                status = title(video, item, record, backup, preview, expected)
        except Exception:
            status = "io_error"
        if status in ("ready", "updated"):
            changes.append("titles")
            notes.append("标题「" + text + "」")
        elif status in ("keep", "bad_title", "mismatch", "missing"):
            notes.append("无可靠标题或 NFO 不匹配")
        else:
            changes.append("errors")
            notes.append("保留 NFO（" + status + "）")
    if mode in ("auto", "frame") and cfg["frames"] is True:
        for number, segment in parts(item):
            try:
                local = scope.locate(segment)
                if not local or art.has_art(local):
                    continue
                if (
                    sum(
                        1
                        for f in local.parent.iterdir()
                        if f.stem.casefold() == local.stem.casefold() and f.suffix.lower() in VIDEO
                    )
                    != 1
                ):
                    notes.append("分段版本不唯一")
                    continue
                result = picture(local, segment, {}, source, "frame", True, preview)
            except Exception:
                result = "error"
            if result:
                notes.append("Part " + number + (" 取帧失败" if result == "error" else " 独立截图"))
                changes.append("errors" if result == "error" else "frames")
    if not preview and set(changes) - {"errors"}:
        try:
            source.refresh(item["Id"], "titles" in changes)
        except Exception:
            changes.append("errors")
            notes.append("已落盘，Jellyfin 刷新失败")
    return changes, " · ".join(notes) or "无需修改"


def run(cfg, source, backup, preview, targets=None, stopped=lambda: False, progress=lambda _: None):
    scope = Scope(cfg)
    stats = Counter()
    count = 0
    details = []
    candidates = (
        targets
        if targets is not None
        else (
            {"id": row["Id"]}
            for row in source.inventory()
            if not primary(row)
            or (cfg["titles"] and (placeholder(row) or (scope.chinese and chinese_candidate(row))))
            or any(parts(row))
        )
    )
    for opts in candidates:
        if stopped():
            raise InterruptedError
        key = opts["id"]
        name = "单集"
        count += 1
        if count % 10 == 0:
            progress(f"正在核对第 {count} 集")
        try:
            item = source.item(key)
            name = "{} · S{}E{}".format(
                item.get("SeriesName") or "剧集", item.get("ParentIndexNumber"), item.get("IndexNumber")
            )
            if item.get("Type") == "Movie":
                name = item.get("Name", "电影")
            changes, note = process(
                item,
                cfg,
                source,
                scope,
                backup,
                preview,
                opts.get("picture", "auto"),
                opts.get("titles", True),
                opts.get("digest", ""),
                opts.get("confirmed_prelude", False),
                opts.get("movie_tmdb", ""),
                opts.get("correct_movie_id", False),
            )
        except Exception as exc:
            changes, note = ["errors"], "未处理（" + type(exc).__name__ + "）"
        stats.update(changes or ["skipped"])
        details.append({"id": key, "name": name, "note": note, "changes": changes})
    return {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "message": "预览完成" if preview else "处理完成",
        "preview": preview,
        "episodes": count,
        "counts": {k: stats[k] for k in (*KEYS, "copy")},
        "rows": details,
    }

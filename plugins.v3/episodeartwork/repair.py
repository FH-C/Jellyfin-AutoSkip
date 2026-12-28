"""先核对媒体身份与路径，再逐集补图或更新 NFO。"""

import re
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from . import art
from .sidecar import _placeholder, _source, patch_title

VIDEO = {".mkv", ".mp4", ".ts", ".m2ts", ".mov", ".avi", ".m4v", ".flv", ".webm", ".mpg", ".mpeg", ".wmv"}
TAG = re.compile(r"(?i)(?<![a-z\d])s(\d{1,3})[. _-]*e(\d{1,5})(?!\d)")
KEYS = ("official", "frames", "titles", "skipped", "errors")


class Scope:
    def __init__(self, cfg):
        self.roots = [self.absolute(s.strip()) for s in cfg["roots"].splitlines() if s.strip()]
        if not self.roots or any(not p.is_dir() or p.resolve() != p for p in self.roots):
            raise ValueError("请填写可访问的电视剧目录")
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

    def locate(self, item):
        if item.get("Type") != "Episode" or item.get("LocationType") not in (None, "FileSystem"):
            return None
        path = Path(item.get("Path") or "")
        if not path.is_absolute() or ".." in path.parts or path.suffix.lower() not in VIDEO:
            return None
        for original, local in self.mapping:
            if path.is_relative_to(original):
                path = local / path.relative_to(original)
                break
        if not any(path.is_relative_to(root) for root in self.roots):
            return None
        if not path.is_file() or path.resolve() != path or not path.stat().st_size:
            return None
        return path


def match(item, video, source):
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
    if not same_id and not (len(tags) == 1 and expected and minutes):
        return {}
    if minutes and expected and abs(minutes - expected) > 2:
        return {}
    return record


def primary(item):
    return bool((item.get("ImageTags") or {}).get("Primary"))


def placeholder(item):
    number = item.get("IndexNumber")
    return type(number) is int and number > 0 and _placeholder(item.get("Name") or "", number)


def title(video, item, record, backup, preview, expected):
    if not record.get("name") or not placeholder(item):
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


def process(item, cfg, source, scope, backup, preview, mode="auto", titles=True, expected=""):
    video = scope.locate(item)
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
    want_title = titles and cfg["titles"] is True and placeholder(item)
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
    if want_title:
        try:
            status = title(video, item, record, backup, preview, expected)
        except Exception:
            status = "io_error"
        if status in ("ready", "updated"):
            changes.append("titles")
            notes.append("标题「" + record["name"] + "」")
        elif status in ("keep", "bad_title", "mismatch", "missing"):
            notes.append("无可靠标题或 NFO 不匹配")
        else:
            changes.append("errors")
            notes.append("保留 NFO（" + status + "）")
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
            if not primary(row) or (cfg["titles"] and placeholder(row))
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
            )
        except Exception as exc:
            changes, note = ["errors"], "未处理（" + type(exc).__name__ + "）"
        stats.update(set(changes) or ["skipped"])
        details.append({"id": key, "name": name, "note": note, "changes": changes})
    return {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "message": "预览完成" if preview else "处理完成",
        "preview": preview,
        "episodes": count,
        "counts": {k: stats[k] for k in (*KEYS, "copy")},
        "rows": details,
    }

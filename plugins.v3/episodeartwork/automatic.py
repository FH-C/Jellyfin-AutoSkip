"""整理时只收集目标路径。定时任务按两个增量游标补漏，并复核 Jellyfin 刷新结果。"""

import hashlib
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import autotitle, repair, transfers

BATCH = 40
DAY = 86400


def _paths(cfg):
    for field in ("chinese_roots", "mixed_roots", "movie_roots"):
        for s in (cfg.get(field) or "").splitlines():
            if s.strip():
                yield repair.Scope.absolute(s.strip())


def _inside(path, roots):
    return path is not None and any(path.is_relative_to(root) for root in roots)


class Queue:
    """任务和游标一起落盘。事件更新令牌，防止旧任务清除正在入库的同名文件。"""

    def __init__(self, base, cfg):
        self.roots = tuple(_paths(cfg))
        keys = ("server", "mapping", "roots", "chinese_roots", "mixed_roots", "movie_roots", "auto_preview")
        raw = json.dumps([cfg.get(k) for k in keys]).encode()
        base.mkdir(parents=True, exist_ok=True)
        self.db = base / ("titles-" + hashlib.sha256(raw).hexdigest()[:24] + ".db")
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                path TEXT PRIMARY KEY, token TEXT NOT NULL, first REAL NOT NULL, due REAL NOT NULL,
                item TEXT NOT NULL DEFAULT '', attempts INTEGER DEFAULT 0, target TEXT DEFAULT '',
                status TEXT DEFAULT '', note TEXT DEFAULT '')""")
            db.execute("CREATE INDEX IF NOT EXISTS by_due ON jobs(due)")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def get(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM state WHERE k=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    @staticmethod
    def save(db, key, value):
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))

    def request(self):
        with self.connect() as db:
            self.save(db, "daily", True)

    def enqueue(self, paths, now):
        selected = {p for p in paths if _inside(Path(p), self.roots)}
        with self.connect() as db:
            for path in selected:
                db.execute(
                    "INSERT OR REPLACE INTO jobs(path,token,first,due) VALUES(?,?,?,?)",
                    (path, uuid4().hex, now, now + 90),
                )
        return len(selected)

    def pending(self, now, limit=BATCH):
        with self.connect() as db:
            return db.execute(
                "SELECT * FROM jobs WHERE due<=? ORDER BY due,path LIMIT ?", (now, limit)
            ).fetchall()

    def unindexed(self):
        with self.connect() as db:
            return dict(db.execute("SELECT path,first FROM jobs WHERE item=''"))

    def status(self):
        with self.connect() as db:
            counts = dict(db.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status"))
            sample = db.execute("SELECT path,note,status FROM jobs ORDER BY due LIMIT 20").fetchall()
        return {
            "queued": sum(counts.values()),
            "review": counts.get("review", 0),
            "sample": [{"name": Path(r["path"]).name, "note": r["note"] or "等待入库"} for r in sample],
            "last": self.get("last"),
            "daily": self.get("summary"),
            "last_write": self.get("last_write"),
        }

    def finish(self, job, key, result, now):
        status = result["status"]
        attempts = job["attempts"] + 1
        target = result.get("title") or job["target"]
        if result.get("relocate"):
            key = target = ""
        if status in ("updated", "sync"):
            wait = 60 if attempts <= 2 else DAY
        elif status == "retry":
            wait = (180, 900, 3600)[attempts - 1] if attempts <= 3 else DAY
        elif status == "review":
            wait = DAY
        else:
            wait = 0
        with self.connect() as db:
            where = (job["path"], job["token"])
            if wait:
                db.execute(
                    """UPDATE jobs SET due=?,item=?,attempts=?,target=?,status=?,note=?
                       WHERE path=? AND token=?""",
                    (now + wait, key, attempts, target, status, result["note"], *where),
                )
            else:
                db.execute("DELETE FROM jobs WHERE path=? AND token=?", where)


def history_since(cursor):
    """以整理记录的主键为界。第一次启用仅取最新主键，避免历史整库回放。"""
    from app.sdk import queries

    high, paths, page = cursor or 0, set(), 1
    while True:
        result = queries.list_transfer_history(
            filters={"status": True},
            page={
                "page": page,
                "count": 1 if cursor is None else 150,
                "sort": {"field": "id", "direction": "desc"},
            },
        )
        for row in result.items:
            high = max(high, row.id)
            if cursor is None or row.id <= cursor:
                return high, paths
            paths.update(transfers.history_destinations(row))
        if not result.has_next:
            return high, paths
        if not result.items:
            raise ValueError("整理记录分页中断")
        page += 1


def _media_paths(row, scope):
    yield scope.local(row.get("Path"))
    for _, part in repair.parts(row):
        yield scope.local(part.get("Path"))


def discover(queue, scope, source, now, daily, stopped):
    """记录所有命中后再推进游标。普通一分钟任务只在有未定位的整理路径时查询。"""
    unknown = {r["path"]: r["first"] for r in queue.pending(now) if not r["item"]}
    watermark = queue.get("since")
    first = watermark is None
    daily = daily or first
    high, paths, failures = None, set(), []
    if daily:
        unknown.update(queue.unindexed())
        try:
            high, paths = history_since(queue.get("history"))
        except Exception as exc:
            failures.append("整理记录 " + type(exc).__name__)
        for path in paths:
            if _inside(Path(path), queue.roots):
                unknown.setdefault(path, watermark or now)
    if not daily and not unknown:
        return {}
    since = (watermark if watermark is not None else now - 1800) if daily else now
    # 尚未收录的路径各自保留已检查时间，停机或大批量入库后不会被截断。
    if unknown:
        since = min(since, min(unknown.values()) - 300)
    found, visited = {}, 0
    for row in source.changed(since - 60):
        if stopped():
            raise InterruptedError
        visited += 1
        path = scope.local(row.get("Path"))
        if not _inside(path, queue.roots):
            continue
        if repair.PART.search(path.stem) and not row.get("MediaSources") and unknown:
            row = source.item(row["Id"])
        for candidate in _media_paths(row, scope):
            if not _inside(candidate, queue.roots):
                continue
            if str(candidate) in unknown or (daily and candidate == path and autotitle.candidate(row)):
                found[str(candidate)] = row["Id"]
    if stopped():
        raise InterruptedError
    with queue.connect() as db:
        for path in unknown.keys() | found.keys():
            key = found.get(path, "")
            db.execute(
                "INSERT OR IGNORE INTO jobs(path,token,first,due,item) VALUES(?,?,?,?,?)",
                (path, uuid4().hex, now, now, key),
            )
            if key:
                db.execute(
                    """UPDATE jobs SET item=?,attempts=0,target='',status='',note=''
                            WHERE path=? AND item<>?""",
                    (key, path, key),
                )
            else:
                db.execute("UPDATE jobs SET first=? WHERE path=? AND item='' AND first<?", (now, path, now))
        if daily:
            queue.save(db, "since", now)
            if high is not None:
                queue.save(db, "history", high)
            queue.save(db, "daily", False)
    return dict(changed=visited, matched=len(found), transfers=len(paths), warnings=failures, baseline=first)


def _handle(job, key, cfg, scope, source, backup, preview, stopped):
    if not key:
        if job["attempts"] >= 3 and not Path(job["path"]).is_file():
            return dict(status="keep", note="文件已移出媒体目录")
        return dict(status="retry", note="等待 Jellyfin 收录")
    try:
        item = source.item(key)
    except ValueError:
        return dict(status="retry", note="等待条目重新收录", relocate=True)
    if item.get("Id") != key or Path(job["path"]) not in _media_paths(item, scope):
        return dict(status="retry", note="文件路径变动，重新定位条目", relocate=True)
    if job["target"] and item.get("Name") == job["target"]:
        return dict(status="verified", note="Jellyfin 已显示中文标题")
    result = autotitle.process(item, cfg, source, scope, backup, preview, stopped)
    if result["status"] in ("updated", "sync"):
        if preview:
            return {**result, "status": "ready"}
        if stopped():
            raise InterruptedError
        try:
            source.refresh(key, True, images=False)
        except Exception:
            return {**result, "status": "retry", "note": "NFO 已就绪，Jellyfin 刷新待重试"}
        result["note"] += " · 已请求刷新，等待回读"
    return result


def run(cfg, queue, source, backup, stopped=lambda: False, now=None):
    now = now if now is not None else time.time()
    daily = queue.get("daily", False) or queue.get("since") is None
    if not daily and not queue.pending(now, 1):
        return None
    scope = repair.Scope(cfg)
    preview = cfg.get("auto_preview") is not False
    discovery = discover(queue, scope, source, now, daily, stopped)
    counts, rows, seen = Counter(), [], {}
    for job in queue.pending(now):
        if stopped():
            raise InterruptedError
        path, key = job["path"], job["item"]
        try:
            if key and key in seen and not job["target"]:
                result = seen[key]
            else:
                result = _handle(job, key, cfg, scope, source, backup, preview, stopped)
                if key and not job["target"]:
                    seen[key] = result
        except InterruptedError:
            raise
        except Exception as exc:
            result = dict(status="retry", note="下次重试（" + type(exc).__name__ + "）")
        if stopped():
            raise InterruptedError
        queue.finish(job, key, result, now)
        counts[result["status"]] += 1
        rows.append(dict(name=Path(path).name, status=result["status"], note=result["note"]))
    report = dict(
        time=datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M"),
        preview=preview,
        counts=dict(counts),
        rows=rows,
        discovery=discovery,
    )
    with queue.connect() as db:
        queue.save(db, "last", report)
        if daily:
            queue.save(db, "summary", report)
        if counts["updated"]:
            queue.save(db, "last_write", report)
    return report

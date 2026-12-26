"""MoviePilot v3.3.10 适配。SDK 只读查询，缺少的操作走本机鉴权 REST 接口。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo


SOURCE = "themoviedb"
MOVIE = "电影"


class AlreadySubscribed(RuntimeError):
    def __init__(self, sid):
        self.sid = sid
        super().__init__("MP 已存在该订阅")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def connect(config: dict):
    # 插件配置不能覆盖目标地址或令牌。固定凭据只发往同一 MP 进程的监听端口。
    from app.schemas.types import MediaType
    from app.sdk import queries
    from app.sdk.config import settings
    from app.sdk.plugin import PluginChain

    chain = PluginChain()
    return Client(
        _LocalAPI(settings),
        queries,
        ZoneInfo(settings.TZ),
        lambda mid: chain.tmdb_info(tmdbid=mid, mtype=MediaType.MOVIE),
        settings.TMDB_IMAGE_URL,
    )


class _LocalAPI:
    def __init__(self, settings):
        prefix = settings.API_V1_STR.rstrip("/")
        port = int(settings.PORT)
        if (
            not re.fullmatch(r"/[a-zA-Z0-9_/-]+", prefix)
            or not 1 <= port <= 65535
            or not settings.API_TOKEN
        ):
            raise RuntimeError("请检查 MP 的本机接口配置")
        self._base = f"http://127.0.0.1:{port}{prefix}"
        self._key = settings.API_TOKEN
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def __call__(self, route, *, body=None, **params):
        url = self._base + route + ("?" + urlencode(params) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        request = Request(
            url,
            data=data,
            headers={
                "X-API-KEY": self._key,
                "Content-Type": "application/json",
                "Accept-Language": "zh-CN",
            },
        )
        # 写请求即使超时也不能重试。上层将按电影身份回查。
        try:
            with self._opener.open(request, timeout=35) as response:
                result = json.load(response)
        except HTTPError as exc:
            exc.close()
            raise RuntimeError(f"MP {route} 请求失败（HTTP {exc.code}）") from None
        except (URLError, OSError, ValueError):
            raise RuntimeError(f"MP {route} 未返回有效结果") from None
        if not isinstance(result, dict) or result.get("success") is not True or "data" not in result:
            raise RuntimeError(f"MP {route} 操作未成功")
        payload = result["data"]
        if route == "/subscribe/" and isinstance(payload, dict):
            # exist_ok 会让已有订阅也返回 success=true，不能计入本次新增。
            msg = str(result.get("message") or "").lower()
            if "订阅已存在" in msg or "already exist" in msg or "already subscribed" in msg:
                raise AlreadySubscribed(str(payload.get("id") or ""))
        return payload


def _id(value):
    return int(value) if re.fullmatch(r"[1-9][0-9]*", str(value)) else 0


def _day(value):
    try:
        return date.fromisoformat(str(value or "")[:10]).isoformat()
    except ValueError:
        return ""


def _poster(value, image_url=None):
    path = str(value or "").strip()
    if re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)", path):
        path = image_url(path, "w500") if image_url else "https://image.tmdb.org/t/p/w500" + path
    url = urlsplit(path)
    if url.scheme in ("http", "https") and url.hostname and not url.username and not url.password:
        return url._replace(query="", fragment="").geturl()
    return ""


def _identity(mid):
    if not _id(mid):
        raise ValueError("TMDB 电影 ID 无效")
    return {"media_source": SOURCE, "media_id": str(mid)}


def _movie(row, image_url=None):
    if not isinstance(row, dict):
        raise RuntimeError("MP 未返回有效的电影资料")
    raw = row.get("tmdb_info") or {}
    ids = {_id(v) for v in (row.get("media_id"), row.get("tmdb_id"), raw.get("id")) if v is not None}
    title = row.get("title") or row.get("original_title") or raw.get("title")
    if (
        row.get("media_source") not in (None, SOURCE)
        or row.get("type") not in (None, MOVIE, "movie")
        or not title
        or len(ids) != 1
        or 0 in ids
    ):
        raise RuntimeError("MP 返回的电影身份不完整或冲突")
    return {
        "id": ids.pop(),
        "title": str(title),
        "original": row.get("original_title") or "",
        "date": _day(row.get("release_date") or raw.get("release_date")),
        "poster": _poster(row.get("poster_path") or raw.get("poster_path"), image_url),
    }


def _collection(row):
    group = (row.get("tmdb_info") or {}).get("belongs_to_collection")
    if group is not None and (not isinstance(group, dict) or not _id(group.get("id"))):
        raise RuntimeError("MP 返回的电影合集归属不完整")
    group = group or {}
    keys = {_id(v) for v in (row.get("collection_id"), group.get("id")) if v not in (None, 0, "")}
    if len(keys) > 1 or 0 in keys:
        raise RuntimeError("MP 返回的电影合集归属冲突")
    return next(iter(keys), 0), group.get("name") or row.get("collection_name") or ""


class Client:
    def __init__(self, api, queries, zone, tmdb=None, image_url=None):
        self.api = api
        self.queries = queries
        self.zone = zone
        self.tmdb = tmdb
        self.image_url = image_url

    def _detail(self, mid):
        identity = _identity(mid)
        # v3.3.10 的 /media 响应有时省略 tmdb_info，且 collection_id 即使有合集也为空。
        # 原生 TMDB 的 belongs_to_collection=null 才能明确证明没有官方合集。
        if self.tmdb:
            try:
                raw = self.tmdb(mid)
            except Exception:
                raw = None
            if isinstance(raw, dict) and ("belongs_to_collection" in raw or raw.get("collection_id")):
                if _id(raw.get("id")) != mid:
                    raise RuntimeError("TMDB 电影详情与请求 ID 不符")
                return {"tmdb_info": raw, "collection_id": raw.get("collection_id")}
        row = self.api(f"/media/{identity['media_id']}", media_source=SOURCE, type_name="movie")
        if not isinstance(row, dict) or _movie(row)["id"] != mid:
            raise RuntimeError("MP 电影详情与请求 ID 不符")
        return row

    def detail(self, mid: int) -> dict:
        row = self._detail(mid)
        movie = _movie(row, self.image_url)
        cid, name = _collection(row)
        if not cid and "belongs_to_collection" not in (row.get("tmdb_info") or {}):
            raise RuntimeError("未能确认 TMDB 电影的合集归属")
        return {
            "id": mid,
            "title": movie["title"],
            "poster": movie["poster"],
            "collection_id": cid,
            "collection_name": name,
        }

    def members(self, cid: int) -> list[dict]:
        if not _id(cid):
            raise ValueError("TMDB 合集 ID 无效")
        result, seen = [], set()
        page, size = 1, 20
        while True:
            rows = self.api(f"/tmdb/collection/{cid}", page=page, count=size)
            if not isinstance(rows, list) or len(rows) > size or (not rows and page == 1):
                raise RuntimeError("MP 未返回有效的合集成员")
            for row in rows:
                movie = _movie(row, self.image_url)
                if movie["id"] in seen or _collection(row)[0] not in (0, cid):
                    raise RuntimeError("合集分页重复或成员归属冲突")
                seen.add(movie["id"])
                result.append(movie)
            if len(rows) < size:
                # MP 在上游失败时也可能返回空数组，整页结束需再次核实边界。
                if not rows:
                    check = self.api(f"/tmdb/collection/{cid}", page=1, count=len(result) + 1)
                    if not isinstance(check, list) or [_movie(r)["id"] for r in check] != [
                        m["id"] for m in result
                    ]:
                        raise RuntimeError("合集末页无法确认")
                return result
            page += 1

    def released(self, mid: int) -> bool:
        """TMDB 类型 4 为数字发行，5 为实体发行。按 MP 的本地日历日判断。"""
        row = self._detail(mid)
        today = datetime.now(self.zone).date().isoformat()
        dates = row.get("release_dates") or []
        if not dates:
            raw = (row.get("tmdb_info") or {}).get("release_dates") or {}
            dates = [r for area in raw.get("results", []) for r in area.get("release_dates", [])]
        if not dates and self.tmdb:
            # Some MP installations cache the unexpanded TMDB movie record.
            row = self.api(f"/media/{mid}", media_source=SOURCE, type_name="movie")
            if _movie(row)["id"] != mid:
                return False
            dates = row.get("release_dates") or []
        return any(
            _id(r.get("type")) in (4, 5) and "" < _day(r.get("date") or r.get("release_date")) <= today
            for r in dates
        )

    def subscribe(self, movie: dict) -> str:
        result = self.api(
            "/subscribe/",
            body={
                **_identity(movie["id"]),
                "type": MOVIE,
                "name": movie["title"],
                "year": _day(movie.get("date"))[:4] or None,
                "best_version": 0,
                "best_version_full": 0,
            },
        )
        if not isinstance(result, dict) or not _id(result.get("id")):
            raise RuntimeError("MP 未确认订阅 ID")
        return str(result["id"])

    def settings(self) -> dict:
        def setting(key):
            return self.api("/system/setting/" + key)["value"]

        result = {"rules": [], "download": "", "library": ""}
        try:
            template = setting("DefaultMovieSubscribeConfig") or {}
            groups = template.get("filter_groups") or setting("SubscribeFilterRuleGroups") or []
            if groups:
                rows = self.api("/rule/groups", include_usage="false")["rule_groups"]
                usable = {
                    r["name"]
                    for r in rows
                    if r.get("syntax_valid") is True
                    and r.get("media_type") in (None, "", MOVIE)
                    and not r.get("category")
                }
                if isinstance(groups, list) and set(groups).issubset(usable):
                    result["rules"] = groups
            result["download"], result["library"] = _targets(
                setting("Directories") or [], template.get("save_path")
            )
        except (RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            # 权限不够或配置不可读时保留可确认部分，空白项由调用者阻止自动模式。
            pass
        return result

    def status(self, movies: list[dict]) -> dict[int, dict]:
        if not movies:
            return {}
        try:
            return self._status(movies)
        except Exception:
            # SDK 的底层异常可能携带查询参数、路径或下载地址。
            raise RuntimeError("MP 订阅、下载或整理记录不完整，请稍后复查") from None

    def _status(self, movies):
        by_id = {m["id"]: m for m in movies}
        states = {
            mid: dict(
                subscribed=False,
                sid="",
                downloading=False,
                pending=False,
                other="",
                uncertain="",
                cancelled=False,
            )
            for mid in by_id
        }
        ids = list(by_id)
        for start in range(0, len(ids), 50):
            batch = ids[start : start + 50]
            body = [{**_identity(mid), "mtype": MOVIE} for mid in batch]
            rows = self.api("/media/status", body=body)
            if not isinstance(rows, list) or len(rows) != len(batch):
                raise RuntimeError("MP 媒体状态数量不一致")
            for mid, row in zip(batch, rows):
                if not isinstance(row["subscribed"], bool):
                    raise RuntimeError("MP 未返回订阅状态")
                states[mid]["subscribed"] = row["subscribed"]
                if row.get("item_id"):
                    states[mid]["other"] = row.get("server") or "MP 媒体库"

        queries = self.queries
        for mid, row in _records(queries.list_subscriptions, ids):
            states[mid].update(subscribed=True, sid=str(row.id))

        # V3 的订阅历史是“已完成”，不能把它当作用户手动取消的证据。
        # 删除由插件自己的订阅快照和事件识别。
        history = {mid for mid, _ in _records(queries.list_subscription_history, ids)}
        hashes = {}
        for mid, row in _records(queries.list_download_history, ids):
            history.add(mid)
            if row.download_hash:
                hashes.setdefault(row.download_hash.lower(), set()).add(mid)

        downloads = self.api("/download/")
        queue = self.api("/transfer/queue/page", page=1, count=1)
        if not isinstance(downloads, list) or not isinstance(queue["total"], int):
            raise RuntimeError("MP 在途任务不可用")
        for task in downloads:
            keys = hashes.get((task.get("hash") or "").lower(), set())
            _active(states, by_id, task, keys, "downloading")
        if queue["pending_total"]:
            for state in states.values():
                state["uncertain"] = "MP 有尚未载入队列的整理任务"
        if queue["total"]:
            # 精简分页接口没有类型和任务 hash。仅队列非空时获取完整作业。
            jobs = self.api("/transfer/queue")
            if not isinstance(jobs, list) or len(jobs) != queue["total"]:
                raise RuntimeError("MP 整理队列已变化")
            for job in jobs:
                keys = set()
                for task in job.get("tasks") or []:
                    keys.update(hashes.get((task.get("download_hash") or "").lower(), set()))
                _active(states, by_id, job, keys, "pending")

        now = datetime.now(self.zone)
        for mid, row in _records(queries.list_transfer_history, ids):
            history.add(mid)
            if row.status and row.date:
                try:
                    then = datetime.fromisoformat(row.date.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if then.tzinfo is None:
                    then = then.replace(tzinfo=self.zone)
                if timedelta(0) <= now - then <= timedelta(hours=48):
                    states[mid]["pending"] = True
        for mid in history:
            state = states[mid]
            if not any(state.values()):
                state["historical"] = True
                state["uncertain"] = "MP 有历史记录，未确认入库或在途状态"
        return states


def _records(query, ids):
    """单片复查走索引。大批量扫描按稳定 ID 顺序分页，避免逐片反复访问数据库。"""
    wanted = set(ids)
    filters = [_identity(mid) for mid in ids] if len(ids) <= 3 else [{}]
    for identity in filters:
        page, seen, count = 1, set(), None
        while True:
            result = query(
                filters={**identity, "media_types": [MOVIE]},
                page={"page": page, "count": 200, "sort": {"field": "id", "direction": "asc"}},
            )
            if count is None:
                count = result.total
            if result.total != count or result.page != page or (not result.items and len(seen) < count):
                raise RuntimeError("MP 只读查询缺页")
            for row in result.items:
                if row.id in seen:
                    raise RuntimeError("MP 只读查询重复分页")
                seen.add(row.id)
                if row.media_source == SOURCE and _id(row.media_id) in wanted:
                    yield int(row.media_id), row
            if len(seen) == count:
                break
            if len(seen) > count:
                raise RuntimeError("MP 只读查询数量异常")
            page += 1


def _words(value):
    return re.sub(r"[\W_]+", "", str(value or "")).casefold()


def _active(states, movies, job, keys, flag):
    """活动任务优先按来源与 ID 关联，只有真实在途 hash 才能把下载历史升级为在途。"""
    media = job.get("media") or {}
    if media.get("type") not in (None, "", MOVIE, "movie"):
        return
    mid = _id(media.get("media_id")) if media.get("media_source") == SOURCE else 0
    if mid and media.get("type"):
        if mid in states:
            states[mid][flag] = True
        for other in keys - {mid}:
            states[other]["uncertain"] = "任务和 MP 下载历史的电影身份不一致"
        return
    if keys:
        for key in keys:
            states[key][flag] = True
        return
    # 无绑定的种子只能作为人工核对线索，不能据片名声称正在下载某部电影。
    names = [_words(n) for n in (media.get("title"), job.get("name"), job.get("title")) if n]
    for key, movie in movies.items():
        titles = [_words(movie.get(k)) for k in ("title", "original") if movie.get(k)]
        if key == mid or not names or any(title in name for title in titles for name in names):
            states[key]["uncertain"] = "MP 在途任务缺少可确认的电影身份"


def _local(value):
    text = str(value or "").removeprefix("local:").strip()
    if (
        not text.startswith("/")
        or text.startswith("//")
        or "\\" in text
        or ".." in PurePosixPath(text).parts
        or "://" in text
        or "?" in text
    ):
        return ""
    return str(PurePosixPath(text))


def _targets(directories, save_path):
    """按 MP 目录优先级选择。远端存储不能拿容器路径估算容量。"""
    candidates = [
        row
        for row in directories
        if row.get("media_type") in ("", None, MOVIE) and row.get("download_path")
    ]
    candidates.sort(key=lambda row: row.get("priority") or 0)
    if save_path:
        path = _local(save_path)
        if path:
            candidates = [
                row
                for row in candidates
                if _local(row["download_path"])
                and PurePosixPath(path).is_relative_to(_local(row["download_path"]))
            ]
        else:
            candidates = [row for row in candidates if row.get("name") == save_path]
    else:
        # 排在首个无分类限制目录之前的分类目录仍可能命中。无法确定时保留所有候选。
        for index, row in enumerate(candidates):
            if not row.get("media_category") and not row.get("media_category_id"):
                candidates = candidates[: index + 1]
                break
        else:
            return "", ""
    if not candidates or any(r.get("storage") not in (None, "", "local") for r in candidates):
        return "", ""
    roots = {_local(r["download_path"]) for r in candidates}
    download = _local(save_path) or (roots.pop() if len(roots) == 1 else "")
    libraries = {
        _local(r.get("library_path")) if r.get("library_storage") in (None, "", "local") else ""
        for r in candidates
    }
    library = libraries.pop() if len(libraries) == 1 else ""
    return download, library

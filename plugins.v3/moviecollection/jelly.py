"""Jellyfin 12.4 inventory and opt-in, append-only collection management."""

import json
import re
import unicodedata
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def connect(name):
    from app.sdk.services import MediaServerHelper

    configs = {
        k: v.config
        for k, v in MediaServerHelper().get_configs().items()
        if v.type == "jellyfin" and getattr(v, "enabled", True)
    }
    if not name and len(configs) == 1:
        name = next(iter(configs))
    if name not in configs:
        raise ValueError("请指定 MP 已启用的 Jellyfin 服务器名称")
    return Client(configs[name])


def _id(item):
    value = item.get("Id") if isinstance(item, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise RuntimeError("Jellyfin 返回的条目标识无效")
    return value


def _tmdb(item):
    providers = item.get("ProviderIds") or {}
    for key, value in providers.items():
        if key.lower() == "tmdb" and value:
            return str(value)
    return ""


def _page(data, offset, expected=None):
    if not isinstance(data, dict) or not isinstance(data.get("Items"), list):
        raise RuntimeError("Jellyfin 未返回有效列表")
    rows, total = data["Items"], data.get("TotalRecordCount")
    if (
        type(total) is not int
        or data.get("StartIndex") != offset
        or (expected is not None and total != expected)
        or offset + len(rows) > total
        or (not rows and offset < total)
    ):
        raise RuntimeError("Jellyfin 分页不完整或条目数变化，请重新扫描")
    return rows, total


class Client:
    def __init__(self, cfg):
        host = (cfg.get("host") or "").strip().rstrip("/")
        if host and "://" not in host:
            host = "http://" + host
        url = urlsplit(host)
        token = (cfg.get("apikey") or "").strip()
        if (
            not url.hostname
            or url.username is not None
            or url.scheme not in ("http", "https")
            or url.query
            or url.fragment
            or not token
            or any(x in token for x in '"\r\n')
        ):
            raise ValueError("请检查 MP 的 Jellyfin 地址和密钥")
        self._host = host
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())
        self._headers = {"Authorization": 'MediaBrowser Token="' + token + '"'}
        self.server_id = _id(self._request("System/Info/Public"))

    def _request(self, route, *, post=False, **params):
        url = self._host + "/" + route + ("?" + urlencode(params) if params else "")
        try:
            req = Request(url, headers=self._headers, method="POST" if post else "GET")
            with self._opener.open(req, timeout=25) as response:
                if post and response.status == 204:
                    return None
                if response.status != 200:
                    raise RuntimeError("Jellyfin 响应状态异常")
                return json.load(response)
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise PermissionError("Jellyfin 权限不足，请检查媒体库和合集管理权限") from None
            raise RuntimeError(f"Jellyfin 请求失败 HTTP {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Jellyfin 请求失败（{type(exc).__name__}）") from None

    def libraries(self):
        rows, total = _page(self._request("Library/MediaFolders"), 0)
        if len(rows) != total or len({_id(r) for r in rows}) != total:
            raise RuntimeError("Jellyfin 媒体库列表不完整")
        result = {_id(r): r["Name"] for r in rows if r.get("CollectionType") == "movies"}
        if not result:
            raise RuntimeError("Jellyfin 没有可访问的电影库")
        return result

    def _items(self, kind, **params):
        offset, total = 0, None
        seen = set()
        while total is None or offset < total:
            data = self._request(
                "Items",
                IncludeItemTypes=kind,
                CollapseBoxSetItems="false",
                EnableImages="false",
                EnableUserData="false",
                SortBy="SortName",
                EnableTotalRecordCount="true",
                StartIndex=offset,
                Limit=200,
                **params,
            )
            rows, total = _page(data, offset, total)
            for item in rows:
                key = _id(item)
                if key in seen or item.get("Type") != kind:
                    raise RuntimeError("Jellyfin 分页出现重复或类型异常，请重新扫描")
                seen.add(key)
                yield item
            offset += len(rows)

    def movies(self, library_ids, movie_id=None):
        libraries = self.libraries()
        if not library_ids or not set(library_ids).issubset(libraries):
            raise ValueError("请重新选择有效的 Jellyfin 电影库")
        result = {}
        for library_id in dict.fromkeys(library_ids):
            # 12.4 only exposes HasTmdbId, not an exact provider ID filter.
            extra = {"HasTmdbId": "true"} if movie_id is not None else {}
            for item in self._items(
                "Movie",
                ParentId=library_id,
                Recursive="true",
                Fields="Path,ProviderIds,MediaSourceCount",
                **extra,
            ):
                if movie_id is not None and _tmdb(item) != str(movie_id):
                    continue
                result.setdefault(
                    item["Id"], dict(item, LibraryId=library_id, LibraryName=libraries[library_id])
                )
        return list(result.values())

    def collections(self):
        return list(self._items("BoxSet", Recursive="true", Fields="ProviderIds,Settings"))

    def members(self, box_id):
        # API-key requests have no user. In 12.4 the non-recursive path only
        # sees physical children. The recursive query follows BoxSet links.
        return list(self._items("Movie", ParentId=box_id, Recursive="true", Fields="ProviderIds"))

    def create(self, name, ids):
        result = self._request("Collections", post=True, name=name, ids=",".join(ids))
        return _id(result)

    def append(self, box_id, ids):
        self._request(f"Collections/{box_id}/Items", post=True, ids=",".join(ids))


def _name(value):
    # Jellyfin uses a filesystem-safe folder name for a new BoxSet.
    return re.sub(r'[\s<>:"/\\|?*._-]+', "", unicodedata.normalize("NFKC", value).casefold())


def _local(item):
    path = item.get("Path") or ""
    return (
        bool(path)
        and "://" not in path
        and item.get("LocationType") != "Remote"
        and not path.lower().endswith(".strm")
    )


def _description(item):
    path = item.get("Path") or ""
    label = path.replace("\\", "/").rsplit("/", 1)[-1] if "://" not in path else ""
    return " · ".join(filter(None, (item.get("LibraryName"), label, item["Id"])))


def _plan(series, members, seen, choices, result):
    """Plan at most one new Jellyfin entry per owned TMDB movie."""
    present = {m["Id"]: _tmdb(m) for m in members}
    by_movie = {mid: key for key, mid in present.items() if mid}
    selected, used, issues = {}, {}, []
    for movie in series["movies"]:
        if not movie.get("owned"):
            continue
        mid, title = str(movie["id"]), movie["title"]
        items = {
            _id(i): i
            for i in movie.get("items", [])
            if i.get("Id")
            and i.get("Type", "Movie") == "Movie"
            and not i.get("IsMissing")
            and not i.get("IsPlaceHolder")
            and i.get("LocationType") != "Virtual"
        }
        if mid in by_movie:
            seen[mid] = by_movie[mid]
            continue
        if not items or any(
            (_tmdb(i) and _tmdb(i) != mid) or (present.get(k) and present[k] != mid)
            for k, i in items.items()
        ):
            issues.append(f"《{title}》条目缺失或身份冲突")
            continue
        existing = next((key for key in items if key in present), None)
        if existing:
            seen[mid] = existing
            continue
        if mid in selected:
            continue
        local = [key for key, item in items.items() if _local(item)]
        chosen = choices.get(mid)
        if not chosen and mid not in seen:
            if len(items) == 1:
                chosen = next(iter(items))
            elif len(local) == 1:
                chosen = local[0]
        if not chosen or chosen not in items:
            result["versions"][mid] = {k: _description(i) for k, i in items.items()}
            issues.append(f"《{title}》" + ("曾被移除，请确认恢复" if mid in seen else "请选择版本"))
            continue
        if chosen in used:
            raise ValueError("同一 Jellyfin 条目关联了多部电影，暂停同步")
        selected[mid] = chosen
        used[chosen] = mid
        result["add"].append(title)
    return selected, "；".join(issues)


def _finish(state, save, box, items):
    state.update(box_id=box, seen={**state.get("seen", {}), **items})
    state.pop("pending", None)
    save(state)


def sync(client, series, state, save, *, apply=False, bind="", choices=None):
    """Preview or apply one series, serialized by the caller per server and series."""
    cid, name = str(series["id"]), series["name"].strip()
    result = dict(message="", add=[], options={}, versions={}, box_id="", blocked=False, create=False)

    def stop(message):
        result.update(message=message, blocked=True)
        return result

    if not _name(name):
        return stop("系列名称无效，请核对")
    boxes = {_id(b): b for b in client.collections()}
    pending = state.get("pending")
    current = state.get("box_id", "")
    options = result["options"]
    for key, box in boxes.items():
        if (
            _tmdb(box) == cid
            or _name(box["Name"]) == _name(name)
            or key == current
            or (pending and pending.get("box_id") == key)
        ):
            options[key] = box["Name"]
    box_id = bind or current
    if pending:
        # Never claim ownership of a name match after a lost creation response.
        if pending.get("box_id"):
            if bind and bind != pending["box_id"]:
                return stop("上次写入尚待核对，暂不能改绑")
            box_id = pending["box_id"]
        elif not bind:
            return stop("创建结果待核对，请在 Jellyfin 确认后手动绑定，暂停重试")
    result["box_id"] = box_id
    if not box_id and options:
        return stop("已有同名或相同 TMDB ID 的合集，请核对并选定绑定对象")
    if box_id:
        if box_id not in options:
            return stop("合集映射失效或所选合集不匹配，请核对绑定")
        box = boxes[box_id]
        if box.get("LockData", box.get("IsLocked")) is not False:
            return stop("合集已锁定或锁定状态未知，暂停写入")
        if _tmdb(box) and _tmdb(box) != cid:
            return stop("合集 TMDB ID 冲突，请核对绑定")
        members = client.members(box_id)
        if pending:
            if not set(pending["items"].values()).issubset({_id(i) for i in members}):
                return stop("上次写入的成员尚未全部确认，暂停重试")
            if apply:
                _finish(state, save, box_id, pending["items"])
            result["message"] = "已核对上次写入" if apply else "成员已核对，请确认绑定并恢复同步"
            return result
    else:
        members = []

    seen = dict(state.get("seen", {})) if box_id == current else {}
    selected, issues = _plan(series, members, seen, choices or {}, result)
    suffix = ("；" + issues) if issues else ""
    if not box_id and len(selected) < 2:
        return stop("至少两部已入库电影确认版本后才能创建合集" + suffix)
    result["create"] = not box_id
    if not apply:
        action = f"将创建《{name}》" if not box_id else f"《{options[box_id]}》"
        result["message"] = f"{action}，拟添加 {len(selected)} 部" + suffix
        return result

    state.update(box_id=box_id, seen=seen)
    if not selected:
        save(state)
        result["message"] = "已绑定，无需追加" + suffix
        return result

    # Persist the intent before POST. A crash or uncertain result must never replay it.
    pending = {"box_id": box_id, "items": selected}
    state["pending"] = pending
    save(state)
    ids = list(selected.values())
    try:
        if box_id:
            client.append(box_id, ids)
        else:
            box_id = client.create(name, ids)
            if not box_id or box_id in boxes:
                return stop("创建返回异常，请人工核对合集，暂停重试")
    except PermissionError:
        state.pop("pending")
        save(state)
        return stop("Jellyfin 缺少合集管理权限，未写入")
    except (OSError, RuntimeError):
        if not box_id:
            # The server may have created a collection without returning its ID.
            try:
                for box in client.collections():
                    if _tmdb(box) == cid or _name(box["Name"]) == _name(name):
                        options[_id(box)] = box["Name"]
            except (OSError, RuntimeError):
                pass
            return stop("创建结果待核对，请确认后手动绑定，暂停重试")

    if not pending["box_id"]:
        pending["box_id"] = result["box_id"] = box_id
        save(state)
    try:
        actual = {_id(item) for item in client.members(box_id)}
    except (OSError, RuntimeError):
        return stop("写入后回读失败，暂停重试")
    if not set(ids).issubset(actual):
        return stop("写入后未读到全部成员，暂停重试")
    _finish(state, save, box_id, selected)
    result["message"] = f"已{'创建合集并添加' if result['create'] else '追加'} {len(ids)} 部" + suffix
    return result

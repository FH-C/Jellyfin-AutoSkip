"""按 MP 已配置的服务器和 TMDB 源查询。不接收请求方传入的地址或凭据。"""

import json
import re
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def safe_id(value):
    return bool(isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{32}", value))


class Provider:
    def __init__(self, server):
        from app.sdk.plugin import PluginChain
        from app.sdk.services import MediaServerHelper

        configs = {k: v.config for k, v in MediaServerHelper().get_configs().items() if v.type == "jellyfin"}
        if not server and len(configs) == 1:
            server = next(iter(configs))
        config = configs.get(server) or {}
        host = (config.get("host") or "").strip().rstrip("/")
        if host and "://" not in host:
            host = "http://" + host
        u = urlsplit(host)
        if (
            not u.hostname
            or u.username is not None
            or u.scheme not in ("http", "https")
            or u.query
            or u.fragment
            or not config.get("apikey")
        ):
            raise ValueError("请指定 MP 已配置的 Jellyfin 服务")
        self.base = host
        self.headers = {"Authorization": 'MediaBrowser Token="' + config["apikey"] + '"'}
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.chain = PluginChain()
        self.season = lru_cache(maxsize=64)(self._season)
        self.series = lru_cache(maxsize=256)(self._series)
        self.tv = lru_cache(maxsize=128)(self._tv)

    def _get(self, route, **params):
        request = Request(self.base + "/" + route + "?" + urlencode(params), headers=self.headers)
        with self.opener.open(request, timeout=20) as response:
            return json.load(response)

    def inventory(self):
        start = 0
        seen = set()
        while True:
            data = self._get(
                "Items",
                Recursive="true",
                IncludeItemTypes="Episode",
                EnableImages="true",
                EnableImageTypes="Primary",
                EnableUserData="false",
                Fields="Path,ProviderIds,MediaSources",
                StartIndex=start,
                Limit=200,
            )
            items = data["Items"]
            for item in items:
                if item["Id"] not in seen:
                    seen.add(item["Id"])
                    yield item
            start += len(items)
            if start >= data["TotalRecordCount"]:
                break
            if not items:
                raise ValueError("Jellyfin 分页中断")

    def changed(self, since):
        """只向 Jellyfin 查询上次检查后新增、重新入库或更新的影视条目。"""
        stamp = datetime.fromtimestamp(since, timezone.utc).isoformat()
        start, seen = 0, set()
        while True:
            data = self._get(
                "Items",
                Recursive="true",
                IncludeItemTypes="Episode,Movie",
                Fields="Path",
                MinDateLastSaved=stamp,
                EnableImages="false",
                EnableUserData="false",
                SortBy="SortName",
                SortOrder="Ascending",
                StartIndex=start,
                Limit=200,
            )
            items = data["Items"]
            for row in items:
                if safe_id(row.get("Id")) and row["Id"] not in seen:
                    seen.add(row["Id"])
                    yield row
            start += len(items)
            if start >= data["TotalRecordCount"]:
                break
            if not items:
                raise ValueError("Jellyfin 增量分页中断")

    @staticmethod
    def embedded(path):
        """仅探测当前本地媒体的容器标题，禁止网络协议，不解码画面。"""
        try:
            proc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-show_entries",
                    "format_tags=title",
                    "-of",
                    "json",
                    "-i",
                    str(path),
                ],
                stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            if proc.returncode or len(proc.stdout) > 65536:
                return ""
            tags = json.loads(proc.stdout).get("format", {}).get("tags", {})
            return next(
                (
                    v
                    for k, v in tags.items()
                    if k.lower() == "title" and isinstance(v, str) and len(v) <= 1024
                ),
                "",
            )
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return ""

    def _tv(self, tmdb):
        from app.schemas.types import MediaType

        return self.chain.tmdb_info(tmdbid=int(tmdb), mtype=MediaType.TV) or {}

    def item(self, key):
        if not safe_id(key):
            raise ValueError("无效媒体编号")
        # 服务端 API 密钥不绑定用户。单个 /Items/{id} 在此场景会要求 UserId。
        rows = self._get(
            "Items",
            Ids=key,
            Recursive="true",
            EnableUserData="false",
            Fields="Path,ProviderIds,Settings,MediaSources,Overview",
            EnableImages="true",
            EnableImageTypes="Primary",
        )["Items"]
        if len(rows) != 1 or "LockData" not in rows[0]:
            raise ValueError("条目不可用或无法确认锁定状态")
        item = rows[0]
        if item.get("Id") != key:
            raise ValueError("媒体编号不一致")
        return item

    def _series(self, key):
        item = self.item(key)
        if item.get("Type") == "Series":
            return (item.get("ProviderIds") or {}).get("Tmdb")
        return None

    def _season(self, series, season):
        if not str(series).isdigit() or int(series) <= 0:
            return {}
        rows = self.chain.run_module("tmdb_episodes", tmdbid=int(series), season=season) or []
        results = {}
        for row in rows:
            data = row if isinstance(row, dict) else row.model_dump()
            if data.get("season_number") == season:
                number = data.get("episode_number")
                results[number] = data if number not in results else {}
        return results

    def movie(self, tmdb):
        from app.schemas.types import MediaType

        return self.chain.tmdb_info(tmdbid=int(tmdb), mtype=MediaType.MOVIE) or {}

    def official(self, still):
        from app.sdk.config import settings

        if not re.fullmatch(r"/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)", still, re.I):
            raise ValueError("无效剧照")
        url = settings.TMDB_IMAGE_URL(still, "original")
        with self.opener.open(Request(url), timeout=15) as response:
            return response.read(16 * 1024 * 1024 + 1)

    def primary(self, key):
        if not safe_id(key):
            raise ValueError("无效媒体编号")
        req = Request(self.base + "/Items/" + key + "/Images/Primary", headers=self.headers)
        with self.opener.open(req, timeout=15) as response:
            return response.read(16 * 1024 * 1024 + 1)

    def refresh(self, key, title, *, images=True):
        if not safe_id(key):
            raise ValueError("无效媒体编号")
        query = urlencode(
            dict(
                MetadataRefreshMode="Default" if title else "None",
                ImageRefreshMode="Default" if images else "None",
                Recursive="false",
                ReplaceAllImages="false",
                ReplaceAllMetadata="false",
            )
        )
        request = Request(
            self.base + "/Items/" + key + "/Refresh?" + query, headers=self.headers, method="POST"
        )
        with self.opener.open(request, timeout=15):
            pass

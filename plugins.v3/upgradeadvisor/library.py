"""Read Jellyfin's existing index without requesting a rescan or starting playback."""
import json
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def connect(name):
    from app.sdk.services import MediaServerHelper
    configs = {k: v.config for k, v in MediaServerHelper().get_configs().items() if v.type == "jellyfin"}
    if not name and len(configs) == 1:
        name = next(iter(configs))
    if name not in configs:
        raise ValueError("请在插件设置中指定已启用的 Jellyfin 服务器名称")
    cfg = configs[name]
    host = (cfg.get("host") or "").strip().rstrip("/")
    if host and "://" not in host:
        host = "http://" + host
    url = urlsplit(host)
    if not url.hostname or url.username or url.scheme not in ("http", "https") or url.query or url.fragment or not cfg.get("apikey"):
        raise ValueError("请检查 MP 的 Jellyfin 地址和密钥")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    def fetch(route, **params):
        request = Request(host+"/"+route+"?"+urlencode(params),
                          headers={"Authorization": 'MediaBrowser Token="'+cfg["apikey"]+'"'})
        with opener.open(request, timeout=25) as response:
            return json.load(response)
    return fetch


def inventory(fetch, stopped, progress):
    offset = 0
    seen = set()
    while not stopped():
        data = fetch("Items", Recursive="true", IncludeItemTypes="Movie,Episode",
                     Fields="Path,MediaStreams,ProviderIds", SortBy="SortName",
                     StartIndex=offset, Limit=100)
        items = data["Items"]
        if not items and offset < data["TotalRecordCount"]:
            raise RuntimeError("empty page")
        for item in items:
            if item["Id"] not in seen:
                seen.add(item["Id"])
                yield item
        offset += len(items)
        progress(f"读取 Jellyfin 条目 {offset} / {data['TotalRecordCount']}")
        if offset >= data["TotalRecordCount"]:
            break

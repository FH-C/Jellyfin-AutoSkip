"""Submit Jellyfin's built-in segment scan once per completed EDL batch."""
import json
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward the server API key to a redirect target.


def servers():
    from app.sdk.services import MediaServerHelper
    return {name: entry.config for name, entry in MediaServerHelper().get_configs().items()
            if entry.type == "jellyfin"}


def submit(name, configs, opener=None):
    if not name and len(configs) == 1:
        name = next(iter(configs))
    if not name or name not in configs:
        return False, "请在 MP 启用 Jellyfin 并指定唯一的媒体服务器名称"
    config = configs[name]
    host = (config.get("host") or "").strip().rstrip("/")
    key = config.get("apikey")
    if host and "://" not in host:
        host = "http://" + host
    url = urlsplit(host)
    if not key or url.scheme not in ("http", "https") or not url.hostname or url.username or url.query or url.fragment:
        return False, "请检查 MP 中的 Jellyfin 地址和 API 密钥"
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())

    def request(route, method):
        req = Request(host + route, method=method, headers={"X-Emby-Token": key})
        return opener.open(req, timeout=10)

    with request("/ScheduledTasks", "GET") as response:
        tasks = json.load(response)
    task = next((t for t in tasks if t.get("Key") == "TaskExtractMediaSegments"), None)
    if not task:
        return False, "找不到 Jellyfin 媒体分段扫描任务"
    if task.get("State") != "Idle":
        return False, "Jellyfin 媒体分段扫描已在运行"
    task_id = UUID(task["Id"]).hex
    with request("/ScheduledTasks/Running/" + task_id, "POST"):
        return True, f"已请求 {name} 执行媒体分段扫描"


def sync(cfg, pending):
    if cfg["preview"] or not cfg["sync"] or not pending.exists():
        return ""
    try:
        ok, message = submit(cfg["server"].strip(), servers())
        if ok:
            pending.unlink(missing_ok=True)
            return message
    except HTTPError as exc:
        message = f"Jellyfin 请求失败 HTTP {exc.code}"
    except Exception as exc:
        message = f"Jellyfin 请求失败 {type(exc).__name__}"
    return message + "，下次正式扫描重试"

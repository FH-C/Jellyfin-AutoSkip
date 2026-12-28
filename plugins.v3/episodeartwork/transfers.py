"""只读取 MP 整理成功的本地目标文件，目录与下载源均不展开。"""

from collections.abc import Mapping
from pathlib import PurePosixPath

from .sidecar import _VIDEO


def _field(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)


def _list(value):
    return value if isinstance(value, (list, tuple)) else (value,)


def _local(item):
    storage = _field(item, "storage", "local")
    return getattr(storage, "value", storage) == "local"


def _video(item):
    if not _local(item) or _field(item, "type") not in (None, "file"):
        return None
    path = item if isinstance(item, str) else _field(item, "path")
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return None
    if "\0" in path or path.endswith("/") or "\\" in path:
        return None
    video = PurePosixPath(path)
    suffix = video.suffix.lower()
    if ".." in video.parts or suffix not in _VIDEO or suffix == ".strm":
        return None
    return str(video)


def destinations(event) -> list[str]:
    """优先读取 v3 类型快照，兼容旧事件和直接提供的载荷。"""
    payload = _field(event, "event_data", event)
    snapshot = _field(event, "snapshot")
    if callable(snapshot):
        view = snapshot()
        if _field(view, "valid") and _field(view, "payload") is not None:
            payload = _field(view, "payload")

    info = _field(payload, "transferinfo", payload)
    if _field(info, "success", True) is not True or _field(info, "overwrite_skipped"):
        return []
    target = _field(info, "target_item")
    # file_list_new 中的裸路径没有存储标识，继承整理目标的存储，不能把网盘路径当成本地文件。
    if not _local(target) or not _local(_field(info, "target_diritem")):
        return []
    excluded = {
        _video(_field(payload, "fileitem")),
        _video(_field(info, "fileitem")),
        *map(_video, _list(_field(info, "file_list"))),
        *map(_video, _list(_field(info, "fail_list"))),
    }
    result = {}
    for item in (*_list(_field(info, "file_list_new")), target):
        path = _video(item)
        if path and path not in excluded:
            result[path] = None
    return list(result)


def history_destinations(row) -> list[str]:
    """整理历史中的 files 是源清单，只有 dest_fileitem 和 dest 表示入库目标。"""
    if _field(row, "status") is not True or _field(row, "dest_storage") not in (None, "local"):
        return []
    target = _field(row, "dest_fileitem")
    if not _local(target) or _field(target, "type") not in (None, "file"):
        return []
    dest = _field(row, "dest")
    path = _video(target) if _field(target, "path") else _video(dest)
    if not path or (dest and path != _video(dest)) or path == _video(_field(row, "src")):
        return []
    return [path]

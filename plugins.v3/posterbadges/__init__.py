from collections import Counter
from pathlib import Path
from threading import Lock

from app.sdk import scheduler
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.schemas.types import EventType

from .badges import process, scan

FIELDS = {
    "enabled": ("启用插件", False),
    "roots": ("本地电影、电视剧根目录，每行一个绝对路径", ""),
    "preview": ("仅预览，不改动原海报", True),
    "auto": ("整理后自动处理（仅正式模式）", False),
    "once": ("保存后立即运行一次", False),
    "restore": ("恢复原图一次（需关闭仅预览并勾选立即运行）", False),
}


class PosterBadges(_PluginBase):
    plugin_name = "影院海报角标"
    plugin_desc = "按实际媒体流标注画质、音轨和中文字幕，支持预览、备份与恢复。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.1"
    plugin_author = "FH-C"
    author_url = "https://github.com/FH-C"
    plugin_config_prefix = "posterbadges_"
    plugin_order = 51
    auth_level = 1
    _config = {}
    _lock = Lock()

    def init_plugin(self, config=None):
        cfg = {**self.get_form()[1], **(config or {})}
        once, restore = cfg["once"], cfg["restore"]
        cfg["once"] = cfg["restore"] = False
        self._config = cfg
        if once or restore:
            self.update_config(cfg)
        if cfg["enabled"] and once:
            self._queue(restore, 3)

    def _queue(self, restore, delay):
        scheduler.add_plugin_once_job(self.__class__.__name__, "poster_once",
                                      self.restore if restore else self.run, "影院海报角标", delay_seconds=delay)

    @eventmanager.register(EventType.TransferComplete)
    def transferred(self, event):
        if self.get_state() and self._config["auto"] and not self._config["preview"]:
            self._queue(False, 90)

    def restore(self):
        self.run(True)

    def run(self, restore=False):
        cfg = self._config
        if not self.get_state() or not self._lock.acquire(False):
            return
        try:
            mode = "preview" if cfg["preview"] else ("restore" if restore else "apply")
            cache = self.get_data_path() / "art-v1"
            cache.mkdir(parents=True, exist_ok=True)
            counts, cards, errors = Counter(), [], []
            atmos_cards = []
            atmos_count = 0
            for line in cfg["roots"].splitlines():
                root = Path(line.strip())
                if not root.is_absolute() or not root.is_dir() or root == Path("/"):
                    counts["无效目录"] += 1
                    continue
                samples = 0
                for poster, video in scan(root):
                    if cfg is not self._config:
                        return
                    try:
                        sample = True if samples < 3 and len(cards)<9 else ("atmos" if len(atmos_cards)<2 else False)
                        status, tags, thumb = process(poster, video, cache, mode, sample)
                        if "DOLBY ATMOS" in tags:
                            atmos_count += 1
                        counts[status] += 1
                        if thumb:
                            target = atmos_cards if "DOLBY ATMOS" in tags and len(atmos_cards)<2 else cards
                            if target is cards:
                                samples += 1
                            target.append((thumb, f"{poster.parent.name} · {poster.name} · {' / '.join(tags)} · 取样 {video.name}"))
                    except Exception as exc:
                        counts["失败"] += 1
                        message = f"{poster} · {type(exc).__name__}"
                        logger.warning("[影院海报角标] "+message)
                        errors.append(message)
            summary = "，".join(f"{k} {v}" for k,v in counts.items()) or "未找到本地海报和匹配视频"
            if mode != "restore":
                summary += f" · 含杜比全景声的海报样本 {atmos_count}"
            cards = (atmos_cards + cards)[:9]
            self.save_data("report", dict(summary=summary, cards=cards, errors=errors[:8]))
            logger.info("[影院海报角标] "+summary)
        finally:
            self._lock.release()

    def get_page(self):
        report = self.get_data("report") or {}
        summary = ("处理中 · " if self._lock.locked() else "") + report.get("summary", "暂无预览")
        page = [dict(component="VAlert", props=dict(text=summary, variant="tonal"))]
        columns = []
        for src, caption in report.get("cards", []):
            columns.append(dict(component="VCol", props=dict(cols=6, md=4), content=[
                dict(component="VImg", props={"src":src, "aspect-ratio":2/3}),
                dict(component="VCardText", text=caption)]))
        page.append(dict(component="VRow", content=columns))
        page.extend(dict(component="VAlert", props=dict(text=e, type="warning")) for e in report.get("errors", []))
        return page

    def get_form(self):
        fields = [dict(component="VTextarea" if key=="roots" else "VSwitch",
                       props=dict(model=key,label=label)) for key,(label,_) in FIELDS.items()]
        return [dict(component="VForm", content=fields)], {k:v for k,(_,v) in FIELDS.items()}

    def get_state(self):
        return bool(self._config.get("enabled"))

    def stop_service(self):
        self._config = {}

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

    def get_service(self):
        return []

from collections import Counter, deque
from pathlib import Path
from threading import Lock

from apscheduler.triggers.cron import CronTrigger
from app.schemas.types import EventType
from app.sdk import scheduler
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .engine import analyze, groups

FIELDS = {
    "enabled": ("启用插件", False),
    "roots": ("媒体根目录，每行一个绝对路径", ""),
    "preview": ("仅预览，不写入 EDL", True),
    "audio": ("对 SxxExx 剧集分析重复音频", True),
    "strm": ("读取 STRM 网络媒体", False),
    "hosts": ("允许的 STRM 主机名，英文逗号分隔", ""),
    "auto": ("整理完成后扫描", True),
    "cron": ("定时扫描 Cron，留空关闭", "0 3 * * *"),
    "once": ("保存后立即扫描一次", False),
}


class JellyfinAutoSkip(_PluginBase):
    plugin_name = "Jellyfin 智能跳片"
    plugin_desc = "从章节和同季重复音频生成片头片尾 EDL，支持本地视频与 STRM。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.0"
    plugin_author = "FH-C"
    author_url = "https://github.com/FH-C"
    plugin_config_prefix = "jellyfinautoskip_"
    plugin_order = 50
    auth_level = 1
    _config = {}
    _lock = Lock()

    def init_plugin(self, config=None):
        self._config = {**self.get_form()[1], **(config or {})}
        if self._config["once"]:
            self._config["once"] = False
            self.update_config(self._config)
            if self.get_state():
                self._queue(3)

    def get_state(self):
        return bool(self._config.get("enabled"))

    def stop_service(self):
        self._config = {}

    def _queue(self, delay):
        scheduler.add_plugin_once_job(self.__class__.__name__, "scan_once", self.scan,
                                      "智能跳片扫描", delay_seconds=delay)

    @eventmanager.register(EventType.TransferComplete)
    def transferred(self, event):
        if self.get_state() and self._config["auto"]:
            self._queue(45)

    def get_service(self):
        if not self.get_state() or not self._config["cron"]:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._config["cron"])
        except ValueError:
            logger.error("智能跳片 Cron 格式错误")
            return []
        return [dict(id="JellyfinAutoSkip.Scan", name="智能跳片扫描",
                     trigger=trigger, func=self.scan, kwargs={})]

    def scan(self):
        if not self.get_state() or not self._lock.acquire(False):
            return
        try:
            cfg = self._config
            cache = self.get_data_path() / "cache-v1"
            cache.mkdir(parents=True, exist_ok=True)
            counts, recent = Counter(), deque(maxlen=80)
            for line in cfg["roots"].splitlines():
                root = Path(line.strip())
                if not root.is_absolute() or not root.is_dir():
                    counts["目录无效"] += 1
                    continue
                for group in groups(root, cfg["strm"]):
                    if cfg is not self._config:
                        return
                    for path, state, marks in analyze(group, cfg, cache, lambda: cfg is not self._config):
                        counts[state] += 1
                        times = " ".join(f"{'片头' if k=='0' else '片尾'} {a:.2f}–{b:.2f}s"
                                         for k, (a, b) in marks.items())
                        recent.append(f"{path.name} · {state} {times}")
            summary = "，".join(f"{k} {v}" for k, v in counts.items()) or "未发现媒体，请检查目录"
            self.save_data("report", [summary, *reversed(recent)])
            logger.info("智能跳片扫描完成 "+summary)
        finally:
            self._lock.release()

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

    def get_form(self):
        fields = [dict(component="VSwitch" if isinstance(default, bool) else
                       ("VTextarea" if key == "roots" else "VTextField"),
                       props=dict(model=key, label=label))
                  for key, (label, default) in FIELDS.items()]
        return [dict(component="VForm", content=fields)], {k: v for k, (_, v) in FIELDS.items()}

    def get_page(self):
        lines = self.get_data("report") or ["暂无扫描记录"]
        return [dict(component="VAlert", props=dict(text=line, variant="tonal"))
                for line in (["扫描中"] if self._lock.locked() else []) + lines]

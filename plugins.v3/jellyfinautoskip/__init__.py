from collections import Counter, deque
from pathlib import Path
from threading import Lock
from time import monotonic

from apscheduler.triggers.cron import CronTrigger
from app.schemas.types import EventType
from app.sdk import scheduler
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .jellyfin import sync
from .engine import analyze, failure, groups

FIELDS = {
    "enabled": ("启用插件", False),
    "roots": ("媒体根目录，每行一个绝对路径", ""),
    "preview": ("仅预览，不写入 EDL", True),
    "sync": ("写入 EDL 后自动触发 Jellyfin 媒体分段扫描", True),
    "server": ("MP 媒体服务器名称，仅一个 Jellyfin 时可留空", ""),
    "audio": ("分析同季重复音频（支持 S01E01、第09集、第九话）", True),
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
    plugin_version = "0.1.5"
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
        cfg = self._config
        if not cfg.get("enabled"):
            return
        if not self._lock.acquire(False):
            logger.info("[智能跳片] 已有扫描正在运行，跳过本次触发")
            return
        started = monotonic()
        completed = 0
        counts, recent = Counter(), deque(maxlen=80)

        def progress(message):
            logger.info(f"[智能跳片] {message}")

        def stopped():
            return cfg is not self._config

        try:
            mode = "仅预览" if cfg["preview"] else "写入 EDL"
            progress(f"开始扫描 · {mode} · 音频匹配={cfg['audio']} · STRM={cfg['strm']}")
            cache = self.get_data_path() / "cache-v1"
            cache.mkdir(parents=True, exist_ok=True)
            pending = cache / "pending-segment-scan"
            for line in cfg["roots"].splitlines():
                if not line.strip():
                    continue
                root = Path(line.strip())
                if not root.is_absolute() or not root.is_dir():
                    logger.warning(f"[智能跳片] 目录无效或不可访问 · {root}")
                    counts["目录无效"] += 1
                    continue
                progress(f"遍历目录 · {root}")
                for group in groups(root, cfg["strm"]):
                    if stopped():
                        return
                    progress(f"处理 {group[0][0].parent} · 本组 {len(group)} 个文件 · 累计完成 {completed}")
                    for path, state, marks in analyze(group, cfg, cache, stopped, progress):
                        completed += 1
                        counts[state] += 1
                        if state == "已写入" and counts[state] == 1 and cfg["sync"]:
                            pending.touch()
                        times = " ".join(f"{'片头' if k=='0' else '片尾'} {a:.2f}–{b:.2f}s"
                                         for k, (a, b) in marks.items())
                        detail = f"{path.name} · {state} {times}".rstrip()
                        recent.append(detail)
                        if "失败" in state or "无法" in state:
                            logger.warning(f"[智能跳片] {detail}")
                        elif state == "未变化":
                            logger.debug(f"[智能跳片] {detail}")
                        else:
                            progress(detail)
            if stopped():
                return
            summary = "，".join(f"{k} {v}" for k, v in counts.items()) or "未发现媒体，请检查目录"
            result = sync(cfg, pending)
            if result:
                summary += " · " + result
                if pending.exists():
                    logger.warning("[智能跳片] " + result)
            self.save_data("report", [summary, *reversed(recent)])
            progress(f"扫描完成 · 共 {completed} 个文件 · 耗时 {monotonic()-started:.1f} 秒 · {summary}")
        except Exception as exc:
            logger.error(f"[智能跳片] 扫描异常中断 · 已完成 {completed} 个文件 · {failure(exc)}")
            raise
        finally:
            self._lock.release()
            if stopped():
                progress(f"插件已停用或配置已变更，扫描停止 · 已完成 {completed} 个文件")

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

"""MoviePilot v3 · 剧集补全。手动补图和入库后的中文标题纠正分别控制。"""

from threading import Lock
from time import time
from typing import Literal

from app.schemas.types import EventType
from app.sdk import scheduler
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.security import verify_token
from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import automatic, repair, transfers, ui
from .provider import Provider


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern="^[0-9a-f]{32}$")
    picture: Literal["auto", "frame", "none", "copy"] = "auto"
    titles: bool = True
    confirmed_prelude: bool = False
    movie_tmdb: str = Field(default="", pattern="^([1-9][0-9]{0,9})?$")
    correct_movie_id: bool = False
    digest: str = Field(default="", pattern="^([0-9a-f]{64})?$")


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    preview: bool = True
    targets: list[Target] = Field(min_length=1, max_length=16)
    append: bool = False


def admin(user=Depends(verify_token)):
    if getattr(user, "super_user", False) is not True or getattr(user, "agent_authorization_id", None):
        raise HTTPException(status_code=403, detail="仅限 MoviePilot 管理员")


class EpisodeArtwork(_PluginBase):
    plugin_name = "剧集补全"
    plugin_desc = "手动补剧照，入库后自动核对国产电影与剧集的中文标题，识别综艺分段，每日增量补漏。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.2.0"
    plugin_author = "FH-C"
    author_url = "https://github.com/FH-C"
    plugin_config_prefix = "episodeartwork_"
    plugin_order = 55
    auth_level = 1
    _lock = Lock()
    _config = {}
    _status = ""

    def init_plugin(self, config=None):
        self._config = {**ui.DEFAULTS, **(config or {})}
        if self._config.get("once") is True:
            self._config["once"] = False
            self.update_config(self._config)
            if self.get_state():
                scheduler.add_plugin_once_job(
                    self.__class__.__name__,
                    "episode_art_once",
                    self.scan,
                    "补全单集剧照与标题",
                    delay_seconds=3,
                )

    def get_state(self):
        return self._config.get("enabled") is True

    def stop_service(self):
        self._config = {}

    def get_form(self):
        return ui.form()

    def get_page(self):
        if self._status:
            return ui.page({"message": self._status, "preview": self._config.get("preview", True)})
        return ui.automatic(self._automatic_status()) + ui.page(self.get_data("report"))

    def get_api(self):
        return [
            dict(
                path="/" + name,
                endpoint=func,
                methods=[method],
                auth="bear",
                dependencies=[Depends(admin)],
                summary="剧集补全 · " + name,
            )
            for name, func, method in (("fill", self.fill, "POST"), ("report", self.report, "GET"))
        ]

    def report(self):
        return {
            "status": self._status,
            "result": self.get_data("report"),
            "automatic": self._automatic_status(),
        }

    def _enabled(self):
        return self.get_state() and self._config.get("auto_titles") is True

    def _automatic_status(self):
        if not self._enabled():
            return None
        try:
            result = automatic.Queue(self.get_data_path(), self._config).status()
            return {
                **result,
                "preview": self._config.get("auto_preview") is not False,
                "cron": self._config.get("auto_cron"),
                "error": self.get_data("auto_error"),
            }
        except Exception as exc:
            return {"error": type(exc).__name__}

    @eventmanager.register(EventType.TransferComplete)
    def transferred(self, event):
        if not self._enabled():
            return
        cfg = self._config
        try:
            paths = transfers.destinations(event)
            if paths:
                count = automatic.Queue(self.get_data_path(), cfg).enqueue(paths, time())
                if count:
                    logger.info(f"【剧集补全】整理完成，{count} 个本地文件待核对中文标题")
        except Exception as exc:
            logger.warning(f"【剧集补全】收集入库记录失败，将由每日任务补查（{type(exc).__name__}）")

    def get_service(self):
        if not self._enabled():
            return []
        try:
            daily = CronTrigger.from_crontab(self._config["auto_cron"])
        except (ValueError, TypeError, AttributeError):
            logger.warning("【剧集补全】补漏时间无效，将使用默认时间")
            daily = CronTrigger.from_crontab(ui.DEFAULTS["auto_cron"])
        return [
            dict(
                id="TitleQueue",
                name="处理入库中文标题",
                trigger=CronTrigger(minute="*"),
                func=self.tick,
                kwargs={},
            ),
            dict(id="TitleDaily", name="中文标题每日补漏", trigger=daily, func=self.daily, kwargs={}),
        ]

    def daily(self):
        self._run_titles(True)

    def tick(self):
        self._run_titles(False)

    def _run_titles(self, daily):
        cfg = self._config
        if not self._enabled():
            return
        try:
            base = self.get_data_path()
            queue = automatic.Queue(base, cfg)
            if daily:
                queue.request()
            if not self._lock.acquire(False):
                return
            try:
                if self._config is not cfg:
                    return
                if queue.get("since") is not None and not queue.get("daily") and not queue.pending(time(), 1):
                    return
                report = automatic.run(
                    cfg,
                    queue,
                    Provider(cfg["server"].strip()),
                    base / "originals",
                    stopped=lambda: self._config is not cfg,
                )
                if report:
                    errors = report["discovery"].get("warnings", [])
                    self.save_data("auto_error", "、".join(errors))
                    mode = "预览" if report["preview"] else "处理"
                    logger.info(
                        f"【剧集补全】自动{mode}中文标题 · {report['counts']} · {report['discovery']}"
                    )
            finally:
                self._lock.release()
        except InterruptedError:
            return
        except Exception as exc:
            message = f"中文标题任务未完成，保留待办（{type(exc).__name__}）"
            self.save_data("auto_error", message)
            logger.warning("【剧集补全】" + message)

    def fill(self, body: Batch):
        if len({t.id for t in body.targets}) != len(body.targets):
            raise HTTPException(status_code=422, detail="单集编号重复")
        return self._execute(body.preview, [t.model_dump() for t in body.targets], body.append)

    def scan(self):
        try:
            self._execute(self._config.get("preview") is not False)
        except HTTPException as exc:
            logger.warning(f"【剧集补全】{exc.detail}")

    def _progress(self, message):
        self._status = message

    def _execute(self, preview, targets=None, append=False):
        cfg = self._config
        if not self.get_state() or (not preview and cfg.get("preview") is not False):
            raise HTTPException(status_code=409, detail="请先启用插件，写入还需关闭仅预览")
        if not self._lock.acquire(False):
            raise HTTPException(status_code=409, detail="已有任务正在运行")
        try:
            self._progress("正在核对单集")
            source = Provider(cfg["server"].strip())
            result = repair.run(
                cfg,
                source,
                self.get_data_path() / "originals",
                preview,
                targets,
                lambda: self._config is not cfg,
                self._progress,
            )
            stored = {**result, "counts": dict(result["counts"]), "rows": result["rows"][:100]}
            previous = self.get_data("report") if append else None
            if previous and previous.get("preview") == preview:
                stored["episodes"] += previous.get("episodes", 0)
                for key in stored["counts"]:
                    stored["counts"][key] += previous["counts"].get(key, 0)
                stored["rows"] = (previous.get("rows", []) + stored["rows"])[:100]
                stored["message"] = "已汇总本次分批任务，检查数按处理次数统计"
            self.save_data("report", stored)
            logger.info(
                f"【剧集补全】{result['message']} · 核对 {result['episodes']} 集 · {result['counts']}"
            )
            return result
        except InterruptedError:
            raise HTTPException(status_code=409, detail="插件配置已变更，任务停止") from None
        except Exception as exc:
            msg = f"请检查目录映射和 Jellyfin 配置（{type(exc).__name__}）"
            logger.warning("【剧集补全】" + msg)
            raise HTTPException(status_code=502, detail=msg) from None
        finally:
            self._status = ""
            self._lock.release()

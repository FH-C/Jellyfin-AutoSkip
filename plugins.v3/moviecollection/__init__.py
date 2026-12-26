"""MoviePilot V3 entry points for the movie collection manager."""

from typing import Literal
from time import time

from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.schemas.types import EventType
from app.sdk import scheduler
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.security import verify_token

from . import jelly, pilot
from .service import DEFAULTS, Manager, config_key, validate
from .store import Refusal, Store


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["scan", "flag", "fix", "preview", "subscribe", "box", "sync", "clear"]
    cid: int = Field(default=0, ge=0)
    mid: int = Field(default=0, ge=0)
    ids: list[int] = Field(default_factory=list, max_length=500)
    item: str = ""
    key: str = ""
    value: bool = False
    force: bool = False
    token: str = Field(default="", max_length=100)
    bind: str = ""
    choices: dict[str, str] = Field(default_factory=dict)


def admin(user=Depends(verify_token)):
    if getattr(user, "super_user", False) is not True or getattr(user, "agent_authorization_id", None):
        raise HTTPException(status_code=403, detail="电影系列管家仅供 MP 管理员使用")


def problem(exc):
    if isinstance(exc, Refusal):
        return str(exc)
    if type(exc) is RuntimeError and str(exc).startswith(
        ("MP ", "Jellyfin ", "TMDB ", "合集", "未能确认")
    ):
        return str(exc)[:140]
    return f"操作未完成，请核对服务、目录和权限 · {type(exc).__name__}"


def field(obj, key):
    return obj.get(key) if hasattr(obj, "get") else getattr(obj, key, None)


def event_data(event):
    if hasattr(event, "snapshot"):
        snapshot = event.snapshot()
        if snapshot.valid:
            return snapshot.payload
    return event.event_data


def movie_id(data):
    mtype = field(data, "type")
    if getattr(mtype, "value", mtype) not in ("电影", "movie"):
        return 0
    mid = field(data, "tmdb_id") or field(data, "tmdbid")
    source = field(data, "media_source")
    if not mid and getattr(source, "value", source) == "themoviedb":
        mid = field(data, "media_id")
    return int(mid) if str(mid).isdigit() else 0


class MovieCollection(_PluginBase):
    plugin_name = "电影系列管家"
    plugin_desc = "盘点电影系列和缺片，确认后补订，可单独开启追更、自动补全和 Jellyfin 合集同步。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.1"
    plugin_author = "FH-C"
    author_url = "https://github.com/FH-C"
    plugin_config_prefix = "moviecollection_"
    plugin_order = 54
    auth_level = 1
    _config = DEFAULTS
    _queued = 0
    _message = ""

    def init_plugin(self, config=None):
        self._config = {**DEFAULTS, **(config or {})}
        self._queued = 0
        self._message = ""

    def get_state(self):
        return self._config.get("enabled") is True

    def stop_service(self):
        self._config = DEFAULTS
        self._queued = 0

    def _db(self):
        # Shared lock/journal keeps duplicate submissions out across plugin clones.
        return Store(self.get_data_path("MovieCollection") / "collections.db")

    @staticmethod
    def get_command():
        return []

    @staticmethod
    def get_render_mode():
        return "vue", "dist/assets"

    def get_sidebar_nav(self):
        return [
            dict(
                nav_key="main",
                title=self.plugin_name,
                section="subscribe",
                permission="admin",
                icon="mdi-movie-open-multiple-outline",
                order=54,
            )
        ]

    def get_page(self):
        return []

    def get_form(self):
        return [], dict(DEFAULTS)

    def get_service(self):
        if not self.get_state() or not self._config["cron"]:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._config["cron"])
        except (TypeError, ValueError):
            self._message = "Cron 格式错误，定时盘点未启用"
            logger.warning("[电影系列管家] " + self._message)
            return []
        return [
            dict(
                id=self.__class__.__name__ + ".Scan",
                name="电影系列盘点和授权补全",
                trigger=trigger,
                func=self.run,
                kwargs=dict(mode="scheduled"),
            )
        ]

    def get_api(self):
        return [
            dict(
                path="/" + name,
                endpoint=func,
                methods=[method],
                auth="bear",
                dependencies=[Depends(admin)],
                summary="电影系列管家 · " + name,
            )
            for name, func, method in (
                ("state", self.state, "GET"),
                ("libraries", self.libraries, "GET"),
                ("action", self.action, "POST"),
            )
        ]

    def libraries(self, server: str = ""):
        try:
            return dict(libraries=jelly.connect(server.strip()).libraries())
        except Exception as exc:
            return dict(error=problem(exc))

    def state(self):
        cfg = self._config
        db = self._db()
        key = config_key(cfg)
        scope = db.get("scope", key)
        return dict(
            enabled=self.get_state(),
            busy=bool(self._queued > time() or db.busy()),
            message=self._message,
            error=db.get("error", key, ""),
            report=db.get("report", scope, {}) if scope else {},
            results=db.get("results", scope, []) if scope else [],
            auto=cfg["auto"] is True,
            sync=cfg["sync"] is True,
        )

    def _progress(self, message):
        self._message = message
        logger.info("[电影系列管家] " + message)

    def _manager(self, db, cfg):
        validate(cfg)
        return Manager(
            db,
            cfg,
            jelly.connect(cfg["server"].strip()),
            pilot.connect(cfg),
            self._progress,
            lambda: self._config is cfg and self.get_state(),
        )

    def _queue(self, mode, delay):
        ok = scheduler.add_plugin_once_job(
            self.__class__.__name__,
            mode,
            self.run,
            "电影系列盘点",
            delay_seconds=delay,
            func_kwargs=dict(mode=mode),
        )
        if ok is False:
            raise Refusal("MP 调度器未就绪")

    def action(self, body: Command):
        cfg = self._config
        if not self.get_state():
            return dict(error="请先启用插件并选择电影库")
        db = self._db()
        action = body.action
        try:
            with db.exclusive():
                validate(cfg)
                if action == "scan":
                    if self._queued <= time():
                        self._queue("force" if body.force else "scan", 1)
                        self._queued = time() + 30
                    return dict(message="已安排只读盘点")
                if action == "clear":
                    db.clear_cache()
                    return dict(message="已清除系列资料缓存，操作记录和匹配保留")
                manager = self._manager(db, cfg)
                if action == "flag":
                    return manager.flag(body.cid, body.mid, body.key, body.value)
                if action == "fix":
                    return manager.fix(body.item, body.mid)
                if action == "preview":
                    return manager.preview(body.cid, body.ids)
                if action == "subscribe":
                    return manager.subscribe(body.token, body.ids)
                if action == "box":
                    _, series = manager.require(body.cid)
                    return manager.box(series, manager.source(False), body.bind, body.choices)
                if action == "sync":
                    return manager.apply_box(body.token)
        except Exception as exc:
            msg = problem(exc)
            if action in ("flag", "fix") and not isinstance(exc, Refusal):
                db.put("error", config_key(cfg), msg)
            logger.warning("[电影系列管家] " + msg)
            return dict(error=msg)

    @eventmanager.register(EventType.TransferComplete)
    def transferred(self, event):
        if not self.get_state():
            return
        mid = movie_id(field(event_data(event), "mediainfo"))
        key = config_key(self._config)
        if mid and self._db().get("scope", key):
            self._db().enqueue("queue/" + key, mid)
            self._queue("transfer", 60)

    @eventmanager.register(EventType.SubscribeDeleted)
    def deleted(self, event):
        if self.get_state():
            data = event_data(event)
            mid = movie_id(field(data, "subscribe_info") or data)
            if mid:
                self._db().mark([mid], "已取消")

    def _notify(self, text):
        try:
            self.post_message(title="电影系列追更", text=text)
        except Exception:
            logger.warning("[电影系列管家] 追更通知发送失败")

    def run(self, mode="scan"):
        if not self.get_state():
            return
        cfg = self._config
        db = self._db()
        key = config_key(cfg)
        try:
            with db.exclusive():
                if mode in ("scan", "force"):
                    self._queued = 0
                affected = None
                try:
                    manager = self._manager(db, cfg)
                    if mode == "transfer" and db.get("error", key):
                        # A partial scan cannot clear a previous failure of the complete inventory.
                        return
                    affected = db.drain("queue/" + key) if mode == "transfer" else None
                    if affected is not None and not affected:
                        return
                    manager.scan(
                        force=mode == "force",
                        affected=affected,
                        automate=mode in ("scheduled", "transfer"),
                        notify=self._notify if mode in ("scheduled", "transfer") else None,
                    )
                    if not affected and db.has_queue("queue/" + key):
                        self._queue("transfer", 60)
                except Exception as exc:
                    if affected:
                        for mid in affected:
                            db.enqueue("queue/" + key, mid)
                    msg = problem(exc)
                    if cfg is self._config:
                        db.put("error", key, msg)
                        self._message = "本次盘点中止，已保留上次完整结果"
                    logger.error("[电影系列管家] " + msg)
        except Refusal:
            if mode != "scheduled" and self._config is cfg:
                self._queue(mode, 15)

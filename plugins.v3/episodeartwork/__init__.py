"""MoviePilot v3 · 剧集补全。仅手动任务和管理员点选的单集可以发起处理。"""

from threading import Lock
from typing import Literal

from app.sdk import scheduler
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.security import verify_token
from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import repair, ui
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
    plugin_desc = "从 TMDB 补单集剧照，缺图时取本集画面。支持在指定目录内清理片源英文前缀、补中文集名。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.2"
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
        return ui.page(self.get_data("report"))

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
        return {"status": self._status, "result": self.get_data("report")}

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

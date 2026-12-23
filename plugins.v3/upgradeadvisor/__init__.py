from datetime import datetime
from pathlib import Path
from threading import Lock

from apscheduler.triggers.cron import CronTrigger
from app.sdk import scheduler
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .score import summarize, probe, compare
from .library import connect, inventory

FIELDS = {
    "enabled": ("启用只读评分", False),
    "server": ("MP 中的 Jellyfin 名称，只有一台可留空", ""),
    "roots": ("Jellyfin 本地媒体路径前缀，每行一个，必填", ""),
    "threshold": ("低分复核阈值（1–100）", "70"),
    "minimum": ("候选版至少提升多少分才建议试播", "10"),
    "old": ("可选 · 现版视频的 MP 绝对路径", ""),
    "new": ("可选 · 同一内容候选版的 MP 绝对路径", ""),
    "cron": ("定时评分 Cron，留空关闭",""),
    "once": ("保存后立即评分一次",False)
}


class UpgradeAdvisor(_PluginBase):
    plugin_name = "智能洗版评分"
    plugin_desc = "按家庭影院播放规格评分，定位低分电影与剧集，对比候选版本。只读不换片。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.0"
    plugin_author = "FH-C"
    author_url = "https://github.com/FH-C"
    plugin_config_prefix = "upgradeadvisor_"
    plugin_order = 53
    auth_level = 1
    _lock = Lock()
    _config = {}
    _status = ""

    def init_plugin(self, config=None):
        self._config = {**self.get_form()[1], **(config or {})}
        if self._config["once"]:
            self._config["once"] = False
            self.update_config(self._config)
            if self.get_state():
                scheduler.add_plugin_once_job(self.__class__.__name__, "score_once", self.run,
                                              "智能洗版评分", delay_seconds=3)

    def get_state(self):
        return bool(self._config.get("enabled"))

    def stop_service(self):
        self._config = {}

    def get_service(self):
        if not self.get_state() or not self._config["cron"]:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._config["cron"])
        except ValueError:
            logger.error("智能洗版评分 Cron 格式有误")
            return []
        return [dict(id="UpgradeAdvisor.Run", name="智能洗版评分", trigger=trigger,func=self.run,kwargs={})]

    def run(self):
        cfg = self._config
        if not self.get_state() or not self._lock.acquire(False):
            return
        def stopped():
            return cfg is not self._config
        def progress(msg):
            self._status = msg
            logger.info("[智能洗版评分] "+msg)
        try:
            roots = [Path(line.strip()) for line in cfg["roots"].splitlines() if line.strip()]
            if not roots or not all(p.is_absolute() for p in roots):
                self._status = "请填写 Jellyfin 端的绝对路径前缀"
                return
            threshold,minimum = int(cfg["threshold"]),int(cfg["minimum"])
            if not (1<=threshold<=100 and 1<=minimum<=100):
                self._status = "阈值应为 1–100"
                return
            fetch = connect(cfg["server"].strip())
            items = (i for i in inventory(fetch,stopped,progress)
                     if i.get("Path") and any(Path(i["Path"]).is_relative_to(root) for root in roots))
            report = summarize(items, threshold)
            if stopped():
                return
            comparison = []
            if cfg["old"].strip() or cfg["new"].strip():
                try:
                    old,new = [probe(Path(cfg[k].strip())) for k in ("old","new")]
                    comparison = [compare(old,new,minimum),
                                  f"现版 {old['score']} 分 · {old['tags']}",
                                  f"候选 {new['score']} 分 · {new['tags']}"]
                except Exception as exc:
                    comparison = ["对比失败，请核对两个本地路径及读取权限 · "+type(exc).__name__]
            if stopped():
                return
            report.update(time=datetime.now().strftime("%Y-%m-%d %H:%M"), comparison=comparison)
            self.save_data("report",report)
            progress(f"完成 · {report['files']} 条 · {report['titles']} 部电影或季")
            self._status = ""
        except Exception as exc:
            self._status = "评分未完成，请检查 Jellyfin 和配置 · "+type(exc).__name__
            logger.error(self._status)
        finally:
            self._lock.release()

    def get_page(self):
        r = self.get_data("report") or {}
        page = []
        if self._status or not r:
            page.append(dict(component="VAlert",props=dict(text=self._status or "设置目录后立即评分",variant="tonal")))
        if not r:
            return page
        groups = r["groups"]
        page.append(dict(component="VAlert",props=dict(variant="tonal",color="info",
            text=f"{r['time']} · 电视直播放映 · 复核阈值 {r['threshold']} 分 · 分段条目 {r['split']}")))
        metrics = [("已评条目",r["files"],"primary"),("电影与季",r["titles"],"info"),
                   ("优先复核",len(groups.get("优先复核",[])),"warning"),
                   ("部分集数偏低",len(groups.get("部分集数偏低",[])),"warning"),
                   ("高规格收藏",len(groups.get("高规格收藏",[])),"success"),
                   ("资料不全",len(groups.get("资料不全，未评分",[])),"secondary")]
        page.append(dict(component="VRow",props={"class":"my-2"},content=[
            dict(component="VCol",props=dict(cols=6,md=4),content=[dict(component="VCard",
                props=dict(color=color,variant="tonal",title=str(n),subtitle=label))])
            for label,n,color in metrics]))
        for text in r["comparison"]:
            page.append(dict(component="VAlert",props=dict(text=text,variant="tonal")))
        page.append(dict(component="VAlert",props=dict(variant="text",text=
            "分辨率 35 / 动态范围 15 / 码率 20 / 音效 25 / 中文 5。剧集显示季中位分，规格与分项取最低分条目。只评元数据，不验证真实画质、硬字幕或直通。")))
        panels = []
        for k,rows in groups.items():
            for i in range(0,len(rows),40):
                suffix = f" · {i+1}–{min(i+40,len(rows))}" if len(rows)>40 else ""
                panels.append(dict(component="VExpansionPanel",content=[
                    dict(component="VExpansionPanelTitle",text=f"{k} · {len(rows)} 项{suffix}"),
                    dict(component="VExpansionPanelText",content=[
                        dict(component="VAlert",props=dict(text=row,variant="tonal",density="compact",
                             **{"class":"mb-2 text-break"})) for row in rows[i:i+40]])]))
        page.append(dict(component="VExpansionPanels",props=dict(multiple=True),content=panels))
        return page

    def get_dashboard(self, key=None, **kwargs):
        return {"cols":12,"md":6},{"title":self.plugin_name,"refresh":120},self.get_page()[:2]

    def get_form(self):
        return [dict(component="VForm",content=[
            dict(component="VSwitch" if isinstance(v,bool) else ("VTextarea" if k in ("mapping","roots") else "VTextField"),
                 props=dict(model=k,label=label)) for k,(label,v) in FIELDS.items()])], {k:v for k,(_,v) in FIELDS.items()}

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

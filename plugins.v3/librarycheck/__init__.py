from datetime import datetime
from pathlib import Path
from threading import Lock

from apscheduler.triggers.cron import CronTrigger
from app.sdk import scheduler
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .audit import audit, local_path
from .library import connect, inventory

FIELDS = {
    "enabled": ("启用只读体检",False),
    "roots": ("本地电影和电视剧目录，每行一个绝对路径",""),
    "server": ("Jellyfin 名称，只有一台可留空",""),
    "mapping": ("路径映射，每行 Jellyfin 前缀 => MP 前缀",""),
    "quick": ("快速模式，优先使用 Jellyfin，异常项才调用 FFprobe",False),
    "sample": ("加做首中尾各 4 秒解码抽检，耗时较长，优先于快速模式",False),
    "cron": ("定时体检 Cron，留空关闭",""),
    "once": ("保存后立即体检一次",False)
}
PRIORITY = ["空文件","FFprobe 无法读取","抽样解码失败","文件或探测异常","媒体流异常","读取超时",
            "目录不可用","疑似缺集","疑似重复版本","未发现字幕或中文音轨标记","字幕语言待确认","中文音轨，未发现字幕"]


class LibraryCheck(_PluginBase):
    plugin_name = "媒体库体检中心"
    plugin_desc = "只读检查媒体损坏、缺集、重复版本及中文字幕，核对 Jellyfin 索引。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.2"
    plugin_author = "FH-C"
    author_url = "https://github.com/FH-C"
    plugin_config_prefix = "librarycheck_"
    plugin_order = 52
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
                scheduler.add_plugin_once_job(self.__class__.__name__, "check_once", self.run,
                                              "媒体库体检", delay_seconds=3)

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
            logger.error("媒体库体检 Cron 格式有误")
            return []
        return [dict(id="LibraryCheck.Run", name="媒体库体检", trigger=trigger,func=self.run,kwargs={})]

    def run(self):
        cfg = self._config
        if not self.get_state() or not self._lock.acquire(False):
            return
        def stopped():
            return cfg is not self._config
        def progress(msg):
            self._status = msg
            logger.info("[媒体库体检] "+msg)
        try:
            roots = [Path(s.strip()) for s in cfg["roots"].splitlines() if s.strip()]
            if not roots:
                self._status = "请先配置本地根目录"
                return
            mapping = []
            for line in cfg["mapping"].splitlines():
                if not line.strip():
                    continue
                parts = [Path(x.strip()) for x in line.split("=>")]
                if len(parts)!=2 or not all(p.is_absolute() for p in parts):
                    self._status = "请检查路径映射格式"
                    return
                mapping.append(parts)
            mapping.sort(key=lambda pair:len(pair[0].parts),reverse=True)
            mode = "sample" if cfg["sample"] else ("quick" if cfg["quick"] else "probe")
            progress("正在读取 Jellyfin 索引")
            index = {}
            note = ""
            try:
                fetch = connect(cfg["server"].strip())
                for item in inventory(fetch, stopped, progress):
                    path = local_path(item.get("Path"),mapping)
                    if path and any(path.is_relative_to(root) for root in roots):
                        index[path] = item
                if not index:
                    note = "未匹配到 Jellyfin 路径，请检查映射。"
            except Exception as exc:
                index.clear()
                note = f"Jellyfin 不可用（{type(exc).__name__}），本次仅检查本地。"
            if stopped():
                return
            cache = self.get_data_path()/"probe-v1"
            cache.mkdir(exist_ok=True,parents=True)
            report = audit(roots,index,cache,mode,stopped,progress)
            if stopped():
                return
            report.update(time=datetime.now().strftime("%Y-%m-%d %H:%M"), note=note,
                          mode={"quick":"快速","probe":"标准探测","sample":"抽样解码"}[mode])
            self.save_data("report",report)
            progress(f"完成 · {report['stats']}")
            self._status = ""
        except InterruptedError:
            self._status = "已停止，上次完整报告保留"
        except Exception as exc:
            self._status = "体检失败 · "+type(exc).__name__
            logger.error(self._status)
        finally:
            self._lock.release()

    def get_page(self):
        r = self.get_data("report") or {}
        page = []
        if self._status or not r:
            page.append(dict(component="VAlert",props=dict(text=self._status or "请配置媒体目录并运行首次体检",variant="tonal")))
        if not r:
            return page
        st = r["stats"]
        issues = r["issues"]
        errors = sum(len(issues.get(k,[])) for k in PRIORITY[:6])
        page.append(dict(component="VAlert",props=dict(variant="tonal",color="info",
            text=f"{r['time']} · {r['mode']} · 只读  |  探测 {st.get('探测',0)} · 缓存 {st.get('缓存',0)} · 索引 {st.get('索引',0)} · STRM {st.get('STRM',0)}")))
        metrics = [("检查文件",st.get("文件",0),"primary"),("读取或流异常",errors,"error" if errors else "success"),
                   ("疑似缺集",st.get("疑似缺集",0),"warning"),("重复组",st.get("重复组",0),"warning"),
                   ("已标中文字幕",st.get("中文字幕",0),"success"),("未见字幕或中文音轨标记",st.get(PRIORITY[9],0),"info")]
        page.append(dict(component="VRow",props={"class":"my-2"},content=[
            dict(component="VCol",props=dict(cols=6,md=4),content=[dict(component="VCard",
                props=dict(color=color,variant="tonal",title=str(n),subtitle=label))])
            for label,n,color in metrics]))
        page.append(dict(component="VAlert",props=dict(variant="text",text=r["note"]+
            "仅统计已收首末集之间的断档，起始段和剧名冲突另列。连续分段不计重复，同一段多份仍需核对。字幕不含硬字幕识别。探测不保证全片可解码。")))
        panels = []
        for k in dict.fromkeys(PRIORITY+sorted(issues)):
            rows = issues.get(k,[])
            for i in range(0,len(rows),50):
                suffix = f" · {i+1}–{min(i+50,len(rows))}" if len(rows)>50 else ""
                count = f"{st[k]} 个文件 / {len(rows)} 个目录" if k in PRIORITY[9:] else f"{len(rows)} 项"
                panels.append(dict(component="VExpansionPanel",content=[
                    dict(component="VExpansionPanelTitle",text=f"{k} · {count}{suffix}"),
                    dict(component="VExpansionPanelText",content=[
                        dict(component="VAlert",props=dict(text=row,variant="tonal",density="compact",
                             **{"class":"mb-2 text-break"})) for row in rows[i:i+50]])]))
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

"""Collection reconciliation. Only submit() and apply_box() may write externally."""

from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import time

from . import inventory, jelly, pilot
from .store import Refusal

DEFAULTS = dict(
    enabled=False,
    server="",
    libraries=[],
    roots="",
    mapping="",
    cron="30 4 * * *",
    auto=False,
    sync=False,
    min_owned=2,
    percent=30,
    limit=3,
    free=500,
    cache_days=7,
)


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def config_key(cfg):
    return identity([cfg["server"], sorted(cfg["libraries"]), cfg["roots"], cfg["mapping"]])


def validate(cfg):
    if not isinstance(cfg.get("libraries"), list) or not cfg["libraries"]:
        raise Refusal("请至少选择一个电影库")
    for key, maximum in (
        ("min_owned", 999),
        ("percent", 100),
        ("limit", 999),
        ("free", 1000000),
        ("cache_days", 365),
    ):
        if type(cfg[key]) is not int or not 1 <= cfg[key] <= maximum:
            raise Refusal("请检查数字设置，所有阈值必须为正整数，比例不超过 100")


def resources(settings, minimum):
    if not settings.get("rules"):
        return "普通订阅规则组未确认"
    seen = set()
    for key, label in (("download", "下载"), ("library", "入库")):
        path = Path(settings.get(key) or "")
        try:
            if not path.is_absolute() or not path.is_dir():
                return label + "目标卷未确认"
            device = path.stat().st_dev
            if device not in seen and shutil.disk_usage(path).free < minimum * 10**9:
                return label + "卷空间不足"
            seen.add(device)
        except OSError:
            return label + "目标卷不可查"
    return ""


def difference(before, after):
    by_id = {s["id"]: s for s in before}
    changes = []
    for series in after:
        old = by_id.get(series["id"])
        if not old or not series["follow"] or series["ignored"] or series["review"]:
            continue

        def selected(s, key):
            return {m["id"] for m in s["movies"] if m[key]}

        notes = []
        for key, label in (("missing", "新增缺片"), ("owned", "已入库")):
            added = selected(series, key) - selected(old, key)
            titles = [m["title"] for m in series["movies"] if m["id"] in added and not m["ignored"]]
            if titles:
                notes.append(label + "《" + "》《".join(titles) + "》")
        if series["complete"] and not old["complete"]:
            notes.append("已收齐")
        if notes:
            changes.append(series["name"] + " · " + "，".join(notes))
    return changes


def movie_state(movie, idx, status, prefs, held, today, conflict, expired):
    mid = movie["id"]
    copies = idx["owned"].get(mid, [])
    released = bool(movie["date"] and movie["date"] <= today)
    reasons = []
    review = False
    ignored = str(mid) in prefs.get("ignored_movies", [])
    pending = mid in idx["pending"] or status.get("pending")
    if copies:
        reasons.append("已收录")
    if not released:
        reasons.append("未上映" if movie["date"] else "日期待定")
    if ignored or prefs.get("ignored"):
        reasons.append("已忽略")
    if not copies:
        why = conflict or idx["blocked"].get(mid) or inventory.ambiguity(idx, movie)
        if why:
            reasons.append(why)
            review = True
        if status.get("other"):
            reasons.append("其他库已有 · " + status["other"])
        if status.get("downloading"):
            reasons.append("下载中")
        if pending:
            reasons.append("待入库超时，请核对" if expired else "待入库")
            review |= expired
        if status.get("subscribed"):
            reasons.append("已订阅")
        if status.get("uncertain"):
            reasons.append(status["uncertain"])
            review = True
        if held and not status.get("subscribed") and not status.get("downloading") and not pending:
            reasons.append(held)
            review = True
    else:
        held = ""
    return dict(
        movie,
        owned=bool(copies),
        versions=inventory.versions(copies),
        available=not reasons,
        held=bool(held and held in reasons),
        review=review,
        ignored=ignored,
        missing=released and not copies,
        reasons=reasons,
        status=reasons[0] if reasons else "可订阅",
        auto_reason="",
    )


def series_state(meta, movies, pref, conflict):
    total = sum(m["missing"] or (m["owned"] and m["released"]) for m in movies)
    missing = sum(m["missing"] for m in movies)
    review = bool(conflict or any(m["review"] for m in movies))
    return dict(
        id=meta["id"],
        name=meta["name"],
        poster=meta["poster"],
        movies=movies,
        total=total,
        owned=total - missing,
        missing=missing,
        review=review,
        conflict=bool(conflict),
        complete=bool(total and not missing and not review),
        available=sum(m["available"] for m in movies),
        **{k: bool(pref.get(k)) for k in ("ignored", "automatic", "follow", "synced")},
    )


def ordered(series):
    return sorted(
        series,
        key=lambda s: (s["ignored"], s["missing"] != 1, not s["available"], s["missing"], s["name"]),
    )


class Manager:
    def __init__(self, store, cfg, jf, mp, log=lambda text: None, active=lambda: True):
        validate(cfg)
        self.db, self.cfg, self.jf, self.mp = store, cfg, jf, mp
        self.log, self.active = log, active
        self.key = config_key(cfg)
        self.scope = identity([jf.server_id, self.key])
        self.now = datetime.now(getattr(mp, "zone", None))
        self.today = self.now.date().isoformat()
        self.prefs = store.get("choices", self.scope, {})
        self.history = store.get("history", self.scope, {})
        self.cache = 0
        self.results = []

    def check(self):
        if not self.active():
            raise Refusal("配置已变更，请重新扫描")

    def cached(self, kind, key, fetch, ttl):
        data = self.db.get(kind, key, ttl=ttl)
        if data is not None:
            self.cache += 1
            return data
        self.check()
        data = fetch(key)
        self.db.put(kind, key, data)
        return data

    def source(self, local=True, confirm_drop=False):
        self.check()
        items = self.jf.movies(self.cfg["libraries"])
        idx = inventory.index(
            items,
            self.cfg["roots"] if local else "",
            self.cfg["mapping"],
            self.prefs.get("overrides", {}),
        )
        idx["count"] = len(items)
        old = self.db.get("snapshot", self.scope, {})
        if old and old["count"] and len(items) < old["count"] * 0.7:
            fingerprint = identity(sorted(i["Id"] for i in items))
            prior = self.db.get("drop", self.scope, ttl=1800)
            if not (confirm_drop and items and prior == fingerprint):
                self.db.put("drop", self.scope, fingerprint)
                raise Refusal(
                    f"电影库从 {old['count']} 条降至 {len(items)} 条。请检查挂载和权限，若确实移出可在 30 分钟内强制刷新确认。空库禁止覆盖"
                )

        if not local:
            # No filesystem walk on submit. Retain local-only evidence from the last scan.
            idx["pending"].update(old.get("pending", []))
            for name, rows in old.get("unresolved", {}).items():
                idx["unresolved"].setdefault(name, []).extend(r for r in rows if not r["item"])
        return idx

    def catalog(self, idx, old, force, affected):
        ttl = 0 if force else self.cfg["cache_days"] * 86400
        known = {s["id"]: s for s in old}
        wanted = set()
        details, failed = {}, {}
        seeds = set(idx["owned"]) | set(idx["blocked"]) | idx["pending"]
        if affected:
            # MoviePilot transfers cover every library. A transfer alone must not
            # discover a new series outside the explicitly selected libraries.
            tracked = {m["id"] for s in old for m in s["movies"]}
            seeds = set(affected) & (seeds | tracked)
        for i, mid in enumerate(sorted(seeds), 1):
            if i == 1 or not i % 10:
                self.log(f"核对系列归属 · {i} / {len(seeds)}")
            try:
                detail = self.cached("detail", mid, self.mp.detail, ttl)
            except (ValueError, RuntimeError, OSError) as exc:
                failed[mid] = "电影资料请求失败 · " + type(exc).__name__
                idx["issues"].append(dict(item="", title=f"TMDB {mid}", reason=failed[mid]))
                continue
            cid = detail["collection_id"]
            details[mid] = cid
            if cid:
                wanted.add(cid)
                known.setdefault(
                    cid,
                    dict(
                        id=cid,
                        name=detail.get("collection_name") or f"系列 {cid}",
                        poster=detail["poster"],
                        movies=[],
                    ),
                )
                if detail.get("collection_name"):
                    known[cid]["name"] = detail["collection_name"]
        if seeds and not details:
            raise Refusal("未能读取电影归属资料，已保留上次结果")
        for cid, s in known.items():
            if not affected or any(m["id"] in affected for m in s["movies"]):
                wanted.add(cid)
        groups = {}
        for i, cid in enumerate(sorted(wanted), 1):
            if i == 1 or not i % 10:
                self.log(f"核对系列成员 · {i} / {len(wanted)}")
            s = known[cid]
            pref = self.prefs.get(str(cid), {})
            life = min(ttl, 86400) if pref.get("follow") or pref.get("automatic") else ttl
            members = self.cached("members", cid, self.mp.members, life)
            present = {m["id"] for m in members}
            if life and any(c == cid and mid not in present for mid, c in details.items()):
                # A new sequel can arrive before the collection cache expires.
                members = self.cached("members", cid, self.mp.members, 0)
                present = {m["id"] for m in members}
            if not members or any(m["id"] not in present for m in s["movies"]):
                raise Refusal(f"系列 {cid} 成员缺失，请核对 TMDB 资料后强制刷新")
            if any(c == cid and mid not in present for mid, c in details.items()):
                raise Refusal(f"系列 {cid} 缺少关联电影，请强制刷新")
            groups[cid] = dict(id=cid, name=s["name"], poster=s["poster"], movies=members)
        owners = defaultdict(set)
        for cid, s in known.items():
            for movie in groups.get(cid, s)["movies"]:
                owners[movie["id"]].add(cid)
        conflicts = set()
        for mid, cids in owners.items():
            if len(cids) > 1 or mid in failed or (mid in details and details[mid] not in cids):
                conflicts.update(cids)
        if conflicts - set(groups):
            raise Refusal("系列归属发生变动，请全量核对")
        return groups, conflicts

    def evaluate(self, groups, idx, conflicts, event_ids=()):
        all_movies = {m["id"]: m for s in groups.values() for m in s["movies"]}
        states = self.mp.status(list(all_movies.values())) if all_movies else {}
        if set(states) != set(all_movies):
            raise Refusal("订阅状态返回不完整")
        held = self.db.holds()
        self.db.mark(set(held) & set(idx["owned"]), "已入库")
        output = []
        for cid, meta in groups.items():
            pref = self.prefs.get(str(cid), {})
            conflict = "系列归属待核对" if cid in conflicts else ""
            movies = []
            for movie in sorted(meta["movies"], key=lambda m: m["date"] or "9999"):
                mid = movie["id"]
                status = states[mid]
                past = self.history.setdefault(str(mid), {})
                owned = mid in idx["owned"]
                if owned:
                    past.clear()
                    past["owned"] = True
                else:
                    if past.get("owned"):
                        past["hold"] = "曾经收录，现已移出"
                    if status.get("subscribed"):
                        past["sub"] = True
                    elif past.get("sub") or status.get("cancelled"):
                        past["hold"] = "订阅已取消或结束，请核对"
                    if mid in event_ids:
                        past["transferred"] = True
                    if past.get("transferred"):
                        status = dict(status, pending=True)
                    if mid in idx["pending"] or status.get("pending"):
                        past.setdefault("since", time.time())
                if status.get("historical") and not owned:
                    if past.get("checked_history"):
                        status = dict(status, uncertain="")
                    else:
                        past["hold"] = "请核对历史记录后恢复补全"
                journal = held.get(mid)
                hold = past.get("hold") or (
                    "已取消，请核对" if journal == "已取消" else "提交记录待核对" if journal else ""
                )
                row = movie_state(
                    movie,
                    idx,
                    status,
                    pref,
                    hold,
                    self.today,
                    conflict,
                    time.time() - past.get("since", time.time()) > 86400,
                )
                row["released"] = bool(movie["date"] and movie["date"] <= self.today)
                movies.append(row)
                if row["review"] and not owned:
                    idx["issues"].append(
                        dict(item="", title=movie["title"], reason=" · ".join(row["reasons"]))
                    )
            output.append(series_state(meta, movies, pref, conflict))
        return output

    def scan(self, force=False, affected=None, automate=False, notify=None):
        self.transfer = bool(affected)
        previous = self.db.get("report", self.scope, {})
        before = previous.get("series", [])
        if not before:
            affected = None
        self.log("正在读取 Jellyfin 电影库")
        idx = self.source(confirm_drop=force and not automate)
        groups, conflicts = self.catalog(idx, before, force, affected)
        self.log("核对 MP 入库、订阅和下载状态")
        changed = self.evaluate(groups, idx, conflicts, affected or ())
        unchanged = [s for s in before if s["id"] not in groups]
        if affected:
            # Keep non-targeted series warnings on the review page.
            for s in unchanged:
                for m in s["movies"]:
                    if m.get("review") and not m["owned"]:
                        idx["issues"].append(
                            dict(item="", title=m["title"], reason=" · ".join(m["reasons"]))
                        )
            idx["issues"].extend(
                i
                for i in previous.get("issues", [])
                if i["title"].startswith("TMDB ") and i["title"][5:] not in {str(mid) for mid in affected}
            )
        series = ordered(changed + unchanged)
        self.check()
        snapshot = dict(count=idx["count"], pending=list(idx["pending"]), unresolved=idx["unresolved"])
        report = dict(
            series=series,
            time=self.now.strftime("%Y-%m-%d %H:%M:%S"),
            total=idx["count"],
            cache=self.cache,
            issues=idx["issues"],
        )
        self.db.put_many(
            [
                ("snapshot", self.scope, snapshot),
                ("report", self.scope, report),
                ("history", self.scope, self.history),
                ("scope", self.key, self.scope),
                ("error", self.key, ""),
                ("drop", self.scope, None),
            ]
        )
        if notify and self.active():
            changes = difference(before, changed)
            if changes:
                notify("\n".join(changes))
        if automate and before:
            self.scheduled(report, idx, groups)
        counts = Counter(m["status"] for s in series for m in s["movies"])
        processed = Counter(row["message"] for row in self.results)
        self.log(
            f"完成 · 电影 {idx['count']} 条 · 系列 {len(series)} · 命中缓存 {self.cache} · "
            f"新增订阅 {processed['新增']} · 待核对 {len(idx['issues'])} 项 · "
            + "，".join(f"{k} {v}" for k, v in counts.items())
        )
        return report

    def require(self, cid):
        if self.db.get("error", self.key) or self.db.get("scope", self.key) != self.scope:
            raise Refusal("服务或范围已变化，请先成功扫描")
        report = self.db.get("report", self.scope, {})
        for series in report.get("series", []):
            if series["id"] == cid:
                return report, series
        raise Refusal("没有该系列，请重新扫描")

    def ticket(self, kind, series, **data):
        token = secrets.token_urlsafe(24)
        self.db.put(
            "ticket",
            token,
            dict(kind=kind, scope=self.scope, cid=series["id"], signature=identity(series), **data),
        )
        return token

    def open_ticket(self, kind, token):
        t = self.db.take("ticket", token, 600)
        report, series = self.require(t["cid"])
        if t["kind"] != kind or self.scope != t["scope"] or identity(series) != t["signature"]:
            raise Refusal("预览内容已变动，请重新确认")
        return t, report, series

    def flag(self, cid, mid, key, value):
        report, series = self.require(cid)
        prefs = self.prefs.setdefault(str(cid), {})
        if mid:
            row = next((m for m in series["movies"] if m["id"] == mid), None)
            if not row:
                raise Refusal("电影不属于当前系列")
            if key == "ignored":
                ignored = set(prefs.get("ignored_movies", []))
                (ignored.add if value else ignored.discard)(str(mid))
                prefs["ignored_movies"] = sorted(ignored)
            elif key == "resume" and value and row["held"]:
                self.db.mark([mid], "已解除")
                self.history[str(mid)] = {"checked_history": True}
                self.db.put("history", self.scope, self.history)
                # A manual release of a hold must never trigger an automatic retry.
                prefs["automatic"] = False
            else:
                raise Refusal("请选择可操作的电影")
        elif key in ("follow", "ignored", "automatic", "synced"):
            if value and (key == "synced" or (key == "automatic" and self.cfg["auto"] is not True)):
                raise Refusal("请先启用对应功能并核对授权")
            prefs[key] = value
        else:
            raise Refusal("未知操作")
        self.db.put("choices", self.scope, self.prefs)
        if mid or key == "ignored":
            self.scan()
        else:
            series[key] = value
            self.db.put("report", self.scope, report)
        return dict(message="已更新")

    def fix(self, item, mid):
        report = self.db.get("report", self.scope, {})
        if not item or not any(x["item"] == item for x in report.get("issues", [])):
            raise Refusal("请先从待核对清单选择条目")
        if self.mp.detail(mid)["id"] != mid:
            raise Refusal("未确认 TMDB 电影 ID")
        self.prefs.setdefault("overrides", {})[item] = mid
        self.db.put("choices", self.scope, self.prefs)
        self.scan()
        return dict(message="匹配已保存到本插件")

    def preview(self, cid, ids):
        _, series = self.require(cid)
        rows = [m for m in series["movies"] if m["id"] in ids and m["available"]]
        if not rows or len(rows) != len(ids):
            raise Refusal("所选电影的状态已变化，请重新选择")
        settings = self.mp.settings()
        return dict(
            token=self.ticket("subscribe", series, ids=ids, settings=settings),
            movies=rows,
            settings=settings,
        )

    def gate(self, series, movie, settings):
        cfg = self.cfg
        if cfg["auto"] is not True or not series["automatic"]:
            return "未授权自动补全"
        if series["ignored"] or series["review"] or not movie["available"]:
            return "系列或影片待核对"
        if series["owned"] < cfg["min_owned"] or series["owned"] * 100 < cfg["percent"] * series["total"]:
            return "收藏数量或比例未达标"
        problem = resources(settings, cfg["free"])
        if problem:
            return problem
        if not self.mp.released(movie["id"]):
            return "未确认数字版或实体版已发行"
        return ""

    def submit(self, series, movie, expected=None):
        mid = movie["id"]
        auto = expected is None
        if self.db.get("error", self.key):
            raise Refusal("请先完成全库核对")
        if not movie["available"] or series["ignored"]:
            raise Refusal("不在可补清单")
        if auto and self.db.spent(self.today) >= self.cfg["limit"]:
            raise Refusal("已达今日自动订阅上限")
        # Repeat the decision under the instance lock. Never trust UI flags.
        settings = self.mp.settings()
        if not auto and expected != settings:
            raise Refusal("普通订阅配置已变化，请重新预览")
        idx = self.source(local=False)
        if auto:
            fresh_owned = sum(m["released"] and m["id"] in idx["owned"] for m in series["movies"])
            reason = self.gate(dict(series, owned=fresh_owned), movie, settings)
            if reason:
                raise Refusal(reason)
        state = self.mp.status([movie])[mid]
        if not auto and state.get("historical") and self.history.get(str(mid), {}).get("checked_history"):
            state = dict(state, uncertain="")
        current = movie_state(
            movie, idx, state, self.prefs.get(str(series["id"]), {}), "", self.today, "", False
        )
        if not current["available"]:
            raise Refusal(current["status"])
        if mid in self.db.holds():
            raise Refusal("已有操作，请核对")
        self.check()
        day = datetime.now(getattr(self.mp, "zone", None)).date().isoformat()
        seq = self.db.reserve(mid, day, self.cfg["limit"] if auto else None)
        sid = ""
        result = "结果待确认"
        try:
            sid = self.mp.subscribe(movie)
        except pilot.AlreadySubscribed as exc:
            sid, result = exc.sid, "已存在"
        except Exception:
            # A lost response must not result in a second POST.
            pass
        try:
            after = self.mp.status([movie])[mid]
            if after["subscribed"]:
                if result != "已存在":
                    if sid and str(after.get("sid")) == str(sid):
                        result = "新增"
                    elif after.get("sid"):
                        result = "已存在"
                sid = after.get("sid") or sid
            elif after.get("downloading") or after.get("pending"):
                result = "已在处理"
        except Exception:
            pass
        self.db.finish(seq, result, sid)
        return result

    def batch(self, series, rows, settings=None):
        for movie in rows:
            self.check()
            try:
                message = self.submit(series, movie, settings)
            except Refusal as exc:
                message = str(exc)
            except Exception as exc:
                message = "复核失败 · " + type(exc).__name__
            if settings is None:
                movie["auto_reason"] = message
            if message in (
                "新增",
                "已存在",
                "已在处理",
                "结果待确认",
                "已收录",
                "下载中",
                "已订阅",
                "待入库",
            ):
                label = {"新增": "已订阅", "已存在": "已订阅", "已收录": "已入库，待刷新"}.get(
                    message, message
                )
                movie.update(available=False, status=label, reasons=[label], held=message == "结果待确认")
                series["available"] = sum(m["available"] for m in series["movies"])
            self.results.append(dict(title=movie["title"], message=message))
            self.db.put("results", self.scope, self.results)
            self.log(f"TMDB {movie['id']} · {message}")

    def subscribe(self, token, ids):
        t, report, series = self.open_ticket("subscribe", token)
        if not ids or not set(ids) <= set(t["ids"]):
            raise Refusal("只能提交预览中的电影")
        self.batch(series, [m for m in series["movies"] if m["id"] in ids], t["settings"])
        self.db.put("report", self.scope, report)
        summary = Counter(row["message"] for row in self.results)
        self.log("订阅复核完成 · " + "，".join(f"{k} {v}" for k, v in summary.items()))
        return dict(message=f"已处理 {len(self.results)} 部，请查看结果", results=self.results)

    def box(self, series, idx, bind="", choices=None, apply=False, expected=None):
        if series.get("conflict"):
            raise Refusal("系列归属冲突，暂不写入合集")
        if self.cfg["sync"] is not True:
            raise Refusal("合集同步未启用")
        self.check()
        key = f"{self.jf.server_id}/{series['id']}"
        state = self.db.get("boxes", key, {})

        def save(value):
            self.db.put("boxes", key, value)

        movies = [dict(m, items=idx["owned"].get(m["id"], [])) for m in series["movies"] if m["owned"]]
        if any(not m["items"] for m in movies):
            raise Refusal("电影库存已变化，请刷新后重新预览")
        data = dict(series, movies=movies)
        plan = jelly.sync(self.jf, data, state, save, bind=bind, choices=choices)
        digest = identity([plan, [[i["Id"] for i in m["items"]] for m in movies]])
        if not apply:
            if not plan["blocked"]:
                plan["token"] = self.ticket("sync", series, plan=digest, bind=bind, choices=choices)
            return plan
        if expected and digest != expected:
            raise Refusal("合集或版本发生变化，请重新预览")
        if expected is None and not state.get("box_id"):
            raise Refusal("需要先预览并绑定合集")
        if plan["blocked"]:
            return plan
        self.check()
        return jelly.sync(self.jf, data, state, save, apply=True, bind=bind, choices=choices)

    def apply_box(self, token):
        t, report, series = self.open_ticket("sync", token)
        result = self.box(series, self.source(False), t["bind"], t["choices"], True, t["plan"])
        if not result["blocked"]:
            self.prefs.setdefault(str(series["id"]), {})["synced"] = True
            series["synced"] = True
            self.db.put_many([("choices", self.scope, self.prefs), ("report", self.scope, report)])
        return result

    def scheduled(self, report, idx, groups):
        for s in report["series"]:
            if s["id"] not in groups or s["ignored"]:
                continue
            if not self.transfer and self.cfg["auto"] is True and s["automatic"]:
                self.batch(s, [m for m in s["movies"] if m["available"]])
            if self.cfg["sync"] is True and s["synced"]:
                try:
                    message = self.box(s, idx, apply=True)["message"]
                except Exception as exc:
                    message = "合集待核对 · " + type(exc).__name__
                self.results.append(dict(title=s["name"], message=message))
        if self.results:
            self.db.put_many([("results", self.scope, self.results), ("report", self.scope, report)])

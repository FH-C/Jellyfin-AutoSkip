import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

TITLES = {
    0: r"op\d*|opening|intro|片[头頭]曲?|オープニング",
    4: r"ed\d*|ending|end credits|credits|outro|片尾曲?|エンディング",
}
VIDEO = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".webm", ".strm"}


def valid(kind, start, end, duration):
    return (0 <= start < end <= duration and 20 <= end-start <= (180 if kind == 0 else 300)
            and (end <= min(600, duration/2) if kind == 0 else start >= max(duration-480, duration/2)))


def chapters(info, duration):
    found = {}
    for chapter in info.get("chapters", []):
        title = chapter.get("tags", {}).get("title", "").strip()
        for kind, pattern in TITLES.items():
            if re.fullmatch(pattern, title, re.I):
                a, b = float(chapter["start_time"]), float(chapter["end_time"])
                if valid(kind, a, b, duration):
                    found[kind] = [a, b]
    return found


def source(path, hosts):
    if path.suffix.lower() != ".strm":
        return str(path), []
    url = path.read_text("utf-8-sig").strip()
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or parsed.hostname not in hosts
            or parsed.username or len(url.splitlines()) != 1):
        raise ValueError("STRM 地址不在许可范围")
    return url, ["-protocol_whitelist", "http,https,tcp,tls", "-rw_timeout", "15000000"]


def run(*args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, timeout=120).stdout


def fingerprint(raw):
    import numpy as np
    # Average overlapping spectra over 250 ms and compare adjacent windows.
    samples = np.frombuffer(raw, dtype="<i2")
    if len(samples) < 4000:
        return np.empty((0, 32), dtype="float32")
    samples = np.lib.stride_tricks.sliding_window_view(samples, 400)[::200]
    spectrum = abs(np.fft.rfft(samples*np.hanning(400), axis=-1))
    bands = spectrum[:, 4:164].reshape(-1, 32, 5).mean(axis=2)
    bands = np.lib.stride_tricks.sliding_window_view(bands, 9, axis=0).mean(axis=2)
    change = np.log1p(bands[10:]) - np.log1p(bands[:-10])
    change -= change.mean(axis=1, keepdims=True)
    norm = np.linalg.norm(change, axis=1, keepdims=True)
    return (change / np.maximum(norm, 0.5)).astype("float32")


def match(left, right, kind):
    import numpy as np
    a, b = left[str(kind)][::10], right[str(kind)]
    if min(len(a), len(b)) < 81:
        return
    # Vote for offsets using similar frames, then verify sustained agreement.
    votes = np.zeros(len(a)*10+len(b), dtype=int)
    for i in range(0, len(a), 128):
        x, y = np.where(np.einsum("ik,jk->ij", a[i:i+128], b) > .82)
        np.add.at(votes, (x+i)*10-y+len(b), 1)
    best = None
    for index in votes.argsort()[-6:]:
        if votes[index] < 24:
            continue
        offset = int(index)-len(b)
        x = max((offset+9)//10, 0)
        y = x*10-offset
        size = min(len(a)-x, (len(b)-y+9)//10)
        if size < 80:
            continue
        score = (a[x:x+size]*b[y:y+size*10:10]).sum(axis=1)
        good = np.convolve(score > .65, np.ones(12), "valid") >= 8
        edges = np.flatnonzero(np.diff(np.r_[False, good, False]))
        for s, e in edges.reshape(-1, 2):
            end = int(e)+11
            quality = float(score[s:end].mean())
            if quality < .72:
                continue
            times = []
            for item, pos in ((left, x), (right, y)):
                base = item["base"][str(kind)]
                start_time = base+pos/(4 if item is left else 40)+int(s)/4
                end_time = base+pos/(4 if item is left else 40)+end/4
                if not valid(kind, start_time, end_time, item["duration"]):
                    break
                times.append([start_time, end_time])
            if len(times) == 2 and (not best or end-s > best[0]):
                best = (end-s, times)
    return best and best[1]


def _silent(message):
    pass


def failure(exc):
    # Never stringify subprocess exceptions: their arguments can contain signed URLs.
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"{exc.cmd[0]} 超时（{exc.timeout} 秒）"
    if isinstance(exc, subprocess.CalledProcessError):
        label = f"{exc.cmd[0]} 退出码 {exc.returncode}"
        for marker, detail in ((b"permission denied", "无读取权限"),
                               (b"no such file", "文件不存在"),
                               (b"invalid data found", "媒体格式无效或数据不完整"),
                               (b"input/output error", "存储读写错误"),
                               (b"403 forbidden", "远端拒绝访问")):
            if marker in (exc.stderr or b"").lower():
                return f"{label}（{detail}）"
        return label
    if isinstance(exc, FileNotFoundError) and exc.filename in ("ffmpeg", "ffprobe"):
        return f"未找到 {exc.filename}，请检查容器 PATH"
    if isinstance(exc, OSError):
        return f"{type(exc).__name__} {exc.strerror or ''}"
    if isinstance(exc, ModuleNotFoundError):
        return f"缺少依赖 {exc.name}"
    if isinstance(exc, ValueError) and exc.args == ("STRM 地址不在许可范围",):
        return exc.args[0]
    return type(exc).__name__


def inspect(path, hosts, cache, audio, progress=_silent):
    import numpy as np
    url, options = source(path, hosts)
    stat = path.stat()
    token = hashlib.sha256(str((url, stat.st_size, stat.st_mtime_ns, audio)).encode()).hexdigest()
    file = cache / (token+".npz")
    if file.exists():
        progress("命中文件缓存")
        with np.load(file, allow_pickle=False) as data:
            return {**json.loads(str(data["meta"])), **{k: data[k] for k in ("0", "4") if k in data}}
    progress("ffprobe 读取章节和时长")
    info = json.loads(run("ffprobe", "-v", "error", *options, "-show_chapters",
                          "-show_entries", "format=duration", "-of", "json", url))
    duration = float(info["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError
    marks = chapters(info, duration)
    base = {"0": 0, "4": max(duration/2, duration-480)}
    meta = dict(duration=duration, base=base, marks={str(k): v for k, v in marks.items()})
    frames = {}
    if audio:
        for k, start in base.items():
            if k in meta["marks"] and audio != "reference":
                continue
            length = min(duration/2, 600) if k == "0" else duration-start
            progress(f"ffmpeg 提取{'片头' if k == '0' else '片尾'}音频指纹，范围 {start:.1f}–{start+length:.1f} 秒")
            raw = run("ffmpeg", "-nostdin", "-v", "error", *options, "-ss", str(start),
                      "-i", url, "-t", str(length), "-map", "0:a:0", "-ac", "1",
                      "-ar", "8000", "-f", "s16le", "-")
            frames[k] = fingerprint(raw)
    tmp = file.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, meta=json.dumps(meta), **frames)
    tmp.replace(file)
    return {**meta, **frames}


_NUM = r"(?:\d{1,5}|[零〇一二两三四五六七八九十百千]{1,8})"
_STANDARD = re.compile(r"s(\d{1,3})[ ._-]*e(\d+)", re.I)
_LOCAL = re.compile(rf"(?:第\s*({_NUM})\s*季[ ._-]*)?第\s*({_NUM})\s*[集话話回]")
_SHORT = re.compile(r"^()ep?[ ._-]*(\d{1,5})(?!\d)", re.I)
_SEASON = re.compile(rf"(?:(?:season|s)[ ._-]*(\d+)|第\s*({_NUM})\s*季)", re.I)


def number(text):
    text = text.translate(str.maketrans("零〇一二两三四五六七八九", "001223456789"))
    if text.isdecimal():
        return int(text)
    total, pending, last = 0, "", 10000
    for char in text:
        if char.isdecimal():
            pending += char
            continue
        unit = {"十": 10, "百": 100, "千": 1000}[char]
        if unit >= last or int(pending or 1) > 9:
            raise ValueError
        total += int(pending or 1) * unit
        pending, last = "", unit
    return total + int(pending or 0)


def episode_key(path):
    stem = path.stem
    code = _STANDARD.search(stem) or _LOCAL.search(stem) or _SHORT.search(stem)
    if not code:
        return None, None
    folder = _SEASON.fullmatch(path.parent.name)
    season = code[1] or (next(filter(None, folder.groups())) if folder else "1")
    title = stem[:code.start()].strip(" ._-【】[]").casefold()
    try:
        return (title, number(season)), number(code[2])
    except ValueError:
        return None, None


def groups(root, strm):
    seasons = {}
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in {"@eaDir", "#recycle", ".AppleDouble"}]
        for name in sorted(names):
            path = Path(folder) / name
            ext = path.suffix.lower()
            if name.startswith("._") or ext not in VIDEO or (ext == ".strm" and not strm):
                continue
            key, episode = episode_key(path)
            parent = path.parent
            # Flatten only episode-specific folders underneath a season directory.
            if (parent != root and key and key[0] and _STANDARD.search(path.stem)
                    and _SEASON.fullmatch(parent.parent.name)
                    and episode_key(parent / (parent.name + ".mkv")) == (key, episode)):
                parent = parent.parent
            seasons.setdefault((parent, key), []).append((path, episode))
    for group in seasons.values():
        group.sort(key=lambda pair: pair[1] or 0)
        yield group


def publish(path, marks, cache, preview, reason="未识别片段"):
    out = path.with_suffix(".edl")
    owner = cache / (hashlib.sha256(str(out).encode()).hexdigest()+".json")
    record = json.loads(owner.read_text()) if owner.exists() else {}
    existing = out.exists()
    if out.is_symlink() or (existing and (record.get("path") != str(path)
                            or out.read_bytes() != record["text"].encode())):
        return "保留已有 EDL"
    if not marks:
        return reason if not existing else "需复核旧 EDL"
    data = "".join(f"{a:.3f} {b:.3f} {k}\n" for k, (a, b) in sorted(marks.items()))
    if existing and data == record["text"]:
        return "未变化"
    if preview:
        return "预览"
    if existing:
        import tempfile
        with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
            tmp.write(data.encode())
        try:
            os.chmod(tmp.name, out.stat().st_mode & 0o777)
            os.replace(tmp.name, out)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    else:
        with out.open("x") as f:
            f.write(data)
    owner.write_text(json.dumps(dict(path=str(path), text=data)))
    return "已写入"


def _read_items(group, config, cache, stopped, progress):
    hosts = {h.strip().lower() for h in config["hosts"].split(",")}
    for index, (path, episode) in enumerate(group, 1):
        if stopped():
            return
        try:
            prefix = f"组内 {index}/{len(group)} · {path.name} · "
            item = inspect(path, hosts, cache, config["audio"] and episode is not None,
                           lambda stage: progress(prefix + stage))
            yield path, episode, item, ""
        except Exception as exc:
            yield path, episode, None, "读取失败 "+failure(exc)


def _detect(group, config, cache, stopped, progress=_silent, retried=None):
    items = []
    retried = retried or {}
    pending = [(p, ep) for p, ep in group if p not in retried]
    loaded = dict(retried)
    for path, _, item, error in _read_items(pending, config, cache, stopped, progress):
        loaded[path] = (item, error)
    if stopped():
        return
    for path, episode in group:
        item, error = loaded[path]
        if error:
            yield path, error, {}
        else:
            items.append((path, episode, item))
    for i, (path, ep, item) in enumerate(items):
        if stopped():
            return
        marks = item["marks"]
        attempted = False
        for k in ("0", "4"):
            if k not in item or k in marks:
                continue
            neighbors = [row for row in items[max(0, i-3):i]+items[i+1:i+4] if row[1] != ep]
            if not any(k in ref for _, _, ref in neighbors):
                # Chapter-tagged neighbors normally skip decoding. Load one reference on demand.
                for ref_path, _, ref in sorted(neighbors, key=lambda row: abs(row[1]-ep)):
                    if stopped():
                        return
                    if k not in ref["marks"]:
                        continue
                    progress(f"补提章节对照指纹 · {ref_path.name}")
                    hosts = {h.strip().lower() for h in config["hosts"].split(",")}
                    try:
                        extra = inspect(ref_path, hosts, cache, "reference", progress)
                    except Exception as exc:
                        progress(f"对照读取失败 · {ref_path.name} · {failure(exc)}")
                        continue
                    ref.update({key: extra[key] for key in ("0", "4") if key in extra})
                    if k in ref:
                        break
            for other_path, other_ep, other in neighbors:
                if other_ep == ep or k not in other:
                    continue
                if stopped():
                    return
                progress(f"组内 {i+1}/{len(items)} · {path.name} · 匹配{'片头' if k == '0' else '片尾'}，对照 {other_path.name}")
                attempted = True
                result = match(item, other, int(k))
                if result:
                    marks[k] = result[0]
                    break
        if marks:
            reason = ""
        elif not config["audio"]:
            reason = "无有效章节，音频匹配已关闭"
        elif ep is None:
            reason = "未识别集号且无有效章节"
        elif not any(other_ep != ep for _, other_ep in group):
            reason = "等待同季其他集"
        elif not attempted:
            reason = "补提后仍无可用对照指纹"
        else:
            reason = "未匹配到重复音频"
        yield path, reason, marks


def analyze(group, config, cache, stopped, progress=_silent):
    # A new episode invalidates the season results, but individual spectra are reused.
    signature = hashlib.sha256(str((config["audio"], config["hosts"])).encode())
    # Older reports omit the episode classification and the reason for empty results.
    legacy = signature.copy()
    signature.update(b"episode-v2")
    available = []
    for path, episode in group:
        try:
            stat = path.stat()
        except OSError as exc:
            yield path, "无法读取文件状态 "+failure(exc), {}
            continue
        available.append((path, episode))
        identity = str((path, stat.st_size, stat.st_mtime_ns)).encode()
        legacy.update(identity)
        signature.update(identity)
        signature.update(str(episode).encode())
    group = available
    if not group or stopped():
        return
    report = cache / ("season-"+signature.hexdigest()+".json")
    old = cache / ("season-"+legacy.hexdigest()+".json")
    results = None
    if report.exists():
        results = [(Path(p), reason, m) for p, reason, m in json.loads(report.read_text())]
    elif old.exists() and all(re.search(r"s\d{1,3}e\d+", p.name, re.I) for p, _ in group):
        rows = json.loads(old.read_text())
        if all(m for _, m in rows):
            results = [(Path(p), "", m) for p, m in rows]
    if results and any(reason == "邻近集无可用音频指纹" for _, reason, _ in results):
        progress("旧结果缺少对照指纹，尝试从带章节的邻集补提")
        results = None
    # Keep partial reports separate so older releases cannot mistake them for complete ones.
    partial = report.with_suffix(".partial.json")
    retried = {}
    if results is not None:
        progress(f"命中整组缓存，共 {len(group)} 个文件")
    elif partial.exists():
        saved = {Path(p): (reason, marks) for p, reason, marks in json.loads(partial.read_text())}
        pending = [(p, ep) for p, ep in group if p not in saved]
        progress(f"命中 {len(saved)} 个文件的匹配结果，仅重试 {len(pending)} 个读取失败项")
        for path, _, item, error in _read_items(pending, config, cache, stopped, progress):
            retried[path] = (item, error)
        if stopped():
            return
        if all(error for _, error in retried.values()):
            results = [(p, *saved[p]) if p in saved else (p, retried[p][1], {}) for p, _ in group]
        else:
            progress("此前失败的文件已恢复，更新同组匹配结果")
    if results is None:
        results = list(_detect(group, config, cache, stopped, progress, retried))
        if stopped():
            return
        good = [(str(p), reason, m) for p, reason, m in results if not reason.startswith("读取失败")]
        if len(results) == len(group) and good:
            target = report if len(good) == len(group) else partial
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(good))
            tmp.replace(target)
            if target == report:
                partial.unlink(missing_ok=True)
            else:
                progress(f"已缓存 {len(good)}/{len(group)} 个文件的匹配结果，下次仅重试读取失败项")
    for path, reason, marks in results:
        if stopped():
            return
        try:
            status = (reason if reason.startswith("读取失败")
                      else publish(path, marks, cache, config["preview"], reason))
        except Exception as exc:
            status = "写入失败 "+failure(exc)
        yield path, status, marks

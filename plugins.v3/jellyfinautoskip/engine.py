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
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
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
        return f"{exc.cmd[0]} 退出码 {exc.returncode}"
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
            if k in meta["marks"]:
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


def groups(root, strm):
    for folder, _, names in os.walk(root):
        seasons = {}
        for name in sorted(names):
            path = Path(folder) / name
            ext = path.suffix.lower()
            if ext not in VIDEO or (ext == ".strm" and not strm):
                continue
            code = re.search(r"s(\d{1,3})e(\d+)", name, re.I)
            key = (name[:code.start()].casefold(), int(code[1])) if code else None
            seasons.setdefault(key, []).append((path, int(code[2]) if code else None))
        yield from seasons.values()


def publish(path, marks, cache, preview):
    out = path.with_suffix(".edl")
    owner = cache / (hashlib.sha256(str(out).encode()).hexdigest()+".json")
    record = json.loads(owner.read_text()) if owner.exists() else {}
    existing = out.exists()
    if out.is_symlink() or (existing and (record.get("path") != str(path)
                            or out.read_bytes() != record["text"].encode())):
        return "保留已有 EDL"
    if not marks:
        return "等待匹配" if not existing else "需复核旧 EDL"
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


def _detect(group, config, cache, stopped, progress=_silent):
    hosts = {h.strip().lower() for h in config["hosts"].split(",")}
    items = []
    for index, (path, episode) in enumerate(group, 1):
        if stopped():
            return
        try:
            prefix = f"组内 {index}/{len(group)} · {path.name} · "
            item = inspect(path, hosts, cache, config["audio"] and episode is not None,
                           lambda stage: progress(prefix + stage))
            items.append((path, episode, item))
        except Exception as exc:
            yield path, "读取失败 "+failure(exc), {}
    for i, (path, ep, item) in enumerate(items):
        if stopped():
            return
        marks = item["marks"]
        for k in ("0", "4"):
            if k not in item or k in marks:
                continue
            for other_path, other_ep, other in items[max(0, i-3):i]+items[i+1:i+4]:
                if other_ep == ep or k not in other:
                    continue
                if stopped():
                    return
                progress(f"组内 {i+1}/{len(items)} · {path.name} · 匹配{'片头' if k == '0' else '片尾'}，对照 {other_path.name}")
                result = match(item, other, int(k))
                if result:
                    marks[k] = result[0]
                    break
        yield path, "", marks


def analyze(group, config, cache, stopped, progress=_silent):
    # A new episode invalidates the season results, but individual spectra are reused.
    signature = hashlib.sha256(str((config["audio"], config["hosts"])).encode())
    try:
        for path, _ in group:
            stat = path.stat()
            signature.update(str((path, stat.st_size, stat.st_mtime_ns)).encode())
    except OSError:
        yield path, "无法读取文件状态", {}
        return
    report = cache / ("season-"+signature.hexdigest()+".json")
    if report.exists():
        progress(f"命中整组缓存，共 {len(group)} 个文件")
        results = [(Path(p), "", m) for p, m in json.loads(report.read_text())]
    else:
        results = list(_detect(group, config, cache, stopped, progress))
        if stopped():
            return
        if len(results) == len(group) and all(not error for _, error, _ in results):
            tmp = report.with_suffix(".tmp")
            tmp.write_text(json.dumps([(str(p), m) for p, _, m in results]))
            tmp.replace(report)
    for path, error, marks in results:
        if stopped():
            return
        try:
            status = error or publish(path, marks, cache, config["preview"])
        except Exception as exc:
            status = "写入失败 "+failure(exc)
        yield path, status, marks

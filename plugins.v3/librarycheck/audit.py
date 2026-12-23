"""Read-only local media inspection. No remote URLs are sent to FFmpeg."""
import hashlib
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from .parts import classify
else:
    from parts import classify

VIDEO = {".mkv",".mp4",".avi",".mov",".ts",".m2ts",".m4v",".webm",".strm"}
SUB = {".srt",".ass",".ssa",".vtt",".sub",".idx",".sup",".smi"}
ZH = re.compile(r"简体|繁体|簡體|繁體|中文|中英|双语|中字|国语|國語|粤语|粵語|普通话|(?<![a-z])(?:zh|zho|chi|cmn|yue|chs|cht|chinese|mandarin|hans|hant)(?![a-z])", re.I)
CODE = re.compile(r"(?i)s(\d{1,3})[ ._-]*e(\d+)|第\s*(\d+)\s*[集话話]|^ep?(\d+)")
IGNORE = {"extras","trailers","featurettes","samples","subs","subtitles","special features","@eadir","#recycle"}


def files(root, errors):
    def failed(e):
        errors.append(str(e.filename))
    for folder, dirs, names in os.walk(root, onerror=failed):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x.casefold() not in IGNORE)
        subs = [Path(n) for n in names if not n.startswith(".") and Path(n).suffix.lower() in SUB]
        for subdir in ("Subs","subs","Subtitles","subtitles"):
            side = Path(folder)/subdir
            if side.is_dir() and not side.is_symlink():
                try:
                    subs.extend(x for x in side.iterdir() if x.suffix.lower() in SUB)
                except OSError as exc:
                    failed(exc)
        for name in sorted(names):
            path = Path(folder)/name
            if name.startswith(".") or path.suffix.lower() not in VIDEO:
                continue
            if re.search(r"(?i)(?:^|[ ._-])(trailer|sample|extras?|behindthescenes)$", path.stem):
                continue
            stem = path.stem.casefold()
            yield path, [s.name for s in subs if s.stem.casefold()==stem or
                         s.stem.casefold().startswith((stem+".",stem+"_",stem+"-"))]


def local_path(raw, mappings):
    if not raw or not raw.startswith("/"):
        return None
    path = Path(raw)
    for remote, local in mappings:
        if path.is_relative_to(remote):
            return local/path.relative_to(remote)
    return path


def metadata(streams, duration):
    def lang(s):
        tags = s.get("tags") or {}
        return " ".join(str(x or "") for x in (s.get("Language"),s.get("Title"),tags.get("language"),tags.get("title")))
    kinds = defaultdict(list)
    for stream in streams:
        if stream.get("disposition",{}).get("attached_pic") or stream.get("IsExternal"):
            continue
        kinds[(stream.get("Type") or stream.get("codec_type") or "").lower()].append(lang(stream))
    return dict(duration=float(duration or 0), video=bool(kinds["video"]), audio=bool(kinds["audio"]),
                zh_audio=any(ZH.search(x) for x in kinds["audio"]), subs=kinds["subtitle"])


def probe(path, deep, stopped):
    raw = subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file","-show_entries",
        "stream=codec_type:stream_disposition=attached_pic:stream_tags=language,title:format=duration",
        "-of","json",str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45, check=True)
    data = json.loads(raw.stdout)
    result = metadata(data.get("streams",[]), data.get("format",{}).get("duration"))
    if deep and result["video"] and result["duration"] > 0:
        for start in sorted({0, int(result["duration"]/2), max(0,int(result["duration"])-8)}):
            if stopped():
                raise InterruptedError
            cmd = ["ffmpeg","-nostdin","-v","error","-xerror","-protocol_whitelist","file",
                   "-threads","1","-ss",str(start),"-i",str(path),"-t","4","-map","0:v:0",
                   "-map","0:a:0?","-f","null","-"]
            subprocess.run(cmd, timeout=60, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result


def cached_probe(path, stat, cache, deep, stopped):
    key = hashlib.sha256(str((path,stat.st_size,stat.st_mtime_ns,deep)).encode()).hexdigest()
    target = cache/(key+".json")
    if target.exists():
        try:
            return json.loads(target.read_text()), True
        except ValueError:
            pass
    data = probe(path,deep,stopped)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(target)
    return data, False


def identity(path, item):
    if item.get("Type")=="Movie":
        movie = (item.get("ProviderIds") or {}).get("Tmdb")
        return ("电影",movie) if movie else None
    if item.get("SeriesId") and item.get("IndexNumber"):
        first = item["IndexNumber"]
        return ("剧集",item["SeriesId"],item.get("ParentIndexNumber"),first,
                item.get("IndexNumberEnd") or first,item.get("SeriesName") or path.parent.name)
    code = CODE.search(path.stem)
    if code:
        title = path.stem[:code.start()].strip(" ._-")
        season = re.fullmatch(r"(?:season\s*|s|第)(\d+)季?",path.parent.name,re.I)
        num = int(code[2] or code[3] or code[4])
        return ("剧集",str(path.parent/title),int(code[1] or (season[1] if season else 1)),num,num,title or path.parent.name)
    return None


def audit(roots, index, cache, mode, stopped, progress):
    issues = defaultdict(list)
    stats = Counter()
    seasons, copies, missing = defaultdict(set), defaultdict(list), defaultdict(list)
    visited = set()
    for root in roots:
        errors = []
        if not root.is_absolute() or not root.is_dir() or root == Path("/"):
            issues["目录不可用"].append(str(root))
            continue
        for path, side in files(root, errors):
            if stopped():
                raise InterruptedError
            if path in visited:
                continue
            visited.add(path)
            stats["文件"] += 1
            if len(visited)%50==1:
                progress(f"已检查 {len(visited)-1} 个文件 · {path.parent.name}")
            item = index.get(path,{})
            if not item and index:
                issues["本地有文件，索引未匹配"].append(str(path))
            key = identity(path,item)
            if key and key[0]=="剧集":
                _,series,season,first,last,title = key
                if season and 0 < first <= last < 10000 and last-first < 150:
                    seasons[series,season,title].update(range(first,last+1))
                    for n in range(first,last+1):
                        copies[series,season,n].append(path)
            elif key:
                copies[key].append(path)
            try:
                st = path.stat()
                if not st.st_size:
                    issues["空文件"].append(str(path))
                    continue
                info = metadata(item.get("MediaStreams") or [],(item.get("RunTimeTicks") or 0)/1e7)
                remote = path.suffix.lower()==".strm"
                if remote:
                    stats["STRM"] += 1
                    if not info["video"]:
                        issues["STRM 未验证"].append(str(path))
                        continue
                elif mode!="quick" or not all(info[k] for k in ("duration","video","audio")):
                    info, hit = cached_probe(path,st,cache,mode=="sample",stopped)
                    stats["缓存" if hit else "探测"] += 1
                else:
                    stats["索引"] += 1
                reasons = [label for k,label in (("video","无视频流"),("audio","无音轨"),("duration","无有效时长")) if not info[k]]
                if reasons:
                    issues["媒体流异常"].append("、".join(reasons)+" · "+str(path))
                if not any(ZH.search(x) for x in side+info["subs"]):
                    kind = "字幕语言待确认" if side or info["subs"] else (
                        "中文音轨，未发现字幕" if info["zh_audio"] else "未发现字幕或中文音轨标记")
                    missing[kind,path.parent].append(path.name)
                else:
                    stats["中文字幕"] += 1
            except InterruptedError:
                raise
            except subprocess.CalledProcessError as exc:
                label = "抽样解码失败" if exc.cmd[0]=="ffmpeg" else "FFprobe 无法读取"
                issues[label].append(str(path))
            except subprocess.TimeoutExpired:
                issues["读取超时"].append(str(path))
            except (OSError,ValueError) as exc:
                issues["文件或探测异常"].append(f"{type(exc).__name__} · {path}")
        issues["目录不可用"].extend(errors)
    for (_,season,title), nums in seasons.items():
        if min(nums)>1:
            stats["起始段"] += min(nums)-1
            issues["首集编号大于 1，可能为部分收藏或连续编号"].append(
                f"{title} · S{season:02} · 从第 {min(nums)} 集开始，前段未计入缺集")
        gaps = sorted(set(range(min(nums),max(nums)+1))-nums)
        if gaps:
            stats["疑似缺集"] += len(gaps)
            issues["疑似缺集"].append(f"{title} · S{season:02} · 缺 {ranges(gaps)}")
    groups = set()
    for paths in copies.values():
        if len(paths)>1:
            groups.add(tuple(sorted(map(str,paths))))
    for group in sorted(groups):
        titles = set()
        for name in group:
            stem = Path(name).stem
            code = CODE.search(stem)
            if code and code[1]:
                title = re.sub(r"[\W_]+", "", stem[:code.start()].casefold())
                if title:
                    titles.add(title)
        kind = "同集号但剧名不同，请核对刮削" if len(titles)>1 else classify(group)
        issues[kind].append(" ↔ ".join(group))
    stats["重复组"] = len(issues["疑似重复版本"])
    for (kind,folder), names in missing.items():
        stats[kind] += len(names)
        nums = [CODE.search(Path(n).stem) for n in names]
        if len(names)>1 and all(nums):
            detail = "集号 "+ranges(sorted({int(m[2] or m[3] or m[4]) for m in nums}))
        else:
            detail = "、".join(names)
        issues[kind].append(f"{folder} · {len(names)} 个 · {detail}")
    if index and visited and any(p in index for p in visited):
        for path in index.keys()-visited:
            if any(path.is_relative_to(r) for r in roots) and not path.exists() and path.suffix.lower() in VIDEO:
                issues["索引路径不存在"].append(str(path))
    return dict(stats=dict(stats),issues={k:sorted(v) for k,v in issues.items() if v})


def ranges(numbers):
    parts = []
    for n in numbers:
        if not parts or n > parts[-1][1]+1:
            parts.append([n,n])
        else:
            parts[-1][1] = n
    return "、".join(str(a) if a==b else f"{a}–{b}" for a,b in parts)

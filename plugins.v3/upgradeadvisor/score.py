"""Playback-oriented heuristics, not measurements of perceptual quality."""
import json
import re
import subprocess
from pathlib import Path
from collections import defaultdict
from statistics import median

if __package__:
    from .parts import part
else:
    from parts import part

ZH = re.compile(r"(?i)中文|[简繁簡]体|繁體|中英|国语|粤语|普通话|(?<![a-z])(?:zh|zho|chi|cmn|yue|chs|cht|chinese|mandarin|hans|hant)(?![a-z])")


def language(s):
    return bool(ZH.search(str(s.get("Language") or "")+" "+str(s.get("Title") or "")))


def sound(s):
    codec = (s.get("Codec") or "").lower()
    info = " ".join(str(s.get(k) or "") for k in ("AudioSpatialFormat","Profile","Title")).lower()
    channels = int(s.get("Channels") or 0)
    if re.search(r"atmos|全景[声聲]",info) or (codec=="eac3" and re.search(r"\bjoc\b",info)):
        if codec=="eac3":
            return 25,"DD+ Atmos"
        return (24,"TrueHD Atmos") if codec=="truehd" else (23,"Atmos")
    if re.search(r"dts[ .:-]*x\b",info):
        return 23,"DTS:X"
    label = {"truehd":"TrueHD","eac3":"DD+","ac3":"DD"}.get(codec,codec.upper() or "未知音轨")
    if channels >= 6:
        if codec=="truehd" or "dts-hd ma" in info:
            return 21,"TrueHD" if codec=="truehd" else "DTS-HD MA"
        return (19 if codec=="eac3" else 17),f"{label} {channels}ch"
    return (11 if channels>=2 else 7),f"{label} {channels or '?'}ch"


def evaluate(streams):
    video = [s for s in streams if s.get("Type")=="Video" and s.get("Width") and not s.get("IsAttachedPic")]
    audio = [s for s in streams if s.get("Type")=="Audio"]
    if not video or not audio:
        return None
    v = max(video,key=lambda x:x["Width"])
    w,h = v["Width"],v.get("Height") or 0
    pixels,res,target = ((35,"4K+",18) if w>=3700 or h>=2160 else
                         (28,"1080p",6) if w>=1900 or h>=1080 else
                         (19,"720p",3) if w>=1250 or h>=720 else (9,"SD",1.5))
    codec = (v.get("Codec") or "").lower()
    if codec in ("hevc","h265","av1","vp9"):
        target *= .7
    if (v.get("RealFrameRate") or 0)>45:
        target *= 1.4
    mbps = max(0,(v.get("BitRate") or 0)/1e6)
    density = round(5+15*min(1,mbps/target)) if mbps else 12
    vr = (v.get("VideoRangeType") or v.get("VideoRange") or "").lower()
    if "dovi" in vr or "dolbyvision" in vr:
        dynamic,label=15,"DV"
    elif "hdr10plus" in vr or "hdr10+" in vr:
        dynamic,label=14,"HDR10+"
    elif "hdr" in vr or "hlg" in vr:
        dynamic,label=12,"HDR"
    else:
        dynamic,label=7,"SDR" if vr=="sdr" else "动态范围未知"
    points,track = max(map(sound,audio))
    zh = {s["Type"] for s in streams if s.get("Type") in ("Audio","Subtitle") and language(s)}
    lang = 5 if zh else 2
    total = pixels+dynamic+density+points+lang
    tags = [res,label,codec.upper(),f"{mbps:.1f} Mbps" if mbps else "码率未知",track]
    tags += [name for key,name in (("Audio","中文音轨"),("Subtitle","中字")) if key in zh]
    tips = []
    if pixels<28:
        tips.append("优先找 1080p 以上片源")
    if mbps and mbps<.55*target:
        tips.append("码率偏低，先抽查暗场和运动画面")
    if points<17:
        tips.append("有多声道发行时可升级音轨")
    if not zh:
        tips.append("核对硬字幕或中文标记")
    return dict(score=total, tags=" · ".join(tags), parts=[pixels,dynamic,density,points,lang],
                zh=zh, tips=tips,known=bool(mbps and label!="动态范围未知"))


def probe(path):
    if not path.is_absolute() or path.suffix.lower() not in {".mkv",".mp4",".mov",".m4v",".avi",".ts",".m2ts",".webm"} or not path.is_file():
        raise ValueError("请选择可读取的本地视频绝对路径")
    raw = subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file","-show_streams",
                          "-show_format","-of","json",str(path)],check=True,timeout=45,
                         stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    data = json.loads(raw.stdout)
    streams = []
    for s in data["streams"]:
        if s.get("disposition",{}).get("attached_pic"):
            continue
        tags = s.get("tags") or {}
        side = str(s.get("side_data_list","")).lower()
        transfer = s.get("color_transfer")
        vr = ("DOVI" if "dovi" in side else "HDR10Plus" if "2094-40" in side else
              "HDR" if transfer in ("smpte2084","arib-std-b67") else "SDR" if transfer=="bt709" else "Unknown")
        rate = str(s.get("bit_rate") or tags.get("BPS") or tags.get("BPS-eng") or "")
        fps = str(s.get("avg_frame_rate","0/1")).split("/")
        streams.append(dict(Type=s["codec_type"].title(),Codec=s.get("codec_name"),Width=s.get("width"),
                            Height=s.get("height"),Channels=s.get("channels"),Language=tags.get("language"),
                            Profile=s.get("profile"),Title=tags.get("title"),VideoRangeType=vr,
                            RealFrameRate=float(fps[0])/max(1,float(fps[-1])),BitRate=int(rate) if rate.isdigit() else 0))
    result = evaluate(streams)
    if not result:
        raise ValueError("缺少有效音视频流")
    result.update(size=path.stat().st_size, seconds=float(data["format"].get("duration") or 0),part=part(path))
    return result


def compare(old,new,minimum):
    delta = new["score"]-old["score"]
    space = (new["size"]-old["size"])/2**30
    flags = []
    if old["part"]!=new["part"]:
        flags.append("分段不一致")
    if not min(old["seconds"],new["seconds"]) or abs(new["seconds"]-old["seconds"])>old["seconds"]*.03:
        flags.append("时长未知或差异超过 3%")
    if old["zh"]-new["zh"]:
        flags.append("可能丢失中文音轨或字幕")
    if any(new["parts"][i]<old["parts"][i] for i in (0,1,3)):
        flags.append("分辨率、动态范围或音效有降级")
    if not old["known"] or not new["known"]:
        flags.append("码率或动态范围未知")
    decision = "人工复核 · "+"、".join(flags) if flags else ("值得试播" if delta>=minimum else "建议保留现版")
    return f"{decision} · {delta:+d} 分 · 空间 {space:+.2f} GiB"


def summarize(items, threshold):
    by_title = defaultdict(list)
    missing = []
    files = split = 0
    for item in items:
        episode = item["Type"]=="Episode"
        title = (item.get("SeriesName") or item["Name"]) if episode else item["Name"]
        if episode:
            title += f" · S{item.get('ParentIndexNumber') or 0:02}"
        elif item.get("ProductionYear"):
            title += f" ({item['ProductionYear']})"
        result = evaluate(item.get("MediaStreams") or [])
        if not result:
            missing.append(title+" · "+Path(item["Path"]).name)
            continue
        files += 1
        n = item.get("IndexNumber") if episode else None
        segment = part(item["Path"])
        split += bool(segment)
        key = (item.get("SeriesId") if episode else item["Id"],title)
        by_title[key].append((result,n,segment))
    panels = defaultdict(list)
    for (_,title),rows in by_title.items():
        value = round(median(x["score"] for x,_,_ in rows))
        worst,n,segment = min(rows,key=lambda x:x[0]["score"])
        low = sum(x["score"]<threshold for x,_,_ in rows)
        group = ("优先复核" if value<threshold else "部分集数偏低" if low else
                 "高规格收藏" if value>=88 else "建议保留")
        prefix = f"{title} · {value} 分"
        if n is not None:
            prefix += f" · {len(rows)} 条，低于阈值 {low} 条 · 最低 E{n:02}" + (f" Part {segment}" if segment else "") + f" {worst['score']} 分"
        breakdown = " / ".join(map(str,worst["parts"]))
        text = prefix+" ｜ "+worst["tags"]+" ｜ "+breakdown
        if worst["tips"]:
            text += " ｜ "+"；".join(worst["tips"])
        panels[group].append((value,text))
    ordered = {k:[t for _,t in sorted(panels[k],reverse=k=="高规格收藏")]
               for k in ("优先复核","部分集数偏低","建议保留","高规格收藏") if panels[k]}
    if missing:
        ordered["资料不全，未评分"] = sorted(missing)
    return dict(files=files,split=split,titles=len(by_title),groups=ordered,threshold=threshold)

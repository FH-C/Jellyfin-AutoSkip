"""Local artwork only. Preview never writes to the media directory."""
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

VIDEO = {".mkv", ".mp4", ".mov", ".m4v", ".avi", ".ts", ".m2ts", ".webm"}
SEASON = re.compile(r"^(?:season[ ._-]*|s|第)(\d+)(?:季)?$", re.I)
POSTER = re.compile(r"^(?:poster|season(\d+)-poster)\.(?:jpe?g|png)$", re.I)


def scan(root):
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "@", "#")))
        parent = Path(folder)
        names = sorted(n for n in names if not n.startswith("."))
        posters = [parent/n for n in names if POSTER.fullmatch(n)]
        if not posters:
            continue
        seasons = {int(m[1]): parent/d for d in dirs if (m := SEASON.fullmatch(d))
                   and not (parent/d).is_symlink()}
        for poster in posters:
            if poster.is_symlink():
                continue
            number = POSTER.fullmatch(poster.name)[1]
            if number:
                location = seasons.get(int(number))
                if not location:
                    continue
            else:
                location = seasons[max(seasons)] if seasons else parent
            try:
                videos = [v for v in location.iterdir() if v.suffix.lower() in VIDEO
                          and not v.name.startswith(".") and not v.is_symlink() and v.is_file()
                          and not re.search(r"(?i)(?:^|[ ._-])(sample|trailer|extras?)(?:[ ._-]|$)", v.stem)]
                if videos:
                    yield poster, max(videos, key=lambda v: (v.stat().st_size, v.name))
            except OSError:
                continue


def probe(video):
    raw = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(video)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=40, check=True)
    return json.loads(raw.stdout)["streams"]


def labels(streams):
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    if not videos:
        raise ValueError("missing video")
    v = max(videos, key=lambda s: s.get("width", 0))
    w, h = v.get("width", 0), v.get("height", 0)
    tags = [next((tag for width, height, tag in [(7500, 4320, "8K"), (3700, 2160, "4K"),
            (1900, 1080, "FHD"), (1250, 720, "HD")] if w >= width or h >= height), "SD")]
    side = str(v.get("side_data_list", [])).lower()
    transfer = v.get("color_transfer")
    if "dovi" in side or v.get("codec_tag_string") in ("dvhe", "dvh1"):
        tags.append("DV")
    elif "2094-40" in side or "hdr10+" in side:
        tags.append("HDR10+")
    elif transfer in ("smpte2084", "arib-std-b67"):
        tags.append("HLG" if transfer == "arib-std-b67" else "HDR")
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    def sound(a):
        profile = " ".join(str(x or "") for x in (
            a.get("profile"), a.get("tags", {}).get("title"), a.get("codec_long_name"),
            a.get("side_data_list"))).lower()
        codec = a.get("codec_name")
        if (re.search(r"atmos|全景[声聲]", profile) or
                (codec == "eac3" and re.search(r"\bjoc\b", profile))):
            return 9 if codec == "eac3" else 8, {"truehd": "TrueHD", "eac3": "DD+"}.get(codec, "")
        if re.search(r"dts[ :_-]*x\b", profile):
            return 7, "DTS:X"
        if "dts-hd" in profile:
            return 6, "DTS-HD"
        return {"truehd": (6,"TrueHD"), "eac3": (5,"DD+"), "dts": (4,"DTS"),
                "ac3": (3,"DD")}.get(a.get("codec_name"), (0,""))
    rank, best = max(map(sound, audio), default=(0,""))
    if rank >= 8:
        tags.append("DOLBY ATMOS")
    if best:
        tags.append(best)
    for kind, label in (("audio","ZH"), ("subtitle","CC-ZH")):
        if any(s.get("codec_type") == kind and s.get("tags", {}).get("language","").lower()
               in ("zh","zho","chi","cmn","yue") for s in streams):
            tags.append(label)
    return tags


def render(data, tags, preview):
    with Image.open(io.BytesIO(data)) as source:
        fmt = source.format
        image = ImageOps.exif_transpose(source).convert("RGB")
    if preview:
        image.thumbnail((420, 630))
    w, h = image.size
    size = max(10, round(w*.047))
    overlay = Image.new("RGBA", image.size)
    pen = ImageDraw.Draw(overlay)
    font = ImageFont.load_default(size=size)
    pad, gap = round(size*.55), max(2, round(size*.19))
    if "DOLBY ATMOS" in tags:
        tags = [tag for tag in tags if tag != "DOLBY ATMOS"]
        right = w-int(w*.045)
        top = int(w*.05)
        left = right-round(5.2*size)
        pen.rounded_rectangle((left,top,right,top+size+2*pad), radius=round(size*.35),
                              fill=(10,17,28,236))
        for label, scale, offset, color in (("DOLBY",.70,.54,"#9FE9FF"),("ATMOS",.94,1.47,"white")):
            pen.text(((left+right)/2,top+size*offset), label, anchor="mm", fill=color,
                     font=ImageFont.load_default(size=max(7,round(size*scale))), stroke_width=size//32)
    for row, texts in enumerate(([tags[0]] + [x for x in tags if x in ("DV","HDR","HLG","HDR10+")],
                                 [x for x in tags[1:] if x not in ("DV","HDR","HLG","HDR10+")])):
        x = int(w*.045)
        y = int(w*.05) if not row else h-int(w*.05)-size-2*pad
        for i, text in enumerate(texts):
            width = round(pen.textlength(text, font=font)) + 2*pad
            if x+width > w*.97:
                break
            accent = not row and i == 0
            pen.rounded_rectangle((x,y,x+width,y+size+2*pad), radius=round(size*.35),
                                  fill=(255,201,79,252) if accent else (10,17,28,224))
            pen.text((x+width/2,y+pad+size/2), text, anchor="mm", font=font,
                     fill="#101721" if accent else "white", stroke_width=size//28)
            x += width+gap
    image.paste(overlay, mask=overlay.getchannel("A"))
    out = io.BytesIO()
    image.save(out, "JPEG" if preview else fmt, quality=90 if preview else 96)
    return out.getvalue()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        if path.exists():
            tmp.chmod(path.stat().st_mode & 0o777)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def process(poster, video, cache, mode, sample=False):
    key = digest(str(poster).encode())
    meta = cache/(key+".json")
    backup = cache/(key+".original")
    current = poster.read_bytes()
    state = json.loads(meta.read_text()) if meta.exists() else {}
    if state and digest(current) not in (state["output"], state["source"]):
        return "保留外部修改", [], ""
    original = backup.read_bytes() if state else current
    if state and digest(original) != state["source"]:
        raise ValueError("backup mismatch")
    if mode == "restore":
        if not state or original == current:
            return "无需恢复", [], ""
        atomic(poster, original)
        return "已恢复", [], ""
    stat = video.stat()
    token = digest(str(("atmos-v2",video,stat.st_size,stat.st_mtime_ns)).encode())
    info = cache/(token+".tags")
    if info.exists():
        tags = json.loads(info.read_text())
    else:
        tags = labels(probe(video))
        atomic(info, json.dumps(tags).encode())
    thumbnail = ""
    if sample is True or (sample == "atmos" and "DOLBY ATMOS" in tags):
        thumbnail = "data:image/jpeg;base64,"+base64.b64encode(render(original,tags,True)).decode()
    if mode != "apply":
        return "预览", tags, thumbnail
    if state and state["output"] == digest(current) and state["tags"] == tags:
        return "未变化", tags, thumbnail
    output = render(original,tags,False)
    if not state:
        atomic(backup, original)
    if poster.read_bytes() != current:
        return "保留外部修改", tags, thumbnail
    atomic(meta,json.dumps(dict(source=digest(original),output=digest(output),tags=tags)).encode())
    atomic(poster,output)
    return "已更新", tags, thumbnail

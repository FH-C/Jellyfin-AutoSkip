from pathlib import Path
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"plugins.v3/librarycheck"))
import audit
from library import inventory


def test_audit(tmp_path):
    cache = tmp_path/"cache"
    cache.mkdir()
    video = tmp_path/"剧.S01E01.mkv"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=32x32:rate=1",
                    "-f","lavfi","-i","anullsrc","-t","2","-c:v","mpeg4","-c:a","aac",str(video)],check=True)
    video.with_suffix(".zh-Hans.srt").write_text("subtitle")
    for name in ("剧.S01E03.mkv","剧.S01E03.1080p.mkv"):
        (tmp_path/name).write_bytes(video.read_bytes())
    (tmp_path/"empty.mp4").touch()
    (tmp_path/"bad.mp4").write_bytes(b"bad data")
    (tmp_path/"._bad.mp4").touch()
    (tmp_path/"link.strm").write_text("https://not-sent.invalid/abc?token=secret")
    def check():
        return audit.audit([tmp_path],{},cache,"sample",lambda:False,lambda text:None)
    result = check()
    assert result["stats"]["文件"] == 6
    assert result["stats"]["中文字幕"] == 1
    assert result["stats"]["疑似缺集"] == 1
    assert result["stats"]["重复组"] == 1
    assert len(result["issues"]["FFprobe 无法读取"]) == 1
    assert len(result["issues"]["空文件"]) == 1
    assert "secret" not in str(result)
    assert check()["stats"]["缓存"] == 3


def test_mapped_index(tmp_path):
    paths = [tmp_path/f"S01E{n}.mkv" for n in (1,3,4)]
    index = {}
    for n,path in zip((1,3,4),paths):
        path.write_bytes(b"a")
        index[path] = dict(Type="Episode",SeriesId="tv",SeriesName="test",IndexNumber=n,ParentIndexNumber=1,
                           IndexNumberEnd=2 if n==1 else n,RunTimeTicks=300000000,
                           MediaStreams=[dict(Type="Video"),dict(Type="Audio",Language="zho")])
    assert audit.local_path("/media/tv/m.mkv",[(Path("/media/tv"),tmp_path)])==tmp_path/"m.mkv"
    assert audit.local_path("/media/tv2/m.mkv",[(Path("/media/tv"),tmp_path)])!=tmp_path/"m.mkv"
    r = audit.audit([tmp_path],index,tmp_path,"quick",lambda:False,lambda s:None)
    assert not r["stats"].get("疑似缺集")
    assert r["stats"]["中文音轨，未发现字幕"]==3
    assert r["stats"]["索引"]==3


def test_index_paging():
    def fetch(route,**q):
        return dict(Items=[dict(Id=q["StartIndex"])],TotalRecordCount=3)
    assert len(list(inventory(fetch,lambda:False,lambda x:None)))==3


def test_offset_and_conflicting_titles(tmp_path):
    index = {}
    for name in ("Yes,Minister.S01E20.mkv","Yes,Prime.Minister.S01E20.mkv"):
        path = tmp_path/name
        path.write_bytes(b"a")
        index[path] = dict(Type="Episode", SeriesId="same", SeriesName="both", IndexNumber=20,
                           ParentIndexNumber=1, RunTimeTicks=123, MediaStreams=[dict(Type="Video"),dict(Type="Audio")])
    report = audit.audit([tmp_path],index,tmp_path,"quick",lambda:False,lambda msg:None)
    assert report["stats"]["起始段"]==19
    assert report["stats"].get("疑似缺集",0)==report["stats"]["重复组"]==0
    assert len(report["issues"]["同集号但剧名不同，请核对刮削"])==1

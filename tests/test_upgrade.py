import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"plugins.v3/upgradeadvisor"))
from score import evaluate, compare, summarize
from parts import classify, part


def test_splits():
    for a,b in [("part1","Part02"),("CD1","CD2"),("上","下"),("（上）","（下）")]:
        assert classify([f"剧 - S01E01-{n} - 第 1 集.mp4" for n in [a,b]]).startswith("已识别分段")
    assert classify(["剧-part1.mkv","剧-part01.mp4"]) == "疑似重复版本"
    assert classify(["剧-part1.mkv","剧.mkv"]) == "疑似重复版本"
    assert classify(["剧-pt1.mkv","剧-pt3.mkv"]).startswith("分段编号")
    assert part("The Departed.mkv")==""


def streams(width=3840,codec="eac3"):
    return [dict(Type="Video",Width=width,VideoRangeType="DOVIWithHDR10",BitRate=24000000,Codec="hevc"),
            dict(Type="Audio",Codec=codec,AudioSpatialFormat="DolbyAtmos",Channels=8),
            dict(Type="Subtitle",Language="chi")]


def test_score_and_compare():
    assert evaluate([]) is None
    new=dict(evaluate(streams()),seconds=3000,size=800,part="")
    old=dict(evaluate(streams(1280)),seconds=3000,size=500,part="")
    assert new["score"] == 100
    assert evaluate(streams(codec="truehd"))["score"]==99
    assert compare(old,new,10).startswith("值得试播")
    for change in [dict(part="1"),dict(seconds=4000),dict(zh=set()),dict(known=False)]:
        assert compare(old,dict(new,**change),10).startswith("人工复核")


def test_season():
    items = [dict(Type="Episode", IndexNumber=i, SeriesId="1", SeriesName="剧", ParentIndexNumber=1,
                  MediaStreams=streams(w),Path=f"/剧/S01E0{i}-part1.mkv")
             for i,w in enumerate([3840,3840,1280],1)]
    r=summarize(items,90)
    assert r["titles"]==1 and r["split"]==3
    assert "最低 E03" in r["groups"]["部分集数偏低"][0]

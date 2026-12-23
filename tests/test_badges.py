import sys
from pathlib import Path
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"plugins.v3/posterbadges"))
import badges


def test_badges(tmp_path, monkeypatch):
    sample = tmp_path/"Season 1"
    sample.mkdir()
    video = sample/"E01.mkv"
    video.touch()
    poster = tmp_path/"poster.jpg"
    Image.new("RGB",(600,900),"navy").save(poster)
    original = poster.read_bytes()
    assert list(badges.scan(tmp_path)) == [(poster,video)]
    streams = [dict(codec_type="video",width=3840,side_data_list=["DOVI configuration record"]),
               dict(codec_type="audio",codec_name="truehd"),
               dict(codec_type="subtitle",tags={"language":"chi"})]
    monkeypatch.setattr(badges,"probe",lambda video: streams)
    cache = tmp_path/"cache"
    cache.mkdir()
    state,tags,img = badges.process(poster,video,cache,"preview",True)
    assert tags == ["4K","DV","TrueHD","CC-ZH"] and img.startswith("data:image/jpeg")
    assert poster.read_bytes() == original
    assert badges.process(poster,video,cache,"apply")[0] == "已更新"
    assert poster.read_bytes() != original
    assert badges.process(poster,video,cache,"apply")[0] == "未变化"
    assert badges.process(poster,video,cache,"restore")[0] == "已恢复"
    assert poster.read_bytes() == original
    poster.write_bytes(b"user")
    assert badges.process(poster,video,cache,"apply")[0] == "保留外部修改"


def test_labels():
    streams = [dict(codec_type="video", width=3840, color_transfer="smpte2084"),
               dict(codec_type="audio", codec_name="eac3", profile="Dolby Digital Plus + Dolby Atmos")]
    assert badges.labels(streams) == ["4K","HDR","DOLBY ATMOS","DD+"]


def test_atmos_only_with_evidence():
    video = dict(codec_type="video", width=3840)
    for codec, title, label in [("truehd","杜比全景聲","TrueHD"), ("eac3","E-AC-3 JOC","DD+")]:
        track = dict(codec_type="audio", codec_name=codec, channels=8)
        assert badges.labels([video, track]) == ["4K", label]
        track["tags"] = {"title": title}
        tags = badges.labels([video, track])
        assert tags == ["4K", "DOLBY ATMOS", label]
        import io
        buf = io.BytesIO()
        Image.new("RGB",(600,900),"white").save(buf,"JPEG")
        result = Image.open(io.BytesIO(badges.render(buf.getvalue(),tags,True)))
        assert result.getpixel((315,42))[0] < 100

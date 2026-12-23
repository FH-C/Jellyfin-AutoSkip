import sys
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"plugins.v3/jellyfinautoskip"))
import engine


def test_chapters():
    info = {"chapters": [dict(start_time=a, end_time=b, tags=dict(title=t))
                         for a, b, t in [(1, 91, "OP"), (91, 300, "Part A"),
                                         (1000, 1090, "片尾曲"), (1090, 1100, "Preview")]]}
    assert engine.chapters(info, 1100) == {0: [1, 91], 4: [1000, 1090]}


def test_protection(tmp_path):
    p = tmp_path/"a.mkv"
    out = p.with_suffix(".edl")
    marks = {"0": [1, 35]}
    engine.publish(p, marks, tmp_path, True)
    assert not out.exists()
    engine.publish(p, marks, tmp_path, False)
    assert out.read_text() == "1.000 35.000 0\n"
    out.write_text("manual")
    engine.publish(p, marks, tmp_path, False)
    assert out.read_text() == "manual"


def test_local_and_strm(tmp_path):
    rng = np.random.default_rng(11)
    def noise(n):
        return rng.integers(-5000, 5000, n*8000, dtype=np.int16)
    op, ed = noise(26), noise(23)
    for i in (1, 2):
        data = noise(120)
        start = i*5*8000 + (860 if i == 2 else 0)
        data[start:start+len(op)] = op
        data[90*8000:90*8000+len(ed)] = ed
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", "8000",
                        "-ac", "1", "-i", "-", "-c:a", "flac", str(tmp_path/f"a.S01E0{i}.mkv")],
                       input=data.tobytes(), check=True)
    group, = engine.groups(tmp_path, False)
    cfg = dict(audio=True, preview=False, hosts="")
    logs = []
    results = list(engine.analyze(group, cfg, tmp_path, lambda: False, logs.append))
    for stage in ("ffprobe", "提取片头", "提取片尾", "匹配片头", "匹配片尾"):
        assert any(stage in line for line in logs)
    for i, (path, status, marks) in enumerate(results, 1):
        assert status == "已写入", results
        assert marks["4"] == pytest.approx([90, 113], abs=1.1)
        assert marks["0"] == pytest.approx([5*i, 5*i+26], abs=1.1)
    logs.clear()
    assert all(s == "未变化" for _, s, _ in engine.analyze(group, cfg, tmp_path, lambda: False, logs.append))
    assert logs == ["命中整组缓存，共 2 个文件"]
    for i, (path, _) in enumerate(group, 1):
        (tmp_path/f"鱿鱼游戏第{i:02d}集.mkv").hardlink_to(path)
    chinese = next(g for g in engine.groups(tmp_path, False) if g[0][0].name.startswith("鱿鱼游戏"))
    assert len(chinese) == 2
    for path, status, marks in engine.analyze(chinese, cfg, tmp_path, lambda: False):
        assert status == "已写入" and set(marks) == {"0", "4"}
        assert path.with_suffix(".edl").is_file()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path))
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        p = tmp_path/"remote.strm"
        p.write_text(f"http://127.0.0.1:{server.server_port}/a.S01E01.mkv")
        with pytest.raises(ValueError):
            engine.source(p, set())
        assert engine.inspect(p, {"127.0.0.1"}, tmp_path, True)["duration"] == pytest.approx(120)
    finally:
        server.shutdown()
        server.server_close()


def test_unrelated_audio():
    rng = np.random.default_rng(19)
    def sample():
        return {"0": engine.fingerprint(rng.integers(-1000, 1000, 320000, dtype=np.int16).tobytes()),
                "duration": 120, "base": {"0": 0}}
    assert engine.match(sample(), sample(), 0) is None


def test_failure_hides_signed_urls():
    cmd = ["ffmpeg", "-i", "https://host/video?token=secret"]
    assert engine.failure(subprocess.CalledProcessError(1, cmd)) == "ffmpeg 退出码 1"
    assert engine.failure(subprocess.TimeoutExpired(cmd, 120)) == "ffmpeg 超时（120 秒）"


def test_chinese_groups(tmp_path):
    for name in ("鱿鱼游戏第09集.mp4", "鱿鱼游戏 - 第2集.mkv", "鱿鱼游戏第十话.mp4",
                 "鱿鱼游戏第二季第九集.mp4", "另一部第09集.mp4", "鱿鱼游戏第十一話.strm"):
        (tmp_path/name).touch()
    groups = list(engine.groups(tmp_path, True))
    assert sorted([n for _, n in g] for g in groups) == [[2, 9, 10, 11], [9], [9]]
    assert engine.episode_key(Path("Season 02/剧名 第十二集.mkv")) == (("剧名", 2), 12)
    assert engine.episode_key(Path("剧名 S02E03 - 第十五集.mkv")) == (("剧名", 2), 3)
    assert engine.episode_key(Path("电影.2024.1080p.mkv")) == (None, None)


def test_reasons_and_legacy_cache(tmp_path, monkeypatch):
    import hashlib
    import json
    cfg = dict(audio=True, hosts="", preview=True)
    a = tmp_path/"鱿鱼游戏第09集.mp4"
    a.touch()
    sig = hashlib.sha256(str((True, "")).encode())
    sig.update(str((a, 0, a.stat().st_mtime_ns)).encode())
    (tmp_path/f"season-{sig.hexdigest()}.json").write_text(json.dumps([[str(a), {}]]))
    def fake(path, hosts, cache, audio, progress):
        return {"marks": {}, "0": [], "4": []}
    monkeypatch.setattr(engine, "inspect", fake)
    def scan():
        return {p.name: state for g in engine.groups(tmp_path, False)
                for p, state, _ in engine.analyze(g, cfg, tmp_path, lambda: False)}
    assert scan()[a.name] == "等待同季其他集"
    assert scan()[a.name] == "等待同季其他集"
    (tmp_path/"鱿鱼游戏第九集.mkv").touch()
    assert scan()[a.name] == "等待同季其他集"
    (tmp_path/"鱿鱼游戏第10集.mp4").touch()
    (tmp_path/"未知.mp4").touch()
    assert scan()[a.name] == "未匹配到重复音频"
    assert scan()["未知.mp4"] == "未识别集号且无有效章节"
    cfg["audio"] = False
    assert scan()[a.name] == "无有效章节，音频匹配已关闭"


def test_partial_preview_to_write_and_recovery(tmp_path, monkeypatch):
    group = [(tmp_path/f"Show.S02E{i:02}.mkv", i) for i in range(1, 48)]
    for path, _ in group:
        path.touch()
    bad = group[10][0]
    reads, comparisons = [], []
    broken = True

    def inspect(path, *args):
        reads.append(path)
        if path == bad and broken:
            raise subprocess.CalledProcessError(1, ["ffprobe"])
        return {"marks": {}, "0": path, "4": path}

    def match(left, right, kind):
        comparisons.append(kind)
        if kind == 0 and left["0"] == group[0][0]:
            return ([5, 35], [6, 36])

    monkeypatch.setattr(engine, "inspect", inspect)
    monkeypatch.setattr(engine, "match", match)

    def scan(preview):
        cfg = dict(audio=True, hosts="", preview=preview)
        reads.clear()
        comparisons.clear()
        return {p: status for p, status, _ in engine.analyze(group, cfg, tmp_path, lambda: False)}

    assert scan(True)[group[0][0]] == "预览"
    assert comparisons and not list(tmp_path.glob("*.edl"))
    states = scan(False)
    assert reads == [bad] and not comparisons
    assert states[bad].startswith("读取失败")
    assert states[group[1][0]] == "未匹配到重复音频"
    assert group[0][0].with_suffix(".edl").read_text() == "5.000 35.000 0\n"
    broken = False
    assert scan(False)[bad] == "未匹配到重复音频"
    assert comparisons and reads.count(bad) == 1
    assert scan(False)[group[0][0]] == "未变化"
    assert not comparisons and not reads


def test_missing_file_does_not_block_siblings(tmp_path, monkeypatch):
    ok = tmp_path/"ok.mkv"
    ok.touch()
    missing = tmp_path/"missing.mkv"
    monkeypatch.setattr(engine, "inspect", lambda *args: {"marks": {"0": [0, 60]}})
    cfg = dict(audio=True, hosts="", preview=False)
    result = list(engine.analyze([(missing, 1), (ok, 2)], cfg, tmp_path, lambda: False))
    assert result[0][1].startswith("无法读取文件状态")
    assert result[1][1] == "已写入"


def test_library_layouts(tmp_path):
    season = tmp_path/"s4"
    season.mkdir()
    for name in ("第1集.mp4", "EP02.HD1080p.mp4", "E11.220117.中字1080p.mp4",
                 "._最后生还者 - S01E01.mkv", "剧名.S04E08.mp4"):
        (season/name).touch()
    for episode in (9, 10):
        stem = f"剧名.S04E{episode:02}.HD1080P"
        (season/stem).mkdir()
        (season/stem/(stem+".mp4")).touch()
    assert sorted([e for _, e in g] for g in engine.groups(tmp_path, False)) == [[1, 2, 11], [8, 9, 10]]
    assert engine.episode_key(season/"EP02.HD1080p.mp4") == (("", 4), 2)


def test_chapter_reference(tmp_path, monkeypatch):
    group = [(tmp_path/f"Show.S01E{i:02}.mkv", i) for i in (1, 2)]
    for path, _ in group:
        path.touch()
    calls = []

    def inspect(path, hosts, cache, audio, progress):
        calls.append(audio)
        if path == group[0][0]:
            return {"marks": {}, "0": [], "4": []}
        ref = {"marks": {"0": [0, 60], "4": [900, 970]}}
        if audio == "reference":
            ref.update({"0": [], "4": []})
        return ref

    monkeypatch.setattr(engine, "inspect", inspect)
    monkeypatch.setattr(engine, "match", lambda a, b, k: ([5, 65], [0, 60]) if k == 0 else None)
    cfg = dict(audio=True, hosts="", preview=True)
    rows = list(engine.analyze(group, cfg, tmp_path, lambda: False))
    assert calls == [True, True, "reference"]
    assert rows[0][2] == {"0": [5, 65]}
    assert rows[1][2] == {"0": [0, 60], "4": [900, 970]}


def test_probe_error_redaction():
    error = subprocess.CalledProcessError(1, ["ffprobe"], stderr=b"token=secret: Permission denied")
    assert engine.failure(error) == "ffprobe 退出码 1（无读取权限）"

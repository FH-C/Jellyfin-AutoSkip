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

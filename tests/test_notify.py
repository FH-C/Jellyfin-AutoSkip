import io
import json
from pathlib import Path
import sys
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"plugins.v3/jellyfinautoskip"))
import jellyfin

SERVERS = {"family": {"host": "http://localhost:8096/jf/", "apikey": "test-key"}}


class Fake:
    def __init__(self, state="Idle"):
        self.state = state
        self.calls = []

    def open(self, req, timeout):
        assert req.get_header("X-emby-token") == "test-key"
        assert "test-key" not in req.full_url
        self.calls.append((req.method, req.full_url))
        return io.BytesIO(json.dumps([
            {"Key": "RefreshLibrary", "State": "Idle"},
            {"Key": "TaskExtractMediaSegments", "State": self.state, "Id": "a"*32}
        ]).encode())


def test_target():
    client = Fake()
    assert jellyfin.submit("", SERVERS, client)[0]
    assert client.calls == [("GET", "http://localhost:8096/jf/ScheduledTasks"),
                            ("POST", "http://localhost:8096/jf/ScheduledTasks/Running/"+"a"*32)]
    assert not jellyfin.submit("", {**SERVERS, "second": {}}, client)[0]
    assert not jellyfin.submit("missing", SERVERS, client)[0]
    assert len(client.calls) == 2


def test_retry(tmp_path, monkeypatch):
    client = Fake("Running")
    monkeypatch.setattr(jellyfin, "servers", lambda: SERVERS)
    monkeypatch.setattr(jellyfin, "build_opener", lambda *args: client)
    cfg = dict(sync=True, preview=False, server="")
    pending = tmp_path/"pending"
    assert not jellyfin.sync(cfg, pending)
    pending.touch()
    assert not jellyfin.sync(dict(cfg, preview=True), pending)
    assert not jellyfin.sync(dict(cfg, sync=False), pending)
    assert not client.calls
    assert "重试" in jellyfin.sync(cfg, pending)
    assert pending.exists() and len(client.calls) == 1
    client.state = "Idle"
    assert "已请求" in jellyfin.sync(cfg, pending)
    assert not pending.exists() and len(client.calls) == 3
    assert not jellyfin.sync(cfg, pending)


def test_redact(tmp_path, monkeypatch):
    def fail():
        raise HTTPError("secret", 403, "secret", {}, None)
    monkeypatch.setattr(jellyfin, "servers", fail)
    pending = tmp_path/"pending"
    pending.touch()
    result = jellyfin.sync(dict(sync=True, preview=False, server=""), pending)
    assert "403" in result and "secret" not in result and pending.exists()

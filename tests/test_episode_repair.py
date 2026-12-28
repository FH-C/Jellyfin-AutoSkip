"""使用合成数据离线测试剧集补全的身份核对和写入范围。"""

import importlib
import sys
import types
from hashlib import sha256
from pathlib import Path

import pytest

package = types.ModuleType("episode_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "plugins.v3/episodeartwork")]
sys.modules["episode_test"] = package
repair = importlib.import_module("episode_test.repair")
ui = importlib.import_module("episode_test.ui")


class Catalog:
    def __init__(self, item):
        self.episode = item
        self.refreshed = []

    @staticmethod
    def series(_):
        return "30"

    @staticmethod
    def season(series, season):
        return {2: {"id": 3002, "name": "新的旅程", "runtime": 30, "still_path": "/test.jpg"}}

    def item(self, key):
        return self.episode

    def inventory(self):
        yield self.episode

    def refresh(self, key, title):
        self.refreshed.append((key, title))


@pytest.fixture
def sample(tmp_path):
    video = tmp_path / "shows" / "测试 S01E02.mp4"
    video.parent.mkdir()
    video.write_bytes(b"video")
    video.with_suffix(".nfo").write_bytes(
        b"<episodedetails><title>Episode 2</title><season>1</season><episode>2</episode></episodedetails>"
    )
    item = {
        "Id": "a" * 32,
        "Path": "/tv/" + video.name,
        "Type": "Episode",
        "SeriesId": "b" * 32,
        "Name": "第 2 集",
        "ProviderIds": {"Tmdb": "3002"},
        "SeriesName": "测试",
        "RunTimeTicks": 30 * 600_000_000,
        "IndexNumber": 2,
        "ParentIndexNumber": 1,
    }
    cfg = {**ui.DEFAULTS, "roots": str(video.parent), "mapping": "/tv => " + str(video.parent)}
    return cfg, Catalog(item), tmp_path / "backups", video


@pytest.mark.parametrize(
    "fields",
    [
        {"ProviderIds": {"Tmdb": "111"}},
        {"IndexNumber": 4},
        {"ParentIndexNumber": 2},
        {"RunTimeTicks": 55 * 600_000_000},
        {"IndexNumberEnd": 3},
        {"Name": "Test S01E33"},
        {"ProviderIds": {}, "RunTimeTicks": None},
        {"IndexNumber": 0},
    ],
)
def test_reject_dubious_matches(sample, fields):
    cfg, source, backup, video = sample
    source.episode.update(fields)
    result = repair.run(cfg, source, backup, True)
    assert result["counts"]["frames" if source.episode.get("RunTimeTicks") else "errors"] == 1
    assert result["counts"]["titles"] == 0
    assert not backup.exists() and not source.refreshed


def test_scan(sample):
    cfg, source, backup, video = sample
    result = repair.run(cfg, source, backup, True)
    assert result["counts"]["titles"] == result["counts"]["official"] == 1
    assert not backup.exists() and not source.refreshed
    target = {"id": source.episode["Id"], "picture": "none"}
    nfo = video.with_suffix(".nfo")
    original = nfo.read_bytes()
    result = repair.run(cfg, source, backup, False, [target])
    assert result["counts"]["titles"] == 1
    assert nfo.read_bytes() == original.replace(b"Episode 2", "新的旅程".encode())
    assert (backup / (sha256(original).hexdigest() + ".nfo")).read_bytes() == original
    assert repair.run(cfg, source, backup, False, [target])["counts"]["titles"] == 0
    assert source.refreshed == [(target["id"], True)]


def test_no_external_file(sample, tmp_path):
    cfg, source, backup, video = sample
    scope = repair.Scope(cfg)
    assert scope.locate(source.episode) == video
    assert scope.locate({**source.episode, "Path": "/tv/../shows/" + video.name}) is None
    video.unlink()
    external = tmp_path / "outside.mp4"
    external.write_bytes(b"separate")
    video.symlink_to(external)
    assert scope.locate(source.episode) is None


def test_guard(sample):
    cfg, source, backup, video = sample
    source.episode["LockData"] = True
    assert repair.run(cfg, source, backup, False)["counts"]["skipped"] == 1
    source.episode["LockData"] = False
    video.with_suffix(".mkv").write_bytes(b"second")
    assert repair.run(cfg, source, backup, False)["counts"]["skipped"] == 1
    video.with_suffix(".mkv").unlink()
    source.episode["ImageTags"] = {"Primary": "cover"}
    assert repair.run(cfg, source, backup, False, [{"id": "1", "digest": "0" * 64}])["counts"]["errors"] == 1
    assert not backup.exists() and not source.refreshed


def test_segmented_media(sample):
    cfg, source, backup, video = sample
    first = video.with_name("测试 S01E02-part1.mp4")
    second = video.with_name("测试 S01E02-Part02.mp4")
    video.rename(first)
    second.write_bytes(b"other")
    source.episode["Path"] = "/tv/" + first.name
    source.episode["MediaSources"] = [
        {"Protocol": "File", "Path": "/tv/" + name, "RunTimeTicks": 90_000_000}
        for name in (first.name, second.name, second.name, "测试 S01E03-part2.mp4", "other S01E02-part2.mp4")
    ]
    result = repair.run(cfg, source, backup, True)
    assert result["counts"]["frames"] == 2 and result["counts"]["titles"] == 0
    assert result["counts"]["official"] == 0
    source.episode["ImageTags"] = {"Primary": "found"}
    assert repair.run(cfg, source, backup, True)["counts"]["frames"] == 1
    second.with_suffix(".jpg").write_bytes(b"original")
    assert repair.run(cfg, source, backup, True)["counts"]["frames"] == 0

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


def test_chinese_scope_and_edition(sample):
    cfg, source, backup, video = sample
    nfo = video.with_suffix(".nfo")
    nfo.unlink()
    source.episode.update(Name="Sample Show S01E28 第3期纯享下集 风起", ImageTags={"Primary": "found"})
    source.season = lambda *_: {2: {"id": 3002, "name": "第3期（四）另一集", "runtime": 30}}
    assert repair.run(cfg, source, backup, False)["episodes"] == 0
    cfg["chinese_roots"] = str(video.parent)
    assert repair.run(cfg, source, backup, True)["counts"]["titles"] == 1
    assert not nfo.exists() and not source.refreshed
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 1
    assert "<title>第3期纯享下集 风起</title>" in nfo.read_text()
    assert "<episode>2</episode>" in nfo.read_text()
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 0
    assert len(source.refreshed) == 1


def test_chinese_uses_local_identity(sample):
    cfg, source, backup, video = sample
    cfg["chinese_roots"] = str(video.parent)
    source.episode.update(Name="Sample S01E41 第3期（一）风起 远航", ImageTags={"Primary": "found"})
    source.season = lambda *_: {2: {"id": 3002, "name": "第3期（一）风起", "runtime": 30}}
    nfo = video.with_suffix(".nfo")
    old = nfo.read_bytes()
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 0
    assert nfo.read_bytes() == old
    nfo.unlink()
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 1
    assert "<title>第3期（一）风起</title>" in nfo.read_text()


@pytest.mark.parametrize(
    "change",
    [
        {"Name": "Sample S02E22 第3期（一）远航"},
        {"IndexNumber": 3},
        {"SeriesName": "其他"},
        {"LockData": True},
        {"Name": "A级计划"},
        {"Name": "Sample S01E22"},
        {"MediaSources": [{}, {}]},
        {"Name": "Sample S01E22 其他英文章节"},
    ],
)
def test_keep_uncertain_chinese_names(sample, change):
    cfg, source, backup, video = sample
    cfg["chinese_roots"] = str(video.parent)
    source.episode.update(Name="Sample S01E22 第3期（一）风起", ImageTags={"Primary": "found"})
    source.episode.update(change)
    nfo = video.with_suffix(".nfo")
    nfo.unlink()
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 0
    assert not nfo.exists()


def test_only_explicit_prelude(sample):
    cfg, source, backup, video = sample
    cfg["chinese_roots"] = str(video.parent)
    new = video.with_name("测试 - S01E00.mp4")
    video.rename(new)
    source.episode.update(Name="Sample S01E01", IndexNumber=0, Path="/tv/" + new.name)
    target = {"id": source.episode["Id"], "picture": "none"}
    assert repair.run(cfg, source, backup, False, [target])["counts"]["titles"] == 0
    target["confirmed_prelude"] = True
    assert repair.run(cfg, source, backup, False, [target])["counts"]["titles"] == 1
    assert "<title>先导片</title>" in new.with_suffix(".nfo").read_text()


def test_release_needs_plot_and_season(sample):
    cfg, source, backup, video = sample
    cfg["chinese_roots"] = str(video.parent)
    new = video.parent / "s1" / "EP02.HD1080p.mp4"
    new.parent.mkdir()
    video.rename(new)
    nfo = new.with_suffix(".nfo")
    nfo.write_bytes(video.with_suffix(".nfo").read_bytes().replace(b"Episode 2", new.stem.encode()))
    plot = "这一集剧情内容用于同时核对视频、原始文件和中文来源信息。"
    source.episode.update(
        Name=new.stem, Path="/tv/s1/" + new.name, ProviderIds={}, ImageTags={"Primary": "a"}
    )
    source.season = lambda *_: {2: {"id": 3002, "name": "新的旅程", "runtime": 30, "overview": plot}}
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 0
    source.episode.update(Overview=plot)
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 1
    assert "<title>新的旅程</title>" in nfo.read_text()


def test_chinese_skip_english_source(sample):
    cfg, source, backup, video = sample
    cfg["chinese_roots"] = str(video.parent)
    source.season = lambda *_: {2: {"id": 3002, "name": "Journey", "runtime": 30}}
    assert repair.run(cfg, source, backup, False)["counts"]["titles"] == 0
    assert b"Episode 2" in video.with_suffix(".nfo").read_bytes()


def test_chinese_movie_only_by_explicit_request(sample):
    cfg, source, backup, video = sample
    imdb = "tt0000045"
    source.episode.update(
        Type="Movie",
        Name="A Story",
        ProductionYear=2020,
        ProviderIds={"Tmdb": "23", "Imdb": imdb},
        ImageTags={"Primary": "found"},
    )
    movie = {
        "title": "海湾",
        "id": 84,
        "release_date": "2020-01-01",
        "runtime": 30,
        "imdb_id": imdb,
        "production_countries": [{"iso_3166_1": "CN"}],
    }
    source.movie = lambda _: movie
    nfo = video.with_suffix(".nfo")
    raw = (
        b"<movie><title>A Story</title><tmdbid>23</tmdbid><imdbid>tt0000045</imdbid>"
        b'<uniqueid type="tmdb">23</uniqueid><country>China</country><year>2020</year></movie>'
    )
    nfo.write_bytes(raw)
    target = {
        "id": source.episode["Id"],
        "picture": "none",
        "digest": sha256(raw).hexdigest(),
        "movie_tmdb": "84",
    }
    assert repair.run(cfg, source, backup, False, [target])["counts"]["skipped"] == 1
    cfg["chinese_roots"] = str(video.parent)
    assert repair.run(cfg, source, backup, False, [target])["counts"]["skipped"] == 1
    target["correct_movie_id"] = True
    for field, value in [
        ("id", 7),
        ("imdb_id", "tt0000046"),
        ("release_date", "2021-01-01"),
        ("runtime", 3),
        ("production_countries", []),
        ("title", "Story"),
    ]:
        old = movie[field]
        movie[field] = value
        assert repair.run(cfg, source, backup, False, [target])["counts"]["skipped"] == 1
        movie[field] = old
    assert repair.run(cfg, source, backup, True, [target])["counts"]["titles"] == 1
    assert nfo.read_bytes() == raw
    assert repair.run(cfg, source, backup, False, [target])["counts"]["titles"] == 1
    assert nfo.read_bytes() == raw.replace(b"A Story", "海湾".encode()).replace(b">23<", b">84<")
    assert (backup / (target["digest"] + ".nfo")).read_bytes() == raw
    assert not source.refreshed

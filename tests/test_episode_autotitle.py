"""使用临时媒体文件核对中文标题匹配、分段和自动写入保护。"""

import importlib
import sys
import types
from hashlib import sha256
from pathlib import Path

import pytest

package = types.ModuleType("auto_title_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "plugins.v3/episodeartwork")]
sys.modules[package.__name__] = package
auto = importlib.import_module(package.__name__ + ".autotitle")


class Catalog:
    def __init__(self):
        self.record = {"id": 702, "name": "新的起点", "runtime": 30}
        self.country = "CN"
        self.embeds = {}
        self.film = {
            "id": 74,
            "title": "春天的风",
            "imdb_id": "tt0000074",
            "release_date": "2020-01-01",
            "runtime": 30,
            "production_countries": [{"iso_3166_1": "CN"}],
        }

    def series(self, key):
        return "11"

    def tv(self, tmdb):
        return {"id": 11, "origin_country": [self.country]}

    def movie(self, tmdb):
        assert tmdb == "74"
        return self.film

    def season(self, series, season):
        assert (series, season) == ("11", 1)
        return {2: self.record}

    def embedded(self, path):
        return self.embeds.get(path, "")


@pytest.fixture
def sample(tmp_path):
    video = tmp_path / "节目 S01E02.mkv"
    video.write_bytes(b"segment")
    cfg = {"roots": str(tmp_path), "mapping": "", "chinese_roots": str(tmp_path)}
    scope = auto.repair.Scope(cfg)
    scope.mixed = []
    scope.movies = []
    source = Catalog()
    item = {
        "Type": "Episode",
        "Path": str(video),
        "SeriesName": "节目",
        "SeriesId": "a" * 32,
        "IndexNumber": 2,
        "ParentIndexNumber": 1,
        "Name": "Episode 2",
        "RunTimeTicks": 30 * 600_000_000,
        "ProviderIds": {},
    }

    def run(preview=False, stopped=lambda: False):
        return auto.process(item, cfg, source, scope, tmp_path / "backup", preview, stopped)

    return item, source, scope, video, run


def episode(video, title, more=""):
    path = video.with_suffix(".nfo")
    path.write_text(
        "<episodedetails><episode>2</episode><season>1</season><title>"
        + title
        + "</title>"
        + more
        + "</episodedetails>"
    )
    return path


def test_automatic_title_and_sync(sample):
    item, source, scope, video, run = sample
    item["Name"] = "A New Start"
    nfo = episode(video, item["Name"], "<plot>保留原文</plot>")
    raw = nfo.read_bytes()
    assert run(True)["status"] == "ready"
    assert nfo.read_bytes() == raw
    assert run()["status"] == "updated"
    assert nfo.read_bytes() == raw.replace(b"A New Start", "新的起点".encode())
    assert (video.parent / "backup" / (sha256(raw).hexdigest() + ".nfo")).read_bytes() == raw
    assert run()["status"] == "sync"
    item["Name"] = "新的起点"
    assert run()["status"] == "keep"


def test_recognise_edition(sample):
    item, source, scope, video, run = sample
    item["Name"] = "Weekly Show S01E21 第3期纯享下集 旅行开始"
    nfo = episode(video, item["Name"])
    for name in ("第2期纯享下集 误配", "第3期下集 误配", "第3期纯享上集 误配", "第3期（一）误配"):
        source.record["name"] = name
        assert run(True)["title"] == "第3期纯享下集 旅行开始"
    source.record["name"] = "第3期纯享下集 准确匹配"
    assert run(True)["title"] == source.record["name"]
    source.record["runtime"] = 70
    assert run()["title"] == "第3期纯享下集 旅行开始"
    assert "<episode>2</episode>" in nfo.read_text()


def test_fallback_local_title_after_source_failure(sample):
    item, source, scope, video, run = sample

    def offline(*args):
        raise OSError

    source.season = offline
    assert run()["status"] == "retry"
    source.embeds[video] = "Weekly Show S01E12 第3期（上）早安"
    assert run()["title"] == "第3期（上）早安"


def test_refuse_nfo_mismatch(sample):
    item, source, scope, video, run = sample
    item["ProviderIds"] = {"Tmdb": "702"}
    nfo = episode(video, "A Journey", '<uniqueid type="tmdb">819</uniqueid>')
    assert run()["status"] == "review"
    nfo = episode(video, "原有中文")
    nfo.write_bytes(nfo.read_bytes().replace(b">2<", b">3<"))
    assert run()["status"] == "review"
    nfo = episode(video, "English", "<lockdata>true</lockdata>")
    assert run()["status"] == "keep"
    assert "English" in nfo.read_text()


@pytest.mark.parametrize(
    "fields",
    [
        {"Name": "A级节目"},
        {"Name": "2020"},
        {"Name": "第3集"},
        {"Name": "Weekly S02E13 第3期 误配"},
        {"IndexNumber": 3},
        {"ProviderIds": {"Tmdb": "700"}},
        {"RunTimeTicks": 55 * 600_000_000},
        {"IndexNumberEnd": 3},
        {"LockData": True},
        {"LockedFields": ["Name"]},
    ],
)
def test_no_ambiguous_writes(sample, fields):
    item, source, scope, video, run = sample
    item.update(fields)
    assert run()["status"] in ("keep", "review")
    assert not video.with_suffix(".nfo").exists()


def test_mixed_and_outside(sample):
    item, source, scope, video, run = sample
    scope.chinese = []
    assert run()["status"] == "keep"
    scope.mixed = [video.parent]
    source.country = "JP"
    assert run()["status"] == "keep"
    source.country = "CN"
    assert run(True)["status"] == "ready"
    video.with_suffix(".mp4").write_bytes(b"second")
    assert run()["status"] == "keep"


def test_respect_stop_before_commit(sample):
    item, source, scope, video, run = sample
    state = iter([False, False, True])
    with pytest.raises(InterruptedError):
        run(stopped=lambda: next(state))
    assert not video.with_suffix(".nfo").exists()


def parts(item, video):
    first = video.with_name("节目 S01E02-part1.mkv")
    second = video.with_name("节目 S01E02-part2.mkv")
    video.rename(first)
    second.write_bytes(b"other")
    item.update(Path=str(first), MediaSources=[{"Path": str(p), "Protocol": "File"} for p in (first, second)])
    return first, second


def test_joined_parts(sample):
    item, source, scope, video, run = sample
    a, b = parts(item, video)
    source.embeds = {a: "Program S01E06 第2期纯享上集 一起出发", b: "Program S01E07 第2期纯享下集 一起到达"}
    assert run(True)["title"] == "第2期纯享（共2段）"
    assert run()["status"] == "updated"
    assert a.with_suffix(".nfo").read_bytes() == b.with_suffix(".nfo").read_bytes()
    assert a.read_bytes() == b"segment" and b.read_bytes() == b"other"
    assert run()["status"] == "sync"


def test_persist_verified_prelude(sample):
    item, source, scope, video, run = sample
    item["Name"] = "先导片：团聚与重逢"
    a, b = parts(item, video)
    assert run()["status"] == "updated"
    assert all(item["Name"] in p.with_suffix(".nfo").read_text() for p in (a, b))


def test_incompatible_or_missing_parts(sample):
    item, source, scope, video, run = sample
    a, b = parts(item, video)
    source.embeds = {a: "节目 第3期上集 旅行", b: "第4期下集 到达"}
    assert run()["status"] == "review"
    source.embeds = {a: "第3期上集 出发", b: "第4期下集 到达"}
    assert run()["status"] == "review"
    source.embeds = {a: "第3期上集 出发", b: "第3期上集 到达"}
    assert run()["status"] == "review"
    assert not a.with_suffix(".nfo").exists()
    item["MediaSources"] = []
    assert run()["title"] == "第3期上集 出发"


def test_part_preflight(sample):
    item, source, scope, video, run = sample
    a, b = parts(item, video)
    source.embeds = {a: "Program S01E01 先导1：南国", b: "Program S01E02 先导2：北方"}
    episode(b, "Episode 4")
    assert run()["status"] == "review"
    assert not a.with_suffix(".nfo").exists()


def movie(item, scope, video):
    scope.movies = [video.parent]
    item.update(
        Type="Movie",
        Name="Winds of Spring",
        ProductionYear=2020,
        ProviderIds={"Tmdb": "74", "Imdb": "tt0000074"},
    )


def test_cn_movie_english_nfo(sample):
    item, source, scope, video, run = sample
    movie(item, scope, video)
    nfo = video.with_suffix(".nfo")
    raw = "<movie><title>Winds of Spring</title><year>2020</year><tmdbid>74</tmdbid><imdbid>tt0000074</imdbid></movie>"
    nfo.write_text(raw)
    assert run(True)["status"] == "ready"
    assert run()["status"] == "updated"
    assert nfo.read_text() == raw.replace("Winds of Spring", "春天的风")


@pytest.mark.parametrize(
    "fields",
    [
        {"production_countries": [{"iso_3166_1": "US"}]},
        {"runtime": 50},
        {"imdb_id": "tt0000011"},
        {"id": 775},
        {"release_date": "2021-01-01"},
    ],
)
def test_movie_guard(sample, fields):
    item, source, scope, video, run = sample
    movie(item, scope, video)
    source.film.update(fields)
    assert run()["status"] in ("keep", "review")
    assert not video.with_suffix(".nfo").exists()


def test_no_unconfirmed_zero(sample):
    item, source, scope, video, run = sample
    new = video.with_name("节目 S01E00.mkv")
    video.rename(new)
    item.update(Name="Weekly Show S01E01", IndexNumber=0, Path=str(new))
    assert run()["status"] == "review"
    assert not new.with_suffix(".nfo").exists()
    item.update(Name="Weekly Show S01E01 先导片 出发")
    assert run()["title"] == "先导片 出发"
    assert "<episode>0</episode>" in new.with_suffix(".nfo").read_text()


def test_reject_unverified_edition(sample):
    item, source, scope, video, run = sample
    source.record["name"] = "第2期纯享上集 初春"
    assert run()["status"] == "review"
    source.record["name"] = "第2期（一）初春"
    item["SeriesName"] = "节目纯享版"
    assert run()["status"] == "review"


def test_dont_override_manual_shared_title(sample):
    item, source, scope, video, run = sample
    a, b = parts(item, video)
    item["Name"] = "我的定制标题"
    source.embeds = {a: "第2期 Part1 山林", b: "第2期 Part2 大海"}
    assert run()["status"] == "keep"
    assert not a.with_suffix(".nfo").exists()
    item["Name"] = "Episode 2"
    assert run()["title"] == "第2期（共2段）"


def test_new_chinese_movie(sample):
    item, source, scope, video, run = sample
    movie(item, scope, video)
    source.film.update(title="Winds of Spring", original_title="春风十里")
    assert run()["title"] == "春风十里"
    raw = video.with_suffix(".nfo").read_text()
    assert "<tmdbid>74</tmdbid>" in raw and "<imdbid>tt0000074</imdbid>" in raw


def test_convert_new_title_only(sample, monkeypatch):
    item, source, scope, video, run = sample
    util = types.ModuleType("app.sdk.utilities")
    util.convert = lambda text, target: "新的起点" if (text, target) == ("新的起點", "zh-hans") else text
    monkeypatch.setitem(sys.modules, util.__name__, util)
    source.record["name"] = "新的起點"
    assert run(True)["title"] == "新的起点"
    episode(video, "新的起點")
    assert run(True)["title"] == "新的起點"

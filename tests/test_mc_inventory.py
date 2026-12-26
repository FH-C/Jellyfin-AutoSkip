"""Inventory acceptance cases for MovieCollection. No Jellyfin or MP required."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins.v3/moviecollection"))
import inventory


def movie(jid, mid, path, **extra):
    item = dict(
        Id=str(jid),
        Path=str(path),
        Name=Path(path).stem,
        LibraryId="movies",
        ProviderIds={"Tmdb": str(mid)} if mid else {},
    )
    return {**item, **extra}


def test_voyage_inventory(tmp_path, monkeypatch):
    # A real scan must not read a .strm target or open its contents.
    def deny(*args, **kwargs):
        pytest.fail("unexpected media read")

    stream = tmp_path / "远航 3.STRM"
    stream.write_text("https://invalid.example/movie?token=secret")
    monkeypatch.setattr(Path, "open", deny)
    rows = [
        movie(1, 1, "/a/远航 1.4K.mkv", LibraryName="本地"),
        movie(2, 1, "/b/远航 1.1080p.mkv", LibraryId="more"),
        movie(3, 2, "/a/远航 2.Part1.mkv"),
        movie(4, 2, "/a/远航 2.Part2.mkv"),
        movie(5, 3, stream),
    ]
    result = inventory.index(rows + [rows[0]], str(tmp_path))
    assert set(result["owned"]) == {1, 2, 3}
    assert len(result["owned"][1]) == len(result["owned"][2]) == 2
    assert not result["issues"] and not result["pending"]
    assert inventory.versions(result["owned"][1])[0].startswith("本地 · 本地")
    assert inventory.versions(result["owned"][3]) == ["STRM（未验证播放） · movies · 远航 3.STRM"]


def test_mixed_versions_stacking_and_urls():
    rows = [
        movie(1, 1, "/a/电影.strm"),
        movie(2, 1, "/a/电影.CD1.mp4", PartCount=2, MediaSourceCount=3),
        movie(3, 2, "https://invalid.example/film.mp4?token=secret", Name="片名"),
    ]
    idx = inventory.index(rows)
    assert idx["owned"][1] == [rows[1], rows[0]]
    assert "2 段 · 3 版本" in inventory.versions(rows)[0]
    assert "secret" not in str(inventory.versions(rows))


@pytest.mark.parametrize(
    "parts",
    [
        ["CD1", "cd02"],
        ["Part 1", "part-2"],
        ["disc1", "Disc_2", "disc3"],
        ["（上）", "（下）"],
        ["上", "中", "下"],
    ],
)
def test_contiguous_splits(parts):
    rows = [movie(i, 11, f"/a/电影-{part}.mkv") for i, part in enumerate(parts, 1)]
    idx = inventory.index(rows)
    assert len(idx["owned"][11]) == len(parts)
    assert not idx["blocked"]


@pytest.mark.parametrize(
    "paths",
    [
        ["/a/片名.Part1.mp4"],
        ["/a/片名.Part1.mp4", "/a/片名.Part3.mp4"],
        ["/a/片名.CD1.mp4", "/a/片名.CD2.mp4", "/a/片名.CD02.mkv"],
        ["/a/片名.CD1.mp4", "/b/片名.CD2.mp4"],
        ["/a/片名.CD1.mp4", "/a/不同文件.CD2.mp4"],
    ],
)
def test_broken_splits_held(paths):
    rows = [movie(i, 42, path) for i, path in enumerate(paths, 1)]
    idx = inventory.index(rows)
    assert not idx["owned"]
    assert "分段" in idx["blocked"][42]
    assert len(idx["issues"]) == len(paths)


def test_distinct_releases_and_standalone_copy():
    rows = [
        movie(1, 10, "/a/故事（上） (2020).mkv"),
        movie(2, 11, "/b/故事（下） (2022).mkv"),
        movie(3, 12, "/a/另一部.CD1.mkv"),
        movie(4, 12, "/b/另一部.mkv"),
    ]
    idx = inventory.index(rows)
    assert idx["owned"] == {10: [rows[0]], 11: [rows[1]], 12: [rows[3]]}
    assert not idx["blocked"]
    assert idx["issues"][0]["item"] == "3"


def add_media(root, filename, nfo=None):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    if nfo:
        path.with_suffix(".nfo").write_text(f"<movie>{nfo}</movie>")
    return path


def test_mapped_sidecars_pending_conflicts_and_user_corrections(tmp_path):
    add_media(tmp_path, "远航 1.mkv", '<uniqueid type="tmdb">1</uniqueid>')
    add_media(tmp_path, "远航 2.mkv", "<tmdbid>2</tmdbid>")
    add_media(tmp_path, "远航 3.strm", '<uniqueid type="TMDB">3</uniqueid>')
    add_media(tmp_path, "远航 4/版本.mp4")
    (tmp_path / "远航 4/movie.nfo").write_text("<movie><tmdbid>4</tmdbid></movie>")
    add_media(tmp_path, "extras/远航 5.mkv", "<tmdbid>5</tmdbid>")
    add_media(tmp_path, "远航 6-trailer.mkv", "<tmdbid>6</tmdbid>")
    rows = [movie(10, None, "/jf/video/远航 1.mkv"), movie(20, 9, "/jf/video/远航 2.mkv")]
    mapping = f"/jf => {tmp_path}\n/jf/video => {tmp_path}"
    idx = inventory.index(rows, str(tmp_path), mapping)
    assert idx["owned"] == {1: [rows[0]]}
    assert idx["pending"] == {3, 4}
    assert set(idx["blocked"]) == {2, 9}
    assert idx["issues"][0]["item"] == "20"
    idx = inventory.index(rows, str(tmp_path), mapping, {"20": "2"})
    assert set(idx["owned"]) == {1, 2}
    assert rows[1]["ProviderIds"]["Tmdb"] == "9"
    assert not idx["blocked"] and not idx["issues"]


def test_unknown_titles_can_prevent_but_not_establish_ownership(tmp_path):
    add_media(tmp_path, "远航 2 (2024) 1080p.mp4")
    item = movie(10, None, "/movie.mkv", Name="远航 1", ProductionYear=2023, OriginalTitle="The Voyage")
    idx = inventory.index([item], str(tmp_path))
    assert not idx["owned"] and not idx["pending"]
    assert inventory.ambiguity(idx, dict(title="远航1", date="2023-04-01"))
    assert inventory.ambiguity(idx, dict(original="THE-VOYAGE", date="2023-04-01"))
    assert not inventory.ambiguity(idx, dict(title="远航1", date="1994-02-01"))
    assert inventory.ambiguity(idx, dict(title="远航 2", date="2024-05-01"))
    assert not inventory.ambiguity(idx, dict(title="远航 3", date="2024-05-01"))


def test_nfo_not_authoritative_for_actor_set_and_imdb(tmp_path):
    add_media(
        tmp_path,
        "一.mkv",
        "<actor><tmdbid>89</tmdbid></actor>"
        '<uniqueid type="imdb">123</uniqueid><set><tmdbid>90</tmdbid></set>',
    )
    add_media(tmp_path, "二.mkv", "<tmdbid>42</tmdbid><tmdbid>45</tmdbid>")
    add_media(tmp_path, "三.mkv", "<bad>")
    (tmp_path / "movie.nfo").write_text("<movie><tmdbid>123</tmdbid></movie>")
    idx = inventory.index([], str(tmp_path))
    assert not idx["pending"] and not idx["owned"]
    assert set(idx["blocked"]) == {42, 45}
    assert len(idx["issues"]) == 3


def test_invalid_or_partial_scan_raises(tmp_path, monkeypatch):
    for folder in (str(tmp_path / "missing"), "relative"):
        with pytest.raises(ValueError):
            inventory.index([], folder)
    with pytest.raises(ValueError):
        inventory.index([], mapping="not an absolute mapping")

    def broken_walk(root, onerror):
        onerror(PermissionError("permission denied"))

    monkeypatch.setattr(inventory.os, "walk", broken_walk)
    with pytest.raises(PermissionError):
        inventory.index([], str(tmp_path))

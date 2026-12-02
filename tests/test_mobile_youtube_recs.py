"""Радио и рекомендации YouTube без сети."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import sources  # noqa: E402
import youtube_recs as yr  # noqa: E402
from sources import Result  # noqa: E402


def t(i, title=None, artist="A", source="youtube"):
    return Result(source, str(i), title or f"Song{i}", artist, 100)


@pytest.fixture(autouse=True)
def clean():
    sources.youtube_limit.success()
    yield
    sources.youtube_limit.success()
    sources.set_youtube_proxy("")


@pytest.fixture
def ydl(monkeypatch):
    import yt_dlp

    state = {"calls": [], "entries": [], "error": None}

    class Fake:
        def __init__(self, opts):
            state["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def extract_info(self, url, download):
            state["calls"].append(url)
            if state["error"]:
                raise state["error"]
            return {"entries": state["entries"]}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    return state


def test_mix_skips_seed_live_and_long(ydl):
    ydl["entries"] = [
        {"id": "seed", "title": "s", "duration": 100},
        {"id": "ok", "title": "ok", "duration": 100, "channel": "C"},
        {"id": "live", "title": "l", "duration": None},
        {"id": "long", "title": "l", "duration": 7200},
    ]
    assert [r.track_id for r in yr.fetch_mix("seed")] == ["ok"]
    assert "list=RDAMVMseed" in ydl["calls"][0]


def test_mix_uses_proxy_and_hides_it_in_errors(ydl):
    sources.set_youtube_proxy("http://user:secret@host:8080")
    ydl["error"] = OSError("http://user:secret@host:8080 failed")
    with pytest.raises(RuntimeError) as exc:
        yr.fetch_mix("x")
    assert ydl["opts"]["proxy"] == "http://user:secret@host:8080"
    assert "secret" not in str(exc.value)


def test_limit_blocks_network(ydl):
    ydl["error"] = RuntimeError("HTTP Error 429: Too Many Requests")
    with pytest.raises(RuntimeError, match="ограничил"):
        yr.fetch_mix("x")
    with pytest.raises(RuntimeError, match="ограничил"):
        yr.fetch_mix("x")
    assert len(ydl["calls"]) == 1


def test_radio_has_no_repeats_and_stops(monkeypatch):
    mixes = {"1": [t(2), t(3)], "3": [t(1), t(2), t(4), t(9, "Song4", "A")], "4": [t(1), t(3)]}
    monkeypatch.setattr(yr, "fetch_mix", lambda i: mixes.get(i, []))
    radio = yr.YoutubeRadio(t(1))
    queue = radio.start()
    assert [r.track_id for r in queue] == ["1", "2", "3"]
    queue += radio.more(queue)
    assert [r.track_id for r in queue] == ["1", "2", "3", "4"]
    assert radio.more(queue) == [] and radio.exhausted


def test_radio_queue_limit(monkeypatch):
    monkeypatch.setattr(yr, "fetch_mix", lambda i: [t(f"n{k}") for k in range(25)])
    queue = [t(i) for i in range(yr.QUEUE_LIMIT - 3)]
    assert len(yr.YoutubeRadio(t(0)).more(queue)) == 3
    assert yr.YoutubeRadio(t(0)).more([t(i) for i in range(yr.QUEUE_LIMIT)]) == []


def test_network_error_does_not_exhaust_radio(monkeypatch):
    def fail(_):
        raise OSError("нет сети")

    monkeypatch.setattr(yr, "fetch_mix", fail)
    radio = yr.YoutubeRadio(t(1))
    with pytest.raises(OSError):
        radio.more([t(1)])
    assert not radio.exhausted


def test_same_song_in_other_order():
    a = t(1, "In The End [Official HD Music Video] - Linkin Park", "Linkin Park")
    assert yr.song_key(a) == yr.song_key(t(2, "Linkin Park - In The End", "Linkin Park"))


def test_seeds_are_youtube_only_and_distinct():
    ya = t(7, source="yandex")
    got = yr.pick_seeds([ya, t(1), t(2)], [t(1), t(3)], [t(4)])
    assert [r.track_id for r in got] == ["1", "4", "2"]
    assert yr.pick_seeds([ya], [], []) == []


def test_mix_interleaves_filters_and_limits_channel_runs():
    a = [t(f"a{i}", artist="A") for i in range(6)]
    b = [t(f"b{i}", artist="B") for i in range(2)]
    out = yr.mix([a, b], [t("a0", artist="A")], {"a1"})
    ids = [r.track_id for r in out]
    assert "a0" not in ids and "a1" not in ids
    for i in range(len(out) - 2):
        assert len({r.artist for r in out[i : i + 3]}) > 1


def test_build_survives_one_failed_mix(monkeypatch):
    def fetch(i):
        if i == "1":
            raise OSError("x")
        return [t("new", artist="N")]

    monkeypatch.setattr(yr, "fetch_mix", fetch)
    assert [r.track_id for r in yr.build([t(1), t(2)], [], set())] == ["new"]
    with pytest.raises(OSError):
        yr.build([t(1)], [], set())


def test_cache_roundtrip_and_broken(tmp_path):
    path = tmp_path / "r.json"
    assert yr.load_cache(path)[0] == []
    yr.save_cache(path, [t(1)])
    items, age = yr.load_cache(path)
    assert items == [t(1)] and age < 5
    path.write_text("{", encoding="utf-8")
    assert yr.load_cache(path) == ([], float("inf"))

"""Поиск текста версии и совместимость со старым кэшем."""

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import lyrics  # noqa: E402
from sources import YOUTUBE, Result  # noqa: E402


@pytest.fixture
def cache(tmp_path, monkeypatch):
    path = tmp_path / "lyrics.json"
    monkeypatch.setattr(lyrics, "_cache_path", lambda _: path)
    return path


@pytest.mark.parametrize("title", ["Song (Club Remix)", "Song - Live", "Song [feat. Guest]"])
@pytest.mark.parametrize("gap", [10, 11])
def test_base_search_after_exact_miss(cache, monkeypatch, title, gap):
    track = Result(YOUTUBE, "id", title, "Artist & Guest", 100)
    cache.write_text('{"lines": [], "synced": false, "source": ""}')
    calls = []

    def get_json(url):
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        calls.append((parts.path, query))
        if parts.path.endswith("/get"):
            raise OSError("404")
        if query["q"] == ["Artist Song"]:
            return [{"syncedLyrics": "[00:01]Строка", "duration": 100 + gap}]
        return []

    monkeypatch.setattr(lyrics, "_get_json", get_json)
    expected = lyrics.Lyrics([{"t": 1000 if gap == 10 else -1, "text": "Строка"}], gap == 10, "LRCLIB")
    assert lyrics.fetch(track, "") == expected
    assert lyrics.fetch(track, "") == expected
    assert calls == [
        ("/api/get", {"artist_name": ["Artist & Guest"], "track_name": [title], "duration": ["100"]}),
        ("/api/search", {"q": [f"Artist & Guest {title}"]}),
        ("/api/search", {"q": ["Artist Song"]}),
    ]


def test_exact_version_wins(cache, monkeypatch):
    calls = []

    def get_json(url):
        calls.append(urlsplit(url).path)
        return {"syncedLyrics": "[00:01]Текст версии", "duration": 100}

    monkeypatch.setattr(lyrics, "_get_json", get_json)
    found = lyrics.fetch(Result(YOUTUBE, "id", "Artist - Song - Live", "Channel", 100), "")
    assert found.synced and found.lines == [{"t": 1000, "text": "Текст версии"}]
    assert calls == ["/api/get"]


def test_old_positive_cache_still_works(cache, monkeypatch):
    raw = {"lines": [{"t": 1000, "text": "Строка"}], "synced": True, "source": "LRCLIB"}
    cache.write_text(json.dumps(raw))
    monkeypatch.setattr(lyrics, "_get_json", lambda _: pytest.fail("Лишний запрос"))
    assert lyrics.fetch(Result(YOUTUBE, "id", "Song", "Artist", 100), "") == lyrics.Lyrics(**raw)


def test_current_miss_is_cached(cache, monkeypatch):
    track = Result(YOUTUBE, "id", "Song", "Artist", 100)
    calls = []

    def get_json(url):
        calls.append(urlsplit(url).path)
        return {} if calls[-1].endswith("/get") else []

    monkeypatch.setattr(lyrics, "_get_json", get_json)
    assert lyrics.fetch(track, "") == lyrics.fetch(track, "") == lyrics.Lyrics()
    assert calls == ["/api/get", "/api/search"]

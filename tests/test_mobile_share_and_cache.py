"""Тесты «Поделиться в Quantis» (share_links) и умного офлайн-кэша (offline)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import offline  # noqa: E402
import share_links  # noqa: E402
import sources  # noqa: E402

# --- share_links ----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Слушай этот трек: https://music.yandex.ru/album/12345/track/67890?utm_source=web",
            share_links.SharedTarget("track", sources.YANDEX, "67890"),
        ),
        (
            "https://music.yandex.com/track/99999",
            share_links.SharedTarget("track", sources.YANDEX, "99999"),
        ),
        (
            "https://music.yandex.ru/album/55555",
            share_links.SharedTarget("album", sources.YANDEX, "55555"),
        ),
        (
            "https://music.yandex.ru/artist/4242",
            share_links.SharedTarget("artist", sources.YANDEX, "4242"),
        ),
        (
            "https://music.yandex.ru/users/alice/playlists/1003",
            share_links.SharedTarget("playlist", sources.YANDEX, "alice:1003"),
        ),
        (
            "Check out https://youtu.be/dQw4w9WgXcQ?si=abc!",
            share_links.SharedTarget("track", sources.YOUTUBE, "dQw4w9WgXcQ"),
        ),
        (
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDAMVM",
            share_links.SharedTarget("track", sources.YOUTUBE, "dQw4w9WgXcQ"),
        ),
        (
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            share_links.SharedTarget("track", sources.YOUTUBE, "dQw4w9WgXcQ"),
        ),
        (
            "https://www.youtube.com/playlist?list=PL1234567890",
            share_links.SharedTarget("youtube_playlist", sources.YOUTUBE, "PL1234567890"),
        ),
        (
            "https://soundcloud.com/artist-name/track-slug",
            share_links.SharedTarget("track", sources.SOUNDCLOUD, "https://soundcloud.com/artist-name/track-slug"),
        ),
        (
            "https://on.soundcloud.com/AbCdEf123",
            share_links.SharedTarget("track", sources.SOUNDCLOUD, "https://on.soundcloud.com/AbCdEf123"),
        ),
    ],
)
def test_parse_shared_text_valid_links(text: str, expected: share_links.SharedTarget):
    assert share_links.parse_shared_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "просто название песни без ссылки",
        "https://example.com/music/123",
        "https://soundcloud.com/discover",
        "https://youtube.com/watch?v=short",
    ],
)
def test_parse_shared_text_unknown_returns_none(text: str):
    assert share_links.parse_shared_text(text) is None


def test_track_share_url_and_text():
    yt = sources.Result(sources.YOUTUBE, "dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley", 213)
    assert share_links.track_share_url(yt) == "https://youtu.be/dQw4w9WgXcQ"
    assert share_links.track_share_text(yt) == "Rick Astley — Never Gonna Give You Up\nhttps://youtu.be/dQw4w9WgXcQ"

    ya_plain = sources.Result(sources.YANDEX, "67890", "Трек", "Артист", 180)
    assert share_links.track_share_url(ya_plain) == "https://music.yandex.ru/track/67890"

    ya_pair = sources.Result(sources.YANDEX, "67890:12345", "Трек", "", 180)
    assert share_links.track_share_url(ya_pair) == "https://music.yandex.ru/album/12345/track/67890"
    assert share_links.track_share_text(ya_pair) == "Трек\nhttps://music.yandex.ru/album/12345/track/67890"

    sc = sources.Result(sources.SOUNDCLOUD, "https://soundcloud.com/a/b", "Mix", "DJ", 300)
    assert share_links.track_share_url(sc) == "https://soundcloud.com/a/b"


# --- умный офлайн-кэш -----------------------------------------------------


def _track(tid: str) -> sources.Result:
    return sources.Result(sources.YOUTUBE, tid, f"Track {tid}", "Artist", 180)


def _put(store: offline.OfflineStore, tid: str, size: int, *, pinned: bool) -> sources.Result:
    track = _track(tid)
    fname = f"youtube_{tid}.m4a"
    (store.root / fname).write_bytes(b"x" * size)
    store.add(track, fname, pinned=pinned)
    return track


def test_smart_cache_evicts_oldest_and_keeps_pinned(tmp_path):
    store = offline.OfflineStore(tmp_path)
    pinned = _put(store, "pinned", 100, pinned=True)
    t1 = _put(store, "c1", 100, pinned=False)
    time.sleep(0.01)
    t2 = _put(store, "c2", 100, pinned=False)
    time.sleep(0.01)
    t3 = _put(store, "c3", 100, pinned=False)

    assert store.total_bytes() == 100
    assert store.cache_bytes() == 300
    assert [t.track_id for t in store.tracks()] == ["pinned"]
    assert store.has(t1) and store.has(t2) and store.has(t3)
    assert store.is_pinned(pinned) and not store.is_pinned(t1)

    # Обновим время t1, чтобы вытеснился t2, а t1 и t3 остались.
    time.sleep(0.01)
    store.touch(t1)
    removed = store.evict_cache(200)
    assert removed == 1
    assert store.cache_bytes() == 200
    assert store.has(pinned)
    assert store.has(t1)
    assert not store.has(t2)
    assert store.has(t3)


def test_clear_cache_preserves_manual_downloads(tmp_path):
    store = offline.OfflineStore(tmp_path)
    pinned = _put(store, "manual", 150, pinned=True)
    cached = _put(store, "auto", 250, pinned=False)

    assert store.clear_cache() == 1
    assert store.cache_bytes() == 0
    assert store.has(pinned)
    assert not store.has(cached)


def test_pinning_already_cached_track_promotes_it(tmp_path):
    store = offline.OfflineStore(tmp_path)
    track = _put(store, "promo", 120, pinned=False)
    assert not store.is_pinned(track)

    store.add(track, "youtube_promo.m4a", pinned=True)
    assert store.is_pinned(track)
    assert store.cache_bytes() == 0
    assert store.total_bytes() == 120
    # Повторный автокэш не должен «раззакреплять» трек.
    store.add(track, "youtube_promo.m4a", pinned=False)
    assert store.is_pinned(track)


# --- автофоллбэк на YouTube -----------------------------------------------


def test_youtube_fallback_avoids_covers_and_prefers_close_duration(monkeypatch):
    orig = sources.Result(
        sources.YANDEX, "123", "Numb", "Linkin Park", 187, cover="https://cover"
    )
    candidates = [
        sources.Result(sources.YOUTUBE, "cov1", "Linkin Park - Numb (slowed + reverb)", "Ch", 210),
        sources.Result(sources.YOUTUBE, "kar1", "Numb karaoke version", "Ch", 186),
        sources.Result(sources.YOUTUBE, "ok1", "Linkin Park - Numb (Official)", "LP", 188),
        sources.Result(sources.YOUTUBE, "long1", "Linkin Park - Numb 1 hour loop", "Ch", 3600),
    ]
    monkeypatch.setattr(sources, "search_youtube", lambda _q: candidates)

    found = sources.find_youtube_fallback(orig)
    assert found is not None
    assert found.source == sources.YOUTUBE
    assert found.track_id == "ok1"
    assert found.title == "Numb"
    assert found.artist == "Linkin Park"
    assert found.cover == "https://cover"


def test_youtube_fallback_returns_none_when_empty(monkeypatch):
    orig = sources.Result(sources.SOUNDCLOUD, "sc1", "Rare Track", "Artist", 120)
    monkeypatch.setattr(sources, "search_youtube", lambda _q: [])
    assert sources.find_youtube_fallback(orig) is None


def test_search_youtube_by_video_and_playlist_url(monkeypatch):
    video = sources.Result(sources.YOUTUBE, "dQw4w9WgXcQ", "Rick", "Astley", 213)
    plist = [sources.Result(sources.YOUTUBE, "abc12345678", "Song 1", "Band", 180)]
    monkeypatch.setattr(sources, "youtube_track", lambda vid: video if vid == "dQw4w9WgXcQ" else None)
    monkeypatch.setattr(sources, "youtube_playlist", lambda pid: plist if pid == "PL999" else [])

    assert sources.search_youtube("https://youtu.be/dQw4w9WgXcQ?si=1") == [video]
    assert sources.search_youtube("youtu.be/dQw4w9WgXcQ") == [video]
    assert sources.search_youtube("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == [video]
    assert sources.search_youtube("https://www.youtube.com/playlist?list=PL999") == plist

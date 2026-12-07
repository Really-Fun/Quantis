"""Тесты новых десктопных фич: LRU-кэш, кроссфейд/эквалайзер, поиск авторов и плейлистов."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from PySide6.QtCore import QObject, Signal

from quantis.models import (
    ArtistPlaylist,
    ArtistResult,
    PlaylistResult,
    SearchBundle,
    YandexTrack,
    YoutubeTrack,
)
from quantis.player.equalizer import EQ_PRESETS, EqualizerState
from quantis.services.async_finder import AsyncYandexFinder, AsyncYoutubeFinder
from quantis.services.disk_audio_cache import DiskAudioCache, format_cache_size
from quantis.ui.models import TrackListModel
from quantis.ui.preferences import UiPreferences

# ──────────────────────────────────────────────────────────────────────────────
# 1. Умный дисковый LRU-кэш (#7)
# ──────────────────────────────────────────────────────────────────────────────


def test_disk_audio_cache_put_get_lru_prune_and_clear(tmp_path: Path) -> None:
    cache_dir = tmp_path / "audio_cache"
    limit_mb = [1]  # 1 МБ
    cache = DiskAudioCache(
        root=cache_dir,
        enabled_getter=lambda: True,
        limit_mb_getter=lambda: limit_mb[0],
    )

    f1 = tmp_path / "t1.part"
    f2 = tmp_path / "t2.part"
    f3 = tmp_path / "t3.part"
    f1.write_bytes(b"A" * (450 * 1024))
    f2.write_bytes(b"B" * (450 * 1024))
    f3.write_bytes(b"C" * (450 * 1024))

    p1 = cache.put_file("yandex", "1", f1, content_type="audio/mpeg")
    p2 = cache.put_file("yandex", "2", f2, content_type="audio/mp4")
    assert p1 is not None and p1.suffix == ".mp3"
    assert p2 is not None and p2.suffix == ".m4a"

    # Делаем p1 более свежим, чем p2: вытесниться должен p2 (LRU).
    os.utime(p2, (1000, 1000))
    os.utime(p1, (2000, 2000))
    assert cache.get("yandex", "1") == p1

    p3 = cache.put_file("youtube", "dQw4w9WgXcQ", f3, content_type="audio/webm")
    assert p3 is not None and p3.suffix == ".webm"
    assert not p2.exists()  # вытеснен как самый старый
    assert p1.exists() and p3.exists()

    total_bytes, count = cache.stats()
    assert count == 2
    assert total_bytes == 900 * 1024
    assert "КБ" in format_cache_size(512 * 1024)
    assert "МБ" in format_cache_size(12 * 1024 * 1024)
    assert "ГБ" in format_cache_size(2 * 1024 * 1024 * 1024)

    removed = cache.clear()
    assert removed == 2
    assert cache.stats() == (0, 0)


# ──────────────────────────────────────────────────────────────────────────────
# 2. Эквалайзер и кроссфейд (#8)
# ──────────────────────────────────────────────────────────────────────────────


def test_equalizer_state_ffmpeg_filter_and_signature() -> None:
    off = EqualizerState(enabled=False, bands=(6.0,) + (0.0,) * 9, preamp=-1.0)
    assert off.is_active is False
    assert off.ffmpeg_filter() == ""
    assert off.signature() == "off"

    flat_on = EqualizerState(enabled=True, bands=(0.0,) * 10, preamp=0.0)
    assert flat_on.is_active is False

    bass_title, bass_bands, bass_preamp = EQ_PRESETS["bass"]
    assert bass_title == "Глубокий бас"
    bass = EqualizerState(
        enabled=True, bands=bass_bands, preamp=bass_preamp, preset="bass"
    )
    assert bass.is_active is True
    flt = bass.ffmpeg_filter()
    assert "volume=-2.0dB" in flt
    assert "equalizer=f=32:t=o:w=1:g=6.0" in flt
    assert bass.signature() != "off"


def test_equalizer_dialog_presets_and_reset(qapp) -> None:
    from quantis.ui.views.widgets.equalizer_dialog import EqualizerDialog

    prefs = UiPreferences()
    prev = (
        prefs.equalizer_enabled,
        prefs.equalizer_preset,
        prefs.equalizer_preamp,
        prefs.equalizer_bands,
    )
    try:
        dlg = EqualizerDialog(prefs)
        rock_idx = dlg._preset_combo.findData("rock")
        assert rock_idx >= 0
        dlg._preset_combo.setCurrentIndex(rock_idx)
        assert prefs.equalizer_enabled is True
        assert prefs.equalizer_preset == "rock"
        assert prefs.equalizer_bands[0] == 4.5

        dlg._on_reset()
        assert prefs.equalizer_preset == "flat"
        assert prefs.equalizer_bands == (0.0,) * 10
    finally:
        prefs.set_equalizer_enabled(prev[0])
        prefs.set_equalizer_preamp(prev[2])
        prefs.set_equalizer_bands(prev[3], preset=prev[1])


def test_player_vm_triggers_early_crossfade_end(qapp) -> None:
    from quantis.plugins.event_bus import EventBus
    from quantis.ui.viewmodels.player_vm import PlayerViewModel

    prefs = UiPreferences()
    prev_cf = prefs.crossfade_sec
    try:
        prefs.set_crossfade_sec(4)
        ended: list[bool] = []
        player = SimpleNamespace(
            current_source="/tmp/a.mp3",
            on_pause=False,
            time=176_500,
            duration=180_000,
            is_playing=lambda: True,
            notify_natural_end=lambda: ended.append(True),
        )
        playback = SimpleNamespace(
            current_track=None,
            audio_live=True,
            is_seeking=False,
            notify_progress=lambda _pos: None,
        )
        vm = PlayerViewModel(
            playback=playback,  # type: ignore[arg-type]
            player=player,  # type: ignore[arg-type]
            event_bus=EventBus(),
        )
        vm._check_natural_end(176_500, 180_000)
        assert ended == [True]
        # Повторный тик не триггерит второй раз для того же трека.
        vm._check_natural_end(177_000, 180_000)
        assert ended == [True]
    finally:
        prefs.set_crossfade_sec(prev_cf)


# ──────────────────────────────────────────────────────────────────────────────
# 3. Поиск Авторов и Плейлистов + ArtistPage
# ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_yandex_search_all_and_load_artist(monkeypatch) -> None:
    fake_track = SimpleNamespace(
        id=101,
        title="Minor",
        artists=[SimpleNamespace(name="Miyagi & Andy Panda")],
        duration_ms=175_000,
    )
    fake_artist = SimpleNamespace(
        id=41191,
        name="Miyagi & Andy Panda",
        cover=SimpleNamespace(uri="avatars.yandex.net/get-music/1/%%"),
        genres=["rusrap"],
        og_image=None,
    )
    fake_playlist = SimpleNamespace(
        kind=1003,
        title="Лучшее: Miyagi",
        owner=SimpleNamespace(uid=55, name="Яндекс Музыка", login="ym"),
        track_count=25,
        cover=SimpleNamespace(uri="avatars.yandex.net/get-music/2/%%"),
        og_image=None,
    )
    fake_search = SimpleNamespace(
        best=SimpleNamespace(type="artist", result=fake_artist),
        tracks=SimpleNamespace(results=[fake_track]),
        artists=SimpleNamespace(results=[fake_artist]),
        playlists=SimpleNamespace(results=[fake_playlist]),
    )
    similar = SimpleNamespace(
        id=999,
        name="Скриптонит",
        cover=SimpleNamespace(uri="avatars.yandex.net/get-music/3/%%"),
        genres=["rusrap"],
        og_image=None,
    )
    fake_brief = SimpleNamespace(
        artist=SimpleNamespace(
            id=41191,
            name="Miyagi & Andy Panda",
            cover=SimpleNamespace(uri="avatars.yandex.net/get-music/1/%%"),
            genres=["rusrap"],
            description=SimpleNamespace(text="Владикавказский дуэт"),
            og_image=None,
        ),
        popular_tracks=[fake_track],
        similar_artists=[similar],
    )

    client = SimpleNamespace(
        search=AsyncMock(return_value=fake_search),
        artists_brief_info=AsyncMock(return_value=fake_brief),
        artists_tracks=AsyncMock(return_value=SimpleNamespace(tracks=[])),
    )
    finder = AsyncYandexFinder()
    monkeypatch.setattr(finder, "_client", lambda: client)

    bundle = await finder.search_all("мияги")
    assert len(bundle.tracks) == 1
    assert len(bundle.artists) == 1
    assert bundle.artists[0].name == "Miyagi & Andy Panda"
    assert bundle.artists[0].cover_url.startswith("https://")
    assert len(bundle.playlists) == 1
    assert bundle.playlists[0].title == "Лучшее: Miyagi"

    artist_page = await finder.load_artist(bundle.artists[0])
    assert artist_page is not None
    assert artist_page.name == "Miyagi & Andy Panda"
    assert len(artist_page) == 1
    assert len(artist_page.similar_artists) == 1
    assert artist_page.similar_artists[0].name == "Скриптонит"


def test_youtube_search_all_and_load_artist_playlist() -> None:
    fake_yt = MagicMock()
    fake_yt.search.return_value = [
        {
            "resultType": "artist",
            "browseId": "UC1234567890",
            "artist": "Miyagi",
            "subscribers": "5M подписчиков",
            "thumbnails": [{"url": "https://img.example/a.jpg"}],
        },
        {
            "resultType": "playlist",
            "browseId": "VLPL12345",
            "title": "Miyagi Top Hits",
            "author": "Fan",
            "itemCount": "30",
            "thumbnails": [{"url": "https://img.example/p.jpg"}],
        },
        {
            "resultType": "song",
            "videoId": "dQw4w9WgXcQ",
            "title": "Captain",
            "artists": [{"name": "Miyagi"}],
            "duration_seconds": 210,
        },
    ]
    fake_yt.get_artist.return_value = {
        "name": "Miyagi",
        "subscribers": "5M",
        "description": "Описание",
        "thumbnails": [{"url": "https://img.example/a_big.jpg"}],
        "songs": {
            "results": [
                {
                    "videoId": "dQw4w9WgXcQ",
                    "title": "Captain",
                    "artists": [{"name": "Miyagi"}],
                    "duration_seconds": 210,
                }
            ]
        },
        "related": {
            "results": [
                {"browseId": "UC999", "title": "Andy Panda", "subscribers": "2M"}
            ]
        },
    }
    fake_yt.get_playlist.return_value = {
        "title": "Miyagi Top Hits",
        "tracks": [
            {
                "videoId": "dQw4w9WgXcQ",
                "title": "Captain",
                "artists": [{"name": "Miyagi"}],
                "duration_seconds": 210,
            }
        ],
    }

    finder = AsyncYoutubeFinder(executor=MagicMock())
    finder._client = fake_yt

    bundle = finder._sync_search_all("miyagi")
    assert len(bundle.artists) == 1 and bundle.artists[0].name == "Miyagi"
    assert len(bundle.playlists) == 1 and bundle.playlists[0].title == "Miyagi Top Hits"
    assert len(bundle.tracks) == 1

    artist_pl = finder._sync_load_artist(bundle.artists[0])
    assert artist_pl is not None
    assert len(artist_pl) == 1
    assert len(artist_pl.similar_artists) == 1

    remote_pl = finder._sync_load_playlist(bundle.playlists[0])
    assert remote_pl is not None
    assert remote_pl.name == "Miyagi Top Hits"
    assert len(remote_pl) == 1


def test_search_page_shows_artists_and_playlists_and_emits_clicks(qapp) -> None:
    from quantis.ui.views.search_page import SearchPage

    artist = ArtistResult("41191", "Miyagi", "yandex", subtitle="Хип-хоп")
    pl = PlaylistResult("1003", "Лучшее Miyagi", "yandex", track_count=20)

    class _Vm(QObject):
        results_changed = Signal()
        loading_changed = Signal(bool)
        status_message = Signal(str)
        error_occurred = Signal(str)
        download_finished = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.model = TrackListModel()
            self.artists = [artist]
            self.playlists = [pl]

        def search(self, _text: str) -> None:
            pass

        def set_source_filter(self, _src: str) -> None:
            pass

        def search_now(self) -> None:
            pass

    vm = _Vm()
    page = SearchPage(vm)  # type: ignore[arg-type]
    vm.results_changed.emit()

    assert not page._artists_section.isHidden()
    assert not page._playlists_section.isHidden()
    assert page._empty.isHidden()

    # Переключаемся на вкладку «Авторы»: плейлисты и треки скрываются.
    page._set_kind_filter("artists")
    assert not page._artists_section.isHidden()
    assert page._playlists_section.isHidden()
    assert page._list.isHidden()

    clicked_artists: list[ArtistResult] = []
    page.artist_clicked.connect(clicked_artists.append)
    first_card = page._artists_row.itemAt(0).widget()
    first_card.clicked.emit()
    assert clicked_artists == [artist]


def test_artist_page_renders_metadata_tracks_and_similar(qapp) -> None:
    from quantis.ui.viewmodels.playlist_vm import PlaylistViewModel
    from quantis.ui.views.artist_page import ArtistPage

    sim = ArtistResult("999", "Скриптонит", "yandex")
    track = YandexTrack(track_id="101", title="Minor", author="Miyagi")
    artist_pl = ArtistPlaylist(
        "Miyagi & Andy Panda",
        [track],
        artist_id="41191",
        source="yandex",
        subtitle="Хип-хоп",
        description="Популярный дуэт",
        similar_artists=[sim],
    )
    vm = PlaylistViewModel(playback=MagicMock())
    page = ArtistPage(vm)
    vm.set_playlist(artist_pl)

    assert page._name.text() == "Miyagi & Andy Panda"
    assert "ЯНДЕКС" in page._tag.text()
    assert page._subtitle.text() == "Хип-хоп"
    assert not page._similar_box.isHidden()

    selected: list[ArtistResult] = []
    page.artist_selected.connect(selected.append)
    sim_btn = page._similar_row.itemAt(0).widget()
    sim_btn.click()
    assert selected == [sim]


def test_search_bundle_dataclass_defaults() -> None:
    empty = SearchBundle()
    assert empty.tracks == []
    assert empty.artists == []
    assert empty.playlists == []
    yt = YoutubeTrack(track_id="dQw4w9WgXcQ", title="T", author="A")
    assert yt.track_id == "dQw4w9WgXcQ"

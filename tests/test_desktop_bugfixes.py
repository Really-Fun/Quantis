"""Регрессионные тесты для багфиксов десктопного плеера."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtMultimedia import QMediaPlayer

from quantis.config.clients import Clients
from quantis.models import YandexTrack, YoutubeTrack
from quantis.player.engine import QtMediaEngine
from quantis.services.async_downloader import AsyncDownloader, AsyncYandexDownloader
from quantis.services.async_finder import AsyncYoutubeFinder
from quantis.services.http_stream_proxy import LocalHttpStreamProxy
from quantis.services.listen_cache import TrackDownload
from quantis.services.youtube_streamer import AsyncYoutubeStreamer


def test_qt_media_engine_pending_seek_clears_and_skips_end_of_media(
    qapp, monkeypatch
) -> None:
    engine = QtMediaEngine()
    positions: list[int] = []

    class FakePlayer:
        def __init__(self) -> None:
            self._status = QMediaPlayer.MediaStatus.LoadingMedia
            self._duration = 0
            self._position = 0
            self._seekable = True

        def mediaStatus(self):
            return self._status

        def duration(self) -> int:
            return self._duration

        def position(self) -> int:
            return self._position

        def isSeekable(self) -> bool:
            return self._seekable

        def setPosition(self, ms: int) -> None:
            # Имитируем асинхронный setPosition в Qt6: position() ещё 0 сразу после вызова.
            positions.append(ms)

    fake = FakePlayer()
    engine._player = fake  # type: ignore[assignment]

    engine.request_seek(45_000)
    assert positions == []
    assert engine._pending_seek_ms == 45_000

    # EndOfMedia никогда не должен откатывать трек назад.
    ended: list[bool] = []
    engine.on_ended(lambda: ended.append(True))
    fake._status = QMediaPlayer.MediaStatus.EndOfMedia
    engine._on_media_status(QMediaPlayer.MediaStatus.EndOfMedia)
    assert positions == []
    assert engine._pending_seek_ms == 0
    assert ended == [True]

    # Когда медиа готово и известна длительность, seek выполняется один раз и сбрасывается.
    engine.request_seek(30_000)
    fake._duration = 180_000
    fake._status = QMediaPlayer.MediaStatus.LoadedMedia
    engine._on_media_status(QMediaPlayer.MediaStatus.LoadedMedia)
    assert positions == [30_000]
    assert engine._pending_seek_ms == 0


def test_mpris_adapter_handlers_and_desktop_entry(monkeypatch) -> None:
    pytest.importorskip("mpris_server")
    from quantis.adapter.mpris_adapter import QuantisAppAdapter

    class _FakePlayer:
        def __init__(self) -> None:
            self.current_track = None
            self._time = 10_000
            self.duration = 120_000

        @property
        def time(self) -> int:
            return self._time

        @time.setter
        def time(self, value: int) -> None:
            self._time = value

        def is_playing(self) -> bool:
            return True

    class _Sig:
        def __init__(self) -> None:
            self.slots: list = []

        def connect(self, fn) -> None:
            self.slots.append(fn)

    bus = SimpleNamespace(
        track_changed=_Sig(),
        track_finished=_Sig(),
        playback_paused=_Sig(),
        playback_resumed=_Sig(),
    )
    player = _FakePlayer()
    adapter = QuantisAppAdapter(player, bus, MagicMock())
    handler = MagicMock()
    adapter.set_event_handler(handler)

    assert adapter.get_desktop_entry() == "quantis"
    # Не падает с TypeError при передаче track в _on_track_changed / _on_playback_state.
    adapter._on_track_changed(YandexTrack(track_id="1", title="T", author="A"))
    assert handler.on_title.called
    assert handler.on_playback.called
    adapter._on_playback_state(True)
    assert handler.on_playback.call_count == 2

    # Перемотка через MPRIS обновляет player.time.
    monkeypatch.setattr(adapter, "_on_main_thread", lambda fn: fn())
    adapter.seek(5_000_000)  # +5s в микросекундах
    assert player.time == 15_000
    adapter.set_position("/org/mpris/MediaPlayer2/track/1", 60_000_000)
    assert player.time == 60_000


def test_clients_retry_after_transient_error_and_reload(monkeypatch) -> None:
    clients = Clients()
    prev_yandex = (clients._yandex, clients._yandex_ready)
    prev_youtube = (clients._youtube, clients._youtube_ready)
    try:
        clients._yandex = None
        clients._yandex_ready = False

        calls = iter([None, "yandex_client_v1", "yandex_client_v2"])
        monkeypatch.setattr(Clients, "_init_yandex", staticmethod(lambda: next(calls)))

        # Временный None не кэшируется навсегда.
        assert clients.get_yandex_client() is None
        assert clients.get_yandex_client() == "yandex_client_v1"

        downloader = AsyncYandexDownloader()
        assert downloader.client == "yandex_client_v1"

        clients.reload_yandex_client()
        assert downloader.client == "yandex_client_v2"

        yt_calls = iter(["yt_v1", "yt_v2"])
        monkeypatch.setattr(
            Clients, "_init_youtube", staticmethod(lambda: next(yt_calls))
        )
        clients._youtube = None
        clients._youtube_ready = False

        finder = AsyncYoutubeFinder(executor=MagicMock())
        assert finder.client == "yt_v1"
        clients.reload_youtube_client()
        assert finder.client == "yt_v2"
    finally:
        clients._yandex, clients._yandex_ready = prev_yandex
        clients._youtube, clients._youtube_ready = prev_youtube


@pytest.mark.asyncio
async def test_proxy_concurrent_start_and_closed_cache_rejected(tmp_path) -> None:
    proxy = LocalHttpStreamProxy(AsyncMock(return_value=None), listen_cache=False)
    try:
        await asyncio.gather(proxy.ensure_started(), proxy.ensure_started())
        assert proxy.port > 0
        port = proxy.port
        await proxy.ensure_started()
        assert proxy.port == port
    finally:
        await proxy.close()

    dl = TrackDownload(
        "closed-test",
        AsyncMock(return_value=None),
        AsyncMock(),
    )
    dl.done = 1024
    dl.total = 4096
    dl._meta.set()
    await dl.close()
    assert dl.closed is True
    assert await LocalHttpStreamProxy._cache_serves(dl, 0) is False


@pytest.mark.asyncio
async def test_listen_cache_wait_change_wakes_multiple_waiters() -> None:
    dl = TrackDownload(
        "waiters-test",
        AsyncMock(return_value=None),
        AsyncMock(),
    )
    w1 = asyncio.create_task(dl.wait_change(5.0))
    w2 = asyncio.create_task(dl.wait_change(5.0))
    await asyncio.sleep(0)
    dl._notify()
    await asyncio.wait_for(asyncio.gather(w1, w2), timeout=1.0)


def test_youtube_video_stream_respects_rate_limit_cooldown(monkeypatch) -> None:
    streamer = AsyncYoutubeStreamer(executor=MagicMock())
    streamer._start_rate_limit_cooldown()
    called = False

    def fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("yt-dlp must not be called during 429 cooldown")

    monkeypatch.setattr("yt_dlp.YoutubeDL", fail_if_called)
    url, duration = streamer._sync_video_stream_locked("dQw4w9WgXcQ")
    assert url is None
    assert duration == 0
    assert called is False


@pytest.mark.asyncio
async def test_async_downloader_notifies_finished_on_cancel() -> None:
    dl = AsyncDownloader()
    dl._index = SimpleNamespace(
        wait_ready=AsyncMock(),
        path_for=lambda _s, _i: None,
    )
    started = asyncio.Event()
    finished: list[tuple[object, bool]] = []

    class _Listener:
        def download_started(self, track) -> None:
            _ = track

        def download_progress(self, track, fraction) -> None:
            _ = (track, fraction)

        def download_finished(self, track, ok: bool) -> None:
            finished.append((track, ok))

    dl.add_listener(_Listener())

    async def slow_download(_track):
        started.set()
        await asyncio.sleep(60)

    dl.download_track = slow_download  # type: ignore[method-assign]
    track = YoutubeTrack(track_id="dQw4w9WgXcQ", title="Song", author="Artist")
    task = asyncio.create_task(dl._download_full(track))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished == [(track, False)]


def test_search_page_set_query_disables_advanced_on_submit(qapp) -> None:
    from quantis.ui.models import TrackListModel
    from quantis.ui.views.search_page import SearchPage

    class _FakeSearchVm(QObject):
        results_changed = Signal()
        loading_changed = Signal(bool)
        status_message = Signal(str)
        error_occurred = Signal(str)
        download_finished = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.model = TrackListModel()
            self.query = ""
            self.source_filter = "all"
            self.search_now_calls = 0
            self.advanced_calls = 0

        def search(self, text: str) -> None:
            self.query = text

        def set_query(self, text: str) -> None:
            self.query = text

        def set_source_filter(self, _value: str) -> None:
            pass

        def search_now(self) -> None:
            self.search_now_calls += 1

        def search_advanced(self, **_kwargs) -> None:
            self.advanced_calls += 1

    vm = _FakeSearchVm()
    page = SearchPage(vm)  # type: ignore[arg-type]
    page._advanced_toggle.setChecked(True)
    page.set_query("daft punk", submit=True)
    assert page._advanced_toggle.isChecked() is False
    assert vm.search_now_calls == 1
    assert vm.advanced_calls == 0

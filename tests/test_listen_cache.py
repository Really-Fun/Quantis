"""#28: играющий трек докачивается в файл и доигрывает без сети."""

from __future__ import annotations

import asyncio
import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession, ClientTimeout, web

from quantis.controllers.playback_controller import PlaybackController
from quantis.models import YandexTrack
from quantis.plugins.event_bus import EventBus
from quantis.providers import PlaylistManager
from quantis.services import listen_cache
from quantis.services.http_stream_proxy import LocalHttpStreamProxy

_PAYLOAD = bytes(range(256)) * 4096 * 2  # 2 MiB


class _Cdn:
    """CDN, у которого можно «выдернуть сеть»: соединения рвутся без ответа."""

    def __init__(self, payload: bytes = _PAYLOAD) -> None:
        self.payload = payload
        self.online = True
        self.cut_after: int | None = None
        """Отдать столько байт и оборвать (один раз)."""
        self.requests = 0
        self.runner: web.AppRunner | None = None
        self.url = ""

    async def handler(self, request: web.Request) -> web.StreamResponse:
        self.requests += 1
        if not self.online:
            request.transport.close()  # как пропавший Wi-Fi: ни байта
            raise ConnectionResetError
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("Range", ""))
        start = int(match.group(1)) if match else 0
        end = len(self.payload) - 1
        if match and match.group(2):
            end = min(int(match.group(2)), end)
        resp = web.StreamResponse(
            status=206,
            headers={
                "Content-Range": f"bytes {start}-{end}/{len(self.payload)}",
                "Content-Length": str(end - start + 1),
                "Content-Type": "audio/mpeg",
            },
        )
        await resp.prepare(request)
        body = self.payload[start : end + 1]
        if self.cut_after is not None:
            body, self.cut_after = body[: self.cut_after], None
            await resp.write(body)
            self.online = False  # сеть пропала посреди ответа
            request.transport.close()
            return resp
        await resp.write(body)
        await resp.write_eof()
        return resp

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/track.mp3", self.handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{self.runner.addresses[0][1]}/track.mp3"

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    monkeypatch.setattr(listen_cache, "_RETRY_MAX_SEC", 0.05)


async def _until(predicate, seconds: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not predicate():
        assert loop.time() < deadline, "не дождались"
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_cached_track_plays_after_network_is_gone() -> None:
    cdn = _Cdn()
    await cdn.start()
    fetcher = AsyncMock(return_value=cdn.url)
    proxy = LocalHttpStreamProxy(fetcher)
    track = YandexTrack(track_id="1", title="T", author="A")
    try:
        local = await proxy.mount(track, cdn.url)
        download = proxy._downloads["yandex/1"]
        await _until(lambda: download.finished)
        assert download.path.read_bytes() == _PAYLOAD

        cdn.online = False  # сеть пропала
        requests_before = cdn.requests
        async with ClientSession() as client:
            async with client.get(local) as resp:
                assert resp.status == 200
                assert await resp.read() == _PAYLOAD
            # Перемотка — тоже из файла.
            async with client.get(local, headers={"Range": "bytes=1000-1999"}) as resp:
                assert resp.status == 206
                assert await resp.read() == _PAYLOAD[1000:2000]
        assert cdn.requests == requests_before  # на CDN не ходили

        # Восстановление после зависания: адрес без новой ссылки.
        fetcher.reset_mock()
        assert proxy.cached_url(track) == local
        fetcher.assert_not_called()
    finally:
        await proxy.close()
        await cdn.stop()


@pytest.mark.asyncio
async def test_playback_waits_for_network_and_continues() -> None:
    cdn = _Cdn()
    cdn.cut_after = 300_000
    await cdn.start()
    proxy = LocalHttpStreamProxy(AsyncMock(return_value=cdn.url))
    track = YandexTrack(track_id="1", title="T", author="A")
    try:
        local = await proxy.mount(track, cdn.url)
        download = proxy._downloads["yandex/1"]
        async with ClientSession(timeout=ClientTimeout(total=15)) as client:
            async with client.get(local) as resp:
                assert resp.status == 200
                head = await resp.content.readexactly(300_000)
                assert head == _PAYLOAD[:300_000]
                # Скачанное кончилось, сети нет: прокси ждёт, а не закрывает поток.
                await _until(lambda: proxy.waiting_for_network(track))
                assert not download.finished
                cdn.online = True  # связь вернулась
                rest = await resp.read()
        assert head + rest == _PAYLOAD
        assert not proxy.waiting_for_network(track)
    finally:
        await proxy.close()
        await cdn.stop()


@pytest.mark.asyncio
async def test_long_track_is_not_downloaded_far_ahead(monkeypatch) -> None:
    monkeypatch.setattr(listen_cache, "AHEAD_BYTES", 256 * 1024)
    cdn = _Cdn()
    await cdn.start()
    proxy = LocalHttpStreamProxy(AsyncMock(return_value=cdn.url))
    track = YandexTrack(track_id="1", title="T", author="A")
    try:
        local = await proxy.mount(track, cdn.url)
        download = proxy._downloads["yandex/1"]
        await _until(lambda: download.done > 256 * 1024)
        await asyncio.sleep(0.2)
        # Плеер ничего не прочитал — микс не качается целиком.
        assert download.done < len(_PAYLOAD)
        async with ClientSession() as client:
            async with client.get(local) as resp:
                assert await resp.read() == _PAYLOAD  # по мере чтения докачал
    finally:
        await proxy.close()
        await cdn.stop()


@pytest.mark.asyncio
async def test_previous_track_file_is_deleted() -> None:
    cdn = _Cdn()
    await cdn.start()
    proxy = LocalHttpStreamProxy(AsyncMock(return_value=cdn.url))
    first = YandexTrack(track_id="1", title="T", author="A")
    second = YandexTrack(track_id="2", title="T2", author="A")
    try:
        await proxy.mount(first, cdn.url)
        old = proxy._downloads["yandex/1"]
        await _until(lambda: old.finished)
        await proxy.mount(second, cdn.url)
        assert not old.path.exists()  # перестали слушать — файл удалён
        assert proxy.cached_url(first) is None
        new = proxy._downloads["yandex/2"]
        await _until(lambda: new.finished)
    finally:
        await proxy.close()
        await cdn.stop()
    assert not new.path.exists()  # и при выходе


@pytest.mark.asyncio
async def test_recovery_waits_for_network_instead_of_skipping() -> None:
    player = MagicMock()
    player.time = 60_000
    player.current_source = "http://127.0.0.1:1/yandex/1"
    music = MagicMock()
    music.streamer.waiting_for_network = MagicMock(return_value=True)
    bus = EventBus()
    errors: list[str] = []
    bus.error_occurred.connect(errors.append)
    playback = PlaybackController(
        player=player,
        playlist_manager=PlaylistManager(),
        music_service=music,
        event_bus=bus,
        async_bridge=MagicMock(invoke_main=lambda fn: fn()),
    )
    track = YandexTrack(track_id="1", title="Song", author="Artist")
    playback._current_track = track
    playback.play_next = AsyncMock()  # type: ignore[method-assign]

    for _ in range(6):  # зависания идут одно за другим, пока нет сети
        await playback.recover_playback(60_000, reason="stall")

    playback.play_next.assert_not_called()
    music.streamer.open_playback.assert_not_called()
    assert len(errors) == 1 and "сеть вернётся" in errors[0]

    # Сеть вернулась, но поток всё равно встал — обычное восстановление.
    music.streamer.waiting_for_network.return_value = False
    music.streamer.open_playback = AsyncMock(return_value=None)
    await playback.recover_playback(60_000, reason="stall")
    music.streamer.open_playback.assert_awaited_once()

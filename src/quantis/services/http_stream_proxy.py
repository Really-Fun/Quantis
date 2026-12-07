"""Локальный HTTP-прокси для Qt: играет URL сразу, Range-reconnect к CDN.

Qt FFmpeg на прямом Yandex HTTP заполняет ~1.4 МБ, перестаёт читать,
CDN рвёт idle-сокет (~35 с), Qt зависает на 5–10 с. VLC сам делает
Range-reconnect. Здесь Qt ходит на 127.0.0.1 (сокет не умирает), а к
CDN переподключается прокси.

Играющий аудиотрек прокси ещё и докачивает целиком во временный файл
(``listen_cache``) и отдаёт Qt из него: при обрыве связи трек доигрывает,
а не переключается с ошибкой (#28). Видео-фон идёт напрямую, без файла.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, web
from aiohttp.client_exceptions import ClientConnectionError, ClientPayloadError

from quantis.models import Track
from quantis.services.listen_cache import TrackDownload, clear_stale_files
from quantis.services.net_proxy import aiohttp_connector, is_youtube_url, youtube_proxy

logger = logging.getLogger(__name__)

StreamUrlFetcher = Callable[[Track], Awaitable[str | None]]

_UPSTREAM_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Encoding": "identity",
}
_URL_TTL_SEC = 40.0
_CHUNK_BYTES = 64 * 1024
_MAX_RECONNECTS = 8
_CONNECT_TIMEOUT = ClientTimeout(total=15, sock_connect=10)
# googlevideo режет одно соединение с открытым Range (bytes=N-) до 0,1–0,6 МБ/с
# — меньше битрейта видео 720p/1080p, и фон встаёт. Те же байты кусками с
# явным концом идут на 5+ МБ/с (так качает и yt-dlp).
_GOOGLEVIDEO_CHUNK_BYTES = 4 * 1024 * 1024
# Столько ждём заголовков от загрузки в кэш, потом идём на CDN сами.
_CACHE_META_WAIT_SEC = 15.0
# Перемотка дальше скачанного на столько — сразу с CDN, не ждём загрузку.
_CACHE_FAR_SEEK_BYTES = 2 * 1024 * 1024

UrlRefresher = Callable[[], Awaitable[str | None]]


def _chunked_upstream(url: str) -> bool:
    # по домену, а не подстроке: «googlevideo.com» может стоять в пути/запросе
    host = (urlsplit(url).hostname or "").lower()
    return host == "googlevideo.com" or host.endswith(".googlevideo.com")


def _parse_range(header: str | None) -> tuple[int, int | None]:
    """Range: bytes=start-end → (start, end_inclusive|None). Без Range — (0, None)."""
    if not header:
        return 0, None
    match = re.match(r"bytes=(\d+)-(\d+)?", header.strip(), re.I)
    if not match:
        return 0, None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) is not None else None
    return start, end


def _total_from_content_range(value: str | None) -> int | None:
    if not value:
        return None
    match = re.search(r"/(\d+)\s*$", value)
    return int(match.group(1)) if match else None


def _route_key(track: Track) -> str:
    source = str(track.source).lower()
    safe_id = "".join(
        ch if ch.isalnum() or ch in "-_." else "_" for ch in str(track.track_id)
    )
    return f"{source}/{safe_id}"


class LocalHttpStreamProxy:
    """aiohttp на 127.0.0.1; Range к CDN, играющий трек — через файл-кэш."""

    def __init__(
        self,
        url_fetcher: StreamUrlFetcher,
        *,
        shutdown_timeout: float = 60.0,
        listen_cache: bool = True,
        on_track_cached: Callable[[Track, Path, str], None] | None = None,
    ) -> None:
        self._url_fetcher = url_fetcher
        self._shutdown_timeout = shutdown_timeout
        self._on_track_cached = on_track_cached
        self._runner: web.AppRunner | None = None
        self._port = 0
        self._client: ClientSession | None = None
        # YouTube через прокси пользователя — отдельная сессия со своим коннектором
        self._proxied: ClientSession | None = None
        self._proxied_via = ""
        self._tracks: dict[str, Track] = {}
        self._urls: dict[str, tuple[str, float]] = {}
        # Видео-фон: свой способ взять свежую ссылку, а живёт она часами —
        # по таймеру её не обновляем, только после 403/410.
        self._refreshers: dict[str, UrlRefresher] = {}
        self._video_mounts = 0
        self._eq_mounts = 0
        self._eq_specs: dict[str, tuple[str, str, int]] = {}
        self._listen_cache = listen_cache
        self._downloads: dict[str, TrackDownload] = {}
        self._start_lock = asyncio.Lock()
        self._download_lock = asyncio.Lock()
        if listen_cache:
            clear_stale_files()

    @property
    def port(self) -> int:
        return self._port

    def local_url(self, track: Track) -> str:
        return f"http://127.0.0.1:{self._port}/{_route_key(track)}"

    async def ensure_started(self) -> None:
        if self._runner is not None:
            return
        async with self._start_lock:
            if self._runner is not None:
                return
            app = web.Application()
            app.router.add_get("/{key:.+}", self._handle)
            runner = web.AppRunner(app, shutdown_timeout=self._shutdown_timeout)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            self._port = int(runner.addresses[0][1])
            self._runner = runner
            logger.info("HTTP stream proxy: 127.0.0.1:%s", self._port)

    async def mount(self, track: Track, url: str, *, cache: bool = True) -> str:
        """``cache=False`` — фрагмент (итоги года): кэш играющего не трогаем."""
        await self.ensure_started()
        key = _route_key(track)
        self._tracks[key] = track
        self._urls[key] = (url, time.monotonic())
        if self._listen_cache and cache:
            await self._start_download(key, track)
        return self.local_url(track)

    def cached_url(self, track: Track) -> str | None:
        """Адрес трека, который ещё можно играть из кэша — без новой ссылки."""
        download = self._downloads.get(_route_key(track))
        if self._port and download is not None and download.alive:
            return self.local_url(track)
        return None

    def waiting_for_network(self, track: Track) -> bool:
        """Кэш трека не докачан и ждёт связь: плеер стоит из-за сети."""
        download = self._downloads.get(_route_key(track))
        return download is not None and download.waiting_for_network

    async def _start_download(self, key: str, track: Track) -> None:
        async with self._download_lock:
            current = self._downloads.get(key)
            if current is not None and current.alive:
                return  # восстановление того же трека — кэш уже качается
            # Слушают другой трек — прошлый файл больше не нужен.
            for old_key in list(self._downloads):
                await self._downloads.pop(old_key).close()

            async def url_source(force: bool) -> str | None:
                if self._tracks.get(key) is not track:
                    return None
                return await self._upstream_url(key, track, force=force)

            def chunk_for(url: str) -> int | None:
                return _GOOGLEVIDEO_CHUNK_BYTES if _chunked_upstream(url) else None

            cb = self._on_track_cached

            def on_complete(part_path: Path, content_type: str) -> None:
                if cb is not None:
                    cb(track, part_path, content_type)

            download = TrackDownload(
                key,
                url_source,
                self._ensure_client,
                chunk_for=chunk_for,
                on_complete=on_complete if cb is not None else None,
            )
            self._downloads[key] = download
            download.start()

    async def mount_video(self, track: Track, url: str, refresh: UrlRefresher) -> str:
        """Видео-фон через прокси: googlevideo отдаёт его кусками, без урезания."""
        await self.ensure_started()
        # Новый адрес на каждую ссылку: иначе плеер фона примет его за уже
        # открытый поток и не перезагрузит другой формат после зависаний.
        self._video_mounts += 1
        stale = [k for k in self._refreshers if k.endswith(f"/{_route_key(track)}")]
        stale += list(self._refreshers)[:-8]  # фоны давно сыгранных треков
        for old_key in stale:
            self._refreshers.pop(old_key, None)
            self._urls.pop(old_key, None)
            self._tracks.pop(old_key, None)
        key = f"video/{self._video_mounts}/{_route_key(track)}"
        self._tracks[key] = track
        self._refreshers[key] = refresh
        self._urls[key] = (url, time.monotonic())
        return f"http://127.0.0.1:{self._port}/{key}"

    async def mount_eq(
        self,
        track: Track,
        upstream_source: str,
        eq_filter: str,
        *,
        start_ms: int = 0,
    ) -> str:
        """Маршрут с FFmpeg-эквалайзером в реальном времени для Qt Multimedia."""
        await self.ensure_started()
        self._eq_mounts += 1
        stale = list(self._eq_specs)[:-4]
        for old_key in stale:
            self._eq_specs.pop(old_key, None)
        key = f"eq/{self._eq_mounts}/{_route_key(track)}"
        self._eq_specs[key] = (upstream_source, eq_filter, max(0, int(start_ms)))
        return f"http://127.0.0.1:{self._port}/{key}"

    def invalidate_track(self, track: Track) -> None:
        self._urls.pop(_route_key(track), None)

    async def close(self) -> None:
        for download in self._downloads.values():
            await download.close()
        self._downloads.clear()
        if self._client is not None:
            await self._client.close()
            self._client = None
        if self._proxied is not None:
            await self._proxied.close()
            self._proxied = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        self._port = 0
        self._tracks.clear()
        self._urls.clear()
        self._refreshers.clear()
        self._eq_specs.clear()

    async def _ensure_client(self, url: str = "") -> ClientSession:
        """Сессия для ``url``: YouTube при заданном прокси идёт через него."""
        timeout = ClientTimeout(total=None, sock_connect=10, sock_read=None)
        proxy = youtube_proxy()
        if proxy and is_youtube_url(url):
            if self._proxied is not None and self._proxied_via != proxy:
                await self._proxied.close()
                self._proxied = None
            if self._proxied is None or self._proxied.closed:
                self._proxied = ClientSession(
                    headers=_UPSTREAM_HEADERS,
                    timeout=timeout,
                    connector=aiohttp_connector(),
                )
                self._proxied_via = proxy
            return self._proxied
        if self._client is None or self._client.closed:
            self._client = ClientSession(headers=_UPSTREAM_HEADERS, timeout=timeout)
        return self._client

    async def _upstream_url(
        self, key: str, track: Track, *, force: bool = False
    ) -> str | None:
        now = time.monotonic()
        refresh = self._refreshers.get(key)
        if not force:
            cached = self._urls.get(key)
            if cached is not None and (
                refresh is not None or now - cached[1] < _URL_TTL_SEC
            ):
                return cached[0]
        url = await (refresh() if refresh is not None else self._url_fetcher(track))
        if not url:
            return None
        self._urls[key] = (url, now)
        return url

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        key = request.match_info["key"]
        if key.startswith("eq/"):
            return await self._stream_eq(request, key)
        track = self._tracks.get(key)
        if track is None:
            raise web.HTTPNotFound()

        start, end = _parse_range(request.headers.get("Range"))
        download = self._downloads.get(key)
        if download is not None and await self._cache_serves(download, start):
            if request.method == "HEAD":
                status, out = _range_headers(
                    start, end, download.total, download.content_type
                )
                return web.Response(status=status, headers=out)
            return await self._stream_cached(request, download, start, end)

        url = await self._upstream_url(key, track)
        if not url:
            raise web.HTTPBadGateway(text="no upstream url")

        if request.method == "HEAD":
            return await self._head(key, track, url, start, end)

        return await self._stream(request, key, track, start, end)

    async def _stream_eq(self, request: web.Request, key: str) -> web.StreamResponse:
        spec = self._eq_specs.get(key)
        if spec is None:
            raise web.HTTPNotFound()
        upstream_source, eq_filter, start_ms = spec
        headers = {
            "Content-Type": "audio/wav",
            "Cache-Control": "no-store",
        }
        if request.method == "HEAD":
            return web.Response(status=200, headers=headers)

        cmd: list[str] = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
        if start_ms > 0:
            cmd.extend(["-ss", f"{start_ms / 1000.0:.3f}"])
        cmd.extend(
            [
                "-i",
                upstream_source,
                "-vn",
                "-af",
                eq_filter,
                "-ac",
                "2",
                "-ar",
                "44100",
                "-f",
                "wav",
                "pipe:1",
            ]
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        response = web.StreamResponse(status=200, headers=headers)
        await response.prepare(request)
        try:
            assert proc.stdout is not None
            while True:
                if request.transport is None or request.transport.is_closing():
                    break
                chunk = await proc.stdout.read(16 * 1024)
                if not chunk:
                    break
                await response.write(chunk)
            await response.write_eof()
        except (ConnectionResetError, ClientConnectionError, asyncio.CancelledError):
            pass
        finally:
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        return response

    async def _head(
        self,
        key: str,
        track: Track,
        url: str,
        start: int,
        end: int | None,
    ) -> web.Response:
        range_end = str(start if end is None else end)
        headers = {"Range": f"bytes={start}-{range_end}"}
        for attempt in range(2):
            client = await self._ensure_client(url)
            async with client.get(
                url, headers=headers, allow_redirects=True, timeout=_CONNECT_TIMEOUT
            ) as upstream:
                if upstream.status in (403, 410) and attempt == 0:
                    refreshed = await self._upstream_url(key, track, force=True)
                    if not refreshed:
                        raise web.HTTPBadGateway()
                    url = refreshed
                    continue
                if upstream.status >= 400:
                    raise web.HTTPBadGateway(text=f"upstream {upstream.status}")
                http_status, out, _total = self._headers_from_upstream(
                    upstream, start, end
                )
                return web.Response(status=http_status, headers=out)
        raise web.HTTPBadGateway()

    async def _stream(
        self,
        request: web.Request,
        key: str,
        track: Track,
        start: int,
        end: int | None,
    ) -> web.StreamResponse:
        offset = start
        limit = end + 1 if end is not None else None
        response: web.StreamResponse | None = None
        reconnects = 0
        prepared_total: int | None = None

        while limit is None or offset < limit:
            if request.transport is None or request.transport.is_closing():
                break
            try:
                # Протухшую ссылку выкидывают ветки 403/410 и повторного обрыва —
                # тогда кэш пуст и _upstream_url возьмёт новую сам.
                url = await self._upstream_url(key, track)
                if not url:
                    break
                range_end = "" if limit is None else str(limit - 1)
                if _chunked_upstream(url):
                    chunk_end = offset + _GOOGLEVIDEO_CHUNK_BYTES - 1
                    if limit is not None:
                        chunk_end = min(chunk_end, limit - 1)
                    range_end = str(chunk_end)
                headers = {"Range": f"bytes={offset}-{range_end}"}
                client = await self._ensure_client(url)
                async with client.get(
                    url, headers=headers, allow_redirects=True
                ) as upstream:
                    if upstream.status in (403, 410):
                        reconnects += 1
                        if reconnects > _MAX_RECONNECTS:
                            break
                        self._urls.pop(key, None)
                        continue
                    if upstream.status == 416:
                        break
                    if upstream.status >= 400:
                        logger.warning(
                            "HTTP proxy upstream %s at %s", upstream.status, offset
                        )
                        break
                    if upstream.status != 206 and offset > 0:
                        logger.warning("HTTP proxy: CDN ignored Range @%s", offset)
                        break

                    if response is None:
                        http_status, out, total = self._headers_from_upstream(
                            upstream, start, end
                        )
                        prepared_total = total
                        if limit is None and total is not None:
                            limit = total
                        response = web.StreamResponse(status=http_status, headers=out)
                        await response.prepare(request)

                    async for chunk in upstream.content.iter_chunked(_CHUNK_BYTES):
                        if not chunk:
                            break
                        if limit is not None:
                            remain = limit - offset
                            if remain <= 0:
                                await response.write_eof()
                                return response
                            if len(chunk) > remain:
                                chunk = chunk[:remain]
                        await response.write(chunk)
                        offset += len(chunk)
                        if limit is not None and offset >= limit:
                            await response.write_eof()
                            return response
                if limit is None:
                    break
                if prepared_total is not None and offset >= prepared_total:
                    break
            except (
                ClientPayloadError,
                ClientConnectionError,
                ConnectionResetError,
            ) as exc:
                if request.transport is None or request.transport.is_closing():
                    # Соединение закрыл сам плеер (Qt переоткрывает поток с
                    # другим Range) — CDN тут ни при чём. Раньше это считалось
                    # обрывом: ссылка выкидывалась, и на каждый трек уходил
                    # лишний download-info, который упирался в лимит Яндекса.
                    break
                reconnects += 1
                if reconnects > _MAX_RECONNECTS:
                    logger.warning("HTTP proxy: исчерпаны reconnect @%s", offset)
                    break
                logger.debug("HTTP proxy reconnect @%s: %s", offset, exc)
                # Подписанная ссылка ещё жива — сначала переподключаемся по ней;
                # новую берём, только если обрыв повторился (или 403/410 выше).
                if reconnects > 1:
                    self._urls.pop(key, None)
                continue
            except Exception:
                logger.warning("HTTP proxy pipe error @%s", offset, exc_info=True)
                break

        if response is None:
            raise web.HTTPBadGateway(text="upstream failed")
        try:
            await response.write_eof()
        except Exception:
            logger.debug("HTTP proxy write_eof failed", exc_info=True)
        return response

    @staticmethod
    async def _cache_serves(download: TrackDownload, start: int) -> bool:
        """Отдать запрос из файла, а не с CDN."""
        if (
            download.closed
            or not download.alive
            or not await download.wait_meta(_CACHE_META_WAIT_SEC)
        ):
            return False
        if download.closed:
            return False
        if download.failed:  # пока ждали заголовки, CDN отказал
            return start < download.done
        if download.total is not None and start >= download.total:
            return False
        # Далёкая перемотка: загрузка идёт по порядку и туда доберётся не
        # скоро. Этот запрос — напрямую с CDN, кэш качается дальше сам.
        return start <= download.done + _CACHE_FAR_SEEK_BYTES or download.finished

    async def _stream_cached(
        self,
        request: web.Request,
        download: TrackDownload,
        start: int,
        end: int | None,
    ) -> web.StreamResponse:
        status, out = _range_headers(start, end, download.total, download.content_type)
        response = web.StreamResponse(status=status, headers=out)
        await response.prepare(request)
        offset = start
        limit = end + 1 if end is not None else download.total
        if download.total is not None and limit is not None:
            limit = min(limit, download.total)
        download.note_read(offset)
        try:
            while limit is None or offset < limit:
                if request.transport is None or request.transport.is_closing():
                    return response
                if offset < download.done:
                    size = _CHUNK_BYTES
                    if limit is not None:
                        size = min(size, limit - offset)
                    data = download.read(offset, size)
                    if not data:
                        break
                    await response.write(data)
                    offset += len(data)
                    download.note_read(offset)
                    continue
                if download.finished or download.failed:
                    break
                # Байты ещё не скачаны (или нет сети): держим сокет открытым —
                # Qt подождёт, а не получит конец файла посреди трека.
                await download.wait_change(1.0)
            await response.write_eof()
        except (ConnectionResetError, ClientConnectionError):
            logger.debug("HTTP proxy: плеер закрыл поток @%s", offset)
        return response

    @staticmethod
    def _headers_from_upstream(
        upstream: object, start: int, end: int | None
    ) -> tuple[int, dict[str, str], int | None]:
        raw = getattr(upstream, "headers", {})
        status = int(getattr(upstream, "status", 200))
        total = _total_from_content_range(raw.get("Content-Range"))
        if total is None and raw.get("Content-Length"):
            length = int(raw["Content-Length"])
            total = start + length if status == 206 else length

        last = end
        if total is not None:
            last = total - 1 if end is None else min(end, total - 1)

        out = {
            "Accept-Ranges": "bytes",
            "Content-Type": str(raw.get("Content-Type") or "audio/mpeg"),
            "Cache-Control": "no-store",
        }
        http_status = 200
        ranged = start > 0 or end is not None
        if ranged and total is not None and last is not None:
            http_status = 206
            out["Content-Range"] = f"bytes {start}-{last}/{total}"
        if last is not None:
            out["Content-Length"] = str(last - start + 1)
        return http_status, out, total


def _range_headers(
    start: int, end: int | None, total: int | None, content_type: str
) -> tuple[int, dict[str, str]]:
    """Заголовки ответа на Range-запрос, когда длина файла уже известна."""
    last = end
    if total is not None:
        last = total - 1 if end is None else min(end, total - 1)
    out = {
        "Accept-Ranges": "bytes",
        "Content-Type": content_type,
        "Cache-Control": "no-store",
    }
    status = 200
    if (start > 0 or end is not None) and total is not None and last is not None:
        status = 206
        out["Content-Range"] = f"bytes {start}-{last}/{total}"
    if last is not None:
        out["Content-Length"] = str(last - start + 1)
    return status, out

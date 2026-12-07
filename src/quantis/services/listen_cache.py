"""Кэш играющего трека (#28): трек докачивается во временный файл целиком.

Локальный прокси отдаёт Qt байты из этого файла. Если связь пропала, трек
доигрывает из уже скачанного, а загрузка тихо повторяется, пока сеть не
вернётся: плеер ждёт на открытом сокете 127.0.0.1, а не ловит ошибку.
Файл удаляется, как только начинает играть другой трек (или при выходе).

Раньше уже был буфер в temp-файле (``yandex_progressive_buffer``), но Qt
читал растущий файл напрямую и упирался в ранний EOF. Здесь Qt по-прежнему
ходит по HTTP, а «конец файла» отдаёт только прокси.
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout
from aiohttp.client_exceptions import ClientError

logger = logging.getLogger(__name__)

# Запас вперёд от того, что уже прочитал плеер. Песня (5–15 МБ) качается
# целиком сразу; многочасовой микс не тянем весь — около 15 мин при 320 кбит/с.
AHEAD_BYTES = 36 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
# Обрыв Wi-Fi TCP замечает через минуты: молчание сокета — тоже обрыв.
_TIMEOUT = ClientTimeout(total=None, sock_connect=10, sock_read=20)
_MAX_HTTP_ERRORS = 6
_RETRY_MAX_SEC = 10.0

UrlSource = Callable[[bool], Awaitable[str | None]]
"""Ссылка на CDN; ``True`` — старая протухла, нужна новая."""
SessionSource = Callable[[str], Awaitable[ClientSession]]


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "quantis_listen"


def clear_stale_files() -> None:
    """Файлы от прошлого запуска (программу могли закрыть аварийно)."""
    folder = cache_dir()
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        try:
            path.unlink()
        except OSError:
            logger.debug("Не удалось удалить %s", path, exc_info=True)


def _total_from_headers(status: int, headers, offset: int) -> int | None:
    match = re.search(r"/(\d+)\s*$", headers.get("Content-Range") or "")
    if match:
        return int(match.group(1))
    length = headers.get("Content-Length")
    if length and length.isdigit():
        return offset + int(length) if status == 206 else int(length)
    return None


class TrackDownload:
    """Последовательная загрузка одного трека во временный файл."""

    def __init__(
        self,
        name: str,
        url_source: UrlSource,
        session_source: SessionSource,
        *,
        chunk_for: Callable[[str], int | None] = lambda _url: None,
        ahead_bytes: int | None = None,
        on_complete: Callable[[Path, str], None] | None = None,
    ) -> None:
        folder = cache_dir()
        folder.mkdir(parents=True, exist_ok=True)
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
        self.path = folder / f"{safe}.part"
        self._url_source = url_source
        self._session_source = session_source
        self._chunk_for = chunk_for
        self._ahead = AHEAD_BYTES if ahead_bytes is None else ahead_bytes
        self._on_complete = on_complete
        self.total: int | None = None
        self.content_type = "audio/mpeg"
        self.done = 0
        """Скачано байт с начала файла (без дыр)."""
        self.finished = False
        self.failed = False
        """CDN не даёт докачать (не держит Range, 4xx) — дальше прокси сам."""
        self.offline = False
        """Последняя попытка оборвалась по сети; загрузка повторяется."""
        self._meta = asyncio.Event()
        self._changed = asyncio.Event()
        self._version = 0
        self._wanted = 0
        self._task: asyncio.Task | None = None
        self._file = None
        self._closed = False

    # ------------------------------------------------------------ состояние

    @property
    def has_meta(self) -> bool:
        return self._meta.is_set()

    @property
    def closed(self) -> bool:
        return self._closed or self._file is None

    @property
    def alive(self) -> bool:
        """Из кэша ещё можно играть: файл не сломан и загрузку не бросили."""
        return not self.failed and not self._closed and self._task is not None

    @property
    def waiting_for_network(self) -> bool:
        return self.offline and not self.finished and not self.failed

    def start(self) -> None:
        if self._task is None and not self._closed:
            self._file = open(self.path, "w+b")  # noqa: SIM115 — живёт с загрузкой
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def close(self) -> None:
        self._closed = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._file is not None:
            self._file.close()
            self._file = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            logger.debug("Не удалось удалить %s", self.path, exc_info=True)
        self.failed = True
        self._notify()

    # ------------------------------------------------------------ чтение

    def note_read(self, offset: int) -> None:
        """Плеер дочитал до ``offset`` — можно качать дальше."""
        if offset > self._wanted:
            self._wanted = offset
            self._notify()

    def read(self, offset: int, size: int) -> bytes:
        if self._file is None:
            return b""
        size = min(size, self.done - offset)
        if size <= 0:
            return b""
        # Чтение из страничного кэша ОС — микросекунды, в поток не выносим.
        self._file.seek(offset)
        return self._file.read(size)

    async def wait_meta(self, seconds: float) -> bool:
        if self.has_meta:
            return True
        try:
            await asyncio.wait_for(self._meta.wait(), seconds)
        except TimeoutError:
            return False
        return self.has_meta

    async def wait_change(
        self, seconds: float, *, after_version: int | None = None
    ) -> None:
        """Ждёт новых байт или смены состояния (не дольше ``seconds``)."""
        if after_version is not None and self._version != after_version:
            return
        event = self._changed
        try:
            await asyncio.wait_for(event.wait(), seconds)
        except TimeoutError:
            pass

    def _notify(self) -> None:
        # Замена Event будит всех ожидающих (и читателей, и _run) без гонки clear().
        self._version += 1
        previous = self._changed
        self._changed = asyncio.Event()
        previous.set()

    # ------------------------------------------------------------ загрузка

    async def _run(self) -> None:
        network_errors = 0
        http_errors = 0
        force_url = False
        try:
            while not self.finished and not self._closed:
                if self.total is not None and self.done >= self.total:
                    break
                while self.done - self._wanted > self._ahead and not self._closed:
                    ver = self._version
                    if self.done - self._wanted <= self._ahead:
                        break
                    await self.wait_change(30.0, after_version=ver)
                if self._closed:
                    break
                url = await self._safe_url(force_url)
                force_url = False
                if not url:
                    network_errors += 1
                    await self._backoff(network_errors)
                    continue
                try:
                    outcome = await self._fetch(url)
                except (ClientError, TimeoutError, OSError) as exc:
                    network_errors += 1
                    # Сначала повторяем по той же ссылке, потом берём новую.
                    force_url = network_errors > 1
                    logger.debug("Кэш трека: обрыв @%s (%s)", self.done, exc)
                    await self._backoff(network_errors)
                    continue
                network_errors = 0
                if outcome == "expired":
                    http_errors += 1
                    force_url = True
                elif outcome == "error":
                    http_errors += 1
                    await asyncio.sleep(1.0)
                if http_errors > _MAX_HTTP_ERRORS:
                    logger.warning("Кэш трека: CDN отказывает, @%s", self.done)
                    self.failed = True
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Кэш трека: сбой загрузки", exc_info=True)
            self.failed = True
        finally:
            self.offline = False
            if (
                not self.failed
                and not self._closed
                and (self.total is None or self.done >= self.total)
            ):
                self.finished = True
                if self._on_complete is not None and self.done > 0:
                    try:
                        if self._file is not None:
                            self._file.flush()
                        self._on_complete(self.path, self.content_type)
                    except Exception:
                        logger.debug(
                            "Кэш трека: ошибка сохранения в LRU", exc_info=True
                        )
            self._meta.set()  # никто не ждёт заголовков вечно
            self._notify()

    async def _safe_url(self, force: bool) -> str | None:
        try:
            return await self._url_source(force)
        except Exception:
            logger.debug("Кэш трека: нет ссылки", exc_info=True)
            return None

    async def _backoff(self, attempt: int) -> None:
        self.offline = True
        self._notify()
        await asyncio.sleep(min(_RETRY_MAX_SEC, 0.5 * 2 ** min(attempt, 5)))

    async def _fetch(self, url: str) -> str:
        """Одна попытка: качает с ``done``; ``ok``/``expired``/``error``."""
        offset = self.done
        chunk = self._chunk_for(url)
        range_end = "" if chunk is None else str(offset + chunk - 1)
        if chunk is not None and self.total is not None:
            range_end = str(min(offset + chunk, self.total) - 1)
        session = await self._session_source(url)
        async with session.get(
            url,
            headers={"Range": f"bytes={offset}-{range_end}"},
            allow_redirects=True,
            timeout=_TIMEOUT,
        ) as response:
            if response.status in (403, 410):
                return "expired"
            if response.status == 416:
                self.finished = True
                return "ok"
            if response.status >= 400:
                logger.debug("Кэш трека: CDN %s @%s", response.status, offset)
                return "error"
            if response.status != 206 and offset > 0:
                logger.warning("Кэш трека: CDN не поддерживает Range")
                self.failed = True
                return "ok"
            if not self.has_meta:
                self.total = _total_from_headers(
                    response.status, response.headers, offset
                )
                self.content_type = str(
                    response.headers.get("Content-Type") or "audio/mpeg"
                )
                self._meta.set()
            async for data in response.content.iter_chunked(_CHUNK_BYTES):
                if not data or self._file is None:
                    break
                self._file.seek(self.done)
                self._file.write(data)
                self._file.flush()
                self.done += len(data)
                self.offline = False
                self._notify()
                if self.done - self._wanted > self._ahead:
                    # Запаса хватит: отпускаем сокет, дальше докачаем с Range.
                    return "ok"
            if chunk is None and self.total is None:
                self.finished = True  # без длины — конец ответа и есть конец
            return "ok"

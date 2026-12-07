"""Локальный HTTP-прокси: звук играет сразу и доигрывает при обрыве сети.

QMediaPlayer не умеет передавать заголовки запроса, а без нужных (их даёт
yt-dlp) googlevideo не отвечает. Плеер ходит на 127.0.0.1, прокси — к CDN:
с заголовками, кусками по Range (большие сплошные загрузки YouTube режет).
Ссылка протухла (403) — берётся новая.

Играющий трек прокси докачивает вперёд во временный файл (_Buffer) и отдаёт
плееру байты из него. Пропала сеть — плеер доигрывает уже скачанное, а
загрузка переподключается с паузами и продолжает с того же места; плеер всё
это время ждёт на открытом сокете. Сдаётся, только если прогресса нет
_STALL_LIMIT секунд. Длинные миксы качаются не целиком, а с запасом _AHEAD
вперёд. Файл удаляется, когда начинает играть другой трек, и при выходе.
Так же, как в настольном Quantis (listen_cache), только на stdlib.

Через прокси идут YouTube (/yt/<id>) и прямые файлы Яндекса и SoundCloud
(/d/<ключ>); HLS SoundCloud плеер берёт сам.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import net_proxy
import sources

log = logging.getLogger(__name__)

_CHUNK = 8 * 1024 * 1024  # кусок у CDN
_CHUNK_READ = 64 * 1024  # читаем у CDN и пишем плееру
_RECONNECTS = 6  # прямая отдача (перемотка далеко вперёд), без буфера
_TIMEOUT = 20
_AHEAD = 80 * 1024 * 1024  # запас вперёд от того, что прочитал плеер
_JUMP = 4 * 1024 * 1024  # запрос дальше скачанного на столько — мимо буфера
_STALL_LIMIT = 120.0  # столько ждём сеть, потом плеер получит обрыв
_BACKOFF = (1.0, 2.0, 4.0, 5.0)  # паузы между переподключениями

Opener = Callable[[int, int], object]  # (start, end) -> ответ с read()


class DirectRangeError(Exception):
    """Диапазон вытеснен или диск заполнен: продолжить напрямую с этого байта."""


class StreamStalledError(RuntimeError):
    """Сети нет дольше _STALL_LIMIT: трек дальше не докачать."""


class StreamClosedError(RuntimeError):
    """Буфер закрыт: играет другой трек или приложение выходит."""


def _ssl_context() -> ssl.SSLContext:
    # Сертификаты — как у yt-dlp: certifi.where() (на телефоне — свой certifi.py).
    import certifi

    cafile = certifi.where()
    return ssl.create_default_context(cafile=cafile or None)


def _parse_range(header: str | None, total: int) -> tuple[int, int]:
    """(первый, последний) байт запроса, включительно; «bytes=-N» — хвост."""
    text = (header or "").strip()
    suffix = re.fullmatch(r"bytes=-(\d+)", text, re.I)
    if suffix:
        return max(0, total - int(suffix.group(1))), total - 1
    match = re.match(r"bytes=(\d+)-(\d+)?", text, re.I)
    if not match:
        return 0, total - 1
    last = int(match.group(2)) if match.group(2) else total - 1
    return int(match.group(1)), min(last, total - 1)


class _Buffer:
    """Файл трека, который докачивается в фоне с начала, с запасом вперёд."""

    def __init__(
        self,
        key: str,
        total: int,
        opener: Opener,
        path: Path,
        *,
        ahead: int = _AHEAD,
        tail: int = 16 * 1024 * 1024,
        stall_limit: float = _STALL_LIMIT,
    ) -> None:
        self.key = key
        self.total = total
        self._opener = opener
        self.opener = opener
        self._path = path
        self._capacity = ahead + tail
        self._first = 0
        self.disk_full = False
        self._ahead = ahead
        self._stall_limit = stall_limit
        self.have = 0  # скачано подряд с начала
        self._served = 0  # докуда плеер уже просил
        self._progress_at = time.monotonic()
        self._cond = threading.Condition()
        self._closed = threading.Event()
        # Чтение, запись и закрытие файла — под одним замком: иначе закрытый
        # дескриптор мог успеть достаться новому файлу, и чужие байты.
        self._io = threading.Lock()
        self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
        self._thread = threading.Thread(target=self._download, name=f"buffer-{key}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _download(self) -> None:
        failures = 0
        while self.have < self.total and not self._closed.is_set():
            with self._cond:
                # Запас набран: ждём, пока плеер прочитает половину — иначе
                # на ровном воспроизведении шли бы запросы по 64 КБ.
                if self.have - self._served >= self._ahead:
                    while (
                        self.have - self._served >= self._ahead // 2
                        and not self._closed.is_set()
                    ):
                        self._cond.wait(0.5)
                start = self.have
                end = min(start + _CHUNK, self._served + self._ahead, self.total) - 1
            if self._closed.is_set():
                return
            got = 0
            try:
                with self._opener(start, end) as response:
                    while self.have <= end and not self._closed.is_set():
                        data = response.read(min(_CHUNK_READ, end - self.have + 1))
                        if not data:
                            break
                        self._write(data, self.have)
                        got += len(data)
                        with self._cond:
                            self.have += len(data)
                            self._progress_at = time.monotonic()
                            self._cond.notify_all()
                if self.have <= end and not self._closed.is_set():
                    raise ConnectionError("CDN отдал меньше, чем просили")
                failures = 0
            except Exception as exc:
                if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                    self.disk_full = True
                    self.close()
                    return
                if self._closed.is_set():
                    return
                if got:
                    failures = 0  # сеть была: пауза снова с короткой
                pause = _BACKOFF[min(failures, len(_BACKOFF) - 1)]
                failures += 1
                log.info("proxy: %s оборван на %d (%s), повтор через %.0f с", self.key, self.have, exc, pause)
                self._closed.wait(pause)

    def _write(self, data: bytes, offset: int) -> None:
        """Весь кусок в файл (pwrite может записать часть — например, мало места)."""
        view = memoryview(data)
        with self._io:
            while view:
                if self._closed.is_set():
                    raise StreamClosedError(self.key)
                index = offset % self._capacity
                part = view[:self._capacity - index]
                written = os.pwrite(self._fd, part, index)
                if written == 0:
                    raise OSError(errno.ENOSPC, "Нет места для буфера")
                self._first = max(0, offset + written - self._capacity)
                view, offset = view[written:], offset + written

    def read(self, offset: int, size: int) -> bytes:
        """Байты с offset (не больше size); ждёт, пока докачаются."""
        with self._cond:
            self._served = max(self._served, offset)
            self._cond.notify_all()
            waited_from = time.monotonic()
            while self.have <= offset:
                if self.disk_full:
                    raise DirectRangeError
                if self._closed.is_set():
                    raise StreamClosedError(self.key)
                since = time.monotonic() - max(self._progress_at, waited_from)
                if since > self._stall_limit:
                    raise StreamStalledError(f"{self.key}: нет сети {since:.0f} с")
                self._cond.wait(0.5)
            if self.disk_full:
                raise DirectRangeError
            if self._closed.is_set():
                raise StreamClosedError(self.key)
            size = min(size, self.have - offset)
            self._served = max(self._served, offset + size)
            self._cond.notify_all()
        with self._io:
            if self.disk_full:
                raise DirectRangeError
            if self._closed.is_set():
                raise StreamClosedError(self.key)
            if offset < self._first:
                raise DirectRangeError
            index = offset % self._capacity
            return os.pread(self._fd, min(size, self._capacity - index), index)

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self) -> None:
        """Без ожидания загрузчика: его запрос к CDN может висеть до _TIMEOUT,
        а закрывают и из потока интерфейса. Он увидит _closed и выйдет сам;
        писать в закрытый файл ему не даст замок _io."""
        self._closed.set()
        with self._cond:
            self._cond.notify_all()
        with self._io:
            if self._fd is not None:
                with contextlib.suppress(OSError):
                    os.close(self._fd)
                self._fd = None
        with contextlib.suppress(OSError):
            self._path.unlink()


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        log.debug("proxy: " + format, *args)

    def do_HEAD(self) -> None:
        self._serve(body=False)

    def do_GET(self) -> None:
        self._serve(body=True)

    def _serve(self, *, body: bool) -> None:
        match = re.fullmatch(r"/(yt|d)/([\w-]{1,64})", self.path)
        if not match:
            self.send_error(404)
            return
        kind, ident = match.groups()
        key = f"{kind}-{ident}"
        try:
            opener, total, content_type = self.server.source_for(kind, ident)
        except Exception as exc:
            log.warning("proxy: нет ссылки на %s: %s", key, exc)
            self.send_error(502)
            return
        start, last = _parse_range(self.headers.get("Range"), total)
        if start > last:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{total}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        partial = self.headers.get("Range") is not None
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - start + 1))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{last}/{total}")
        self.end_headers()
        if not body:
            return
        try:
            buffer = self.server.buffer_for(key, total, opener, start=start)
            offset = start
            if buffer is not None and start <= buffer.have + _JUMP:
                while offset <= last:
                    try:
                        data = buffer.read(offset, min(_CHUNK_READ, last - offset + 1))
                    except DirectRangeError:
                        break
                    self.wfile.write(data)
                    offset += len(data)
            if offset <= last and not _pump(opener, offset, last, self.wfile):
                self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            pass  # плеер закрыл соединение: перемотка или другой трек
        except (StreamClosedError, StreamStalledError) as exc:
            # Тело недодано: соединение закрываем, иначе плеер по keep-alive
            # ждал бы остаток Content-Length вечно. Обрыв увидит backend.
            log.warning("proxy: %s", exc)
            self.close_connection = True


def _pump(opener: Opener, start: int, last: int, out) -> bool:
    """Байты start..last (включительно) — напрямую, кусками, с переподключением.

    False — CDN так и не отдал всё (тело недодано)."""
    offset = start
    failures = 0
    while offset <= last:
        chunk_end = min(offset + _CHUNK - 1, last)
        before = offset
        try:
            with opener(offset, chunk_end) as response:
                while offset <= chunk_end:
                    data = response.read(min(_CHUNK_READ, chunk_end - offset + 1))
                    if not data:
                        break
                    out.write(data)
                    offset += len(data)
            if offset <= chunk_end:
                raise ConnectionError("CDN отдал меньше, чем просили")
            failures = 0
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as exc:
            if offset > before:
                failures = 0  # что-то пришло: сеть есть
            failures += 1
            if failures > _RECONNECTS:
                log.warning("proxy: CDN оборвал поток на %d: %s", offset, exc)
                return False
            time.sleep(_BACKOFF[min(failures - 1, len(_BACKOFF) - 1)])
    return True


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # Android MediaPlayer резко закрывает сокет при переключении трека — это норма.
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)

    def __init__(self, cache_dir: Path) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self._ssl = _ssl_context()
        self._cache_dir = cache_dir
        # .part прошлого запуска (Android мог убить процесс) — вон.
        for leftover in cache_dir.glob("*.part") if cache_dir.is_dir() else ():
            with contextlib.suppress(OSError):
                leftover.unlink()
        self._disk_full_key = None
        self._buffer_seq = 0
        self._sizes: dict[str, tuple[int, str]] = {}
        # Прямые файлы: ключ -> [ссылка, функция за свежей ссылкой].
        self._direct: dict[str, list] = {}
        self._buffer: _Buffer | None = None
        self._lock = threading.Lock()

    # --- источники ---------------------------------------------------------

    def source_for(self, kind: str, ident: str) -> tuple[Opener, int, str]:
        """Как открыть кусок, размер файла и тип содержимого."""
        key = f"{kind}-{ident}"
        with self._lock:
            live = self._buffer
        if live is not None and live.key == key and not live.closed and key in self._sizes:
            # Трек уже качается: перемотка в скачанное — без сети и без
            # youtube_stream (протухшая ссылка без сети давала бы 502).
            return live.opener, *self._sizes[key]
        if kind == "yt":
            stream = sources.youtube_stream(ident)

            def opener(start: int, end: int):
                return self._open_youtube(ident, start, end)

            total = stream.size or self._probe(key, opener)[0]
            self._sizes[key] = (total, stream.content_type)
            return opener, total, stream.content_type
        if ident not in self._direct:
            raise KeyError(f"неизвестный трек {ident}")

        def direct(start: int, end: int):
            return self._open_direct(ident, start, end)

        total, content_type = self._probe(key, direct)
        return direct, total, content_type

    def _request(self, url: str, headers: dict, start: int, end: int, proxy: str = ""):
        request = urllib.request.Request(url, headers={**headers, "Range": f"bytes={start}-{end}"})
        return net_proxy.open_request(request, proxy, self._ssl, _TIMEOUT)

    def _open_youtube(self, video_id: str, start: int, end: int):
        stream = sources.youtube_stream(video_id)
        try:
            return self._request(stream.url, stream.headers, start, end, stream.proxy)
        except urllib.error.HTTPError as exc:
            if exc.code != 403:
                raise
            stream = sources.youtube_stream(video_id, fresh=True)  # ссылка протухла
            return self._request(stream.url, stream.headers, start, end, stream.proxy)

    def _open_direct(self, ident: str, start: int, end: int):
        entry = self._direct[ident]
        headers = {"User-Agent": "Quantis"}
        try:
            return self._request(entry[0], headers, start, end)
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403, 404, 410):
                raise
            entry[0] = entry[1]()  # подписанная ссылка протухла — свежая
            return self._request(entry[0], headers, start, end)

    def _probe(self, key: str, opener: Opener) -> tuple[int, str]:
        """Размер из Content-Range и тип — по запросу первого байта."""
        found = self._sizes.get(key)
        if found is None:
            with opener(0, 0) as response:
                content_range = response.headers.get("Content-Range", "")
                content_type = response.headers.get("Content-Type", "audio/mpeg")
            size = re.search(r"/(\d+)\s*$", content_range)
            if not size:
                raise RuntimeError("CDN не сообщил размер файла")
            found = self._sizes[key] = (int(size.group(1)), content_type)
        return found

    def register_direct(self, ident: str, url: str, refresh: Callable[[], str]) -> None:
        with self._lock:
            entry = self._direct.get(ident)
            if entry is None:
                self._direct[ident] = [url, refresh]
            else:  # свежая ссылка — со следующего запроса к CDN
                entry[0], entry[1] = url, refresh

    # --- буфер играющего трека --------------------------------------------

    def buffer_for(
        self, key: str, total: int, opener: Opener, *, start: int = 0
    ) -> _Buffer | None:
        """Буфер трека key; новый — только запросом от начала файла.

        Запрос хвоста (метаданные) или запоздалый запрос прошлого трека
        буфер не заводит и чужой не закрывает: None, отдаём напрямую.
        Создаётся под замком: два одновременных запроса получают один."""
        with self._lock:
            buffer = self._buffer
            if buffer is not None and buffer.key == key and not buffer.closed:
                return buffer
            if self._disk_full_key == key or (buffer and buffer.key == key and buffer.disk_full):
                return None
            if start > _JUMP:
                return None
            self._buffer_seq += 1
            path = self._cache_dir / f"{key}-{self._buffer_seq}.part"
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                fresh = _Buffer(key, total, opener, path)
            except OSError as exc:
                if exc.errno != errno.ENOSPC:
                    raise
                self._disk_full_key = key
                return None
            self._disk_full_key = None
            old, self._buffer = buffer, fresh
            self._buffer.start()
        if old is not None:
            old.close()
        return fresh

    def has_buffer(self, key: str) -> bool:
        with self._lock:
            return self._buffer is not None and self._buffer.key == key and not self._buffer.closed

    def drop_buffer(self) -> None:
        with self._lock:
            old, self._buffer = self._buffer, None
        if old is not None:
            old.close()


def _direct_ident(result) -> str:
    raw = f"{result.source}-{result.track_id}"
    return re.sub(r"[^\w-]", "_", raw)[:64]


class StreamProxy:
    """Сервер в фоновом потоке; url_for() / url_for_direct() — адреса для QMediaPlayer."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        base = cache_dir or Path(tempfile.gettempdir()) / "quantis-mobile"
        self._server = _Server(base / "stream")
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="stream-proxy", daemon=True
        )
        self._thread.start()

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def url_for(self, video_id: str) -> str:
        return f"http://127.0.0.1:{self.port}/yt/{video_id}"

    def url_for_direct(self, result, url: str, refresh: Callable[[], str]) -> str:
        """Прямой файл Яндекса или SoundCloud — через буфер прокси."""
        ident = _direct_ident(result)
        self._server.register_direct(ident, url, refresh)
        return f"http://127.0.0.1:{self.port}/d/{ident}"

    def is_proxied(self, url: str) -> bool:
        return url.startswith(f"http://127.0.0.1:{self.port}/")

    def buffering(self, url: str) -> bool:
        """Буфер этого адреса жив (сеть пропала — он ждёт и докачает)."""
        match = re.search(r"/(yt|d)/([\w-]+)$", url)
        return bool(match) and self._server.has_buffer(f"{match.group(1)}-{match.group(2)}")

    def stop_buffering(self) -> None:
        """Играет файл с телефона или ничего: временный файл не нужен."""
        self._server.drop_buffer()

    def close(self) -> None:
        self._server.drop_buffer()
        self._server.shutdown()
        self._server.server_close()

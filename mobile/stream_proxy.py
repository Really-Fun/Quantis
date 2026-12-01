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

import sources

log = logging.getLogger(__name__)

_CHUNK = 8 * 1024 * 1024  # кусок у CDN
_CHUNK_READ = 64 * 1024  # читаем у CDN и пишем плееру
_RECONNECTS = 6  # прямая отдача (перемотка далеко вперёд), без буфера
_TIMEOUT = 20
_AHEAD = 36 * 1024 * 1024  # запас вперёд от того, что прочитал плеер
_JUMP = 4 * 1024 * 1024  # запрос дальше скачанного на столько — мимо буфера
_STALL_LIMIT = 120.0  # столько ждём сеть, потом плеер получит обрыв
_BACKOFF = (1.0, 2.0, 4.0, 5.0)  # паузы между переподключениями

Opener = Callable[[int, int], object]  # (start, end) -> ответ с read()


class StreamStalledError(RuntimeError):
    """Сети нет дольше _STALL_LIMIT: трек дальше не докачать."""


class StreamClosedError(RuntimeError):
    """Буфер закрыт: играет другой трек или приложение выходит."""


def _ssl_context() -> ssl.SSLContext:
    # Сертификаты — как у yt-dlp: certifi.where() (на телефоне — свой certifi.py).
    import certifi

    cafile = certifi.where()
    return ssl.create_default_context(cafile=cafile or None)


def _parse_range(header: str | None) -> tuple[int, int | None]:
    match = re.match(r"bytes=(\d+)-(\d+)?", (header or "").strip(), re.I)
    if not match:
        return 0, None
    return int(match.group(1)), int(match.group(2)) if match.group(2) else None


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
        stall_limit: float = _STALL_LIMIT,
    ) -> None:
        self.key = key
        self.total = total
        self._opener = opener
        self._path = path
        self._ahead = ahead
        self._stall_limit = stall_limit
        self.have = 0  # скачано подряд с начала
        self._served = 0  # докуда плеер уже просил
        self._progress_at = time.monotonic()
        self._cond = threading.Condition()
        self._closed = threading.Event()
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
                        os.pwrite(self._fd, data, self.have)
                        got += len(data)
                        with self._cond:
                            self.have += len(data)
                            self._progress_at = time.monotonic()
                            self._cond.notify_all()
                if self.have <= end and not self._closed.is_set():
                    raise ConnectionError("CDN отдал меньше, чем просили")
                failures = 0
            except Exception as exc:
                if self._closed.is_set():
                    return
                if got:
                    failures = 0  # сеть была: пауза снова с короткой
                pause = _BACKOFF[min(failures, len(_BACKOFF) - 1)]
                failures += 1
                log.info("proxy: %s оборван на %d (%s), повтор через %.0f с", self.key, self.have, exc, pause)
                self._closed.wait(pause)

    def read(self, offset: int, size: int) -> bytes:
        """Байты с offset (не больше size); ждёт, пока докачаются."""
        with self._cond:
            self._served = max(self._served, offset)
            self._cond.notify_all()
            waited_from = time.monotonic()
            while self.have <= offset:
                if self._closed.is_set():
                    raise StreamClosedError(self.key)
                since = time.monotonic() - max(self._progress_at, waited_from)
                if since > self._stall_limit:
                    raise StreamStalledError(f"{self.key}: нет сети {since:.0f} с")
                self._cond.wait(0.5)
            if self._closed.is_set():
                raise StreamClosedError(self.key)
            size = min(size, self.have - offset)
            self._served = max(self._served, offset + size)
            self._cond.notify_all()
        return os.pread(self._fd, size, offset)

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self) -> None:
        self._closed.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=_TIMEOUT + 1)
        with contextlib.suppress(OSError):
            os.close(self._fd)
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
        start, end = _parse_range(self.headers.get("Range"))
        last = total - 1 if end is None else min(end, total - 1)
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
            buffer = self.server.buffer_for(key, total, opener)
            if start <= buffer.have + _JUMP:
                offset = start
                while offset <= last:
                    data = buffer.read(offset, min(_CHUNK_READ, last - offset + 1))
                    self.wfile.write(data)
                    offset += len(data)
            else:  # перемотка далеко вперёд: напрямую, буфер качает своё
                _pump(opener, start, last, self.wfile)
        except (BrokenPipeError, ConnectionResetError, StreamClosedError):
            pass  # плеер закрыл соединение: перемотка или другой трек
        except StreamStalledError as exc:
            log.warning("proxy: %s", exc)  # плеер получит обрыв, backend повторит


def _pump(opener: Opener, start: int, last: int, out) -> None:
    """Байты start..last (включительно) — напрямую, кусками, с переподключением."""
    offset = start
    failures = 0
    while offset <= last:
        chunk_end = min(offset + _CHUNK - 1, last)
        try:
            with opener(offset, chunk_end) as response:
                while offset <= chunk_end:
                    data = response.read(min(_CHUNK_READ, chunk_end - offset + 1))
                    if not data:
                        break
                    out.write(data)
                    offset += len(data)
            failures = 0
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as exc:
            failures += 1
            if failures > _RECONNECTS:
                log.warning("proxy: CDN оборвал поток на %d: %s", offset, exc)
                return
            time.sleep(_BACKOFF[min(failures - 1, len(_BACKOFF) - 1)])


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cache_dir: Path) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self._ssl = _ssl_context()
        self._cache_dir = cache_dir
        self._sizes: dict[str, tuple[int, str]] = {}
        # Прямые файлы: ключ -> [ссылка, функция за свежей ссылкой].
        self._direct: dict[str, list] = {}
        self._buffer: _Buffer | None = None
        self._lock = threading.Lock()

    # --- источники ---------------------------------------------------------

    def source_for(self, kind: str, ident: str) -> tuple[Opener, int, str]:
        """Как открыть кусок, размер файла и тип содержимого."""
        if kind == "yt":
            stream = sources.youtube_stream(ident)

            def opener(start: int, end: int):
                return self._open_youtube(ident, start, end)

            total = stream.size or self._probe(f"yt-{ident}", opener)[0]
            return opener, total, stream.content_type
        if ident not in self._direct:
            raise KeyError(f"неизвестный трек {ident}")

        def direct(start: int, end: int):
            return self._open_direct(ident, start, end)

        total, content_type = self._probe(f"d-{ident}", direct)
        return direct, total, content_type

    def _request(self, url: str, headers: dict, start: int, end: int):
        request = urllib.request.Request(url, headers={**headers, "Range": f"bytes={start}-{end}"})
        return urllib.request.urlopen(request, timeout=_TIMEOUT, context=self._ssl)

    def _open_youtube(self, video_id: str, start: int, end: int):
        stream = sources.youtube_stream(video_id)
        try:
            return self._request(stream.url, stream.headers, start, end)
        except urllib.error.HTTPError as exc:
            if exc.code != 403:
                raise
            stream = sources.youtube_stream(video_id, fresh=True)  # ссылка протухла
            return self._request(stream.url, stream.headers, start, end)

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
            else:
                entry[1] = refresh  # ссылку не трогаем: буфер, может, уже качает

    # --- буфер играющего трека --------------------------------------------

    def buffer_for(self, key: str, total: int, opener: Opener) -> _Buffer:
        with self._lock:
            buffer = self._buffer
            if buffer is not None and buffer.key == key and not buffer.closed:
                return buffer
            old, self._buffer = buffer, None
        if old is not None:
            old.close()
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        buffer = _Buffer(key, total, opener, self._cache_dir / f"{key}.part")
        buffer.start()
        with self._lock:
            racer, self._buffer = self._buffer, buffer
        if racer is not None:  # два запроса разом — живёт последний
            racer.close()
        return buffer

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

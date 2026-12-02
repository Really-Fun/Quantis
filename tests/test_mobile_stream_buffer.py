"""Буфер играющего трека в прокси Quantis Mobile: обрыв сети не обрывает трек."""

import io
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import stream_proxy  # noqa: E402
from stream_proxy import _Buffer  # noqa: E402

DATA = bytes(range(256)) * 4096  # 1 МиБ


class FlakyOpener:
    """Источник по Range, который рвёт соединение и «теряет сеть» на время."""

    def __init__(self, data: bytes, *, cut_every: int = 0, offline_for: float = 0.0):
        self.data = data
        self.cut_every = cut_every  # оборвать чтение после стольких байт
        self.offline_until = 0.0
        self.offline_for = offline_for
        self.opens = 0

    def __call__(self, start: int, end: int):
        self.opens += 1
        if time.monotonic() < self.offline_until:
            raise OSError("Network is unreachable")
        chunk = self.data[start : end + 1]
        if self.cut_every and len(chunk) > self.cut_every:
            chunk = chunk[: self.cut_every]
            if self.offline_for:
                self.offline_until = time.monotonic() + self.offline_for
            return _Cut(chunk)
        return io.BytesIO(chunk)


class _Cut(io.BytesIO):
    """Отдаёт кусок, потом падает, как оборванный сокет."""

    def read(self, n=-1):
        data = super().read(n)
        if not data:
            raise ConnectionResetError("Connection reset by peer")
        return data


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch):
    monkeypatch.setattr(stream_proxy, "_BACKOFF", (0.01, 0.02, 0.05))


def read_all(buf: _Buffer, start: int = 0, last: int | None = None) -> bytes:
    last = buf.total - 1 if last is None else last
    out = bytearray()
    offset = start
    while offset <= last:
        data = buf.read(offset, min(64 * 1024, last - offset + 1))
        out += data
        offset += len(data)
    return bytes(out)


def make(opener, tmp_path, **kw) -> _Buffer:
    buf = _Buffer("k", len(DATA), opener, tmp_path / "k.part", **kw)
    buf.start()
    return buf


def test_whole_file_comes_through(tmp_path):
    buf = make(FlakyOpener(DATA), tmp_path)
    try:
        assert read_all(buf) == DATA
    finally:
        buf.close()


def test_connection_cuts_are_resumed_from_offset(tmp_path):
    opener = FlakyOpener(DATA, cut_every=100_000)
    buf = make(opener, tmp_path)
    try:
        assert read_all(buf) == DATA
        assert opener.opens > 5  # переподключался, а не качал заново
    finally:
        buf.close()


def test_short_network_loss_is_waited_out(tmp_path):
    opener = FlakyOpener(DATA, cut_every=300_000, offline_for=0.3)
    buf = make(opener, tmp_path, stall_limit=5.0)
    try:
        assert read_all(buf) == DATA
    finally:
        buf.close()


def test_gives_up_after_stall_limit(tmp_path):
    opener = FlakyOpener(DATA, cut_every=200_000, offline_for=60)
    buf = make(opener, tmp_path, stall_limit=0.4)
    try:
        with pytest.raises(stream_proxy.StreamStalledError):
            read_all(buf)
    finally:
        buf.close()


def test_read_ahead_is_limited(tmp_path):
    buf = make(FlakyOpener(DATA), tmp_path, ahead=128 * 1024)
    try:
        time.sleep(0.3)
        assert buf.have <= 128 * 1024 + stream_proxy._CHUNK_READ * 2
        assert read_all(buf) == DATA  # чтение двигает окно дальше
    finally:
        buf.close()


def test_read_from_middle(tmp_path):
    buf = make(FlakyOpener(DATA), tmp_path)
    try:
        assert read_all(buf, 500_000, 600_000) == DATA[500_000:600_001]
    finally:
        buf.close()


def test_close_removes_file_and_wakes_readers(tmp_path):
    opener = FlakyOpener(DATA, cut_every=1000, offline_for=60)
    buf = make(opener, tmp_path, stall_limit=30)
    errors = []

    def reader():
        try:
            read_all(buf)
        except Exception as exc:  # закрытие должно разбудить ждущего
            errors.append(exc)

    t = threading.Thread(target=reader)
    t.start()
    time.sleep(0.2)
    buf.close()
    t.join(2)
    assert not t.is_alive()
    assert errors
    assert not (tmp_path / "k.part").exists()


def test_proxy_serves_direct_file_through_cuts(tmp_path):
    """Сквозь настоящий HTTP: CDN рвёт соединения, плеер получает файл целиком."""
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    cuts = {"left": 3}

    class Origin(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            start, end = stream_proxy._parse_range(self.headers.get("Range"), len(DATA))
            body = DATA[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if cuts["left"] > 0 and len(body) > 200_000:
                cuts["left"] -= 1
                self.wfile.write(body[:150_000])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

    origin = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
    threading.Thread(target=origin.serve_forever, daemon=True).start()
    proxy = stream_proxy.StreamProxy(tmp_path)
    try:
        url = f"http://127.0.0.1:{origin.server_address[1]}/track.mp3"
        track = SimpleNamespace(source="yandex", track_id="42")
        local = proxy.url_for_direct(track, url, lambda: url)
        assert proxy.is_proxied(local)
        with urllib.request.urlopen(local, timeout=20) as response:
            got = response.read()
        assert got == DATA
        assert cuts["left"] == 0  # обрывы были и пережиты
        assert proxy.buffering(local)
        with urllib.request.urlopen(
            urllib.request.Request(local, headers={"Range": "bytes=1000-1999"}), timeout=20
        ) as response:
            assert response.status == 206
            assert response.read() == DATA[1000:2000]
    finally:
        proxy.close()
        origin.shutdown()
    assert not list((tmp_path / "stream").glob("*.part"))  # файл убран при выходе


def test_suffix_range_is_parsed():
    assert stream_proxy._parse_range("bytes=-128", 1000) == (872, 999)
    assert stream_proxy._parse_range("bytes=10-", 1000) == (10, 999)
    assert stream_proxy._parse_range("bytes=10-19", 1000) == (10, 19)
    assert stream_proxy._parse_range(None, 1000) == (0, 999)


def _server(tmp_path):
    return stream_proxy._Server(tmp_path / "stream")


def test_concurrent_buffer_for_same_key_shares_one_buffer(tmp_path):
    server = _server(tmp_path)
    got = []
    barrier = threading.Barrier(4)

    def grab():
        barrier.wait()
        got.append(server.buffer_for("k", len(DATA), FlakyOpener(DATA)))

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    try:
        assert len({id(b) for b in got}) == 1
        assert read_all(got[0]) == DATA
    finally:
        server.drop_buffer()
        server.server_close()


def test_late_tail_request_of_old_track_keeps_current_buffer(tmp_path):
    server = _server(tmp_path)
    try:
        current = server.buffer_for("b", len(DATA), FlakyOpener(DATA))
        big = 60 * 1024 * 1024  # трек на 60 МБ, запрос его хвоста
        assert server.buffer_for("a", big, FlakyOpener(DATA), start=big - 100) is None
        assert not current.closed
    finally:
        server.drop_buffer()
        server.server_close()


def test_close_does_not_block_on_a_hung_download(tmp_path):
    hang = threading.Event()

    class Hung(io.BytesIO):
        def read(self, n=-1):
            hang.wait(10)
            return b""

    buf = make(lambda s, e: Hung(), tmp_path)
    time.sleep(0.1)
    t0 = time.monotonic()
    buf.close()
    assert time.monotonic() - t0 < 1.0
    hang.set()


def test_leftover_parts_are_removed_on_start(tmp_path):
    stream_dir = tmp_path / "stream"
    stream_dir.mkdir()
    (stream_dir / "old.part").write_bytes(b"x")
    proxy = stream_proxy.StreamProxy(tmp_path)
    try:
        assert not (stream_dir / "old.part").exists()
    finally:
        proxy.close()


def test_long_file_wraps_and_old_range_bypasses(tmp_path):
    data = bytes((i // 177) % 251 for i in range(len(DATA)))
    buf = make(FlakyOpener(data), tmp_path, ahead=55000, tail=28000)
    try:
        assert read_all(buf) == data
        assert (tmp_path / "k.part").stat().st_size <= 83000
        assert read_all(buf, len(data) - 1000) == data[-1000:]
        with pytest.raises(stream_proxy.DirectRangeError):
            buf.read(0, 100)
    finally:
        buf.close()


def test_enospc_continues_directly(tmp_path, monkeypatch):
    import errno

    def full(*_):
        raise OSError(errno.ENOSPC, "Нет места")

    monkeypatch.setattr(stream_proxy.os, "pwrite", full)
    opener = FlakyOpener(DATA)
    buf = make(opener, tmp_path, stall_limit=0.1)
    try:
        with pytest.raises(stream_proxy.DirectRangeError):
            buf.read(0, 128)
        assert buf.closed
        assert opener.opens == 1
    finally:
        buf.close()


def test_handler_resumes_at_first_missing_byte_after_enospc(tmp_path, monkeypatch):
    import errno
    from types import SimpleNamespace

    data = bytes((i // 177) % 251 for i in range(len(DATA)))
    opener = FlakyOpener(data)
    original = stream_proxy.os.pwrite

    def full(fd, view, offset):
        if offset >= 77_777:
            raise OSError(errno.ENOSPC, "Нет места")
        return original(fd, view[:77_777 - offset], offset)

    monkeypatch.setattr(stream_proxy.os, "pwrite", full)
    buf = make(opener, tmp_path, ahead=55000)
    handler = object.__new__(stream_proxy._Handler)
    handler.server = SimpleNamespace(
        source_for=lambda *_: (opener, len(data), "audio/mpeg"),
        buffer_for=lambda *_, **kw: buf,
    )
    handler.path = "/yt/id"
    handler.headers = {}
    handler.wfile = io.BytesIO()
    handler.send_response = handler.send_header = lambda *_: None
    handler.end_headers = lambda: None
    try:
        handler.do_GET()
        assert handler.wfile.getvalue() == data
        assert buf.closed
    finally:
        buf.close()

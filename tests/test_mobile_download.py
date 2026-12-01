"""Докачка после обрыва не должна терять уже полученные байты."""

import sys
from pathlib import Path

import pytest
import yt_dlp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import offline  # noqa: E402
import sources  # noqa: E402


@pytest.fixture
def download(tmp_path, monkeypatch):
    calls, pauses = [], []
    monkeypatch.setattr(offline.time, "sleep", pauses.append)
    monkeypatch.setattr(sources, "_android_client_ok", True)
    monkeypatch.setattr(offline.art, "load_cover", lambda *_: None)
    monkeypatch.setattr(offline.lyrics, "fetch", lambda *_: None)
    store = offline.OfflineStore(tmp_path)

    def run(*outcomes):
        remaining = iter(outcomes)

        class FakeYoutubeDL:
            def __init__(self, opts):
                self.path = Path(opts["outtmpl"] % {"ext": "m4a"})
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def extract_info(self, url, download):
                assert download and url.endswith("watch?v=id")
                part = self.path.with_suffix(".m4a.part")
                outcome = next(remaining)
                if outcome:
                    part.write_bytes(b"abc")
                    raise outcome
                assert part.read_bytes() == b"abc"
                part.rename(self.path)
                return {}

            def prepare_filename(self, info):
                return self.path

        monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYoutubeDL)
        return store.download(sources.Result(sources.YOUTUBE, "id", "", "", 0), "")

    return run, calls, pauses


@pytest.mark.parametrize("error", [
    EOFError(), TimeoutError(), ConnectionResetError(), ConnectionAbortedError(),
    RuntimeError("SSL: UNEXPECTED_EOF_WHILE_READING"), RuntimeError("Read timed out"),
    RuntimeError("Connection reset by peer"), RuntimeError("Connection aborted"),
])
def test_network_retry_resumes_same_file(download, error):
    run, calls, pauses = download
    assert run(error, None) == "youtube_id.m4a"
    assert len(calls) == 2 and calls[0] == calls[1]
    assert pauses == [2]
    opts = calls[0]
    assert opts["http_chunk_size"] == 10 * 1024 * 1024
    assert opts["retries"] == opts["fragment_retries"] == 5
    for kind in ("http", "fragment"):
        sleep = opts["retry_sleep_functions"][kind]
        assert [sleep(n=i) for i in range(5)] == [1, 2, 4, 4, 4]


def test_format_error_skips_retry(download):
    run, calls, pauses = download
    assert run(RuntimeError("Requested format is not available"), None) == "youtube_id.m4a"
    assert len(calls) == 2 and calls[0] != calls[1]
    assert not pauses


def test_all_failures_reported_in_order(download):
    run, calls, pauses = download
    with pytest.raises(RuntimeError, match="first EOF; second timeout; third EOF; final error"):
        run(*(RuntimeError(s) for s in ("first EOF", "second timeout", "third EOF", "final error")))
    assert calls[0] == calls[1] != calls[2] == calls[3]
    assert pauses == [2, 2]

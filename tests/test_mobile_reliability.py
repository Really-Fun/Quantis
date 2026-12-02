"""Ограничения YouTube, выбор маршрута и сроки предзагрузки."""

import sys
from pathlib import Path

import pytest
import yt_dlp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import sources  # noqa: E402


@pytest.mark.parametrize(
    "reason", ["HTTP Error 429", "Sign in to confirm you", "not a bot"]
)
def test_stream_cooldown_and_cache(monkeypatch, reason):
    calls = []

    class Extractor:
        def __init__(self, opts):
            calls.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def extract_info(self, url, download):
            if url.endswith("cached"):
                return {"url": "https://cdn.googlevideo.com/audio"}
            raise RuntimeError(reason)

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Extractor)
    monkeypatch.setattr(sources, "_streams", {})
    from youtube_limit import Cooldown

    monkeypatch.setattr(sources, "youtube_limit", Cooldown())
    cached = sources.youtube_stream("cached")
    for key in ("limited", "another"):
        with pytest.raises(RuntimeError, match="5 мин"):
            sources.youtube_stream(key)
    assert sources.youtube_stream("cached") == cached
    assert len(calls) == 2


def test_cooldown_escalates_and_resets():
    from youtube_limit import Cooldown

    now = 0
    limit = Cooldown(lambda: now)
    for minutes in (5, 10, 20, 30, 30):
        limit.block()
        now += 1
        assert limit.minutes() == minutes
        now += minutes * 60 - 1
        assert limit.minutes() == 0
    limit.success()
    limit.block()
    assert limit.minutes() == 5


def test_proxy_validation_and_scope():
    from net_proxy import normalize_proxy, route

    url = "socks5h://имя:пароль@localhost:1080"
    assert normalize_proxy(url) == url
    assert normalize_proxy("") == ""
    for bad in ("ftp://user:secret@host:80", "http://host:0", "http://host:80/path"):
        with pytest.raises(ValueError) as error:
            normalize_proxy(bad)
        assert "secret" not in str(error.value)
    for host in ("127.0.0.1", "api.soundcloud.com", "yandex.ru", "fakegooglevideo.com"):
        assert not route(f"https://{host}/", url)
    assert route("https://r1.googlevideo.com/audio", url) == url


def test_download_options_follow_proxy_and_invalidate_cache(monkeypatch):
    monkeypatch.setattr(sources, "_streams", {"old": object()})
    monkeypatch.setattr(sources, "_youtube_proxy", "")
    proxy = "http://localhost:3128"
    sources.set_youtube_proxy(proxy)
    assert not sources._streams
    assert all(o["proxy"] == proxy for o in sources.youtube_download_options("x"))
    assert not sources.soundcloud_download_options("x").get("proxy")


@pytest.mark.parametrize(
    ("source", "length", "threshold"),
    [
        ("youtube", 90000, 3000),
        ("yandex", 90000, 55000),
        ("soundcloud", 0, 20000),
    ],
)
def test_prefetch_follows_playback_once(source, length, threshold):
    from prefetch import Prefetch

    now = 0
    plan = Prefetch(lambda: now)
    plan.playing(True)
    target = sources.Result(source, "1", "", "", 0)
    now = (threshold - 1) / 1000
    position = threshold - 1 if length and source != "youtube" else 999999
    assert not plan.due(target, position, length)
    now = threshold / 1000
    assert plan.due(target, threshold, length)
    assert not plan.due(target, threshold + 100, length)
    plan.reset()
    assert plan.due(target, threshold, length)


def test_settings_save_validate_and_ignore_old_check(monkeypatch):
    import net_proxy

    saved = {}
    pending = []
    monkeypatch.setattr(sources, "_youtube_proxy", "")
    monkeypatch.setattr(sources, "_streams", {})
    settings = net_proxy.ProxySettings(
        "", sources.set_youtube_proxy, saved.__setitem__, lambda: None
    )
    settings.save("http://host:80")
    assert sources._youtube_proxy == "http://host:80"
    assert saved["youtube/proxy"] == "http://host:80"
    settings.save("ftp://user:secret@host:80")
    assert "secret" not in settings.status
    assert settings.value == "http://host:80"
    settings.check(settings.value, lambda *args: pending.append(args))
    settings.save("")
    pending[0][2]("YouTube доступен через прокси")
    assert settings.status == "Прокси выключен"
    assert sources._youtube_proxy == ""


def test_controller_cancels_queued_prefetch(monkeypatch, qapp, tmp_path):
    import backend

    monkeypatch.setattr(backend, "StreamProxy", lambda *_: None)
    monkeypatch.setattr(backend, "QAudioOutput", lambda *_: None)
    from offline import OfflineStore

    store = OfflineStore(tmp_path)
    monkeypatch.setattr(backend.offline, "OfflineStore", lambda: store)
    controller = backend.AppController()
    jobs = []
    fetched = []
    monkeypatch.setattr(controller, "_run", lambda *args: jobs.append(args))
    monkeypatch.setattr(controller, "_is_playing", lambda: True)
    monkeypatch.setattr(sources, "resolve", lambda item, *_: fetched.append(item))
    a, b, c = (sources.Result("youtube", key, "", "", 60) for key in "abc")
    from prefetch import Prefetch

    now = 0
    controller._prefetch = Prefetch(lambda: now)
    controller._prefetch.playing(True)
    now = 3
    controller._current = 0
    controller._set_queue([a, b, c])
    controller._planned_next = 2
    controller._shuffle = True
    controller._prefetch_tick(3000)
    assert len(jobs) == 1
    controller._set_queue([a, b])
    job, args, *_ = jobs.pop()
    job(*args)
    assert not fetched
    controller._repeat = backend.REPEAT_ONE
    controller._prefetch_tick(4000)
    assert not jobs
    controller._repeat = backend.REPEAT_ALL
    controller._prefetch_tick(4000)
    job, args, *_ = jobs.pop()
    job(*args)
    assert fetched == [b]


@pytest.mark.parametrize(
    ("scheme", "remote_dns"), [("socks5", False), ("socks5h", True)]
)
def test_googlevideo_uses_pysocks(monkeypatch, scheme, remote_dns):
    import socket
    import ssl
    import urllib.request

    import net_proxy
    import socks

    original = socket.socket
    calls = []

    def connect(target, **opts):
        calls.append((target, opts))
        raise OSError("логин пароль")

    monkeypatch.setattr(socks, "create_connection", connect)
    request = urllib.request.Request("https://cdn.googlevideo.com/audio")
    with pytest.raises(OSError) as exc:
        net_proxy.open_request(
            request,
            f"{scheme}://user:secret@localhost:1080",
            ssl.create_default_context(),
            1,
        )
    assert "secret" not in str(exc.value) and "пароль" not in str(exc.value)
    [(target, options)] = calls
    assert target == ("cdn.googlevideo.com", 443)
    assert options["proxy_rdns"] is remote_dns
    assert options["proxy_password"] == "secret"
    assert socket.socket is original


def test_rate_limit_error_hides_proxy_credentials(monkeypatch):
    import traceback

    from youtube_limit import Cooldown

    monkeypatch.setattr(sources, "youtube_limit", Cooldown())
    monkeypatch.setattr(sources, "_youtube_proxy", "http://u:secret@localhost:80")

    def denied(opts):
        raise RuntimeError(f"HTTP Error 429: {opts['proxy']}")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", denied)
    with pytest.raises(RuntimeError, match="5 мин") as error:
        sources.youtube_stream("blocked")
    assert "secret" not in "".join(traceback.format_exception(error.value))


def test_old_success_keeps_new_cooldown():
    from youtube_limit import Cooldown

    limit = Cooldown(lambda: 0)
    old_attempt = limit.check()
    limit.block()
    limit.success(old_attempt)
    assert limit.minutes() == 5


def test_search_uses_saved_proxy_without_disclosing_password(monkeypatch):
    proxy = "http://name:secret@localhost:80"
    monkeypatch.setattr(sources, "_youtube_proxy", proxy)
    calls = []

    def fail(opts):
        calls.append(opts["proxy"])
        raise OSError(opts["proxy"])

    monkeypatch.setattr(yt_dlp, "YoutubeDL", fail)
    with pytest.raises(RuntimeError) as error:
        sources.search_youtube("песня")
    assert calls == [proxy]
    assert "secret" not in str(error.value)


def test_prefetch_skips_cooldown_without_resolving(monkeypatch):
    from prefetch import Prefetch
    from youtube_limit import Cooldown

    limit = Cooldown(lambda: 0)
    limit.block()
    monkeypatch.setattr(sources, "youtube_limit", limit)
    monkeypatch.setattr(
        sources, "resolve", lambda *_: pytest.fail("Запрос во время паузы")
    )
    plan = Prefetch()
    plan.resolve(sources.Result("youtube", "1", "", "", 0), "", None, plan.generation)


def test_http_proxy_auth_only_for_tunnel(monkeypatch):
    import base64
    import ssl
    import urllib.request
    from types import SimpleNamespace

    import net_proxy
    import urllib3

    sent = {}

    def request(manager, method, url, *, headers, **options):
        sent.update(tunnel=manager.proxy_headers, headers=headers, url=url)
        return SimpleNamespace(status=206)

    monkeypatch.setattr(urllib3.ProxyManager, "request", request)
    url = "https://r1.googlevideo.com/audio"
    req = urllib.request.Request(url, headers={"Range": "bytes=10-40"})
    net_proxy.open_request(
        req, "http://user:pass%40word@host:80", ssl.create_default_context(), 2
    )
    assert sent["url"] == url
    assert sent["headers"] == {"Range": "bytes=10-40"}
    assert (
        sent["tunnel"]["proxy-authorization"]
        == "Basic " + base64.b64encode(b"user:pass@word").decode()
    )

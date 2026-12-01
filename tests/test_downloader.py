"""Тесты форматов скачивания YouTube."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from quantis.models import YoutubeTrack
from quantis.models.track import Track
from quantis.providers import PathProvider
from quantis.services.async_downloader import (
    _AUDIO_FORMAT,
    _VIDEO_FORMAT,
    AsyncDownloader,
    AsyncSoundCloudDownloader,
    AsyncYandexDownloader,
    AsyncYoutubeDownloader,
    DownloadedAudio,
    meta_from_yandex,
    meta_from_ydl,
)
from quantis.services.track_tags import TrackMeta


def _meta() -> TrackMeta:
    return TrackMeta(source="youtube", track_id="vid", title="T", artist="A")


def test_audio_format_prefers_m4a_mp3() -> None:
    assert "m4a" in _AUDIO_FORMAT
    assert "mp3" in _AUDIO_FORMAT
    assert "mp4" not in _AUDIO_FORMAT


def test_video_format_is_mp4() -> None:
    assert "mp4" in _VIDEO_FORMAT
    assert "height<=360" in _VIDEO_FORMAT
    assert "height<=720" not in _VIDEO_FORMAT


def test_video_opts_skip_long_mixes() -> None:
    downloader = AsyncYoutubeDownloader()
    opts = downloader._ydl_opts("/tmp/%(ext)s", video=True)
    assert opts["match_filter"] is not None
    assert opts["match_filter"]({"duration": 3600}) is not None
    assert opts["match_filter"]({"duration": 120}) is None
    audio_opts = downloader._ydl_opts("/tmp/%(ext)s", video=False)
    assert "match_filter" not in audio_opts


@pytest.mark.asyncio
async def test_download_track_skips_video_when_wallpaper_off() -> None:
    downloader = AsyncYoutubeDownloader()

    with (
        patch.object(
            downloader,
            "_download_audio",
            return_value=DownloadedAudio(Path("x.m4a"), _meta()),
        ) as audio_mock,
        patch.object(downloader, "_download_video_cache") as video_mock,
        patch.object(downloader, "_video_wallpaper_enabled", return_value=False),
    ):
        track = YoutubeTrack(track_id="vid", title="T", author="A")
        await downloader.download_track(track)

    audio_mock.assert_awaited_once()
    video_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_download_track_fetches_video_cache_when_wallpaper_on() -> None:
    downloader = AsyncYoutubeDownloader()

    with (
        patch.object(
            downloader,
            "_download_audio",
            return_value=DownloadedAudio(Path("x.m4a"), _meta()),
        ) as audio_mock,
        patch.object(downloader, "_download_video_cache") as video_mock,
        patch.object(downloader, "_video_wallpaper_enabled", return_value=True),
    ):
        track = YoutubeTrack(track_id="vid", title="T", author="A")
        await downloader.download_track(track)

    audio_mock.assert_awaited_once()
    video_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_ensure_cover_redownloads_truncated_file(tmp_path: Path) -> None:
    dest = tmp_path / "vid.jpg"
    dest.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 5000)
    downloader = AsyncDownloader()
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    good = b"\xff\xd8\xff\xe0" + b"\x22" * 5000 + b"\xff\xd9"

    async def fake_download(_track) -> None:
        dest.write_bytes(good)

    with (
        patch.object(
            downloader._youtube_downloader.path_provider,
            "get_cover_path",
            return_value=str(dest),
        ),
        patch.object(
            downloader._yandex_downloader.path_provider,
            "get_cover_path",
            return_value=str(dest),
        ),
        patch.object(
            downloader, "download_cover", new=AsyncMock(side_effect=fake_download)
        ),
    ):
        assert await downloader.ensure_cover(track) is True

    assert dest.read_bytes() == good


def _ya_track(albums):
    return SimpleNamespace(albums=albums)


def test_meta_from_yandex_full() -> None:
    album = SimpleNamespace(
        title="Alb",
        year=2020,
        genre="pop",
        track_position=SimpleNamespace(index=5),
        artists=[SimpleNamespace(name="X"), SimpleNamespace(name="Y")],
    )
    track = Track(track_id=1, title="T", author="A", source="yandex")
    meta = meta_from_yandex(track, _ya_track([album]))
    assert meta.album == "Alb"
    assert meta.year == 2020
    assert meta.genre == "pop"
    assert meta.track_number == 5
    assert meta.album_artist == "X, Y"
    assert meta.title == "T" and meta.artist == "A"
    assert meta.source == "yandex" and meta.track_id == "1"
    assert meta.source_url == "https://music.yandex.ru/track/1"


def test_meta_from_yandex_no_albums() -> None:
    track = Track(track_id=1, title="T", author="A", source="yandex")
    for ya in (_ya_track([]), _ya_track(None)):
        meta = meta_from_yandex(track, ya)
        assert meta.album == "" and meta.year is None


def test_meta_from_yandex_none_fields() -> None:
    album = SimpleNamespace(
        title=None, year=None, genre=None, track_position=None, artists=None
    )
    track = Track(track_id=1, title="T", author="A", source="yandex")
    meta = meta_from_yandex(track, _ya_track([album]))
    assert meta.album == "" and meta.track_number is None
    assert meta.album_artist == "" and meta.genre == ""


def test_meta_from_ydl_youtube() -> None:
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    meta = meta_from_ydl(track, {"album": "A", "release_year": 2019})
    assert meta.year == 2019 and meta.genre == "" and meta.album == "A"
    assert meta.source == "youtube"
    assert meta.source_url == "https://music.youtube.com/watch?v=vid"


def test_meta_from_ydl_soundcloud_upload_date() -> None:
    track = Track(track_id=123, title="T", author="A", source="soundcloud")
    meta = meta_from_ydl(track, {"genre": "House", "upload_date": "20180102"})
    assert meta.year == 2018 and meta.genre == "House"
    assert meta_from_ydl(track, {"upload_date": "bad"}).year is None
    assert meta_from_ydl(track, {}).year is None


@pytest.mark.asyncio
@pytest.mark.parametrize("production_like", [True, False])
async def test_youtube_download_returns_path_from_info(
    tmp_path: Path, monkeypatch, production_like: bool
) -> None:
    monkeypatch.setattr(
        PathProvider, "MUSIC_FOLDER", None if production_like else str(tmp_path)
    )
    downloader = AsyncYoutubeDownloader()
    audio = tmp_path / "vid_T_A.m4a"
    audio.write_bytes(b"x")
    info = {"requested_downloads": [{"filepath": str(audio)}], "album": "Al"}
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    with patch.object(downloader, "sync_download", return_value=info):
        result = await downloader._download_audio(track)
    assert result is not None
    assert result.path == audio
    assert result.meta.album == "Al"
    assert track.extension == "m4a"


@pytest.mark.asyncio
async def test_youtube_download_bad_extension_returns_none(tmp_path: Path) -> None:
    downloader = AsyncYoutubeDownloader()
    info = {"requested_downloads": [{"filepath": str(tmp_path / "v.webm")}]}
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    with patch.object(downloader, "sync_download", return_value=info):
        assert await downloader._download_audio(track) is None


@pytest.mark.asyncio
async def test_youtube_download_failure_returns_none() -> None:
    downloader = AsyncYoutubeDownloader()
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    with patch.object(downloader, "sync_download", side_effect=RuntimeError("x")):
        assert await downloader._download_audio(track) is None
        assert await downloader.download_track(track) is None
        assert await downloader.fetch_meta(track) is None


@pytest.mark.asyncio
async def test_youtube_fetch_meta_falls_back() -> None:
    downloader = AsyncYoutubeDownloader()
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    calls = []

    def fake(opts, _id):
        calls.append(opts)
        if len(calls) == 1:
            raise RuntimeError("x")
        return {"genre": "Rock"}

    with patch.object(downloader, "sync_extract", side_effect=fake):
        meta = await downloader.fetch_meta(track)
    assert meta is not None and meta.genre == "Rock"
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("production_like", [True, False])
async def test_soundcloud_download_returns_path(
    tmp_path: Path, monkeypatch, production_like: bool
) -> None:
    monkeypatch.setattr(
        PathProvider, "MUSIC_FOLDER", None if production_like else str(tmp_path)
    )
    monkeypatch.setattr(PathProvider, "ensure_storage_dirs", staticmethod(lambda: None))
    downloader = AsyncSoundCloudDownloader()
    audio = tmp_path / "sc1_T_A.mp3"
    audio.write_bytes(b"x")
    info = {"requested_downloads": [{"filepath": str(audio)}], "genre": "House"}
    from quantis.models.track import SoundCloudTrack

    track = SoundCloudTrack(track_id="1", title="T", author="A")
    with patch.object(downloader, "sync_download", return_value=info):
        result = await downloader.download_track(track)
    assert result is not None and result.path == audio
    assert result.meta.genre == "House" and track.extension == "mp3"


@pytest.mark.asyncio
async def test_soundcloud_failure_returns_none() -> None:
    downloader = AsyncSoundCloudDownloader()
    track = Track(track_id=1, title="T", author="A", source="soundcloud")
    with (
        patch.object(PathProvider, "ensure_storage_dirs"),
        patch.object(downloader, "sync_download", side_effect=RuntimeError("x")),
    ):
        assert await downloader.download_track(track) is None


def _info(
    codec: str, bitrate: int, *, preview: bool = False, saved: list | None = None
):
    """Вариант загрузки Яндекса: прямая ссылка не даётся — качает библиотека."""

    async def download_async(path: str) -> None:
        Path(path).write_bytes(b"x")  # noqa: ASYNC240
        if saved is not None:
            saved.append(bitrate)

    return SimpleNamespace(
        codec=codec,
        bitrate_in_kbps=bitrate,
        preview=preview,
        get_direct_link_async=AsyncMock(side_effect=RuntimeError("no link")),
        download_async=download_async,
    )


def test_pick_yandex_download_uses_what_is_available() -> None:
    from quantis.services.async_downloader import pick_yandex_download

    # Плюс, но у трека нет 320 — берём 192, а не падаем «Unavailable bitrate».
    infos = [_info("aac", 256), _info("mp3", 192), _info("mp3", 128)]
    assert pick_yandex_download(infos).bitrate_in_kbps == 192
    infos.append(_info("mp3", 320))
    assert pick_yandex_download(infos).bitrate_in_kbps == 320
    # Только превью или только AAC — скачивать нечего.
    assert pick_yandex_download([_info("mp3", 128, preview=True)]) is None
    assert pick_yandex_download([_info("aac", 256)]) is None
    assert pick_yandex_download([]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offered", "expected"),
    [
        ([("mp3", 192), ("mp3", 128)], 192),  # авторизован, но 320 нет
        ([("mp3", 320), ("mp3", 192)], 320),
        ([("mp3", 128, True)], None),  # без Плюса — только превью
    ],
)
async def test_yandex_download_takes_available_bitrate(
    tmp_path: Path, offered, expected
) -> None:
    downloader = AsyncYandexDownloader()
    saved: list[int] = []
    infos = [_info(c, b, preview=bool(rest), saved=saved) for c, b, *rest in offered]
    album = SimpleNamespace(
        title="Alb", year=2020, genre=None, track_position=None, artists=[]
    )
    ya = SimpleNamespace(
        albums=[album], get_download_info_async=AsyncMock(return_value=infos)
    )
    downloader._client = SimpleNamespace(token="t", tracks=AsyncMock(return_value=[ya]))
    downloader._client_ready = True
    dest = tmp_path / "1_T_A.mp3"
    track = Track(track_id=1, title="T", author="A", source="yandex")
    with (
        patch.object(PathProvider, "ensure_storage_dirs"),
        patch.object(
            downloader.path_provider, "get_track_path", return_value=str(dest)
        ),
    ):
        result = await downloader.download_track(track)
    if expected is None:
        assert result is None and not dest.exists()  # превью за трек не выдаём
    else:
        assert result is not None and result.path == dest
        assert saved == [expected]


@pytest.mark.asyncio
async def test_yandex_download_returns_path_and_meta(tmp_path: Path) -> None:
    downloader = AsyncYandexDownloader()
    dest = tmp_path / "1_T_A.mp3"
    album = SimpleNamespace(
        title="Alb", year=2020, genre=None, track_position=None, artists=[]
    )

    ya = SimpleNamespace(
        albums=[album],
        get_download_info_async=AsyncMock(return_value=[_info("mp3", 320)]),
    )
    client = SimpleNamespace(token="t", tracks=AsyncMock(return_value=[ya]))
    downloader._client, downloader._client_ready = client, True
    track = Track(track_id=1, title="T", author="A", source="yandex")
    with (
        patch.object(PathProvider, "ensure_storage_dirs"),
        patch.object(
            downloader.path_provider, "get_track_path", return_value=str(dest)
        ),
    ):
        result = await downloader.download_track(track)
        meta = await downloader.fetch_meta(track)
    assert result is not None and result.path == dest
    assert result.meta.album == "Alb" and meta is not None and meta.year == 2020
    client.tracks = AsyncMock(side_effect=RuntimeError("x"))
    assert await downloader.fetch_meta(track) is None


# --- метаданные для миграции: значения сервиса важнее имени файла ---


def test_meta_from_yandex_prefers_service_title_and_artists() -> None:
    ya = SimpleNamespace(
        title="Who Are You?",
        artists=[SimpleNamespace(name="AC/DC"), SimpleNamespace(name="Guest")],
        albums=[],
    )
    track = Track(track_id=1, title="Who Are You", author="_AC_DC", source="yandex")
    meta = meta_from_yandex(track, ya, prefer_service=True)
    assert (meta.title, meta.artist) == ("Who Are You?", "AC/DC, Guest")
    # Скачивание (по умолчанию) берёт название и автора трека Quantis.
    plain = meta_from_yandex(track, ya)
    assert (plain.title, plain.artist) == ("Who Are You", "_AC_DC")


def test_meta_from_yandex_service_empty_falls_back_to_track() -> None:
    ya = SimpleNamespace(title=None, artists=[SimpleNamespace(name=None)], albums=None)
    track = Track(track_id=1, title="T", author="A", source="yandex")
    meta = meta_from_yandex(track, ya, prefer_service=True)
    assert (meta.title, meta.artist) == ("T", "A")


def test_meta_from_ydl_prefers_track_and_artist() -> None:
    track = YoutubeTrack(track_id="vid", title="What_ Why", author="Chan")
    info = {"track": "What? Why", "title": "Chan - What? Why (Video)", "artist": "Band"}
    meta = meta_from_ydl(track, info, prefer_service=True)
    assert (meta.title, meta.artist) == ("What? Why", "Band")
    plain = meta_from_ydl(track, info)
    assert (plain.title, plain.artist) == ("What_ Why", "Chan")


def test_meta_from_ydl_youtube_video_title_keeps_file_names() -> None:
    # Заголовок обычного ролика — не название трека: оставляем имя файла.
    track = YoutubeTrack(track_id="vid", title="Never Gonna Give You Up", author="Rick")
    info = {
        "title": "Rick Astley - Never Gonna Give You Up (Official Video)",
        "uploader": "Rick Astley • 1,2 млн просмотров",
    }
    meta = meta_from_ydl(track, info, prefer_service=True)
    assert (meta.title, meta.artist) == ("Never Gonna Give You Up", "Rick")
    # Для проверки неоднозначных имён остаётся сырой заголовок сервиса.
    assert meta.service_title == info["title"]
    empty = meta_from_ydl(track, {"track": "", "artist": None}, prefer_service=True)
    assert (empty.title, empty.artist) == ("Never Gonna Give You Up", "Rick")


def test_meta_from_ydl_youtube_restores_sanitized_chars() -> None:
    # Старое имя заменило ? и / на _: заголовок сервиса совпал после той же замены.
    track = YoutubeTrack(track_id="vid", title="What_ Why", author="AC_DC")
    info = {"title": "what? why", "uploader": "AC/DC • 5 тыс. просмотров"}
    meta = meta_from_ydl(track, info, prefer_service=True)
    assert (meta.title, meta.artist) == ("what? why", "AC/DC")


def test_meta_from_ydl_youtube_empty_file_names_use_service() -> None:
    track = YoutubeTrack(track_id="vid", title="", author="")
    info = {"title": "Video", "uploader": "Chan"}
    meta = meta_from_ydl(track, info, prefer_service=True)
    assert (meta.title, meta.artist) == ("Video", "Chan")


def test_meta_from_ydl_soundcloud_prefers_service_title() -> None:
    # Правило про заголовок ролика — только для YouTube.
    track = Track(track_id=123, title="T", author="A", source="soundcloud")
    info = {"title": "Real Title", "uploader": "Real Artist"}
    meta = meta_from_ydl(track, info, prefer_service=True)
    assert (meta.title, meta.artist) == ("Real Title", "Real Artist")


def test_meta_from_ydl_soundcloud_release_date() -> None:
    track = Track(track_id=123, title="T", author="A", source="soundcloud")
    info = {"release_date": "20150607", "upload_date": "20180102"}
    assert meta_from_ydl(track, info).year == 2015


def test_base_meta_soundcloud_id_without_prefix() -> None:
    from quantis.models.track import SoundCloudTrack

    for raw in ("sc123", "123"):
        meta = meta_from_ydl(SoundCloudTrack(track_id=raw, title="T", author="A"), {})
        assert meta.track_id == "123" and meta.source == "soundcloud"


def _yandex_with(tracks_mock) -> AsyncYandexDownloader:
    downloader = AsyncYandexDownloader()
    downloader._client = SimpleNamespace(token="t", tracks=tracks_mock)
    downloader._client_ready = True
    return downloader


@pytest.mark.asyncio
async def test_yandex_fetch_meta_retries_rate_limit(monkeypatch) -> None:
    from quantis.services import async_downloader as ad

    sleeps: list[float] = []

    async def no_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(ad, "_backoff_sleep", no_sleep)
    ya = SimpleNamespace(title="Svc", artists=[SimpleNamespace(name="Art")], albums=[])
    tracks = AsyncMock(
        side_effect=[
            RuntimeError("Concurrency limit exceeded (429)"),
            RuntimeError("(429)"),
            [ya],
        ]
    )
    downloader = _yandex_with(tracks)
    track = Track(track_id=1, title="T", author="A", source="yandex")
    meta = await downloader.fetch_meta(track)
    assert meta is not None and (meta.title, meta.artist) == ("Svc", "Art")
    assert len(sleeps) == 2 and tracks.await_count == 3


@pytest.mark.asyncio
async def test_yandex_lookup_meta_distinguishes_error_and_not_found(
    monkeypatch,
) -> None:
    from yandex_music.exceptions import NotFoundError

    from quantis.services import async_downloader as ad

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(ad, "_backoff_sleep", no_sleep)
    track = Track(track_id=1, title="T", author="A", source="yandex")
    assert await _yandex_with(AsyncMock(return_value=[])).lookup_meta(track) is None
    missing = _yandex_with(AsyncMock(side_effect=NotFoundError("nope")))
    assert await missing.lookup_meta(track) is None
    limited = _yandex_with(AsyncMock(side_effect=RuntimeError("(429)")))
    with pytest.raises(RuntimeError):
        await limited.lookup_meta(track)
    assert await limited.fetch_meta(track) is None  # публичный контракт: не бросает
    no_client = AsyncYandexDownloader()
    no_client._client, no_client._client_ready = None, True
    assert await no_client.lookup_meta(track) is None


@pytest.mark.asyncio
async def test_youtube_lookup_meta_not_found_vs_error() -> None:
    downloader = AsyncYoutubeDownloader()
    track = YoutubeTrack(track_id="vid", title="T", author="A")
    with patch.object(
        downloader,
        "sync_extract",
        side_effect=RuntimeError("ERROR: [youtube] vid: Video unavailable"),
    ):
        assert await downloader.lookup_meta(track) is None
    with patch.object(
        downloader, "sync_extract", side_effect=RuntimeError("network down")
    ):
        with pytest.raises(RuntimeError):
            await downloader.lookup_meta(track)
        assert await downloader.fetch_meta(track) is None


def test_audio_attempts_start_with_default_clients_without_cookies(
    monkeypatch,
) -> None:
    """android сейчас отвечает SABR без ссылок, а с cookies yt-dlp берёт
    web-клиенты с JS-челленджем — первой идёт попытка как у стримера."""
    from quantis.config import credentials

    monkeypatch.setattr(credentials, "youtube_yt_dlp_cookiefile", lambda: "c.txt")
    attempts = AsyncYoutubeDownloader()._attempt_opts("/tmp/%(ext)s")
    first = attempts[0]
    assert "extractor_args" not in first
    assert "cookiefile" not in first
    assert attempts[1]["extractor_args"]["youtube"]["player_client"] == ["android"]
    assert attempts[-1]["cookiefile"] == "c.txt"


@pytest.mark.asyncio
async def test_audio_retries_same_attempt_after_network_drop(monkeypatch) -> None:
    """SSL EOF посреди файла — та же попытка ещё раз, до android и cookies."""
    from quantis.services import async_downloader as ad

    async def no_sleep(delay):
        return None

    monkeypatch.setattr(ad, "_backoff_sleep", no_sleep)
    downloader = AsyncYoutubeDownloader()
    calls = []

    def fake_download(opts, track_id):
        calls.append(opts.get("extractor_args"))
        if len(calls) == 1:
            raise RuntimeError(
                "ERROR: [download] Got error: [SSL: UNEXPECTED_EOF_WHILE_READING]"
            )
        return {"requested_downloads": [{"filepath": "/tmp/x.m4a"}], "ext": "m4a"}

    monkeypatch.setattr(downloader, "sync_download", fake_download)
    monkeypatch.setattr(ad, "_downloaded_from_info", lambda track, info: "ok")
    track = YoutubeTrack(track_id="CcdHhIwTKcQ", title="T", author="A")
    assert await downloader._download_audio(track) == "ok"
    assert calls == [None, None]  # дважды попытка по умолчанию


@pytest.mark.asyncio
async def test_audio_does_not_retry_missing_format(monkeypatch) -> None:
    downloader = AsyncYoutubeDownloader()
    calls = []

    def fake_download(opts, track_id):
        calls.append(1)
        raise RuntimeError("Requested format is not available")

    monkeypatch.setattr(downloader, "sync_download", fake_download)
    track = YoutubeTrack(track_id="CcdHhIwTKcQ", title="T", author="A")
    assert await downloader._download_audio(track) is None
    assert len(calls) == 3  # по одному разу на каждую попытку

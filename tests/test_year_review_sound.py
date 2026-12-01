"""Итоги года: главные моменты треков звучат на слайдах."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QWidget

from quantis.models import YandexTrack, YoutubeTrack
from quantis.services import track_highlights as th

FIXTURES = Path(__file__).parent / "fixtures" / "audio"


@pytest.fixture(autouse=True)
def _highlight_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(th.app_paths, "cache_dir", lambda: tmp_path)
    th.reset_cache_for_tests()
    yield
    th.reset_cache_for_tests()


# ------------------------------------------------------------ выбор момента


def test_heatmap_peak_skips_intro_and_leads_in() -> None:
    # 200 с, пик на старте (так у всех видео) и настоящий — около 80 с.
    heatmap = [
        {"start_time": i * 2.0, "end_time": i * 2.0 + 2, "value": 0.2}
        for i in range(100)
    ]
    heatmap[0]["value"] = 1.0
    for i in (39, 40, 41):
        heatmap[i]["value"] = 0.9
    start = th.from_heatmap(heatmap, 200_000)
    assert start == 80_000 - 2_000  # чуть раньше пика


def test_heatmap_too_short_is_ignored() -> None:
    assert th.from_heatmap([{"start_time": 0, "value": 1}], 200_000) is None
    assert th.from_heatmap(None, 200_000) is None


def test_energy_finds_loud_part_and_its_start() -> None:
    step = th.ENERGY_STEP_S
    levels = [100.0] * int(200 / step)  # 200 с тихо
    for i in range(int(90 / step), int(120 / step)):  # припев 90–120 с
        levels[i] = 1000.0
    start = th.from_energy(levels)
    assert start is not None
    assert 85_000 <= start <= 90_000  # начало громкой части, не середина


def test_energy_silence_and_short_tracks() -> None:
    assert th.from_energy([0.0] * 400) is None
    assert th.from_energy([5.0] * 10) is None


def test_fallback_and_tail_room() -> None:
    assert th.fallback_start_ms(0) == 45_000
    assert th.fallback_start_ms(40_000) == 0
    assert th.fallback_start_ms(180_000) == 180_000 * 33 // 100
    # Пик у самого конца: после старта остаётся хотя бы 25 с музыки.
    levels = [10.0] * 240 + [1000.0] * 40  # громко последние 20 с из 140
    start = th.from_energy(levels)
    assert start is None or start <= 140_000 - 25_000


def test_cache_survives_reload() -> None:
    th.remember_start_ms("yandex:1", 61_000)
    th.reset_cache_for_tests()
    assert th.cached_start_ms("yandex:1") == 61_000
    assert th.cached_start_ms("yandex:2") is None


def _wav(path: Path, seconds: int, loud: tuple[int, int]) -> None:
    """Тон 220 Гц: тихо, а с ``loud[0]`` по ``loud[1]`` секунду — громко."""
    import math
    import struct
    import wave

    rate = 8000
    frames = bytearray()
    for n in range(seconds * rate):
        amp = 20000 if loud[0] * rate <= n < loud[1] * rate else 1500
        frames += struct.pack("<h", int(amp * math.sin(2 * math.pi * 220 * n / rate)))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(bytes(frames))


def _probe(qapp, source: str, wait_s: float = 12.0):
    from PySide6.QtTest import QTest

    from quantis.ui.year_review_sound import EnergyProbe

    got: list[object] = []
    probe = EnergyProbe(source)
    probe.finished.connect(got.append)
    probe.start()
    for _ in range(int(wait_s / 0.05)):
        if got:
            break
        QTest.qWait(50)
    assert got, "анализ не завершился"
    return got[0]


def test_energy_probe_finds_chorus_in_real_audio(qapp, tmp_path) -> None:
    path = tmp_path / "song.wav"
    _wav(path, 90, loud=(40, 55))
    levels = _probe(qapp, str(path))
    assert levels is not None and len(levels) >= 170
    start = th.from_energy(levels)
    assert start is not None and 34_000 <= start <= 40_000


def test_energy_probe_gives_up_on_stuck_decoder(qapp, monkeypatch) -> None:
    from quantis.ui import year_review_sound

    monkeypatch.setattr(year_review_sound, "_PROBE_STALL_MS", 500)
    # На этом крошечном mp3 QAudioDecoder «декодирует» вечно.
    assert _probe(qapp, str(FIXTURES / "silence.mp3"), wait_s=5) is None


# ------------------------------------------------------------ координатор


class _Bridge:
    """Корутины по очереди: колбэк одной может запланировать следующую."""

    def __init__(self) -> None:
        self._queue: list = []
        self._running = False

    def schedule(self, coro) -> None:
        self._queue.append(coro)
        if self._running:
            return
        self._running = True
        try:
            while self._queue:
                asyncio.run(self._queue.pop(0))
        finally:
            self._running = False

    def invoke_main(self, callback) -> None:
        callback()


class _Streamer:
    def __init__(self) -> None:
        self.opened: list[str] = []
        self.heatmaps: dict[str, list] = {}

    async def open_preview(self, track):
        self.opened.append(str(track.track_id))
        return f"http://127.0.0.1:1/{track.source}/{track.track_id}"

    def youtube_heatmap(self, track):
        return self.heatmaps.get(str(track.track_id))


class _MainPlayer:
    def __init__(self, playing: bool) -> None:
        self.playing = playing
        self.volume = 60
        self.calls: list[str] = []

    def is_playing(self) -> bool:
        return self.playing

    def pause(self) -> None:
        self.calls.append("pause")
        self.playing = False

    def resume(self) -> None:
        self.calls.append("resume")
        self.playing = True


class _Snippets:
    """Вместо HighlightPlayer: записывает, что и откуда играло бы."""

    def __init__(self) -> None:
        self.played: list[tuple[str, int]] = []
        self.stopped = 0

    def play(self, source: str, start_ms: int) -> None:
        self.played.append((source, start_ms))

    def fade_out(self) -> None:
        self.stopped += 1

    def stop(self) -> None:
        self.stopped += 1


def _sound(qapp, tmp_path, playing: bool = True):
    from quantis.ui.year_review_sound import YearReviewSound

    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    main = _MainPlayer(playing)
    streamer = _Streamer()
    sound = YearReviewSound(_Bridge(), streamer, main, None, settings=settings)
    snippets = _Snippets()
    sound._player = snippets  # type: ignore[assignment]
    labels: list[str] = []
    sound.now_playing_changed.connect(labels.append)
    return sound, main, streamer, snippets, labels


def test_slides_play_highlights_and_main_player_resumes(qapp, tmp_path) -> None:
    sound, main, streamer, snippets, labels = _sound(qapp, tmp_path)
    hit = YoutubeTrack("yt1", "Hit", "Star", duration_ms=200_000)
    streamer.heatmaps["yt1"] = [
        {"start_time": i * 2.0, "value": 1.0 if i in (49, 50, 51) else 0.1}
        for i in range(100)
    ]
    th.remember_start_ms("yandex:2", 70_000)  # найден раньше
    known = YandexTrack(track_id="2", title="Known", author="Band", duration_ms=180_000)

    sound.begin([hit, known])
    assert main.calls == ["pause"]  # музыка пользователя на паузе

    sound.focus(hit)
    assert snippets.played[-1] == ("http://127.0.0.1:1/youtube/yt1", 98_000)
    assert labels[-1] == "Hit — Star"
    sound.focus(hit)  # тот же трек на следующем слайде — не перезапускаем
    assert len(snippets.played) == 1

    sound.focus(known)
    assert snippets.played[-1][1] == 70_000

    sound.focus(None)
    assert labels[-1] == ""

    sound.end()
    assert main.calls == ["pause", "resume"]
    # Найденное по heatmap запомнено — в следующий раз без сети и анализа.
    assert th.cached_start_ms("youtube:yt1") == 98_000


def test_mute_resumes_user_music_and_unmute_pauses_again(qapp, tmp_path) -> None:
    sound, main, _streamer, snippets, labels = _sound(qapp, tmp_path)
    track = YandexTrack(track_id="3", title="T", author="A", duration_ms=180_000)
    th.remember_start_ms("yandex:3", 50_000)
    sound.begin([track])
    sound.focus(track)
    sound.set_enabled(False)
    assert main.calls == ["pause", "resume"]
    assert labels[-1] == ""
    assert not sound.enabled  # запомнено в настройках
    sound.set_enabled(True)
    assert main.calls == ["pause", "resume", "pause"]
    assert snippets.played[-1] == ("http://127.0.0.1:1/yandex/3", 50_000)


def test_disabled_sound_leaves_music_alone(qapp, tmp_path) -> None:
    sound, main, streamer, snippets, _labels = _sound(qapp, tmp_path)
    sound.set_enabled(False)
    track = YandexTrack(track_id="4", title="T", author="A")
    sound.begin([track])
    sound.focus(track)
    sound.end()
    assert main.calls == []
    assert snippets.played == []
    assert streamer.opened == []  # и ничего не качали заранее


def test_play_from_review_hands_over_to_main_player(qapp, tmp_path) -> None:
    sound, main, _streamer, snippets, _labels = _sound(qapp, tmp_path)
    track = YandexTrack(track_id="5", title="T", author="A")
    th.remember_start_ms("yandex:5", 40_000)
    sound.begin([track])
    sound.focus(track)
    sound.take_over()  # нажали «▶ Включить»
    sound.focus(track)
    sound.end()
    assert len(snippets.played) == 1
    assert main.calls == ["pause"]  # старый трек не возвращаем поверх нового


def test_unknown_highlight_waits_for_probe_then_plays(qapp, tmp_path) -> None:
    sound, _main, _streamer, snippets, _labels = _sound(qapp, tmp_path)
    probes: list[object] = []

    def fake_probe(track) -> None:
        if track not in probes:  # как настоящий: один анализ на трек
            probes.append(track)

    sound._ensure_probe = fake_probe  # type: ignore[method-assign]
    track = YandexTrack(track_id="6", title="T", author="A", duration_ms=180_000)
    sound.begin([track])
    sound.focus(track)
    assert snippets.played == [] and probes == [track]  # ждём анализ
    levels = [100.0] * 360
    for i in range(160, 220):
        levels[i] = 900.0
    sound._on_probe(track, levels)
    assert snippets.played and 70_000 <= snippets.played[-1][1] <= 80_000


# ------------------------------------------------------------ оверлей


def test_overlay_reports_slide_tracks_and_sound_button(qapp) -> None:
    from quantis.database.year_review import YearArtist, YearReview, YearTrack
    from quantis.ui.viewmodels.stats_vm import YearReviewData
    from quantis.ui.views.year_review import YearReviewOverlay, focus_tracks

    tops = [YandexTrack(track_id=str(i), title=f"S{i}", author="A") for i in range(3)]
    year_tracks = tuple(
        YearTrack(f"yandex:{i}", f"S{i}", "A", "yandex", 180_000, 10 - i)
        for i in range(3)
    )
    review = YearReview(
        year=2026,
        listens=27,
        listened_ms=27 * 180_000,
        unique_tracks=3,
        top_tracks=year_tracks,
        top_artists=(YearArtist("A", 27, 27 * 180_000, 3, year_tracks[0]),),
    )
    data = YearReviewData(review, tuple(tops), (tops[0],))
    assert [t.track_id for t in focus_tracks(data)] == ["2", "0", "1"]

    host = QWidget()
    host.resize(1000, 700)
    overlay = YearReviewOverlay(host)
    focused: list[object] = []
    toggles: list[bool] = []
    overlay.track_focus_changed.connect(focused.append)
    overlay.sound_toggled.connect(toggles.append)
    overlay.open(data)
    assert focused[-1] is tops[2]  # интро — третий трек года
    overlay._go(overlay.slide_keys.index("top_track"))
    assert focused[-1] is tops[0]

    overlay.set_now_playing("S0 — A")
    overlay.grab()  # эквалайзер и подпись рисуются без ошибок
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    center = overlay._sound_rect().center()
    press = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(center),
        QPointF(center),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    overlay.mousePressEvent(press)
    assert toggles == [False]
    overlay.grab()  # перечёркнутый динамик
    overlay.close_review()


def test_highlight_player_seeks_switches_and_fades(qapp, tmp_path) -> None:
    from PySide6.QtMultimedia import QMediaDevices, QMediaPlayer
    from PySide6.QtTest import QTest

    from quantis.ui.year_review_sound import HighlightPlayer

    if not QMediaDevices.audioOutputs():
        pytest.skip("нет аудиоустройства")
    first, second = tmp_path / "a.wav", tmp_path / "b.wav"
    _wav(first, 60, loud=(30, 40))
    _wav(second, 60, loud=(10, 20))
    player = HighlightPlayer(lambda: 0.0)  # нулевая громкость: тест не шумит
    media = player._player

    def wait(predicate, seconds: float = 5.0) -> bool:
        for _ in range(int(seconds / 0.05)):
            if predicate():
                return True
            QTest.qWait(50)
        return False

    player.play(str(first), 30_000)
    assert wait(lambda: media.position() >= 30_000)  # сразу с главного момента
    assert wait(lambda: player._level > 0.5)  # плавно вошёл

    player.play(str(second), 12_000)  # следующий слайд: затухание и новый трек
    assert wait(lambda: media.source().toLocalFile() == str(second))
    assert wait(lambda: 12_000 <= media.position() < 30_000)

    player.fade_out()
    assert wait(
        lambda: media.playbackState() == QMediaPlayer.PlaybackState.StoppedState
    )
    assert player._level == 0.0


@pytest.mark.asyncio
async def test_preview_is_downloaded_to_a_file_and_size_capped(
    tmp_path, monkeypatch
) -> None:
    from aiohttp import web

    from quantis.ui import year_review_sound as yrs

    monkeypatch.setattr(yrs, "preview_dir", lambda: tmp_path / "review")
    payload = bytes(range(256)) * 1024  # 256 КБ

    async def handler(request: web.Request) -> web.Response:
        return web.Response(body=payload, content_type="audio/mpeg")

    app = web.Application()
    app.router.add_get("/t", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{runner.addresses[0][1]}/t"
    try:
        path = await yrs.download_preview(url, "yandex:1")
        assert path is not None and Path(path).read_bytes() == payload  # noqa: ASYNC240
        monkeypatch.setattr(yrs, "_MAX_PREVIEW_BYTES", 1000)
        assert await yrs.download_preview(url, "yandex:2") is None  # микс — по ссылке
    finally:
        await runner.cleanup()
    yrs.clear_preview_files()
    assert not any((tmp_path / "review").iterdir())

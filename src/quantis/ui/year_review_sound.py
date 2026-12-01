"""Звук итогов года: на слайдах играют главные моменты треков.

Фрагменты идут через отдельный QMediaPlayer: в историю и статистику они не
попадают, а основной плеер на время итогов встаёт на паузу и продолжает,
когда итоги закрыты. Сеть (ссылка на поток, heatmap YouTube) — в asyncio-
потоке, плеер и анализ громкости — в главном потоке Qt.
"""

from __future__ import annotations

import array
import asyncio
import logging
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp
from PySide6.QtCore import QObject, QSettings, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat, QAudioOutput, QMediaPlayer

from quantis.models import Track
from quantis.player.volume import output_gain
from quantis.services import track_highlights
from quantis.services.track_builder import build_track_key

logger = logging.getLogger(__name__)

_SETTING = "yearReview/sound"
_PROBE_RATE = 8000
# Столько ждём анализа громкости, потом играем с запасной точки.
_HIGHLIGHT_WAIT_MS = 4000
_PROBE_TIMEOUT_MS = 25_000
# Декодер иногда «декодирует» вечно, не отдавая ни буфера (крошечные mp3).
_PROBE_STALL_MS = 6_000
_FADE_IN_MS = 1400
_FADE_OUT_MS = 450
_SEEK_GIVE_UP_MS = 3500
_SEEK_TOLERANCE_MS = 1500
# Фрагмент не дольше — дальше снова с главного момента.
_SNIPPET_MS = 75_000
# Трек для фрагмента качаем в файл: анализ громкости по HTTP у QAudioDecoder
# идёт десятки секунд, а из файла — полсекунды, и перемотка мгновенная.
_MAX_PREVIEW_BYTES = 40 * 1024 * 1024
_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=90, sock_connect=10, sock_read=20)
_CLEANUP_DELAY_MS = 2000


def preview_dir() -> Path:
    return Path(tempfile.gettempdir()) / "quantis_review"


def clear_preview_files() -> None:
    folder = preview_dir()
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        try:
            path.unlink()
        except OSError:
            pass  # на Windows файл ещё держит плеер — уберём в следующий раз


async def download_preview(url: str, key: str) -> str | None:
    """Трек целиком во временный файл; None — слишком большой или не вышло."""
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in key)
    path = preview_dir() / f"{safe}.audio"
    if path.is_file() and path.stat().st_size > 0:  # noqa: ASYNC240 — микросекунды
        return str(path)
    data = bytearray()
    try:
        async with aiohttp.ClientSession(timeout=_DOWNLOAD_TIMEOUT) as session:
            async with session.get(url) as response:
                if response.status >= 400:
                    return None
                length = response.content_length
                if length is not None and length > _MAX_PREVIEW_BYTES:
                    return None
                async for chunk in response.content.iter_chunked(256 * 1024):
                    data += chunk
                    if len(data) > _MAX_PREVIEW_BYTES:
                        return None  # многочасовой микс — играем по ссылке
        if not data:
            return None

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_bytes(bytes(data))
            part.replace(path)

        await asyncio.to_thread(write)
        return str(path)
    except Exception:
        logger.debug("Итоги: не удалось скачать фрагмент %s", key, exc_info=True)
        return None


def _to_url(source: str) -> QUrl:
    return QUrl(source) if "://" in source else QUrl.fromLocalFile(source)


class EnergyProbe(QObject):
    """Средняя громкость трека по окнам 0,5 с — для поиска припева."""

    finished = Signal(object)
    """list[float] или None, если декодировать не вышло."""

    def __init__(self, source: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._window = int(_PROBE_RATE * track_highlights.ENERGY_STEP_S)
        self._levels: list[float] = []
        self._carry = array.array("h")
        self._done = False
        self._decoder = QAudioDecoder(self)
        fmt = QAudioFormat()
        fmt.setSampleRate(_PROBE_RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self._decoder.setAudioFormat(fmt)
        self._decoder.setSource(_to_url(source))
        self._decoder.bufferReady.connect(self._on_buffer)
        self._decoder.finished.connect(self._on_finished)
        self._decoder.error.connect(self._on_error)
        QTimer.singleShot(_PROBE_TIMEOUT_MS, self, self._on_error)
        self._stall = QTimer(self)
        self._stall.setSingleShot(True)
        self._stall.setInterval(_PROBE_STALL_MS)
        self._stall.timeout.connect(self._on_stall)

    def start(self) -> None:
        self._stall.start()
        self._decoder.start()

    def stop(self) -> None:
        self._done = True
        self._decoder.stop()

    def _on_stall(self) -> None:
        # Уже набранного хватит, чтобы найти припев; иначе — без анализа.
        self._decoder.stop()
        self._finish(self._levels if len(self._levels) > 60 else None)

    def _on_buffer(self) -> None:
        self._stall.start()
        buffer = self._decoder.read()
        if not buffer.isValid():
            return
        samples = self._carry
        samples.frombytes(bytes(buffer.constData()))
        window = self._window
        full = len(samples) - len(samples) % window
        for start in range(0, full, window):
            chunk = samples[start : start + window]
            self._levels.append(sum(map(abs, chunk)) / window)
        self._carry = samples[full:]

    def _on_finished(self) -> None:
        self._finish(self._levels if self._levels else None)

    def _on_error(self, *_args: Any) -> None:
        self._decoder.stop()
        self._finish(None)

    def _finish(self, levels: list[float] | None) -> None:
        if self._done:
            return
        self._done = True
        self._stall.stop()
        self.finished.emit(levels)


class HighlightPlayer(QObject):
    """Фрагмент с нужного места: тишина до перемотки, затем плавный вход."""

    def __init__(
        self, gain: Callable[[], float], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._gain = gain
        self._player = QMediaPlayer(self)
        self._output = QAudioOutput(self)
        self._output.setVolume(0.0)
        self._player.setAudioOutput(self._output)
        self._level = 0.0
        self._start_ms = 0
        self._pending_seek: int | None = None
        self._next: tuple[str, int] | None = None
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._on_level)
        self._fade.finished.connect(self._on_fade_done)
        self._fading_out = False
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.timeout.connect(self._give_up_seek)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.seekableChanged.connect(lambda _s: self._try_seek())
        self._player.positionChanged.connect(self._on_position)

    @property
    def audible(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def refresh_volume(self) -> None:
        self._output.setVolume(max(0.0, min(1.0, self._gain() * self._level)))

    def play(self, source: str, start_ms: int) -> None:
        if self.audible and self._level > 0.05:
            # Короткое затухание старого, потом новый трек.
            self._next = (source, start_ms)
            self._fade_to(0.0, _FADE_OUT_MS, out=True)
            return
        self._load(source, start_ms)

    def fade_out(self) -> None:
        self._next = None
        self._pending_seek = None
        if self.audible and self._level > 0.01:
            self._fade_to(0.0, _FADE_OUT_MS, out=True)
        else:
            self.stop()

    def stop(self) -> None:
        self._fade.stop()
        self._next = None
        self._pending_seek = None
        self._seek_timer.stop()
        self._level = 0.0
        self.refresh_volume()
        self._player.stop()
        self._player.setSource(QUrl())

    def _load(self, source: str, start_ms: int) -> None:
        self._fade.stop()
        self._level = 0.0
        self.refresh_volume()
        self._start_ms = start_ms
        self._pending_seek = start_ms if start_ms > 0 else None
        self._player.setSource(_to_url(source))
        self._player.play()
        if self._pending_seek is None:
            self._fade_to(1.0, _FADE_IN_MS)
        else:
            self._seek_timer.start(_SEEK_GIVE_UP_MS)
            self._try_seek()

    def _try_seek(self) -> None:
        # Перемотку держим, пока плеер не доложит позицию у цели: Qt
        # сбрасывает её в 0, если она пришла до старта воспроизведения.
        if self._pending_seek is None or not self._player.isSeekable():
            return
        self._player.setPosition(self._pending_seek)

    def _seek_landed(self) -> None:
        self._pending_seek = None
        self._seek_timer.stop()
        self._fade_to(1.0, _FADE_IN_MS)

    def _give_up_seek(self) -> None:
        # Поток не перематывается — пусть играет откуда есть, но не молчит.
        if self._pending_seek is not None:
            self._seek_landed()

    def _on_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._try_seek()
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._player.setPosition(self._start_ms)
            self._player.play()

    def _on_position(self, position: int) -> None:
        target = self._pending_seek
        if target is not None:
            if abs(position - target) <= _SEEK_TOLERANCE_MS:
                self._seek_landed()
            elif position > 0:
                self._try_seek()  # пошло с начала — перематываем ещё раз
            return
        if position - self._start_ms > _SNIPPET_MS and not self._fading_out:
            self._player.setPosition(self._start_ms)

    def _fade_to(self, target: float, ms: int, *, out: bool = False) -> None:
        self._fade.stop()
        self._fading_out = out
        self._fade.setStartValue(self._level)
        self._fade.setEndValue(target)
        self._fade.setDuration(ms)
        self._fade.start()

    def _on_level(self, value: Any) -> None:
        self._level = float(value)
        self.refresh_volume()

    def _on_fade_done(self) -> None:
        if not self._fading_out:
            return
        self._fading_out = False
        nxt, self._next = self._next, None
        if nxt is not None:
            self._load(*nxt)
        else:
            self.stop()


class YearReviewSound(QObject):
    """Какой трек звучит на каком слайде, пауза и возврат основного плеера."""

    now_playing_changed = Signal(str)
    """Подпись «трек — артист» или "" — тишина."""

    def __init__(
        self,
        bridge: Any,
        streamer: Any,
        main_player: Any,
        path_provider: Any = None,
        parent: QObject | None = None,
        settings: QSettings | None = None,
    ) -> None:
        super().__init__(parent)
        self._bridge = bridge
        self._streamer = streamer
        self._main = main_player
        self._paths = path_provider
        self._settings = settings or QSettings("ReallyFun", "Quantis")
        self._player = HighlightPlayer(self._gain, self)
        self._active = False
        self._taken_over = False
        self._paused_main = False
        self._seq = 0
        self._wanted: Track | None = None
        self._playing_key = ""
        self._sources: dict[str, str] = {}
        self._starts: dict[str, int] = {}
        self._probes: dict[str, EnergyProbe] = {}
        self._requested: set[str] = set()
        self._queue: list[Track] = []
        self._wait_timer = QTimer(self)
        self._wait_timer.setSingleShot(True)
        self._wait_timer.timeout.connect(self._play_wanted_with_fallback)

    # ------------------------------------------------------------ API

    @property
    def enabled(self) -> bool:
        value = self._settings.value(_SETTING, True)
        return value not in (False, "false", "0", 0)

    @property
    def sounding(self) -> bool:
        return self._active and bool(self._playing_key)

    def begin(self, tracks: list[Track]) -> None:
        """Итоги открыты; ``tracks`` — по порядку слайдов, для предзагрузки."""
        self._active = True
        self._taken_over = False
        self._queue = list(tracks)
        self._sources.clear()  # файлы прошлого раза уже удалены
        clear_preview_files()
        if self.enabled:
            self._hold_main()
            self._prefetch_next()

    def focus(self, track: Track | None) -> None:
        """Слайд сменился: ``track`` — что должно звучать (None — тишина)."""
        self._wanted = track
        if not self._audio_on():
            return
        key = build_track_key(track) if track is not None else ""
        if key and key == self._playing_key:
            return
        self._seq += 1
        self._wait_timer.stop()
        if track is None:
            self._silence()
            return
        if key in self._sources and key in self._starts:
            self._start_play(track)
        elif key in self._sources:
            self._ensure_probe(track)
            self._wait_timer.start(_HIGHLIGHT_WAIT_MS)
        else:
            self._request(track)
            self._wait_timer.start(_HIGHLIGHT_WAIT_MS + 6000)

    def set_enabled(self, enabled: bool) -> None:
        self._settings.setValue(_SETTING, bool(enabled))
        if not self._active or self._taken_over:
            return
        if enabled:
            self._hold_main()
            wanted, self._playing_key = self._wanted, ""
            self.focus(wanted)
            self._prefetch_next()
        else:
            self._seq += 1
            self._silence()
            self._release_main()

    def take_over(self) -> None:
        """Пользователь включил трек из итогов — играет основной плеер."""
        self._taken_over = True
        self._paused_main = False
        self._seq += 1
        self._wait_timer.stop()
        self._player.stop()
        self._set_playing("")

    def end(self) -> None:
        if not self._active:
            return
        self._active = False
        self._seq += 1
        self._wait_timer.stop()
        self._queue.clear()
        for probe in self._probes.values():
            probe.stop()
            probe.deleteLater()
        self._probes.clear()
        self._requested.clear()
        self._player.fade_out()
        self._set_playing("")
        self._release_main()
        # Файлы — когда плеер затих и отпустил их.
        QTimer.singleShot(_CLEANUP_DELAY_MS, self, self._cleanup_files)

    def _cleanup_files(self) -> None:
        if not self._active:
            self._sources.clear()
            clear_preview_files()

    # ------------------------------------------------------------ основной плеер

    def _audio_on(self) -> bool:
        return self._active and self.enabled and not self._taken_over

    def _gain(self) -> float:
        try:
            return output_gain(int(self._main.volume))
        except Exception:
            return 0.5

    def _hold_main(self) -> None:
        try:
            if self._main.is_playing():
                self._main.pause()
                self._paused_main = True
        except Exception:
            logger.debug("Итоги: не удалось поставить плеер на паузу", exc_info=True)

    def _release_main(self) -> None:
        if not self._paused_main:
            return
        self._paused_main = False
        try:
            self._main.resume()
        except Exception:
            logger.debug("Итоги: не удалось продолжить плеер", exc_info=True)

    # ------------------------------------------------------------ звук

    def _silence(self) -> None:
        self._player.fade_out()
        self._set_playing("")

    def _set_playing(self, key: str, label: str = "") -> None:
        self._playing_key = key
        self.now_playing_changed.emit(label)

    def _start_play(self, track: Track, start_ms: int | None = None) -> None:
        key = build_track_key(track)
        source = self._sources.get(key)
        if source is None:
            return
        self._wait_timer.stop()
        if start_ms is None:
            start_ms = self._starts.get(key)
        if start_ms is None:
            start_ms = track_highlights.fallback_start_ms(track.duration_ms)
        self._player.play(source, start_ms)
        self._set_playing(key, f"{track.title} — {track.author}")

    def _play_wanted_with_fallback(self) -> None:
        track = self._wanted
        if track is None or not self._audio_on():
            return
        if build_track_key(track) in self._sources:
            self._start_play(track)
        else:
            self._set_playing("")  # источника нет — тихий слайд

    # ------------------------------------------------------------ ссылки и моменты

    def _request(self, track: Track) -> None:
        key = build_track_key(track)
        if key in self._requested:
            return
        self._requested.add(key)
        streamer, paths = self._streamer, self._paths

        async def resolve() -> None:
            source: str | None = None
            heatmap = None
            try:
                if track.downloaded and paths is not None:
                    source = paths.find_track_file(track)
                if not source:
                    source = await streamer.open_preview(track)
                    if source and source.startswith("http"):
                        source = await download_preview(source, key) or source
                heatmap = streamer.youtube_heatmap(track)
            except Exception:
                logger.debug("Итоги: нет источника для %s", key, exc_info=True)
            self._bridge.invoke_main(lambda: self._on_resolved(track, source, heatmap))

        self._bridge.schedule(resolve())

    def _on_resolved(self, track: Track, source: str | None, heatmap: Any) -> None:
        if not self._active:
            return
        key = build_track_key(track)
        self._requested.discard(key)
        if source:
            self._sources[key] = source
            if key not in self._starts:
                start = track_highlights.cached_start_ms(key)
                if start is None:
                    start = track_highlights.from_heatmap(heatmap, track.duration_ms)
                    if start is not None:
                        track_highlights.remember_start_ms(key, start)
                if start is not None:
                    self._starts[key] = start
                else:
                    self._ensure_probe(track)
        wanted = self._wanted
        if (
            source
            and wanted is not None
            and build_track_key(wanted) == key
            and self._audio_on()
        ):
            if key in self._starts and self._playing_key != key:
                self._start_play(track)
            elif self._playing_key != key:
                self._wait_timer.start(_HIGHLIGHT_WAIT_MS)
        self._prefetch_next()

    def _ensure_probe(self, track: Track) -> None:
        key = build_track_key(track)
        source = self._sources.get(key)
        if key in self._probes or key in self._starts or source is None:
            return
        probe = EnergyProbe(source, self)
        probe.finished.connect(lambda levels, t=track: self._on_probe(t, levels))
        self._probes[key] = probe
        probe.start()

    def _on_probe(self, track: Track, levels: list[float] | None) -> None:
        key = build_track_key(track)
        probe = self._probes.pop(key, None)
        if probe is not None:
            probe.deleteLater()
        start = track_highlights.from_energy(levels) if levels else None
        if start is None:
            duration = (
                int(len(levels) * track_highlights.ENERGY_STEP_S * 1000)
                if levels
                else 0
            )
            start = track_highlights.fallback_start_ms(duration or track.duration_ms)
        self._starts[key] = start
        track_highlights.remember_start_ms(key, start)
        wanted = self._wanted
        if (
            self._audio_on()
            and wanted is not None
            and build_track_key(wanted) == key
            and self._playing_key != key
        ):
            self._start_play(track)
        self._prefetch_next()

    def _prefetch_next(self) -> None:
        """По одному: следующий слайд готов, пока смотришь текущий."""
        if not self._audio_on() or self._probes or self._requested:
            return
        while self._queue:
            track = self._queue.pop(0)
            key = build_track_key(track)
            if key not in self._sources:
                self._request(track)
                return
            if key not in self._starts:
                self._ensure_probe(track)
                return

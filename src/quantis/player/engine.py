"""Движок воспроизведения на Qt Multimedia (FFmpeg)."""

from __future__ import annotations

import logging
import math
from pathlib import Path
from time import monotonic
from typing import Callable

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QPlaybackOptions

try:
    from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat
except ImportError:  # Qt < 6.8
    QAudioBufferOutput = None  # type: ignore[misc, assignment]
    QAudioFormat = None  # type: ignore[misc, assignment]

from quantis.player.volume import output_gain

logger = logging.getLogger(__name__)


class QtMediaEngine:
    """Владеет QMediaPlayer и QAudioOutput; события — через колбэки."""

    def __init__(self) -> None:
        self._player = QMediaPlayer()
        self._audio = QAudioOutput()
        self._player.setAudioOutput(self._audio)
        self._apply_playback_options()

        self._playing_cbs: list[Callable[[], None]] = []
        self._paused_cbs: list[Callable[[], None]] = []
        self._stopped_cbs: list[Callable[[], None]] = []
        self._ended_cbs: list[Callable[[], None]] = []
        self._error_cbs: list[Callable[[str], None]] = []
        self._audio_buffer_cbs: list[Callable] = []
        self._buffer_output = None

        self._pending_seek_ms = 0
        self._volume = int(round(self._audio.volume() * 100))
        self._duck_gain = 1.0
        self._video_sink = None
        self._crossfade_ms = 0
        self._fade_player: QMediaPlayer | None = None
        self._fade_audio: QAudioOutput | None = None
        self._fade_timer: QTimer | None = None
        self._fade_in_gain = 1.0
        self._fade_out_gain = 0.0
        self._fade_started_at = 0.0
        self._fade_duration_ms = 0
        self._connect_player(self._player)

    def _connect_player(self, player: QMediaPlayer) -> None:
        player.mediaStatusChanged.connect(self._on_media_status)
        player.playbackStateChanged.connect(self._on_playback_state)
        player.errorOccurred.connect(self._on_error)
        player.durationChanged.connect(self._on_duration_changed)

    def _disconnect_player(self, player: QMediaPlayer) -> None:
        for sig, slot in (
            (player.mediaStatusChanged, self._on_media_status),
            (player.playbackStateChanged, self._on_playback_state),
            (player.errorOccurred, self._on_error),
            (player.durationChanged, self._on_duration_changed),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def set_video_sink(self, sink) -> None:
        """Обои читают кадры того же QMediaPlayer — без второго HTTP."""
        self._video_sink = sink
        self._player.setVideoSink(sink)

    def set_crossfade_ms(self, ms: int) -> None:
        self._crossfade_ms = max(0, min(12_000, int(ms)))
        if self._crossfade_ms == 0:
            self._cancel_crossfade()

    @property
    def media_player(self) -> QMediaPlayer:
        """Совместимость со старым кодом/тестами."""
        return self._player

    @property
    def audio_output(self) -> QAudioOutput:
        return self._audio

    @staticmethod
    def _to_url(source: str) -> QUrl:
        if source.startswith(("http://", "https://")):
            return QUrl(source)
        return QUrl.fromLocalFile(str(Path(source).resolve()))

    @staticmethod
    def _apply_playback_options_to(player: QMediaPlayer) -> None:
        options = QPlaybackOptions()
        options.setPlaybackIntent(QPlaybackOptions.PlaybackIntent.Playback)
        # Пока прокси переподключается к CDN, localhost-сокет Qt не должен отвалиться.
        options.setNetworkTimeout(60_000)
        player.setPlaybackOptions(options)

    def _apply_playback_options(self) -> None:
        try:
            self._apply_playback_options_to(self._player)
        except Exception:
            logger.debug("QPlaybackOptions недоступны", exc_info=True)

    def play_media(self, source: str, *, crossfade: bool = False) -> None:
        self._pending_seek_ms = 0
        url = self._to_url(source)
        if (
            crossfade
            and self._crossfade_ms > 0
            and self.is_playing()
            and self._player.source().isValid()
        ):
            self._start_crossfade(url)
            return
        self._cancel_crossfade()
        self._player.setSource(url)
        self._player.play()

    def _start_crossfade(self, next_url: QUrl) -> None:
        """Overlap-кроссфейд: старый поток затухает в _fade_player, новый стартует в _player."""
        self._cancel_crossfade()
        old_player, old_audio = self._player, self._audio
        self._disconnect_player(old_player)
        if self._video_sink is not None:
            try:
                old_player.setVideoSink(None)
            except Exception:
                pass
        if self._buffer_output is not None:
            try:
                old_player.setAudioBufferOutput(None)
            except Exception:
                pass

        new_player = QMediaPlayer()
        new_audio = QAudioOutput()
        new_player.setAudioOutput(new_audio)
        self._apply_playback_options_to(new_player)
        if self._video_sink is not None:
            new_player.setVideoSink(self._video_sink)
        if self._buffer_output is not None:
            try:
                new_player.setAudioBufferOutput(self._buffer_output)
            except Exception:
                pass
        self._connect_player(new_player)

        self._fade_player = old_player
        self._fade_audio = old_audio
        self._player = new_player
        self._audio = new_audio
        self._fade_in_gain = 0.0
        self._fade_out_gain = 1.0
        self._fade_duration_ms = self._crossfade_ms
        self._fade_started_at = monotonic()
        self._apply_output_volume()

        new_player.setSource(next_url)
        new_player.play()

        if self._fade_timer is None:
            self._fade_timer = QTimer()
            self._fade_timer.setInterval(30)
            self._fade_timer.timeout.connect(self._step_crossfade)
        self._fade_timer.start()

    def _step_crossfade(self) -> None:
        if self._fade_duration_ms <= 0:
            self._cancel_crossfade()
            return
        elapsed_ms = (monotonic() - self._fade_started_at) * 1000.0
        progress = min(1.0, max(0.0, elapsed_ms / self._fade_duration_ms))
        # Equal-power кривая (sin/cos): без провала громкости посередине перехода.
        angle = progress * (math.pi / 2.0)
        self._fade_in_gain = math.sin(angle)
        self._fade_out_gain = math.cos(angle)
        self._apply_output_volume()
        if progress >= 1.0:
            self._cancel_crossfade()

    def _cancel_crossfade(self) -> None:
        if self._fade_timer is not None and self._fade_timer.isActive():
            self._fade_timer.stop()
        if self._fade_player is not None:
            try:
                self._fade_player.stop()
                self._fade_player.setSource(QUrl())
                self._fade_player.setAudioOutput(None)
                self._fade_player.deleteLater()
            except Exception:
                pass
            self._fade_player = None
        if self._fade_audio is not None:
            try:
                self._fade_audio.deleteLater()
            except Exception:
                pass
            self._fade_audio = None
        self._fade_in_gain = 1.0
        self._fade_out_gain = 0.0
        self._fade_duration_ms = 0
        self._apply_output_volume()

    def pause_media(self) -> None:
        self._cancel_crossfade()
        self._player.pause()

    def resume_media(self) -> None:
        self._player.play()
        self._apply_pending_seek()

    def stop_media(self) -> None:
        self._cancel_crossfade()
        self._pending_seek_ms = 0
        self._player.stop()

    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def is_buffering(self) -> bool:
        status = self._player.mediaStatus()
        return status in (
            QMediaPlayer.MediaStatus.LoadingMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.StalledMedia,
        )

    def get_position_ms(self) -> int:
        return max(0, int(self._player.position()))

    def set_position_ms(self, ms: int) -> None:
        self._pending_seek_ms = 0
        self._player.setPosition(max(0, int(ms)))

    def request_seek(self, ms: int) -> None:
        self._pending_seek_ms = max(0, int(ms))
        self._apply_pending_seek()

    def _apply_pending_seek(self) -> None:
        ms = self._pending_seek_ms
        if ms <= 0:
            return
        status = self._player.mediaStatus()
        if status in (
            QMediaPlayer.MediaStatus.EndOfMedia,
            QMediaPlayer.MediaStatus.InvalidMedia,
            QMediaPlayer.MediaStatus.NoMedia,
        ):
            return
        duration = self.get_duration_ms()
        ready = status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        )
        if duration <= 0 and not ready:
            return
        target = ms
        if duration > 400:
            target = min(ms, duration - 400)
        self._player.setPosition(target)
        # QMediaPlayer.setPosition() асинхронен, поэтому position() сразу после вызова
        # ещё может возвращать старое значение; если медиа готово/известна длительность,
        # не повторяем seek бесконечно и не откатываем воспроизведение назад.
        if duration > 0 or (ready and self._player.isSeekable()):
            self._pending_seek_ms = 0
        else:
            position = self.get_position_ms()
            if abs(position - target) <= 1500:
                self._pending_seek_ms = 0

    def _on_duration_changed(self, _duration: int) -> None:
        self._apply_pending_seek()

    def get_duration_ms(self) -> int:
        return max(0, int(self._player.duration()))

    def get_volume(self) -> int:
        return self._volume

    def set_volume(self, value: int) -> None:
        self._volume = max(0, min(100, int(value)))
        self._apply_output_volume()

    def get_duck_gain(self) -> float:
        return self._duck_gain

    def set_duck_gain(self, gain: float) -> None:
        self._duck_gain = max(0.0, min(1.0, float(gain)))
        self._apply_output_volume()

    def _apply_output_volume(self) -> None:
        self._audio.setVolume(
            output_gain(self._volume, self._duck_gain * self._fade_in_gain)
        )
        if self._fade_audio is not None:
            self._fade_audio.setVolume(
                output_gain(self._volume, self._duck_gain * self._fade_out_gain)
            )

    def on_playing(self, callback: Callable[[], None]) -> None:
        self._playing_cbs.append(callback)

    def on_paused(self, callback: Callable[[], None]) -> None:
        self._paused_cbs.append(callback)

    def on_stopped(self, callback: Callable[[], None]) -> None:
        self._stopped_cbs.append(callback)

    def on_ended(self, callback: Callable[[], None]) -> None:
        self._ended_cbs.append(callback)

    def on_error(self, callback: Callable[[str], None]) -> None:
        self._error_cbs.append(callback)

    def on_audio_buffer(self, callback: Callable) -> None:
        """PCM текущего потока — для визуализатора, без второго HTTP."""
        self._audio_buffer_cbs.append(callback)
        self._ensure_buffer_output()

    def _ensure_buffer_output(self) -> None:
        if self._buffer_output is not None or QAudioBufferOutput is None:
            return
        try:
            fmt = QAudioFormat()
            fmt.setSampleRate(22050)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            output = QAudioBufferOutput(fmt)
            output.audioBufferReceived.connect(self._emit_audio_buffer)
            self._player.setAudioBufferOutput(output)
            self._buffer_output = output
        except Exception:
            logger.debug("QAudioBufferOutput недоступен", exc_info=True)

    def _emit_audio_buffer(self, buffer) -> None:
        if not buffer.isValid():
            return
        for callback in self._audio_buffer_cbs:
            callback(buffer)

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._pending_seek_ms = 0
            duration = self.get_duration_ms()
            position = self.get_position_ms()
            if duration > 1000 and position < duration - 1000:
                logger.warning(
                    "Поток оборвался рано (%sms из %sms)",
                    position,
                    duration,
                )
            for callback in self._ended_cbs:
                callback()
            return
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._apply_pending_seek()

    def _on_playback_state(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            for callback in self._playing_cbs:
                callback()
        elif state == QMediaPlayer.PlaybackState.PausedState:
            for callback in self._paused_cbs:
                callback()
        elif state == QMediaPlayer.PlaybackState.StoppedState:
            for callback in self._stopped_cbs:
                callback()

    def _on_error(self, error: QMediaPlayer.Error, message: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        text = message or str(error)
        for callback in self._error_cbs:
            callback(text)

"""Связь очереди и плеера с локальной сессией и журналом звучания."""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from uuid import uuid4

from listen_stats import ListenStats, SoundClock
from queue_ops import edit
from session_store import SessionStore
from sources import Result

log = logging.getLogger(__name__)


@dataclass
class Removal:
    until: float
    edited: list
    generation: int
    row: int
    track: Result
    current: int
    planned: int | None
    playing: bool
    position: int
    wave: object
    wave_name: str


class PlaybackFeatures:
    def __init__(self, app, directory):
        self.app = app
        self.store = SessionStore(directory / "session.json")
        self.db = ListenStats(directory / "listens.sqlite3")
        self.worker = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="listen-stats"
        )
        self.clock = SoundClock()
        self.song = None
        self.pending = None
        self.generation = 0
        self.undo = None
        self.period = 7
        self.report_id = 0
        self.report = {}
        self.closed = False
        saved = self.store.load()
        if saved:
            tracks, app._current, self.pending, app._shuffle, app._repeat = saved
            app._set_queue(tracks)

    def save(self, force=True):
        app = self.app
        self.store.save(
            app._queue,
            app._current,
            app.position,
            app.shuffle,
            app.repeatMode,
            force=force,
        )

    def start(self, song, position):
        self.flush_stats()
        self.generation += 1
        self.pending = position
        self.reset_listen(song)
        return self.generation

    def pause_loading(self, position):
        """Пауза, пока ссылка ещё ищется: отмена удаления остаётся в силе."""
        generation = self.start(None, position)
        if self.undo:
            self.undo.generation = generation

    def reset_listen(self, song):
        self.song = song
        self.clock = SoundClock()
        self.play_id = uuid4().hex
        self.day = date.today()
        self.saved_ms = 0
        self.length = song.duration * 1000 if song else 0

    def _submit(self, fn, *args):
        if self.closed:
            return

        def run():
            try:
                fn(*args)
            except Exception:
                log.exception("Не удалось обновить статистику")

        self.worker.submit(run)

    def flush_stats(self):
        if self.song and self.clock.elapsed > self.saved_ms:
            self.saved_ms = int(self.clock.elapsed)
            self._submit(
                self.db.record,
                self.play_id,
                self.song,
                self.saved_ms,
                self.length,
                min(self.clock.daily, default=self.day),
                self.clock.daily.copy(),
            )

    def sample(self, position, playing):
        if self.song is None or self.pending is not None:
            return
        self.length = self.app.duration or self.length
        self.clock.sample(position, time.monotonic(), playing)
        threshold = min(30000, self.length / 2) if self.length else 30000
        if self.clock.elapsed >= threshold and (
            self.saved_ms < threshold or self.clock.elapsed - self.saved_ms >= 10000
        ):
            self.flush_stats()

    def checkpoint(self):
        self.save()
        self.flush_stats()

    def request(self, days):
        self.flush_stats()
        self.period = days if days in (7, 30) else 0
        self.report_id += 1
        request, period = self.report_id, self.period

        def query():
            self.app.statsReady.emit(request, self.db.report(period))

        self._submit(query)

    def top_tracks(self):
        """Частые треки за месяц; зовётся из рабочего потока."""
        return [
            Result(**{k: v for k, v in t.items() if k != "count"})
            for t in self.db.report(30)["tracks"]
        ]

    def clear_stats(self):
        self.reset_listen(self.song)
        self._submit(self.db.clear)
        self.request(self.period)

    def play_top(self, row):
        tracks = [
            Result(**{k: v for k, v in t.items() if k != "count"})
            for t in self.report.get("tracks", [])
        ]
        if 0 <= row < len(tracks):
            self.app._stop_wave()
            self.app._set_queue(tracks)
            self.app._play_at(row)

    def change_queue(self, action, row):
        app = self.app
        before = app._queue
        current, planned = app._current, app._planned_next
        order, new, following = edit(
            len(before),
            current,
            planned,
            action,
            row,
            shuffle=app.shuffle,
            wave=app.waveActive,
        )
        if order == list(range(len(before))) and not (
            action == "clear" and app.waveActive
        ):
            return
        position, playing = app.position, app.playing
        wave, wave_name = app._wave, app._wave_name
        if action == "clear" or not order:
            app._stop_wave()
        app._set_queue([before[i] for i in order])
        replaced = current not in order
        self._select(new, following, replaced, playing, 0)
        self.undo = None
        if action == "remove":
            self.undo = Removal(
                time.monotonic() + 6,
                app._queue,
                self.generation,
                row,
                before[row],
                current,
                planned,
                playing,
                position,
                wave,
                wave_name,
            )
        app.queueEditChanged.emit()

    def forget_undo(self):
        if self.undo:
            self.undo = None
            self.app.queueEditChanged.emit()

    def undo_removal(self):
        app = self.app
        if not self.undo:
            return
        removed = self.undo
        self.forget_undo()
        if time.monotonic() > removed.until or self.generation != removed.generation:
            return
        # Волна могла дописать следующую порцию, пока была видна кнопка отмены.
        queue = list(app._queue)
        if queue[: len(removed.edited)] != removed.edited:
            return
        if not removed.edited and queue:
            return
        if not queue and removed.wave is not None:
            app._wave, app._wave_name = removed.wave, removed.wave_name
            app.waveChanged.emit()
        queue.insert(removed.row, removed.track)
        app._set_queue(queue)
        replaced = removed.row == removed.current
        playing = removed.playing and (app.playing or not removed.edited)
        self._select(
            removed.current, removed.planned, replaced, playing, removed.position
        )

    def _select(self, row, planned, replaced, playing, position):
        app = self.app
        app._current = row
        if replaced and row >= 0 and playing:
            app._play_at(row, position)
            app._planned_next = planned
            return
        if replaced:
            self.start(None, position if row >= 0 else None)
            app._clear_playback()
        app._planned_next = planned
        app.trackChanged.emit()
        app.likesChanged.emit()
        self.save()

    def close(self):
        if not self.closed:
            self.checkpoint()
            self.closed = True
            self.worker.shutdown(wait=True)

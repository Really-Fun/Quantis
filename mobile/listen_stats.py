"""Локальный учёт прослушиваний по времени движения позиции плеера."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta

from session_store import metadata
from sources import YANDEX


class SoundClock:
    def __init__(self):
        self.elapsed = 0.0
        self.daily = {}
        self.reset_position()

    def reset_position(self):
        self.previous = None

    def sample(self, position, now, playing, *, local_time=None):
        if self.previous is not None:
            last_pos, last_time = self.previous
            delta = max(0, min(position - last_pos, (now - last_time) * 1000))
            self.elapsed += delta
            if delta:
                end = local_time or datetime.now()
                start = end - timedelta(milliseconds=delta)
                while start < end:
                    midnight = datetime.combine(
                        start.date() + timedelta(days=1), datetime.min.time()
                    )
                    stop = min(midnight, end)
                    day = start.date()
                    self.daily[day] = (
                        self.daily.get(day, 0) + (stop - start).total_seconds() * 1000
                    )
                    start = stop
        self.previous = (position, now) if playing else None


class ListenStats:
    def __init__(self, path):
        self.path = path

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.execute("""CREATE TABLE IF NOT EXISTS plays (
            id TEXT PRIMARY KEY, day TEXT, source TEXT, track_id TEXT,
            artist TEXT, track TEXT, ms INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS minutes (
            id TEXT, day TEXT, ms INTEGER, PRIMARY KEY (id, day))""")
        return db

    def record(self, play_id, track, elapsed, duration, day, daily=None):
        threshold = min(30000, duration / 2) if duration > 0 else 30000
        if elapsed < threshold:
            return
        with closing(self._open()) as db, db:
            db.execute(
                """INSERT INTO plays VALUES (?,?,?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET ms=max(ms, excluded.ms)""",
                (
                    play_id,
                    day.isoformat(),
                    track.source,
                    track.track_id,
                    track.artist,
                    json.dumps(metadata(track), ensure_ascii=False),
                    int(elapsed),
                ),
            )

            db.executemany(
                """INSERT INTO minutes VALUES (?,?,?)
                              ON CONFLICT(id, day) DO UPDATE SET ms=max(ms, excluded.ms)""",
                [
                    (play_id, d.isoformat(), round(ms))
                    for d, ms in (daily or {day: elapsed}).items()
                ],
            )

    def clear(self):
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM plays")
            db.execute("DELETE FROM minutes")

    def report(self, days, today=None):
        today = today or date.today()
        start = today - timedelta(days=days - 1) if days else date.min
        where = " FROM plays WHERE day BETWEEN ? AND ? "
        bounds = (start.isoformat(), today.isoformat())
        with closing(self._open()) as db:
            (count,) = db.execute("SELECT count(*)" + where, bounds).fetchone()
            tracks = [
                dict(json.loads(raw), count=n)
                for raw, n in db.execute(
                    "SELECT max(track), count(*)"
                    + where
                    + "GROUP BY source, track_id ORDER BY count(*) DESC, sum(ms) DESC, source, track_id LIMIT 5",
                    bounds,
                )
            ]
            counts = Counter()
            for source, artist, plays in db.execute(
                "SELECT source, artist, count(*)"
                + where
                + "AND artist != '' GROUP BY source, artist ORDER BY artist",
                bounds,
            ):
                # Источник Яндекса соединяет список имён через запятую.
                names = artist.split(", ") if source == YANDEX else [artist]
                for name in dict.fromkeys(names):
                    counts[name] += plays
            artists = [dict(artist=name, count=n) for name, n in counts.most_common(5)]
            totals = dict(
                db.execute(
                    "SELECT day, sum(ms) FROM minutes WHERE day BETWEEN ? AND ? GROUP BY day",
                    bounds,
                )
            )
        if not days:
            start = date.fromisoformat(min(totals)) if totals else today
        chart = []
        for offset in range((today - start).days + 1):
            day = (start + timedelta(days=offset)).isoformat()
            chart.append(dict(day=day, ms=totals.get(day, 0)))
        return dict(
            count=count,
            ms=sum(totals.values()),
            tracks=tracks,
            artists=artists,
            days=chart,
            peak=max(totals.values(), default=0),
        )

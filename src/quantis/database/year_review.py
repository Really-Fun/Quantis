"""Итоги года: агрегаты прослушиваний за календарный год.

Источник — ``listen_log`` (каждое полное прослушивание со временем). Журнал
появился не сразу: если он начался уже внутри года, а в ``track_history`` у
трека прослушиваний больше, чем в журнале, недостающие считаем пришедшимися
на ``last_played_at`` трека. Такие итоги помечены ``exact=False``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from quantis.database.sync_history import _connect, ensure_schema
from quantis.utils.artists import primary_artist

TOP_LIMIT = 5
# Треков больше, чем на слайде: из них собирается плейлист «Топ года».
TOP_TRACKS_LIMIT = 50
# Артистов тоже больше: полные итоги на сайте показывают весь список.
TOP_ARTISTS_LIMIT = 50
# «Последнее время» — столько дней до сегодняшнего включительно.
RECENT_DAYS = 21
RECENT_LIMIT = 10
# Трек без длительности считаем средней песней; мега-миксы — не дольше 20 мин.
_FALLBACK_TRACK_MS = 180_000
_TRACK_CAP_MS = 20 * 60 * 1000
# Меньше записей журнала за год — ритм по всем событиям, иначе графики пусты.
_RHYTHM_MIN_LOG = 50


@dataclass(frozen=True, slots=True)
class YearTrack:
    track_key: str
    title: str
    author: str
    source: str
    duration_ms: int
    listens: int

    def as_entry(self) -> dict[str, Any]:
        """Строка для ``build_tracks_from_entries``."""
        return {
            "track_key": self.track_key,
            "title": self.title,
            "author": self.author,
            "source": self.source,
            "duration_ms": self.duration_ms,
            "listen_count": self.listens,
        }


@dataclass(frozen=True, slots=True)
class YearArtist:
    name: str
    listens: int
    played_ms: int
    tracks: int
    top_track: YearTrack


@dataclass(frozen=True, slots=True)
class YearReview:
    year: int
    listens: int = 0
    listened_ms: int = 0
    unique_tracks: int = 0
    unique_artists: int = 0
    active_days: int = 0
    longest_streak: int = 0
    likes: int = 0
    top_tracks: tuple[YearTrack, ...] = ()
    top_artists: tuple[YearArtist, ...] = ()
    hours: tuple[int, ...] = (0,) * 24
    weekdays: tuple[int, ...] = (0,) * 7
    months: tuple[int, ...] = (0,) * 12
    busiest_day: date | None = None
    busiest_day_listens: int = 0
    first_track: YearTrack | None = None
    exact: bool = True

    @property
    def is_empty(self) -> bool:
        return self.listens == 0

    @property
    def minutes(self) -> int:
        return self.listened_ms // 60_000


def _year_bounds(year: int) -> tuple[int, int]:
    """Начало года и следующего — в локальном времени, как видит пользователь."""
    return (
        int(datetime(year, 1, 1).timestamp()),
        int(datetime(year + 1, 1, 1).timestamp()),
    )


def _track_ms(duration_ms: int) -> int:
    duration = int(duration_ms or 0)
    if duration <= 0:
        return _FALLBACK_TRACK_MS
    return min(duration, _TRACK_CAP_MS)


def _longest_streak(days: set[date]) -> int:
    best = run = 0
    previous: date | None = None
    for day in sorted(days):
        run = run + 1 if previous is not None and day - previous == timedelta(1) else 1
        best = max(best, run)
        previous = day
    return best


def fetch_year_review(year: int, db_path: Path | None = None) -> YearReview:
    start, end = _year_bounds(year)
    with _connect(db_path) as conn:
        ensure_schema(conn)
        log_rows = conn.execute(
            """
            SELECT track_key, author, played_at FROM listen_log
            WHERE played_at >= ? AND played_at < ?
            ORDER BY played_at ASC;
            """,
            (start, end),
        ).fetchall()
        first_logged = conn.execute(
            "SELECT MIN(played_at) AS t FROM listen_log;"
        ).fetchone()["t"]
        history = {
            str(row["track_key"]): row
            for row in conn.execute(
                """
                SELECT track_key, title, author, source, duration_ms,
                       listen_count, played_ms, last_played_at
                FROM track_history;
                """
            )
        }
        likes = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM liked_tracks WHERE liked_at >= ? AND liked_at < ?;",
                (start, end),
            ).fetchone()["n"]
            or 0
        )

    # Журнал покрывает весь год — считаем только по нему.
    exact = first_logged is not None and int(first_logged) < start

    events: list[tuple[str, int]] = [
        (str(row["track_key"]), int(row["played_at"])) for row in log_rows
    ]
    log_authors = {str(row["track_key"]): str(row["author"]) for row in log_rows}
    per_track = Counter(key for key, _ in events)
    extra_ms: dict[str, int] = {}

    if not exact:
        for key, row in history.items():
            last = int(row["last_played_at"] or 0)
            if not (start <= last < end):
                continue
            missing = int(row["listen_count"] or 0) - per_track.get(key, 0)
            if missing > 0:
                per_track[key] += missing
                events.extend([(key, last)] * missing)
            # played_ms честнее для старых записей: там реальное время в эфире.
            logged_ms = per_track[key] * _track_ms(int(row["duration_ms"] or 0))
            extra_ms[key] = max(0, int(row["played_ms"] or 0) - logged_ms)

    if not per_track:
        return YearReview(year=year, likes=likes, exact=exact)

    def year_track(key: str) -> YearTrack:
        row = history.get(key)
        if row is None:
            source = key.split(":", 1)[0] if ":" in key else "youtube"
            return YearTrack(
                key, key, log_authors.get(key, ""), source, 0, per_track[key]
            )
        return YearTrack(
            track_key=key,
            title=str(row["title"]),
            author=str(row["author"]),
            source=str(row["source"]),
            duration_ms=int(row["duration_ms"] or 0),
            listens=per_track[key],
        )

    tracks = {key: year_track(key) for key in per_track}
    ranked = sorted(tracks.values(), key=lambda t: (-t.listens, t.title.casefold()))
    track_ms = {
        key: t.listens * _track_ms(t.duration_ms) + extra_ms.get(key, 0)
        for key, t in tracks.items()
    }

    artists: dict[str, dict[str, Any]] = {}
    for track in ranked:
        name = primary_artist(track.author)
        if not name:
            continue
        group = artists.setdefault(
            name.casefold(),
            {"name": name, "listens": 0, "ms": 0, "tracks": 0, "top": track},
        )
        group["listens"] += track.listens
        group["ms"] += track_ms[track.track_key]
        group["tracks"] += 1
    top_artists = sorted(
        artists.values(), key=lambda g: (-g["listens"], g["name"].casefold())
    )[:TOP_ARTISTS_LIMIT]

    # Достроенные события (exact=False) лежат кучей на last_played_at: для
    # месяцев и активных дней годятся, а час, день недели и день-рекорд они
    # бы исказили — их считаем по журналу, если в нём хватает записей.
    logged_times = [int(row["played_at"]) for row in log_rows]
    rhythm_times = (
        logged_times
        if len(logged_times) >= _RHYTHM_MIN_LOG or exact
        else [t for _k, t in events]
    )
    hours = [0] * 24
    weekdays = [0] * 7
    for played_at in rhythm_times:
        moment = datetime.fromtimestamp(played_at)
        hours[moment.hour] += 1
        weekdays[moment.weekday()] += 1
    months = [0] * 12
    active: set[date] = set()
    for _key, played_at in events:
        moment = datetime.fromtimestamp(played_at)
        months[moment.month - 1] += 1
        active.add(moment.date())
    logged_days = Counter(datetime.fromtimestamp(t).date() for t in logged_times)
    busiest, busiest_n = (
        max(logged_days.items(), key=lambda kv: (kv[1], kv[0]))
        if logged_days
        else (None, 0)
    )

    first_track = tracks.get(str(log_rows[0]["track_key"])) if log_rows else None

    return YearReview(
        year=year,
        listens=sum(per_track.values()),
        listened_ms=sum(track_ms.values()),
        unique_tracks=len(tracks),
        unique_artists=len(artists),
        active_days=len(active),
        longest_streak=_longest_streak(active),
        likes=likes,
        top_tracks=tuple(ranked[:TOP_TRACKS_LIMIT]),
        top_artists=tuple(
            YearArtist(
                name=g["name"],
                listens=g["listens"],
                played_ms=g["ms"],
                tracks=g["tracks"],
                top_track=g["top"],
            )
            for g in top_artists
        ),
        hours=tuple(hours),
        weekdays=tuple(weekdays),
        months=tuple(months),
        busiest_day=busiest,
        busiest_day_listens=busiest_n,
        first_track=first_track,
        exact=exact,
    )


def review_year(today: date | None = None, db_path: Path | None = None) -> int:
    """Какой год подводить: текущий, а в январе — прошлый, если он не пуст."""
    today = today or date.today()
    if today.month == 1:
        start, end = _year_bounds(today.year - 1)
        with _connect(db_path) as conn:
            ensure_schema(conn)
            had = conn.execute(
                "SELECT 1 FROM listen_log WHERE played_at >= ? AND played_at < ? LIMIT 1;",
                (start, end),
            ).fetchone()
        if had:
            return today.year - 1
    return today.year


@dataclass(frozen=True, slots=True)
class RecentStats:
    """Что слушалось последние ``days`` дней — только по точному журналу."""

    days: int
    start: date
    end: date
    listens: int = 0
    top_tracks: tuple[YearTrack, ...] = ()
    top_artists: tuple[tuple[str, int], ...] = ()
    """(артист, прослушиваний)."""
    daily: tuple[int, ...] = ()
    """Прослушивания по дням, от ``start`` до ``end``."""

    @property
    def is_empty(self) -> bool:
        return self.listens == 0


def fetch_recent_stats(
    days: int = RECENT_DAYS,
    today: date | None = None,
    db_path: Path | None = None,
) -> RecentStats:
    today = today or date.today()
    start_day = today - timedelta(days=days - 1)
    start = int(datetime.combine(start_day, datetime.min.time()).timestamp())
    end = int(
        datetime.combine(today + timedelta(days=1), datetime.min.time()).timestamp()
    )
    with _connect(db_path) as conn:
        ensure_schema(conn)
        rows = conn.execute(
            """
            SELECT l.track_key, l.author AS log_author, l.played_at,
                   h.title, h.author, h.source, h.duration_ms
            FROM listen_log AS l
            LEFT JOIN track_history AS h ON h.track_key = l.track_key
            WHERE l.played_at >= ? AND l.played_at < ?;
            """,
            (start, end),
        ).fetchall()
    if not rows:
        return RecentStats(days, start_day, today, daily=(0,) * days)

    per_track: Counter[str] = Counter()
    meta: dict[str, Any] = {}
    daily = [0] * days
    for row in rows:
        key = str(row["track_key"])
        per_track[key] += 1
        meta.setdefault(key, row)
        index = (datetime.fromtimestamp(int(row["played_at"])).date() - start_day).days
        if 0 <= index < days:
            daily[index] += 1

    def track_of(key: str) -> YearTrack:
        row = meta[key]
        source = row["source"] or (key.split(":", 1)[0] if ":" in key else "youtube")
        return YearTrack(
            track_key=key,
            title=str(row["title"] or key),
            author=str(row["author"] or row["log_author"] or ""),
            source=str(source),
            duration_ms=int(row["duration_ms"] or 0),
            listens=per_track[key],
        )

    tracks = sorted(
        (track_of(k) for k in per_track), key=lambda t: (-t.listens, t.title.casefold())
    )
    artists: Counter[str] = Counter()
    names: dict[str, str] = {}
    for track in tracks:
        name = primary_artist(track.author)
        if name:
            names.setdefault(name.casefold(), name)
            artists[name.casefold()] += track.listens
    top_artists = sorted(artists.items(), key=lambda kv: (-kv[1], kv[0]))[:RECENT_LIMIT]
    return RecentStats(
        days=days,
        start=start_day,
        end=today,
        listens=len(rows),
        top_tracks=tuple(tracks[:RECENT_LIMIT]),
        top_artists=tuple((names[k], n) for k, n in top_artists),
        daily=tuple(daily),
    )

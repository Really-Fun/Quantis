"""Итоги года: агрегаты за год и экран-«истории»."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QWidget

from quantis.database.sync_history import _connect, ensure_schema
from quantis.database.year_review import fetch_year_review, review_year


def _ts(*args: int) -> int:
    return int(datetime(*args).timestamp())


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "history.db"
    with _connect(path) as conn:
        ensure_schema(conn)
    return path


def _track(
    conn: sqlite3.Connection,
    key: str,
    author: str,
    *,
    listens: int,
    last: int,
    duration_ms: int = 200_000,
    played_ms: int = 0,
) -> None:
    conn.execute(
        """
        INSERT INTO track_history (track_key, title, author, source, position_ms,
            duration_ms, listen_count, last_played_at, played_ms)
        VALUES (?, ?, ?, 'yandex', 0, ?, ?, ?, ?);
        """,
        (key, f"Song {key}", author, duration_ms, listens, last, played_ms),
    )


def _log(conn: sqlite3.Connection, key: str, author: str, *times: int) -> None:
    conn.executemany(
        "INSERT INTO listen_log (track_key, author, played_at) VALUES (?, ?, ?);",
        [(key, author, t) for t in times],
    )


def test_empty_year(tmp_path) -> None:
    review = fetch_year_review(2026, _db(tmp_path))
    assert review.is_empty
    assert review.top_tracks == ()


def test_exact_year_counts_only_that_year(tmp_path) -> None:
    db = _db(tmp_path)
    with _connect(db) as conn:
        # Журнал начался в 2025 — итоги 2026 точные.
        _track(conn, "yandex:1", "Narvent, VØJ", listens=4, last=_ts(2026, 3, 2, 23))
        _track(conn, "yandex:2", "Narvent", listens=1, last=_ts(2026, 3, 3, 22))
        _track(conn, "yandex:3", "Other", listens=1, last=_ts(2025, 6, 1))
        _log(conn, "yandex:3", "Other", _ts(2025, 6, 1))
        _log(
            conn,
            "yandex:1",
            "Narvent, VØJ",
            _ts(2026, 3, 1, 23),
            _ts(2026, 3, 2, 23),
            _ts(2026, 3, 2, 23, 30),
        )
        _log(conn, "yandex:2", "Narvent", _ts(2026, 3, 3, 22))
        conn.execute(
            "INSERT INTO liked_tracks VALUES ('yandex:1', 'Song', 'Narvent', 'yandex', ?);",
            (_ts(2026, 3, 2),),
        )
        conn.commit()

    review = fetch_year_review(2026, db)
    assert review.exact
    assert review.listens == 4  # прослушивание 2025 года не попало
    assert [t.track_key for t in review.top_tracks] == ["yandex:1", "yandex:2"]
    assert review.top_tracks[0].listens == 3
    # «Narvent, VØJ» и «Narvent» — один артист.
    assert review.unique_artists == 1
    assert review.top_artists[0].name == "Narvent"
    assert review.top_artists[0].listens == 4
    assert review.listened_ms == 4 * 200_000
    assert review.active_days == 3
    assert review.longest_streak == 3
    assert review.busiest_day == date(2026, 3, 2)
    assert review.busiest_day_listens == 2
    assert review.months[2] == 4
    assert max(range(24), key=lambda h: review.hours[h]) == 23
    assert review.likes == 1
    assert review.first_track is not None
    assert review.first_track.track_key == "yandex:1"


def test_log_started_mid_year_fills_from_history(tmp_path) -> None:
    db = _db(tmp_path)
    with _connect(db) as conn:
        # 10 прослушиваний, из них в журнале только 2 (журнал появился в ноябре).
        _track(
            conn,
            "yandex:1",
            "Artist",
            listens=10,
            last=_ts(2026, 11, 20),
            played_ms=40 * 60_000,
        )
        _log(conn, "yandex:1", "Artist", _ts(2026, 11, 15), _ts(2026, 11, 20))
        conn.commit()

    review = fetch_year_review(2026, db)
    assert not review.exact
    assert review.listens == 10
    # played_ms старой записи больше, чем 10 × 200 с — берём реальное время.
    assert review.listened_ms == 40 * 60_000
    # День-рекорд — только по журналу, без достроенной кучи на last_played_at.
    assert review.busiest_day_listens == 1


def test_review_year_january_shows_previous(tmp_path) -> None:
    db = _db(tmp_path)
    assert review_year(date(2027, 1, 10), db) == 2027
    with _connect(db) as conn:
        _log(conn, "yandex:1", "A", _ts(2026, 12, 31, 20))
        conn.commit()
    assert review_year(date(2027, 1, 10), db) == 2026
    assert review_year(date(2027, 2, 1), db) == 2027


# ------------------------------------------------------------------ UI


def test_plural_and_personality() -> None:
    from quantis.ui.views.year_review import group_digits, personality, plural

    forms = ("минута", "минуты", "минут")
    assert [plural(n, *forms) for n in (1, 2, 5, 11, 21, 104)] == [
        "минута",
        "минуты",
        "минут",
        "минут",
        "минута",
        "минуты",
    ]
    assert group_digits(8530) == "8 530"
    hours = [0] * 24
    hours[23] = 5
    assert personality(tuple(hours))[0] == "Ночная сова"
    hours[23], hours[7] = 0, 5
    assert personality(tuple(hours))[0] == "Ранняя пташка"


@pytest.fixture
def review_data(tmp_path):
    from quantis.services.track_builder import build_tracks_from_entries
    from quantis.ui.viewmodels.stats_vm import YearReviewData

    db = _db(tmp_path)
    with _connect(db) as conn:
        for i in range(6):
            key = f"yandex:{i}"
            _track(conn, key, f"Artist {i}", listens=6 - i, last=_ts(2026, 5, 1))
            _log(
                conn,
                key,
                f"Artist {i}",
                *[_ts(2026, 5, 1 + n, 21) for n in range(6 - i)],
            )
        _track(conn, "yandex:old", "Old", listens=1, last=_ts(2025, 5, 1))
        _log(conn, "yandex:old", "Old", _ts(2025, 5, 1))
        conn.commit()
    review = fetch_year_review(2026, db)
    tracks = build_tracks_from_entries([t.as_entry() for t in review.top_tracks])
    covers = build_tracks_from_entries(
        [a.top_track.as_entry() for a in review.top_artists]
    )
    return YearReviewData(review, tuple(tracks), tuple(covers))


def test_overlay_slides_and_navigation(qapp, review_data) -> None:
    from quantis.ui.views.year_review import YearReviewOverlay

    host = QWidget()
    host.resize(1100, 760)
    overlay = YearReviewOverlay(host)
    played: list[int] = []
    closed: list[bool] = []
    overlay.play_requested.connect(played.append)
    overlay.closed.connect(lambda: closed.append(True))
    overlay.open(review_data)

    assert overlay.slide_keys[0] == "intro"
    assert overlay.slide_keys[-2:] == ["summary", "full"]
    assert {"top_artist", "artists", "top_track", "tracks", "rhythm"} <= set(
        overlay.slide_keys
    )
    assert overlay.geometry() == host.rect()

    # Каждый слайд рисуется без исключений в начале, середине и конце анимации.
    for index in range(len(overlay.slide_keys)):
        overlay._go(index)
        for t in (0.0, 0.8, 6.5):
            overlay._slide_t = t
            overlay.grab()

    overlay._go(0)
    keys = Qt.Key
    overlay.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress, keys.Key_Right, Qt.KeyboardModifier.NoModifier
        )
    )
    assert overlay.current_index == 1
    overlay.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress, keys.Key_Left, Qt.KeyboardModifier.NoModifier
        )
    )
    assert overlay.current_index == 0

    # Слайд сам перелистывается по таймеру, последний — нет.
    overlay._slide_t = 100
    overlay._last_tick -= 0.01
    overlay._tick()
    assert overlay.current_index == 1
    overlay._go(len(overlay.slide_keys) - 1)
    overlay._slide_t = 100
    overlay._tick()
    assert overlay.current_index == len(overlay.slide_keys) - 1

    overlay._run_action("play_all")
    assert played == [0]

    host.resize(900, 600)
    qapp.processEvents()
    overlay.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress, keys.Key_Escape, Qt.KeyboardModifier.NoModifier
        )
    )
    assert closed == [True]
    assert not overlay.isVisible()


def test_card_image_renders(qapp, review_data) -> None:
    from quantis.ui.views.year_review import YearReviewOverlay, render_card

    host = QWidget()
    overlay = YearReviewOverlay(host)
    overlay.open(review_data)
    image = overlay.card_image(360)
    assert image is not None
    assert (image.width(), image.height()) == (360, 640)
    # Карточка не пустая: в центре есть непрозрачные пиксели.
    assert image.pixelColor(180, 320).alpha() > 0
    canvas = QImage(200, 356, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(canvas)
    render_card(
        painter,
        QRectF(QPointF(0, 0), canvas.size().toSizeF()),
        review_data,
        overlay._pal_to,
    )
    painter.end()


def test_banner_hidden_without_review(qapp, review_data) -> None:
    from quantis.database.year_review import YearReview
    from quantis.ui.views.year_review import YearReviewBanner

    banner = YearReviewBanner()
    banner.set_review(YearReview(year=2026))
    assert banner.isHidden()
    banner.set_review(review_data.review)
    assert not banner.isHidden()
    banner.grab()

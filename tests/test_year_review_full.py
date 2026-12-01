"""Итоги года: «сейчас на повторе» и полные итоги на сайте."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest
import pytest_asyncio
from aiohttp import web
from PySide6.QtWidgets import QWidget

from quantis.database.sync_history import _connect, ensure_schema
from quantis.database.year_review import fetch_recent_stats, fetch_year_review
from quantis.services import year_review_upload as upl


def _ts(*args: int) -> int:
    return int(datetime(*args).timestamp())


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "history.db"
    with _connect(path) as conn:
        ensure_schema(conn)
        for key, author, title in (
            ("yandex:1", "Король и Шут", "Джокер"),
            ("yandex:2", "Narvent, VØJ", "Memory Reboot"),
            ("yandex:3", "Narvent", "Fainted"),
            ("yandex:4", "Old", "Давно"),
        ):
            conn.execute(
                """
                INSERT INTO track_history (track_key, title, author, source,
                    position_ms, duration_ms, listen_count, last_played_at, played_ms)
                VALUES (?, ?, ?, 'yandex', 61000, 200000, 0, 0, 0);
                """,
                (key, title, author),
            )
        log = [
            ("yandex:4", "Old", _ts(2026, 10, 1, 12)),  # раньше трёх недель
            *[
                ("yandex:1", "Король и Шут", _ts(2026, 11, 20, h))
                for h in (10, 11, 12, 13)
            ],
            ("yandex:2", "Narvent, VØJ", _ts(2026, 11, 25, 22)),
            ("yandex:3", "Narvent", _ts(2026, 11, 30, 23)),
            ("yandex:3", "Narvent", _ts(2026, 12, 1, 9)),
        ]
        conn.executemany(
            "INSERT INTO listen_log (track_key, author, played_at) VALUES (?, ?, ?);",
            log,
        )
        conn.execute(
            "INSERT INTO liked_tracks VALUES ('yandex:1', 'Джокер', 'К', 'yandex', ?);",
            (_ts(2026, 11, 20),),
        )
        conn.commit()
    return path


def test_recent_stats_cover_last_three_weeks(db) -> None:
    recent = fetch_recent_stats(today=date(2026, 12, 1), db_path=db)
    assert (recent.start, recent.end, recent.days) == (
        date(2026, 11, 11),
        date(2026, 12, 1),
        21,
    )
    assert recent.listens == 7  # октябрьское не попало
    assert [t.title for t in recent.top_tracks] == [
        "Джокер",
        "Fainted",
        "Memory Reboot",
    ]
    assert recent.top_artists[0] == ("Король и Шут", 4)
    assert ("Narvent", 3) in recent.top_artists  # «Narvent, VØJ» — тот же артист
    assert len(recent.daily) == 21 and sum(recent.daily) == 7
    assert recent.daily[(date(2026, 11, 20) - recent.start).days] == 4
    assert recent.daily[-1] == 1


def test_recent_stats_empty(tmp_path) -> None:
    path = tmp_path / "empty.db"
    recent = fetch_recent_stats(today=date(2026, 12, 1), db_path=path)
    assert recent.is_empty and recent.daily == (0,) * 21


def test_payload_has_summary_and_nothing_private(db) -> None:
    review = fetch_year_review(2026, db)
    recent = fetch_recent_stats(today=date(2026, 12, 1), db_path=db)
    payload = upl.build_payload(review, recent, app_version="0.4.5")
    assert payload["schema"] == 1 and payload["year"] == 2026
    assert payload["client"] == {"app": "quantis-desktop", "version": "0.4.5"}
    assert payload["totals"]["likes"] == 1
    assert payload["top_tracks"][0] == {
        "title": "Джокер",
        "artist": "Король и Шут",
        "source": "yandex",
        "track_id": "1",
        "listens": 4,
        "duration_ms": 200000,
    }
    assert payload["top_artists"][0]["name"] == "Король и Шут"
    assert payload["recent"]["days"] == 21 and payload["recent"]["listens"] == 7
    assert len(payload["months"]) == 12 and len(payload["hours"]) == 24
    text = json.dumps(payload, ensure_ascii=False)
    # Обещано на слайде: ни позиций в треках, ни времени каждого прослушивания.
    assert "position" not in text and "played_at" not in text
    assert str(_ts(2026, 11, 20, 10)) not in text
    assert len(text) < 64 * 1024


# ------------------------------------------------------------------ отправка


class _Account:
    def __init__(self, server: str, token: str = "abc") -> None:
        self.server_url = server
        self.token = token
        self.forgot = False

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Token {self.token}"} if self.token else {}

    def handle_unauthorized(self) -> None:
        self.forgot = True
        self.token = ""


@pytest_asyncio.fixture
async def site():
    """Сайт, который отвечает тем, что положили в state."""
    state: dict = {"status": 201, "body": {"url": "/year/2026/abc/"}, "got": []}

    async def handler(request: web.Request) -> web.Response:
        state["got"].append(
            (request.headers.get("Authorization"), await request.json())
        )
        if state["body"] is None:
            return web.Response(status=state["status"], text="nope")
        return web.json_response(state["body"], status=state["status"])

    app = web.Application()
    app.router.add_post("/api/year-review/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    tcp = web.TCPSite(runner, "127.0.0.1", 0)
    await tcp.start()
    state["server"] = f"http://127.0.0.1:{runner.addresses[0][1]}"
    yield state
    await runner.cleanup()


@pytest.mark.asyncio
async def test_upload_returns_page_on_same_site(site) -> None:
    account = _Account(site["server"])
    url = await upl.upload(account, {"schema": 1, "year": 2026})
    assert url == f"{site['server']}/year/2026/abc/"
    auth, body = site["got"][0]
    assert auth == "Token abc" and body == {"schema": 1, "year": 2026}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "error", "message"),
    [
        (404, None, upl.UploadError, "ещё готовятся"),
        (401, {"detail": "bad token"}, upl.NotLoggedInError, "войди"),
        (429, None, upl.UploadError, "Слишком часто"),
        (400, {"detail": "Год из будущего"}, upl.UploadError, "Год из будущего"),
        (500, None, upl.UploadError, "ошибкой 500"),
        (201, {"url": "https://evil.example/year/"}, upl.UploadError, "чужой"),
        (201, {}, upl.UploadError, "не вернул ссылку"),
    ],
)
async def test_upload_errors_are_readable(site, status, body, error, message) -> None:
    site["status"], site["body"] = status, body
    account = _Account(site["server"])
    with pytest.raises(error) as caught:
        await upl.upload(account, {"schema": 1})
    assert message.lower() in str(caught.value).lower()
    assert account.forgot is (status == 401)


@pytest.mark.asyncio
async def test_upload_requires_login_and_https() -> None:
    with pytest.raises(upl.NotLoggedInError):
        await upl.upload(_Account("https://quantis-player.ru", token=""), {})
    with pytest.raises(upl.UploadError, match="https"):
        await upl.upload(_Account("http://quantis-player.ru"), {})


@pytest.mark.asyncio
async def test_upload_reports_unreachable_site() -> None:
    with pytest.raises(upl.UploadError, match="недоступен"):
        await upl.upload(_Account("http://127.0.0.1:9"), {})


# ------------------------------------------------------------------ слайды


def _data(db):
    from quantis.services.track_builder import build_tracks_from_entries
    from quantis.ui.viewmodels.stats_vm import YearReviewData

    review = fetch_year_review(2026, db)
    recent = fetch_recent_stats(today=date(2026, 12, 1), db_path=db)
    tracks = build_tracks_from_entries([t.as_entry() for t in review.top_tracks])
    covers = build_tracks_from_entries(
        [a.top_track.as_entry() for a in review.top_artists[:5]]
    )
    rec = build_tracks_from_entries([t.as_entry() for t in recent.top_tracks[:5]])
    return YearReviewData(
        review, tuple(tracks), tuple(covers), recent=recent, recent_tracks=tuple(rec)
    )


def test_slides_end_with_recent_summary_full(qapp, db) -> None:
    from quantis.ui.views.year_review import YearReviewOverlay, focus_track

    data = _data(db)
    host = QWidget()
    host.resize(1000, 700)
    overlay = YearReviewOverlay(host)
    asked: list[str] = []
    overlay.full_requested.connect(lambda: asked.append("full"))
    overlay.login_requested.connect(lambda: asked.append("login"))
    overlay.open(data)
    keys = overlay.slide_keys
    assert keys[-3:] == ["recent", "summary", "full"]
    assert focus_track("recent", data) is data.recent_tracks[0]

    for index in (keys.index("recent"), keys.index("full")):
        overlay._go(index)
        for t in (0.0, 1.0, 6.0):
            overlay._slide_t = t
            overlay.grab()

    def buttons() -> list[str]:
        from PySide6.QtWidgets import QPushButton

        return [
            b.text()
            for b in overlay._actions.findChildren(QPushButton)
            if not b.property("deleted")
            and b.parent() is overlay._actions
            and b.isVisibleTo(overlay)
        ]

    overlay.set_full_state("login")
    overlay._run_action("login")
    overlay.set_full_state("idle")
    overlay._run_action("full")
    assert asked == ["login", "full"]
    assert overlay._full_state == "sending" and overlay._full_actions() == ()
    overlay.set_full_state("error", "Сайт недоступен")
    assert overlay._full_actions() == (("Попробовать снова", "full"),)
    overlay._slide_t = 6.0
    overlay.grab()
    overlay.set_full_state("done", url="https://quantis-player.ru/year/2026/x/")
    assert overlay._full_actions()[0] == ("Открыть полные итоги", "open")
    assert overlay._full_url.endswith("/x/")
    assert buttons()  # кнопки на месте
    overlay.close_review()


def test_recent_slide_skipped_without_data(qapp, db) -> None:
    from dataclasses import replace

    from quantis.ui.views.year_review import build_slides

    data = replace(_data(db), recent=None, recent_tracks=())
    keys = [s.key for s in build_slides(data)]
    assert "recent" not in keys and keys[-1] == "full"

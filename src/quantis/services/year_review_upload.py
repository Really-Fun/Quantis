"""Полные итоги года: сводка уходит на quantis-player.ru, сайт отдаёт ссылку.

Отправляется только сводка: топ-50 треков и артистов, прослушивания по
месяцам, дням недели и часам, статистика последних трёх недель. Истории по
минутам, позиций в треках и списка лайков (только их число) здесь нет.
Контракт API — в ``docs/year-review-api.md``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse

import aiohttp

from quantis.database.year_review import RecentStats, YearReview, YearTrack

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
ENDPOINT = "/api/year-review/"
_TIMEOUT = aiohttp.ClientTimeout(total=30, sock_connect=10)
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class UploadError(Exception):
    """Текст можно показать пользователю как есть."""


class NotLoggedInError(UploadError):
    pass


class UploadAccount(Protocol):
    @property
    def server_url(self) -> str: ...

    def auth_headers(self) -> dict[str, str]: ...

    def handle_unauthorized(self) -> None: ...


# ------------------------------------------------------------------ сводка


def _track(t: YearTrack) -> dict[str, Any]:
    source, _, track_id = t.track_key.partition(":")
    return {
        "title": t.title,
        "artist": t.author,
        "source": t.source or source,
        "track_id": track_id or t.track_key,
        "listens": t.listens,
        "duration_ms": t.duration_ms,
    }


def build_payload(
    review: YearReview,
    recent: RecentStats | None,
    *,
    app_version: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Сводка для сайта. Ничего сверх того, что видно в итогах."""
    payload: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "year": review.year,
        "generated_at": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
        "client": {"app": "quantis-desktop", "version": app_version},
        "exact": review.exact,
        "totals": {
            "listens": review.listens,
            "minutes": review.minutes,
            "unique_tracks": review.unique_tracks,
            "unique_artists": review.unique_artists,
            "active_days": review.active_days,
            "longest_streak": review.longest_streak,
            "likes": review.likes,
        },
        "months": list(review.months),
        "hours": list(review.hours),
        "weekdays": list(review.weekdays),
        "busiest_day": (
            {
                "date": review.busiest_day.isoformat(),
                "listens": review.busiest_day_listens,
            }
            if review.busiest_day is not None
            else None
        ),
        "top_tracks": [_track(t) for t in review.top_tracks],
        "top_artists": [
            {
                "name": a.name,
                "listens": a.listens,
                "minutes": a.played_ms // 60_000,
                "tracks": a.tracks,
                "top_track": _track(a.top_track),
            }
            for a in review.top_artists
        ],
        "recent": None,
    }
    if recent is not None and not recent.is_empty:
        payload["recent"] = {
            "days": recent.days,
            "from": recent.start.isoformat(),
            "to": recent.end.isoformat(),
            "listens": recent.listens,
            "daily": list(recent.daily),
            "top_tracks": [_track(t) for t in recent.top_tracks],
            "top_artists": [
                {"name": name, "listens": n} for name, n in recent.top_artists
            ],
        }
    return payload


# ------------------------------------------------------------------ отправка


def _origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlparse(url)
    port = parsed.port or {"https": 443, "http": 80}.get(parsed.scheme)
    return parsed.scheme, (parsed.hostname or "").lower(), port


def _require_safe(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS:
        return  # локальный сайт разработчика
    raise UploadError("Итоги отправляются только по https")


async def upload(account: UploadAccount, payload: dict[str, Any]) -> str:
    """Отправляет сводку, возвращает адрес страницы полных итогов."""
    headers = account.auth_headers()
    if not headers:
        raise NotLoggedInError("Войди в аккаунт Quantis, чтобы получить полные итоги")
    server = account.server_url
    url = f"{server}{ENDPOINT}"
    _require_safe(url)
    try:
        async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
            async with session.post(url, json=payload, headers=headers) as response:
                status = response.status
                body: Any = None
                if response.content_type == "application/json":
                    body = await response.json()
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.info("Итоги: сайт недоступен: %s", exc)
        raise UploadError(f"Сайт недоступен: {server}") from exc

    if status == 401:
        account.handle_unauthorized()
        raise NotLoggedInError("Сессия истекла — войди в аккаунт Quantis заново")
    if status in (404, 405):
        raise UploadError("Полные итоги на сайте ещё готовятся — загляни чуть позже")
    if status == 413:
        raise UploadError("Сайт не принял сводку: слишком большая")
    if status == 429:
        raise UploadError("Слишком часто — попробуй через пару минут")
    if status >= 400:
        detail = body.get("detail") if isinstance(body, dict) else None
        raise UploadError(detail or f"Сайт ответил ошибкой {status}")

    link = body.get("url") if isinstance(body, dict) else None
    if not isinstance(link, str) or not link:
        raise UploadError("Сайт не вернул ссылку на итоги")
    link = urljoin(f"{server}/", link)
    # Открываем в браузере только страницы своего сайта.
    if _origin(link) != _origin(server):
        raise UploadError("Сайт вернул ссылку на чужой адрес")
    _require_safe(link)
    return link

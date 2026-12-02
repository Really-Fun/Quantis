"""Таблица «Моей волны»: сочетания настроения, занятия, характера, языка и жанра.

Сиды — из настольного Quantis (services/async_wave.py), где они проверены на
API; новых здесь нет (tests/test_mobile_wave_mixer.py сверяет). Примет ли Яндекс
конкретное сочетание, заранее неизвестно: отклонил или вернул пусто — сочетание
по шагам упрощается, а название волны показывает то, что играет на деле.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass

RECENT_LIMIT = 6


@dataclass(frozen=True)
class Option:
    seed: str
    name: str
    color: str


GROUPS: dict[str, tuple[Option, ...]] = {
    "mood": (
        Option("mood:calm", "Спокойно", "#2EC4B6"),
        Option("mood:energetic", "Энергия", "#FF8A00"),
        Option("mood:happy", "Радость", "#FFC93C"),
        Option("mood:sad", "Грусть", "#3D5AFE"),
        Option("mood:dream", "Мечты", "#B388FF"),
        Option("mood:beautiful", "Красота", "#F48FB1"),
        Option("mood:sentimental", "Нежность", "#E91E63"),
        Option("mood:autumn", "Осень", "#D35400"),
    ),
    "activity": (
        Option("activity:work-background", "Работа", "#42A5F5"),
        Option("activity:run", "Бег", "#76FF03"),
        Option("activity:workout", "Спорт", "#FF3D00"),
        Option("activity:road-trip", "Дорога", "#FF7043"),
        Option("activity:party", "Вечеринка", "#D500F9"),
        Option("activity:romantic-date", "Свидание", "#C2185B"),
        Option("activity:fall-asleep", "Сон", "#3949AB"),
    ),
    "character": (Option("diversity:favorite", "Любимое", "#FF4081"),),
    "language": (
        Option("local-language:russian", "На русском", "#5C6BC0"),
        Option("local-language:english", "На английском", "#26A69A"),
    ),
    "genre": (
        Option("genre:allrock", "Рок", "#E53935"),
        Option("genre:pop", "Поп", "#FF4FA3"),
        Option("genre:rap", "Рэп и хип-хоп", "#C9A227"),
        Option("genre:electronics", "Электроника", "#00B8D4"),
        Option("genre:dance", "Танцевальная", "#E040FB"),
        Option("genre:indie", "Инди", "#9CCC65"),
        Option("genre:rnb", "R&B и соул", "#8E24AA"),
        Option("genre:jazz", "Джаз", "#FFB300"),
        Option("genre:metal", "Метал", "#B71C1C"),
        Option("genre:punk", "Панк", "#FF1744"),
        Option("genre:folk", "Фолк", "#8D6E63"),
        Option("genre:soundtrack", "Саундтреки", "#5C6BC0"),
        Option("genre:classicalmusic", "Классика", "#D4AF37"),
        Option("genre:bard", "Авторская песня", "#A1887F"),
        Option("genre:estrada", "Эстрада", "#F06292"),
        Option("genre:soviet", "Советское", "#D32F2F"),
    ),
}
_BY_SEED = {o.seed: (group, o) for group, options in GROUPS.items() for o in options}
# Что убирать, если Яндекс не принял сочетание: сначала уточнения.
_DROP_ORDER = ("genre", "language", "character", "activity")


def parse(text: str) -> tuple[str, ...]:
    """Сиды по порядку групп, из каждой не больше одного; чужие отброшены."""
    chosen: dict[str, str] = {}
    for seed in (text or "").split(","):
        found = _BY_SEED.get(seed.strip())
        if found is not None:
            chosen[found[0]] = seed.strip()
    return tuple(chosen[group] for group in GROUPS if group in chosen)


def title(seeds: tuple[str, ...]) -> str:
    """«Грусть + Дорога · Рок»; без выбора — «Моя волна»."""
    names = {_BY_SEED[s][0]: _BY_SEED[s][1].name for s in seeds if s in _BY_SEED}
    main = " + ".join(names[g] for g in ("mood", "activity") if g in names)
    extra = [names[g] for g in ("character", "language", "genre") if g in names]
    return " · ".join(part for part in (main, *extra) if part) or wave.MY_WAVE.name


def simpler(seeds: tuple[str, ...]):
    """Само сочетание и всё более простые его варианты."""
    current = list(seeds)
    yield tuple(current)
    for group in _DROP_ORDER:
        kept = [s for s in current if _BY_SEED[s][0] != group]
        if kept and len(kept) < len(current):
            current = kept
            yield tuple(current)


def _rejected(exc: Exception) -> bool:
    """Яндекс не принял сочетание (а не пропала сеть и не слетел вход).

    BadRequestError и NotFoundError — наследники NetworkError: проверяем их,
    а не базовый класс."""
    from yandex_music.exceptions import BadRequestError, NotFoundError

    return isinstance(exc, (wave.EmptyWaveError, BadRequestError, NotFoundError))


def start(session, seeds: tuple[str, ...]):
    """(треки, сиды, которые играют на деле)."""
    if not seeds:
        return session.start(wave.MY_WAVE.seeds), ()
    error: Exception | None = None
    for attempt in simpler(seeds):
        try:
            return session.start(attempt), attempt
        except Exception as exc:
            if not _rejected(exc):
                raise
            error = exc
    raise RuntimeError("Яндекс не собрал такую волну — выбери другое сочетание") from error


def remember(recent: list[str], seeds: tuple[str, ...]) -> list[str]:
    """Недавние сочетания: новое первым, без повторов."""
    key = ",".join(seeds)
    if not key:
        return list(recent)
    return [key, *(r for r in recent if r != key)][:RECENT_LIMIT]


def catalog() -> dict[str, list[dict]]:
    return {
        group: [{"seed": o.seed, "name": o.name, "color": o.color} for o in options]
        for group, options in GROUPS.items()
    }

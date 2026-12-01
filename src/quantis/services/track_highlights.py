"""«Главный момент» трека — откуда начинать фрагмент в итогах года.

Порядок: кэш → YouTube «самые пересматриваемые» (heatmap) → самая громкая
плотная часть трека (обычно припев) → треть длительности. Найденное
запоминается в ``highlights.json``, повторное открытие итогов — мгновенное.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from quantis.utils import app_paths

logger = logging.getLogger(__name__)

# Начало и конец не считаем: вступление пересматривают всегда, финал — тихий.
_SKIP_HEAD = 0.12
_SKIP_TAIL = 0.15
# Начинаем чуть раньше пика — чтобы припев «влетал», а не обрывался.
_LEAD_IN_MS = 2_000
# После старта должно оставаться хотя бы столько музыки.
_MIN_TAIL_MS = 25_000
ENERGY_STEP_S = 0.5
_ENERGY_WINDOW_S = 12.0
_ONSET_BACK_S = 8.0
_ONSET_RATIO = 0.85
_CACHE_MAX = 600

_lock = threading.Lock()
_cache: dict[str, int] | None = None


def _clamp(start_ms: float, duration_ms: int) -> int:
    start = max(0.0, start_ms - _LEAD_IN_MS)
    if duration_ms > 0:
        start = min(start, max(0.0, duration_ms - _MIN_TAIL_MS))
    return int(start)


def fallback_start_ms(duration_ms: int) -> int:
    """Без данных: около трети трека — там обычно уже первый припев."""
    if duration_ms <= 0:
        return 45_000
    if duration_ms < 60_000:
        return 0
    return _clamp(duration_ms * 0.33 + _LEAD_IN_MS, duration_ms)


def from_heatmap(
    heatmap: Sequence[dict[str, Any]] | None, duration_ms: int
) -> int | None:
    """Пик графика «самые пересматриваемые» YouTube вне вступления и финала."""
    points = [
        (float(p.get("start_time", 0.0)), float(p.get("value", 0.0)))
        for p in heatmap or ()
        if isinstance(p, dict)
    ]
    if len(points) < 10:
        return None
    total_s = (
        duration_ms / 1000 if duration_ms > 0 else max(t for t, _v in points) * 1.01
    )
    lo, hi = total_s * _SKIP_HEAD, total_s * (1 - _SKIP_TAIL)
    # Сглаживаем соседями: одиночный всплеск — не припев.
    best: tuple[float, float] | None = None
    for i, (start, _value) in enumerate(points):
        if not lo <= start <= hi:
            continue
        near = [v for _t, v in points[max(0, i - 1) : i + 2]]
        score = sum(near) / len(near)
        if best is None or score > best[1]:
            best = (start, score)
    if best is None or best[1] <= 0:
        return None
    return _clamp(best[0] * 1000, int(total_s * 1000))


def from_energy(levels: Sequence[float], step_s: float = ENERGY_STEP_S) -> int | None:
    """Начало самого громкого окна ~12 с (средняя амплитуда) вне краёв трека."""
    n = len(levels)
    window = max(1, int(_ENERGY_WINDOW_S / step_s))
    if n < window * 3:
        return None
    prefix = [0.0]
    for value in levels:
        prefix.append(prefix[-1] + float(value))
    lo = int(n * _SKIP_HEAD)
    hi = int(n * (1 - _SKIP_TAIL)) - window
    if hi <= lo:
        return None
    best = max(range(lo, hi + 1), key=lambda i: prefix[i + window] - prefix[i])
    loud = (prefix[best + window] - prefix[best]) / window
    if loud <= 0:
        return None  # тишина
    # Окно часто ловит середину припева — отступаем к началу громкой части,
    # пока соседние ~2 с почти так же громки.
    block = max(1, int(2.0 / step_s))
    back = int(_ONSET_BACK_S / step_s)
    while best - 1 >= lo and back > 0:
        start = best - 1
        near = (prefix[start + block] - prefix[start]) / block
        if near < loud * _ONSET_RATIO:
            break
        best, back = start, back - 1
    return _clamp(best * step_s * 1000, int(n * step_s * 1000))


# ------------------------------------------------------------------ кэш


def _cache_path() -> Path:
    return app_paths.cache_dir() / "highlights.json"


def _load() -> dict[str, int]:
    global _cache
    if _cache is None:
        try:
            raw = json.loads(_cache_path().read_text(encoding="utf-8"))
            _cache = (
                {str(k): int(v) for k, v in raw.items()}
                if isinstance(raw, dict)
                else {}
            )
        except (OSError, ValueError, TypeError):
            _cache = {}
    return _cache


def cached_start_ms(track_key: str) -> int | None:
    with _lock:
        return _load().get(track_key)


def remember_start_ms(track_key: str, start_ms: int) -> None:
    with _lock:
        cache = _load()
        cache.pop(track_key, None)
        cache[track_key] = int(start_ms)
        while len(cache) > _CACHE_MAX:
            cache.pop(next(iter(cache)))
        try:
            path = _cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cache), encoding="utf-8")
        except OSError:
            logger.debug("Не удалось сохранить highlights.json", exc_info=True)


def reset_cache_for_tests() -> None:
    global _cache
    with _lock:
        _cache = None

"""Рекомендации YouTube без входа: радио по треку и подборка на главную.

Источник — микс YouTube Music (list=RDAMVM<id>) через yt-dlp. Ходит через тот
же прокси, что и весь YouTube, и молчит, пока действует пауза после 429.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict
from pathlib import Path

import net_proxy
import sources
from sources import YOUTUBE, Result

MIX_LIMIT = 25
MAX_SECONDS = 15 * 60  # длиннее — миксы, концерты и фильмы
QUEUE_LIMIT = 500
RECS_LIMIT = 40
CACHE_S = 6 * 3600
_cache_lock = threading.Lock()


def song_key(result: Result) -> frozenset[str]:
    """Одна песня в разных роликах: «A - Песня (Official)» и «Песня - A»."""
    text = re.sub(r"[(\[][^)\]]*[)\]]", " ", f"{result.title} {result.artist}".casefold())
    words = set(re.findall(r"\w+", text)) - {"official", "video", "audio", "lyrics", "topic", "hd", "4k"}
    return frozenset(words) or frozenset({result.track_id})


def fetch_mix(video_id: str) -> list[Result]:
    """Микс по ролику; сам ролик и всё без длины или длиннее MAX_SECONDS — вон."""
    import yt_dlp

    generation = sources.youtube_limit.check()
    proxy = sources.youtube_proxy()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": MIX_LIMIT,
        **net_proxy.options(proxy),
    }
    attempt = opts["logger"]
    url = f"https://music.youtube.com/watch?v={video_id}&list=RDAMVM{video_id}"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except Exception as exc:
        attempt.error(exc)
        if attempt.limited:
            sources.youtube_limit.block(generation)
            sources.youtube_limit.check()
        if proxy:
            raise RuntimeError("Рекомендации YouTube через прокси не загрузились") from None
        raise
    results = []
    for entry in info.get("entries") or []:
        track_id = str(entry.get("id") or "")
        duration = int(entry.get("duration") or 0)
        if not track_id or track_id == video_id or not 0 < duration <= MAX_SECONDS:
            continue
        results.append(
            Result(
                source=YOUTUBE,
                track_id=track_id,
                title=entry.get("title") or track_id,
                artist=entry.get("channel") or entry.get("uploader") or "",
                duration=duration,
                cover=f"https://i.ytimg.com/vi/{track_id}/hqdefault.jpg",
            )
        )
    return results


class YoutubeRadio:
    """Бесконечная очередь по треку. Интерфейс — как у wave.WaveSession."""

    def __init__(self, seed: Result) -> None:
        self._seed = seed
        self.exhausted = False

    def start(self) -> list[Result]:
        tracks = self._fresh(fetch_mix(self._seed.track_id), [self._seed])
        if not tracks:
            raise RuntimeError("YouTube не нашёл похожих треков")
        return [self._seed, *tracks]

    def more(self, played: list[Result]) -> list[Result]:
        if self.exhausted or len(played) >= QUEUE_LIMIT:
            return []
        seeds = [r for r in played if r.source == YOUTUBE]
        # Последний трек, а если от него нового нет — из середины очереди.
        for seed in dict.fromkeys((seeds[-1], seeds[len(seeds) // 2]) if seeds else ()):
            tracks = self._fresh(fetch_mix(seed.track_id), played)
            if tracks:
                return tracks[: QUEUE_LIMIT - len(played)]
        self.exhausted = True
        return []

    @staticmethod
    def _fresh(found: list[Result], known: list[Result]) -> list[Result]:
        ids = {r.track_id for r in known if r.source == YOUTUBE}
        songs = {song_key(r) for r in known}
        fresh = []
        for result in found:
            key = song_key(result)
            if result.track_id in ids or key in songs:
                continue
            ids.add(result.track_id)
            songs.add(key)
            fresh.append(result)
        return fresh

    def started(self, _result: Result) -> None:
        """YouTube без входа отзывов не принимает."""

    def finished(self, _result: Result, _played_s: float, _total_s: float) -> None:
        """См. started."""


def pick_seeds(recent: list[Result], top: list[Result], liked: list[Result]) -> list[Result]:
    """До трёх роликов: последний, самый частый и любимый, дальше — из истории."""
    lists = [[r for r in items if r.source == YOUTUBE] for items in (recent, top, liked)]
    order = [items[0] for items in lists if items] + lists[0] + lists[1] + lists[2]
    seeds: dict[str, Result] = {}
    for result in order:
        seeds.setdefault(result.track_id, result)
    return list(seeds.values())[:3]


def mix(lists: list[list[Result]], heard: list[Result], hidden: set[str]) -> list[Result]:
    """Миксы вперемежку, без слышанного и скрытого, не больше двух подряд с канала."""
    ids = {r.track_id for r in heard} | hidden
    songs = {song_key(r) for r in heard}
    pool = []
    for i in range(max(map(len, lists), default=0)):
        for items in lists:
            if i >= len(items):
                continue
            key = song_key(items[i])
            if items[i].track_id not in ids and key not in songs:
                ids.add(items[i].track_id)
                songs.add(key)
                pool.append(items[i])
    out: list[Result] = []
    while pool and len(out) < RECS_LIMIT:
        tail = {r.artist for r in out[-2:]}
        blocked = tail.pop() if len(out) >= 2 and len(tail) == 1 else None
        index = next((i for i, r in enumerate(pool) if not blocked or r.artist != blocked), None)
        if index is None:
            break
        out.append(pool.pop(index))
    return out


def build(seeds: list[Result], heard: list[Result], hidden: set[str]) -> list[Result]:
    """Подборка; не загрузился один микс — из остальных, ни одного — ошибка."""
    lists, error = [], None
    for seed in seeds:
        try:
            lists.append(fetch_mix(seed.track_id))
        except Exception as exc:
            error = exc
    if error is not None and not lists:
        raise error
    return mix(lists, [*heard, *seeds], hidden)


def load_cache(path: Path) -> tuple[list[Result], float]:
    """(подборка, возраст в секундах); нет или битая — ([], inf)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = [Result(**item) for item in data["items"]]
        age = time.time() - float(data["at"])
    except (OSError, ValueError, TypeError, KeyError):
        return [], float("inf")
    return items, age if age >= 0 else float("inf")


def save_cache(path: Path, items: list[Result]) -> None:
    data = {"at": time.time(), "items": [asdict(r) for r in items]}
    with _cache_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

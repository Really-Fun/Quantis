"""Скачанные треки: файлы в папке приложения и их каталог.

Файлы лежат в <AppDataLocation>/offline (на Android — внутренняя память
приложения, система её не чистит, в отличие от кэша), каталог — index.json
там же. Каталог меняется только из потока интерфейса; download() — блокирующая,
её зовут из пула потоков: качает во временный файл и переименовывает.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from dataclasses import asdict
from pathlib import Path

import art
import lyrics
import sources
from PySide6.QtCore import QStandardPaths
from sources import SOUNDCLOUD, YANDEX, Result

log = logging.getLogger(__name__)
_TIMEOUT = 30
_CHUNK = 256 * 1024
# Кодек Яндекса → расширение файла (MediaPlayer Android смотрит на содержимое,
# но расширение помогает при определении типа).
_EXT = {"mp3": "mp3", "aac": "m4a", "he-aac": "m4a", "mp4": "m4a", "flac": "flac"}


def _key(result: Result) -> str:
    return f"{result.source}:{result.track_id}"


def _safe(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)


def _youtube_interrupted(exc: Exception) -> bool:
    text = str(exc).casefold()
    if "requested format is not available" in text:
        return False
    return isinstance(exc, (EOFError, TimeoutError, ConnectionResetError, ConnectionAbortedError)) or any(
        marker in text for marker in (
            "eof", "timed out", "timeout", "connection reset", "connection aborted",
            "remote end closed", "incompleteread",
        )
    )


def _download_file(opts: dict, url: str) -> Path:
    import yt_dlp

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return Path(ydl.prepare_filename(info))


class OfflineStore:
    def __init__(self, root: Path | None = None) -> None:
        if root is None:
            base = QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppDataLocation
            )
            root = Path(base or Path.home() / ".quantis-mobile") / "offline"
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._index_path = self.root / "index.json"
        self._entries: dict[str, dict] = self._load()

    # --- каталог ----------------------------------------------------------

    def _load(self) -> dict[str, dict]:
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        entries = {}
        for item in raw if isinstance(raw, list) else []:
            try:
                result = Result(**item["track"])
            except (KeyError, TypeError):
                continue
            if (self.root / str(item.get("file", ""))).is_file():
                entries[_key(result)] = item
        return entries

    def _save(self) -> None:
        tmp = self._index_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(list(self._entries.values()), ensure_ascii=False), encoding="utf-8"
        )
        os.replace(tmp, self._index_path)

    def tracks(self) -> list[Result]:
        """Скачанное вручную (закреплённое), новое — первым."""
        return [
            Result(**e["track"])
            for e in reversed(list(self._entries.values()))
            if e.get("pinned", True)
        ]

    def has(self, result: Result) -> bool:
        return _key(result) in self._entries

    def is_pinned(self, result: Result) -> bool:
        entry = self._entries.get(_key(result))
        return bool(entry and entry.get("pinned", True))

    def path(self, result: Result) -> Path | None:
        entry = self._entries.get(_key(result))
        if entry is None:
            return None
        path = self.root / entry["file"]
        return path if path.is_file() else None

    def total_bytes(self) -> int:
        return sum(
            int(e.get("size", 0))
            for e in self._entries.values()
            if e.get("pinned", True)
        )

    def cache_bytes(self) -> int:
        """Объём умного автокэша (незакреплённых файлов)."""
        return sum(
            int(e.get("size", 0))
            for e in self._entries.values()
            if not e.get("pinned", True)
        )

    def add(self, result: Result, file_name: str, *, pinned: bool = True) -> None:
        key = _key(result)
        existing = self._entries.pop(key, None)  # в конец: новое — первым в tracks()
        keep_pinned = pinned or bool(existing and existing.get("pinned", True))
        size = (self.root / file_name).stat().st_size
        self._entries[key] = {
            "track": asdict(result),
            "file": file_name,
            "size": size,
            "pinned": keep_pinned,
            "touched": time.time(),
        }
        self._save()

    def touch(self, result: Result) -> None:
        """Отметить трек как недавно воспроизведённый (для LRU-вытеснения кэша)."""
        entry = self._entries.get(_key(result))
        if entry is not None and not entry.get("pinned", True):
            entry["touched"] = time.time()
            self._save()

    def evict_cache(self, max_bytes: int) -> int:
        """Удалить самые старые автокэшированные треки, чтобы уложиться в max_bytes."""
        limit = max(0, int(max_bytes))
        cached = [
            (key, entry)
            for key, entry in self._entries.items()
            if not entry.get("pinned", True)
        ]
        total = sum(int(e.get("size", 0)) for _, e in cached)
        if total <= limit:
            return 0
        cached.sort(key=lambda item: float(item[1].get("touched", 0.0)))
        removed = 0
        for key, entry in cached:
            if total <= limit:
                break
            self._entries.pop(key, None)
            (self.root / entry["file"]).unlink(missing_ok=True)
            total -= int(entry.get("size", 0))
            removed += 1
        if removed:
            self._save()
        return removed

    def clear_cache(self) -> int:
        """Очистить весь умный автокэш, не трогая скачанное вручную."""
        return self.evict_cache(0)

    def remove(self, result: Result) -> None:
        entry = self._entries.pop(_key(result), None)
        if entry is None:
            return
        (self.root / entry["file"]).unlink(missing_ok=True)
        self._save()

    # --- скачивание (из пула потоков) -------------------------------------

    def download(self, result: Result, token: str) -> str:
        """Скачать трек; вернуть имя файла в root. Обложку — в кэш заодно."""
        base = f"{result.source}_{_safe(result.track_id)}"
        if result.source == YANDEX:
            name = self._download_yandex(result, token, base)
        elif result.source == SOUNDCLOUD:
            opts = sources.soundcloud_download_options(str(self.root / f"{base}.%(ext)s"))
            try:  # две попытки: TLS к SoundCloud иногда рвётся
                name = self._download_ytdlp([opts, opts], sources.soundcloud_url(result.track_id))
            except RuntimeError as exc:
                sources.raise_soundcloud_error(exc)
        else:
            name = self._download_youtube(result, base)
        art.load_cover(result.cover)  # чтобы обложка и текст были и без сети
        try:
            lyrics.fetch(result, token)
        except Exception as exc:
            log.info("Текст для %s не загружен: %s", result.title, exc)
        return name

    def _download_yandex(self, result: Result, token: str, base: str) -> str:
        url, codec = sources.yandex_link(token, result.track_id)
        name = f"{base}.{_EXT.get(codec, 'mp3')}"
        tmp = self.root / (name + ".part")
        request = urllib.request.Request(url, headers={"User-Agent": "Quantis"})
        try:
            with (
                urllib.request.urlopen(
                    request, timeout=_TIMEOUT, context=art._ssl_context()
                ) as response,
                open(tmp, "wb") as out,
            ):
                while chunk := response.read(_CHUNK):
                    out.write(chunk)
            os.replace(tmp, self.root / name)
        finally:
            tmp.unlink(missing_ok=True)
        return name

    def _download_youtube(self, result: Result, base: str) -> str:
        attempts = sources.youtube_download_options(str(self.root / f"{base}.%(ext)s"))
        url = f"https://www.youtube.com/watch?v={result.track_id}"
        errors = []
        for opts in attempts:
            for attempt in range(2):
                try:
                    path = _download_file(opts, url)
                except Exception as exc:
                    reason = " ".join(str(exc).removeprefix("ERROR: ").split())
                    if opts.get("proxy"):
                        reason = "Не удалось скачать через прокси"
                    errors.append(reason[:200] or type(exc).__name__)
                    if attempt or not _youtube_interrupted(exc):
                        break
                    # Тот же клиент и путь позволят yt-dlp докачать .part.
                    time.sleep(2)
                    continue
                if path.is_file():
                    return path.name
                errors.append("yt-dlp не создал файл")
                break
        raise RuntimeError("Файл не скачался: " + "; ".join(errors))

    def _download_ytdlp(self, attempts: list[dict], url: str) -> str:
        error: Exception | None = None
        for opts in attempts:
            try:
                path = _download_file(opts, url)
            except Exception as exc:
                error = exc
                continue
            if path.is_file():
                return path.name
        raise RuntimeError(f"Файл не скачался: {error}")

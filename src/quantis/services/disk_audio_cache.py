"""Умный дисковый LRU-кэш прослушанных треков с лимитом места."""

from __future__ import annotations

import logging
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from quantis.utils import app_paths

logger = logging.getLogger(__name__)

DEFAULT_CACHE_LIMIT_MB = 500
CACHE_LIMIT_CHOICES_MB: tuple[int, ...] = (250, 500, 1024, 2048, 5120)

_MIME_EXTENSIONS: dict[str, str] = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "audio/aac": ".m4a",
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/opus": ".ogg",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
}


def _safe_token(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in value)


def _ext_for_mime(content_type: str) -> str:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    return _MIME_EXTENSIONS.get(mime, ".audio")


def format_cache_size(num_bytes: int) -> str:
    """Форматирует размер кэша для UI («128 МБ», «1.4 ГБ»)."""
    size = max(0, int(num_bytes))
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} КБ" if size >= 1024 else f"{size} Б"
    mb = size / (1024 * 1024)
    if mb < 1024:
        return f"{mb:.1f} МБ" if mb < 100 else f"{mb:.0f} МБ"
    return f"{mb / 1024:.2f} ГБ"


class DiskAudioCache:
    """LRU-кэш полных аудиофайлов прослушанных треков.

    Файлы хранятся в ``cache_dir()/audio_cache`` отдельно от пользовательских
    скачанных треков. При каждом обращении обновляется mtime (LRU), а при
    сохранении или смене лимита самые старые файлы удаляются автоматически.
    """

    _instance: DiskAudioCache | None = None
    _instance_lock = threading.Lock()

    def __init__(
        self,
        root: Path | None = None,
        *,
        enabled_getter: Callable[[], bool] | None = None,
        limit_mb_getter: Callable[[], int] | None = None,
    ) -> None:
        self._root_override = root
        self._enabled_getter = enabled_getter
        self._limit_mb_getter = limit_mb_getter
        self._lock = threading.RLock()

    @classmethod
    def instance(cls) -> DiskAudioCache:
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @property
    def root(self) -> Path:
        if self._root_override is not None:
            return self._root_override
        return app_paths.cache_dir() / "audio_cache"

    @property
    def enabled(self) -> bool:
        if self._enabled_getter is not None:
            return bool(self._enabled_getter())
        try:
            from quantis.ui.preferences import UiPreferences

            return UiPreferences().audio_cache_enabled
        except Exception:
            return True

    @property
    def limit_bytes(self) -> int:
        if self._limit_mb_getter is not None:
            mb = int(self._limit_mb_getter())
        else:
            try:
                from quantis.ui.preferences import UiPreferences

                mb = UiPreferences().audio_cache_limit_mb
            except Exception:
                mb = DEFAULT_CACHE_LIMIT_MB
        return max(0, mb) * 1024 * 1024

    @staticmethod
    def _prefix(source: str, track_id: str) -> str:
        return f"{_safe_token(str(source).lower())}__{_safe_token(str(track_id))}"

    def _iter_entries(self) -> list[tuple[Path, float, int]]:
        folder = self.root
        if not folder.is_dir():
            return []
        entries: list[tuple[Path, float, int]] = []
        for path in folder.iterdir():
            if not path.is_file() or path.name.endswith(".tmp"):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            entries.append((path, st.st_mtime, st.st_size))
        return entries

    def get(self, source: str, track_id: str) -> Path | None:
        """Возвращает путь к кэшированному треку и обновляет его LRU-время."""
        if not self.enabled or self.limit_bytes <= 0:
            return None
        folder = self.root
        if not folder.is_dir():
            return None
        prefix = self._prefix(source, track_id) + "."
        with self._lock:
            for path in folder.iterdir():
                if not path.is_file() or not path.name.startswith(prefix):
                    continue
                if path.name.endswith(".tmp"):
                    continue
                try:
                    if path.stat().st_size <= 0:
                        continue
                    os.utime(path, None)
                    return path
                except OSError:
                    continue
        return None

    def put_file(
        self,
        source: str,
        track_id: str,
        src_path: Path,
        *,
        content_type: str = "",
    ) -> Path | None:
        """Сохраняет завершённый файл трека в LRU-кэш и обрезает старые записи."""
        if not self.enabled:
            return None
        limit = self.limit_bytes
        if limit <= 0 or not src_path.is_file():
            return None
        try:
            file_size = src_path.stat().st_size
        except OSError:
            return None
        if file_size <= 0 or file_size > limit:
            return None

        folder = self.root
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.debug("Не удалось создать каталог кэша %s", folder, exc_info=True)
            return None

        prefix = self._prefix(source, track_id)
        ext = _ext_for_mime(content_type)
        target = folder / f"{prefix}{ext}"
        tmp = folder / f"{prefix}.{os.getpid()}.{threading.get_ident()}.tmp"

        with self._lock:
            try:
                shutil.copy2(src_path, tmp)
                # Убираем старую копию того же трека, если расширение изменилось.
                for existing in folder.iterdir():
                    if (
                        existing.is_file()
                        and existing != target
                        and existing != tmp
                        and existing.name.startswith(prefix + ".")
                        and not existing.name.endswith(".tmp")
                    ):
                        existing.unlink(missing_ok=True)
                os.replace(tmp, target)
                os.utime(target, None)
            except OSError:
                logger.debug("Не удалось сохранить трек в кэш %s", target, exc_info=True)
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                return None
            self.prune(limit)
            return target

    def prune(self, limit_bytes: int | None = None) -> int:
        """Удаляет самые давно использованные файлы, пока размер не уложится в лимит."""
        limit = self.limit_bytes if limit_bytes is None else max(0, int(limit_bytes))
        removed = 0
        with self._lock:
            entries = self._iter_entries()
            total = sum(size for _, _, size in entries)
            if total <= limit:
                return 0
            entries.sort(key=lambda item: item[1])  # самые старые (меньший mtime) первыми
            for path, _mtime, size in entries:
                if total <= limit:
                    break
                try:
                    path.unlink(missing_ok=True)
                    total -= size
                    removed += 1
                except OSError:
                    logger.debug("Не удалось удалить из кэша %s", path, exc_info=True)
        return removed

    def stats(self) -> tuple[int, int]:
        """Возвращает ``(total_bytes, file_count)``."""
        with self._lock:
            entries = self._iter_entries()
            return sum(size for _, _, size in entries), len(entries)

    def clear(self) -> int:
        """Полностью очищает кэш прослушивания."""
        removed = 0
        with self._lock:
            folder = self.root
            if not folder.is_dir():
                return 0
            for path in list(folder.iterdir()):
                if not path.is_file():
                    continue
                try:
                    path.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    logger.debug("Не удалось удалить %s", path, exc_info=True)
        return removed

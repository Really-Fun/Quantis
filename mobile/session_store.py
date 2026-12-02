"""Локальный снимок очереди. Ссылку на поток приложение получает заново."""

import json
import logging
import tempfile
import time
from pathlib import Path

from sources import Result

log = logging.getLogger(__name__)
TRACK_FIELDS = ("source", "track_id", "title", "artist", "duration", "cover")


def metadata(track):
    data = {key: getattr(track, key) for key in TRACK_FIELDS}
    data["cover"] = safe_cover(data["cover"])
    return data


def safe_cover(url):
    """Адрес обложки без параметров: в них могла бы оказаться подпись."""
    plain = isinstance(url, str) and url.startswith("https://") and "?" not in url
    return url if plain else ""


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        self.last_write = float("-inf")

    def save(self, queue, index, position, shuffle, repeat, *, force=True):
        now = time.monotonic()
        if not force and now - self.last_write < 10:
            return
        start = max(0, min(index - 250, len(queue) - 500))
        data = dict(
            queue=[metadata(t) for t in queue[start : start + 500]],
            index=index - start,
            position=position,
            shuffle=shuffle,
            repeat=repeat,
        )
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as file:
                tmp = Path(file.name)
                json.dump(data, file, ensure_ascii=False)
            tmp.replace(self.path)
            self.last_write = now
        except OSError:
            log.exception("Не удалось сохранить очередь")
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            rows = data["queue"]
            index, pos = data["index"], data["position"]
            shuffle, repeat = data["shuffle"], data["repeat"]
            if not (
                isinstance(rows, list)
                and 0 < len(rows) <= 500
                and type(index) is int
                and 0 <= index < len(rows)
                and type(pos) is int
                and 0 <= pos <= 2147483647
                and type(shuffle) is bool
                and type(repeat) is int
                and repeat in (0, 1, 2)
            ):
                return None
            tracks = []
            for row in rows:
                if not all(
                    isinstance(row[k], str)
                    for k in ("source", "track_id", "title", "artist")
                ):
                    return None
                if (
                    type(row["duration"]) is not int
                    or not 0 <= row["duration"] <= 2147483
                ):
                    return None
                cover = safe_cover(row.get("cover"))
                fields = {key: row[key] for key in TRACK_FIELDS if key != "cover"}
                tracks.append(Result(**fields, cover=cover))
            return tracks, index, pos, shuffle, repeat
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return None

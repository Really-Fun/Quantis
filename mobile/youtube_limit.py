"""Общая пауза для запросов ссылок YouTube."""

import math
import re
import threading
import time


class Cooldown:
    def __init__(self, clock=time.monotonic):
        self._generation = 0
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0
        self._delay = 5

    def block(self, generation=None):
        """generation — из check() перед запросом: ответ, пришедший после
        смены прокси или уже начатой паузы, новую паузу не ставит."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return
            now = self._clock()
            if now >= self._until:
                self._generation += 1
                self._until = now + self._delay * 60
                self._delay = min(30, self._delay * 2)

    def success(self, generation=None):
        with self._lock:
            if generation is not None and generation != self._generation:
                return
            if generation is None:
                self._generation += 1
            self._until = 0
            self._delay = 5

    def _minutes(self):
        return max(0, math.ceil((self._until - self._clock()) / 60))

    def minutes(self):
        with self._lock:
            return self._minutes()

    def check(self):
        with self._lock:
            minutes = self._minutes()
            if minutes:
                raise RuntimeError(
                    f"YouTube ограничил запросы. Попробуйте через {minutes} мин."
                ) from None
            return self._generation


class AttemptLog:
    """yt-dlp иногда сообщает причину только в предупреждении."""

    def __init__(self):
        self.limited = False

    def debug(self, message):
        if re.search(
            r"http(?: error)?\s+429\b|too many requests|sign in to confirm you|not a bot",
            str(message),
            re.I,
        ):
            self.limited = True

    warning = error = debug

"""Предзагрузка следующего трека по времени игры или оставшейся длительности."""

import time

import sources


class Prefetch:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.new_track()

    def new_track(self):
        self._since = None
        self._elapsed = 0
        self.reset()

    def reset(self):
        self.target = None
        self.generation = object()

    def playing(self, active):
        if active and self._since is None:
            self._since = self._clock()
        elif not active and self._since is not None:
            self._elapsed += self._clock() - self._since
            self._since = None

    def due(self, target, position, duration):
        if target == self.target or self._since is None:
            return False
        # Предзагружаем следующий трек уже через 3 с (SoundCloud — 5 с), чтобы
        # переключение по кнопке «Дальше» (в плеере, шторке или на виджете)
        # срабатывало мгновенно, без ожидания конца текущего трека.
        delay = 5 if target.source == sources.SOUNDCLOUD else 3
        if self._elapsed + (self._clock() - self._since) < delay:
            return False
        self.target = target
        return True

    def resolve(self, result, token, proxy, generation):
        if generation is not None and generation is not self.generation:
            return
        if result.source == sources.YOUTUBE and sources.youtube_limit.minutes():
            return
        try:
            sources.resolve(result, token, proxy)
        except RuntimeError:
            if result.source != sources.YOUTUBE or not sources.youtube_limit.minutes():
                raise

"""Поиск по мере ввода: какой запрос слать и какой ответ показывать.

Без Qt и сети, чтобы проверялось тестами (tests/test_mobile_search_flow.py).

- В полёте не больше одного запроса. Пока он идёт, новые не стартуют:
  запоминается только последний (поиск YouTube — это разбор yt-dlp на
  Python, несколько таких параллельно отнимали GIL у ввода). Ответ пришёл —
  сразу уходит запрос на то, что в поле сейчас.
- Ответ показывается, если текст в поле всё ещё начинается с запроса:
  ответ на «мияги» уместен, пока в поле «мияги энд…», и выдача живёт по ходу
  ввода, а не только в паузах. Стёрли буквы или сменили источник — ответ
  устарел, его не показываем. Не показываем и ответ на более короткий
  запрос, если на экране уже выдача точнее (пришла из кэша раньше).
- Запрос из очереди уходит, только если ещё подходит к тексту в поле.
"""

from __future__ import annotations

Key = tuple[str, str]  # (запрос, источник)


def _norm(text: str) -> str:
    return text.strip().casefold()


class SearchFlow:
    def __init__(self) -> None:
        self._typed = ""
        self._inflight: Key | None = None
        self._pending: Key | None = None
        self._shown: Key | None = None

    @property
    def busy(self) -> bool:
        return self._inflight is not None

    def edited(self, text: str) -> bool:
        """Текст в поле изменился; True — если поменялся сам запрос."""
        norm = _norm(text)
        if norm == self._typed:
            return False
        self._typed = norm
        return True

    def relevant(self, query: str) -> bool:
        """Подходит ли выдача по query к тексту в поле."""
        q = _norm(query)
        return bool(q) and self._typed.startswith(q)

    def shown(self, query: str, source: str) -> None:
        """Выдача по query из source теперь на экране."""
        self._shown = (_norm(query), source)

    def _better_than_shown(self, query: str, source: str) -> bool:
        if self._shown is None:
            return True
        shown_query, shown_source = self._shown
        if shown_source != source or not self.relevant(shown_query):
            return True
        return len(_norm(query)) >= len(shown_query)

    def request(self, query: str, source: str) -> bool:
        """True — слать сейчас; False — запрос в полёте, этот пойдёт следом."""
        if self._inflight is not None:
            self._pending = (query, source)
            return False
        self._inflight = (query, source)
        return True

    def finished(self, query: str, source: str, current_source: str) -> tuple[bool, Key | None]:
        """Ответ пришёл: (показывать ли его, следующий запрос или None)."""
        show = (
            source == current_source
            and self.relevant(query)
            and self._better_than_shown(query, source)
        )
        return show, self._next((query, source))

    def failed(self, query: str, source: str, current_source: str) -> tuple[bool, Key | None]:
        """Запрос не удался: (показывать ли ошибку, следующий запрос или None)."""
        show = source == current_source and _norm(query) == self._typed
        return show, self._next((query, source))

    def _next(self, done: Key) -> Key | None:
        self._inflight = None
        pending, self._pending = self._pending, None
        if pending is None or (_norm(pending[0]), pending[1]) == (_norm(done[0]), done[1]):
            return None
        if not self.relevant(pending[0]):
            return None  # поле очистили или переписали: запрос уже не нужен
        self._inflight = pending
        return pending

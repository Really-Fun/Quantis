"""Поиск по мере ввода в Quantis Mobile: какой запрос слать, какой ответ показывать."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

from search_flow import SearchFlow  # noqa: E402

YT, SC = "youtube", "soundcloud"


def test_first_request_starts_at_once():
    flow = SearchFlow()
    flow.edited("mia")
    assert flow.request("mia", YT) is True
    assert flow.busy


def test_requests_while_busy_keep_only_the_latest():
    flow = SearchFlow()
    flow.edited("mi")
    assert flow.request("mi", YT)
    flow.edited("miya")
    assert flow.request("miya", YT) is False
    flow.edited("miyagi")
    assert flow.request("miyagi", YT) is False
    show, nxt = flow.finished("mi", YT, YT)
    assert show is True  # «miyagi» начинается с «mi»: выдача по делу
    assert nxt == ("miyagi", YT)


def test_answer_for_a_prefix_of_the_text_is_shown():
    flow = SearchFlow()
    flow.edited("мияги")
    flow.request("мияги", YT)
    flow.edited("Мияги энд")
    show, nxt = flow.finished("мияги", YT, YT)
    assert show is True
    assert nxt is None


def test_answer_is_dropped_when_text_no_longer_starts_with_it():
    flow = SearchFlow()
    flow.edited("miyagi")
    flow.request("miyagi", YT)
    flow.edited("miya")  # стёрли буквы
    show, _ = flow.finished("miyagi", YT, YT)
    assert show is False


def test_answer_is_dropped_after_field_cleared():
    flow = SearchFlow()
    flow.edited("mi")
    flow.request("mi", YT)
    flow.edited("")
    show, _ = flow.finished("mi", YT, YT)
    assert show is False


def test_answer_from_other_source_is_dropped():
    flow = SearchFlow()
    flow.edited("linkin")
    flow.request("linkin", YT)
    show, _ = flow.finished("linkin", YT, SC)  # пока шёл запрос, выбрали SoundCloud
    assert show is False


def test_pending_same_as_finished_is_not_repeated():
    flow = SearchFlow()
    flow.edited("park")
    flow.request("park", YT)
    flow.request("park", YT)
    _, nxt = flow.finished("park", YT, YT)
    assert nxt is None
    assert not flow.busy


def test_pending_for_new_source_runs_after_finish():
    flow = SearchFlow()
    flow.edited("park")
    flow.request("park", YT)
    flow.request("park", SC)
    _, nxt = flow.finished("park", YT, SC)
    assert nxt == ("park", SC)


def test_failure_frees_the_slot_and_runs_pending():
    flow = SearchFlow()
    flow.edited("a")
    flow.request("ab", YT)
    flow.edited("abc")
    flow.request("abc", YT)
    show_error, nxt = flow.failed("ab", YT, YT)
    assert show_error is False  # ошибку старого запроса не показываем
    assert nxt == ("abc", YT)


def test_failure_of_current_text_is_shown():
    flow = SearchFlow()
    flow.edited("abc")
    flow.request("abc", YT)
    show_error, nxt = flow.failed("abc", YT, YT)
    assert show_error is True
    assert nxt is None
    assert not flow.busy


def test_edited_reports_only_real_changes():
    flow = SearchFlow()
    assert flow.edited("ab") is True
    assert flow.edited("ab ") is False  # пробел в конце — тот же запрос
    assert flow.edited("ab") is False
    assert flow.edited("abc") is True


def test_late_prefix_answer_does_not_replace_exact_results():
    flow = SearchFlow()
    flow.edited("mi")
    flow.request("mi", YT)
    flow.edited("miyagi")
    flow.shown("miyagi", YT)  # точная выдача уже на экране (из кэша)
    show, _ = flow.finished("mi", YT, YT)
    assert show is False


def test_longer_answer_replaces_shorter_one():
    flow = SearchFlow()
    flow.edited("miyagi")
    flow.shown("mi", YT)
    flow.request("miyagi", YT)
    show, _ = flow.finished("miyagi", YT, YT)
    assert show is True


def test_shown_from_other_source_does_not_block():
    flow = SearchFlow()
    flow.edited("miyagi")
    flow.shown("miyagi", SC)
    flow.request("mi", YT)
    show, _ = flow.finished("mi", YT, YT)
    assert show is True


def test_pending_dropped_when_field_no_longer_fits():
    flow = SearchFlow()
    flow.edited("mi")
    flow.request("mi", YT)
    flow.edited("miyagi")
    flow.request("miyagi", YT)
    flow.edited("")  # поле очистили
    _, nxt = flow.finished("mi", YT, YT)
    assert nxt is None
    assert not flow.busy

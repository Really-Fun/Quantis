"""Таблица «Моей волны»: сочетания и запасной путь."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import wave  # noqa: E402

import wave_mixer as wm  # noqa: E402


def test_seeds_are_exactly_the_desktop_catalogue():
    from quantis.services import async_wave as d

    def seeds(items):
        return {m.seeds[0] for m in items}

    def mine(group):
        return {o.seed for o in wm.GROUPS[group]}

    assert mine("mood") == seeds(d.WAVE_MOODS)
    assert mine("activity") == seeds(d.WAVE_ACTIVITIES)
    assert mine("genre") == seeds(d.WAVE_GENRES)
    assert mine("character") | mine("language") == seeds(d.WAVE_CHARACTER)


def test_parse_keeps_one_per_group_and_drops_unknown():
    got = wm.parse("genre:jazz,activity:run,mood:sad,mood:calm,evil:x")
    assert got == ("mood:calm", "activity:run", "genre:jazz")
    assert wm.parse("") == ()


def test_title():
    assert wm.title(("mood:sad", "activity:road-trip")) == "Грусть + Дорога"
    assert wm.title(("mood:sad", "genre:allrock")) == "Грусть · Рок"
    assert wm.title(("genre:jazz",)) == "Джаз"
    assert wm.title(()) == "Моя волна"


class Session:
    def __init__(self, accepts, error):
        self.accepts, self.error, self.calls = accepts, error, []

    def start(self, seeds):
        self.calls.append(seeds)
        if seeds in self.accepts:
            return ["track"]
        raise self.error


def _bad_request():
    from yandex_music.exceptions import BadRequestError

    return BadRequestError("400")


FULL = ("mood:sad", "activity:run", "local-language:russian", "genre:jazz")


@pytest.mark.parametrize("error", [_bad_request(), wave.EmptyWaveError("пусто")])
def test_rejected_mix_is_simplified_step_by_step(error):
    session = Session({("mood:sad", "activity:run")}, error)
    assert wm.start(session, FULL) == (["track"], ("mood:sad", "activity:run"))
    assert session.calls == [FULL, FULL[:3], FULL[:2]]


def test_network_and_auth_errors_do_not_simplify():
    from yandex_music.exceptions import NetworkError, TimedOutError, UnauthorizedError

    for error in (NetworkError("x"), TimedOutError(), UnauthorizedError("x")):
        session = Session(set(), error)
        with pytest.raises(type(error)):
            wm.start(session, FULL)
        assert len(session.calls) == 1


def test_nothing_accepted_is_a_clear_error():
    session = Session(set(), wave.EmptyWaveError("пусто"))
    with pytest.raises(RuntimeError, match="другое сочетание"):
        wm.start(session, FULL)
    assert session.calls[-1] == ("mood:sad",)


def test_genre_alone_is_never_dropped_to_nothing():
    assert list(wm.simpler(("genre:jazz",))) == [("genre:jazz",)]


def test_recent_is_unique_and_limited():
    recent = []
    for o in wm.GROUPS["genre"][:8]:
        recent = wm.remember(recent, (o.seed,))
    assert len(recent) == wm.RECENT_LIMIT
    assert wm.remember(recent, (recent[2],))[0] == recent[2]
    assert wm.remember(recent, ()) == recent


def test_feedback_is_not_sent_for_foreign_tracks():
    from sources import Result

    session = wave.WaveSession.__new__(wave.WaveSession)
    sent = []
    session._feedback = sent.append
    session._albums = {}
    session.started(Result("youtube", "x", "t", "a", 1))
    session.finished(Result("youtube", "x", "t", "a", 1), 1, 1)
    assert sent == []
    session.started(Result("yandex", "1", "t", "a", 1))
    assert len(sent) == 1

"""Запуск волны и радио в backend: устаревшие ответы, взаимное исключение."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

from sources import Result  # noqa: E402
from test_mobile_playback_features import restored  # noqa: E402, F401


def yt(i):
    return Result("youtube", f"v{i}", f"Song{i}", "A", 100)


@pytest.fixture
def app(restored, monkeypatch):  # noqa: F811
    jobs = []
    monkeypatch.setattr(restored, "_run", lambda fn, args, ok, bad: jobs.append((fn, args, ok, bad)))
    played = []
    monkeypatch.setattr(restored, "_play_at", lambda row, position=0: played.append(row))
    restored._token = "t"
    restored.jobs, restored.played = jobs, played
    return restored


def test_stale_wave_answer_does_not_replace_newer(app):
    app.startMix("mood:sad,activity:run")
    app.startMix("mood:calm")
    app.jobs[1][2](([yt(2)], "mood:calm"))
    app.jobs[0][2](([yt(1)], "mood:sad,activity:run"))
    assert app.waveName == "Спокойно" and app._queue == [yt(2)] and app.played == [0]


def test_playing_a_track_cancels_loading_wave(app):
    app._history.set_items([yt(5)])
    app.startMix("mood:sad")
    app.playFrom("history", 0)
    assert not app.waveLoading
    app.jobs[0][2](([yt(1)], "mood:sad"))
    assert app._queue == [yt(5)] and not app.waveActive
    app.jobs[0][3]("ошибка")
    assert app.status != "ошибка"


def test_simplified_mix_is_named_by_what_plays(app):
    app.startMix("mood:sad,activity:run,genre:jazz")
    app.jobs[0][2](([yt(1)], "mood:sad,activity:run"))
    assert app.waveName == "Грусть + Бег" and "Грусть + Бег" in app.status
    assert app.waveRecent[0]["seeds"] == "mood:sad,activity:run"


def test_radio_replaces_wave_and_top_up_of_old_is_ignored(app):
    app.startMix("mood:sad")
    app.jobs[0][2](([yt(1)], "mood:sad"))
    app._current = 0
    app._wave_top_up()
    top_up = app.jobs[-1]
    app._recs.set_items([yt(9)])
    app.startRadioFrom("youtubeRecs", 0)
    app.jobs[-1][2](([yt(9), yt(10)], ""))
    assert app.waveName == "Радио · Song9" and app.waveSeeds == ""
    top_up[2]([yt(3)])
    assert app._queue == [yt(9), yt(10)]


def test_radio_only_for_youtube(app):
    app._recs.set_items([Result("yandex", "1", "t", "a", 1), yt(1)])
    assert not app.canRadioFrom("youtubeRecs", 0)
    assert app.canRadioFrom("youtubeRecs", 1)
    app.startRadioFrom("youtubeRecs", 0)
    assert app.jobs == []


def test_hide_and_undo(app):
    app._recs.set_items([yt(1), yt(2)])
    app.hideRec(0)
    assert app._recs.items() == [yt(2)] and app.recsUndoAvailable
    app.undoHideRec()
    assert app._recs.items() == [yt(1), yt(2)] and app._recs_hidden == []


def test_failed_refresh_keeps_list(app):
    app._ui_ready = True
    app._recs.set_items([yt(1)])
    app.refreshRecs(True)
    app.jobs[-1][2](([], "Нет связи"))
    assert app._recs.items() == [yt(1)] and app.youtubeRecsState == "Нет связи"


def test_clearing_queue_sends_no_skip(app):
    app.startMix("mood:sad")
    app.jobs[0][2](([yt(1), yt(2)], "mood:sad"))
    app._current, app._started_at = 0, (yt(1), 0)
    before = len(app.jobs)
    app._stop_wave()
    assert len(app.jobs) == before and app._started_at is None


def test_undo_survives_pause_while_replacement_loads(restored, monkeypatch):  # noqa: F811
    app = restored
    monkeypatch.setattr(app, "_run", lambda *a: None)
    app._shuffle = False
    app._play_at(1)
    before = list(app._queue)
    app.editQueue("remove", 1)
    app.toggle()  # замена ещё грузится: пауза
    app.undoQueue()
    assert app._queue == before and app._current == 1


def test_network_retry_does_not_touch_restarted_track(restored, monkeypatch):  # noqa: F811
    import backend

    app = restored
    monkeypatch.setattr(app, "_run", lambda *a: None)
    timers = []
    app._play_at(1)

    class Timer:
        @staticmethod
        def singleShot(_ms, *rest):
            timers.append(rest[-1])

    monkeypatch.setattr(backend, "QTimer", Timer)
    app._wait_for_network("http://127.0.0.1:1/yt/a")
    app._play_at(1)  # тот же трек запущен заново
    timers[0]()
    assert app._player.source().isEmpty()

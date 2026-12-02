"""Возврат к треку, правки очереди и учёт звучания без сети."""

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))


def track(n):
    from sources import Result

    return Result(
        "youtube",
        str(n),
        f"Трек {n}",
        "Исполнитель",
        80,
        "https://example.invalid/art?token=секрет",
    )


@pytest.mark.parametrize(
    "size,current,planned,action,row,wave,expected",
    [
        (4, 2, 3, "remove", 0, False, ([1, 2, 3], 1, 2)),
        (4, 0, 3, "remove", 1, False, ([0, 2, 3], 0, 2)),
        (4, 1, 3, "remove", 1, False, ([0, 2, 3], 2, None)),
        (4, 1, None, "remove", 1, True, ([0, 2, 3], 1, None)),
        (3, 2, None, "remove", 2, True, ([0, 1], 1, None)),
        (1, 0, None, "remove", 0, False, ([], -1, None)),
        (3, 1, 0, "up", 1, False, ([1, 0, 2], 0, 1)),
        (3, 1, 2, "down", 1, True, ([0, 2, 1], 2, 1)),
        (3, 1, 2, "clear", 0, True, ([0, 1], 1, None)),
        (3, 1, 2, "remove", 2, False, ([0, 1], 1, None)),
        (1, 0, None, "up", 0, False, ([0], 0, None)),
    ],
)
def test_queue(size, current, planned, action, row, wave, expected):
    from queue_ops import edit

    assert (
        edit(size, current, planned, action, row, shuffle=True, wave=wave) == expected
    )


def test_session_window_and_private_data(tmp_path):
    from session_store import SessionStore

    store = SessionStore(tmp_path / "session.json")
    tracks = [track(n) for n in range(1100)]
    store.save(tracks, 540, 12345, True, 2)
    items, index, position, shuffle, repeat = store.load()
    assert len(items) == 500 and index == 250 and items[index].track_id == "540"
    assert (position, shuffle, repeat) == (12345, True, 2)
    assert "token" not in store.path.read_text()


@pytest.mark.parametrize("bad", ["", "[]", '{"queue":[1]}', "null"])
def test_corrupt_session(tmp_path, bad):
    from session_store import SessionStore

    store = SessionStore(tmp_path / "session.json")
    store.path.write_text(bad)
    assert store.load() is None


def test_sound_clock_excludes_seek_pause_and_stall():
    from listen_stats import SoundClock

    clock = SoundClock()
    clock.sample(0, 0, True)
    clock.sample(4000, 4, True)
    clock.reset_position()
    clock.sample(62000, 4, True)
    clock.sample(62000, 8, True)
    clock.sample(64000, 10, False)
    clock.sample(64000, 50, True)
    clock.sample(65000, 51, True)
    assert clock.elapsed == 7000


def test_stats_threshold_period_and_clear(tmp_path):
    from listen_stats import ListenStats

    db = ListenStats(tmp_path / "stats.db")
    song = track(1)
    db.record("a", song, 29999, 80000, date(2026, 11, 1))
    assert db.report(0)["count"] == 0
    db.record("a", song, 30000, 80000, date(2026, 11, 1))
    db.record("a", song, 60000, 80000, date(2026, 11, 1))
    db.record("b", track(2), 5000, 10000, date(2026, 11, 30))
    report = db.report(30, date(2026, 12, 1))
    assert report["count"] == 1 and report["tracks"][0]["track_id"] == "2"
    assert report["artists"][0]["artist"] == song.artist
    assert report["days"][-2]["ms"] == 5000
    assert db.report(0)["ms"] == 65000
    db.clear()
    assert db.report(0)["count"] == 0


@pytest.fixture
def restored(qapp, tmp_path, monkeypatch):
    import backend
    from PySide6.QtCore import QSettings
    from session_store import SessionStore

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(backend, "playback_data_dir", lambda: tmp_path, raising=False)
    monkeypatch.setattr(
        backend,
        "QSettings",
        lambda: QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat),
    )

    class Proxy:
        def __init__(self, path):
            pass

        def close(self):
            pass

    monkeypatch.setattr(backend, "StreamProxy", Proxy)
    monkeypatch.setattr(backend, "QAudioOutput", lambda parent: None)
    SessionStore(tmp_path / "session.json").save(
        [track(i) for i in range(3)], 1, 15000, True, 2
    )
    controller = backend.AppController()
    yield controller
    controller.shutdown()


def test_restore_edit_undo_and_save_playlist(restored):
    app = restored
    assert app.hasTrack and app.title == "Трек 1" and not app.playing
    assert app.position == 15000 and app.shuffle and app.repeatMode == 2
    assert app._player.source().isEmpty() and not app.waveActive and not app._jobs
    app.editQueue("up", 1)
    assert app.queueIndex == 0 and app.position == 15000
    app.editQueue("remove", 0)
    assert app.queueIndex == 0 and app.title == "Трек 0" and not app.playing
    app.undoQueue()
    assert app.title == "Трек 1" and app.position == 15000
    app.saveQueuePlaylist("Дорога")
    assert app.localPlaylists[0]["count"] == 3


def test_resume_resolves_on_play_and_preserves_pending_seek(restored, monkeypatch):
    jobs = []
    monkeypatch.setattr(
        restored, "_run", lambda fn, args, done, failed: jobs.append(fn)
    )
    restored.toggle()
    import sources

    assert sources.resolve in jobs and restored.position == 15000
    assert restored.playing


def test_qml_library_stats_and_queue(qapp, restored, monkeypatch):
    import art
    from PySide6.QtCore import QCoreApplication, QObject, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QSignalSpy, QTest

    stats_changed = QSignalSpy(restored.statsChanged)
    features = restored._features
    features.worker.submit(
        features.db.record, "проверка", track(4), 45000, 80000, date.today()
    ).result()
    monkeypatch.setattr(restored, "_run", lambda *args: None)
    engine = QQmlApplicationEngine()
    errors = []
    engine.warnings.connect(
        lambda warnings: errors.extend(w.toString() for w in warnings)
    )
    engine.addImageProvider("art", art.ArtProvider())
    engine.rootContext().setContextProperty("app", restored)
    path = Path(__file__).resolve().parents[1] / "mobile/qml/Main.qml"
    engine.load(QUrl.fromLocalFile(str(path)))
    (window,) = engine.rootObjects()
    try:
        window.setProperty("tab", 2)
        library = window.findChild(QObject, "libraryPage")
        library.openStats()
        QCoreApplication.processEvents()
        page = library.property("currentItem")
        assert page.objectName() == "statsPage"
        for _ in range(100):
            if stats_changed.count():
                break
            QTest.qWait(10)
        assert page.property("populated") and restored.statsReport["count"] == 1
        restored.playStatsTrack(0)
        assert restored.title == "Трек 4" and restored.playing
        restored.clearStats()
        for _ in range(100):
            if not page.property("populated"):
                break
            QTest.qWait(10)
        assert not page.property("populated") and restored.statsReport["count"] == 0
        sheet = window.findChild(QObject, "queueSheet")
        sheet.open()
        QCoreApplication.processEvents()
        assert not errors, errors
    finally:
        import shiboken6

        shiboken6.delete(engine)


def test_periodic_save_keeps_last_atomic_snapshot(tmp_path, monkeypatch):
    import session_store

    now = [0]
    monkeypatch.setattr(session_store.time, "monotonic", lambda: now[0])
    store = session_store.SessionStore(tmp_path / "session.json")
    for now[0] in range(10):
        store.save([track(0)], 0, now[0] * 1000, False, 1, force=False)
    assert store.load()[2] == 0
    now[0] = 10
    store.save([track(0)], 0, 10000, False, 1, force=False)
    assert store.load()[2] == 10000

    def fail(*args, **kwargs):
        raise OSError("Запись прервана")

    monkeypatch.setattr(session_store.json, "dump", fail)
    store.save([track(1)], 0, 0, False, 0)
    assert store.load()[2] == 10000 and list(tmp_path.iterdir()) == [store.path]


def test_clear_stats_during_resolve_preserves_playback(restored, monkeypatch):
    monkeypatch.setattr(restored, "_run", lambda *args: None)
    restored.toggle()
    generation = restored._features.generation
    restored.clearStats()
    assert restored._features.generation == generation


def test_undo_expires_in_sheet(restored):
    from PySide6.QtTest import QTest

    restored.editQueue("remove", 2)
    assert restored.queueUndoAvailable
    QTest.qWait(6400)
    assert not restored.queueUndoAvailable


def test_local_resume_after_media_is_loaded(restored, tmp_path, monkeypatch):
    import struct

    from PySide6.QtCore import QDeadlineTimer
    from PySide6.QtTest import QTest

    # Тихая PCM-дорожка на 20 секунд, без аудиоустройства и внешних библиотек.
    pcm = bytes(8000 * 20 * 2)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        len(pcm) + 36,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        8000,
        16000,
        2,
        16,
        b"data",
        len(pcm),
    )
    path = tmp_path / "local.wav"
    path.write_bytes(header + pcm)
    monkeypatch.setattr(restored._offline, "path", lambda _: path)
    monkeypatch.setattr(restored, "_run", lambda *args: None)
    monkeypatch.setattr(restored._proxy, "is_proxied", lambda _: False, raising=False)
    monkeypatch.setattr(restored._proxy, "stop_buffering", lambda: None, raising=False)
    restored.toggle()
    deadline = QDeadlineTimer(2000)
    while restored._player.position() < 15000 and not deadline.hasExpired():
        QTest.qWait(10)
    assert restored._player.position() >= 15000
    restored.toggle()
    assert not restored.playing and restored._features.store.load()[2] >= 15000


def test_undo_keeps_appended_wave_tracks(restored):
    restored._wave = object()
    restored.editQueue("remove", 0)
    restored._set_queue([*restored._queue, track(4)])
    restored.undoQueue()
    assert [t.track_id for t in restored._queue] == ["0", "1", "2", "4"]
    assert restored.title == "Трек 1" and restored.waveActive


def test_clear_wave_tail_stops_refill(restored):
    restored._wave = object()
    restored.editQueue("clear", -1)
    assert not restored.waveActive and restored.queue.count == 2


def test_pause_pending_resolution_then_resume(restored, monkeypatch):
    import sources

    requests = []
    monkeypatch.setattr(
        restored,
        "_run",
        lambda fn, args, done, failed: (
            requests.append(done) if fn is sources.resolve else None
        ),
    )
    restored.toggle()
    restored.toggle()
    assert len(requests) == 1 and not restored.playing
    requests[0]("file:///старый")
    assert restored._player.source().isEmpty() and restored.position == 15000
    restored.toggle()
    assert restored.playing and len(requests) == 2


def test_stats_top_five_and_periods(tmp_path):
    from dataclasses import replace
    from datetime import timedelta

    from listen_stats import ListenStats

    db = ListenStats(tmp_path / "stats.db")
    today = date.today()
    for i in range(7):
        song = replace(track(i), artist=f"Исполнитель {i}")
        for play in range(i + 1):
            db.record(f"{i}/{play}", song, 30000, 80000, today - timedelta(days=i))
    db.record("раньше", track(99), 31000, 80000, today - timedelta(days=7))
    report = db.report(7, today)
    assert report["count"] == 28 and len(report["days"]) == 7
    assert [s["track_id"] for s in report["tracks"]] == ["6", "5", "4", "3", "2"]
    assert [s["count"] for s in report["artists"]] == [7, 6, 5, 4, 3]
    assert db.report(30, today)["count"] == 29


def test_midnight_minutes_belong_to_each_day(tmp_path):
    from datetime import datetime

    from listen_stats import ListenStats, SoundClock

    clock = SoundClock()
    clock.sample(0, 0, True)
    clock.sample(40000, 40, True, local_time=datetime(2026, 12, 1, 0, 0, 10))
    db = ListenStats(tmp_path / "stats.db")
    db.record(
        "переход", track(3), clock.elapsed, 80000, date(2026, 11, 30), clock.daily
    )
    report = db.report(7, date(2026, 12, 1))
    assert report["count"] == 1 and report["ms"] == 40000
    assert [day["ms"] for day in report["days"][-2:]] == [30000, 10000]


def test_stats_worker_receives_real_player_progress(restored, tmp_path, monkeypatch):
    import struct

    from PySide6.QtTest import QTest

    pcm = bytes(8000 * 2)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        len(pcm) + 36,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        8000,
        16000,
        2,
        16,
        b"data",
        len(pcm),
    )
    path = tmp_path / "короткий.wav"
    path.write_bytes(header + pcm)
    monkeypatch.setattr(restored._offline, "path", lambda _: path)
    monkeypatch.setattr(restored, "_run", lambda *args: None)
    monkeypatch.setattr(restored._proxy, "is_proxied", lambda _: False, raising=False)
    monkeypatch.setattr(restored._proxy, "stop_buffering", lambda: None, raising=False)
    restored._set_queue([track(0)])
    restored._repeat = 0
    restored.playFrom("queue", 0)
    for _ in range(120):
        QTest.qWait(20)
        if not restored.playing:
            break
    restored.requestStats(7)
    for _ in range(100):
        QTest.qWait(10)
        if restored.statsReport:
            break
    assert restored.statsReport["count"] == 1
    assert 500 <= restored.statsReport["ms"] <= 1000


def test_yandex_collaboration_counts_each_artist(tmp_path):
    from dataclasses import replace

    from listen_stats import ListenStats

    db = ListenStats(tmp_path / "stats.db")
    for n, names in enumerate(("Первый, Второй", "Второй")):
        db.record(
            str(n),
            replace(track(n), source="yandex", artist=names),
            30000,
            80000,
            date.today(),
        )
    assert db.report(0)["artists"] == [
        {"artist": "Второй", "count": 2},
        {"artist": "Первый", "count": 1},
    ]

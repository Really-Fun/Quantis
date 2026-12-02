"""Находки при сведении: обложки в сессии, пауза YouTube и смена прокси."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile"))

import sources  # noqa: E402
from session_store import SessionStore  # noqa: E402
from sources import Result  # noqa: E402


def test_session_keeps_covers(tmp_path):
    store = SessionStore(tmp_path / "s.json")
    track = Result("youtube", "id", "t", "a", 10, "https://i.ytimg.com/x.jpg")
    store.save([track], 0, 5, False, 1)
    assert store.load()[0] == [track]


def test_session_without_cover_still_loads(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(
        '{"queue":[{"source":"youtube","track_id":"i","title":"t","artist":"a",'
        '"duration":1}],"index":0,"position":0,"shuffle":false,"repeat":0}',
        encoding="utf-8",
    )
    assert SessionStore(path).load()[0][0].cover == ""


def test_new_proxy_clears_cooldown():
    sources.youtube_limit.block()
    assert sources.youtube_limit.minutes() > 0
    try:
        sources.set_youtube_proxy("socks5h://127.0.0.1:1080")
        assert sources.youtube_limit.minutes() == 0
    finally:
        sources.set_youtube_proxy("")
        sources.youtube_limit.success()


def test_late_429_of_old_proxy_does_not_block_new_one():
    from youtube_limit import Cooldown

    limit = Cooldown(clock=lambda: 0)
    old = limit.check()
    limit.success()  # сменили прокси
    limit.block(old)
    assert limit.minutes() == 0
    limit.block(limit.check())
    assert limit.minutes() == 5

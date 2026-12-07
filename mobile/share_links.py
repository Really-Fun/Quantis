"""Разбор ссылок, пришедших через «Поделиться в Quantis» или открытие URL.

Поддерживаются треки и коллекции Яндекс Музыки, YouTube / YouTube Music
и SoundCloud. Без Qt и Android — покрывается обычными unit-тестами.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from sources import SOUNDCLOUD, YANDEX, YOUTUBE, Result, soundcloud_url

_URL_RE = re.compile(
    r"(?:https?://|(?:www\.|m\.|music\.|on\.)?(?:youtu\.be|youtube\.com|music\.yandex\.(?:ru|com|by|kz)|soundcloud\.com)/)[^\s<>\"'()]+",
    re.IGNORECASE,
)
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


@dataclass(frozen=True)
class SharedTarget:
    """Что именно пришло по ссылке: трек, коллекция или плейлист YouTube."""

    kind: str  # "track" | "album" | "artist" | "playlist" | "youtube_playlist"
    source: str  # YANDEX | YOUTUBE | SOUNDCLOUD
    ref: str  # track_id / album_id / artist_id / "uid:kind" / playlist_id / sc_url


def extract_url(text: str) -> str | None:
    """Достать первую http(s)-ссылку (или музыкальную ссылку без схемы) из текста."""
    match = _URL_RE.search(text or "")
    if not match:
        return None
    raw = match.group(0).rstrip(".,!?;:")
    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw
    return raw


def parse_music_url(url: str) -> SharedTarget | None:
    """Распознать музыкальную ссылку; None — неизвестный сайт или формат."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = parsed.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    path = [seg for seg in parsed.path.split("/") if seg]
    qs = parse_qs(parsed.query)

    # --- YouTube / YouTube Music -----------------------------------------
    if host == "youtu.be" and path:
        vid = path[0]
        if _YT_ID_RE.match(vid):
            return SharedTarget("track", YOUTUBE, vid)
        return None

    if host in ("youtube.com", "music.youtube.com"):
        if path and path[0] == "watch":
            vid = (qs.get("v") or [""])[0]
            if _YT_ID_RE.match(vid):
                return SharedTarget("track", YOUTUBE, vid)
        if len(path) >= 2 and path[0] in ("shorts", "embed", "live"):
            vid = path[1]
            if _YT_ID_RE.match(vid):
                return SharedTarget("track", YOUTUBE, vid)
        if path and path[0] == "playlist":
            plist = (qs.get("list") or [""])[0]
            if plist:
                return SharedTarget("youtube_playlist", YOUTUBE, plist)
        return None

    # --- Яндекс Музыка ---------------------------------------------------
    if host in ("music.yandex.ru", "music.yandex.com", "music.yandex.by", "music.yandex.kz"):
        # /album/<aid>/track/<tid>
        if len(path) >= 4 and path[0] == "album" and path[2] == "track" and path[3].isdigit():
            return SharedTarget("track", YANDEX, path[3])
        # /track/<tid>
        if len(path) >= 2 and path[0] == "track" and path[1].isdigit():
            return SharedTarget("track", YANDEX, path[1])
        # /album/<aid>
        if len(path) >= 2 and path[0] == "album" and path[1].isdigit():
            return SharedTarget("album", YANDEX, path[1])
        # /artist/<id>
        if len(path) >= 2 and path[0] == "artist" and path[1].isdigit():
            return SharedTarget("artist", YANDEX, path[1])
        # /users/<user>/playlists/<kind>
        if len(path) >= 4 and path[0] == "users" and path[2] == "playlists" and path[3].isdigit():
            return SharedTarget("playlist", YANDEX, f"{path[1]}:{path[3]}")
        return None

    # --- SoundCloud ------------------------------------------------------
    if host in ("soundcloud.com", "on.soundcloud.com") and path:
        if host == "on.soundcloud.com" or (len(path) >= 2 and path[0] not in ("search", "discover", "stream", "you")):
            return SharedTarget("track", SOUNDCLOUD, url)
        return None

    return None


def parse_shared_text(text: str) -> SharedTarget | None:
    """Разобрать текст из Android ACTION_SEND / ACTION_VIEW."""
    url = extract_url(text)
    return parse_music_url(url) if url else None


def track_share_url(track: Result) -> str:
    """Публичная ссылка на трек для «Поделиться из Quantis»."""
    if track.source == YANDEX:
        tid = str(track.track_id).strip()
        if ":" in tid:
            track_part, album_part = tid.split(":", 1)
            if track_part.isdigit() and album_part.isdigit():
                return f"https://music.yandex.ru/album/{album_part}/track/{track_part}"
        return f"https://music.yandex.ru/track/{tid}"
    if track.source == SOUNDCLOUD:
        tid = str(track.track_id).strip()
        if tid.startswith(("http://", "https://")):
            return tid
        return soundcloud_url(tid)
    return f"https://youtu.be/{track.track_id}"


def track_share_text(track: Result) -> str:
    """Текст сообщения для системного меню «Поделиться»."""
    url = track_share_url(track)
    label = f"{track.artist} — {track.title}" if track.artist else track.title
    return f"{label}\n{url}" if label else url

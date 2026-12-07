"""
Асинхронный поиск треков по платформам:
Yandex
Youtube
SoundCloud
"""

from __future__ import annotations

import asyncio
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

import yandex_music.exceptions

from quantis.config import Clients
from quantis.config.credentials import yandex_token
from quantis.models import (
    ArtistPlaylist,
    ArtistResult,
    PlaylistResult,
    RemotePlaylist,
    SearchBundle,
    Track,
    YoutubeTrack,
)
from quantis.models.track import clock_to_ms, seconds_to_ms
from quantis.services.net_proxy import with_youtube_proxy
from quantis.services.soundcloud_finder import AsyncSoundCloudFinder
from quantis.services.url_resolver import is_youtube_video_id
from quantis.services.yandex_finder import (
    yandex_track_from_api,
    yandex_tracks_from_search,
)

logger = logging.getLogger(__name__)

_TOPIC_SUFFIX = re.compile(r"\s*[-–—]\s*Topic\s*$", re.IGNORECASE)


def _youtube_duration_ms(payload: dict | None) -> int:
    if not payload:
        return 0
    for key in ("duration_seconds", "lengthSeconds", "length_seconds"):
        ms = seconds_to_ms(payload.get(key))
        if ms:
            return ms
    duration = payload.get("duration")
    if isinstance(duration, (int, float)) or (
        isinstance(duration, str) and duration.strip().isdigit()
    ):
        ms = seconds_to_ms(duration)
        if ms:
            return ms
    return clock_to_ms(duration)


def _clean_youtube_artist_name(name: str) -> str:
    cleaned = _TOPIC_SUFFIX.sub("", name).strip()
    return cleaned or name.strip()


def youtube_author_from_payload(payload: dict | None) -> str:
    """Автор из поиска / get_song / yt-dlp.

    У Topic/ATV ``artists`` часто ``None``, а канал — ``Artist - Topic``.
    ``dict.get("artists", [])`` тогда возвращает ``None``, и ``join`` роняет
    весь ``get_track``.
    """
    if not payload:
        return "Unknown Artist"
    names: list[str] = []
    seen: set[str] = set()

    def add(raw: object) -> None:
        text = str(raw or "").strip()
        if not text:
            return
        cleaned = _clean_youtube_artist_name(text)
        key = cleaned.casefold()
        if not cleaned or key in seen:
            return
        seen.add(key)
        names.append(cleaned)

    artists = payload.get("artists")
    if isinstance(artists, list):
        for item in artists:
            if isinstance(item, dict):
                add(item.get("name") or item.get("text"))
            else:
                add(item)
    elif isinstance(artists, str):
        add(artists)

    for key in ("author", "artist", "uploader", "channel", "channelName"):
        add(payload.get(key))

    return " | ".join(names) if names else "Unknown Artist"


class AsyncFinderInterface(ABC):
    @abstractmethod
    async def get_tracks(self, title: str, value: int = 5) -> list[Track]: ...

    @abstractmethod
    async def get_track(self, track_id: str | int) -> Track | None: ...


def _yandex_cover_url(uri: str | None, size: str = "400x400") -> str:
    raw = str(uri or "").strip()
    if not raw:
        return ""
    if "%%" in raw:
        raw = raw.replace("%%", size)
    if raw.startswith(("http://", "https://")):
        return raw
    return f"https://{raw.lstrip('/')}"


def _yt_best_thumb(item: dict | None) -> str:
    if not isinstance(item, dict):
        return ""
    thumbs = item.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        best = thumbs[-1]
        if isinstance(best, dict):
            return str(best.get("url") or "").strip()
    return ""


_YANDEX_GENRES: dict[str, str] = {
    "rusbards": "Авторская песня",
    "bards": "Авторская песня",
    "rusrap": "Русский рэп",
    "rap": "Рэп и хип-хоп",
    "hiphop": "Хип-хоп",
    "rusrock": "Русский рок",
    "rock": "Рок",
    "allrock": "Рок",
    "ruspop": "Русская поп-музыка",
    "pop": "Поп",
    "electronics": "Электроника",
    "dance": "Танцевальная",
    "indie": "Инди",
    "alternative": "Альтернатива",
    "metal": "Метал",
    "punk": "Панк",
    "jazz": "Джаз",
    "blues": "Блюз",
    "classical": "Классика",
    "rnb": "R&B",
    "soul": "Соул",
    "folk": "Фолк",
    "rusfolk": "Русский фолк",
    "shanson": "Шансон",
    "chanson": "Шансон",
    "soundtrack": "Саундтреки",
    "estrada": "Эстрада",
    "rusestrada": "Русская эстрада",
    "relax": "Релакс",
    "lofi": "Lo-Fi",
    "house": "Хаус",
    "techno": "Техно",
    "dnb": "Drum & Bass",
    "trance": "Транс",
    "reggae": "Регги",
    "country": "Кантри",
    "kpop": "K-Pop",
}


def _format_yandex_genres(genres: list | tuple | None, limit: int = 2) -> str:
    if not genres:
        return ""
    labels: list[str] = []
    seen: set[str] = set()
    for raw in genres:
        key = str(raw or "").strip().lower()
        if not key:
            continue
        pretty = _YANDEX_GENRES.get(key, key.replace("_", " ").capitalize())
        if pretty not in seen:
            seen.add(pretty)
            labels.append(pretty)
        if len(labels) >= limit:
            break
    return " · ".join(labels)


def _parse_yandex_artist(raw: object) -> ArtistResult | None:
    artist_id = str(getattr(raw, "id", "") or "").strip()
    name = str(getattr(raw, "name", "") or "").strip()
    if not artist_id or not name:
        return None
    cover_obj = getattr(raw, "cover", None)
    cover_uri = getattr(cover_obj, "uri", None) or getattr(raw, "og_image", None)
    genres = getattr(raw, "genres", None) or []
    subtitle = _format_yandex_genres(genres, limit=2) or "Яндекс Музыка"
    return ArtistResult(
        artist_id=artist_id,
        name=name,
        source="yandex",
        cover_url=_yandex_cover_url(cover_uri),
        subtitle=subtitle,
    )


def _parse_yandex_playlist(raw: object) -> PlaylistResult | None:
    kind = getattr(raw, "kind", None)
    title = str(getattr(raw, "title", "") or "").strip()
    if kind is None or not title:
        return None
    owner = getattr(raw, "owner", None)
    owner_id = str(getattr(owner, "uid", "") or getattr(raw, "uid", "") or "").strip()
    author = str(
        getattr(owner, "name", "") or getattr(owner, "login", "") or ""
    ).strip()
    cover_obj = getattr(raw, "cover", None)
    cover_uri = getattr(cover_obj, "uri", None) or getattr(raw, "og_image", None)
    if not cover_uri:
        items_uri = getattr(cover_obj, "items_uri", None) or []
        if items_uri:
            cover_uri = items_uri[0]
    track_count = int(getattr(raw, "track_count", 0) or 0)
    return PlaylistResult(
        playlist_id=str(kind),
        title=title,
        source="yandex",
        owner_id=owner_id,
        author=author,
        track_count=track_count,
        cover_url=_yandex_cover_url(cover_uri),
    )


async def _download_entity_cover(url: str, source: str, entity_id: str) -> str | None:
    """Кэширует обложку артиста/плейлиста в ``cache_dir()/entity_covers``."""
    if not url:
        return None
    from quantis.utils import app_paths

    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in entity_id)
    folder = app_paths.cache_dir() / "entity_covers"
    target = folder / f"{source}_{safe_id}.jpg"
    if target.is_file() and target.stat().st_size > 256:
        return str(target)

    def _fetch() -> str | None:
        import requests

        from quantis.services.net_proxy import requests_proxies

        try:
            folder.mkdir(parents=True, exist_ok=True)
            proxies = requests_proxies() if source == "youtube" else None
            resp = requests.get(url, timeout=8, proxies=proxies)
            if resp.status_code == 200 and len(resp.content) > 256:
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(resp.content)
                tmp.replace(target)
                return str(target)
        except Exception:
            logger.debug("Не удалось скачать обложку %s", url, exc_info=True)
        return None

    return await asyncio.to_thread(_fetch)


class AsyncYandexFinder(AsyncFinderInterface):
    def __init__(self, executor: ThreadPoolExecutor | None = None) -> None:
        self._executor = executor

    def _client(self):
        if not yandex_token():
            return None
        return Clients().get_yandex_client()

    async def get_tracks(self, title: str, value: int = 5) -> list[Track]:
        client = self._client()
        if client is None:
            logger.warning("Yandex: токен не задан в keyring — поиск только YouTube")
            return []
        try:
            search_result = await client.search(title, type_="track")
            return yandex_tracks_from_search(search_result, value)
        except yandex_music.exceptions.NetworkError:
            logger.exception("Ошибка сети при поиске на Yandex: %s", title)
            return []
        except yandex_music.exceptions.TimedOutError:
            logger.warning("Таймаут Yandex при поиске: %s", title)
            return []
        except yandex_music.exceptions.YandexMusicError:
            logger.exception("Ошибка Yandex Music API при поиске: %s", title)
            return []

    async def search_all(self, title: str, value: int = 12) -> SearchBundle:
        client = self._client()
        if client is None:
            return SearchBundle()
        try:
            search_result = await client.search(title, type_="all")
        except yandex_music.exceptions.NetworkError:
            logger.exception("Ошибка сети при поиске на Yandex: %s", title)
            return SearchBundle()
        except yandex_music.exceptions.TimedOutError:
            logger.warning("Таймаут Yandex при поиске: %s", title)
            return SearchBundle()
        except yandex_music.exceptions.YandexMusicError:
            logger.exception("Ошибка Yandex Music API при поиске: %s", title)
            return SearchBundle()

        tracks = yandex_tracks_from_search(search_result, value)
        artists: list[ArtistResult] = []
        seen_artists: set[str] = set()
        playlists: list[PlaylistResult] = []
        seen_playlists: set[str] = set()

        best = getattr(search_result, "best", None)
        if best is not None:
            best_type = getattr(best, "type", None)
            best_res = getattr(best, "result", None)
            if best_type == "artist" and best_res is not None:
                parsed = _parse_yandex_artist(best_res)
                if parsed is not None:
                    artists.append(parsed)
                    seen_artists.add(parsed.artist_id)
            elif best_type == "playlist" and best_res is not None:
                parsed_pl = _parse_yandex_playlist(best_res)
                if parsed_pl is not None:
                    playlists.append(parsed_pl)
                    seen_playlists.add(f"{parsed_pl.owner_id}:{parsed_pl.playlist_id}")

        artists_block = getattr(search_result, "artists", None)
        for raw in getattr(artists_block, "results", None) or []:
            parsed = _parse_yandex_artist(raw)
            if parsed is None or parsed.artist_id in seen_artists:
                continue
            seen_artists.add(parsed.artist_id)
            artists.append(parsed)
            if len(artists) >= 10:
                break

        playlists_block = getattr(search_result, "playlists", None)
        for raw in getattr(playlists_block, "results", None) or []:
            parsed_pl = _parse_yandex_playlist(raw)
            if parsed_pl is None:
                continue
            pl_key = f"{parsed_pl.owner_id}:{parsed_pl.playlist_id}"
            if pl_key in seen_playlists:
                continue
            seen_playlists.add(pl_key)
            playlists.append(parsed_pl)
            if len(playlists) >= 10:
                break

        return SearchBundle(tracks=tracks, artists=artists, playlists=playlists)

    async def load_artist(
        self, artist: ArtistResult, *, limit: int = 40
    ) -> ArtistPlaylist | None:
        client = self._client()
        if client is None:
            return None
        try:
            brief = await client.artists_brief_info(artist.artist_id)
        except Exception:
            logger.exception("Ошибка загрузки артиста Yandex: %s", artist.artist_id)
            return None
        if brief is None:
            return None

        tracks: list[Track] = []
        seen_ids: set[str] = set()
        for raw_track in getattr(brief, "popular_tracks", None) or []:
            t = yandex_track_from_api(raw_track)
            if t is not None and str(t.track_id) not in seen_ids:
                seen_ids.add(str(t.track_id))
                tracks.append(t)

        if len(tracks) < 15:
            try:
                more = await client.artists_tracks(artist.artist_id, page_size=limit)
                for raw_track in getattr(more, "tracks", None) or []:
                    t = yandex_track_from_api(raw_track)
                    if t is not None and str(t.track_id) not in seen_ids:
                        seen_ids.add(str(t.track_id))
                        tracks.append(t)
                        if len(tracks) >= limit:
                            break
            except Exception:
                logger.debug(
                    "Дозагрузка треков артиста Yandex не удалась", exc_info=True
                )

        info = getattr(brief, "artist", None)
        name = str(getattr(info, "name", "") or artist.name).strip()
        cover_obj = getattr(info, "cover", None)
        cover_uri = getattr(cover_obj, "uri", None) or getattr(info, "og_image", None)
        cover_url = _yandex_cover_url(cover_uri, size="600x600") or artist.cover_url
        genres = getattr(info, "genres", None) or []
        subtitle = _format_yandex_genres(genres, limit=3) or artist.subtitle
        desc_obj = getattr(info, "description", None)
        description = str(getattr(desc_obj, "text", "") or "").strip()

        similar: list[ArtistResult] = []
        for raw_sim in (getattr(brief, "similar_artists", None) or [])[:8]:
            parsed = _parse_yandex_artist(raw_sim)
            if parsed is not None:
                similar.append(parsed)

        return ArtistPlaylist(
            name,
            tracks[:limit],
            artist_id=artist.artist_id,
            source="yandex",
            subtitle=subtitle,
            description=description,
            cover_url=cover_url,
            similar_artists=similar,
        )

    async def load_playlist(self, item: PlaylistResult) -> RemotePlaylist | None:
        client = self._client()
        if client is None:
            return None
        try:
            kind: str | int = (
                int(item.playlist_id)
                if item.playlist_id.isdigit()
                else item.playlist_id
            )
            owner: str | int | None = item.owner_id or None
            if isinstance(owner, str) and owner.isdigit():
                owner = int(owner)
            pl = await client.users_playlists(kind, owner)
            if isinstance(pl, list):
                pl = pl[0] if pl else None
        except Exception:
            logger.exception("Ошибка загрузки плейлиста Yandex: %s", item.playlist_id)
            return None
        if pl is None:
            return None

        tracks: list[Track] = []
        raw_entries = getattr(pl, "tracks", None) or []
        missing_ids: list[str] = []
        for entry in raw_entries[:100]:
            inner = getattr(entry, "track", None)
            if inner is not None:
                t = yandex_track_from_api(inner)
                if t is not None:
                    tracks.append(t)
            else:
                tid = getattr(entry, "track_id", None) or getattr(entry, "id", None)
                if tid is not None:
                    missing_ids.append(str(tid))
        if missing_ids:
            try:
                resolved = await client.tracks(missing_ids[:100])
                for raw_track in resolved or []:
                    t = yandex_track_from_api(raw_track)
                    if t is not None:
                        tracks.append(t)
            except Exception:
                logger.debug("Ошибка дозагрузки треков плейлиста Yandex", exc_info=True)

        return RemotePlaylist(
            str(getattr(pl, "title", "") or item.title),
            tracks,
            playlist_id=item.playlist_id,
            source="yandex",
            author=item.author,
            cover_url=item.cover_url,
        )

    async def get_track(self, track_id: str | int) -> Track | None:
        try:
            yandex_id = int(track_id)
        except (ValueError, TypeError):
            return None

        client = self._client()
        if client is None:
            return None
        try:
            track_info = await client.tracks(yandex_id)
            if not track_info:
                return None
            return yandex_track_from_api(track_info[0])
        except yandex_music.exceptions.YandexMusicError:
            logger.exception(
                "Ошибка Yandex Music API при получении трека: %s", track_id
            )
            return None


class AsyncYoutubeFinder(AsyncFinderInterface):
    def __init__(self, executor: ThreadPoolExecutor) -> None:
        self._client = None
        self._executor = executor

    @property
    def client(self):
        if self._client is not None:
            return self._client
        return Clients().get_youtube_client()

    @property
    def executor(self) -> ThreadPoolExecutor:
        return self._executor

    async def get_tracks(self, title: str, value: int = 5) -> list[Track]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_get_tracks, title, value
        )

    async def search_all(self, title: str, value: int = 12) -> SearchBundle:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_search_all, title, value
        )

    async def load_artist(
        self, artist: ArtistResult, *, limit: int = 40
    ) -> ArtistPlaylist | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_load_artist, artist, limit
        )

    async def load_playlist(self, item: PlaylistResult) -> RemotePlaylist | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_load_playlist, item
        )

    async def get_track(self, track_id: str | int) -> Track | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_get_track, track_id
        )

    async def get_track_from_url(self, url: str) -> Track | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_get_track_from_url, url
        )

    async def search_videos(self, query: str, value: int = 6) -> list[Track]:
        """Клипы с YouTube (не YouTube Music) — для видео-фона.

        Поиск YouTube Music отдаёт в основном «song» — звук со статичной
        обложкой — и почти всегда без длины. ytsearch даёт ролики с длиной,
        по которой фон выбирает ту же версию, что и трек.
        """
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._sync_search_videos, query, value
        )

    def _sync_search_videos(self, query: str, value: int) -> list[Track]:
        from yt_dlp import YoutubeDL

        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        try:
            with YoutubeDL(with_youtube_proxy(opts)) as ydl:
                info = ydl.extract_info(f"ytsearch{value}:{query}", download=False)
        except Exception:
            logger.debug("ytsearch не ответил: %s", query, exc_info=True)
            return self._sync_get_tracks(query, value)
        tracks: list[Track] = []
        for entry in (info or {}).get("entries") or []:
            video_id = str((entry or {}).get("id") or "")
            if not is_youtube_video_id(video_id):
                continue
            tracks.append(
                YoutubeTrack(
                    track_id=video_id,
                    title=str(entry.get("title") or "").strip() or video_id,
                    author=youtube_author_from_payload(entry),
                    downloaded=False,
                    duration_ms=_youtube_duration_ms(entry),
                )
            )
        return tracks

    def _sync_get_track_from_url(self, url: str) -> Track | None:
        from quantis.services.url_resolver import parse_track_id, parse_youtube_video_id

        parsed = parse_track_id(url)
        if parsed is not None:
            source, track_id = parsed
            if source == "youtube":
                return self._sync_get_track_from_yt_dlp(url, track_id)
            return None

        video_id = parse_youtube_video_id(url)
        if video_id:
            return self._sync_get_track_from_yt_dlp(url, video_id)
        return None

    def _sync_get_track_from_yt_dlp(self, url: str, video_id: str) -> Track | None:
        from yt_dlp import YoutubeDL

        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
        }
        try:
            with YoutubeDL(with_youtube_proxy(opts)) as yt:
                info = yt.extract_info(url, download=False)
            if not info:
                return self._sync_get_track(video_id)
            resolved_id = str(info.get("id") or video_id)
            if not is_youtube_video_id(resolved_id):
                return self._sync_get_track(video_id)
            title = str(info.get("title") or "").strip() or resolved_id
            return YoutubeTrack(
                track_id=resolved_id,
                title=title,
                author=youtube_author_from_payload(info),
                downloaded=False,
                duration_ms=_youtube_duration_ms(info),
            )
        except Exception as exc:
            logger.debug("yt-dlp не разобрал URL %s: %s", url, exc)
            return self._sync_get_track(video_id)

    def _sync_get_tracks(self, title: str, value: int = 5) -> list[Track]:
        try:
            # search(filter="songs") у ytmusicapi отвечает пустым списком —
            # это лишние ~0,4 с на каждый поиск. Фильтруем выдачу сами.
            results = self.client.search(query=title, limit=value * 3)
            results = [
                r for r in (results or []) if r.get("resultType") in ("song", "video")
            ][:value]
            if not results:
                results = [self.client.get_song(videoId=title)["videoDetails"]]
        except Exception as e:
            logger.debug("Ошибка поиска YTMusic для '%s': %s", title, e)
            return []

        tracks = []
        for item in results:
            video_id = str(item.get("videoId") or item.get("video_id") or "")
            if not is_youtube_video_id(video_id):
                continue
            track_title = str(item.get("title") or "").strip() or video_id
            tracks.append(
                YoutubeTrack(
                    track_id=video_id,
                    title=track_title,
                    author=youtube_author_from_payload(item),
                    downloaded=False,
                    duration_ms=_youtube_duration_ms(item),
                )
            )
        return tracks

    def _sync_search_all(self, title: str, value: int = 12) -> SearchBundle:
        try:
            raw_results = self.client.search(query=title, limit=value * 3) or []
        except Exception as e:
            logger.debug("Ошибка поиска YTMusic для '%s': %s", title, e)
            return SearchBundle()

        tracks: list[Track] = []
        artists: list[ArtistResult] = []
        playlists: list[PlaylistResult] = []
        seen_tracks: set[str] = set()
        seen_artists: set[str] = set()
        seen_playlists: set[str] = set()

        def consume(items: list[dict]) -> None:
            for item in items:
                if not isinstance(item, dict):
                    continue
                rtype = str(item.get("resultType") or "").lower()
                if rtype in ("song", "video") and len(tracks) < value:
                    video_id = str(item.get("videoId") or item.get("video_id") or "")
                    if is_youtube_video_id(video_id) and video_id not in seen_tracks:
                        seen_tracks.add(video_id)
                        track_title = str(item.get("title") or "").strip() or video_id
                        tracks.append(
                            YoutubeTrack(
                                track_id=video_id,
                                title=track_title,
                                author=youtube_author_from_payload(item),
                                downloaded=False,
                                duration_ms=_youtube_duration_ms(item),
                            )
                        )
                elif rtype == "artist" and len(artists) < 10:
                    browse_id = str(item.get("browseId") or "").strip()
                    name = str(item.get("artist") or item.get("title") or "").strip()
                    if browse_id and name and browse_id not in seen_artists:
                        seen_artists.add(browse_id)
                        subs = str(item.get("subscribers") or "").strip()
                        artists.append(
                            ArtistResult(
                                artist_id=browse_id,
                                name=name,
                                source="youtube",
                                cover_url=_yt_best_thumb(item),
                                subtitle=subs or "YouTube Music",
                            )
                        )
                elif rtype in ("playlist", "album") and len(playlists) < 10:
                    browse_id = str(item.get("browseId") or "").strip()
                    pl_title = str(item.get("title") or "").strip()
                    if browse_id and pl_title and browse_id not in seen_playlists:
                        seen_playlists.add(browse_id)
                        author = youtube_author_from_payload(item)
                        if author == "Unknown Artist":
                            author = ""
                        raw_count = item.get("itemCount")
                        try:
                            count = int(raw_count) if raw_count is not None else 0
                        except (TypeError, ValueError):
                            count = 0
                        playlists.append(
                            PlaylistResult(
                                playlist_id=browse_id,
                                title=pl_title,
                                source="youtube",
                                author=author,
                                track_count=count,
                                cover_url=_yt_best_thumb(item),
                            )
                        )

        consume(raw_results)

        if len(artists) < 6:
            try:
                consume(self.client.search(query=title, filter="artists", limit=8) or [])
            except Exception:
                logger.debug("YTMusic filter=artists failed", exc_info=True)

        if len(playlists) < 6:
            try:
                consume(
                    self.client.search(
                        query=title, filter="community_playlists", limit=8
                    )
                    or []
                )
            except Exception:
                logger.debug("YTMusic filter=community_playlists failed", exc_info=True)

        return SearchBundle(tracks=tracks, artists=artists, playlists=playlists)

    def _sync_load_artist(
        self, artist: ArtistResult, limit: int = 40
    ) -> ArtistPlaylist | None:
        try:
            data = self.client.get_artist(artist.artist_id)
        except Exception:
            logger.exception("Ошибка загрузки артиста YouTube: %s", artist.artist_id)
            return None
        if not isinstance(data, dict):
            return None

        songs_section = data.get("songs") or {}
        raw_tracks = list(songs_section.get("results") or [])
        browse_id = str(songs_section.get("browseId") or "").strip()
        if browse_id:
            try:
                pl_data = self.client.get_playlist(
                    browse_id.removeprefix("VL"), limit=limit
                )
                pl_tracks = (pl_data or {}).get("tracks") or []
                if pl_tracks:
                    raw_tracks = pl_tracks
            except Exception:
                logger.debug("YTMusic artist songs playlist failed", exc_info=True)

        tracks: list[Track] = []
        seen_ids: set[str] = set()
        for item in raw_tracks:
            if not isinstance(item, dict):
                continue
            video_id = str(item.get("videoId") or "")
            if not is_youtube_video_id(video_id) or video_id in seen_ids:
                continue
            seen_ids.add(video_id)
            tracks.append(
                YoutubeTrack(
                    track_id=video_id,
                    title=str(item.get("title") or "").strip() or video_id,
                    author=youtube_author_from_payload(item)
                    if item.get("artists")
                    else artist.name,
                    downloaded=False,
                    duration_ms=_youtube_duration_ms(item),
                )
            )
            if len(tracks) >= limit:
                break

        similar: list[ArtistResult] = []
        related = (data.get("related") or {}).get("results") or []
        for sim in related[:8]:
            if not isinstance(sim, dict):
                continue
            sim_id = str(sim.get("browseId") or "").strip()
            sim_name = str(sim.get("title") or sim.get("artist") or "").strip()
            if sim_id and sim_name:
                similar.append(
                    ArtistResult(
                        artist_id=sim_id,
                        name=sim_name,
                        source="youtube",
                        cover_url=_yt_best_thumb(sim),
                        subtitle=str(sim.get("subscribers") or "YouTube Music"),
                    )
                )

        name = str(data.get("name") or artist.name).strip()
        subs = str(data.get("subscribers") or "").strip()
        desc = str(data.get("description") or "").strip()
        cover_url = _yt_best_thumb(data) or artist.cover_url
        return ArtistPlaylist(
            name,
            tracks,
            artist_id=artist.artist_id,
            source="youtube",
            subtitle=subs or artist.subtitle or "YouTube Music",
            description=desc,
            cover_url=cover_url,
            similar_artists=similar,
        )

    def _sync_load_playlist(self, item: PlaylistResult) -> RemotePlaylist | None:
        try:
            pid = item.playlist_id
            if pid.startswith("MPRE"):
                data = self.client.get_album(pid)
                raw_tracks = (data or {}).get("tracks") or []
            else:
                data = self.client.get_playlist(pid.removeprefix("VL"), limit=100)
                raw_tracks = (data or {}).get("tracks") or []
        except Exception:
            logger.exception("Ошибка загрузки плейлиста YouTube: %s", item.playlist_id)
            return None
        tracks: list[Track] = []
        for entry in raw_tracks:
            if not isinstance(entry, dict):
                continue
            video_id = str(entry.get("videoId") or "")
            if not is_youtube_video_id(video_id):
                continue
            tracks.append(
                YoutubeTrack(
                    track_id=video_id,
                    title=str(entry.get("title") or "").strip() or video_id,
                    author=youtube_author_from_payload(entry),
                    downloaded=False,
                    duration_ms=_youtube_duration_ms(entry),
                )
            )
        title = str((data or {}).get("title") or item.title).strip()
        cover = _yt_best_thumb(data) or item.cover_url
        return RemotePlaylist(
            title,
            tracks,
            playlist_id=item.playlist_id,
            source="youtube",
            author=item.author,
            cover_url=cover,
        )

    def _sync_get_track(self, track_id: str | int) -> Track | None:
        requested = str(track_id).strip()
        try:
            results = self.client.get_song(requested)
            if not results:
                return None
            video_details = results.get("videoDetails") or {}
            resolved_id = str(video_details.get("videoId") or requested)
            if not is_youtube_video_id(resolved_id):
                return None
            title = str(video_details.get("title") or "").strip() or resolved_id
            return YoutubeTrack(
                track_id=resolved_id,
                title=title,
                author=youtube_author_from_payload(video_details),
                downloaded=False,
                duration_ms=_youtube_duration_ms(video_details),
            )
        except Exception as e:
            logger.error("Ошибка YTMusic при получении трека %s: %s", track_id, e)
            if is_youtube_video_id(requested):
                return YoutubeTrack(
                    track_id=requested,
                    title=requested,
                    author="Unknown Artist",
                    downloaded=False,
                )
            return None


class AsyncFinder(AsyncFinderInterface):
    _SOURCE_TIMEOUT_SEC = 10.0
    _SOUNDCLOUD_TIMEOUT_SEC = 15.0
    _DEFAULT_PER_SOURCE = 12
    SEARCH_SOURCES = ("yandex", "youtube", "soundcloud")

    def __init__(self, executor: ThreadPoolExecutor | None = None) -> None:
        from quantis.core.worker_pool import get_worker_pool

        self._owns_executor = False
        self._executor = executor or get_worker_pool()
        self._yandex_finder = AsyncYandexFinder(self._executor)
        self._youtube_finder = AsyncYoutubeFinder(self._executor)
        self._soundcloud_finder = AsyncSoundCloudFinder(self._executor)

    @property
    def youtube(self) -> AsyncYoutubeFinder:
        """YouTube-файндер для переиспользования в других сервисах."""
        return self._youtube_finder

    async def _fetch_source(
        self, source: str, title: str, value: int
    ) -> tuple[str, list[Track]]:
        timeout = (
            self._SOUNDCLOUD_TIMEOUT_SEC
            if source == "soundcloud"
            else self._SOURCE_TIMEOUT_SEC
        )
        try:
            if source == "yandex":
                tracks = await asyncio.wait_for(
                    self._yandex_finder.get_tracks(title, value), timeout=timeout
                )
            elif source == "soundcloud":
                tracks = await asyncio.wait_for(
                    self._soundcloud_finder.get_tracks(title, value), timeout=timeout
                )
            else:
                tracks = await asyncio.wait_for(
                    self._youtube_finder.get_tracks(title, value), timeout=timeout
                )
            return source, tracks
        except TimeoutError:
            logger.warning("Таймаут поиска %s: %s", source, title)
            return source, []
        except Exception as exc:
            logger.exception("Ошибка поиска %s", source, exc_info=exc)
            return source, []

    async def search_source(
        self, source: str, title: str, value: int = 5
    ) -> list[Track]:
        """Поиск в одном источнике (yandex|youtube|soundcloud): с таймаутом,
        ошибки и неизвестный источник — пустой список. Для плагинов."""
        if source not in self.SEARCH_SOURCES:
            return []
        _source, tracks = await self._fetch_source(source, title, value)
        return tracks

    async def iter_track_batches(
        self, title: str, value: int | None = None
    ) -> AsyncIterator[tuple[str, list[Track]]]:
        """Отдаёт результаты по мере готовности каждого источника."""
        limit = value if value is not None else self._DEFAULT_PER_SOURCE
        tasks = [
            asyncio.create_task(self._fetch_source(source, title, limit))
            for source in self.SEARCH_SOURCES
        ]
        try:
            for done in asyncio.as_completed(tasks):
                yield await done
        finally:
            pending = [task for task in tasks if not task.done()]
            for task in pending:
                try:
                    task.cancel()
                except RuntimeError:
                    logger.debug(
                        "Пропущена отмена задачи поиска: event loop уже закрыт"
                    )
            if pending:
                try:
                    await asyncio.gather(*pending, return_exceptions=True)
                except RuntimeError:
                    logger.debug(
                        "Пропущено завершение задач поиска: event loop уже закрыт"
                    )

    async def _fetch_search_bundle(
        self, source: str, title: str, value: int
    ) -> tuple[str, SearchBundle]:
        timeout = (
            self._SOUNDCLOUD_TIMEOUT_SEC
            if source == "soundcloud"
            else self._SOURCE_TIMEOUT_SEC
        )
        try:
            if source == "yandex":
                bundle = await asyncio.wait_for(
                    self._yandex_finder.search_all(title, value), timeout=timeout
                )
            elif source == "soundcloud":
                bundle = await asyncio.wait_for(
                    self._soundcloud_finder.search_all(title, value), timeout=timeout
                )
            else:
                bundle = await asyncio.wait_for(
                    self._youtube_finder.search_all(title, value), timeout=timeout
                )
            return source, bundle
        except TimeoutError:
            logger.warning("Таймаут поиска %s: %s", source, title)
            return source, SearchBundle()
        except Exception as exc:
            logger.exception("Ошибка поиска %s", source, exc_info=exc)
            return source, SearchBundle()

    async def iter_search_batches(
        self, title: str, value: int | None = None
    ) -> AsyncIterator[tuple[str, SearchBundle]]:
        """Стримит треки, авторов и плейлисты по мере готовности каждого источника."""
        limit = value if value is not None else self._DEFAULT_PER_SOURCE
        tasks = [
            asyncio.create_task(self._fetch_search_bundle(source, title, limit))
            for source in self.SEARCH_SOURCES
        ]
        try:
            for done in asyncio.as_completed(tasks):
                yield await done
        finally:
            pending = [task for task in tasks if not task.done()]
            for task in pending:
                try:
                    task.cancel()
                except RuntimeError:
                    pass
            if pending:
                try:
                    await asyncio.gather(*pending, return_exceptions=True)
                except RuntimeError:
                    pass

    async def load_artist(
        self, artist: ArtistResult, *, limit: int = 40
    ) -> ArtistPlaylist | None:
        """Загружает страницу артиста (популярные треки, описание, похожие)."""
        src = str(artist.source).lower()
        if src == "yandex":
            page = await self._yandex_finder.load_artist(artist, limit=limit)
        elif src == "soundcloud":
            page = await self._soundcloud_finder.load_artist(artist, limit=limit)
        else:
            page = await self._youtube_finder.load_artist(artist, limit=limit)
        if page is not None and page.cover_url and not page.cover_path:
            page.cover_path = await _download_entity_cover(
                page.cover_url, src, f"artist_{artist.artist_id}"
            )
        return page

    async def load_remote_playlist(
        self, item: PlaylistResult
    ) -> RemotePlaylist | None:
        """Загружает треки найденного внешнего плейлиста."""
        src = str(item.source).lower()
        if src == "yandex":
            pl = await self._yandex_finder.load_playlist(item)
        elif src == "soundcloud":
            pl = await self._soundcloud_finder.load_playlist(item)
        else:
            pl = await self._youtube_finder.load_playlist(item)
        if pl is not None and pl.cover_url and not pl.cover_path:
            pl.cover_path = await _download_entity_cover(
                pl.cover_url, src, f"playlist_{item.playlist_id}"
            )
        return pl

    async def get_tracks(self, title: str, value: int = 5) -> list[Track]:
        """Ищет треки на Яндексе, YouTube и SoundCloud одновременно."""
        tracks: list[Track] = []
        async for _source, batch in self.iter_track_batches(title, value):
            tracks.extend(batch)
        return tracks

    async def get_track(self, track_id: str | int) -> Track | None:
        """Ищет трек по ID: Yandex — только для числовых ID, иначе YouTube."""
        if isinstance(track_id, int) or (
            isinstance(track_id, str) and track_id.isdigit()
        ):
            yandex_track = await self._yandex_finder.get_track(track_id)
            if yandex_track is not None:
                return yandex_track
        return await self._youtube_finder.get_track(track_id)

    async def resolve_tracks(
        self,
        *,
        url: str | None = None,
        track_id: str | None = None,
        source: str | None = None,
    ) -> list[Track]:
        """Разрешает трек(и) по прямой ссылке или ID из конкретного источника.

        - Если передан url — определяет источник автоматически по домену.
        - Если передан track_id — требуется source (yandex|youtube|soundcloud).
        Возвращает список Track (для альбома/плейлиста может быть > 1).
        """
        from quantis.services.url_resolver import parse_track_id

        if url:
            parsed = parse_track_id(url)
            if parsed is None:
                logger.warning("Не удалось разобрать ссылку: %s", url)
                return []
            src, resolved_id = parsed
            if src == "yandex":
                track = await self._yandex_finder.get_track(resolved_id)
            elif src == "soundcloud":
                track = await self._soundcloud_finder.get_track_from_url(url)
            else:
                track = await self._youtube_finder.get_track_from_url(url)
            return [track] if track is not None else []

        if track_id:
            normalized_source = (source or "").strip().lower()
            if normalized_source == "yandex":
                track = await self._yandex_finder.get_track(track_id)
            elif normalized_source == "youtube":
                track = await self._youtube_finder.get_track(track_id)
            elif normalized_source == "soundcloud":
                track = await self._soundcloud_finder.get_track(track_id)
            else:
                logger.warning(
                    "resolve_tracks: для track_id=%r нужен source "
                    "(yandex|youtube|soundcloud)",
                    track_id,
                )
                return []
            return [track] if track is not None else []

        return []

    def shutdown(self) -> None:
        """Пул потоков общий — не останавливаем здесь."""
        return

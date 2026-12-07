"""Поиск треков SoundCloud через yt-dlp (scsearch)."""

from __future__ import annotations

import logging
from asyncio import get_running_loop
from concurrent.futures import ThreadPoolExecutor

from quantis.models import (
    ArtistPlaylist,
    ArtistResult,
    PlaylistResult,
    RemotePlaylist,
    SearchBundle,
    Track,
)
from quantis.services.soundcloud import (
    track_from_api,
    track_from_ydl,
    watch_url,
    ydl_opts,
)

logger = logging.getLogger(__name__)


def _sc_cover(raw: str | None) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    return url.replace("-large.", "-t500x500.")


class AsyncSoundCloudFinder:
    def __init__(self, executor: ThreadPoolExecutor) -> None:
        self._executor = executor

    async def get_tracks(self, title: str, value: int = 5) -> list[Track]:
        return await get_running_loop().run_in_executor(
            self._executor, self._sync_get_tracks, title, value
        )

    async def search_all(self, title: str, value: int = 12) -> SearchBundle:
        return await get_running_loop().run_in_executor(
            self._executor, self._sync_search_all, title, value
        )

    async def load_artist(
        self, artist: ArtistResult, *, limit: int = 40
    ) -> ArtistPlaylist | None:
        return await get_running_loop().run_in_executor(
            self._executor, self._sync_load_artist, artist, limit
        )

    async def load_playlist(self, item: PlaylistResult) -> RemotePlaylist | None:
        return await get_running_loop().run_in_executor(
            self._executor, self._sync_load_playlist, item
        )

    async def get_track(self, track_id: str | int) -> Track | None:
        return await get_running_loop().run_in_executor(
            self._executor, self._sync_get_track, str(track_id)
        )

    async def get_track_from_url(self, url: str) -> Track | None:
        return await get_running_loop().run_in_executor(
            self._executor, self._sync_extract, url
        )

    def _sync_search_all(self, title: str, value: int = 12) -> SearchBundle:
        limit = max(1, value)
        tracks: list[Track] = []
        artists: list[ArtistResult] = []
        playlists: list[PlaylistResult] = []
        try:
            from yt_dlp import YoutubeDL

            with YoutubeDL(ydl_opts()) as ydl:
                ie = ydl.get_info_extractor("Soundcloud")
                ie.initialize()
                t_data = ie._call_api(
                    ie._API_V2_BASE + "search/tracks",
                    title,
                    "Searching",
                    query={"q": title, "limit": limit * 2},
                    headers=ie._HEADERS,
                )
                collection = (
                    t_data.get("collection") if isinstance(t_data, dict) else None
                )
                if isinstance(collection, list):
                    tracks.extend(
                        t for t in map(track_from_api, collection) if t is not None
                    )
                    tracks = tracks[:limit]

                try:
                    u_data = ie._call_api(
                        ie._API_V2_BASE + "search/users",
                        title,
                        "Searching users",
                        query={"q": title, "limit": 10},
                        headers=ie._HEADERS,
                    )
                    for item in (u_data or {}).get("collection") or []:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        name = str(item.get("username") or "").strip()
                        if not name:
                            continue
                        followers = int(item.get("followers_count") or 0)
                        sub = (
                            f"{followers:,} подписчиков".replace(",", " ")
                            if followers > 0
                            else "SoundCloud"
                        )
                        artists.append(
                            ArtistResult(
                                artist_id=str(item["id"]),
                                name=name,
                                source="soundcloud",
                                cover_url=_sc_cover(item.get("avatar_url")),
                                subtitle=sub,
                            )
                        )
                except Exception:
                    logger.debug("SoundCloud search/users failed", exc_info=True)

                try:
                    p_data = ie._call_api(
                        ie._API_V2_BASE + "search/playlists_without_albums",
                        title,
                        "Searching playlists",
                        query={"q": title, "limit": 10},
                        headers=ie._HEADERS,
                    )
                    for item in (p_data or {}).get("collection") or []:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        pl_title = str(item.get("title") or "").strip()
                        if not pl_title:
                            continue
                        user = item.get("user") or {}
                        cover = _sc_cover(item.get("artwork_url"))
                        if not cover and isinstance(user, dict):
                            cover = _sc_cover(user.get("avatar_url"))
                        playlists.append(
                            PlaylistResult(
                                playlist_id=str(item["id"]),
                                title=pl_title,
                                source="soundcloud",
                                author=str(
                                    user.get("username") if isinstance(user, dict) else ""
                                ).strip(),
                                track_count=int(item.get("track_count") or 0),
                                cover_url=cover,
                            )
                        )
                except Exception:
                    logger.debug("SoundCloud search/playlists failed", exc_info=True)
            return SearchBundle(tracks=tracks, artists=artists, playlists=playlists)
        except Exception:
            logger.debug("SoundCloud api-v2 не ответил — scsearch", exc_info=True)
        return SearchBundle(tracks=self._search_ydl(title, limit))

    def _sync_load_artist(
        self, artist: ArtistResult, limit: int = 40
    ) -> ArtistPlaylist | None:
        from yt_dlp import YoutubeDL

        try:
            with YoutubeDL(ydl_opts()) as ydl:
                ie = ydl.get_info_extractor("Soundcloud")
                ie.initialize()
                data = ie._call_api(
                    f"{ie._API_V2_BASE}users/{artist.artist_id}/tracks",
                    artist.artist_id,
                    "Loading artist tracks",
                    query={"limit": limit},
                    headers=ie._HEADERS,
                )
            collection = (data or {}).get("collection") or []
            tracks = [t for t in map(track_from_api, collection) if t is not None]
            return ArtistPlaylist(
                artist.name,
                tracks,
                artist_id=artist.artist_id,
                source="soundcloud",
                subtitle=artist.subtitle or "SoundCloud",
                cover_url=artist.cover_url,
            )
        except Exception:
            logger.exception("Ошибка загрузки артиста SoundCloud: %s", artist.artist_id)
            return None

    def _sync_load_playlist(self, item: PlaylistResult) -> RemotePlaylist | None:
        from yt_dlp import YoutubeDL

        try:
            with YoutubeDL(ydl_opts()) as ydl:
                ie = ydl.get_info_extractor("Soundcloud")
                ie.initialize()
                data = ie._call_api(
                    f"{ie._API_V2_BASE}playlists/{item.playlist_id}",
                    item.playlist_id,
                    "Loading playlist",
                    headers=ie._HEADERS,
                )
                raw_tracks = (data or {}).get("tracks") or []
                tracks: list[Track] = []
                missing_ids: list[str] = []
                for entry in raw_tracks:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("title"):
                        parsed = track_from_api(entry)
                        if parsed is not None:
                            tracks.append(parsed)
                    elif entry.get("id"):
                        missing_ids.append(str(entry["id"]))
                if missing_ids:
                    for offset in range(0, min(len(missing_ids), 60), 20):
                        chunk = ",".join(missing_ids[offset : offset + 20])
                        resolved = ie._call_api(
                            f"{ie._API_V2_BASE}tracks",
                            item.playlist_id,
                            "Loading playlist tracks",
                            query={"ids": chunk},
                            headers=ie._HEADERS,
                        )
                        if isinstance(resolved, list):
                            for entry in resolved:
                                parsed = track_from_api(entry)
                                if parsed is not None:
                                    tracks.append(parsed)
            return RemotePlaylist(
                item.title,
                tracks,
                playlist_id=item.playlist_id,
                source="soundcloud",
                author=item.author,
                cover_url=item.cover_url,
            )
        except Exception:
            logger.exception("Ошибка загрузки плейлиста SoundCloud: %s", item.playlist_id)
            return None

    def _sync_get_tracks(self, title: str, value: int = 5) -> list[Track]:
        limit = max(1, value)
        try:
            return self._search_api(title, limit)
        except Exception:
            logger.debug("SoundCloud api-v2 не ответил — scsearch", exc_info=True)
        return self._search_ydl(title, limit)

    @staticmethod
    def _search_api(title: str, limit: int) -> list[Track]:
        """Один запрос к api-v2 вместо scsearch.

        scsearch yt-dlp на каждый найденный трек делает ещё запрос — 13–21
        запрос, 3–19 с. client_id (и его обновление при 401/403) — те же,
        что у yt-dlp: берём их у его экстрактора.
        """
        from yt_dlp import YoutubeDL

        with YoutubeDL(ydl_opts()) as ydl:
            ie = ydl.get_info_extractor("Soundcloud")
            ie.initialize()  # client_id из кэша yt-dlp или со страницы сайта
            data = ie._call_api(
                ie._API_V2_BASE + "search/tracks",
                title,
                "Searching",
                query={"q": title, "limit": limit * 2},  # часть отсеет DRM
                headers=ie._HEADERS,
            )
        collection = data.get("collection") if isinstance(data, dict) else None
        if not isinstance(collection, list):
            raise RuntimeError("SoundCloud: неожиданный ответ поиска")
        tracks: list[Track] = [
            t for t in map(track_from_api, collection) if t is not None
        ]
        return tracks[:limit]

    def _search_ydl(self, title: str, limit: int) -> list[Track]:
        from yt_dlp import YoutubeDL

        query = f"scsearch{limit}:{title}"
        opts = ydl_opts(extract_flat=True, skip_download=True, noplaylist=False)
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(query, download=False)
        except Exception:
            logger.exception("Ошибка поиска SoundCloud: %s", title)
            return []

        entries = (info or {}).get("entries") or []
        tracks: list[Track] = []
        for entry in entries:
            if not entry:
                continue
            track = track_from_ydl(entry)
            if track is not None:
                tracks.append(track)
            if len(tracks) >= limit:
                break
        return tracks

    def _sync_get_track(self, track_id: str) -> Track | None:
        return self._sync_extract(watch_url(track_id))

    def _sync_extract(self, url: str) -> Track | None:
        from yt_dlp import YoutubeDL

        opts = ydl_opts(extract_flat=False)
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            return track_from_ydl(info)
        except Exception:
            logger.exception("Не удалось получить трек SoundCloud: %s", url)
            return None

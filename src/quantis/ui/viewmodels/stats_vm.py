from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from quantis.controllers.playback_controller import PlaybackController
from quantis.core.async_bridge import AsyncBridge
from quantis.database.sync_history import (
    ArtistStat,
    ListeningRhythm,
    ListeningSummary,
)
from quantis.database.year_review import RecentStats, YearReview
from quantis.models import Track
from quantis.models.playlist import RecommendationPlaylist
from quantis.services.track_history import TrackHistoryService
from quantis.ui.models import TrackListModel
from quantis.ui.viewmodels.base_viewmodel import BaseViewModel

_LIST_LIMIT = 8
# Строк на слайдах итогов года.
_SLIDE_ROWS = 5


@dataclass(frozen=True)
class ArtistRow:
    stat: ArtistStat
    cover: Track | None
    """Самый слушаемый трек артиста — его обложка вместо фото."""


@dataclass(frozen=True)
class StatsSnapshot:
    summary: ListeningSummary
    most: tuple[Track, ...]
    least: tuple[Track, ...]
    artists: tuple[ArtistRow, ...] = ()
    rhythm: ListeningRhythm = field(default_factory=ListeningRhythm)
    year: YearReviewData | None = None


@dataclass(frozen=True)
class YearReviewData:
    """Итоги года + готовые Track для обложек и воспроизведения."""

    review: YearReview
    top_tracks: tuple[Track, ...]
    artist_covers: tuple[Track | None, ...]
    first_track: Track | None = None
    recent: RecentStats | None = None
    recent_tracks: tuple[Track, ...] = ()


class StatsViewModel(BaseViewModel):
    stats_changed = Signal()

    def __init__(
        self,
        history: TrackHistoryService,
        playback: PlaybackController,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._history = history
        self._playback = playback
        self._bridge: AsyncBridge | None = None
        self._most_model = TrackListModel()
        self._least_model = TrackListModel()
        self._snapshot = StatsSnapshot(
            summary=ListeningSummary(),
            most=(),
            least=(),
        )

    @property
    def most_model(self) -> TrackListModel:
        return self._most_model

    @property
    def least_model(self) -> TrackListModel:
        return self._least_model

    @property
    def snapshot(self) -> StatsSnapshot:
        return self._snapshot

    def request_load(self, bridge: AsyncBridge) -> None:
        self._bridge = bridge
        from quantis.ui.async_ui import schedule

        schedule(self._load_async(), bridge)

    async def _load_async(self) -> None:
        bridge = self._bridge
        if bridge is None:
            return
        summary = await self._history.get_listening_summary()
        most, least, artists, rhythm, year = await asyncio.gather(
            self._history.get_ranked_tracks(_LIST_LIMIT, descending=True),
            self._history.get_ranked_tracks(_LIST_LIMIT, descending=False),
            self._history.get_top_artists(_LIST_LIMIT),
            self._history.get_listening_rhythm(),
            self._load_year(),
        )
        artist_rows = tuple(
            ArtistRow(stat=stat, cover=_artist_cover(stat)) for stat in artists
        )
        snapshot = StatsSnapshot(
            summary=summary,
            most=tuple(most),
            least=tuple(least),
            artists=artist_rows,
            rhythm=rhythm,
            year=year,
        )

        def apply() -> None:
            self._snapshot = snapshot
            self._most_model.set_tracks(list(most))
            self._least_model.set_tracks(list(least))
            self.stats_changed.emit()

        bridge.invoke_main(apply)
        covers = list(most) + [r.cover for r in artist_rows if r.cover is not None]
        if year is not None:
            # Только то, что видно на слайдах: топ — 50 треков, их обложки не нужны.
            covers += list(year.top_tracks[:_SLIDE_ROWS])
            covers += [t for t in year.artist_covers if t is not None]
            covers += list(year.recent_tracks[:_SLIDE_ROWS])
        if covers:
            from quantis.ui.cover_prefetch import schedule_cover_prefetch

            schedule_cover_prefetch(
                covers,
                self._playback.music.downloader,
                bridge,
                on_done=lambda: self.stats_changed.emit(),
                limit=len(covers),
            )

    async def _load_year(self) -> YearReviewData | None:
        review, recent = await asyncio.gather(
            self._history.get_year_review(), self._history.get_recent_stats()
        )
        if review.is_empty:
            return None
        # Обложки артистов — их самые слушаемые треки года (только для слайдов).
        artists = review.top_artists[:_SLIDE_ROWS]
        recent_rows = recent.top_tracks[:_SLIDE_ROWS] if not recent.is_empty else ()
        entries = [t.as_entry() for t in review.top_tracks]
        entries += [a.top_track.as_entry() for a in artists]
        entries += [t.as_entry() for t in recent_rows]
        if review.first_track is not None:
            entries.append(review.first_track.as_entry())
        built = await self._history.build_tracks(entries)
        n_top, n_art, n_rec = len(review.top_tracks), len(artists), len(recent_rows)
        if len(built) != len(entries):
            return YearReviewData(review, (), (None,) * n_art, recent=recent)
        tail = n_top + n_art + n_rec
        return YearReviewData(
            review=review,
            top_tracks=tuple(built[:n_top]),
            artist_covers=tuple(built[n_top : n_top + n_art]),
            first_track=built[tail] if review.first_track else None,
            recent=recent,
            recent_tracks=tuple(built[n_top + n_art : tail]),
        )

    async def play_year_top(self, index: int = 0) -> None:
        year = self._snapshot.year
        if year is None or not year.top_tracks:
            return
        tracks = list(year.top_tracks)
        index = max(0, min(index, len(tracks) - 1))
        playlist = RecommendationPlaylist(
            name=f"Топ {year.review.year} года", tracks=tracks
        )
        playlist.set_current_track(index)
        self._playback.playlist_manager.set_playlist(playlist)
        await self._playback.play_track(tracks[index])

    async def play_most_at(self, index: int) -> None:
        await self._play_from_model(self._most_model, index, "Топ прослушиваний")

    async def play_least_at(self, index: int) -> None:
        await self._play_from_model(self._least_model, index, "Редкие треки")

    async def _play_from_model(
        self, model: TrackListModel, index: int, name: str
    ) -> None:
        track = model.get_track(index)
        if track is None:
            return
        tracks = model.all_tracks()
        playlist = RecommendationPlaylist(name=name, tracks=tracks)
        playlist.set_current_track(index)
        self._playback.playlist_manager.set_playlist(playlist)
        await self._playback.play_track(track)

    def set_playing_track(self, track: Track | None) -> None:
        self._most_model.set_playing_track(track)
        self._least_model.set_playing_track(track)


def _artist_cover(stat: ArtistStat) -> Track | None:
    if not stat.top_track_key:
        return None
    from quantis.services.track_builder import build_tracks_from_entries

    tracks = build_tracks_from_entries(
        [
            {
                "track_key": stat.top_track_key,
                "title": stat.top_track_title,
                "author": stat.author,
                "source": stat.top_track_source,
            }
        ]
    )
    return tracks[0] if tracks else None

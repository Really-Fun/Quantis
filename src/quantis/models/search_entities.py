"""Сущности поиска: авторы (артисты), удалённые плейлисты и общий пакет выдачи."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from quantis.models.track import Track


@dataclass(frozen=True)
class ArtistResult:
    """Найденный исполнитель/автор в одном из источников."""

    artist_id: str
    name: str
    source: str
    cover_url: str = ""
    subtitle: str = ""


@dataclass(frozen=True)
class PlaylistResult:
    """Найденный плейлист/альбом в одном из источников."""

    playlist_id: str
    title: str
    source: str
    owner_id: str = ""
    author: str = ""
    track_count: int = 0
    cover_url: str = ""


@dataclass
class SearchBundle:
    """Единая порция результатов поиска от одного источника."""

    tracks: list[Track] = field(default_factory=list)
    artists: list[ArtistResult] = field(default_factory=list)
    playlists: list[PlaylistResult] = field(default_factory=list)

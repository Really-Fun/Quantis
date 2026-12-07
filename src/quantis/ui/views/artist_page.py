"""Страница артиста: аватар, метаданные, популярные треки и похожие исполнители."""

from __future__ import annotations

import weakref
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from quantis.core.async_bridge import AsyncBridge
from quantis.models import ArtistPlaylist, ArtistResult
from quantis.ui.async_ui import schedule
from quantis.ui.fonts import app_font
from quantis.ui.playlist_actions import add_track_actions, show_add_to_playlist_menu
from quantis.ui.viewmodels.playlist_vm import PlaylistViewModel
from quantis.ui.views.playlist_page import PlaylistPage, PlaylistTrackTable
from quantis.ui.views.widgets.cover_art import gradient_for_name
from quantis.ui.views.widgets.delegate_paint_kit import paint_colors
from quantis.ui.views.widgets.elided_label import ElidedLabel
from quantis.ui.views.widgets.page_layout import PAGE_MARGINS
from quantis.ui.views.widgets.playlist_art import PlaylistArtLayer, pick_art_path
from quantis.ui.views.widgets.playlist_card import playlist_tracks_label
from quantis.ui.views.widgets.playlist_track_delegate import PlaylistTrackDelegate
from quantis.ui.views.widgets.search_cards import SLIM_SCROLLBAR_QSS

_SOURCE_NAMES = {
    "yandex": "ЯНДЕКС МУЗЫКА",
    "youtube": "YOUTUBE MUSIC",
    "soundcloud": "SOUNDCLOUD",
}


class _ArtistAvatar(QWidget):
    """Круглый аватар артиста 84×84 с мягкой обводкой или инициалом."""

    SIZE = 84

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self._pixmap = QPixmap()
        self._initial = "?"

    def set_avatar(self, path: str | None, name: str) -> None:
        self._initial = (name.strip()[:1] or "?").upper()
        self._pixmap = QPixmap()
        if path and Path(path).is_file():
            loaded = QPixmap(path)
            if not loaded.isNull():
                self._pixmap = loaded.scaled(
                    self.SIZE,
                    self.SIZE,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(1.5, 1.5, self.SIZE - 3.0, self.SIZE - 3.0)
        clip = QPainterPath()
        clip.addEllipse(rect)
        painter.setClipPath(clip)
        if not self._pixmap.isNull():
            x = (self.SIZE - self._pixmap.width()) / 2.0
            y = (self.SIZE - self._pixmap.height()) / 2.0
            painter.drawPixmap(int(x), int(y), self._pixmap)
        else:
            painter.fillPath(clip, QColor(255, 255, 255, 28))
            painter.setPen(QColor(255, 255, 255, 210))
            painter.setFont(app_font(26, QFont.Weight.Bold))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._initial)
        painter.setClipping(False)
        painter.setPen(QPen(QColor(255, 255, 255, 55), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect)
        painter.end()


class _SimilarArtistPill(QAbstractButton):
    """Стеклянная пилюля похожего артиста с круглым мини-аватаром."""

    HEIGHT = 38
    AVATAR = 26

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._name = name
        self._pixmap = QPixmap()
        self._hovered = False
        self.setText(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(self.HEIGHT)
        fm = QFontMetrics(app_font(9.5, QFont.Weight.DemiBold))
        text_w = min(190, fm.horizontalAdvance(name))
        self.setFixedWidth(max(86, 6 + self.AVATAR + 9 + text_w + 14))

    def sizeHint(self) -> QSize:
        return QSize(self.width(), self.HEIGHT)

    def set_avatar_path(self, path: str | None) -> None:
        if not path or not Path(path).is_file():
            return
        loaded = QPixmap(path)
        if not loaded.isNull():
            self._pixmap = loaded
            self.update()

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().enterEvent(event)
        self._hovered = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().leaveEvent(event)
        self._hovered = False
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        colors = paint_colors()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0

        bg = QColor(colors.bg_hover)
        bg.setAlpha(44 if self._hovered else 20)
        border = QColor(colors.accent if self._hovered else colors.border)
        border.setAlpha(135 if self._hovered else max(28, colors.border.alpha()))
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, radius, radius)

        # Круглый мини-аватар слева
        av_rect = QRectF(
            6.0, (self.HEIGHT - self.AVATAR) / 2.0, float(self.AVATAR), float(self.AVATAR)
        )
        clip = QPainterPath()
        clip.addEllipse(av_rect)
        painter.save()
        painter.setClipPath(clip)
        if not self._pixmap.isNull():
            pw, ph = float(self._pixmap.width()), float(self._pixmap.height())
            if pw > 0 and ph > 0:
                scale = max(av_rect.width() / pw, av_rect.height() / ph)
                sw, sh = pw * scale, ph * scale
                draw_rect = QRectF(
                    av_rect.center().x() - sw / 2.0,
                    av_rect.center().y() - sh / 2.0,
                    sw,
                    sh,
                )
                painter.drawPixmap(draw_rect, self._pixmap, QRectF(0, 0, pw, ph))
        else:
            c1, c2 = gradient_for_name(self._name or "A")
            grad = QLinearGradient(av_rect.topLeft(), av_rect.bottomRight())
            grad.setColorAt(0.0, c1)
            grad.setColorAt(1.0, c2)
            painter.fillPath(clip, grad)
            painter.setPen(QColor(255, 255, 255, 230))
            painter.setFont(app_font(9.0, QFont.Weight.Bold))
            painter.drawText(
                av_rect, Qt.AlignmentFlag.AlignCenter, (self._name[:1] or "?").upper()
            )
        painter.restore()

        # Имя артиста
        text_x = av_rect.right() + 9.0
        text_w = max(20.0, rect.right() - text_x - 12.0)
        font = app_font(9.5, QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(colors.title)
        elided = QFontMetrics(font).elidedText(
            self._name, Qt.TextElideMode.ElideRight, int(text_w)
        )
        painter.drawText(
            QRectF(text_x, 0.0, text_w, float(self.HEIGHT)),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            elided,
        )
        painter.end()


class ArtistPage(QWidget):
    """Отдельная страница исполнителя: популярные треки, описание и похожие артисты."""

    back_requested = Signal()
    artist_selected = Signal(object)

    COLUMN_MAX_W = 720

    def __init__(
        self,
        view_model: PlaylistViewModel,
        bridge: AsyncBridge | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._vm = view_model
        self._bridge = bridge
        self.setObjectName("artistPage")

        self.art_layer = PlaylistArtLayer()
        """Фон страницы с фото артиста; окно монтирует его под интерфейсом."""

        root = QHBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS[:3], 16)
        root.setSpacing(0)

        column = QWidget()
        column.setObjectName("playlistBody")
        column.setMaximumWidth(self.COLUMN_MAX_W)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(0)

        # ── Навигация + бейдж ────────────────────────────────────────────
        top_row = QHBoxLayout()
        top_row.setSpacing(12)
        back = QPushButton("←")
        back.setObjectName("backButton")
        back.setFixedSize(40, 40)
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        back.setToolTip("Назад")
        back.clicked.connect(self.back_requested.emit)
        top_row.addWidget(back)
        self._tag = QLabel("АРТИСТ")
        self._tag.setObjectName("playlistTag")
        top_row.addWidget(self._tag)
        top_row.addStretch()
        layout.addLayout(top_row)
        layout.addSpacing(14)

        # ── Шапка артиста: круглый аватар + имя + жанры/подписчики ──────
        hero = QHBoxLayout()
        hero.setSpacing(18)
        self._avatar = _ArtistAvatar(self)
        hero.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignTop)

        hero_text = QVBoxLayout()
        hero_text.setSpacing(4)
        self._name = ElidedLabel("—")
        self._name.setObjectName("playlistName")
        hero_text.addWidget(self._name)

        self._subtitle = QLabel("")
        self._subtitle.setObjectName("playlistCount")
        self._subtitle.setWordWrap(True)
        hero_text.addWidget(self._subtitle)

        self._desc = QLabel("")
        self._desc.setObjectName("settingsRowDesc")
        self._desc.setWordWrap(True)
        self._desc.setVisible(False)
        hero_text.addWidget(self._desc)
        hero.addLayout(hero_text, stretch=1)
        layout.addLayout(hero)
        layout.addSpacing(18)

        # ── Кнопки действий ──────────────────────────────────────────────
        actions = QHBoxLayout()
        actions.setSpacing(12)
        play = QPushButton("▶  Слушать популярное")
        play.setObjectName("heroPlay")
        play.setCursor(Qt.CursorShape.PointingHandCursor)
        play.setFixedHeight(44)
        play.clicked.connect(self._on_play_all)
        actions.addWidget(play)

        shuffle = QPushButton("⇄  Перемешать")
        shuffle.setObjectName("heroGhost")
        shuffle.setCursor(Qt.CursorShape.PointingHandCursor)
        shuffle.setFixedHeight(44)
        shuffle.clicked.connect(self._on_shuffle)
        actions.addWidget(shuffle)

        sort_button = QPushButton()
        sort_button.setObjectName("playlistSort")
        sort_button.setCursor(Qt.CursorShape.PointingHandCursor)
        sort_button.setFixedHeight(44)
        menu = QMenu(sort_button)
        vm = self._vm
        for order, label in PlaylistPage.SORT_LABELS:
            action = menu.addAction(label)
            action.triggered.connect(
                lambda checked=False, selected=order: vm.set_sort_order(selected)
            )
        sort_button.setMenu(menu)
        self._sort_button = sort_button
        actions.addWidget(sort_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addSpacing(20)

        # ── Секция популярных треков ─────────────────────────────────────
        tracks_head = QHBoxLayout()
        tracks_title = QLabel("Популярные треки")
        tracks_title.setObjectName("settingsSectionLabel")
        tracks_head.addWidget(tracks_title)
        tracks_head.addSpacing(10)
        self._count = QLabel("")
        self._count.setObjectName("playlistCount")
        tracks_head.addWidget(self._count)
        tracks_head.addStretch()
        layout.addLayout(tracks_head)
        layout.addSpacing(8)

        self._table = PlaylistTrackTable(self)
        self._table.setModel(self._vm.model)
        self._table.setItemDelegate(PlaylistTrackDelegate(self._table))
        self._table.doubleClicked.connect(self._on_play_row)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_context_menu)
        layout.addWidget(self._table, stretch=1)

        # ── Похожие артисты (скрыты, если пусто) ─────────────────────────
        self._similar_box = QWidget()
        sim_col = QVBoxLayout(self._similar_box)
        sim_col.setContentsMargins(0, 12, 0, 0)
        sim_col.setSpacing(6)
        sim_title = QLabel("Похожие исполнители")
        sim_title.setObjectName("settingsSectionLabel")
        sim_col.addWidget(sim_title)

        sim_scroll = QScrollArea()
        sim_scroll.setObjectName("similarArtistsScroll")
        sim_scroll.setWidgetResizable(True)
        sim_scroll.setFixedHeight(52)
        sim_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        sim_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sim_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        sim_scroll.setStyleSheet(SLIM_SCROLLBAR_QSS)
        self._similar_host = QWidget()
        self._similar_host.setObjectName("similarArtistsHost")
        self._similar_host.setStyleSheet(
            "QWidget#similarArtistsHost { background: transparent; }"
        )
        self._similar_row = QHBoxLayout(self._similar_host)
        self._similar_row.setContentsMargins(0, 2, 0, 6)
        self._similar_row.setSpacing(10)
        sim_scroll.setWidget(self._similar_host)
        sim_col.addWidget(sim_scroll)
        self._similar_box.setVisible(False)
        self._similar_gen = 0
        layout.addWidget(self._similar_box)

        root.addWidget(column, stretch=1)
        root.addStretch(0)

        self._vm.playlist_changed.connect(self._sync_header)
        self._vm.order_changed.connect(self._sync_sort_button)
        self._vm.covers_ready.connect(self._on_covers_ready)
        self._sync_sort_button()

    def _sync_sort_button(self) -> None:
        label = PlaylistPage.SORT_BUTTON_LABELS.get(self._vm.sort_order, "Исходный")
        self._sort_button.setText(f"Сортировка: {label}")

    def _sync_header(self) -> None:
        playlist = self._vm.playlist
        if playlist is None:
            self._name.setText("—")
            self._subtitle.setText("")
            self._desc.setVisible(False)
            self._count.setText("")
            self._similar_box.setVisible(False)
            return

        self._name.setText(playlist.name)
        self._count.setText(playlist_tracks_label(self._vm.track_count))

        if isinstance(playlist, ArtistPlaylist):
            src_label = _SOURCE_NAMES.get(playlist.source.lower(), "")
            self._tag.setText(f"АРТИСТ · {src_label}" if src_label else "АРТИСТ")
            self._subtitle.setText(playlist.subtitle or "")
            self._subtitle.setVisible(bool(playlist.subtitle))
            short_desc = playlist.description.strip()
            if len(short_desc) > 220:
                short_desc = short_desc[:217].rstrip() + "…"
            self._desc.setText(short_desc)
            self._desc.setVisible(bool(short_desc))
            self._rebuild_similar(playlist.similar_artists)
        else:
            self._tag.setText("АРТИСТ")
            self._subtitle.setVisible(False)
            self._desc.setVisible(False)
            self._similar_box.setVisible(False)

        art_path = pick_art_path(playlist)
        self._avatar.set_avatar(art_path, playlist.name)
        self.art_layer.set_art(art_path, playlist.name)

    def _rebuild_similar(self, items: tuple[object, ...]) -> None:
        self._similar_gen += 1
        gen = self._similar_gen
        while self._similar_row.count():
            child = self._similar_row.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()

        artists = [a for a in items if isinstance(a, ArtistResult)]
        if not artists:
            self._similar_box.setVisible(False)
            return

        for sim in artists:
            pill = _SimilarArtistPill(sim.name, parent=self._similar_host)
            pill.clicked.connect(
                lambda checked=False, chosen=sim: self.artist_selected.emit(chosen)
            )
            self._similar_row.addWidget(pill)
            if sim.cover_url and self._bridge is not None:
                self._load_similar_avatar(pill, sim, gen)
        self._similar_row.addStretch()
        self._similar_box.setVisible(True)

    def _load_similar_avatar(
        self, pill: _SimilarArtistPill, artist: ArtistResult, gen: int
    ) -> None:
        if self._bridge is None:
            return
        pill_ref = weakref.ref(pill)

        async def fetch() -> None:
            from quantis.services.async_finder import _download_entity_cover

            path = await _download_entity_cover(
                artist.cover_url, artist.source, f"artist_{artist.artist_id}"
            )
            if not path or gen != self._similar_gen:
                return

            def apply() -> None:
                widget = pill_ref()
                if widget is not None and gen == self._similar_gen:
                    widget.set_avatar_path(path)

            if self._bridge is not None:
                self._bridge.invoke_main(apply)

        schedule(fetch(), self._bridge)

    def _on_covers_ready(self) -> None:
        self._sync_header()
        self._table.viewport().update()

    def showEvent(self, event: QEvent) -> None:
        super().showEvent(event)
        self.art_layer.set_shown(True)
        self._table._sync_column_width()
        self._table.viewport().update()

    def hideEvent(self, event: QEvent) -> None:
        super().hideEvent(event)
        self.art_layer.set_shown(False)

    def _on_play_all(self) -> None:
        if self._bridge is not None:
            schedule(self._vm.play_all(), self._bridge)

    def _on_shuffle(self) -> None:
        if self._bridge is not None:
            schedule(self._vm.play_shuffled(), self._bridge)

    def _on_play_row(self, index) -> None:
        if self._bridge is not None:
            schedule(self._vm.play_at(index.row()), self._bridge)

    def _on_context_menu(self, pos) -> None:
        if self._bridge is None:
            return
        index = self._table.indexAt(pos)
        if not index.isValid():
            return
        track = self._vm.model.get_track(index.row())
        if track is None:
            return
        menu = QMenu(self)
        menu.setObjectName("playlistPickMenu")
        add_action = QAction("Добавить в плейлист…", menu)
        add_action.triggered.connect(
            lambda: show_add_to_playlist_menu(track, bridge=self._bridge, parent=self)
        )
        menu.addAction(add_action)
        add_track_actions(menu, track)
        menu.exec(self._table.viewport().mapToGlobal(pos))

    def set_playing_track(self, track) -> None:
        self._vm.set_playing_track(track)

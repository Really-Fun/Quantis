from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from quantis.core.async_bridge import AsyncBridge
from quantis.models import ArtistResult, PlaylistResult
from quantis.ui.async_ui import schedule
from quantis.ui.fonts import app_font
from quantis.ui.playlist_actions import show_add_to_playlist_menu
from quantis.ui.viewmodels.search_vm import SearchViewModel
from quantis.ui.views.widgets.page_layout import (
    EmptyState,
    PageTitle,
    apply_page_margins,
)
from quantis.ui.views.widgets.source_badge import paint_source_badge
from quantis.ui.views.widgets.track_card import TrackCardDelegate

_ENTITY_CARD_QSS = """
QFrame#searchEntityCard {
    background: rgba(255, 255, 255, 14);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 12px;
}
QFrame#searchEntityCard:hover {
    background: rgba(255, 255, 255, 26);
    border-color: rgba(255, 255, 255, 48);
}
QLabel#searchEntityName {
    font-size: 13px;
    font-weight: 600;
    color: #ffffff;
}
QLabel#searchEntitySub {
    font-size: 11px;
    color: rgba(255, 255, 255, 155);
}
"""


class _EntityThumb(QWidget):
    """Миниатюра карточки артиста (круг) или плейлиста (скруглённый квадрат)."""

    def __init__(
        self,
        size: int,
        *,
        circular: bool,
        source: str,
        initial: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._size = size
        self._circular = circular
        self._source = source
        self._initial = (initial.strip()[:1] or "?").upper()
        self._pixmap = QPixmap()
        self.setFixedSize(size, size)

    def set_image_path(self, path: str | None) -> None:
        if not path or not Path(path).is_file():
            return
        loaded = QPixmap(path)
        if loaded.isNull():
            return
        self._pixmap = loaded.scaled(
            self._size,
            self._size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(0, 0, self._size, self._size)
        clip = QPainterPath()
        if self._circular:
            clip.addEllipse(rect)
        else:
            clip.addRoundedRect(rect, 8, 8)
        painter.setClipPath(clip)
        if not self._pixmap.isNull():
            x = (self._size - self._pixmap.width()) / 2.0
            y = (self._size - self._pixmap.height()) / 2.0
            painter.drawPixmap(int(x), int(y), self._pixmap)
        else:
            painter.fillPath(clip, QColor(255, 255, 255, 24))
            painter.setPen(QColor(255, 255, 255, 200))
            painter.setFont(app_font(15, QFont.Weight.Bold))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._initial)
        painter.setClipping(False)
        if self._source:
            paint_source_badge(painter, rect, self._source, size=14)
        painter.end()


class _EntityCard(QFrame):
    """Кликабельная карточка артиста или плейлиста в результатах поиска."""

    clicked = Signal()

    def __init__(
        self,
        title: str,
        subtitle: str,
        *,
        source: str,
        circular: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("searchEntityCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(_ENTITY_CARD_QSS)
        self.setFixedSize(218, 66)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 12, 8)
        row.setSpacing(10)

        self.thumb = _EntityThumb(
            48, circular=circular, source=source, initial=title, parent=self
        )
        row.addWidget(self.thumb)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        name_lbl = QLabel(title)
        name_lbl.setObjectName("searchEntityName")
        name_lbl.setMaximumWidth(142)
        text_col.addWidget(name_lbl)
        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setObjectName("searchEntitySub")
            sub_lbl.setMaximumWidth(142)
            text_col.addWidget(sub_lbl)
        row.addLayout(text_col, stretch=1)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class SearchPage(QWidget):
    artist_clicked = Signal(object)
    playlist_clicked = Signal(object)
    def __init__(
        self,
        view_model: SearchViewModel,
        bridge: AsyncBridge | None = None,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._vm = view_model
        self._bridge = bridge
        self.setObjectName("searchPage")

        layout = QVBoxLayout(self)
        apply_page_margins(layout, spacing=0)

        # Без стеклянной панели вокруг: страница и есть контейнер.
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(14)
        self._title = PageTitle("Поиск", "Яндекс Музыка, YouTube и SoundCloud сразу")
        panel_layout.addWidget(self._title)

        # ── Строка поиска + кнопка расширенного режима ────────────────────
        search_row = QHBoxLayout()
        search_row.setSpacing(8)

        self._query = QLineEdit()
        self._query.setObjectName("searchInput")
        self._query.setPlaceholderText("Трек, артист, альбом или ссылка…")
        self._query.setClearButtonEnabled(True)
        self._query.textChanged.connect(self._vm.search)
        self._query.returnPressed.connect(self._trigger_search)
        search_row.addWidget(self._query, stretch=1)
        # Запрос вводят в шапке окна (set_query); своё поле — только хранилище.
        self._query.hide()

        self._advanced_toggle = QToolButton()
        self._advanced_toggle.setObjectName("advancedToggle")
        self._advanced_toggle.setText("Расширенный")
        self._advanced_toggle.setCheckable(True)
        self._advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._advanced_toggle.toggled.connect(self._on_advanced_toggled)

        # ── Фильтры-источники ─────────────────────────────────────────────
        filters = QHBoxLayout()
        filters.setSpacing(8)
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        for key, label in (
            ("all", "Все"),
            ("yandex", "Яндекс"),
            ("youtube", "YouTube"),
            ("soundcloud", "SoundCloud"),
        ):
            chip = QToolButton()
            chip.setObjectName("sourceFilterChip")
            chip.setText(label)
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setProperty("filterKey", key)
            if key == "all":
                chip.setChecked(True)
            self._filter_group.addButton(chip)
            filters.addWidget(chip)
            chip.clicked.connect(
                lambda checked=False, k=key: self._vm.set_source_filter(k)
            )
        filters.addStretch()
        filters.addLayout(search_row)  # скрытое поле запроса
        filters.addWidget(self._advanced_toggle)
        panel_layout.addLayout(filters)

        # ── Переключатель типа выдачи (Всё / Треки / Авторы / Плейлисты) ─
        self._kind_filter = "all"
        kind_row = QHBoxLayout()
        kind_row.setSpacing(8)
        self._kind_group = QButtonGroup(self)
        self._kind_group.setExclusive(True)
        for key, label in (
            ("all", "Всё"),
            ("tracks", "Треки"),
            ("artists", "Авторы"),
            ("playlists", "Плейлисты"),
        ):
            chip = QToolButton()
            chip.setObjectName("sourceFilterChip")
            chip.setText(label)
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setProperty("kindKey", key)
            if key == "all":
                chip.setChecked(True)
            self._kind_group.addButton(chip)
            kind_row.addWidget(chip)
            chip.clicked.connect(
                lambda checked=False, k=key: self._set_kind_filter(k)
            )
        kind_row.addStretch()
        panel_layout.addLayout(kind_row)

        # ── Панель расширенного поиска (скрыта по умолчанию) ───────────────
        self._advanced_panel = self._build_advanced_panel()
        self._advanced_panel.setVisible(False)
        panel_layout.addWidget(self._advanced_panel)

        # ── Статус ────────────────────────────────────────────────────────
        self._status = QLabel("")
        self._status.setObjectName("searchStatus")
        panel_layout.addWidget(self._status)

        # ── Полки «Авторы» и «Плейлисты» над треками ──────────────────────
        self._artists_section, self._artists_row = self._build_entity_shelf("Авторы")
        panel_layout.addWidget(self._artists_section)

        self._playlists_section, self._playlists_row = self._build_entity_shelf(
            "Плейлисты"
        )
        panel_layout.addWidget(self._playlists_section)
        self._cover_gen = 0

        # ── Список результатов ─────────────────────────────────────────────
        self._list = QTableView()
        self._list.setObjectName("trackList")
        self._list.setModel(self._vm.model)
        self._list.verticalHeader().hide()
        self._list.horizontalHeader().hide()
        self._list.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self._list.verticalHeader().setDefaultSectionSize(TrackCardDelegate.CARD_HEIGHT)
        self._list.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._list.setShowGrid(False)
        self._list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list.setItemDelegate(
            TrackCardDelegate(self._list, on_download=self._on_download)
        )
        self._list.setMouseTracking(True)
        self._list.viewport().setMouseTracking(True)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        self._list.doubleClicked.connect(self._on_play_index)
        panel_layout.addWidget(self._list, stretch=1)

        # Пустая выдача — не пустая панель: подсказка, что сюда вводить.
        self._empty = EmptyState(
            "search.svg",
            "Что послушаем?",
            "Напиши название или артиста в поле сверху — или вставь ссылку "
            "на YouTube, Яндекс Музыку или SoundCloud.",
        )
        panel_layout.addWidget(self._empty, stretch=1)
        self._loading = False
        self._searched = False  # был ли поиск по текущему тексту

        layout.addWidget(panel, stretch=1)

        self._vm.loading_changed.connect(self._on_loading)
        self._vm.error_occurred.connect(self._on_error)
        self._vm.results_changed.connect(self._on_results)
        self._vm.status_message.connect(self._status.setText)
        self._query.textChanged.connect(self._on_query_edited)
        self._sync_empty()

    # ──────────────────────────────────────────────────────────────────────
    # Построение панели расширенного поиска
    # ──────────────────────────────────────────────────────────────────────
    def _build_advanced_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("advancedPanel")

        grid = QGridLayout(panel)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        title = QLabel("Расширенный поиск")
        title.setObjectName("advancedTitle")
        grid.addWidget(title, 0, 0, 1, 3)

        self._adv_url = QLineEdit()
        self._adv_url.setPlaceholderText(
            "Ссылка на трек (YouTube, Yandex Music или SoundCloud)"
        )
        self._adv_url.setObjectName("advancedField")

        self._adv_track_id = QLineEdit()
        self._adv_track_id.setPlaceholderText("ID трека")
        self._adv_track_id.setObjectName("advancedField")

        self._adv_source = QComboBox()
        self._adv_source.setObjectName("advancedSort")
        self._adv_source.addItem("Яндекс", "yandex")
        self._adv_source.addItem("YouTube", "youtube")
        self._adv_source.addItem("SoundCloud", "soundcloud")

        grid.addWidget(self._labeled("Ссылка", self._adv_url), 1, 0, 1, 3)
        grid.addWidget(self._labeled("ID трека", self._adv_track_id), 2, 0)
        grid.addWidget(self._labeled("Источник", self._adv_source), 2, 1, 1, 2)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch()

        reset_btn = QPushButton("Сбросить")
        reset_btn.setObjectName("advancedReset")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._reset_advanced)
        buttons.addWidget(reset_btn)

        apply_btn = QPushButton("Найти")
        apply_btn.setObjectName("advancedApply")
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(self._run_advanced_search)
        buttons.addWidget(apply_btn)

        grid.addLayout(buttons, 3, 0, 1, 3)

        for field in (self._adv_url, self._adv_track_id):
            field.returnPressed.connect(self._run_advanced_search)

        return panel

    @staticmethod
    def _labeled(text: str, widget: QWidget) -> QWidget:
        container = QWidget()
        box = QVBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        label = QLabel(text)
        label.setObjectName("advancedFieldLabel")
        box.addWidget(label)
        box.addWidget(widget)
        return container

    # ──────────────────────────────────────────────────────────────────────
    # Логика расширенного поиска
    # ──────────────────────────────────────────────────────────────────────
    def _on_advanced_toggled(self, checked: bool) -> None:
        self._advanced_panel.setVisible(checked)
        if checked:
            self._adv_url.setFocus(Qt.FocusReason.OtherFocusReason)

    def _reset_advanced(self) -> None:
        self._adv_url.clear()
        self._adv_track_id.clear()
        self._adv_source.setCurrentIndex(0)

    def _collect_advanced_filters(self) -> dict:
        return {
            "url": self._adv_url.text().strip() or None,
            "track_id": self._adv_track_id.text().strip() or None,
            "source": self._adv_source.currentData(),
        }

    def _run_advanced_search(self) -> None:
        filters = self._collect_advanced_filters()
        result = self._vm.search_advanced(**filters)
        # search_advanced может быть корутиной — тогда планируем через bridge
        if result is not None and self._bridge is not None:
            schedule(result, self._bridge)

    def _trigger_search(self) -> None:
        if self._advanced_toggle.isChecked():
            self._run_advanced_search()
        else:
            self._vm.search_now()

    # ──────────────────────────────────────────────────────────────────────
    # События окна / модели
    # ──────────────────────────────────────────────────────────────────────
    def set_query(self, text: str, *, submit: bool = False) -> None:
        """Запрос из поля в шапке окна."""
        if self._query.text() != text:
            self._query.setText(text)  # textChanged → поиск с задержкой
        if submit and text.strip():
            if self._advanced_toggle.isChecked():
                self._advanced_toggle.setChecked(False)
            self._vm.search_now()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._query.isVisible():
            self._query.setFocus(Qt.FocusReason.OtherFocusReason)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._list.doItemsLayout()

    def _on_loading(self, loading: bool) -> None:
        if loading and not self._status.text():
            self._status.setText("Ищем…")
        self._loading = loading
        if loading:
            self._searched = True
        self._sync_empty()

    def _on_query_edited(self, text: str) -> None:
        if not text.strip():
            self._searched = False
        self._sync_empty()

    @staticmethod
    def _build_entity_shelf(title: str) -> tuple[QWidget, QHBoxLayout]:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 4)
        col.setSpacing(6)
        heading = QLabel(title)
        heading.setObjectName("settingsSectionLabel")
        col.addWidget(heading)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(78)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")

        inner = QWidget()
        inner.setObjectName("searchShelfHost")
        inner.setStyleSheet("QWidget#searchShelfHost { background: transparent; }")
        row = QHBoxLayout(inner)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        scroll.setWidget(inner)
        col.addWidget(scroll)
        box.setVisible(False)
        return box, row

    def _set_kind_filter(self, kind: str) -> None:
        if self._kind_filter == kind:
            return
        self._kind_filter = kind
        self._sync_empty()

    @staticmethod
    def _clear_layout(layout: QHBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _rebuild_entity_shelves(self) -> None:
        self._cover_gen += 1
        gen = self._cover_gen
        self._clear_layout(self._artists_row)
        self._clear_layout(self._playlists_row)

        artists: list[ArtistResult] = list(getattr(self._vm, "artists", []) or [])
        playlists: list[PlaylistResult] = list(getattr(self._vm, "playlists", []) or [])

        for artist in artists:
            card = _EntityCard(
                artist.name,
                artist.subtitle or artist.source,
                source=artist.source,
                circular=True,
                parent=self._artists_section,
            )
            card.clicked.connect(
                lambda chosen=artist: self.artist_clicked.emit(chosen)
            )
            self._artists_row.addWidget(card)
            if artist.cover_url:
                self._load_card_cover(
                    card.thumb,
                    artist.cover_url,
                    artist.source,
                    f"artist_{artist.artist_id}",
                    gen,
                )
        if artists:
            self._artists_row.addStretch()

        for pl in playlists:
            parts = []
            if pl.author:
                parts.append(pl.author)
            if pl.track_count > 0:
                parts.append(f"{pl.track_count} треков")
            subtitle = " · ".join(parts) or pl.source
            card = _EntityCard(
                pl.title,
                subtitle,
                source=pl.source,
                circular=False,
                parent=self._playlists_section,
            )
            card.clicked.connect(
                lambda chosen=pl: self.playlist_clicked.emit(chosen)
            )
            self._playlists_row.addWidget(card)
            if pl.cover_url:
                self._load_card_cover(
                    card.thumb,
                    pl.cover_url,
                    pl.source,
                    f"playlist_{pl.playlist_id}",
                    gen,
                )
        if playlists:
            self._playlists_row.addStretch()

    def _load_card_cover(
        self,
        thumb: _EntityThumb,
        url: str,
        source: str,
        entity_id: str,
        gen: int,
    ) -> None:
        if self._bridge is None:
            return
        import weakref

        thumb_ref = weakref.ref(thumb)

        async def fetch() -> None:
            from quantis.services.async_finder import _download_entity_cover

            path = await _download_entity_cover(url, source, entity_id)
            if not path or gen != self._cover_gen:
                return

            def apply() -> None:
                widget = thumb_ref()
                if widget is not None and gen == self._cover_gen:
                    widget.set_image_path(path)

            if self._bridge is not None:
                self._bridge.invoke_main(apply)

        schedule(fetch(), self._bridge)

    def _sync_empty(self) -> None:
        artists = list(getattr(self._vm, "artists", []) or [])
        playlists = list(getattr(self._vm, "playlists", []) or [])
        has_tracks = self._vm.model.rowCount() > 0
        has_artists = len(artists) > 0
        has_playlists = len(playlists) > 0

        kind = self._kind_filter
        show_artists = has_artists and kind in ("all", "artists")
        show_playlists = has_playlists and kind in ("all", "playlists")
        show_tracks = has_tracks and kind in ("all", "tracks")

        has_any = show_tracks or show_artists or show_playlists
        show_empty = not has_any and not self._loading
        if show_empty:
            nothing = self._searched and bool(self._query.text().strip())
            self._empty.set_title("Ничего не нашлось" if nothing else "Что послушаем?")
            self._empty.set_text(
                "Попробуй другой запрос, вкладку или источник."
                if nothing
                else "Напиши название, артиста или плейлист в поле сверху — или "
                "вставь ссылку на YouTube, Яндекс Музыку или SoundCloud."
            )
        self._artists_section.setVisible(show_artists)
        self._playlists_section.setVisible(show_playlists)
        self._empty.setVisible(show_empty)
        self._list.setVisible(show_tracks)

    def _on_error(self, message: str) -> None:
        self._status.setText(message)

    def _on_results(self) -> None:
        self._rebuild_entity_shelves()
        self._sync_empty()
        self._list.scheduleDelayedItemsLayout()
        self._list.viewport().update()

    def _on_play_index(self, index) -> None:
        if self._bridge is not None:
            schedule(self._vm.play_track_at(index.row()), self._bridge)

    def _on_download(self, row: int) -> None:
        if self._bridge is not None:
            schedule(self._vm.download_track_at(row), self._bridge)

    def _on_context_menu(self, pos) -> None:
        if self._bridge is None:
            return
        index = self._list.indexAt(pos)
        if not index.isValid():
            return
        track = self._vm.model.get_track(index.row())
        if track is None:
            return
        show_add_to_playlist_menu(
            track,
            bridge=self._bridge,
            parent=self,
        )

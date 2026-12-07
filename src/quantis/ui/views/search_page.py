from __future__ import annotations

import weakref

from PySide6.QtCore import Qt, Signal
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
from quantis.ui.playlist_actions import show_add_to_playlist_menu
from quantis.ui.viewmodels.search_vm import SearchViewModel
from quantis.ui.views.widgets.page_layout import (
    EmptyState,
    PageTitle,
    apply_page_margins,
)
from quantis.ui.views.widgets.playlist_card import wrap_column_count
from quantis.ui.views.widgets.search_cards import (
    SLIM_SCROLLBAR_QSS,
    CompactEntityCard,
    GridEntityCard,
    SearchKindTab,
    source_display_name,
)
from quantis.ui.views.widgets.track_card import TrackCardDelegate

_PREVIEW_LIMIT = 6  # во вкладке «Всё»: по 2 с каждой платформы (2 YT + 2 YM + 2 SC)

_SEE_ALL_QSS = """
QPushButton#searchSeeAll {
    background: transparent;
    border: none;
    color: rgba(185, 195, 220, 190);
    font-size: 12px;
    font-weight: 600;
    padding: 2px 6px;
}
QPushButton#searchSeeAll:hover {
    color: #ffffff;
}
"""


def _artist_subtitle(artist: ArtistResult) -> str:
    sub = (artist.subtitle or "").strip()
    src = source_display_name(artist.source)
    if not sub or sub.lower() == artist.source.lower():
        return src
    return sub


def _playlist_subtitle(pl: PlaylistResult) -> str:
    parts: list[str] = []
    author = (pl.author or "").strip()
    if author and author.lower() not in ("youtube", "yandex", "soundcloud"):
        parts.append(author)
    if pl.track_count > 0:
        parts.append(f"{pl.track_count} треков")
    if not parts:
        parts.append(source_display_name(pl.source))
    return " · ".join(parts)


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

        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(12)
        self._title = PageTitle("Поиск", "Яндекс Музыка, YouTube и SoundCloud сразу")
        panel_layout.addWidget(self._title)

        # Скрытое поле-хранилище запроса (ввод идёт из шапки окна через set_query)
        self._query = QLineEdit()
        self._query.setObjectName("searchInput")
        self._query.setPlaceholderText("Трек, артист, альбом или ссылка…")
        self._query.setClearButtonEnabled(True)
        self._query.textChanged.connect(self._vm.search)
        self._query.returnPressed.connect(self._trigger_search)
        self._query.hide()

        # ── Единая строка навигации: вкладки слева, источники и расширенный справа
        nav_row = QHBoxLayout()
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSpacing(6)

        self._kind_filter = "all"
        self._kind_group = QButtonGroup(self)
        self._kind_group.setExclusive(True)
        self._kind_tabs: dict[str, SearchKindTab] = {}
        for key, label in (
            ("all", "Всё"),
            ("tracks", "Треки"),
            ("artists", "Авторы"),
            ("playlists", "Плейлисты"),
        ):
            tab = SearchKindTab(label, key, parent=self)
            if key == "all":
                tab.setChecked(True)
            self._kind_group.addButton(tab)
            self._kind_tabs[key] = tab
            nav_row.addWidget(tab)
            tab.clicked.connect(
                lambda checked=False, k=key: self._set_kind_filter(k)
            )

        nav_row.addStretch(1)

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
            nav_row.addWidget(chip)
            chip.clicked.connect(
                lambda checked=False, k=key: self._vm.set_source_filter(k)
            )

        self._advanced_toggle = QToolButton()
        self._advanced_toggle.setObjectName("advancedToggle")
        self._advanced_toggle.setText("По ссылке")
        self._advanced_toggle.setCheckable(True)
        self._advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._advanced_toggle.toggled.connect(self._on_advanced_toggled)
        nav_row.addWidget(self._query)
        nav_row.addWidget(self._advanced_toggle)
        panel_layout.addLayout(nav_row)

        # ── Панель расширенного поиска (скрыта по умолчанию) ───────────────
        self._advanced_panel = self._build_advanced_panel()
        self._advanced_panel.setVisible(False)
        panel_layout.addWidget(self._advanced_panel)

        # ── Статус ────────────────────────────────────────────────────────
        self._status = QLabel("")
        self._status.setObjectName("searchStatus")
        panel_layout.addWidget(self._status)

        # ── Компактные полки для вкладки «Всё» (без скроллбаров!) ─────────
        (
            self._artists_section,
            self._artists_grid,
            self._artists_see_all,
        ) = self._build_preview_shelf("Авторы", lambda: self._switch_to_tab("artists"))
        panel_layout.addWidget(self._artists_section)

        (
            self._playlists_section,
            self._playlists_grid,
            self._playlists_see_all,
        ) = self._build_preview_shelf(
            "Плейлисты", lambda: self._switch_to_tab("playlists")
        )
        panel_layout.addWidget(self._playlists_section)

        # Заголовок «Треки» во вкладке «Всё» (показывается, когда сверху есть полки)
        self._tracks_header = QWidget()
        th_row = QHBoxLayout(self._tracks_header)
        th_row.setContentsMargins(0, 4, 0, 0)
        th_row.setSpacing(8)
        th_label = QLabel("Треки")
        th_label.setObjectName("settingsSectionLabel")
        th_row.addWidget(th_label)
        th_row.addStretch()
        self._tracks_see_all = QPushButton("Все треки →")
        self._tracks_see_all.setObjectName("searchSeeAll")
        self._tracks_see_all.setStyleSheet(_SEE_ALL_QSS)
        self._tracks_see_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tracks_see_all.clicked.connect(lambda: self._switch_to_tab("tracks"))
        th_row.addWidget(self._tracks_see_all)
        self._tracks_header.setVisible(False)
        panel_layout.addWidget(self._tracks_header)

        # ── Сетка для вкладок «Авторы» и «Плейлисты» (прокручиваемая) ────
        self._entity_grid_scroll = QScrollArea()
        self._entity_grid_scroll.setObjectName("searchGridScroll")
        self._entity_grid_scroll.setWidgetResizable(True)
        self._entity_grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._entity_grid_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._entity_grid_scroll.setStyleSheet(SLIM_SCROLLBAR_QSS)
        self._entity_grid_host = QWidget()
        self._entity_grid_host.setObjectName("searchShelfHost")
        self._entity_grid_host.setStyleSheet(
            "QWidget#searchShelfHost { background: transparent; }"
        )
        self._entity_grid_layout = QGridLayout(self._entity_grid_host)
        self._entity_grid_layout.setContentsMargins(0, 4, 8, 16)
        self._entity_grid_layout.setHorizontalSpacing(14)
        self._entity_grid_layout.setVerticalSpacing(14)
        self._entity_grid_layout.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )
        self._entity_grid_scroll.setWidget(self._entity_grid_host)
        self._entity_grid_scroll.setVisible(False)
        panel_layout.addWidget(self._entity_grid_scroll, stretch=1)

        # ── Список треков ─────────────────────────────────────────────────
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

        # ── Пустое состояние ──────────────────────────────────────────────
        self._empty = EmptyState(
            "search.svg",
            "Что послушаем?",
            "Напиши название, артиста или плейлист в поле сверху — или вставь "
            "ссылку на YouTube, Яндекс Музыку или SoundCloud.",
        )
        panel_layout.addWidget(self._empty, stretch=1)
        self._loading = False
        self._searched = False
        self._cover_gen = 0
        self._preview_artist_cards: list[CompactEntityCard] = []
        self._preview_playlist_cards: list[CompactEntityCard] = []
        self._grid_cards: list[GridEntityCard] = []
        self._last_grid_cols = 0
        self._last_preview_cols = 0

        layout.addWidget(panel, stretch=1)

        self._vm.loading_changed.connect(self._on_loading)
        self._vm.error_occurred.connect(self._on_error)
        self._vm.results_changed.connect(self._on_results)
        self._vm.status_message.connect(self._status.setText)
        self._query.textChanged.connect(self._on_query_edited)
        self._sync_empty()

    # ──────────────────────────────────────────────────────────────────────
    # Построение секций
    # ──────────────────────────────────────────────────────────────────────
    @staticmethod
    def _build_preview_shelf(
        title: str, on_see_all
    ) -> tuple[QWidget, QGridLayout, QPushButton]:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 2, 0, 2)
        col.setSpacing(8)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        heading = QLabel(title)
        heading.setObjectName("settingsSectionLabel")
        head.addWidget(heading)
        head.addStretch()

        see_all = QPushButton("Показать все →")
        see_all.setObjectName("searchSeeAll")
        see_all.setStyleSheet(_SEE_ALL_QSS)
        see_all.setCursor(Qt.CursorShape.PointingHandCursor)
        see_all.clicked.connect(on_see_all)
        head.addWidget(see_all)
        col.addLayout(head)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        col.addLayout(grid)

        box.setVisible(False)
        return box, grid, see_all

    def _build_advanced_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("advancedPanel")

        grid = QGridLayout(panel)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        title = QLabel("Поиск по ссылке или ID")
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
    # Логика расширенного поиска и вкладок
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
        if result is not None and self._bridge is not None:
            schedule(result, self._bridge)

    def _trigger_search(self) -> None:
        if self._advanced_toggle.isChecked():
            self._run_advanced_search()
        else:
            self._vm.search_now()

    def _switch_to_tab(self, kind: str) -> None:
        tab = self._kind_tabs.get(kind)
        if tab is not None:
            tab.setChecked(True)
        self._set_kind_filter(kind)

    def _set_kind_filter(self, kind: str) -> None:
        if self._kind_filter == kind:
            return
        self._kind_filter = kind
        if kind in ("artists", "playlists"):
            self._rebuild_entity_grid()
        self._sync_empty()

    # ──────────────────────────────────────────────────────────────────────
    # Наполнение карточек (превью 2+2+2 в «Всё» и полная сетка во вкладках)
    # ──────────────────────────────────────────────────────────────────────
    @staticmethod
    def _clear_grid(grid: QGridLayout) -> None:
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _preview_columns(self) -> int:
        # На широком экране 6 карточек в 1 чистый ряд; на узком — 3×2.
        available = max(self.width() - 64, 600)
        return 6 if available >= 1060 else 3

    def _layout_preview_cards(
        self, grid: QGridLayout, cards: list[CompactEntityCard]
    ) -> None:
        cols = self._preview_columns()
        self._last_preview_cols = cols
        while grid.count():
            grid.takeAt(0)
        for idx, card in enumerate(cards):
            grid.addWidget(card, idx // cols, idx % cols)
        for col in range(cols):
            grid.setColumnStretch(col, 1)

    def _rebuild_entity_shelves(self) -> None:
        self._cover_gen += 1
        gen = self._cover_gen

        self._clear_grid(self._artists_grid)
        self._clear_grid(self._playlists_grid)
        self._preview_artist_cards.clear()
        self._preview_playlist_cards.clear()

        artists: list[ArtistResult] = list(getattr(self._vm, "artists", []) or [])
        playlists: list[PlaylistResult] = list(getattr(self._vm, "playlists", []) or [])

        # Во вкладке «Всё» — ровно до 6 (2 YouTube + 2 Яндекс + 2 SoundCloud)
        for artist in artists[:_PREVIEW_LIMIT]:
            card = CompactEntityCard(
                artist.name,
                _artist_subtitle(artist),
                source=artist.source,
                circular=True,
                parent=self._artists_section,
            )
            card.clicked.connect(
                lambda chosen=artist: self.artist_clicked.emit(chosen)
            )
            self._preview_artist_cards.append(card)
            if artist.cover_url:
                self._load_card_cover(
                    card,
                    artist.cover_url,
                    artist.source,
                    f"artist_{artist.artist_id}",
                    gen,
                )
        self._layout_preview_cards(self._artists_grid, self._preview_artist_cards)
        self._artists_see_all.setText(f"Показать всех ({len(artists)}) →")
        self._artists_see_all.setVisible(len(artists) > len(self._preview_artist_cards))

        for pl in playlists[:_PREVIEW_LIMIT]:
            card = CompactEntityCard(
                pl.title,
                _playlist_subtitle(pl),
                source=pl.source,
                circular=False,
                parent=self._playlists_section,
            )
            card.clicked.connect(
                lambda chosen=pl: self.playlist_clicked.emit(chosen)
            )
            self._preview_playlist_cards.append(card)
            if pl.cover_url:
                self._load_card_cover(
                    card,
                    pl.cover_url,
                    pl.source,
                    f"playlist_{pl.playlist_id}",
                    gen,
                )
        self._layout_preview_cards(self._playlists_grid, self._preview_playlist_cards)
        self._playlists_see_all.setText(f"Показать все ({len(playlists)}) →")
        self._playlists_see_all.setVisible(
            len(playlists) > len(self._preview_playlist_cards)
        )

        if self._kind_filter in ("artists", "playlists"):
            self._rebuild_entity_grid(gen=gen)

    def _rebuild_entity_grid(self, *, gen: int | None = None) -> None:
        if gen is None:
            self._cover_gen += 1
            gen = self._cover_gen
        self._clear_grid(self._entity_grid_layout)
        self._grid_cards.clear()

        if self._kind_filter == "artists":
            items = list(getattr(self._vm, "artists", []) or [])
            for artist in items:
                card = GridEntityCard(
                    artist.name,
                    _artist_subtitle(artist),
                    source=artist.source,
                    circular=True,
                    parent=self._entity_grid_host,
                )
                card.clicked.connect(
                    lambda chosen=artist: self.artist_clicked.emit(chosen)
                )
                self._grid_cards.append(card)
                if artist.cover_url:
                    self._load_card_cover(
                        card,
                        artist.cover_url,
                        artist.source,
                        f"artist_{artist.artist_id}",
                        gen,
                    )
        elif self._kind_filter == "playlists":
            items_pl = list(getattr(self._vm, "playlists", []) or [])
            for pl in items_pl:
                card = GridEntityCard(
                    pl.title,
                    _playlist_subtitle(pl),
                    source=pl.source,
                    circular=False,
                    parent=self._entity_grid_host,
                )
                card.clicked.connect(
                    lambda chosen=pl: self.playlist_clicked.emit(chosen)
                )
                self._grid_cards.append(card)
                if pl.cover_url:
                    self._load_card_cover(
                        card,
                        pl.cover_url,
                        pl.source,
                        f"playlist_{pl.playlist_id}",
                        gen,
                    )
        self._relayout_entity_grid()

    def _relayout_entity_grid(self) -> None:
        if not self._grid_cards:
            return
        viewport_w = max(
            self._entity_grid_scroll.viewport().width(),
            self.width() - 64,
            GridEntityCard.CARD_W,
        )
        cols = wrap_column_count(
            viewport_w, GridEntityCard.CARD_W, 14, len(self._grid_cards)
        )
        self._last_grid_cols = cols
        while self._entity_grid_layout.count():
            self._entity_grid_layout.takeAt(0)
        for idx, card in enumerate(self._grid_cards):
            self._entity_grid_layout.addWidget(card, idx // cols, idx % cols)

    def _load_card_cover(
        self,
        card: CompactEntityCard | GridEntityCard,
        url: str,
        source: str,
        entity_id: str,
        gen: int,
    ) -> None:
        if self._bridge is None:
            return
        card_ref = weakref.ref(card)

        async def fetch() -> None:
            from quantis.services.async_finder import _download_entity_cover

            path = await _download_entity_cover(url, source, entity_id)
            if not path or gen != self._cover_gen:
                return

            def apply() -> None:
                widget = card_ref()
                if widget is not None and gen == self._cover_gen:
                    widget.set_image_path(path)

            if self._bridge is not None:
                self._bridge.invoke_main(apply)

        schedule(fetch(), self._bridge)

    # ──────────────────────────────────────────────────────────────────────
    # События окна / модели
    # ──────────────────────────────────────────────────────────────────────
    def set_query(self, text: str, *, submit: bool = False) -> None:
        """Запрос из поля в шапке окна."""
        if self._query.text() != text:
            self._query.setText(text)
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
        if self._preview_artist_cards or self._preview_playlist_cards:
            if self._preview_columns() != self._last_preview_cols:
                self._layout_preview_cards(
                    self._artists_grid, self._preview_artist_cards
                )
                self._layout_preview_cards(
                    self._playlists_grid, self._preview_playlist_cards
                )
        if self._grid_cards and self._entity_grid_scroll.isVisible():
            self._relayout_entity_grid()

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

    def _sync_tab_counts(
        self, tracks_n: int, artists_n: int, playlists_n: int
    ) -> None:
        self._kind_tabs["tracks"].set_count(tracks_n or None)
        self._kind_tabs["artists"].set_count(artists_n or None)
        self._kind_tabs["playlists"].set_count(playlists_n or None)

    def _sync_empty(self) -> None:
        artists = list(getattr(self._vm, "artists", []) or [])
        playlists = list(getattr(self._vm, "playlists", []) or [])
        tracks_n = self._vm.model.rowCount()
        artists_n = len(artists)
        playlists_n = len(playlists)
        self._sync_tab_counts(tracks_n, artists_n, playlists_n)

        kind = self._kind_filter
        show_preview_artists = kind == "all" and artists_n > 0
        show_preview_playlists = kind == "all" and playlists_n > 0
        show_tracks = kind in ("all", "tracks") and tracks_n > 0
        show_tracks_head = (
            kind == "all"
            and tracks_n > 0
            and (show_preview_artists or show_preview_playlists)
        )
        show_entity_grid = (kind == "artists" and artists_n > 0) or (
            kind == "playlists" and playlists_n > 0
        )

        has_any = (
            show_tracks
            or show_preview_artists
            or show_preview_playlists
            or show_entity_grid
        )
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

        self._artists_section.setVisible(show_preview_artists)
        self._playlists_section.setVisible(show_preview_playlists)
        self._tracks_header.setVisible(show_tracks_head)
        self._tracks_see_all.setText(f"Все треки ({tracks_n}) →")
        self._entity_grid_scroll.setVisible(show_entity_grid)
        self._list.setVisible(show_tracks)
        self._empty.setVisible(show_empty)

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

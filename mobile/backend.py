"""Контроллер для QML: поиск, очередь, воспроизведение, аккаунт.

Интерфейс (qml/) только показывает свойства и зовёт слоты; вся работа —
здесь и в sources.py / stream_proxy.py / android_media.py. Сеть — в пуле
потоков (Job), результат возвращается в главный поток сигналом.
"""

from __future__ import annotations

import json
import logging
import random
import time
import traceback
import wave
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

import art
import lyrics
import net_proxy
import offline
import share_links
import sources
import wave_mixer
import youtube_recs
from android_media import (
    LIKE,
    NEXT,
    PAUSE,
    PLAY,
    PREV,
    REPEAT,
    SEEK_BASE,
    MediaControls,
)
from playback_features import PlaybackFeatures
from prefetch import Prefetch
from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QRunnable,
    QSettings,
    QStandardPaths,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from search_flow import SearchFlow
from sources import SOUNDCLOUD, YANDEX, YOUTUBE, Result
from stream_proxy import StreamProxy

log = logging.getLogger(__name__)

TOKEN_KEY = "yandex/token"
SOURCE_KEY = "search/source"
HISTORY_KEY = "library/history"
LIKES_KEY = "library/likes"
QUERIES_KEY = "search/recent"
# Кэш медиатеки Яндекса: показываем сразу, обновляем в фоне.
YANDEX_LIKED_KEY = "yandex/liked"
YANDEX_PLAYLISTS_KEY = "yandex/playlists"
LIBRARY_REFRESH_S = 300
PLAYLISTS_KEY = "library/playlists"  # свои плейлисты на телефоне
HOME_CHART_KEY = "home/chart"
HOME_RELEASES_KEY = "home/releases"
ONBOARDED_KEY = "app/onboarded"  # приветствие пройдено
MOTION_KEY = "ui/motion"  # живой интерфейс: аврора, пластинка
SMART_CACHE_MB_KEY = "offline/smart_cache_mb"  # лимит умного автокэша (0 = выкл)
AUTO_CACHE_LIKED_WIFI_KEY = "offline/auto_cache_liked_wifi"  # автокэш «Любимого» по Wi-Fi
SMART_CACHE_AFTER_MS = 15_000  # автокэшируем трек после 15 с прослушивания
AUTO_FALLBACK_KEY = "playback/auto_fallback_youtube"  # автозамена на YouTube
EQ_ENABLED_KEY = "audio/eq_enabled"  # эквалайзер включён
EQ_PRESET_KEY = "audio/eq_preset"  # -1 = свой, 0 = обычный, 1..5 = пресеты
EQ_BANDS_KEY = "audio/eq_bands"  # 5 полос в дБ (-10..+10)
EQ_BASS_KEY = "audio/eq_bass"  # усиление баса 0..100%

# Пресеты: id -> (название, [60 Гц, 230 Гц, 910 Гц, 3.6 кГц, 14 кГц] в дБ, бас %)
EQ_PRESETS: dict[int, tuple[str, list[int], int]] = {
    0: ("Обычный", [0, 0, 0, 0, 0], 0),
    1: ("Бас", [5, 3, 0, 1, 1], 45),
    2: ("Вокал", [-2, 1, 4, 3, 1], 0),
    3: ("Ночной", [-3, -1, 2, 1, -3], 0),
    4: ("Электроника", [5, 2, -1, 3, 4], 35),
    5: ("Рок", [4, 2, -2, 3, 4], 20),
}
# Подпись источника в плашке шторки.
SOURCE_LABELS = {YANDEX: "Яндекс Музыка", YOUTUBE: "YouTube", SOUNDCLOUD: "SoundCloud"}
HOME_REFRESH_S = 1800
COLLECTIONS_LIMIT = 40
HISTORY_LIMIT = 30
QUERIES_LIMIT = 8
STREAM_RETRIES = 5  # повторов после обрыва сети, пока буфер прокси ждёт её
STREAM_RETRY_MS = 2000
EARLY_END_MS = 5000  # «конец» раньше длины трека на столько — это обрыв
WAVE_RECENT_KEY = "wave/recent"
RECS_HIDDEN_KEY = "youtube/hidden"
RECS_RETRY_S = 300  # не удалось — сама пробует не чаще раза в 5 минут
SEARCH_CACHE_S = 300  # повтор того же запроса за 5 минут — без сети
SEARCH_CACHE_LIMIT = 30
REPEAT_OFF, REPEAT_ALL, REPEAT_ONE = 0, 1, 2


def playback_data_dir() -> Path:
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Job(QRunnable):
    """Функция в пуле потоков: сеть не должна держать интерфейс."""

    def __init__(self, fn, *args) -> None:
        super().__init__()
        self.signals = _Signals()
        self._fn = fn
        self._args = args

    def run(self) -> None:
        try:
            result = self._fn(*self._args)
        except Exception as exc:
            traceback.print_exc()
            self._emit(self.signals.failed, str(exc) or type(exc).__name__)
            return
        self._emit(self.signals.done, result)

    @staticmethod
    def _emit(signal, value) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            pass  # приложение закрылось, пока задача шла: ответ некому


class TrackModel(QAbstractListModel):
    TitleRole = Qt.ItemDataRole.UserRole + 1
    ArtistRole = TitleRole + 1
    DurationRole = TitleRole + 2
    SourceRole = TitleRole + 3
    CoverRole = TitleRole + 4
    OfflineRole = TitleRole + 5  # трек скачан на телефон

    # Общая проверка «скачан ли» для всех списков (ставит AppController).
    is_offline = staticmethod(lambda _result: False)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._items: list[Result] = []

    @Slot(int, result=str)
    def titleAt(self, row: int) -> str:
        return self._items[row].title if 0 <= row < len(self._items) else ""

    @Slot(int, result=str)
    def artistAt(self, row: int) -> str:
        return self._items[row].artist if 0 <= row < len(self._items) else ""

    @Slot(int, result=str)
    def coverAt(self, row: int) -> str:
        """Обложка строки для QML (url-encoded, как роль cover)."""
        if 0 <= row < len(self._items) and self._items[row].cover:
            return quote(self._items[row].cover, safe="")
        return ""

    def refresh_offline(self) -> None:
        if self._items:
            self.dataChanged.emit(
                self.index(0), self.index(len(self._items) - 1), [self.OfflineRole]
            )

    def items(self) -> list[Result]:
        return list(self._items)

    def set_items(self, items: list[Result]) -> None:
        if list(items) == self._items:
            return  # те же треки: не пересоздавать строки, обложки не моргают
        self.beginResetModel()
        self._items = list(items)
        self.endResetModel()
        self.countChanged.emit()

    countChanged = Signal()

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self._items)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._items)

    def roleNames(self) -> dict[int, QByteArray]:
        return {
            self.TitleRole: QByteArray(b"title"),
            self.ArtistRole: QByteArray(b"artist"),
            self.DurationRole: QByteArray(b"duration"),
            self.SourceRole: QByteArray(b"source"),
            self.CoverRole: QByteArray(b"cover"),
            self.OfflineRole: QByteArray(b"offline"),
        }

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._items):
            return None
        item = self._items[index.row()]
        if role == self.TitleRole:
            return item.title
        if role == self.ArtistRole:
            return item.artist
        if role == self.DurationRole:
            return item.duration
        if role == self.SourceRole:
            return item.source
        if role == self.CoverRole:
            return quote(item.cover, safe="") if item.cover else ""
        if role == self.OfflineRole:
            return TrackModel.is_offline(item)
        return None


class Collection(QObject):
    """Открытая страница: альбом, исполнитель, плейлист или чарт. У каждой —
    своя модель треков (listName для playFrom и меню), так страницы в разных
    вкладках не мешают друг другу."""

    changed = Signal()

    def __init__(self, name: str, title: str, parent: QObject) -> None:
        super().__init__(parent)
        self._name = name
        self._tracks = TrackModel(self)
        self._loading = True
        self._error = ""
        self._title = title
        self._subtitle = ""
        self._cover = ""
        self._albums: list[dict] = []

    def fill(self, data: dict) -> None:
        self._tracks.set_items(data.get("tracks", []))
        self._title = data.get("title") or self._title
        self._subtitle = data.get("subtitle", "")
        tracks = data.get("tracks", [])
        # Нет своей обложки (чарт, плейлист из треков) — обложка первого трека.
        self._cover = data.get("cover") or next((t.cover for t in tracks if t.cover), "")
        self._albums = data.get("albums", [])
        self._loading = False
        self.changed.emit()

    def fail(self, text: str) -> None:
        self._loading = False
        self._error = f"Не удалось загрузить: {text}"
        self.changed.emit()

    @Property(str, constant=True)
    def listName(self) -> str:
        return self._name

    @Property(QObject, constant=True)
    def tracks(self) -> TrackModel:
        return self._tracks

    @Property(bool, notify=changed)
    def loading(self) -> bool:
        return self._loading

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @Property(str, notify=changed)
    def title(self) -> str:
        return self._title

    @Property(str, notify=changed)
    def subtitle(self) -> str:
        return self._subtitle

    @Property(str, notify=changed)
    def cover(self) -> str:
        return self._cover

    @Property("QVariantList", notify=changed)
    def albums(self) -> list[dict]:
        return self._albums


_SOURCE_NAMES = {YANDEX: "Яндекс Музыкой", YOUTUBE: "YouTube", SOUNDCLOUD: "SoundCloud"}
# Признаки того, что до сервиса не достучались (DNS, таймаут, обрыв): текст
# исключения yt-dlp/requests — многострочная цепочка, людям она ни к чему.
_OFFLINE_MARKS = (
    "Failed to resolve",
    "No address associated",
    "timed out",
    "Connection aborted",
    "Connection refused",
    "Connection reset",
    "Network is unreachable",
    "Temporary failure in name resolution",
)


def _search_error(text: str, source: str) -> str:
    """Короткая ошибка поиска для строки статуса."""
    if any(mark in text for mark in _OFFLINE_MARKS):
        name = _SOURCE_NAMES.get(source, source)
        return f"Нет связи с {name}. Проверь интернет или VPN."
    first = text.strip().splitlines()[0] if text.strip() else "неизвестная ошибка"
    return f"Поиск не удался: {first[:140]}"


class AppController(QObject):
    sourceChanged = Signal()
    statusChanged = Signal()
    searchingChanged = Signal()
    accountChanged = Signal()
    trackChanged = Signal()
    playStateChanged = Signal()
    positionChanged = Signal()
    durationChanged = Signal()
    modeChanged = Signal()
    paletteChanged = Signal()
    queriesChanged = Signal()
    likesChanged = Signal()
    waveChanged = Signal()
    sleepChanged = Signal()
    yandexLibraryChanged = Signal()
    remoteChanged = Signal()
    downloadsChanged = Signal()
    lyricsChanged = Signal()
    playlistsChanged = Signal()
    searchExtrasChanged = Signal()
    homeChanged = Signal()
    onboardedChanged = Signal()
    motionChanged = Signal()
    youtubeProxyChanged = Signal()
    queueEditChanged = Signal()
    recsChanged = Signal()
    statsChanged = Signal()
    statsReady = Signal(int, object)
    smartCacheChanged = Signal()
    audioSettingsChanged = Signal()
    sharedCollectionRequested = Signal(str, str, str)
    sharedSearchRequested = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = QSettings()
        self._youtube = net_proxy.ProxySettings(
            self._settings.value(net_proxy.ProxySettings.key, ""),
            sources.set_youtube_proxy, self._settings.setValue,
            self.youtubeProxyChanged.emit,
        )
        self._prefetch = Prefetch()
        self._pool = QThreadPool.globalInstance()
        self._jobs: set[Job] = set()
        self._token = str(self._settings.value(TOKEN_KEY, "") or "")
        self._account = ""
        self._status = ""
        self._searching = False
        self._results = TrackModel(self)
        # История: что реально заиграло, новое — первым; хранится в QSettings.
        self._history = TrackModel(self)
        self._history.set_items(self._load_history())
        self._queries: list[str] = self._load_queries()
        self._liked = TrackModel(self)
        self._liked.set_items(self._load_tracks(LIKES_KEY))
        # Медиатека Яндекса: «Мне нравится» и свои плейлисты (из кэша, потом
        # из сети) и открытый плейлист — remote.
        self._yandex_liked = TrackModel(self)
        self._yandex_liked.set_items(self._load_tracks(YANDEX_LIKED_KEY))
        self._yandex_playlists = self._load_playlists()
        self._library_jobs = 0
        self._library_at = -LIBRARY_REFRESH_S
        self._remote = TrackModel(self)
        self._remote_loading = False
        self._remote_error = ""
        self._remote_gen = 0
        # Скачанное: файлы и каталог — offline.OfflineStore; качаем по одному
        # (Яндекс не любит параллельные запросы с одного токена).
        self._offline = offline.OfflineStore()
        TrackModel.is_offline = staticmethod(self._offline.has)
        self._downloaded = TrackModel(self)
        self._downloaded.set_items(self._offline.tracks())
        self._dl_queue: list[Result] = []
        self._dl_active: Result | None = None
        self._smart_cache_mb = max(
            0, int(self._settings.value(SMART_CACHE_MB_KEY, 500, type=int))
        )
        self._auto_cache_liked_wifi = bool(
            self._settings.value(AUTO_CACHE_LIKED_WIFI_KEY, False, type=bool)
        )
        self._cache_queue: list[Result] = []
        self._cache_active: Result | None = None
        self._cache_armed_for: Result | None = None
        self._cache_failed: set[tuple[str, str]] = set()
        self._auto_fallback = bool(
            self._settings.value(AUTO_FALLBACK_KEY, True, type=bool)
        )
        self._eq_enabled = bool(
            self._settings.value(EQ_ENABLED_KEY, False, type=bool)
        )
        self._eq_preset = max(
            -1, min(5, int(self._settings.value(EQ_PRESET_KEY, 0, type=int)))
        )
        self._eq_bands = self._load_eq_bands()
        self._eq_bass = max(
            0, min(100, int(self._settings.value(EQ_BASS_KEY, 0, type=int)))
        )
        self._fallback_tried: Result | None = None
        self._dl_failed = 0
        # Свои плейлисты: [{"id", "name", "tracks": [Result…]}], открытый — в
        # модели "playlist".
        self._playlists: list[dict] = self._load_local_playlists()
        self._playlist_model = TrackModel(self)
        self._playlist_id = ""
        # Открытые страницы альбомов, исполнителей, плейлистов (по listName).
        self._collections: dict[str, Collection] = {}
        self._collection_seq = 0
        # Поиск Яндекса по всему: кроме треков — исполнители, альбомы, плейлисты.
        self._search_extras: dict = {}
        # Какой запрос слать и какой ответ показывать — search_flow. Номер
        # растёт с каждой правкой запроса: по нему отменяется предзагрузка.
        # Кэш — повтор запроса (из истории, назад-вперёд) отвечает сразу.
        self._flow = SearchFlow()
        self._search_gen = 0
        self._last_query = ""  # последний запрос поиска
        self._shown_query = ""  # запрос и источник выдачи на экране
        self._shown_source = ""
        self._search_cache: dict[tuple[str, str], tuple[float, object]] = {}
        # Трек, для которого после ошибки плеера уже брали свежую ссылку.
        self._retried: Result | None = None
        # Следующий трек, выбранный и предзагруженный заранее (индекс в очереди).
        self._planned_next: int | None = None
        # Главная: чарт и новые релизы Яндекса (кэш, обновление раз в 30 минут).
        self._home_chart = TrackModel(self)
        self._home_chart.set_items(self._load_tracks(HOME_CHART_KEY))
        self._home_releases = self._load_json(HOME_RELEASES_KEY)
        self._home_jobs = 0
        self._home_at = -HOME_REFRESH_S
        # Текст песни текущего трека: грузится, только пока открыт экран текста.
        self._lyrics_open = False
        self._lyrics_for: Result | None = None
        self._lyrics = lyrics.Lyrics()
        self._lyrics_state = "idle"  # idle | loading | ready | none | error
        self.trackChanged.connect(self._lyrics_track_changed)
        # Очередь для экрана «Очередь» — та же, что играет.
        self._queue_model = TrackModel(self)
        # «Моя волна»: сессия, имя волны и признак, что очередь — волна.
        # Волна Яндекса или радио YouTube (youtube_recs.YoutubeRadio).
        self._wave: wave.WaveSession | youtube_recs.YoutubeRadio | None = None
        self._wave_request = 0
        self._wave_seeds = ""
        self._wave_recent = [
            s for s in self._load_strings(WAVE_RECENT_KEY) if wave_mixer.parse(s)
        ]
        self._recs = TrackModel(self)
        self._recs_state = ""
        self._recs_at = -RECS_RETRY_S
        self._recs_hidden = self._load_strings(RECS_HIDDEN_KEY)
        self._recs_undo: tuple[str, list[Result]] | None = None
        self._wave_name = ""
        self._wave_loading = False
        self._controls_cover_job = ""  # обложка для плашки, которую уже качаем
        self._wave_more_pending = False
        self._wave_next_pending = False
        self._started_at: tuple[Result, int] | None = (
            None  # трек и позиция для feedback
        )
        # Таймер сна: секунд до паузы (0 — выключен) или «до конца трека».
        self._sleep_left = 0
        self._sleep_end_of_track = False
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setInterval(1000)
        self._sleep_timer.timeout.connect(self._sleep_tick)
        self._queue: list[Result] = []
        self._current = -1
        self._loading = False
        # Пока ссылка готовится, плашке и службе сообщаем «играет»: службу
        # переднего плана Android даёт запустить только с открытого
        # приложения, а без неё свёрнутое приложение замораживается.
        self._wants_play = False
        self._palette = art.DEFAULT
        self._shuffle = False
        self._repeat = REPEAT_ALL
        saved = str(self._settings.value(SOURCE_KEY, "") or "")
        self._source = saved or (YANDEX if self._token else YOUTUBE)
        if self._source == YANDEX and not self._token:
            self._source = YOUTUBE

        # Временный файл играющего трека — в кэше приложения (stream_proxy).
        self._proxy = StreamProxy(art.cache_root())
        self._stream_retries = 0  # повторы после обрыва сети, на трек
        self._controls = MediaControls()
        if self._eq_enabled:
            self._apply_equalizer()
        self._animations = self._controls.animations_enabled()
        self._motion = self._settings.value(MOTION_KEY, True, type=bool)
        self._onboarded = self._settings.value(ONBOARDED_KEY, False, type=bool)
        self._controls_timer = QTimer(self)
        self._controls_timer.setInterval(120)
        self._controls_timer.timeout.connect(self._poll_controls)
        self._controls_timer.timeout.connect(lambda: self._prefetch_tick(self.position))
        self._controls_timer.start()
        # Лайк, повтор и волна меняются и из приложения: плашку — следом.
        for signal in (self.likesChanged, self.modeChanged, self.waveChanged):
            signal.connect(self._sync_controls)
        self.likesChanged.connect(self._schedule_liked_cache)
        QTimer.singleShot(5000, self, self._schedule_liked_cache)

        self._player = QMediaPlayer(self)
        self._features = PlaybackFeatures(self, playback_data_dir())
        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.setInterval(6000)
        self._undo_timer.timeout.connect(self._features.forget_undo)
        self.statsReady.connect(self._receive_stats)
        self.modeChanged.connect(lambda: self._features.save(force=False))
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.positionChanged.connect(lambda _ms: self.positionChanged.emit())
        self._player.positionChanged.connect(self._position_tick)
        self._player.seekableChanged.connect(self._schedule_resume)
        self._player.durationChanged.connect(self._on_duration)
        self._player.playbackStateChanged.connect(self._on_play_state)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_player_error)
        # Сеть и тяжёлые импорты — только когда интерфейс уже на экране
        # (uiReady). Фоновый Python держит GIL, и раньше он отнимал его у
        # построения интерфейса: запуск шёл на секунды дольше.
        self._ui_ready = False
        self._deferred: list = []
        # Импорт yt-dlp и yandex-music на телефоне — секунды: заранее, в фоне.
        self._when_ready(lambda: self._run(sources.warm_up, (), lambda _: None, lambda _: None))
        if self._token:
            self._when_ready(self.checkAccount)

    def _when_ready(self, fn) -> None:
        if self._ui_ready:
            fn()
        elif fn not in self._deferred:
            self._deferred.append(fn)

    @Slot()
    def uiReady(self) -> None:
        """Первый кадр интерфейса показан: запустить отложенную работу."""
        if self._ui_ready:
            return
        self._ui_ready = True
        deferred, self._deferred = self._deferred, []
        for fn in deferred:
            fn()

    # --- фоновые задачи ---------------------------------------------------

    def _run(self, fn, args, on_done, on_fail) -> None:
        job = Job(fn, *args)
        self._jobs.add(job)
        job.setAutoDelete(False)

        def finish(handler, value) -> None:
            self._jobs.discard(job)
            handler(value)

        job.signals.done.connect(lambda value: finish(on_done, value))
        job.signals.failed.connect(lambda text: finish(on_fail, text))
        self._pool.start(job)

    def _flash(self, text: str) -> None:
        """Короткая подсказка о действии: сама исчезает через 2,5 с."""
        self._set_status(text)
        QTimer.singleShot(2500, lambda: self._status == text and self._set_status(""))

    def _set_status(self, text: str) -> None:
        if text != self._status:
            self._status = text
            self.statusChanged.emit()

    # --- свойства для QML -------------------------------------------------

    @Property(str, notify=sourceChanged)
    def source(self) -> str:
        return self._source

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    @Property(bool, notify=searchingChanged)
    def searching(self) -> bool:
        return self._searching

    @Property(QObject, constant=True)
    def results(self) -> TrackModel:
        return self._results

    @Property(QObject, constant=True)
    def history(self) -> TrackModel:
        return self._history

    @Property("QStringList", notify=queriesChanged)
    def recentQueries(self) -> list[str]:
        return list(self._queries)

    @Property(QObject, constant=True)
    def liked(self) -> TrackModel:
        return self._liked

    @Property(QObject, constant=True)
    def yandexLiked(self) -> TrackModel:
        return self._yandex_liked

    @Property("QVariantList", notify=yandexLibraryChanged)
    def yandexPlaylists(self) -> list[dict]:
        return self._yandex_playlists

    @Property(bool, notify=yandexLibraryChanged)
    def yandexLibraryLoading(self) -> bool:
        return self._library_jobs > 0

    @Property(QObject, constant=True)
    def remote(self) -> TrackModel:
        return self._remote

    @Property(bool, notify=remoteChanged)
    def remoteLoading(self) -> bool:
        return self._remote_loading

    @Property(str, notify=remoteChanged)
    def remoteError(self) -> str:
        return self._remote_error

    @Property(QObject, constant=True)
    def downloaded(self) -> TrackModel:
        return self._downloaded

    @Property(int, notify=downloadsChanged)
    def downloadsPending(self) -> int:
        return len(self._dl_queue) + (self._dl_active is not None)

    @Property(str, notify=downloadsChanged)
    def downloadingTitle(self) -> str:
        return self._dl_active.title if self._dl_active else ""

    @Property(str, notify=downloadsChanged)
    def offlineSize(self) -> str:
        size = self._offline.total_bytes()
        if size >= 1024**3:
            return f"{size / 1024**3:.1f} ГБ".replace(".", ",")
        return f"{round(size / 1024**2)} МБ"

    @Property("QVariantList", notify=lyricsChanged)
    def lyricsLines(self) -> list[dict]:
        return self._lyrics.lines

    @Property(bool, notify=lyricsChanged)
    def lyricsSynced(self) -> bool:
        return self._lyrics.synced

    @Property(str, notify=lyricsChanged)
    def lyricsSource(self) -> str:
        return self._lyrics.source

    @Property(str, notify=lyricsChanged)
    def lyricsState(self) -> str:
        return self._lyrics_state

    @Property("QVariantList", notify=playlistsChanged)
    def localPlaylists(self) -> list[dict]:
        """Для QML: id, название, число треков, обложка первого трека."""
        return [
            {
                "id": p["id"],
                "name": p["name"],
                "count": len(p["tracks"]),
                "cover": quote(p["tracks"][0].cover, safe="")
                if p["tracks"] and p["tracks"][0].cover else "",
            }
            for p in self._playlists
        ]

    @Property(QObject, constant=True)
    def playlist(self) -> TrackModel:
        return self._playlist_model

    @Property(str, notify=playlistsChanged)
    def playlistName(self) -> str:
        found = self._find_playlist(self._playlist_id)
        return found["name"] if found else ""

    @Property("QVariantList", notify=searchExtrasChanged)
    def searchArtists(self) -> list[dict]:
        return self._search_extras.get("artists", [])

    @Property("QVariantList", notify=searchExtrasChanged)
    def searchAlbums(self) -> list[dict]:
        return self._search_extras.get("albums", [])

    @Property("QVariantList", notify=searchExtrasChanged)
    def searchPlaylists(self) -> list[dict]:
        return self._search_extras.get("playlists", [])

    @Property("QVariantMap", notify=searchExtrasChanged)
    def searchBest(self) -> dict:
        return self._search_extras.get("best") or {}

    @Property(QObject, constant=True)
    def homeChart(self) -> TrackModel:
        return self._home_chart

    @Property("QVariantList", notify=homeChanged)
    def homeReleases(self) -> list[dict]:
        return self._home_releases

    @Property(bool, notify=homeChanged)
    def homeLoading(self) -> bool:
        """Главная грузит чарт или релизы: экран держит место заглушками."""
        return self._home_jobs > 0

    @Property(QObject, constant=True)
    def queue(self) -> TrackModel:
        return self._queue_model

    @Property(int, notify=trackChanged)
    def queueIndex(self) -> int:
        return self._current

    @Property(bool, notify=likesChanged)
    def currentLiked(self) -> bool:
        track = self._track()
        return track is not None and self._is_liked(track)

    @Property(bool, notify=waveChanged)
    def waveActive(self) -> bool:
        return self._wave is not None

    @Property(str, notify=waveChanged)
    def waveName(self) -> str:
        return self._wave_name

    @Property(bool, notify=waveChanged)
    def waveLoading(self) -> bool:
        return self._wave_loading

    @Property("QVariantList", constant=True)
    def moods(self) -> list[dict]:
        return [
            {"name": m.name, "seeds": ",".join(m.seeds), "color": m.color}
            for m in wave.MOODS
        ]

    @Property(int, notify=sleepChanged)
    def sleepLeft(self) -> int:
        return self._sleep_left

    @Property(bool, notify=sleepChanged)
    def sleepEndOfTrack(self) -> bool:
        return self._sleep_end_of_track

    # --- любимое ----------------------------------------------------------

    @staticmethod
    def _contains(model: TrackModel, result: Result) -> bool:
        key = (result.source, result.track_id)
        return any((r.source, r.track_id) == key for r in model.items())

    def _is_liked(self, result: Result) -> bool:
        """Лайк на телефоне или (у треков Яндекса) в «Мне нравится» аккаунта."""
        return self._contains(self._liked, result) or (
            result.source == YANDEX and self._contains(self._yandex_liked, result)
        )

    def _toggle_like(self, result: Result) -> None:
        like = not self._is_liked(result)
        key = (result.source, result.track_id)
        items = [r for r in self._liked.items() if (r.source, r.track_id) != key]
        if like:
            items.insert(0, result)
        self._liked.set_items(items)
        self._save_tracks(LIKES_KEY, items)
        if result.source == YANDEX and self._token:
            # «♡» у трека Яндекса — и лайк в аккаунте: сразу в списке, запрос в фоне.
            remote = [r for r in self._yandex_liked.items() if (r.source, r.track_id) != key]
            if like:
                remote.insert(0, result)
            self._yandex_liked.set_items(remote)
            self._save_tracks(YANDEX_LIKED_KEY, remote)
            self._run(
                sources.yandex_set_like,
                (self._token, result.track_id, like),
                lambda _: None,
                lambda text: self._flash(f"Яндекс не сохранил лайк: {text}"),
            )
        self.likesChanged.emit()

    @Slot()
    def toggleLike(self) -> None:
        track = self._track()
        if track is not None:
            self._toggle_like(track)

    # --- действия со строками любого списка -------------------------------

    def _model(self, name: str) -> TrackModel | None:
        return {
            "results": self._results,
            "history": self._history,
            "liked": self._liked,
            "queue": self._queue_model,
            "yandexLiked": self._yandex_liked,
            "remote": self._remote,
            "downloaded": self._downloaded,
            "playlist": self._playlist_model,
            "homeChart": self._home_chart,
            "youtubeRecs": self._recs,
        }.get(name) or (
            self._collections[name].tracks if name in self._collections else None
        )

    def _item(self, name: str, row: int) -> Result | None:
        model = self._model(name)
        items = model.items() if model is not None else []
        return items[row] if 0 <= row < len(items) else None

    @Slot(str, int)
    def playFrom(self, name: str, row: int) -> None:
        """Касание трека в списке: очередью становится весь список."""
        if name == "queue":
            self._play_at(row)
            return
        model = self._model(name)
        if name == "results" and self._last_query:
            self._remember_query(self._last_query)  # поиск по мере ввода: запомнить сыгранное
        if model is not None and 0 <= row < model.count:
            self._stop_wave()
            self._set_queue(model.items())
            self._play_at(row)

    @Slot(str, int)
    def playNextFrom(self, name: str, row: int) -> None:
        item = self._item(name, row)
        if item is None:
            return
        if self._track() is None:
            self._set_queue([item])
            self._play_at(0)
            return
        queue = list(self._queue)
        queue.insert(self._current + 1, item)
        self._set_queue(queue)
        self._planned_next = self._current + 1  # и в перемешивании — он
        self._flash("Сыграет следующим")

    @Slot(str, int)
    def enqueueFrom(self, name: str, row: int) -> None:
        item = self._item(name, row)
        if item is None:
            return
        self._set_queue([*self._queue, item])
        if self._track() is None:
            self._play_at(len(self._queue) - 1)
        else:
            self._flash("Добавлено в конец очереди")

    @Slot(str, int)
    def toggleLikeFrom(self, name: str, row: int) -> None:
        item = self._item(name, row)
        if item is not None:
            self._toggle_like(item)

    @Slot(str, int, result=bool)
    def isLikedFrom(self, name: str, row: int) -> bool:
        item = self._item(name, row)
        return item is not None and self._is_liked(item)

    def _set_queue(self, items: list[Result]) -> None:
        self._prefetch.reset()
        planned = (
            self._queue[self._planned_next]
            if self._planned_next is not None and self._planned_next < len(self._queue)
            else None
        )
        self._queue = list(items)
        self._queue_model.set_items(self._queue)
        # Запланированный следующий — тот же трек на его новом месте (или никакой).
        self._planned_next = next(
            (i for i, r in enumerate(self._queue) if r is planned), None
        )

    # --- скачанное --------------------------------------------------------

    def _dl_key(self, result: Result) -> tuple[str, str]:
        return (result.source, result.track_id)

    def _is_downloading(self, result: Result) -> bool:
        key = self._dl_key(result)
        active = self._dl_active is not None and self._dl_key(self._dl_active) == key
        return active or any(self._dl_key(r) == key for r in self._dl_queue)

    def _enqueue_downloads(self, items: list[Result]) -> int:
        added = 0
        for item in items:
            if item.source == YANDEX and not self._token:
                continue
            if self._offline.has(item) or self._is_downloading(item):
                continue
            self._dl_queue.append(item)
            added += 1
        if added:
            self.downloadsChanged.emit()
            self._next_download()
        return added

    def _next_download(self) -> None:
        if self._dl_active is not None:
            return
        if not self._dl_queue:
            if self._dl_failed:
                self._flash(f"Не скачалось треков: {self._dl_failed}")
                self._dl_failed = 0
            self.downloadsChanged.emit()
            return
        item = self._dl_queue.pop(0)
        self._dl_active = item
        self.downloadsChanged.emit()

        def done(file_name: str) -> None:
            self._offline.add(item, file_name)
            self._dl_active = None
            self._refresh_offline()
            self._next_download()

        def failed(text: str) -> None:
            log.warning("Не скачался %s: %s", item.title, text)
            self._dl_failed += 1
            self._dl_active = None
            self._next_download()

        self._run(self._offline.download, (item, self._token), done, failed)

    def _refresh_offline(self) -> None:
        self._downloaded.set_items(self._offline.tracks())
        for model in (
            self._results, self._history, self._liked, self._queue_model,
            self._yandex_liked, self._remote, self._playlist_model, self._home_chart,
            *(c.tracks for c in self._collections.values()),
        ):
            model.refresh_offline()
        self.downloadsChanged.emit()

    @Slot(str, int)
    def downloadFrom(self, name: str, row: int) -> None:
        item = self._item(name, row)
        if item is None:
            return
        if item.source == YANDEX and not self._token:
            self._flash("Чтобы скачать трек Яндекса, войди в аккаунт")
            return
        if self._enqueue_downloads([item]):
            self._flash("Скачиваем на телефон")

    @Slot(str)
    def downloadAll(self, name: str) -> None:
        model = self._model(name)
        if model is None:
            return
        added = self._enqueue_downloads(model.items())
        self._flash(f"В очереди на скачивание: {added}" if added else "Всё уже скачано")

    @Slot()
    def cancelDownloads(self) -> None:
        """Убрать ожидающие загрузки; текущий трек докачается."""
        if self._dl_queue:
            self._dl_queue.clear()
            self.downloadsChanged.emit()
            self._flash("Остальные загрузки отменены")

    @Slot(str, int)
    def removeDownloadFrom(self, name: str, row: int) -> None:
        item = self._item(name, row)
        if item is not None and self._offline.has(item):
            self._offline.remove(item)
            self._refresh_offline()
            self._flash("Удалено с телефона")

    @Slot(str, int, result=int)
    def downloadStateFrom(self, name: str, row: int) -> int:
        """0 — не скачан вручную, 1 — в очереди или качается, 2 — скачан вручную."""
        item = self._item(name, row)
        if item is None:
            return 0
        if self._offline.is_pinned(item):
            return 2
        return 1 if self._is_downloading(item) else 0

    # --- умный офлайн-кэш --------------------------------------------------

    @Property(int, notify=smartCacheChanged)
    def smartCacheMb(self) -> int:
        """Лимит умного автокэша в МБ (0 — выключен)."""
        return self._smart_cache_mb

    @Property(int, notify=smartCacheChanged)
    def smartCacheBytes(self) -> int:
        """Сколько байт сейчас занято умным автокэшем."""
        return self._offline.cache_bytes()

    @Property(bool, notify=smartCacheChanged)
    def autoCacheLikedWifi(self) -> bool:
        """Автоматически кэшировать треки из «Любимого» при подключении к Wi-Fi."""
        return self._auto_cache_liked_wifi

    @Slot(int)
    def setSmartCacheMb(self, mb: int) -> None:
        mb = max(0, int(mb))
        if mb == self._smart_cache_mb:
            return
        self._smart_cache_mb = mb
        self._settings.setValue(SMART_CACHE_MB_KEY, mb)
        if mb == 0:
            self._cache_queue.clear()
        else:
            if self._offline.evict_cache(mb * 1024 * 1024):
                self._refresh_offline()
        self.smartCacheChanged.emit()
        if mb > 0:
            self._schedule_liked_cache()

    @Slot(bool)
    def setAutoCacheLikedWifi(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._auto_cache_liked_wifi:
            return
        self._auto_cache_liked_wifi = enabled
        self._settings.setValue(AUTO_CACHE_LIKED_WIFI_KEY, enabled)
        self.smartCacheChanged.emit()
        if enabled:
            self._schedule_liked_cache()

    @Slot()
    def clearSmartCache(self) -> None:
        self._cache_queue.clear()
        removed = self._offline.clear_cache()
        if removed:
            self._refresh_offline()
        self.smartCacheChanged.emit()
        self._flash("Кэш очищен" if removed else "Кэш уже пуст")

    # --- звук: эквалайзер и автофоллбэк на YouTube -------------------------

    def _load_eq_bands(self) -> list[int]:
        try:
            raw = json.loads(str(self._settings.value(EQ_BANDS_KEY, "[]") or "[]"))
            if isinstance(raw, list) and len(raw) == 5:
                return [max(-10, min(10, int(v))) for v in raw]
        except (ValueError, TypeError):
            pass
        return list(EQ_PRESETS.get(self._eq_preset, EQ_PRESETS[0])[1])

    def _apply_equalizer(self) -> None:
        self._controls.set_equalizer(
            self._eq_enabled,
            [b * 100 for b in self._eq_bands],
            self._eq_bass * 10,
        )

    def _save_equalizer(self) -> None:
        self._settings.setValue(EQ_ENABLED_KEY, self._eq_enabled)
        self._settings.setValue(EQ_PRESET_KEY, self._eq_preset)
        self._settings.setValue(EQ_BANDS_KEY, json.dumps(self._eq_bands))
        self._settings.setValue(EQ_BASS_KEY, self._eq_bass)

    @Property(bool, notify=audioSettingsChanged)
    def eqEnabled(self) -> bool:
        return self._eq_enabled

    @Property(int, notify=audioSettingsChanged)
    def eqPreset(self) -> int:
        return self._eq_preset

    @Property(str, notify=audioSettingsChanged)
    def eqLabel(self) -> str:
        if not self._eq_enabled:
            return "Выключен"
        if self._eq_preset in EQ_PRESETS:
            return EQ_PRESETS[self._eq_preset][0]
        return "Свой"

    @Property("QVariantList", notify=audioSettingsChanged)
    def eqBands(self) -> list[int]:
        return list(self._eq_bands)

    @Property(int, notify=audioSettingsChanged)
    def eqBass(self) -> int:
        return self._eq_bass

    @Slot(bool)
    def setEqEnabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._eq_enabled:
            return
        self._eq_enabled = enabled
        self._save_equalizer()
        self._apply_equalizer()
        self.audioSettingsChanged.emit()

    @Slot(int)
    def setEqPreset(self, preset: int) -> None:
        if preset not in EQ_PRESETS:
            return
        _name, bands, bass = EQ_PRESETS[preset]
        self._eq_preset = preset
        self._eq_bands = list(bands)
        self._eq_bass = bass
        self._eq_enabled = True
        self._save_equalizer()
        self._apply_equalizer()
        self.audioSettingsChanged.emit()

    @Slot(int, int)
    def setEqBand(self, index: int, db: int) -> None:
        if not 0 <= index < 5:
            return
        clamped = max(-10, min(10, int(db)))
        if self._eq_bands[index] == clamped and self._eq_enabled and self._eq_preset == -1:
            return
        self._eq_bands[index] = clamped
        self._eq_preset = -1
        self._eq_enabled = True
        self._save_equalizer()
        self._apply_equalizer()
        self.audioSettingsChanged.emit()

    @Slot(int)
    def setEqBass(self, percent: int) -> None:
        clamped = max(0, min(100, int(percent)))
        if self._eq_bass == clamped and self._eq_enabled and self._eq_preset == -1:
            return
        self._eq_bass = clamped
        self._eq_preset = -1
        self._eq_enabled = True
        self._save_equalizer()
        self._apply_equalizer()
        self.audioSettingsChanged.emit()

    @Slot()
    def resetEqualizer(self) -> None:
        self._eq_preset = 0
        self._eq_bands = [0, 0, 0, 0, 0]
        self._eq_bass = 0
        self._save_equalizer()
        self._apply_equalizer()
        self.audioSettingsChanged.emit()

    @Property(bool, notify=audioSettingsChanged)
    def autoFallbackYoutube(self) -> bool:
        return self._auto_fallback

    @Slot(bool)
    def setAutoFallbackYoutube(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._auto_fallback:
            return
        self._auto_fallback = enabled
        self._settings.setValue(AUTO_FALLBACK_KEY, enabled)
        self.audioSettingsChanged.emit()

    @Slot(str, int, result=bool)
    def canYoutubeFallbackFrom(self, name: str, row: int) -> bool:
        item = self._item(name, row)
        return item is not None and item.source != YOUTUBE

    @Slot(str, int)
    def findOnYoutubeFrom(self, name: str, row: int) -> None:
        """Вручную найти замену треку на YouTube и сразу включить её."""
        item = self._item(name, row)
        if item is None:
            return
        if sources.youtube_limit.minutes():
            self._flash("YouTube сейчас на паузе из-за лимита")
            return
        self._flash("Ищем на YouTube…")

        def done(found: Result | None) -> None:
            if found is None:
                self._flash("На YouTube не нашлось")
                return
            self._wave = None
            self._wave_name = ""
            self.waveChanged.emit()
            self._queue = [found]
            self._queue_model.set_items(self._queue)
            self._play_at(0)

        self._run(
            sources.find_youtube_fallback,
            (item,),
            done,
            lambda err: self._flash(f"Не удалось найти на YouTube: {err}"),
        )

    def _enqueue_auto_cache(self, track: Result) -> None:
        if self._smart_cache_mb <= 0:
            return
        if track.source == YANDEX and not self._token:
            return
        if self._offline.has(track) or self._is_downloading(track):
            return
        if (track.source, track.track_id) in self._cache_failed:
            return
        if self._cache_active == track or track in self._cache_queue:
            return
        self._cache_queue.append(track)
        self._pump_auto_cache()

    def _schedule_liked_cache(self) -> None:
        if not self._auto_cache_liked_wifi or self._smart_cache_mb <= 0:
            return
        if not self._controls.is_wifi():
            return
        limit = self._smart_cache_mb * 1024 * 1024
        if self._offline.cache_bytes() >= limit:
            return
        added = 0
        for item in self._liked.items():
            if added >= 5:
                break
            if (item.source, item.track_id) in self._cache_failed:
                continue
            if not self._offline.has(item) and not self._is_downloading(item):
                if self._cache_active != item and item not in self._cache_queue:
                    self._cache_queue.append(item)
                    added += 1
        if added:
            self._pump_auto_cache()

    def _pump_auto_cache(self) -> None:
        if self._cache_active is not None or not self._cache_queue:
            return
        if self._smart_cache_mb <= 0:
            self._cache_queue.clear()
            return
        item = self._cache_queue.pop(0)
        if self._offline.has(item) or (item.source == YANDEX and not self._token):
            self._pump_auto_cache()
            return
        self._cache_active = item

        def done(file_name: str) -> None:
            self._cache_active = None
            if self._smart_cache_mb > 0:
                self._offline.add(item, file_name, pinned=False)
                self._offline.evict_cache(self._smart_cache_mb * 1024 * 1024)
                self._refresh_offline()
                self.smartCacheChanged.emit()
            self._pump_auto_cache()

        def failed(_text: str) -> None:
            self._cache_active = None
            self._cache_failed.add((item.source, item.track_id))
            self._pump_auto_cache()

        self._run(self._offline.download, (item, self._token), done, failed)

    # --- «Поделиться в Quantis» / открытие ссылок -------------------------

    @Slot()
    def shareCurrent(self) -> None:
        """Поделиться текущим играющим треком."""
        self._share_track(self._track())

    @Slot(str, int)
    def shareFrom(self, name: str, row: int) -> None:
        """Поделиться треком из списка."""
        self._share_track(self._item(name, row))

    def _share_track(self, track: Result | None) -> None:
        if track is None:
            return
        text = share_links.track_share_text(track)
        if not self._controls.share_text(text, track.title):
            from PySide6.QtGui import QGuiApplication

            cb = QGuiApplication.clipboard()
            if cb is not None:
                cb.setText(text)
            self._flash("Ссылка скопирована")

    @Slot(str)
    def openSharedText(self, text: str) -> None:
        """Открыть трек, плейлист или запрос из Android ACTION_SEND / ACTION_VIEW."""
        cleaned = (text or "").strip()
        if not cleaned:
            return
        target = share_links.parse_shared_text(cleaned)
        if target is None:
            self.sharedSearchRequested.emit(cleaned)
            return
        if target.kind in ("album", "artist", "playlist") and target.source == YANDEX:
            if not self._token:
                self._flash("Войди в Яндекс Музыку, чтобы открыть ссылку")
                return
            self.sharedCollectionRequested.emit(target.kind, target.ref, "")
            return
        if target.kind == "youtube_playlist":
            self._flash("Загружаем плейлист YouTube…")

            def done_playlist(tracks: list[Result]) -> None:
                if not tracks:
                    self._flash("В плейлисте не нашлось треков")
                    return
                self._wave = None
                self._wave_name = ""
                self.waveChanged.emit()
                self._queue = list(tracks)
                self._queue_model.set_items(self._queue)
                self._play_at(0)

            self._run(
                sources.youtube_playlist,
                (target.ref,),
                done_playlist,
                lambda err: self._flash(f"Не удалось открыть плейлист: {err}"),
            )
            return
        # Одиночный трек (Яндекс / YouTube / SoundCloud)
        if target.source == YANDEX and not self._token:
            self._flash("Войди в Яндекс Музыку, чтобы открыть трек")
            return
        self._flash("Открываем трек по ссылке…")
        if target.source == YANDEX:
            fn, args = sources.yandex_track, (self._token, target.ref)
        elif target.source == SOUNDCLOUD:
            fn, args = sources.soundcloud_track, (target.ref,)
        else:
            fn, args = sources.youtube_track, (target.ref,)

        def done_track(track: Result | None) -> None:
            if track is None:
                self._flash("Трек по ссылке не найден")
                return
            self._wave = None
            self._wave_name = ""
            self.waveChanged.emit()
            self._queue = [track]
            self._queue_model.set_items(self._queue)
            self._play_at(0)

        self._run(
            fn,
            args,
            done_track,
            lambda err: self._flash(f"Не удалось открыть ссылку: {err}"),
        )

    # --- свои плейлисты ----------------------------------------------------

    def _load_local_playlists(self) -> list[dict]:
        try:
            raw = json.loads(str(self._settings.value(PLAYLISTS_KEY, "[]") or "[]"))
            return [
                {"id": str(p["id"]), "name": str(p["name"]),
                 "tracks": [Result(**t) for t in p.get("tracks", [])]}
                for p in raw
            ]
        except (TypeError, ValueError, KeyError):
            return []

    def _save_local_playlists(self) -> None:
        self._settings.setValue(
            PLAYLISTS_KEY,
            json.dumps(
                [{"id": p["id"], "name": p["name"],
                  "tracks": [asdict(t) for t in p["tracks"]]} for p in self._playlists],
                ensure_ascii=False,
            ),
        )
        found = self._find_playlist(self._playlist_id)
        self._playlist_model.set_items(found["tracks"] if found else [])
        self.playlistsChanged.emit()

    def _find_playlist(self, playlist_id: str) -> dict | None:
        return next((p for p in self._playlists if p["id"] == playlist_id), None)

    @Slot(str, result=str)
    def createPlaylist(self, name: str) -> str:
        return self._create_playlist(name, [])

    def _create_playlist(self, name, tracks):
        name = name.strip() or "Новый плейлист"
        playlist_id = f"{int(time.time() * 1000):x}"
        self._playlists.insert(0, {"id": playlist_id, "name": name, "tracks": tracks})
        self._save_local_playlists()
        return playlist_id

    @Slot(str, str)
    def renamePlaylist(self, playlist_id: str, name: str) -> None:
        found = self._find_playlist(playlist_id)
        if found is not None and name.strip():
            found["name"] = name.strip()
            self._save_local_playlists()

    @Slot(str)
    def deletePlaylist(self, playlist_id: str) -> None:
        self._playlists = [p for p in self._playlists if p["id"] != playlist_id]
        self._save_local_playlists()

    @Slot(str)
    def openLocalPlaylist(self, playlist_id: str) -> None:
        self._playlist_id = playlist_id
        found = self._find_playlist(playlist_id)
        self._playlist_model.set_items(found["tracks"] if found else [])
        self.playlistsChanged.emit()

    @Slot(str, int, str)
    def addToPlaylistFrom(self, name: str, row: int, playlist_id: str) -> None:
        item = self._item(name, row)
        found = self._find_playlist(playlist_id)
        if item is None or found is None:
            return
        key = (item.source, item.track_id)
        if any((t.source, t.track_id) == key for t in found["tracks"]):
            self._flash(f"Уже в «{found['name']}»")
            return
        found["tracks"].append(item)
        self._save_local_playlists()
        self._flash(f"Добавлено в «{found['name']}»")

    @Slot(int)
    def removeFromPlaylist(self, row: int) -> None:
        found = self._find_playlist(self._playlist_id)
        if found is not None and 0 <= row < len(found["tracks"]):
            del found["tracks"][row]
            self._save_local_playlists()

    # --- страницы: альбом, исполнитель, плейлист, чарт ---------------------

    @Slot(str, str, str, result=QObject)
    def openCollection(self, kind: str, ref: str, title: str) -> Collection:
        """kind: album | artist | playlist ("uid:kind") | chart | local | liked."""
        self._collection_seq += 1
        name = f"c{self._collection_seq}"
        page = Collection(name, title, self)
        self._collections[name] = page
        while len(self._collections) > COLLECTIONS_LIMIT:
            self._collections.pop(next(iter(self._collections)))
        token = self._token
        if kind == "local":
            found = self._find_playlist(ref)
            page.fill({"title": found["name"] if found else title,
                       "subtitle": "Плейлист на телефоне",
                       "tracks": found["tracks"] if found else []})
            return page
        if kind == "liked":
            page.fill({"title": "Мне нравится", "subtitle": "Яндекс Музыка",
                       "tracks": self._yandex_liked.items()})
            return page
        if kind in ("album", "artist", "playlist", "chart") and not token:
            page.fail("нужен вход в Яндекс Музыку")
            return page
        if kind == "album":
            fn, args = sources.yandex_album, (token, ref)
        elif kind == "artist":
            fn, args = sources.yandex_artist, (token, ref)
        elif kind == "playlist":
            uid, _, playlist_kind = ref.partition(":")
            fn, args = sources.yandex_playlist_page, (token, uid, playlist_kind)
        elif kind == "chart":
            def fn(t):  # noqa: E306
                return {"title": "Чарт", "subtitle": "Популярное на Яндекс Музыке",
                        "tracks": sources.yandex_chart(t)}
            args = (token,)
        else:
            page.fail(f"неизвестная страница {kind}")
            return page
        self._run(fn, args, page.fill, page.fail)
        return page

    # --- главная ------------------------------------------------------------

    @Slot()
    def refreshHome(self) -> None:
        """Чарт и новые релизы: при открытии главной, не чаще раза в 30 минут."""
        if not self._ui_ready:
            self._when_ready(self.refreshHome)
            return
        if not self._token or time.monotonic() - self._home_at < HOME_REFRESH_S:
            return
        self._home_at = time.monotonic()
        token = self._token
        self._home_jobs = 2
        self.homeChanged.emit()

        def finish() -> None:
            self._home_jobs = max(0, self._home_jobs - 1)
            self.homeChanged.emit()

        def chart_done(items: list[Result]) -> None:
            if token == self._token:
                self._home_chart.set_items(items)
                self._save_tracks(HOME_CHART_KEY, items)
            finish()

        def releases_done(items: list[dict]) -> None:
            if token == self._token and items != self._home_releases:
                self._home_releases = items
                self._settings.setValue(HOME_RELEASES_KEY, json.dumps(items, ensure_ascii=False))
            finish()

        def failed(_text: str) -> None:
            self._home_at = -HOME_REFRESH_S  # в следующий раз попробовать снова
            finish()

        self._run(sources.yandex_chart, (token,), chart_done, failed)
        self._run(sources.yandex_new_releases, (token,), releases_done, failed)

    def _load_strings(self, key: str) -> list[str]:
        try:
            raw = json.loads(str(self._settings.value(key, "[]") or "[]"))
        except (TypeError, ValueError):
            return []
        return [s for s in raw if isinstance(s, str)] if isinstance(raw, list) else []

    def _load_json(self, key: str) -> list[dict]:
        try:
            raw = json.loads(str(self._settings.value(key, "[]") or "[]"))
            return [dict(i) for i in raw if isinstance(i, dict)]
        except (TypeError, ValueError):
            return []

    # --- текст песни -------------------------------------------------------

    @Slot(bool)
    def setLyricsOpen(self, opened: bool) -> None:
        self._lyrics_open = opened
        if opened:
            self._load_lyrics()

    def _lyrics_track_changed(self) -> None:
        if self._lyrics_open:
            self._load_lyrics()

    def _load_lyrics(self) -> None:
        track = self._track()
        if track is None or track is self._lyrics_for:
            return
        self._lyrics_for = track
        self._lyrics = lyrics.Lyrics()
        self._lyrics_state = "loading"
        self.lyricsChanged.emit()

        def done(found: lyrics.Lyrics) -> None:
            if self._lyrics_for is track:
                self._lyrics = found
                self._lyrics_state = "ready" if found.lines else "none"
                self.lyricsChanged.emit()

        def failed(_text: str) -> None:
            if self._lyrics_for is track:
                self._lyrics_for = None  # открыть ещё раз — попробовать снова
                self._lyrics_state = "error"
                self.lyricsChanged.emit()

        self._run(lyrics.fetch, (track, self._token), done, failed)

    # --- медиатека Яндекса ------------------------------------------------

    @Slot()
    def refreshYandexLibrary(self) -> None:
        """Открыта медиатека: обновить, если с прошлого раза прошло 5 минут."""
        if not self._ui_ready:
            self._when_ready(self.refreshYandexLibrary)
            return
        if time.monotonic() - self._library_at > LIBRARY_REFRESH_S:
            self._refresh_library()

    def _refresh_library(self) -> None:
        """«Мне нравится» и плейлисты из сети; кэш виден, пока идёт запрос."""
        if not self._token or self._library_jobs:
            return
        self._library_at = time.monotonic()
        token = self._token
        self._library_jobs = 2
        self.yandexLibraryChanged.emit()

        def finish() -> None:
            self._library_jobs = max(0, self._library_jobs - 1)
            self.yandexLibraryChanged.emit()

        def liked_done(items: list[Result]) -> None:
            if token == self._token:
                self._yandex_liked.set_items(items)
                self._save_tracks(YANDEX_LIKED_KEY, items)
            finish()

        def playlists_done(items: list[dict]) -> None:
            if token == self._token and items != self._yandex_playlists:
                self._yandex_playlists = items
                self._settings.setValue(
                    YANDEX_PLAYLISTS_KEY, json.dumps(items, ensure_ascii=False)
                )
            finish()

        def failed(text: str) -> None:
            self._flash(f"Медиатека Яндекса не обновилась: {text}")
            finish()

        self._run(sources.yandex_liked, (token,), liked_done, failed)
        self._run(sources.yandex_playlists, (token,), playlists_done, failed)

    @Slot(str, str)
    def openPlaylist(self, uid: str, kind: str) -> None:
        """Загрузить плейлист в remote; ответ на прошлый запрос — отбросить."""
        self._remote_gen += 1
        gen = self._remote_gen
        self._remote.set_items([])
        self._remote_loading = True
        self._remote_error = ""
        self.remoteChanged.emit()

        def done(items: list[Result]) -> None:
            if gen == self._remote_gen:
                self._remote.set_items(items)
                self._remote_loading = False
                self.remoteChanged.emit()

        def failed(text: str) -> None:
            if gen == self._remote_gen:
                self._remote_loading = False
                self._remote_error = f"Не удалось загрузить: {text}"
                self.remoteChanged.emit()

        self._run(sources.yandex_playlist, (self._token, uid, kind), done, failed)

    def _load_playlists(self) -> list[dict]:
        try:
            raw = json.loads(str(self._settings.value(YANDEX_PLAYLISTS_KEY, "[]") or "[]"))
            return [dict(item) for item in raw if isinstance(item, dict)]
        except (TypeError, ValueError):
            return []

    def _clear_yandex_library(self) -> None:
        self._yandex_liked.set_items([])
        self._yandex_playlists = []
        self._settings.remove(YANDEX_LIKED_KEY)
        self._settings.remove(YANDEX_PLAYLISTS_KEY)
        self.yandexLibraryChanged.emit()
        self._home_chart.set_items([])
        self._home_releases = []
        self._home_at = -HOME_REFRESH_S
        self._settings.remove(HOME_CHART_KEY)
        self._settings.remove(HOME_RELEASES_KEY)
        self.homeChanged.emit()

    # --- моя волна --------------------------------------------------------

    @Slot(str, str)
    def startWave(self, seeds: str, name: str) -> None:
        if not self._token:
            self._set_status(
                "Моя волна — из Яндекс Музыки: войди в аккаунт в «Медиатеке»"
            )
            return
        session = wave.WaveSession(self._token)
        seed_tuple = tuple(x for x in seeds.split(",") if x) or wave.MY_WAVE.seeds
        self._begin_wave(
            session,
            lambda: (session.start(seed_tuple), seeds),
            lambda _actual: name or wave.MY_WAVE.name,
        )

    @Slot(str)
    def startMix(self, text: str) -> None:
        """Сочетание из таблицы «Моей волны» (wave_mixer)."""
        if not self._token:
            self._set_status("Моя волна — из Яндекс Музыки: войди в аккаунт в «Медиатеке»")
            return
        seeds = wave_mixer.parse(text)
        session = wave.WaveSession(self._token)

        def work():
            tracks, actual = wave_mixer.start(session, seeds)
            return tracks, ",".join(actual)

        def named(actual: str) -> str:
            got = wave_mixer.title(wave_mixer.parse(actual))
            if actual != ",".join(seeds):
                self._flash(f"Такого сочетания у Яндекса нет — играет «{got}»")
            self._wave_recent = wave_mixer.remember(
                self._wave_recent, wave_mixer.parse(actual)
            )
            self._settings.setValue(WAVE_RECENT_KEY, json.dumps(self._wave_recent))
            return got

        self._begin_wave(session, work, named)

    def _begin_wave(self, session, work, named) -> None:
        """Общий запуск волны и радио: ответ на прежний запуск не применяется."""
        self._wave_request += 1
        request = self._wave_request
        self._wave_loading = True
        self._set_status("")
        self.waveChanged.emit()

        def done(answer) -> None:
            if request != self._wave_request:
                return  # уже включили другое
            tracks, actual = answer
            self._wave_feedback_end()  # отзыв о прежнем треке — прежней волне
            self._wave = session
            self._wave_more_pending = False
            self._wave_seeds = actual
            self._wave_name = named(actual)
            self._wave_loading = False
            self.waveChanged.emit()
            self._set_queue(tracks)
            self._play_at(0)

        def failed(text: str) -> None:
            if request != self._wave_request:
                return
            self._wave_loading = False
            self.waveChanged.emit()
            self._set_status(text)

        self._run(work, (), done, failed)

    def _stop_wave(self) -> None:
        self._wave_request += 1  # волна, которая ещё запускается, тоже не нужна
        self._started_at = None  # отзыв о его треке новой волне не уйдёт
        if self._wave is not None or self._wave_loading:
            self._wave = None
            self._wave_name = self._wave_seeds = ""
            self._wave_loading = False
            self.waveChanged.emit()

    @Property("QVariantMap", constant=True)
    def waveCatalog(self) -> dict:
        return wave_mixer.catalog()

    @Property(str, notify=waveChanged)
    def waveSeeds(self) -> str:
        return self._wave_seeds

    @Property("QVariantList", notify=waveChanged)
    def waveRecent(self) -> list[dict]:
        return [
            {"seeds": s, "name": wave_mixer.title(wave_mixer.parse(s))}
            for s in self._wave_recent
        ]

    @Slot(str, result=str)
    def waveTitle(self, text: str) -> str:
        return wave_mixer.title(wave_mixer.parse(text))

    # --- YouTube: радио и рекомендации --------------------------------------

    def _start_radio(self, track: Result | None) -> None:
        if track is None or track.source != YOUTUBE:
            return
        radio = youtube_recs.YoutubeRadio(track)
        self._begin_wave(
            radio, lambda: (radio.start(), ""), lambda _actual: f"Радио · {track.title}"
        )

    @Slot(str, int)
    def startRadioFrom(self, name: str, row: int) -> None:
        self._start_radio(self._item(name, row))

    @Slot()
    def startRadio(self) -> None:
        self._start_radio(self._track())

    @Slot(str, int, result=bool)
    def canRadioFrom(self, name: str, row: int) -> bool:
        item = self._item(name, row)
        return item is not None and item.source == YOUTUBE

    @Property(QObject, constant=True)
    def youtubeRecs(self) -> TrackModel:
        return self._recs

    @Property(str, notify=recsChanged)
    def youtubeRecsState(self) -> str:
        """"", loading, empty (нет истории YouTube) или текст ошибки."""
        return self._recs_state

    @Property(bool, notify=recsChanged)
    def recsUndoAvailable(self) -> bool:
        return bool(self._recs_undo)

    def _set_recs_state(self, state: str) -> None:
        self._recs_state = state
        self.recsChanged.emit()

    def _visible_recs(self, items: list[Result]) -> list[Result]:
        return [r for r in items if r.track_id not in self._recs_hidden]

    @Slot(bool)
    def refreshRecs(self, force: bool) -> None:
        """Подборка: сразу из кэша, из сети — раз в 6 часов или кнопкой."""
        if not self._ui_ready:
            self._when_ready(lambda: self.refreshRecs(force))
            return
        if self._recs_state == "loading":
            return
        if not force and time.monotonic() - self._recs_at < RECS_RETRY_S:
            return
        self._recs_at = time.monotonic()
        recent, liked = self._history.items(), self._liked.items()
        shown = bool(self._recs.count)
        hidden = set(self._recs_hidden)
        self._set_recs_state("loading")

        def work():
            path = art.cache_root() / "youtube_recs.json"
            cached, age = youtube_recs.load_cache(path)
            if cached and not force and age < youtube_recs.CACHE_S:
                return cached, ""
            try:
                top = self._features.top_tracks()
                seeds = youtube_recs.pick_seeds(recent, top, liked)
                if not seeds:
                    return [], "empty"
                items = youtube_recs.build(seeds, recent, hidden)
            except Exception as exc:
                traceback.print_exc()
                return cached, _search_error(str(exc), YOUTUBE).replace(
                    "Поиск не удался", "Рекомендации не загрузились"
                )
            if not items:
                return cached, "" if cached else "Пока нечего посоветовать"
            youtube_recs.save_cache(path, items)
            return items, ""

        def done(answer) -> None:
            items, state = answer
            if items or not shown:
                self._recs.set_items(self._visible_recs(items))
            self._set_recs_state(state)

        self._run(work, (), done, self._set_recs_state)

    @Slot(int)
    def hideRec(self, row: int) -> None:
        item = self._item("youtubeRecs", row)
        if item is None:
            return
        self._recs_undo = item.track_id, self._recs.items()
        self._recs_hidden = [*self._recs_hidden, item.track_id][-500:]
        self._settings.setValue(RECS_HIDDEN_KEY, json.dumps(self._recs_hidden))
        self._recs.set_items(self._visible_recs(self._recs.items()))
        self.recsChanged.emit()
        undo = self._recs_undo
        QTimer.singleShot(6000, self, lambda: self._forget_rec_undo(undo))

    def _forget_rec_undo(self, undo) -> None:
        if self._recs_undo is undo:
            self._recs_undo = None
            self.recsChanged.emit()

    @Slot()
    def undoHideRec(self) -> None:
        if not self._recs_undo:
            return
        track_id, items = self._recs_undo
        self._recs_undo = None
        self._recs_hidden = [i for i in self._recs_hidden if i != track_id]
        self._settings.setValue(RECS_HIDDEN_KEY, json.dumps(self._recs_hidden))
        self._recs.set_items(self._visible_recs(items))
        self.recsChanged.emit()

    def _wave_feedback_end(self) -> None:
        """Яндексу — дослушали трек или пропустили (по позиции)."""
        if self._wave is None or self._started_at is None:
            return
        result, _ = self._started_at
        played = self._player.position() / 1000
        self._run(
            self._wave.finished,
            (result, played, result.duration),
            lambda _: None,
            lambda _: None,
        )
        self._started_at = None

    def _wave_top_up(self) -> None:
        """Осталось два трека — догружаем следующую порцию волны."""
        if self._wave is None or self._wave_more_pending:
            return
        if self._current < len(self._queue) - 2:
            return
        self._wave_more_pending = True
        session = self._wave

        def done(tracks: list[Result]) -> None:
            if session is not self._wave:
                return
            self._wave_more_pending = False
            if tracks:
                self._set_queue([*self._queue, *tracks])
                if self._wave_next_pending:
                    self._wave_next_pending = False
                    self.next()
            else:
                self._wave_next_pending = False

        def failed(_text: str) -> None:
            if session is self._wave:
                self._wave_more_pending = False
                self._wave_next_pending = False

        self._run(session.more, (list(self._queue),), done, failed)

    # --- таймер сна -------------------------------------------------------

    @Slot(int)
    def setSleep(self, minutes: int) -> None:
        """minutes > 0 — пауза через столько минут; -1 — в конце трека; 0 — выкл."""
        self._sleep_end_of_track = minutes < 0
        self._sleep_left = max(0, minutes) * 60
        if self._sleep_left:
            self._sleep_timer.start()
        else:
            self._sleep_timer.stop()
        self.sleepChanged.emit()

    def _sleep_tick(self) -> None:
        self._sleep_left = max(0, self._sleep_left - 1)
        if self._sleep_left == 0:
            self._sleep_timer.stop()
            if self._is_playing():
                self.toggle()
        self.sleepChanged.emit()

    # --- история и недавние запросы --------------------------------------

    def _load_history(self) -> list[Result]:
        return self._load_tracks(HISTORY_KEY)[:HISTORY_LIMIT]

    def _load_tracks(self, key: str) -> list[Result]:
        try:
            raw = json.loads(str(self._settings.value(key, "[]") or "[]"))
            return [Result(**item) for item in raw]
        except (TypeError, ValueError):
            return []

    def _save_tracks(self, key: str, items: list[Result]) -> None:
        self._settings.setValue(
            key, json.dumps([asdict(r) for r in items], ensure_ascii=False)
        )

    def _remember(self, result: Result) -> None:
        items = [
            r
            for r in self._history.items()
            if (r.source, r.track_id) != (result.source, result.track_id)
        ]
        items.insert(0, result)
        items = items[:HISTORY_LIMIT]
        self._history.set_items(items)
        self._save_tracks(HISTORY_KEY, items)

    def _load_queries(self) -> list[str]:
        try:
            raw = json.loads(str(self._settings.value(QUERIES_KEY, "[]") or "[]"))
            return [str(q) for q in raw][:QUERIES_LIMIT]
        except (TypeError, ValueError):
            return []

    def _remember_query(self, query: str) -> None:
        queries = [q for q in self._queries if q.casefold() != query.casefold()]
        queries.insert(0, query)
        self._queries = queries[:QUERIES_LIMIT]
        self._settings.setValue(
            QUERIES_KEY, json.dumps(self._queries, ensure_ascii=False)
        )
        self.queriesChanged.emit()

    @Slot(int)
    def playHistory(self, row: int) -> None:
        self.playFrom("history", row)

    @Property(bool, notify=accountChanged)
    def loggedIn(self) -> bool:
        return bool(self._token)

    @Property(str, notify=accountChanged)
    def account(self) -> str:
        return self._account

    def _track(self) -> Result | None:
        if 0 <= self._current < len(self._queue):
            return self._queue[self._current]
        return None

    @Property(bool, notify=trackChanged)
    def hasTrack(self) -> bool:
        return self._track() is not None

    @Property(str, notify=trackChanged)
    def title(self) -> str:
        track = self._track()
        return track.title if track else ""

    @Property(str, notify=trackChanged)
    def artist(self) -> str:
        track = self._track()
        return track.artist if track else ""

    @Property(str, notify=trackChanged)
    def trackSource(self) -> str:
        track = self._track()
        return track.source if track else ""

    @Property(str, notify=trackChanged)
    def cover(self) -> str:
        """Адрес обложки для QML: image://art/cover/… (пусто — нет обложки)."""
        track = self._track()
        return quote(track.cover, safe="") if track and track.cover else ""

    @Property(QColor, notify=paletteChanged)
    def accent(self) -> QColor:
        return self._palette.accent

    @Property(QColor, notify=paletteChanged)
    def accent2(self) -> QColor:
        return self._palette.accent2

    @Property(QColor, notify=paletteChanged)
    def deep(self) -> QColor:
        return self._palette.deep

    @Property(QColor, notify=paletteChanged)
    def glow(self) -> QColor:
        return self._palette.glow

    @Property(QColor, notify=paletteChanged)
    def accentText(self) -> QColor:
        return self._palette.accent_text

    @Property(bool, notify=motionChanged)
    def animations(self) -> bool:
        """Системные анимации и свой выбор «живой интерфейс»: иначе всё стоит."""
        return self._animations and self._motion

    @Property(bool, notify=motionChanged)
    def motion(self) -> bool:
        """Выбор пользователя: аврора и вращение пластинки."""
        return self._motion

    @Slot(bool)
    def setMotion(self, enabled: bool) -> None:
        if enabled != self._motion:
            self._motion = enabled
            self._settings.setValue(MOTION_KEY, enabled)
            self.motionChanged.emit()

    @Property(bool, notify=onboardedChanged)
    def onboarded(self) -> bool:
        """Первый запуск позади: приветствие больше не показываем."""
        return self._onboarded

    @Slot()
    def finishOnboarding(self) -> None:
        if not self._onboarded:
            self._onboarded = True
            self._settings.setValue(ONBOARDED_KEY, True)
            self.onboardedChanged.emit()

    @Slot()
    def showOnboarding(self) -> None:
        """Из настроек: показать приветствие ещё раз."""
        if self._onboarded:
            self._onboarded = False
            self._settings.setValue(ONBOARDED_KEY, False)
            self.onboardedChanged.emit()

    @Property(str, notify=youtubeProxyChanged)
    def youtubeProxy(self):
        return self._youtube.value

    @Property(str, notify=youtubeProxyChanged)
    def youtubeProxyStatus(self):
        return self._youtube.status

    @Slot(str)
    def saveYoutubeProxy(self, text):
        self._youtube.save(text)

    @Slot(str)
    def checkYoutubeProxy(self, text):
        self._youtube.check(text, self._run)

    @Property(bool, notify=playStateChanged)
    def playing(self) -> bool:
        return self._is_playing() or self._wants_play

    @Property(bool, notify=playStateChanged)
    def loading(self) -> bool:
        return self._loading

    @Property(int, notify=positionChanged)
    def position(self) -> int:
        pending = self._features.pending
        return int(self._player.position() if pending is None else pending)

    @Property(int, notify=durationChanged)
    def duration(self) -> int:
        track = self._track()
        return int(self._player.duration() or (track.duration * 1000 if track else 0))

    @Property(bool, notify=modeChanged)
    def shuffle(self) -> bool:
        return self._shuffle

    @Property(int, notify=modeChanged)
    def repeatMode(self) -> int:
        return self._repeat

    # --- источник и аккаунт ----------------------------------------------

    @Slot(str)
    def setSource(self, source: str) -> None:
        if source == YANDEX and not self._token:
            self._set_status("Чтобы искать в Яндексе, войди в аккаунт в «Медиатеке»")
            return
        if source != self._source:
            self._source = source
            self._search_gen += 1  # предзагрузка из выдачи прежнего источника — отмена
            self._settings.setValue(SOURCE_KEY, source)
            self.sourceChanged.emit()

    @Slot(str)
    def saveToken(self, token: str) -> None:
        token = token.strip()
        if not token:
            return
        self._account = "Проверяем токен…"
        self.accountChanged.emit()
        self._run(
            sources.check_yandex_token,
            (token,),
            lambda who: self._on_account(token, who),
            lambda text: self._on_account_failed(text),
        )

    @Slot()
    def checkAccount(self) -> None:
        if self._token:
            self._run(
                sources.check_yandex_token,
                (self._token,),
                lambda who: self._on_account(self._token, who),
                lambda text: self._on_account_failed(text),
            )

    def _on_account(self, token: str, who: str) -> None:
        if token != self._token:
            self._clear_yandex_library()  # другой аккаунт — чужой кэш не показываем
        self._token = token
        self._settings.setValue(TOKEN_KEY, token)
        self._account = who
        self.accountChanged.emit()
        self.setSource(YANDEX)
        self._refresh_library()
        self.refreshHome()

    def _on_account_failed(self, text: str) -> None:
        if text == sources.OFFLINE:
            # Без сети токен не проверить, но и плохим он от этого не стал:
            # вход остаётся, скачанное играет, проверим снова через 30 с.
            self._account = "Нет сети — вход проверим позже"
            QTimer.singleShot(30_000, self.checkAccount)
        else:
            self._account = f"Токен не подошёл: {text}"
        self.accountChanged.emit()

    @Slot()
    def logout(self) -> None:
        self._token = ""
        self._settings.setValue(TOKEN_KEY, "")
        self._clear_yandex_library()
        self._account = ""
        self.accountChanged.emit()
        self.setSource(YOUTUBE)

    # --- поиск ------------------------------------------------------------

    @Slot(str)
    def search(self, query: str) -> None:
        """Поиск по Enter или смене источника: запрос — в недавние."""
        self._flow.edited(query)
        self._search(query, remember=True)

    @Slot(str)
    def queryEdited(self, text: str) -> None:
        """Текст в поле изменился (QML зовёт на каждое изменение).

        Выдача на экране не трогается: ответ на начало запроса остаётся и
        дальше (см. search_flow). Отменяется только предзагрузка первого
        трека, если запрос поменялся."""
        if self._flow.edited(text):
            self._search_gen += 1

    @Slot(str)
    def searchAsYouType(self, query: str) -> None:
        """Поиск по мере ввода: в недавние попадёт, только если из выдачи что-то включат."""
        if self._flow.edited(query):
            self._search_gen += 1
        self._search(query, remember=False)

    def _search(self, query: str, *, remember: bool) -> None:
        query = query.strip()
        if not query:
            return
        if remember:
            self._remember_query(query)
        source = self._source
        if query == self._shown_query and self._shown_source == source and not remember:
            return  # тот же запрос уже на экране
        key = (source, query.casefold())
        cached = self._search_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < SEARCH_CACHE_S:
            self._set_status("")
            self._show_results(query, source, cached[1])
            return
        if self._flow.request(query, source):
            self._start_search(query, source)

    def _start_search(self, query: str, source: str) -> None:
        self._set_status("")  # прошлая ошибка не висит над новым поиском
        self._set_searching(True)
        # Если в строку поиска вставили прямую ссылку на YouTube — ищем по ней
        # сразу, даже если сейчас выбран чип Яндекса или SoundCloud.
        shared = share_links.parse_shared_text(query)
        if shared is not None and shared.source == YOUTUBE:
            fn, args = sources.search_youtube, (query,)
        elif source == YANDEX:
            fn, args = sources.search_yandex_all, (self._token, query)
        elif source == SOUNDCLOUD:
            fn, args = sources.search_soundcloud, (query,)
        else:
            fn, args = sources.search_youtube, (query,)
        key = (source, query.casefold())

        def done(results) -> None:
            self._search_cache[key] = (time.monotonic(), results)
            while len(self._search_cache) > SEARCH_CACHE_LIMIT:  # старейший — вон
                self._search_cache.pop(next(iter(self._search_cache)))
            show, nxt = self._flow.finished(query, source, self._source)
            if show:
                self._set_status("")
                self._show_results(query, source, results)
            self._continue_search(nxt)

        def failed(text: str) -> None:
            show, nxt = self._flow.failed(query, source, self._source)
            if show:
                self._shown_query = ""  # не удалось — тот же запрос можно повторить
                self._set_status(_search_error(text, source))
            self._continue_search(nxt)

        self._run(fn, args, done, failed)

    def _continue_search(self, nxt) -> None:
        """Следующий запрос из очереди или конец поиска."""
        if nxt is None:
            self._set_searching(False)
            return
        query, source = nxt
        key = (source, query.casefold())
        cached = self._search_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < SEARCH_CACHE_S:
            show, nxt = self._flow.finished(query, source, self._source)
            if show:
                self._show_results(query, source, cached[1])
            self._continue_search(nxt)
            return
        self._start_search(query, source)

    def _set_searching(self, value: bool) -> None:
        if value != self._searching:
            self._searching = value
            self.searchingChanged.emit()

    def _show_results(self, query: str, source: str, results) -> None:
        self._shown_query, self._shown_source = query, source
        self._flow.shown(query, source)
        self._search_gen += 1  # прежняя предзагрузка первого трека уже не нужна
        self._last_query = query  # сыграют из выдачи — в недавние этот запрос
        self._on_results(results)

    def _on_results(self, results) -> None:
        if isinstance(results, dict):
            top = results["tracks"][0] if results["tracks"] else None
        else:
            top = results[0] if results else None
        if top is not None:  # чаще всего касаются первого — ссылку заранее
            # Не сразу: пока человек печатает, предзагрузка (для YouTube — это
            # разбор yt-dlp) отнимала GIL у ввода. Через 1,5 с, если запрос
            # не сменился.
            gen = self._search_gen
            QTimer.singleShot(
                1500, lambda: gen == self._search_gen and self._prefetch_result(top)
            )
        extras: dict = {}
        if isinstance(results, dict):  # Яндекс: поиск по всему
            extras = {k: v for k, v in results.items() if k != "tracks"}
            results = results["tracks"]
        # Сначала блоки Яндекса: от них зависит, какой список на экране
        # (обычный или «по всему») — строки создаёт только видимый.
        self._search_extras = extras
        self.searchExtrasChanged.emit()
        self._results.set_items(results)
        empty = not results and not any(extras.get(k) for k in ("artists", "albums", "playlists"))
        self._set_status("Ничего не нашлось" if empty else "")

    # --- воспроизведение --------------------------------------------------

    @Slot(int)
    def playResult(self, row: int) -> None:
        self.playFrom("results", row)

    def _play_at(self, row: int, position: int = 0) -> None:
        if not 0 <= row < len(self._queue):
            return
        self._wave_feedback_end()
        self._prefetch.new_track()
        generation = self._features.start(self._queue[row], position)
        self._current = row
        self._planned_next = None
        self._retried = None
        self._fallback_tried = None
        self._stream_retries = 0
        self._wants_play = True
        self._loading = True
        self._wave_next_pending = False
        # Сразу обрываем старый буфер прокси и глушим вывод на время загрузки,
        # чтобы запоздавший prepareAsync предыдущего трека не прорвался в звук.
        self._stop_proxy_buffering()
        self._set_muted(True)
        self._player.stop()
        self._player.setSource(QUrl())
        self._features.save()
        self.positionChanged.emit()
        self.trackChanged.emit()
        self.likesChanged.emit()
        self.playStateChanged.emit()
        self.durationChanged.emit()
        self._sync_controls()
        self._wave_top_up()
        result = self._queue[row]
        self._load_palette(result)
        local = self._offline.path(result)
        if local is not None:  # скачан — играем файл, сеть не нужна
            self._offline.touch(result)
            QTimer.singleShot(
                0, lambda: self._on_resolved(generation, QUrl.fromLocalFile(str(local)).toString())
            )
            return
        self._run(
            sources.resolve,
            (result, self._token, self._proxy),
            lambda url: self._on_resolved(generation, url),
            lambda text: self._on_resolve_failed(text) if generation == self._features.generation else None,
        )

    def _load_palette(self, result: Result) -> None:
        """Цвета из обложки: обложка качается в фоне, палитра — по готовности."""

        def work() -> art.Palette:
            return art.palette_from(art.load_cover(result.cover))

        def done(palette: art.Palette) -> None:
            if self._track() is result:
                self._palette = palette
                self.paletteChanged.emit()

        self._run(work, (), done, lambda _: None)

    def _on_resolved(self, generation: int, url: str) -> None:
        row = self._current
        if generation != self._features.generation or row < 0:
            return  # пока искали ссылку, выбрали другой трек
        self._loading = False
        self._set_status("")
        self._remember(self._queue[row])
        if self._wave is not None:
            self._started_at = (self._queue[row], 0)
            self._run(
                self._wave.started, (self._queue[row],), lambda _: None, lambda _: None
            )
        if not self._proxy.is_proxied(url):
            self._stop_proxy_buffering()  # файл с телефона или HLS: буфер не нужен
        self._set_muted(False)
        self._player.setSource(QUrl(url))
        self._player.play()
        self._schedule_resume()

    def _prefetch_tick(self, position: int) -> None:
        if self._loading or not self._is_playing() or self._repeat == REPEAT_ONE:
            return
        self._planned_next = self._next_index(manual=False)
        row = self._planned_next
        if row is None or row == self._current:
            return
        target = self._queue[row]
        if self._prefetch.due(target, position, self.duration):
            self._prefetch_result(target, self._prefetch.generation)

    def _on_resolve_failed(self, text: str) -> None:
        current = self._track()
        if (
            self._auto_fallback
            and current is not None
            and current.source != YOUTUBE
            and self._fallback_tried != current
            and not sources.youtube_limit.minutes()
        ):
            self._fallback_tried = current
            gen = self._features.generation
            row = self._current
            self._set_status("Ищем замену на YouTube…")

            def found_cb(found: Result | None) -> None:
                if gen != self._features.generation or not (0 <= row < len(self._queue)):
                    return
                if self._queue[row] != current:
                    return
                if found is None:
                    self._finish_resolve_failed(text)
                    return
                self._queue[row] = found
                self._queue_model.set_items(self._queue)
                self.trackChanged.emit()
                self._flash("Играем замену с YouTube")
                self._run(
                    sources.resolve,
                    (found, self._token, self._proxy),
                    lambda url: self._on_resolved(gen, url),
                    lambda err: self._finish_resolve_failed(err) if gen == self._features.generation else None,
                )

            self._run(
                sources.find_youtube_fallback,
                (current,),
                found_cb,
                lambda _err: self._finish_resolve_failed(text) if gen == self._features.generation else None,
            )
            return
        self._finish_resolve_failed(text)

    def _finish_resolve_failed(self, text: str) -> None:
        self._loading = False
        self._wants_play = False
        self._set_muted(False)
        self._set_status(text)
        self.playStateChanged.emit()
        self._sync_controls()

    def _prefetch_result(self, result: Result, generation=None) -> None:
        """Ссылку разобрать заранее: YouTube — секунды, Яндекс и SoundCloud —
        запросы к API. Готовая лежит в кэше sources, касание играет сразу."""
        if self._offline.has(result) or (result.source == YOUTUBE and sources.youtube_limit.minutes()):
            return
        if result.source == YANDEX and not self._token:
            return
        self._run(
            self._prefetch.resolve,
            (result, self._token, self._proxy, generation),
            lambda _: None,
            lambda _: None,
        )

    def _on_player_error(self, _error: object, text: str) -> None:
        """Ссылка из кэша могла протухнуть: один раз берём свежую и играем.

        Поток через прокси, а его буфер жив — это обрыв сети: прокси сам
        докачает трек, когда она вернётся. Не переключаемся и не берём
        ссылку заново, а через паузу просим тот же адрес с той же позиции."""
        track = self._track()
        url = self._player.source().toString()
        if (
            track is not None
            and self._wants_play
            and self._proxy.is_proxied(url)
            and self._proxy.buffering(url)
            and self._stream_retries < STREAM_RETRIES
        ):
            self._stream_retries += 1
            self._wait_for_network(url)
            return
        if (
            track is not None
            and self._wants_play
            and self._proxy.is_proxied(url)
            and "/d/" in url
            and not self._proxy.buffering(url)
        ):
            # Прямой файл не пошёл через прокси (сервер без Range?) — играем
            # ссылку напрямую, как до буфера: без него, но со звуком.
            self._play_direct(track, text)
            return
        if (
            track is None
            or not self._wants_play
            or self._retried is track
            or self._offline.path(track) is not None
        ):
            self._set_status(f"Ошибка плеера: {text}")
            return
        self._retried = track
        sources.forget_link(track)
        generation, position = self._features.generation, self.position
        self._loading = True
        self.playStateChanged.emit()

        def done(url: str) -> None:
            if generation != self._features.generation:
                return
            self._loading = False
            self._player.setSource(QUrl(url))
            if position > 0:
                self._player.setPosition(position)
            self._player.play()
            self.playStateChanged.emit()

        def failed(_text: str) -> None:
            if generation == self._features.generation:
                self._on_resolve_failed(f"Ошибка плеера: {text}")

        self._run(
            lambda: sources.resolve(track, self._token, self._proxy, fresh=True),
            (),
            done,
            failed,
        )

    def _play_direct(self, track: Result, text: str) -> None:
        position = self._player.position()
        generation = self._features.generation
        self._retried = track  # прямая ссылка уже свежая: второй раз не берём

        def done(url: str) -> None:
            if self._track() is not track or generation != self._features.generation:
                return  # пока ждали, включили другое (в том числе на той же строке)
            self._player.setSource(QUrl(url))
            if position > 0:
                self._player.setPosition(position)
            self._player.play()

        def failed(_text: str) -> None:
            if self._track() is track:
                self._on_resolve_failed(f"Ошибка плеера: {text}")

        self._run(
            lambda: sources.resolve(track, self._token, None, fresh=True), (), done, failed
        )

    def _wait_for_network(self, url: str) -> None:
        track, position = self._track(), self._player.position()
        generation = self._features.generation
        self._loading = True
        self._set_status("Нет сети — трек продолжится, когда она появится")
        self.playStateChanged.emit()

        def again() -> None:
            if (
                self._track() is not track
                or generation != self._features.generation
                or not self._wants_play
            ):
                return
            self._player.setSource(QUrl(url))
            if position > 0:
                self._player.setPosition(position)
            self._player.play()

        QTimer.singleShot(STREAM_RETRY_MS, again)

    def _next_index(self, *, manual: bool) -> int | None:
        count = len(self._queue)
        if count == 0:
            return None
        if self._repeat == REPEAT_ONE and not manual:
            return self._current
        if self._shuffle and count > 1:
            planned = self._planned_next  # уже выбран и предзагружен
            if planned is not None and planned < count and planned != self._current:
                return planned
            choices = [i for i in range(count) if i != self._current]
            return random.choice(choices)
        following = self._current + 1
        if following < count:
            return following
        if self._wave is not None:
            return None  # волна догрузится, по кругу не идём
        return 0 if self._repeat == REPEAT_ALL else None

    @Slot()
    def toggle(self) -> None:
        if self._is_playing():
            self._wants_play = False
            self._player.pause()
        elif self._loading and self._wants_play:
            self._features.pause_loading(self.position)
            self._clear_playback()
            self.checkpoint()
        elif self._track() is None:
            return
        elif self._player.source().isEmpty():
            self._play_at(self._current, self.position)
        else:
            self._wants_play = True
            self._set_muted(False)
            self._player.play()
        self.playStateChanged.emit()

    @Slot()
    def next(self) -> None:
        row = self._next_index(manual=True)
        if row is not None:
            self._play_at(row)
        elif self._wave is not None:
            # Дошли до конца текущей пачки волны: запоминаем клик и сразу
            # переключим трек, как только _wave_top_up принесёт следующую порцию.
            self._wave_next_pending = True
            self._set_status("Подгружаем волну…")
            self._wave_top_up()

    @Slot()
    def previous(self) -> None:
        # Как в плеерах: больше 3 с от начала — к началу этого же трека.
        if self.position > 3000:
            self.seek(0)
        elif self._current > 0:
            self._play_at(self._current - 1)

    @Slot(int)
    def seek(self, ms: int) -> None:
        self._features.clock.reset_position()
        if self._features.pending is not None:
            self._features.pending = max(0, ms)
            self.positionChanged.emit()
        else:
            self._player.setPosition(max(0, ms))
        self._sync_controls()

    @Slot()
    def toggleShuffle(self) -> None:
        self._prefetch.reset()
        self._planned_next = None
        self._shuffle = not self._shuffle
        self.modeChanged.emit()

    @Slot()
    def cycleRepeat(self) -> None:
        self._prefetch.reset()
        self._repeat = (self._repeat + 1) % 3
        self.modeChanged.emit()

    def _is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _position_tick(self, ms: int) -> None:
        self._features.sample(ms, self._is_playing())
        if self._is_playing():
            self._features.save(force=False)
            if ms >= SMART_CACHE_AFTER_MS and self._smart_cache_mb > 0:
                track = self._track()
                if track is not None and track != self._cache_armed_for:
                    self._cache_armed_for = track
                    self._enqueue_auto_cache(track)

    def _schedule_resume(self, *_):
        if self._features.pending is not None and self._is_playing():
            # Android и FFmpeg могут сбросить раннюю перемотку при запуске.
            QTimer.singleShot(0, self, self._resume_seek)

    def _resume_seek(self):
        pos = self._features.pending
        if pos is None or self._player.source().isEmpty() or not self._is_playing():
            return
        if pos and not self._player.isSeekable():
            if self._player.mediaStatus() != QMediaPlayer.MediaStatus.BufferedMedia:
                return
            self._flash("Поток не поддерживает перемотку")
            pos = 0
        self._features.pending = None
        if pos:
            self._player.setPosition(pos)
        self.positionChanged.emit()

    def _set_muted(self, muted: bool) -> None:
        if self._audio is not None:
            self._audio.setMuted(muted)

    def _stop_proxy_buffering(self) -> None:
        stop = getattr(self._proxy, "stop_buffering", None)
        if callable(stop):
            stop()

    def _clear_playback(self):
        self._wants_play = self._loading = False
        self._set_muted(False)
        self._player.stop()
        self._player.setSource(QUrl())
        self.positionChanged.emit()
        self.durationChanged.emit()
        self.playStateChanged.emit()
        if self._track() is None:
            self._controls.release()

    def _on_play_state(self, *_: object) -> None:
        if self._loading and self._is_playing():
            # Запоздавший prepareAsync от прошлого трека при быстром перелистывании.
            self._player.stop()
            return
        if (
            not self._loading
            and self._is_playing()
            and self._audio is not None
            and self._audio.isMuted()
        ):
            self._audio.setMuted(False)
        self._prefetch.playing(self._is_playing())
        self._schedule_resume()
        self._features.sample(self._player.position(), self._is_playing())
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
            self._features.checkpoint()
        self.playStateChanged.emit()
        self._sync_controls()

    def _on_duration(self, *_: object) -> None:
        self.durationChanged.emit()
        self._sync_controls()

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        self._schedule_resume()
        if status == QMediaPlayer.MediaStatus.BufferedMedia and self._stream_retries:
            if self._status.startswith("Нет сети"):
                self._set_status("")  # сеть вернулась, играем дальше
            self._loading = False
            self.playStateChanged.emit()
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            duration = self._player.duration()
            if (
                duration > 0
                and self._player.position() < duration - EARLY_END_MS
                and self._proxy.is_proxied(self._player.source().toString())
            ):
                # Поток кончился раньше трека — обрыв, а не конец: не листаем.
                self._on_player_error(None, "поток оборвался")
                return
            if self._sleep_end_of_track:  # таймер «до конца трека»
                self.setSleep(0)
                self._wants_play = False
                self.playStateChanged.emit()
                self._sync_controls()
                return
            row = self._next_index(manual=False)
            if row is None:
                self._wants_play = False
                self.playStateChanged.emit()
                self._sync_controls()
            else:
                self._play_at(row)

    # --- плашка в шторке --------------------------------------------------

    def _sync_controls(self) -> None:
        track = self._track()
        if track is None:
            return
        self._controls.update(
            track.title,
            track.artist,
            self.playing,
            self._player.position(),
            self.duration,
            self._controls_cover(track),
            self._wave_name if self._wave is not None else SOURCE_LABELS.get(track.source, ""),
            self._is_liked(track),
            self._repeat,
        )

    def _controls_cover(self, track: Result) -> str:
        """Файл обложки для плашки; нет на диске — скачать в фоне и обновить."""
        url = track.cover if track.cover.startswith("https://") else ""
        if not url:
            return ""
        path = art.cover_file(url)
        if path.exists():
            return str(path)
        if url != self._controls_cover_job:
            self._controls_cover_job = url

            def loaded(_image) -> None:
                current = self._track()
                if current is not None and current.cover == url:
                    self._sync_controls()

            self._run(art.load_cover, (url,), loaded, lambda _text: None)
        return ""

    def _poll_controls(self) -> None:
        """Кнопки плашки: Java складывает нажатия в очередь, забираем здесь."""
        while (command := self._controls.poll()) >= 0:
            if command == PLAY and not self.playing:
                self.toggle()
            elif command == PAUSE and self.playing:
                self.toggle()
            elif command == NEXT:
                self.next()
            elif command == PREV:
                self.previous()
            elif command == LIKE:
                self.toggleLike()
            elif command == REPEAT:
                self.cycleRepeat()
            elif command >= SEEK_BASE:
                self.seek(command - SEEK_BASE)
        while shared := self._controls.poll_shared():
            self.openSharedText(shared)

    @Slot()
    def checkpoint(self):
        self._features.checkpoint()

    @Slot(str, int)
    def editQueue(self, action, row):
        self._features.change_queue(action, row)
        if self.queueUndoAvailable:
            self._undo_timer.start()

    @Slot()
    def undoQueue(self):
        self._features.undo_removal()

    @Property(bool, notify=queueEditChanged)
    def queueUndoAvailable(self):
        return self._features.undo is not None

    @Slot(str)
    def saveQueuePlaylist(self, name):
        if self._queue:
            self._create_playlist(name, list(self._queue))

    @Property("QVariantMap", notify=statsChanged)
    def statsReport(self):
        return self._features.report

    @Slot(int)
    def requestStats(self, days):
        self._features.request(days)

    @Slot(int, object)
    def _receive_stats(self, request, report):
        if request == self._features.report_id and report != self._features.report:
            self._features.report = report
            self.statsChanged.emit()

    @Slot()
    def clearStats(self):
        self._features.clear_stats()

    @Slot(int)
    def playStatsTrack(self, row):
        self._features.play_top(row)

    def shutdown(self) -> None:
        self._features.close()
        self._controls.release()
        self._proxy.close()

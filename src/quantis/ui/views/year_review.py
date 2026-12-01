"""Итоги года — полноэкранные «истории» поверх окна.

Всё рисуется QPainter: так анимации (отсчёт чисел, выезд строк, дрейф фона)
не дёргают раскладку. Слайд — функция ``paint(painter, rect, t)``, где ``t`` —
секунды с его начала. Кнопки действий — настоящие QPushButton внизу.
Последний слайд — постер; его же ``render_card`` сохраняет в PNG 1080×1920.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QStandardPaths,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QDesktopServices,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from quantis.database.year_review import YearReview
from quantis.models import Track
from quantis.ui.cover_accent import CoverPalette, lerp_color, palette_from_image
from quantis.ui.viewmodels.stats_vm import YearReviewData
from quantis.ui.views.widgets.cover_art import (
    CoverDecoder,
    load_track_cover,
    paint_rounded_cover,
    request_track_cover,
)

SLIDE_SECONDS = 7.0
_FPS_MS = 16
_HOLD_PAUSE_S = 0.25
_SITE = "quantis-player.ru"

MONTHS = (
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
)  # fmt: skip
MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)  # fmt: skip
MONTHS_SHORT = ("Я", "Ф", "М", "А", "М", "И", "И", "А", "С", "О", "Н", "Д")
WEEKDAYS_ACC = (
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
)  # fmt: skip


@dataclass(frozen=True)
class _Scheme:
    accent: QColor
    accent2: QColor
    deep: QColor

    def palette(self) -> CoverPalette:
        return CoverPalette(self.accent, self.accent2, self.deep)


def _scheme(a: str, b: str, d: str) -> _Scheme:
    return _Scheme(QColor(a), QColor(b), QColor(d))


SCHEMES = (
    _scheme("#8B3DFF", "#FF2E9A", "#14002E"),  # фиолетовый закат
    _scheme("#00C8FF", "#5B4BFF", "#00122A"),  # электрик
    _scheme("#00E59B", "#00A3FF", "#00180F"),  # мята
    _scheme("#FF6B3D", "#FF2E63", "#220505"),  # коралл
    _scheme("#FFD23F", "#FF7A00", "#1E1100"),  # солнце
    _scheme("#C6FF3D", "#2EE6A6", "#0C1600"),  # лайм
)


# --------------------------------------------------------------- утилиты


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def group_digits(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")


def personality(hours: tuple[int, ...]) -> tuple[str, str]:
    """Название слушателя по пиковому часу и строка-пояснение."""
    if not any(hours):
        return "Слушатель-загадка", "Ритм ещё складывается"
    peak = max(range(24), key=lambda h: hours[h])
    if 5 <= peak <= 10:
        return "Ранняя пташка", "Музыка у тебя — вместо будильника"
    if 11 <= peak <= 16:
        return "Дневной слушатель", "Саундтрек к делам и дороге"
    if 17 <= peak <= 21:
        return "Вечерний мечтатель", "Лучшие треки — после заката"
    return "Ночная сова", "Самое громкое — когда все спят"


def minutes_comparison(minutes: int) -> str:
    days = minutes / 1440
    if days >= 1.5:
        return f"Это {days:.1f}".replace(".", ",") + " суток музыки без перерыва"
    if days >= 1:
        return "Больше суток музыки без перерыва"
    films = minutes // 110
    if films >= 2:
        return f"Как {films} {plural(films, 'полнометражный фильм', 'полнометражных фильма', 'полнометражных фильмов')}"
    hours = minutes // 60
    if hours >= 1:
        return f"Это {hours} {plural(hours, 'час', 'часа', 'часов')} в наушниках"
    return "Главное — начать"


def _ease(t: float, delay: float = 0.0, duration: float = 0.7) -> float:
    """Cubic ease-out от 0 до 1, стартует через ``delay`` секунд."""
    x = (t - delay) / duration if duration > 0 else 1.0
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def _display_font(px: float, weight: QFont.Weight = QFont.Weight.Bold) -> QFont:
    font = QFont()
    font.setFamilies(["Unbounded", "Manrope"])
    font.setPixelSize(max(6, int(px)))
    font.setWeight(weight)
    return font


def _text_font(px: float, weight: QFont.Weight = QFont.Weight.Medium) -> QFont:
    font = QFont()
    font.setFamilies(["Manrope"])
    font.setPixelSize(max(6, int(px)))
    font.setWeight(weight)
    return font


def _kicker_font(px: float) -> QFont:
    font = _text_font(px, QFont.Weight.Bold)
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 118)
    return font


def _with_alpha(color: QColor, alpha: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, color.alphaF() * alpha)))
    return c


_WHITE = QColor(255, 255, 255)


def _fit_font(
    make: Callable[[float], QFont], text: str, px: float, width: float
) -> QFont:
    """Самый крупный шрифт до ``px``, в котором ``text`` влезает в ``width``."""
    font = make(px)
    advance = QFontMetricsF(font).horizontalAdvance(text)
    if advance > width > 0:
        # Ширина растёт с кеглем не строго линейно — берём с запасом.
        font = make(max(10.0, px * width / advance * 0.96))
    return font


def _draw_text(
    p: QPainter,
    rect: QRectF,
    text: str,
    font: QFont,
    color: QColor,
    alpha: float = 1.0,
    align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
    dy: float = 0.0,
    elide: bool = True,
) -> float:
    """Рисует строку, возвращает её высоту (чтобы складывать колонкой)."""
    if alpha <= 0.001:
        return QFontMetricsF(font).height()
    metrics = QFontMetricsF(font)
    if elide:
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
    p.save()
    p.setFont(font)
    p.setPen(_with_alpha(color, alpha))
    p.drawText(rect.translated(0, dy), int(align), text)
    p.restore()
    return metrics.height()


def _gradient_text(
    p: QPainter,
    center: QPointF,
    text: str,
    font: QFont,
    a: QColor,
    b: QColor,
    alpha: float = 1.0,
) -> QRectF:
    """Крупный текст с градиентной заливкой, отцентрованный по ``center``."""
    path = QPainterPath()
    path.addText(QPointF(0, 0), font, text)
    # У Unbounded контуры глифов пересекаются: OddEven вырезал бы дыры.
    path.setFillRule(Qt.FillRule.WindingFill)
    box = path.boundingRect()
    path.translate(center.x() - box.center().x(), center.y() - box.center().y())
    box = path.boundingRect()
    grad = QLinearGradient(box.topLeft(), box.bottomRight())
    grad.setColorAt(0.0, _with_alpha(_WHITE, alpha))
    grad.setColorAt(0.45, _with_alpha(lerp_color(_WHITE, a, 0.55), alpha))
    grad.setColorAt(1.0, _with_alpha(lerp_color(a, b, 0.5), alpha))
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.fillPath(path, grad)
    p.restore()
    return box


_COVER_BUCKETS = (64, 128, 256, 512)


def _cover(track: Track | None, size: int, sync: bool = False) -> QPixmap | None:
    """Обложка ближайшего большего размера из ``_COVER_BUCKETS``.

    Размер в анимации меняется каждый кадр: запрос «как есть» давал бы новый
    ключ кэша и новое декодирование на каждый кадр.
    """
    if track is None:
        return None
    size = next((b for b in _COVER_BUCKETS if b >= size), _COVER_BUCKETS[-1])
    return load_track_cover(track, size) if sync else request_track_cover(track, size)


def _paint_cover(
    p: QPainter,
    rect: QRectF,
    track: Track | None,
    label: str,
    *,
    round_: bool = False,
    radius: int = 14,
    sync: bool = False,
) -> None:
    size = max(8, int(rect.width()))
    pixmap = _cover(track, size, sync)
    p.save()
    if round_:
        clip = QPainterPath()
        clip.addEllipse(rect)
        p.setClipPath(clip)
        radius = size // 2
    paint_rounded_cover(
        p,
        rect.toRect(),
        label=label or "?",
        pixmap=pixmap,
        source_key=track.source if track is not None else "",
        radius=radius,
        with_badge=False,
    )
    p.restore()


def paint_backdrop(p: QPainter, rect: QRectF, pal: CoverPalette, t: float) -> None:
    """Глубокий фон и три дрейфующих световых пятна."""
    p.fillRect(rect, lerp_color(pal.deep, QColor(0, 0, 0), 0.25))
    w, h = rect.width(), rect.height()
    blobs = (
        (pal.accent, 0.22, 0.25, 0.62, 0.0),
        (pal.accent2, 0.80, 0.70, 0.70, 2.1),
        (lerp_color(pal.accent, pal.accent2, 0.5), 0.60, 0.12, 0.45, 4.2),
    )
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    for color, fx, fy, fr, phase in blobs:
        cx = rect.left() + w * (fx + 0.08 * math.sin(t * 0.23 + phase))
        cy = rect.top() + h * (fy + 0.07 * math.cos(t * 0.19 + phase))
        radius = max(w, h) * fr * (1 + 0.06 * math.sin(t * 0.31 + phase))
        grad = QRadialGradient(QPointF(cx, cy), radius)
        grad.setColorAt(0.0, _with_alpha(color, 0.55))
        grad.setColorAt(0.5, _with_alpha(color, 0.16))
        grad.setColorAt(1.0, _with_alpha(color, 0.0))
        p.setBrush(grad)
        p.drawEllipse(QPointF(cx, cy), radius, radius)
    # Виньетка — чтобы текст по краям читался.
    vignette = QRadialGradient(rect.center(), max(w, h) * 0.75)
    vignette.setColorAt(0.55, QColor(0, 0, 0, 0))
    vignette.setColorAt(1.0, QColor(0, 0, 0, 140))
    p.setBrush(vignette)
    p.drawRect(rect)
    p.restore()


# --------------------------------------------------------------- слайды


@dataclass
class _Ctx:
    data: YearReviewData
    pal: CoverPalette
    s: float
    """Масштаб: 1.0 при короткой стороне окна 900 px."""
    full_state: str = "idle"
    full_message: str = ""

    @property
    def review(self) -> YearReview:
        return self.data.review


@dataclass(frozen=True)
class _Slide:
    key: str
    paint: Callable[[QPainter, QRectF, float, _Ctx], None]
    scheme: int
    palette_track: Callable[[YearReviewData], Track | None] | None = None
    actions: tuple[tuple[str, str], ...] = ()
    """(подпись, id действия); первое — основная кнопка."""


def _column(p, r, t, c, kicker: str, delay: float = 0.0) -> float:
    """Надзаголовок слайда; возвращает y, с которого рисовать дальше."""
    y = r.top() + 8 * c.s
    a = _ease(t, delay, 0.6)
    _draw_text(
        p,
        QRectF(r.left(), y, r.width(), 40 * c.s),
        kicker.upper(),
        _kicker_font(15 * c.s),
        lerp_color(_WHITE, c.pal.accent, 0.35),
        a,
        dy=(1 - a) * 12,
    )
    return y + 54 * c.s


def _slide_intro(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s = c.s
    a = _ease(t, 0.1, 0.7)
    _draw_text(
        p,
        QRectF(r.left(), r.center().y() - 230 * s, r.width(), 40 * s),
        "QUANTIS · ИТОГИ ГОДА",
        _kicker_font(16 * s),
        _WHITE,
        a * 0.8,
        dy=(1 - a) * 14,
    )
    y_ease = _ease(t, 0.25, 1.1)
    _gradient_text(
        p,
        QPointF(r.center().x(), r.center().y() - 40 * s + (1 - y_ease) * 60 * s),
        str(c.review.year),
        _display_font(min(230 * s, r.width() / 3.1)),
        c.pal.accent,
        c.pal.accent2,
        y_ease,
    )
    b = _ease(t, 0.9, 0.8)
    _draw_text(
        p,
        QRectF(r.left(), r.center().y() + 90 * s, r.width(), 50 * s),
        "Год, который звучал по-твоему",
        _text_font(30 * s, QFont.Weight.DemiBold),
        _WHITE,
        b,
        dy=(1 - b) * 16,
    )
    pulse = 0.55 + 0.45 * math.sin(t * 3.0)
    _draw_text(
        p,
        QRectF(r.left(), r.bottom() - 40 * s, r.width(), 30 * s),
        "Нажми или листай стрелками  →",
        _text_font(15 * s),
        _WHITE,
        _ease(t, 1.8, 0.6) * (0.35 + 0.35 * pulse),
    )


def _slide_minutes(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s, rv = c.s, c.review
    _column(p, r, t, c, "Время в эфире")
    count = int(rv.minutes * _ease(t, 0.3, 1.8))
    _gradient_text(
        p,
        QPointF(r.center().x(), r.center().y() - 50 * s),
        group_digits(count),
        _display_font(min(170 * s, r.width() / max(3.2, len(str(rv.minutes)) * 0.78))),
        c.pal.accent,
        c.pal.accent2,
        _ease(t, 0.2, 0.5),
    )
    a = _ease(t, 0.6, 0.7)
    _draw_text(
        p,
        QRectF(r.left(), r.center().y() + 55 * s, r.width(), 50 * s),
        plural(rv.minutes, "минута музыки", "минуты музыки", "минут музыки"),
        _text_font(34 * s, QFont.Weight.Bold),
        _WHITE,
        a,
        dy=(1 - a) * 14,
    )
    b = _ease(t, 1.6, 0.7)
    _draw_text(
        p,
        QRectF(r.left(), r.center().y() + 120 * s, r.width(), 40 * s),
        minutes_comparison(rv.minutes),
        _text_font(22 * s),
        _WHITE,
        b * 0.85,
        dy=(1 - b) * 12,
    )
    tail = (
        f"{group_digits(rv.listens)} {plural(rv.listens, 'прослушивание', 'прослушивания', 'прослушиваний')}"
        f"  ·  {group_digits(rv.unique_tracks)} {plural(rv.unique_tracks, 'трек', 'трека', 'треков')}"
    )
    _draw_text(
        p,
        QRectF(r.left(), r.bottom() - 70 * s, r.width(), 30 * s),
        tail,
        _text_font(17 * s, QFont.Weight.DemiBold),
        _WHITE,
        _ease(t, 2.2, 0.6) * 0.75,
    )
    if not rv.exact:
        _draw_text(
            p,
            QRectF(r.left(), r.bottom() - 36 * s, r.width(), 26 * s),
            "Часть ранних прослушиваний посчитана приблизительно",
            _text_font(13 * s),
            _WHITE,
            _ease(t, 2.6, 0.6) * 0.45,
        )


def _slide_days(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s, rv = c.s, c.review
    y = _column(p, r, t, c, "Твой ритм года")
    count = int(rv.active_days * _ease(t, 0.3, 1.2))
    _gradient_text(
        p,
        QPointF(r.center().x(), y + 80 * s),
        str(count),
        _display_font(130 * s),
        c.pal.accent,
        c.pal.accent2,
        _ease(t, 0.2, 0.5),
    )
    a = _ease(t, 0.6, 0.6)
    y += 160 * s
    y += _draw_text(
        p,
        QRectF(r.left(), y, r.width(), 44 * s),
        plural(rv.active_days, "день с музыкой", "дня с музыкой", "дней с музыкой"),
        _text_font(30 * s, QFont.Weight.Bold),
        _WHITE,
        a,
        dy=(1 - a) * 12,
    )
    if rv.longest_streak > 1:
        b = _ease(t, 1.0, 0.6)
        _draw_text(
            p,
            QRectF(r.left(), y + 6 * s, r.width(), 34 * s),
            f"Самая длинная серия — {rv.longest_streak} "
            f"{plural(rv.longest_streak, 'день', 'дня', 'дней')} подряд",
            _text_font(20 * s),
            _WHITE,
            b * 0.85,
        )
    # 12 месяцев столбиками, лучший подсвечен.
    months = rv.months
    top = max(months) or 1
    best = max(range(12), key=lambda m: months[m])
    chart = QRectF(
        r.left() + r.width() * 0.06, r.bottom() - 210 * s, r.width() * 0.88, 150 * s
    )
    slot = chart.width() / 12
    bar_w = slot * 0.56
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    for m in range(12):
        grow = _ease(t, 1.2 + m * 0.06, 0.8)
        frac = months[m] / top
        h = max(4 * s, chart.height() * frac * grow)
        x = chart.left() + slot * m + (slot - bar_w) / 2
        bar = QRectF(x, chart.bottom() - h, bar_w, h)
        if m == best and months[m]:
            grad = QLinearGradient(bar.topLeft(), bar.bottomLeft())
            grad.setColorAt(0, c.pal.accent2)
            grad.setColorAt(1, c.pal.accent)
            p.setBrush(grad)
        else:
            p.setBrush(_with_alpha(_WHITE, 0.18 if months[m] else 0.07))
        p.drawRoundedRect(bar, bar_w / 2.6, bar_w / 2.6)
        _draw_text(
            p,
            QRectF(x - 10, chart.bottom() + 8 * s, bar_w + 20, 22 * s),
            MONTHS_SHORT[m],
            _text_font(13 * s, QFont.Weight.Bold),
            _WHITE,
            _ease(t, 1.2, 0.5) * (1.0 if m == best else 0.5),
            elide=False,
        )
    p.restore()
    if months[best]:
        _draw_text(
            p,
            QRectF(r.left(), r.bottom() - 30 * s, r.width(), 30 * s),
            f"Самый музыкальный месяц — {MONTHS[best]}",
            _text_font(18 * s, QFont.Weight.DemiBold),
            _WHITE,
            _ease(t, 2.0, 0.6) * 0.85,
        )


def _glow_ring(
    p: QPainter,
    center: QPointF,
    radius: float,
    pal: CoverPalette,
    t: float,
    alpha: float,
) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    halo = QRadialGradient(center, radius * 1.6)
    halo.setColorAt(0.55, _with_alpha(pal.accent, 0.45 * alpha))
    halo.setColorAt(1.0, _with_alpha(pal.accent, 0.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(halo)
    p.drawEllipse(center, radius * 1.6, radius * 1.6)
    cone = QConicalGradient(center, -t * 60)
    cone.setColorAt(0.0, _with_alpha(pal.accent, alpha))
    cone.setColorAt(0.5, _with_alpha(pal.accent2, alpha))
    cone.setColorAt(1.0, _with_alpha(pal.accent, alpha))
    pen = QPen(cone, max(3.0, radius * 0.045))
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(center, radius * 1.08, radius * 1.08)
    p.restore()


def _slide_top_artist(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s, rv = c.s, c.review
    artist = rv.top_artists[0]
    cover = c.data.artist_covers[0] if c.data.artist_covers else None
    y = _column(p, r, t, c, "Артист года")
    radius = min(130 * s, r.height() * 0.2)
    pop = _ease(t, 0.2, 0.9)
    center = QPointF(r.center().x(), y + radius * 1.25)
    _glow_ring(p, center, radius * (0.85 + 0.15 * pop), c.pal, t, pop)
    rad = radius * (0.85 + 0.15 * pop)
    p.setOpacity(pop)
    _paint_cover(
        p,
        QRectF(center.x() - rad, center.y() - rad, rad * 2, rad * 2),
        cover,
        artist.name,
        round_=True,
    )
    p.setOpacity(1.0)
    y = center.y() + radius * 1.5
    a = _ease(t, 0.7, 0.7)
    name_font = _fit_font(_display_font, artist.name, 64 * s, r.width())
    y += _draw_text(
        p,
        QRectF(r.left(), y, r.width(), 90 * s),
        artist.name,
        name_font,
        _WHITE,
        a,
        dy=(1 - a) * 16,
    )
    hours = artist.played_ms // 3_600_000
    together = (
        f"{hours} {plural(hours, 'час', 'часа', 'часов')} вместе"
        if hours
        else f"{artist.played_ms // 60_000} мин вместе"
    )
    b = _ease(t, 1.2, 0.6)
    y += 8 * s + _draw_text(
        p,
        QRectF(r.left(), y + 8 * s, r.width(), 34 * s),
        f"{artist.listens} {plural(artist.listens, 'прослушивание', 'прослушивания', 'прослушиваний')}  ·  {together}",
        _text_font(21 * s, QFont.Weight.DemiBold),
        _WHITE,
        b * 0.9,
    )
    share = artist.listens / max(1, rv.listens)
    if share >= 0.03:
        _draw_text(
            p,
            QRectF(r.left(), y + 12 * s, r.width(), 30 * s),
            f"Это {round(share * 100)}% всего, что ты слушал за год",
            _text_font(17 * s),
            _WHITE,
            _ease(t, 1.7, 0.6) * 0.7,
        )
    _draw_text(
        p,
        QRectF(r.left(), r.bottom() - 34 * s, r.width(), 30 * s),
        f"Чаще всего — «{artist.top_track.title}»",
        _text_font(17 * s),
        _WHITE,
        _ease(t, 2.2, 0.6) * 0.7,
    )


def _rank_rows(
    p: QPainter,
    r: QRectF,
    t: float,
    c: _Ctx,
    rows: list[tuple[str, str, int, Track | None, str]],
    round_covers: bool,
) -> None:
    """Пятёрка: крупная цифра, обложка, имя, подпись и полоска-доля."""
    s = c.s
    y = _column(p, r, t, c, rows[0][4] if rows else "")
    if not rows:
        return
    top = max(row[2] for row in rows) or 1
    gap = 14 * s
    row_h = min(96 * s, (r.bottom() - y - gap * (len(rows) - 1)) / len(rows))
    for i, (title, sub, value, track, _k) in enumerate(rows):
        e = _ease(t, 0.25 + i * 0.14, 0.8)
        if e <= 0:
            continue
        top_y = y + i * (row_h + gap)
        dx = (1 - e) * 90 * s
        row = QRectF(r.left() + dx, top_y, r.width(), row_h)
        p.save()
        p.setOpacity(e)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_with_alpha(_WHITE, 0.07 if i else 0.13))
        p.drawRoundedRect(row, row_h * 0.28, row_h * 0.28)
        # Доля от лидера — заливкой под строкой.
        frac = value / top * _ease(t, 0.6 + i * 0.14, 1.0)
        fill = QRectF(row.left(), row.top(), row.width() * frac, row.height())
        grad = QLinearGradient(fill.topLeft(), fill.topRight())
        grad.setColorAt(0, _with_alpha(c.pal.accent, 0.38 if i == 0 else 0.22))
        grad.setColorAt(1, _with_alpha(c.pal.accent2, 0.05))
        p.setBrush(grad)
        p.drawRoundedRect(fill, row_h * 0.28, row_h * 0.28)
        p.restore()
        pad = row_h * 0.16
        num_w = row_h * 0.75
        _draw_text(
            p,
            QRectF(row.left() + pad, row.top(), num_w, row_h),
            str(i + 1),
            _display_font(row_h * 0.42),
            lerp_color(_WHITE, c.pal.accent, 0.3) if i == 0 else _WHITE,
            e * (1.0 if i == 0 else 0.75),
            align=Qt.AlignmentFlag.AlignCenter,
            elide=False,
        )
        side = row_h - pad * 2
        cover_rect = QRectF(
            row.left() + pad + num_w + pad * 0.4, row.top() + pad, side, side
        )
        p.setOpacity(e)
        _paint_cover(
            p, cover_rect, track, title, round_=round_covers, radius=int(side * 0.18)
        )
        p.setOpacity(1.0)
        text_x = cover_rect.right() + pad * 1.2
        value_w = row_h * 1.3
        text_w = row.right() - pad - value_w - text_x
        _draw_text(
            p,
            QRectF(text_x, row.top() + row_h * 0.17, text_w, row_h * 0.4),
            title,
            _text_font(row_h * 0.27, QFont.Weight.Bold),
            _WHITE,
            e,
            align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        _draw_text(
            p,
            QRectF(text_x, row.top() + row_h * 0.52, text_w, row_h * 0.32),
            sub,
            _text_font(row_h * 0.19),
            _WHITE,
            e * 0.65,
            align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        _draw_text(
            p,
            QRectF(row.right() - pad - value_w, row.top(), value_w, row_h),
            str(value),
            _display_font(row_h * 0.28),
            _WHITE,
            e * 0.9,
            align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            elide=False,
        )


def _slide_artists(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    covers = c.data.artist_covers
    rows = [
        (
            a.name,
            f"{a.tracks} {plural(a.tracks, 'трек', 'трека', 'треков')} · {a.played_ms // 60_000} мин",
            a.listens,
            covers[i] if i < len(covers) else None,
            "Твоя пятёрка артистов",
        )
        for i, a in enumerate(c.review.top_artists[:5])
    ]
    _rank_rows(p, r, t, c, rows, round_covers=True)


def _slide_top_track(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s, rv = c.s, c.review
    track = rv.top_tracks[0]
    cover = c.data.top_tracks[0] if c.data.top_tracks else None
    y = _column(p, r, t, c, "Трек года")
    side = min(300 * s, r.height() * 0.42)
    pop = _ease(t, 0.2, 1.0)
    angle = -9 + 6 * pop + 1.2 * math.sin(t * 0.8)
    center = QPointF(r.center().x(), y + side / 2 + 10 * s + (1 - pop) * 40 * s)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(center)
    p.rotate(angle)
    p.setOpacity(pop)
    # Мягкая тень — несколько полупрозрачных подложек.
    p.setPen(Qt.PenStyle.NoPen)
    for k in range(6, 0, -1):
        grow = k * 6 * s
        p.setBrush(QColor(0, 0, 0, 14))
        p.drawRoundedRect(
            QRectF(
                -side / 2 - grow / 2,
                -side / 2 - grow / 2 + 14 * s,
                side + grow,
                side + grow,
            ),
            24 * s + grow / 2,
            24 * s + grow / 2,
        )
    _paint_cover(
        p,
        QRectF(-side / 2, -side / 2, side, side),
        cover,
        track.title,
        radius=int(22 * s),
    )
    p.restore()
    y = center.y() + side / 2 + 46 * s
    a = _ease(t, 0.8, 0.7)
    title_font = _fit_font(_display_font, track.title, 52 * s, r.width())
    y += _draw_text(
        p,
        QRectF(r.left(), y, r.width(), 80 * s),
        track.title,
        title_font,
        _WHITE,
        a,
        dy=(1 - a) * 14,
    )
    y += _draw_text(
        p,
        QRectF(r.left(), y + 4 * s, r.width(), 36 * s),
        track.author,
        _text_font(24 * s, QFont.Weight.DemiBold),
        _WHITE,
        _ease(t, 1.1, 0.6) * 0.8,
    )
    b = _ease(t, 1.5, 0.6)
    _draw_text(
        p,
        QRectF(r.left(), y + 18 * s, r.width(), 36 * s),
        f"{track.listens} {plural(track.listens, 'раз', 'раза', 'раз')} на повторе",
        _text_font(22 * s, QFont.Weight.Bold),
        lerp_color(_WHITE, c.pal.accent, 0.4),
        b,
    )


def _slide_tracks(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    built = c.data.top_tracks
    rows = [
        (
            tr.title,
            tr.author,
            tr.listens,
            built[i] if i < len(built) else None,
            "Пять треков твоего года",
        )
        for i, tr in enumerate(c.review.top_tracks[:5])
    ]
    _rank_rows(p, r, t, c, rows, round_covers=False)


def _slide_rhythm(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s, rv = c.s, c.review
    y = _column(p, r, t, c, "Когда ты слушаешь")
    title, line = personality(rv.hours)
    a = _ease(t, 0.2, 0.7)
    y += _draw_text(
        p,
        QRectF(r.left(), y, r.width(), 80 * s),
        title,
        _fit_font(_display_font, title, 58 * s, r.width()),
        _WHITE,
        a,
        dy=(1 - a) * 16,
    )
    y += 4 * s + _draw_text(
        p,
        QRectF(r.left(), y + 4 * s, r.width(), 34 * s),
        line,
        _text_font(21 * s),
        _WHITE,
        _ease(t, 0.6, 0.6) * 0.8,
    )
    # Часы суток: 24 луча вокруг циферблата.
    hours = rv.hours
    top = max(hours) or 1
    peak = max(range(24), key=lambda h: hours[h])
    space = r.bottom() - 60 * s - (y + 20 * s)
    outer = max(60 * s, min(space / 2, r.width() * 0.3))
    inner = outer * 0.42
    center = QPointF(r.center().x(), y + 20 * s + outer)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(_with_alpha(_WHITE, 0.12), 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(center, inner, inner)
    for h in range(24):
        grow = _ease(t, 0.8 + h * 0.035, 0.7)
        frac = hours[h] / top
        length = (outer - inner) * max(0.04, frac) * grow
        ang = math.radians(h * 15 - 90)
        x0, y0 = (
            center.x() + math.cos(ang) * (inner + 6 * s),
            center.y() + math.sin(ang) * (inner + 6 * s),
        )
        x1, y1 = (
            center.x() + math.cos(ang) * (inner + 6 * s + length),
            center.y() + math.sin(ang) * (inner + 6 * s + length),
        )
        color = (
            c.pal.accent2
            if h == peak
            else _with_alpha(lerp_color(_WHITE, c.pal.accent, 0.5), 0.35 + 0.6 * frac)
        )
        pen = QPen(color, max(4.0, outer * 0.075))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(x0, y0), QPointF(x1, y1))
    p.restore()
    for h, label in ((0, "00"), (6, "06"), (12, "12"), (18, "18")):
        ang = math.radians(h * 15 - 90)
        rad = inner - 18 * s
        pt = QPointF(center.x() + math.cos(ang) * rad, center.y() + math.sin(ang) * rad)
        _draw_text(
            p,
            QRectF(pt.x() - 20 * s, pt.y() - 10 * s, 40 * s, 20 * s),
            label,
            _text_font(12 * s, QFont.Weight.Bold),
            _WHITE,
            _ease(t, 0.8, 0.5) * 0.5,
            align=Qt.AlignmentFlag.AlignCenter,
            elide=False,
        )
    _draw_text(
        p,
        QRectF(center.x() - inner, center.y() - 22 * s, inner * 2, 44 * s),
        f"{peak:02d}:00",
        _display_font(26 * s),
        _WHITE,
        _ease(t, 1.4, 0.6),
        align=Qt.AlignmentFlag.AlignCenter,
        elide=False,
    )
    day = max(range(7), key=lambda d: rv.weekdays[d])
    day_text = WEEKDAYS_ACC[day]
    _draw_text(
        p,
        QRectF(r.left(), r.bottom() - 34 * s, r.width(), 30 * s),
        f"Пик — около {peak:02d}:00  ·  любимый день — {day_text}",
        _text_font(18 * s, QFont.Weight.DemiBold),
        _WHITE,
        _ease(t, 2.0, 0.6) * 0.8,
    )


def _slide_discovery(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s, rv = c.s, c.review
    y = _column(p, r, t, c, "Открытия года") + r.height() * 0.08
    tiles = [
        (rv.unique_artists, plural(rv.unique_artists, "артист", "артиста", "артистов")),
        (rv.unique_tracks, plural(rv.unique_tracks, "трек", "трека", "треков")),
    ]
    if rv.likes:
        tiles.append((rv.likes, plural(rv.likes, "лайк", "лайка", "лайков")))
    gap = 16 * s
    tile_w = (r.width() - gap * (len(tiles) - 1)) / len(tiles)
    tile_h = 190 * s
    y += 20 * s
    for i, (value, label) in enumerate(tiles):
        e = _ease(t, 0.25 + i * 0.18, 0.8)
        rect = QRectF(
            r.left() + i * (tile_w + gap), y + (1 - e) * 40 * s, tile_w, tile_h
        )
        p.save()
        p.setOpacity(e)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(_with_alpha(_WHITE, 0.14), 1.2))
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0, _with_alpha(c.pal.accent, 0.30))
        grad.setColorAt(1, _with_alpha(c.pal.accent2, 0.08))
        p.setBrush(grad)
        p.drawRoundedRect(rect, 26 * s, 26 * s)
        p.restore()
        shown = int(value * _ease(t, 0.4 + i * 0.18, 1.4))
        _draw_text(
            p,
            QRectF(rect.left() + 10, rect.top() + 34 * s, rect.width() - 20, 80 * s),
            group_digits(shown),
            _fit_font(
                _display_font, group_digits(value), 62 * s, rect.width() - 30 * s
            ),
            _WHITE,
            e,
            elide=False,
        )
        _draw_text(
            p,
            QRectF(rect.left() + 10, rect.top() + 120 * s, rect.width() - 20, 34 * s),
            label,
            _text_font(20 * s, QFont.Weight.DemiBold),
            _WHITE,
            e * 0.75,
        )
    y += tile_h + 50 * s
    if rv.busiest_day is not None and rv.busiest_day_listens > 1:
        d = rv.busiest_day
        a = _ease(t, 1.2, 0.7)
        y += _draw_text(
            p,
            QRectF(r.left(), y, r.width(), 40 * s),
            f"{d.day} {MONTHS_GEN[d.month - 1]} — самый музыкальный день",
            _text_font(26 * s, QFont.Weight.Bold),
            _WHITE,
            a,
            dy=(1 - a) * 12,
        )
        y += 6 * s + _draw_text(
            p,
            QRectF(r.left(), y + 6 * s, r.width(), 32 * s),
            f"{rv.busiest_day_listens} {plural(rv.busiest_day_listens, 'трек', 'трека', 'треков')} за одни сутки",
            _text_font(20 * s),
            lerp_color(_WHITE, c.pal.accent, 0.4),
            _ease(t, 1.5, 0.6),
        )
    first = rv.first_track
    if rv.exact and first is not None:
        y += 40 * s
        _draw_text(
            p,
            QRectF(r.left(), y, r.width(), 30 * s),
            f"А начался год с «{first.title}» — {first.author}",
            _text_font(18 * s),
            _WHITE,
            _ease(t, 2.1, 0.6) * 0.7,
        )


def _slide_recent(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s = c.s
    recent = c.data.recent
    if recent is None:
        return
    built = c.data.recent_tracks
    rows = [
        (
            tr.title,
            tr.author,
            tr.listens,
            built[i] if i < len(built) else None,
            f"Сейчас на повторе · последние {recent.days // 7} недели",
        )
        for i, tr in enumerate(recent.top_tracks[:5])
    ]
    _rank_rows(p, r.adjusted(0, 0, 0, -48 * s), t, c, rows, round_covers=False)
    parts = [
        f"{recent.listens} "
        f"{plural(recent.listens, 'прослушивание', 'прослушивания', 'прослушиваний')}"
        f" за {recent.days} {plural(recent.days, 'день', 'дня', 'дней')}"
    ]
    if recent.top_artists:
        parts.append(f"главный артист — {recent.top_artists[0][0]}")
    _draw_text(
        p,
        QRectF(r.left(), r.bottom() - 34 * s, r.width(), 30 * s),
        "  ·  ".join(parts),
        _text_font(18 * s, QFont.Weight.DemiBold),
        _WHITE,
        _ease(t, 1.2, 0.6) * 0.8,
    )


FULL_SENT = (
    "Топ-50 треков и артистов года",
    "Прослушивания по месяцам, дням недели и часам",
    "Что слушал последние 3 недели",
)
FULL_NOT_SENT = "Не отправляется: история по минутам, позиции в треках, список лайков"


def _slide_full(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    s = c.s
    y = _column(p, r, t, c, "Полные итоги года")
    # Блок ~470 px — по центру свободной высоты, а не прижат к верху.
    y += max(0.0, (r.bottom() - y - 470 * s) / 2 - 20 * s)
    a = _ease(t, 0.2, 0.7)
    y += _draw_text(
        p,
        QRectF(r.left(), y, r.width(), 80 * s),
        "Это ещё не всё",
        _fit_font(_display_font, "Это ещё не всё", 58 * s, r.width()),
        _WHITE,
        a,
        dy=(1 - a) * 16,
    )
    y += 6 * s + _draw_text(
        p,
        QRectF(r.left(), y + 6 * s, r.width(), 64 * s),
        "Все 50 треков и артистов, графики и подробности — на quantis-player.ru",
        _text_font(21 * s),
        _WHITE,
        _ease(t, 0.5, 0.6) * 0.85,
    )
    # Что именно уйдёт на сайт — до нажатия, а не мелким шрифтом потом.
    box = QRectF(r.left() + r.width() * 0.08, y + 34 * s, r.width() * 0.84, 210 * s)
    e = _ease(t, 0.8, 0.7)
    p.save()
    p.setOpacity(e)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(_with_alpha(_WHITE, 0.16), 1.2))
    p.setBrush(_with_alpha(_WHITE, 0.08))
    p.drawRoundedRect(box, 24 * s, 24 * s)
    p.restore()
    left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    inner = box.adjusted(28 * s, 22 * s, -28 * s, -18 * s)
    _draw_text(
        p,
        QRectF(inner.left(), inner.top(), inner.width(), 26 * s),
        "ОТПРАВИМ НА САЙТ",
        _kicker_font(13 * s),
        lerp_color(_WHITE, c.pal.accent, 0.35),
        e,
        align=left,
    )
    for i, line in enumerate(FULL_SENT):
        _draw_text(
            p,
            QRectF(
                inner.left(), inner.top() + (36 + i * 34) * s, inner.width(), 30 * s
            ),
            f"✓  {line}",
            _text_font(18 * s, QFont.Weight.DemiBold),
            _WHITE,
            e,
            align=left,
        )
    _draw_text(
        p,
        QRectF(inner.left(), inner.bottom() - 26 * s, inner.width(), 26 * s),
        FULL_NOT_SENT,
        _text_font(14 * s),
        _WHITE,
        e * 0.6,
        align=left,
    )
    status = {
        "login": "Нужен вход в аккаунт Quantis",
        "sending": "Отправляем сводку…",
        "done": "Готово — полные итоги открыты в браузере",
    }.get(c.full_state, c.full_message if c.full_state == "error" else "")
    if status:
        pulse = 0.7 + 0.3 * math.sin(t * 5) if c.full_state == "sending" else 1.0
        _draw_text(
            p,
            QRectF(r.left(), box.bottom() + 26 * s, r.width(), 30 * s),
            status,
            _text_font(18 * s, QFont.Weight.Bold),
            _WHITE if c.full_state != "error" else QColor(255, 190, 190),
            pulse,
        )


def render_card(
    p: QPainter,
    rect: QRectF,
    data: YearReviewData,
    pal: CoverPalette,
    *,
    sync: bool = False,
) -> None:
    """Постер итогов (9:16). ``sync`` — для экспорта: обложки читаются сразу."""
    rv = data.review
    u = rect.width() / 1080
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(rect, 56 * u, 56 * u)
    p.setClipPath(clip)
    paint_backdrop(p, rect, pal, 7.0)
    pad = 80 * u
    inner = rect.adjusted(pad, pad, -pad, -pad)
    x, w = inner.left(), inner.width()
    y = inner.top()
    left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    _draw_text(
        p,
        QRectF(x, y, w, 50 * u),
        "QUANTIS",
        _kicker_font(34 * u),
        _WHITE,
        0.9,
        align=left,
    )
    _draw_text(
        p,
        QRectF(x, y, w, 50 * u),
        "ИТОГИ ГОДА",
        _kicker_font(30 * u),
        _WHITE,
        0.6,
        align=right,
    )
    y += 90 * u
    _gradient_text(
        p,
        QPointF(rect.center().x(), y + 120 * u),
        str(rv.year),
        _display_font(250 * u),
        pal.accent,
        pal.accent2,
    )
    y += 290 * u
    if rv.top_artists:
        artist = rv.top_artists[0]
        cover = data.artist_covers[0] if data.artist_covers else None
        side = 190 * u
        _glow_ring(p, QPointF(x + side / 2, y + side / 2), side / 2, pal, 2.0, 0.9)
        _paint_cover(
            p, QRectF(x, y, side, side), cover, artist.name, round_=True, sync=sync
        )
        tx = x + side + 44 * u
        _draw_text(
            p,
            QRectF(tx, y + 30 * u, w - side - 44 * u, 40 * u),
            "АРТИСТ ГОДА",
            _kicker_font(24 * u),
            _WHITE,
            0.65,
            align=left,
        )
        _draw_text(
            p,
            QRectF(tx, y + 70 * u, w - side - 44 * u, 90 * u),
            artist.name,
            _fit_font(_display_font, artist.name, 66 * u, w - side - 44 * u),
            _WHITE,
            align=left,
        )
        y += side + 70 * u
    col_w = (w - 50 * u) / 2
    for col, (heading, items) in enumerate(
        (
            ("Топ артистов", [a.name for a in rv.top_artists[:5]]),
            ("Топ треков", [t.title for t in rv.top_tracks[:5]]),
        )
    ):
        cx = x + col * (col_w + 50 * u)
        _draw_text(
            p,
            QRectF(cx, y, col_w, 40 * u),
            heading.upper(),
            _kicker_font(24 * u),
            _WHITE,
            0.6,
            align=left,
        )
        for i, name in enumerate(items):
            ry = y + 64 * u + i * 70 * u
            _draw_text(
                p,
                QRectF(cx, ry, 50 * u, 52 * u),
                str(i + 1),
                _display_font(32 * u),
                pal.accent,
                align=left,
                elide=False,
            )
            _draw_text(
                p,
                QRectF(cx + 52 * u, ry, col_w - 52 * u, 52 * u),
                name,
                _text_font(34 * u, QFont.Weight.Bold),
                _WHITE,
                align=left,
            )
    y += 64 * u + 5 * 70 * u + 50 * u
    # Плашка «ритма» — между списками и цифрами.
    title, line = personality(rv.hours)
    badge = QRectF(x, y, w, 150 * u)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_with_alpha(_WHITE, 0.10))
    p.drawRoundedRect(badge, 36 * u, 36 * u)
    _draw_text(
        p,
        badge.adjusted(40 * u, 24 * u, -40 * u, 0),
        title,
        _fit_font(_display_font, title, 52 * u, w - 80 * u),
        _WHITE,
        align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
    )
    _draw_text(
        p,
        badge.adjusted(40 * u, 92 * u, -40 * u, 0),
        line,
        _text_font(28 * u),
        _WHITE,
        0.7,
        align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
    )
    # Цифры года — внизу постера, над адресом сайта.
    y = max(badge.bottom() + 50 * u, inner.bottom() - 230 * u)
    stats = (
        (group_digits(rv.minutes), plural(rv.minutes, "минута", "минуты", "минут")),
        (
            str(rv.active_days),
            plural(rv.active_days, "день", "дня", "дней") + " с музыкой",
        ),
        (
            group_digits(rv.unique_tracks),
            plural(rv.unique_tracks, "трек", "трека", "треков"),
        ),
    )
    cell = (w - 2 * 30 * u) / 3
    for col, (value, label) in enumerate(stats):
        cx = x + col * (cell + 30 * u)
        _draw_text(
            p,
            QRectF(cx, y, cell, 80 * u),
            value,
            _fit_font(_display_font, value, 58 * u, cell),
            _WHITE,
            align=left,
        )
        _draw_text(
            p,
            QRectF(cx, y + 80 * u, cell, 40 * u),
            label.upper(),
            _kicker_font(20 * u),
            _WHITE,
            0.6,
            align=left,
        )
    _draw_text(
        p,
        QRectF(x, inner.bottom() - 40 * u, w, 40 * u),
        _SITE,
        _text_font(28 * u, QFont.Weight.DemiBold),
        _WHITE,
        0.55,
        align=Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
    )
    p.restore()


def _slide_summary(p: QPainter, r: QRectF, t: float, c: _Ctx) -> None:
    e = _ease(t, 0.1, 0.9)
    height = r.height()
    width = height * 9 / 16
    if width > r.width():
        width = r.width()
        height = width * 16 / 9
    card = QRectF(
        r.center().x() - width / 2,
        r.center().y() - height / 2 + (1 - e) * 60 * c.s,
        width,
        height,
    )
    p.save()
    p.setOpacity(e)
    render_card(p, card, c.data, c.pal)
    p.setPen(QPen(_with_alpha(_WHITE, 0.18), 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    radius = 56 * card.width() / 1080
    p.drawRoundedRect(card, radius, radius)
    p.restore()


def _first_artist_cover(d: YearReviewData) -> Track | None:
    return d.artist_covers[0] if d.artist_covers else None


def _first_recent_cover(d: YearReviewData) -> Track | None:
    return d.recent_tracks[0] if d.recent_tracks else None


def _first_track_cover(d: YearReviewData) -> Track | None:
    return d.top_tracks[0] if d.top_tracks else None


def focus_track(key: str, data: YearReviewData) -> Track | None:
    """Чей главный момент звучит на слайде: у каждого блока свой трек."""
    tops = data.top_tracks

    def top(i: int) -> Track | None:
        if len(tops) > i:
            return tops[i]
        return tops[0] if tops else None

    artist = data.artist_covers[0] if data.artist_covers else None
    return {
        "intro": top(2),
        "minutes": top(2),
        "days": top(2),
        "top_artist": artist or top(0),
        "artists": artist or top(0),
        "top_track": top(0),
        "tracks": top(0),
        "rhythm": top(1),
        "discovery": top(1),
        "recent": data.recent_tracks[0] if data.recent_tracks else top(0),
        "summary": top(0),
        "full": top(0),
    }.get(key)


def focus_tracks(data: YearReviewData) -> list[Track]:
    """Треки слайдов по порядку, без повторов — для предзагрузки моментов."""
    seen: dict[str, Track] = {}
    for slide in build_slides(data):
        track = focus_track(slide.key, data)
        if track is not None:
            seen.setdefault(f"{track.source}:{track.track_id}", track)
    return list(seen.values())


def build_slides(data: YearReviewData) -> list[_Slide]:
    rv = data.review
    slides = [
        _Slide("intro", _slide_intro, 0),
        _Slide("minutes", _slide_minutes, 1),
        _Slide("days", _slide_days, 2),
    ]
    if rv.top_artists:
        slides.append(_Slide("top_artist", _slide_top_artist, 3, _first_artist_cover))
        if len(rv.top_artists) >= 3:
            slides.append(_Slide("artists", _slide_artists, 4))
    if rv.top_tracks:
        slides.append(
            _Slide(
                "top_track",
                _slide_top_track,
                0,
                _first_track_cover,
                (("▶  Включить", "play_top"),),
            )
        )
        if len(rv.top_tracks) >= 3:
            slides.append(
                _Slide(
                    "tracks",
                    _slide_tracks,
                    5,
                    actions=(("▶  Слушать топ года", "play_all"),),
                )
            )
    slides.append(_Slide("rhythm", _slide_rhythm, 1))
    slides.append(_Slide("discovery", _slide_discovery, 2))
    recent = data.recent
    if recent is not None and len(recent.top_tracks) >= 3:
        slides.append(_Slide("recent", _slide_recent, 3, _first_recent_cover))
    slides.append(
        _Slide(
            "summary",
            _slide_summary,
            0,
            actions=(
                ("Сохранить картинку", "save"),
                ("Копировать", "copy"),
                ("▶  Топ года", "play_all"),
            ),
        )
    )
    # Кнопки этого слайда зависят от входа и отправки — см. _full_actions.
    slides.append(_Slide("full", _slide_full, 1))
    return slides


# --------------------------------------------------------------- оверлей

_BTN_QSS = """
QPushButton {
    font-family: "Manrope";
    border-radius: 22px; padding: 0 26px; min-height: 44px;
    font-size: 15px; font-weight: 700;
    color: white; background: rgba(255,255,255,0.12);
    border: 1px solid rgba(255,255,255,0.22);
}
QPushButton:hover { background: rgba(255,255,255,0.22); }
QPushButton[primary="true"] { color: #0b0b12; background: white; border: none; }
QPushButton[primary="true"]:hover { background: rgba(255,255,255,0.86); }
"""


class YearReviewBanner(QWidget):
    """Карточка-приглашение на странице статистики."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("yearReviewBanner")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(132)
        self._year = 0
        self._line = ""
        self._hover = False
        self._clock = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    def set_review(self, review: YearReview | None) -> None:
        if review is None or review.is_empty:
            self.hide()
            return
        self._year = review.year
        parts = [
            f"{group_digits(review.minutes)} {plural(review.minutes, 'минута', 'минуты', 'минут')} музыки"
        ]
        if review.top_artists:
            parts.append(f"артист года — {review.top_artists[0].name}")
        self._line = " · ".join(parts)
        self.setToolTip(f"Итоги {review.year} года")
        self.show()
        self.update()

    def _tick(self) -> None:
        self._clock += 0.05
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self._timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self._timer.stop()
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 22, 22)
        p.setClipPath(clip)
        paint_backdrop(p, rect, SCHEMES[0].palette(), 3.0 + self._clock)
        h = rect.height()
        pad = 26.0
        _gradient_text(
            p,
            QPointF(rect.right() - 290, rect.center().y()),
            str(self._year),
            _display_font(h * 0.62),
            SCHEMES[0].accent,
            SCHEMES[0].accent2,
            0.55,
        )
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        text_w = rect.width() - pad * 2 - 160
        _draw_text(
            p,
            QRectF(pad, 18, text_w, 20),
            "ИТОГИ ГОДА ГОТОВЫ",
            _kicker_font(11),
            _WHITE,
            0.75,
            align=left,
        )
        _draw_text(
            p,
            QRectF(pad, 40, text_w, 40),
            f"Твой {self._year} в музыке",
            _display_font(24),
            _WHITE,
            align=left,
        )
        _draw_text(
            p,
            QRectF(pad, 80, text_w, 22),
            self._line,
            _text_font(13),
            _WHITE,
            0.8,
            align=left,
        )
        pill_font = _text_font(13, QFont.Weight.Bold)
        label = "Смотреть  →"
        pw = QFontMetricsF(pill_font).horizontalAdvance(label) + 32
        pill = QRectF(rect.right() - pad - pw, rect.bottom() - 18 - 34, pw, 34)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 255 if self._hover else 230))
        p.drawRoundedRect(pill, 17, 17)
        _draw_text(
            p,
            pill,
            label,
            pill_font,
            QColor(12, 12, 20),
            align=Qt.AlignmentFlag.AlignCenter,
            elide=False,
        )
        p.end()


class YearReviewOverlay(QWidget):
    """Истории «Итоги года»; закрывается Esc, крестиком или после последнего слайда."""

    play_requested = Signal(int)
    """Индекс трека в топе года, с которого играть (весь топ — плейлистом)."""
    closed = Signal()
    track_focus_changed = Signal(object)
    """Трек, чей главный момент звучит на этом слайде (None — тишина)."""
    sound_toggled = Signal(bool)
    full_requested = Signal()
    """«Получить полные итоги»: отправить сводку на сайт."""
    login_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("yearReviewOverlay")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._data: YearReviewData | None = None
        self._slides: list[_Slide] = []
        self._index = 0
        self._slide_t = 0.0
        self._clock = 0.0
        self._last_tick = monotonic()
        self._paused = False
        self._press_at: float | None = None
        self._pal = SCHEMES[0].palette()
        self._pal_from = self._pal
        self._pal_to = self._pal
        self._pal_mix = 1.0
        self._toast = ""
        self._toast_until = 0.0
        self._sound_on = True
        self._full_state = "idle"
        self._full_message = ""
        self._full_url = ""
        self._now_playing = ""
        self._now_playing_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(_FPS_MS)
        self._timer.timeout.connect(self._tick)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 34)
        layout.addStretch(1)
        self._actions = QWidget(self)
        self._actions.setStyleSheet(_BTN_QSS)
        self._actions_row = QHBoxLayout(self._actions)
        self._actions_row.setContentsMargins(0, 0, 0, 0)
        self._actions_row.setSpacing(12)
        layout.addWidget(self._actions, 0, Qt.AlignmentFlag.AlignHCenter)

        parent.installEventFilter(self)
        CoverDecoder.instance().ready.connect(self._on_cover_ready)
        self.hide()

    # ----------------------------------------------------------- API

    @property
    def slide_keys(self) -> list[str]:
        return [s.key for s in self._slides]

    @property
    def current_index(self) -> int:
        return self._index

    def open(self, data: YearReviewData) -> None:
        self._data = data
        self._slides = build_slides(data)
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self._pal_from = self._pal_to = self._pal = self._slide_palette(0)
        self._go(0)
        self._last_tick = monotonic()
        self._timer.start()

    def set_sound_enabled(self, enabled: bool) -> None:
        self._sound_on = bool(enabled)
        self.update()

    def set_full_state(self, state: str, message: str = "", url: str = "") -> None:
        """idle / login / sending / done / error — для слайда «Полные итоги»."""
        self._full_state, self._full_message = state, message
        if url:
            self._full_url = url
        if self._slides and self._slides[self._index].key == "full":
            self._rebuild_actions()
        self.update()

    def _full_actions(self) -> tuple[tuple[str, str], ...]:
        return {
            "login": (("Войти в аккаунт Quantis", "login"),),
            "sending": (),
            "done": (("Открыть полные итоги", "open"), ("Отправить заново", "full")),
            "error": (("Попробовать снова", "full"),),
        }.get(self._full_state, (("Получить полные итоги", "full"),))

    def set_now_playing(self, text: str) -> None:
        if text != self._now_playing:
            self._now_playing = text
            self._now_playing_at = self._clock
            self.update()

    def toggle_sound(self) -> None:
        self._sound_on = not self._sound_on
        self._show_toast("Звук включён" if self._sound_on else "Без звука")
        self.sound_toggled.emit(self._sound_on)
        self.update()

    def close_review(self) -> None:
        if self.isHidden():
            return
        self._timer.stop()
        self.hide()
        self.closed.emit()

    def next_slide(self) -> None:
        if self._index + 1 < len(self._slides):
            self._go(self._index + 1)

    def prev_slide(self) -> None:
        self._go(max(0, self._index - 1))

    # ----------------------------------------------------------- логика

    def _slide_palette(self, index: int) -> CoverPalette:
        slide = self._slides[index]
        if slide.palette_track is not None and self._data is not None:
            track = slide.palette_track(self._data)
            pixmap = _cover(track, 96)
            if pixmap is not None and not pixmap.isNull():
                pal = palette_from_image(pixmap.toImage())
                if pal is not None:
                    return CoverPalette(
                        pal.accent,
                        pal.accent2,
                        lerp_color(pal.deep, QColor(0, 0, 0), 0.35),
                    )
        return SCHEMES[slide.scheme % len(SCHEMES)].palette()

    def _go(self, index: int) -> None:
        if not self._slides:
            return
        self._index = index
        self._slide_t = 0.0
        self._pal_from = self._pal
        self._pal_to = self._slide_palette(index)
        self._pal_mix = 0.0
        self._rebuild_actions()
        if self._data is not None:
            self.track_focus_changed.emit(
                focus_track(self._slides[index].key, self._data)
            )
        self.update()

    def _rebuild_actions(self) -> None:
        while self._actions_row.count():
            item = self._actions_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        slide = self._slides[self._index]
        actions = self._full_actions() if slide.key == "full" else slide.actions
        for i, (label, action) in enumerate(actions):
            btn = QPushButton(label, self._actions)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setProperty("primary", i == 0)
            btn.setObjectName(f"yearReview_{action}")
            btn.clicked.connect(lambda _c=False, a=action: self._run_action(a))
            self._actions_row.addWidget(btn)
        self._actions.setVisible(bool(actions))

    def _run_action(self, action: str) -> None:
        if action == "play_top":
            self.play_requested.emit(0)
            self._show_toast("Играет трек года")
        elif action == "play_all":
            self.play_requested.emit(0)
            self._show_toast("Играет топ года")
        elif action == "full":
            self.set_full_state("sending")
            self.full_requested.emit()
        elif action == "login":
            self.login_requested.emit()
        elif action == "open" and self._full_url:
            QDesktopServices.openUrl(QUrl(self._full_url))
        elif action == "save":
            self._save_card()
        elif action == "copy":
            image = self.card_image()
            if image is not None:
                QGuiApplication.clipboard().setImage(image)
                self._show_toast("Картинка в буфере обмена")

    def card_image(self, width: int = 1080) -> QImage | None:
        if self._data is None:
            return None
        height = width * 16 // 9
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        p = QPainter(image)
        render_card(p, QRectF(0, 0, width, height), self._data, self._pal_to, sync=True)
        p.end()
        return image

    def _save_card(self) -> None:
        image = self.card_image()
        if image is None or self._data is None:
            return
        folder = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.PicturesLocation
        )
        suggested = str(
            Path(folder or Path.home()) / f"quantis-{self._data.review.year}.png"
        )
        self._paused = True
        path, _flt = QFileDialog.getSaveFileName(
            self, "Сохранить итоги", suggested, "PNG (*.png)"
        )
        self._paused = False
        self._last_tick = monotonic()
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        self._show_toast(
            "Сохранено" if image.save(path, "PNG") else "Не удалось сохранить"
        )

    def _show_toast(self, text: str) -> None:
        self._toast = text
        self._toast_until = self._clock + 2.2

    def _tick(self) -> None:
        now = monotonic()
        dt = min(0.1, now - self._last_tick)
        self._last_tick = now
        self._clock += dt
        if self._pal_mix < 1.0:
            self._pal_mix = min(1.0, self._pal_mix + dt / 0.7)
            self._pal = self._pal_from.lerp(self._pal_to, _ease(self._pal_mix, 0, 1))
        if not self._paused:
            self._slide_t += dt
            last = self._index == len(self._slides) - 1
            if not last and self._slide_t >= SLIDE_SECONDS:
                self.next_slide()
        self.update()

    def _on_cover_ready(self, *_args) -> None:
        if not self.isHidden() and self._slides:
            target = self._slide_palette(self._index)
            if target != self._pal_to:
                self._pal_from, self._pal_to, self._pal_mix = self._pal, target, 0.0

    # ----------------------------------------------------------- геометрия

    def _content_rect(self) -> QRectF:
        w, h = self.width(), self.height()
        s = self._scale()
        width = min(w - 80 * s, 780 * s)
        bottom = (
            110 * s
            if self._slides
            and (
                self._slides[self._index].actions
                or self._slides[self._index].key == "full"
            )
            else 60 * s
        )
        return QRectF((w - width) / 2, 80 * s, width, max(100.0, h - 80 * s - bottom))

    def _scale(self) -> float:
        return max(0.55, min(1.4, min(self.width(), self.height() * 1.1) / 900))

    def _close_rect(self) -> QRectF:
        s = self._scale()
        return QRectF(self.width() - 64 * s, 30 * s, 40 * s, 40 * s)

    def _sound_rect(self) -> QRectF:
        return self._close_rect().translated(-52 * self._scale(), 0)

    # ----------------------------------------------------------- события

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.parentWidget()
            and event.type() == QEvent.Type.Resize
            and not self.isHidden()
        ):
            self.setGeometry(self.parentWidget().rect())
        return False

    def event(self, event: QEvent) -> bool:
        # Глобальные шорткаты окна (пробел — пауза плеера, стрелки — треки)
        # не должны срабатывать, пока открыты итоги.
        if event.type() == QEvent.Type.ShortcutOverride and isinstance(
            event, QKeyEvent
        ):
            if event.key() in (
                Qt.Key.Key_Space,
                Qt.Key.Key_Left,
                Qt.Key.Key_Right,
                Qt.Key.Key_Escape,
                Qt.Key.Key_M,
            ):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close_review()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown):
            self.next_slide()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
            self.prev_slide()
        elif key == Qt.Key.Key_Space:
            self._paused = not self._paused
        elif key == Qt.Key.Key_M:
            self.toggle_sound()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._close_rect().contains(event.position()):
            self.close_review()
            return
        if self._sound_rect().contains(event.position()):
            self.toggle_sound()
            return
        self._press_at = monotonic()
        self._paused = True

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._press_at is None:
            return
        held = monotonic() - self._press_at
        self._press_at = None
        self._paused = False
        if held > _HOLD_PAUSE_S:
            return  # удержание — пауза, как в историях
        if event.position().x() < self.width() / 3:
            self.prev_slide()
        else:
            self.next_slide()

    def wheelEvent(self, event) -> None:
        if event.angleDelta().y() < 0:
            self.next_slide()
        elif event.angleDelta().y() > 0:
            self.prev_slide()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        over_close = self._close_rect().contains(pos) or self._sound_rect().contains(
            pos
        )
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if over_close
            else Qt.CursorShape.ArrowCursor
        )

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    # ----------------------------------------------------------- отрисовка

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._data is None or not self._slides:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        full = QRectF(self.rect())
        paint_backdrop(p, full, self._pal, self._clock)
        ctx = _Ctx(
            self._data,
            self._pal,
            self._scale(),
            full_state=self._full_state,
            full_message=self._full_message,
        )
        self._slides[self._index].paint(p, self._content_rect(), self._slide_t, ctx)
        self._paint_progress(p, ctx.s)
        self._paint_close(p, ctx.s)
        self._paint_sound(p, ctx.s)
        self._paint_now_playing(p, ctx.s)
        if (
            self._paused
            and self._press_at is None
            and self._index < len(self._slides) - 1
        ):
            _draw_text(
                p,
                QRectF(0, 52 * ctx.s, self.width(), 24 * ctx.s),
                "Пауза · пробел — продолжить",
                _text_font(13 * ctx.s, QFont.Weight.DemiBold),
                _WHITE,
                0.6,
            )
        if self._clock < self._toast_until:
            fade = min(1.0, (self._toast_until - self._clock) / 0.4)
            self._paint_toast(p, ctx.s, fade)
        p.end()

    def _paint_progress(self, p: QPainter, s: float) -> None:
        n = len(self._slides)
        margin = 24 * s
        gap = 6 * s
        top = 22 * s
        width = (self.width() - margin * 2 - 70 * s - gap * (n - 1)) / n
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            x = margin + i * (width + gap)
            track = QRectF(x, top, width, 4 * s)
            p.setBrush(QColor(255, 255, 255, 60))
            p.drawRoundedRect(track, 2 * s, 2 * s)
            if i < self._index:
                frac = 1.0
            elif i == self._index:
                frac = 1.0 if i == n - 1 else min(1.0, self._slide_t / SLIDE_SECONDS)
            else:
                frac = 0.0
            if frac > 0:
                p.setBrush(QColor(255, 255, 255, 235))
                p.drawRoundedRect(QRectF(x, top, width * frac, 4 * s), 2 * s, 2 * s)
        p.restore()

    def _paint_close(self, p: QPainter, s: float) -> None:
        rect = self._close_rect()
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 34))
        p.drawEllipse(rect)
        pen = QPen(QColor(255, 255, 255, 230), 2.2 * s)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        k = rect.width() * 0.3
        c = rect.center()
        p.drawLine(QPointF(c.x() - k, c.y() - k), QPointF(c.x() + k, c.y() + k))
        p.drawLine(QPointF(c.x() - k, c.y() + k), QPointF(c.x() + k, c.y() - k))
        p.restore()

    def _paint_sound(self, p: QPainter, s: float) -> None:
        rect = self._sound_rect()
        c = rect.center()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 34))
        p.drawEllipse(rect)
        white = QColor(255, 255, 255, 230)
        if self._sound_on and self._now_playing:
            # Играет — три «живых» столбика эквалайзера.
            bar = rect.width() * 0.1
            for i in range(3):
                h = rect.height() * (
                    0.18 + 0.2 * (0.5 + 0.5 * math.sin(self._clock * 7 + i * 1.9))
                )
                x = c.x() + (i - 1) * bar * 1.9 - bar / 2
                p.setBrush(white)
                p.drawRoundedRect(
                    QRectF(x, c.y() + rect.height() * 0.2 - h, bar, h), bar / 2, bar / 2
                )
        else:
            k = rect.width() / 40
            speaker = QPainterPath()
            speaker.moveTo(c.x() - 9 * k, c.y() - 4 * k)
            speaker.lineTo(c.x() - 4 * k, c.y() - 4 * k)
            speaker.lineTo(c.x() + 2 * k, c.y() - 9 * k)
            speaker.lineTo(c.x() + 2 * k, c.y() + 9 * k)
            speaker.lineTo(c.x() - 4 * k, c.y() + 4 * k)
            speaker.lineTo(c.x() - 9 * k, c.y() + 4 * k)
            speaker.closeSubpath()
            p.setBrush(white)
            p.drawPath(speaker)
            pen = QPen(white, 2.0 * s)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            if self._sound_on:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(
                    QRectF(c.x() - 4 * k, c.y() - 7 * k, 14 * k, 14 * k),
                    -45 * 16,
                    90 * 16,
                )
            else:
                p.drawLine(
                    QPointF(c.x() + 6 * k, c.y() - 4 * k),
                    QPointF(c.x() + 12 * k, c.y() + 4 * k),
                )
                p.drawLine(
                    QPointF(c.x() + 6 * k, c.y() + 4 * k),
                    QPointF(c.x() + 12 * k, c.y() - 4 * k),
                )
        p.restore()

    def _paint_now_playing(self, p: QPainter, s: float) -> None:
        if not self._sound_on or not self._now_playing:
            return
        alpha = min(1.0, (self._clock - self._now_playing_at) / 0.6) * 0.75
        rect = QRectF(28 * s, self.height() - 52 * s, self.width() * 0.3, 26 * s)
        _draw_text(
            p,
            rect,
            f"♪  {self._now_playing}",
            _text_font(14 * s, QFont.Weight.DemiBold),
            _WHITE,
            alpha,
            align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )

    def _paint_toast(self, p: QPainter, s: float, alpha: float) -> None:
        font = _text_font(15 * s, QFont.Weight.Bold)
        w = QFontMetricsF(font).horizontalAdvance(self._toast) + 44 * s
        rect = QRectF((self.width() - w) / 2, 70 * s, w, 40 * s)
        p.save()
        p.setOpacity(alpha)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 235))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        p.restore()
        _draw_text(
            p,
            rect,
            self._toast,
            font,
            QColor(12, 12, 20),
            alpha,
            align=Qt.AlignmentFlag.AlignCenter,
            elide=False,
        )

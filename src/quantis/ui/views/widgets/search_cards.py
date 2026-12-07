"""Нативные карточки артистов/плейлистов и вкладки выдачи для страницы Поиска.

Рисуются через QPainter с цветами текущей темы (``paint_colors``), с плавной
анимацией наведения и корректным обрезанием длинных строк (``ElideRight``).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QRectF,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSizePolicy, QToolButton, QWidget

from quantis.ui.fonts import app_font
from quantis.ui.views.widgets.cover_art import gradient_for_name
from quantis.ui.views.widgets.delegate_paint_kit import paint_colors
from quantis.ui.views.widgets.source_badge import paint_source_badge

_SOURCE_NAMES: dict[str, str] = {
    "yandex": "Яндекс Музыка",
    "youtube": "YouTube Music",
    "soundcloud": "SoundCloud",
}

SLIM_SCROLLBAR_QSS = """
QScrollArea#searchGridScroll, QScrollArea#similarArtistsScroll {
    background: transparent;
    border: none;
}
QScrollArea#searchGridScroll QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0;
}
QScrollArea#searchGridScroll QScrollBar::handle:vertical {
    background: rgba(150, 160, 180, 90);
    border-radius: 3px;
    min-height: 28px;
}
QScrollArea#searchGridScroll QScrollBar::handle:vertical:hover {
    background: rgba(180, 190, 210, 150);
}
QScrollArea#searchGridScroll QScrollBar::add-line:vertical,
QScrollArea#searchGridScroll QScrollBar::sub-line:vertical,
QScrollArea#searchGridScroll QScrollBar::add-page:vertical,
QScrollArea#searchGridScroll QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
QScrollArea#similarArtistsScroll QScrollBar:horizontal {
    background: transparent;
    height: 4px;
    margin: 0 2px;
}
QScrollArea#similarArtistsScroll QScrollBar::handle:horizontal {
    background: rgba(150, 160, 180, 80);
    border-radius: 2px;
    min-width: 24px;
}
QScrollArea#similarArtistsScroll QScrollBar::add-line:horizontal,
QScrollArea#similarArtistsScroll QScrollBar::sub-line:horizontal,
QScrollArea#similarArtistsScroll QScrollBar::add-page:horizontal,
QScrollArea#similarArtistsScroll QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0px;
}
"""


def source_display_name(source: str) -> str:
    key = (source or "").strip().lower()
    return _SOURCE_NAMES.get(key, source.capitalize() if source else "")


def _with_alpha(color: QColor, alpha: int) -> QColor:
    out = QColor(color)
    out.setAlpha(max(0, min(255, alpha)))
    return out


def _draw_cover_art(
    painter: QPainter,
    rect: QRectF,
    *,
    pixmap: QPixmap,
    title: str,
    circular: bool,
    radius: float = 10.0,
    zoom: float = 1.0,
) -> None:
    clip = QPainterPath()
    if circular:
        clip.addEllipse(rect)
    else:
        clip.addRoundedRect(rect, radius, radius)

    painter.save()
    painter.setClipPath(clip)
    if not pixmap.isNull():
        dw = rect.width() * zoom
        dh = rect.height() * zoom
        target = QRectF(
            rect.center().x() - dw / 2.0,
            rect.center().y() - dh / 2.0,
            dw,
            dh,
        )
        # KeepAspectRatioByExpanding-кроп без искажения пропорций.
        pw, ph = float(pixmap.width()), float(pixmap.height())
        if pw > 0 and ph > 0:
            scale = max(dw / pw, dh / ph)
            sw, sh = pw * scale, ph * scale
            draw_rect = QRectF(
                target.center().x() - sw / 2.0,
                target.center().y() - sh / 2.0,
                sw,
                sh,
            )
            painter.drawPixmap(draw_rect, pixmap, QRectF(0, 0, pw, ph))
    else:
        c1, c2 = gradient_for_name(title or "Q")
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, c2)
        painter.fillPath(clip, grad)
        initial = (title.strip()[:1] or "?").upper()
        painter.setPen(QColor(255, 255, 255, 225))
        painter.setFont(app_font(max(13, int(rect.width() * 0.32)), QFont.Weight.Bold))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, initial)
    painter.restore()


class _HoverCardBase(QWidget):
    """База для анимированных карточек с плавным hover-переходом и обложкой."""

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
        self._title = title
        self._subtitle = subtitle
        self._source = source
        self._circular = circular
        self._pixmap = QPixmap()
        self._hover = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, value: object) -> None:
        try:
            self._hover = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self._hover = 0.0
        self.update()

    def set_image_path(self, path: str | None) -> None:
        if not path or not Path(path).is_file():
            return
        loaded = QPixmap(path)
        if not loaded.isNull():
            self._pixmap = loaded
            self.update()

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().enterEvent(event)
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().leaveEvent(event)
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class CompactEntityCard(_HoverCardBase):
    """Компактная адаптивная карточка для полки во вкладке «Всё» (без скроллбара)."""

    HEIGHT = 64

    def __init__(
        self,
        title: str,
        subtitle: str,
        *,
        source: str,
        circular: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            title, subtitle, source=source, circular=circular, parent=parent
        )
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(148)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(f"{title} — {subtitle}" if subtitle else title)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        colors = paint_colors()
        h = self._hover
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        # Полупрозрачная карточка в тоне темы + мягкий акцент при наведении
        bg = QColor(colors.bg_hover)
        base_alpha = max(10, colors.bg_idle.alpha() + 8)
        hover_alpha = min(52, colors.bg_hover.alpha() + 18)
        bg.setAlpha(int(base_alpha + (hover_alpha - base_alpha) * h))
        painter.setBrush(bg)

        border = QColor(colors.accent if h > 0.05 else colors.border)
        b_alpha = int(colors.border.alpha() + (95 - colors.border.alpha()) * h)
        border.setAlpha(max(12, min(140, b_alpha)))
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 12.0, 12.0)

        # Миниатюра
        thumb_size = 44.0
        thumb_rect = QRectF(10.0, (self.height() - thumb_size) / 2.0, thumb_size, thumb_size)
        _draw_cover_art(
            painter,
            thumb_rect,
            pixmap=self._pixmap,
            title=self._title,
            circular=self._circular,
            radius=9.0,
            zoom=1.0 + 0.05 * h,
        )
        if self._source:
            paint_source_badge(painter, thumb_rect, self._source, size=14)

        # Текст с честным ElideRight
        text_x = thumb_rect.right() + 10.0
        text_w = max(24.0, rect.right() - text_x - 10.0)

        title_font = app_font(10.5, QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(colors.title)
        title_text = QFontMetrics(title_font).elidedText(
            self._title, Qt.TextElideMode.ElideRight, int(text_w)
        )
        if self._subtitle:
            painter.drawText(
                QRectF(text_x, 12.0, text_w, 20.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                title_text,
            )
            sub_font = app_font(9.0)
            painter.setFont(sub_font)
            painter.setPen(colors.subtitle)
            sub_text = QFontMetrics(sub_font).elidedText(
                self._subtitle, Qt.TextElideMode.ElideRight, int(text_w)
            )
            painter.drawText(
                QRectF(text_x, 33.0, text_w, 18.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                sub_text,
            )
        else:
            painter.drawText(
                QRectF(text_x, 0.0, text_w, float(self.height())),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                title_text,
            )
        painter.end()


class GridEntityCard(_HoverCardBase):
    """Крупная карточка для сетки во вкладках «Авторы» и «Плейлисты»."""

    CARD_W = 166
    CARD_H = 212

    def __init__(
        self,
        title: str,
        subtitle: str,
        *,
        source: str,
        circular: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            title, subtitle, source=source, circular=circular, parent=parent
        )
        self.setFixedSize(self.CARD_W, self.CARD_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setToolTip(f"{title} — {subtitle}" if subtitle else title)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        colors = paint_colors()
        h = self._hover
        lift = 4.0 * h
        card_rect = QRectF(2.0, 6.0 - lift, self.width() - 4.0, self.height() - 8.0)

        # Фон карточки
        bg = QColor(colors.bg_hover)
        base_alpha = max(8, colors.bg_idle.alpha() + 6)
        hover_alpha = min(48, colors.bg_hover.alpha() + 18)
        bg.setAlpha(int(base_alpha + (hover_alpha - base_alpha) * h))
        painter.setBrush(bg)

        border = QColor(colors.accent if h > 0.05 else colors.border)
        b_alpha = int(colors.border.alpha() * 0.7 + (115 - colors.border.alpha() * 0.7) * h)
        border.setAlpha(max(10, min(155, b_alpha)))
        painter.setPen(QPen(border, 1.0 + 0.5 * h))
        painter.drawRoundedRect(card_rect, 16.0, 16.0)

        # Обложка / портрет
        art_size = 124.0 if self._circular else 134.0
        art_x = card_rect.center().x() - art_size / 2.0
        art_y = card_rect.top() + (16.0 if self._circular else 12.0)
        art_rect = QRectF(art_x, art_y, art_size, art_size)

        if h > 0.02:
            glow_rect = art_rect.adjusted(-2.0, -2.0, 2.0, 2.0)
            painter.setPen(QPen(_with_alpha(colors.accent, int(90 * h)), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self._circular:
                painter.drawEllipse(glow_rect)
            else:
                painter.drawRoundedRect(glow_rect, 14.0, 14.0)

        _draw_cover_art(
            painter,
            art_rect,
            pixmap=self._pixmap,
            title=self._title,
            circular=self._circular,
            radius=12.0,
            zoom=1.0 + 0.05 * h,
        )
        if self._source:
            paint_source_badge(painter, art_rect, self._source, size=18)

        # Подпись под обложкой
        text_left = card_rect.left() + 12.0
        text_w = card_rect.width() - 24.0
        align = (
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
            if self._circular
            else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

        title_y = art_rect.bottom() + 10.0
        title_font = app_font(10.5, QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(colors.title)
        title_elided = QFontMetrics(title_font).elidedText(
            self._title, Qt.TextElideMode.ElideRight, int(text_w)
        )
        painter.drawText(QRectF(text_left, title_y, text_w, 20.0), align, title_elided)

        if self._subtitle:
            sub_font = app_font(9.0)
            painter.setFont(sub_font)
            painter.setPen(colors.subtitle)
            sub_elided = QFontMetrics(sub_font).elidedText(
                self._subtitle, Qt.TextElideMode.ElideRight, int(text_w)
            )
            painter.drawText(
                QRectF(text_left, title_y + 20.0, text_w, 18.0), align, sub_elided
            )
        painter.end()


class SearchKindTab(QToolButton):
    """Underline-вкладка типа выдачи («Всё», «Треки 32», «Авторы 17», «Плейлисты 15»)."""

    def __init__(self, label: str, kind_key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._base_label = label
        self._count: int | None = None
        self.setProperty("kindKey", kind_key)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)
        self._hovered = False
        self._update_metrics()

    def set_count(self, count: int | None) -> None:
        if self._count == count:
            return
        self._count = count
        self._update_metrics()
        self.update()

    def _display_text(self) -> str:
        if self._count is not None and self._count > 0:
            return f"{self._base_label}  {self._count}"
        return self._base_label

    def _update_metrics(self) -> None:
        fm = QFontMetrics(app_font(10.5, QFont.Weight.DemiBold))
        width = fm.horizontalAdvance(self._display_text()) + 22
        self.setFixedWidth(max(62, width))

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
        colors = paint_colors()
        active = self.isChecked()

        font = app_font(10.5, QFont.Weight.DemiBold if active else QFont.Weight.Medium)
        painter.setFont(font)
        if active:
            painter.setPen(colors.title)
        elif self._hovered:
            painter.setPen(_with_alpha(colors.title, 210))
        else:
            painter.setPen(colors.subtitle)

        text_rect = QRectF(0.0, 0.0, float(self.width()), float(self.height() - 4))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, self._display_text())

        if active:
            bar_w = max(24.0, self.width() - 18.0)
            bar_x = (self.width() - bar_w) / 2.0
            bar_y = float(self.height() - 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colors.accent)
            painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 2.6), 1.3, 1.3)
        elif self._hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_with_alpha(colors.border, 90))
            painter.drawRoundedRect(
                QRectF(10.0, float(self.height() - 3), float(self.width() - 20), 2.0),
                1.0,
                1.0,
            )
        painter.end()

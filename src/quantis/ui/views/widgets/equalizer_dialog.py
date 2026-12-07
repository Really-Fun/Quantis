"""Диалог 10-полосного эквалайзера и кроссфейда."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from quantis.config.media_backend import resolve_media_backend
from quantis.player.equalizer import (
    EQ_BAND_LABELS,
    EQ_MAX_DB,
    EQ_MIN_DB,
    EQ_PRESETS,
    ffmpeg_available,
)
from quantis.ui.live_palette import LivePalette
from quantis.ui.preferences import UiPreferences

_SLIDER_SCALE = 2  # шаг 0.5 дБ: -24..+24

_DIALOG_QSS = """
QDialog#equalizerDialog {
    background: #14171f;
    color: #f2f4f8;
    border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 14px;
}
QLabel#eqTitle {
    font-size: 18px;
    font-weight: 700;
    color: #ffffff;
}
QLabel#eqHint {
    font-size: 11px;
    color: rgba(255, 255, 255, 145);
}
QLabel#eqBandValue {
    font-size: 10px;
    color: rgba(255, 255, 255, 190);
}
QLabel#eqBandFreq {
    font-size: 10px;
    font-weight: 600;
    color: rgba(255, 255, 255, 150);
}
QCheckBox#eqToggle {
    font-size: 13px;
    font-weight: 600;
    color: #f2f4f8;
    spacing: 8px;
}
QComboBox#eqPreset {
    background: rgba(255, 255, 255, 14);
    color: #f2f4f8;
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: 8px;
    padding: 5px 10px;
    min-width: 150px;
}
QComboBox#eqPreset QAbstractItemView {
    background: #1b1f2a;
    color: #f2f4f8;
    selection-background-color: rgba(255, 255, 255, 34);
}
QPushButton#eqButton {
    background: rgba(255, 255, 255, 16);
    color: #f2f4f8;
    border: 1px solid rgba(255, 255, 255, 24);
    border-radius: 8px;
    padding: 6px 14px;
    font-weight: 600;
}
QPushButton#eqButton:hover {
    background: rgba(255, 255, 255, 28);
}
QFrame#eqDivider {
    background: rgba(255, 255, 255, 18);
}
QSlider::groove:vertical {
    width: 4px;
    background: rgba(255, 255, 255, 28);
    border-radius: 2px;
}
QSlider::handle:vertical {
    height: 14px;
    width: 14px;
    margin: 0 -5px;
    border-radius: 7px;
    background: #ffffff;
}
QSlider::sub-page:vertical {
    background: rgba(255, 255, 255, 22);
    border-radius: 2px;
}
QSlider::add-page:vertical {
    background: rgba(130, 170, 255, 190);
    border-radius: 2px;
}
"""


class _EqCurvePreview(QWidget):
    """Плавная кривая АЧХ по 10 полосам эквалайзера."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bands: list[float] = [0.0] * 10
        self._enabled = False
        self.setFixedHeight(76)

    def set_state(self, bands: list[float], enabled: bool) -> None:
        self._bands = list(bands)[:10]
        self._enabled = enabled
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        pad_x, pad_y = 14.0, 10.0

        # Фон и нулевая линия 0 дБ
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 10))
        painter.drawRoundedRect(0, 0, int(w), int(h), 10, 10)

        mid_y = h / 2.0
        painter.setPen(QPen(QColor(255, 255, 255, 26), 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(pad_x, mid_y), QPointF(w - pad_x, mid_y))

        count = len(self._bands)
        if count < 2:
            painter.end()
            return

        span_x = max(1.0, w - 2 * pad_x)
        span_y = max(1.0, (h - 2 * pad_y) / 2.0)
        pts = [
            QPointF(
                pad_x + span_x * i / (count - 1),
                mid_y - (val / EQ_MAX_DB) * span_y,
            )
            for i, val in enumerate(self._bands)
        ]

        curve = QPainterPath(pts[0])
        for prev, cur in zip(pts, pts[1:], strict=False):
            mid = QPointF((prev.x() + cur.x()) / 2.0, (prev.y() + cur.y()) / 2.0)
            curve.quadTo(prev, mid)
        curve.lineTo(pts[-1])

        palette = LivePalette.instance().current
        accent = QColor(palette.accent) if self._enabled else QColor(145, 155, 175)

        fill = QPainterPath(curve)
        fill.lineTo(pts[-1].x(), mid_y)
        fill.lineTo(pts[0].x(), mid_y)
        fill.closeSubpath()
        grad = QLinearGradient(0, pad_y, 0, h - pad_y)
        top = QColor(accent)
        top.setAlpha(90 if self._enabled else 35)
        bottom = QColor(accent)
        bottom.setAlpha(10)
        grad.setColorAt(0.0, top)
        grad.setColorAt(1.0, bottom)
        painter.fillPath(fill, grad)

        pen = QPen(accent, 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(curve)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 220 if self._enabled else 100))
        for pt in pts:
            painter.drawEllipse(pt, 2.8, 2.8)
        painter.end()


class EqualizerDialog(QDialog):
    """Окно 10-полосного эквалайзера: пресеты, preamp и ручная настройка."""

    def __init__(
        self,
        preferences: UiPreferences | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._prefs = preferences or UiPreferences()
        self.setObjectName("equalizerDialog")
        self.setWindowTitle("Эквалайзер — Quantis")
        self.setMinimumWidth(640)
        self.setStyleSheet(_DIALOG_QSS)

        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(250)
        self._commit_timer.timeout.connect(self._flush_sliders)
        self._pending_preset: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # ── Шапка: заголовок, вкл/выкл, пресет, сброс ────────────────────
        top = QHBoxLayout()
        top.setSpacing(12)
        title = QLabel("Эквалайзер")
        title.setObjectName("eqTitle")
        top.addWidget(title)
        top.addStretch()

        self._enable_cb = QCheckBox("Включён")
        self._enable_cb.setObjectName("eqToggle")
        self._enable_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        self._enable_cb.toggled.connect(self._on_enabled_toggled)
        top.addWidget(self._enable_cb)

        self._preset_combo = QComboBox()
        self._preset_combo.setObjectName("eqPreset")
        self._preset_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        for preset_id, (label, _bands, _preamp) in EQ_PRESETS.items():
            self._preset_combo.addItem(label, preset_id)
        self._preset_combo.addItem("Свой", "custom")
        self._preset_combo.currentIndexChanged.connect(self._on_preset_selected)
        top.addWidget(self._preset_combo)

        reset_btn = QPushButton("Сбросить")
        reset_btn.setObjectName("eqButton")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._on_reset)
        top.addWidget(reset_btn)
        root.addLayout(top)

        # ── График АЧХ ───────────────────────────────────────────────────
        self._curve = _EqCurvePreview(self)
        root.addWidget(self._curve)

        # ── Полосы: Preamp + 10 частот ───────────────────────────────────
        sliders_row = QHBoxLayout()
        sliders_row.setSpacing(10)

        self._preamp_slider, self._preamp_value = self._make_band_column(
            sliders_row, "Pre"
        )
        self._preamp_slider.valueChanged.connect(self._on_preamp_moved)

        sep = QFrame()
        sep.setObjectName("eqDivider")
        sep.setFixedWidth(1)
        sliders_row.addWidget(sep)

        self._band_sliders: list[QSlider] = []
        self._band_labels: list[QLabel] = []
        for idx, freq_label in enumerate(EQ_BAND_LABELS):
            slider, val_label = self._make_band_column(sliders_row, freq_label)
            slider.valueChanged.connect(
                lambda _v, i=idx: self._on_band_moved(i)
            )
            self._band_sliders.append(slider)
            self._band_labels.append(val_label)
        root.addLayout(sliders_row)

        # ── Подсказка по движку + кнопка закрытия ────────────────────────
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        backend = resolve_media_backend()
        if backend == "vlc":
            hint_text = "Движок VLC: изменения применяются мгновенно в реальном времени."
        elif ffmpeg_available():
            hint_text = (
                "Движок Qt Multimedia: обработка звука через FFmpeg DSP "
                "(изменения применяются с короткой паузой ~0.3 с)."
            )
        else:
            hint_text = (
                "Для работы эквалайзера на Qt Multimedia установите ffmpeg "
                "или переключите движок на VLC."
            )
        hint = QLabel(hint_text)
        hint.setObjectName("eqHint")
        hint.setWordWrap(True)
        bottom.addWidget(hint, stretch=1)

        close_btn = QPushButton("Готово")
        close_btn.setObjectName("eqButton")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._sync_from_prefs()

    @staticmethod
    def _make_band_column(
        parent_layout: QHBoxLayout, label_text: str
    ) -> tuple[QSlider, QLabel]:
        col = QVBoxLayout()
        col.setSpacing(6)
        col.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        val_label = QLabel("0.0")
        val_label.setObjectName("eqBandValue")
        val_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        val_label.setFixedWidth(36)
        col.addWidget(val_label, 0, Qt.AlignmentFlag.AlignHCenter)

        slider = QSlider(Qt.Orientation.Vertical)
        slider.setRange(
            int(EQ_MIN_DB * _SLIDER_SCALE),
            int(EQ_MAX_DB * _SLIDER_SCALE),
        )
        slider.setFixedHeight(150)
        slider.setCursor(Qt.CursorShape.PointingHandCursor)
        col.addWidget(slider, 0, Qt.AlignmentFlag.AlignHCenter)

        freq_label = QLabel(label_text)
        freq_label.setObjectName("eqBandFreq")
        freq_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(freq_label, 0, Qt.AlignmentFlag.AlignHCenter)

        parent_layout.addLayout(col, stretch=1)
        return slider, val_label

    @staticmethod
    def _fmt_db(value: float) -> str:
        if abs(value) < 0.05:
            return "0"
        return f"{value:+.1f}"

    def _current_bands(self) -> list[float]:
        return [s.value() / _SLIDER_SCALE for s in self._band_sliders]

    def _sync_from_prefs(self) -> None:
        enabled = self._prefs.equalizer_enabled
        preamp = self._prefs.equalizer_preamp
        bands = self._prefs.equalizer_bands
        preset = self._prefs.equalizer_preset

        self._enable_cb.blockSignals(True)
        self._enable_cb.setChecked(enabled)
        self._enable_cb.blockSignals(False)

        self._preset_combo.blockSignals(True)
        idx = self._preset_combo.findData(preset)
        if idx < 0:
            idx = self._preset_combo.findData("custom")
        if idx >= 0:
            self._preset_combo.setCurrentIndex(idx)
        self._preset_combo.blockSignals(False)

        self._preamp_slider.blockSignals(True)
        self._preamp_slider.setValue(int(round(preamp * _SLIDER_SCALE)))
        self._preamp_slider.blockSignals(False)
        self._preamp_value.setText(self._fmt_db(preamp))

        for slider, label, gain in zip(
            self._band_sliders, self._band_labels, bands, strict=False
        ):
            slider.blockSignals(True)
            slider.setValue(int(round(gain * _SLIDER_SCALE)))
            slider.blockSignals(False)
            label.setText(self._fmt_db(gain))

        self._curve.set_state(list(bands), enabled)

    def _on_enabled_toggled(self, checked: bool) -> None:
        self._prefs.set_equalizer_enabled(checked)
        self._curve.set_state(self._current_bands(), checked)

    def _on_preset_selected(self, index: int) -> None:
        preset_id = str(self._preset_combo.itemData(index) or "")
        preset = EQ_PRESETS.get(preset_id)
        if preset is None:
            return
        _title, bands, preamp = preset
        self._commit_timer.stop()
        self._preamp_slider.blockSignals(True)
        self._preamp_slider.setValue(int(round(preamp * _SLIDER_SCALE)))
        self._preamp_slider.blockSignals(False)
        self._preamp_value.setText(self._fmt_db(preamp))
        for slider, label, gain in zip(
            self._band_sliders, self._band_labels, bands, strict=False
        ):
            slider.blockSignals(True)
            slider.setValue(int(round(gain * _SLIDER_SCALE)))
            slider.blockSignals(False)
            label.setText(self._fmt_db(gain))
        if not self._enable_cb.isChecked() and preset_id != "flat":
            self._enable_cb.blockSignals(True)
            self._enable_cb.setChecked(True)
            self._enable_cb.blockSignals(False)
            self._prefs.set_equalizer_enabled(True)
        self._prefs.set_equalizer_preamp(preamp)
        self._prefs.set_equalizer_bands(bands, preset=preset_id)
        self._curve.set_state(list(bands), self._enable_cb.isChecked())

    def _on_preamp_moved(self, raw_value: int) -> None:
        db = raw_value / _SLIDER_SCALE
        self._preamp_value.setText(self._fmt_db(db))
        self._mark_custom()
        self._commit_timer.start()

    def _on_band_moved(self, band_index: int) -> None:
        db = self._band_sliders[band_index].value() / _SLIDER_SCALE
        self._band_labels[band_index].setText(self._fmt_db(db))
        self._mark_custom()
        self._curve.set_state(self._current_bands(), self._enable_cb.isChecked())
        self._commit_timer.start()

    def _mark_custom(self) -> None:
        self._pending_preset = "custom"
        custom_idx = self._preset_combo.findData("custom")
        if custom_idx >= 0 and self._preset_combo.currentIndex() != custom_idx:
            self._preset_combo.blockSignals(True)
            self._preset_combo.setCurrentIndex(custom_idx)
            self._preset_combo.blockSignals(False)

    def _flush_sliders(self) -> None:
        preamp = self._preamp_slider.value() / _SLIDER_SCALE
        bands = self._current_bands()
        self._prefs.set_equalizer_preamp(preamp)
        self._prefs.set_equalizer_bands(
            bands, preset=self._pending_preset or self._prefs.equalizer_preset
        )
        self._pending_preset = None

    def _on_reset(self) -> None:
        flat_idx = self._preset_combo.findData("flat")
        if flat_idx >= 0:
            self._preset_combo.setCurrentIndex(flat_idx)
            self._on_preset_selected(flat_idx)

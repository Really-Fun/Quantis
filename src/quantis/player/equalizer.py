"""10-полосный графический эквалайзер: частоты, пресеты, состояние и FFmpeg-фильтр."""

from __future__ import annotations

import shutil
from dataclasses import dataclass

EQ_BAND_FREQS: tuple[int, ...] = (
    32,
    64,
    125,
    250,
    500,
    1000,
    2000,
    4000,
    8000,
    16000,
)
EQ_BAND_LABELS: tuple[str, ...] = (
    "32",
    "64",
    "125",
    "250",
    "500",
    "1k",
    "2k",
    "4k",
    "8k",
    "16k",
)

EQ_MIN_DB = -12.0
EQ_MAX_DB = 12.0

# id -> (название, 10 полос дБ, preamp дБ)
EQ_PRESETS: dict[str, tuple[str, tuple[float, ...], float]] = {
    "flat": ("Обычный", (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0), 0.0),
    "bass": (
        "Глубокий бас",
        (6.0, 5.0, 3.5, 1.5, 0.0, 0.0, 0.5, 1.0, 1.5, 2.0),
        -2.0,
    ),
    "rock": (
        "Рок",
        (4.5, 3.0, 1.5, -1.0, -1.5, 0.5, 2.5, 4.0, 4.5, 4.0),
        -1.5,
    ),
    "pop": (
        "Поп",
        (-1.0, 1.5, 3.5, 4.0, 2.5, 0.0, -1.0, -1.0, 1.5, 2.5),
        -1.0,
    ),
    "electronic": (
        "Электроника",
        (5.5, 4.5, 2.0, 0.0, -1.5, 1.0, 2.5, 3.5, 4.5, 5.0),
        -2.0,
    ),
    "vocal": (
        "Вокал",
        (-2.0, -1.5, 0.0, 2.5, 4.5, 4.5, 3.0, 1.5, 0.0, -1.0),
        -1.0,
    ),
    "jazz": (
        "Джаз",
        (3.0, 2.5, 1.0, 2.0, -1.0, -1.0, 0.0, 1.5, 2.5, 3.5),
        -1.0,
    ),
    "classical": (
        "Классика",
        (4.0, 3.0, 2.0, 1.0, -1.0, -1.0, 0.0, 2.0, 3.0, 4.0),
        -1.0,
    ),
    "night": (
        "Ночной",
        (-3.5, -2.0, 0.0, 1.5, 2.0, 1.5, 0.5, -1.0, -2.5, -3.5),
        0.0,
    ),
}


def clamp_db(value: float) -> float:
    return max(EQ_MIN_DB, min(EQ_MAX_DB, round(float(value), 1)))


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


@dataclass(frozen=True)
class EqualizerState:
    enabled: bool = False
    bands: tuple[float, ...] = (0.0,) * 10
    preamp: float = 0.0
    preset: str = "flat"

    @property
    def is_active(self) -> bool:
        """True, если эквалайзер включён и реально меняет АЧХ."""
        if not self.enabled:
            return False
        if abs(self.preamp) >= 0.1:
            return True
        return any(abs(v) >= 0.1 for v in self.bands[:10])

    def signature(self) -> str:
        if not self.is_active:
            return "off"
        parts = [f"{self.preamp:.1f}"] + [f"{v:.1f}" for v in self.bands[:10]]
        return "_".join(parts)

    def ffmpeg_filter(self) -> str:
        """Собирает FFmpeg `-af` цепочку для 10-полосного эквалайзера."""
        if not self.is_active:
            return ""
        filters: list[str] = []
        if abs(self.preamp) >= 0.1:
            filters.append(f"volume={self.preamp:.1f}dB")
        for freq, gain in zip(EQ_BAND_FREQS, self.bands[:10], strict=False):
            if abs(gain) < 0.1:
                continue
            filters.append(f"equalizer=f={freq}:t=o:w=1:g={gain:.1f}")
        return ",".join(filters)

    @classmethod
    def from_preferences(cls) -> EqualizerState:
        try:
            from quantis.ui.preferences import UiPreferences

            prefs = UiPreferences()
            return cls(
                enabled=prefs.equalizer_enabled,
                bands=prefs.equalizer_bands,
                preamp=prefs.equalizer_preamp,
                preset=prefs.equalizer_preset,
            )
        except Exception:
            return cls()

# SPDX-License-Identifier: GPL-3.0-or-later
"""AFC: медленная подстройка цифрового смесителя по CFO пакетов своей сети."""
from __future__ import annotations

import statistics
from collections import deque


class Afc:
    """Копит CFO (Гц относительно номинала канала) и решает, насколько сдвинуть смеситель."""

    def __init__(self, window: int = 12, min_samples: int = 8, threshold_hz: float = 4000.0,
                 gain: float = 0.3, limit_hz: float = 90e3):
        self.samples: deque[float] = deque(maxlen=window)
        self.min_samples = min_samples
        self.threshold = threshold_hz
        self.gain = gain
        self.limit = limit_hz
        self.shift = 0.0        # текущий сдвиг смесителя, Гц
        self.skipped = 0        # пакеты чужих сетей, не участвующие в подстройке

    @property
    def median(self) -> float | None:
        return statistics.median(self.samples) if len(self.samples) >= self.min_samples else None

    def add(self, cfo_hz: float) -> float | None:
        """Учитывает пакет своей сети; возвращает новый сдвиг, если его пора менять."""
        if abs(cfo_hz) > self.limit:
            return None
        self.samples.append(cfo_hz)
        med = self.median
        if med is None or abs(med - self.shift) <= self.threshold:
            return None
        self.shift += self.gain * (med - self.shift)
        return self.shift

    def describe(self, carrier_hz: float) -> str:
        med = self.median
        if med is None:
            return (f"AFC: своих пакетов {len(self.samples)}/{self.min_samples}, "
                    f"чужих пропущено {self.skipped}, сдвиг смесителя {self.shift / 1e3:+.1f} kHz")
        return (f"AFC: cfo_med={med:+.0f} Hz ({med / carrier_hz * 1e6:+.1f} ppm), "
                f"сдвиг смесителя {self.shift / 1e3:+.1f} kHz, осталось {(med - self.shift) / 1e3:+.1f} kHz, "
                f"чужих пропущено {self.skipped}")

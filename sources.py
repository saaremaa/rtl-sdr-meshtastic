# SPDX-License-Identifier: GPL-3.0-or-later
"""Источники IQ (RTL-SDR вживую или файл) и фронтенд: перенос, фильтр, децимация."""
from __future__ import annotations

import math
import queue
import threading
import time

import numpy as np
from scipy.signal import firwin, oaconvolve


def plan_rates(bw: float, rate: float | None = None):
    """Выбирает частоту RTL-SDR (целое кратное BW) и смещение сигнала относительно центра."""
    if rate is None:
        d = max(4, math.ceil(0.9e6 / bw))
        rate = bw * d
    d = rate / bw
    if abs(d - round(d)) > 1e-6:
        raise ValueError(f"частота {rate:.0f} должна быть целым кратным полосы {bw:.0f}")
    d = int(round(d))
    if not (900_001 <= rate <= 3_200_000 or 225_001 <= rate <= 300_000):
        raise ValueError(f"частота {rate:.0f} вне диапазонов, поддерживаемых RTL-SDR")
    offset = rate / 4.0  # сигнал стоит на +fs/4 от центра, вдали от пика на нуле
    return rate, d, offset


class FrontEnd:
    """Переносит сигнал в основную полосу, фильтрует и децимирует до fs = BW."""

    def __init__(self, fs_in: float, decim: int, offset_hz: float, bw: float, taps: int = 129,
                 max_cfo_hz: float = 90e3):
        self.fs, self.decim, self.offset = fs_in, decim, offset_hz
        # пропускает ±(BW/2 + макс. отклонение), ограничено выходной частотой; точный фильтр позже
        fs_out = fs_in / decim
        cutoff = min(0.5 * bw + max_cfo_hz, 0.45 * fs_out)
        self.h = firwin(taps, cutoff, fs=fs_in).astype(np.float32)
        self.tail = np.zeros(taps - 1, np.complex64)
        self.n = 0            # уже обработанные входные отсчёты
        self.phase = 0        # фаза децимации
        self.shift = 0.0      # подстройка AFC, Гц (добавляется к offset)
        self.nco = 0.0        # накопленная фаза смесителя в оборотах: сдвиг меняется без скачка
        self.out_count = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        step = (self.offset + self.shift) / self.fs
        ph = self.nco + step * np.arange(len(x), dtype=np.float64)
        ph -= np.floor(ph)
        self.nco = (self.nco + step * len(x)) % 1.0
        y = x.astype(np.complex64) * np.exp(-2j * np.pi * ph).astype(np.complex64)
        self.n += len(x)
        z = np.concatenate([self.tail, y])
        self.tail = z[-(len(self.h) - 1):]
        f = oaconvolve(z, self.h, mode="valid").astype(np.complex64)
        out = f[self.phase::self.decim]
        self.phase = (self.phase - len(f)) % self.decim
        self.out_count += len(out)
        return out


def cu8_to_complex(raw: bytes | np.ndarray) -> np.ndarray:
    a = np.frombuffer(raw, np.uint8).astype(np.float32)
    a = (a - 127.4) / 128.0
    return (a[0::2] + 1j * a[1::2]).astype(np.complex64)


CLIP_LEVEL = 0.98


class ClipMonitor:
    """Считает долю отсчётов, упёршихся в края 8-битного АЦП (0 или 255)."""

    def __init__(self, rate: float, window_s: float = 1.0, threshold: float = 0.01):
        self.window = max(1024, int(rate * window_s))
        self.threshold = threshold
        self.clipped = 0
        self.total = 0

    def feed(self, x: np.ndarray) -> float | None:
        """Добавляет блок IQ; в конце окна возвращает долю насыщенных отсчётов."""
        if len(x) == 0:
            return None
        clipped = int(np.count_nonzero(
            (np.abs(x.real) >= CLIP_LEVEL) | (np.abs(x.imag) >= CLIP_LEVEL)))
        self.clipped += clipped
        self.total += len(x)
        if self.total < self.window:
            return None
        frac = self.clipped / self.total
        self.clipped = 0
        self.total = 0
        return frac

    def reset(self):
        self.clipped = 0
        self.total = 0


class FileSource:
    FORMATS = {".cu8": "cu8", ".bin": "cu8", ".raw": "cu8", ".cs8": "cs8",
               ".cs16": "cs16", ".cf32": "cf32", ".cfile": "cf32", ".fc32": "cf32", ".iq": "cf32"}

    def __init__(self, path: str, fmt: str | None = None, chunk: int = 262144):
        import os
        self.path = path
        ext = os.path.splitext(path)[1].lower()
        self.fmt = fmt or self.FORMATS.get(ext, "cu8")
        self.chunk = chunk
        self.f = open(path, "rb")
        self.dropped = 0

    def chunks(self):
        bps = {"cu8": 2, "cs8": 2, "cs16": 4, "cf32": 8}[self.fmt]
        while True:
            raw = self.f.read(self.chunk * bps)
            if not raw:
                return
            raw = raw[: len(raw) - len(raw) % bps]
            if self.fmt == "cu8":
                yield cu8_to_complex(raw)
            elif self.fmt == "cs8":
                a = np.frombuffer(raw, np.int8).astype(np.float32) / 128.0
                yield (a[0::2] + 1j * a[1::2]).astype(np.complex64)
            elif self.fmt == "cs16":
                a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
                yield (a[0::2] + 1j * a[1::2]).astype(np.complex64)
            else:
                yield np.frombuffer(raw, np.complex64).copy()

    def close(self):
        self.f.close()


def _prepare_rtlsdr_dll():
    """В Windows предпочитает rtlsdr.dll из папки drivers/ (например, драйвер RTL-SDR Blog V4)."""
    import os
    import sys
    if sys.platform != "win32":
        return None
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(here, "drivers"), here):
        if os.path.exists(os.path.join(d, "rtlsdr.dll")):
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            sys.modules["pyrtlsdrlib"] = None  # не использовать DLL, встроенную в пакет
            return d
    return None


class RtlSource:
    """Читает RTL-SDR в отдельном потоке, чтобы не терять отсчёты."""

    def __init__(self, center_hz: float, rate: float, gain="auto", ppm: int = 0, index: int = 0,
                 bias_tee: bool = False, serial: str | None = None, record_path: str | None = None,
                 chunk: int = 65536):
        self.dll_dir = _prepare_rtlsdr_dll()
        from rtlsdr import RtlSdr
        if serial:
            index = RtlSdr.get_device_index_by_serial(serial)
        self.sdr = RtlSdr(device_index=index)
        self.sdr.sample_rate = rate
        self.sdr.center_freq = center_hz
        if ppm:
            self.sdr.freq_correction = int(ppm)
        self.warnings = []
        self.gain_guard = True
        try:
            self.tuner = int(self.sdr.get_tuner_type())   # 5 = R820T, 6 = R828D (RTL-SDR Blog V4)
        except Exception:  # noqa: BLE001
            self.tuner = -1
        self.notes = []
        if self.tuner == 6 and not self.dll_dir:
            self.notes.append(
                "тюнер R828D (RTL-SDR Blog V4 или обычный клон). Клоны работают со стандартной DLL; "
                "только для оригинального V4 имеет смысл класть DLL от RTL-SDR Blog в drivers\\.")
        self._valid_gains: list[float] = []
        self._current_gain: float | None = None
        gstr = str(gain).strip().lower()
        self._gain_auto = gstr == "auto"
        if self._gain_auto:
            self.sdr.gain = "auto"
        else:
            want = float(gstr)
            try:
                valid = sorted(g / 10 for g in self.sdr.get_gains())
            except Exception:  # noqa: BLE001
                valid = []
            self._valid_gains = valid
            target = want
            if valid:
                target = min(valid, key=lambda g: abs(g - want))
                if want < valid[0] - 1e-6 or want > valid[-1] + 1e-6:
                    self.warnings.append(
                        f"запрошено усиление {want:g} дБ, тюнер умеет {valid[0]:g}..{valid[-1]:g} дБ; "
                        f"выставлено {target:g} дБ")
            self.sdr.set_manual_gain_enabled(True)
            self.sdr.gain = target
            try:
                got = float(self.sdr.get_gain())
            except Exception:  # noqa: BLE001
                got = target
            self._current_gain = got
            if valid and abs(got - target) > 0.5:
                self.warnings.append(f"запрошено усиление {target:g} дБ, а донгл сообщает {got:g} дБ "
                                     f"(допустимые: {', '.join(f'{g:g}' for g in valid) or 'нет'})")
            elif not valid:
                self.warnings.append("драйвер не сообщил список допустимых усилений; усиление могло не примениться")
        if bias_tee:
            try:
                self.sdr.set_bias_tee(True)
            except Exception as e:  # noqa: BLE001
                print(f"[внимание] bias-tee не поддерживается: {e}")
        self.chunk = chunk
        # большая очередь: декодер может отстать на секунды, не теряя отсчёты
        self.q: queue.Queue = queue.Queue(maxsize=max(64, int(20 * rate / chunk)))
        self.dropped = 0
        self.sample_rate = float(rate)
        self._clip = ClipMonitor(rate, window_s=1.0, threshold=0.01)
        self._clip_bad_windows = 0
        self._clip_min_warned = False
        self._clip_auto_warned = False
        self.stop_evt = threading.Event()
        self.rec = open(record_path, "wb") if record_path else None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def info(self) -> dict:
        s = self.sdr
        try:
            gains = [g / 10 for g in s.get_gains()]
        except Exception:  # noqa: BLE001
            gains = []
        return {"centro_hz": s.center_freq, "taxa": s.sample_rate, "ganho": s.gain,
                "ppm": s.freq_correction, "ganhos_validos": gains}

    def _cb(self, values, _ctx):
        # асинхронное чтение: libusb держит несколько буферов в полёте, поэтому нет разрывов между
        # чтениями (синхронное чтение теряло ~0,4 мс на блок и портило пакеты)
        raw = bytes(values)
        if self.rec:
            self.rec.write(raw)
        try:
            self.q.put_nowait((time.time(), raw))
        except queue.Full:
            self.dropped += len(raw) // 2

    def _run(self):
        try:
            self.sdr.DEFAULT_ASYNC_BUF_NUMBER = 32
            self.sdr.read_bytes_async(self._cb, num_bytes=2 * self.chunk)
        except Exception as e:  # noqa: BLE001
            if not self.stop_evt.is_set():
                self.q.put(e)

    GAIN_STEP_DB = 6.0

    def _warn(self, msg: str):
        self.warnings.append(msg)
        print(f"[внимание] {msg}", flush=True)

    def _handle_clip(self, frac: float):
        if frac < self._clip.threshold:
            self._clip_bad_windows = 0
            return
        self._clip_bad_windows += 1
        if self._clip_bad_windows < 2:
            return
        self._clip_bad_windows = 0
        pct = frac * 100
        if self._gain_auto:
            if not self._clip_auto_warned:
                self._clip_auto_warned = True
                self._warn(
                    f"перегрузка АЦП {pct:.1f}% при автоусилении. С внешним LNA +32 дБ "
                    "задайте ручное минимальное усиление (GAIN=0.1) и при необходимости аттенюатор.")
            return
        cur = self._current_gain
        if cur is None:
            return
        lower = [g for g in self._valid_gains if g < cur - 0.05]
        if lower:
            candidates = [g for g in lower if g <= cur - self.GAIN_STEP_DB]
            nxt = max(candidates) if candidates else min(lower)
            try:
                self.sdr.gain = nxt
                try:
                    got = float(self.sdr.get_gain())
                except Exception:  # noqa: BLE001
                    got = nxt
            except Exception as e:  # noqa: BLE001
                self._warn(f"перегрузка АЦП {pct:.1f}%, но снизить усиление не удалось: {e}")
                return
            self._current_gain = got
            self._clip_min_warned = False
            self._warn(f"перегрузка АЦП {pct:.1f}% - усиление снижено {cur:g} → {got:g} дБ")
            return
        if not self._clip_min_warned:
            self._clip_min_warned = True
            low = self._valid_gains[0] if self._valid_gains else cur
            self._warn(
                f"перегрузка АЦП {pct:.1f}% при минимальном усилении тюнера {cur:g} дБ "
                f"(минимум {low:g} дБ). Внешний LNA +32 дБ или сильный передатчик перегружает "
                "донгл: поставьте аттенюатор 10–20 дБ перед SDR или уменьшите/отключите LNA.")

    def chunks(self):
        while not self.stop_evt.is_set():
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                if not self.thread.is_alive() and self.q.empty():
                    # донгл отключён: чтение закончилось без исключения
                    raise RuntimeError("чтение RTL-SDR прекратилось (донгл отключён?)") from None
                yield None
                continue
            if isinstance(item, Exception):
                raise item
            _, raw = item
            z = cu8_to_complex(raw)
            frac = self._clip.feed(z)
            if frac is not None:
                self._handle_clip(frac)
            yield z

    def close(self):
        self.stop_evt.set()
        try:
            self.sdr.cancel_read_async()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.thread.join(timeout=3)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sdr.close()
        finally:
            if self.rec:
                self.rec.close()

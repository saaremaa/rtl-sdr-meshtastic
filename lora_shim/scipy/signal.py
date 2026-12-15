"""Подмножество scipy.signal на numpy (firwin + oaconvolve)."""
from __future__ import annotations

import numpy as np


def firwin(numtaps, cutoff, fs=2.0, window="hamming", pass_zero=True, scale=True):
    """КИХ-фильтр методом взвешенного sinc (аналог scipy.signal.firwin).

    Поддерживается только то, что нужно декодеру: одиночная частота среза,
    окно hamming (или None), ФНЧ/ФВЧ, нормировка усиления на DC.
    """
    numtaps = int(numtaps)
    fc = float(cutoff) / (float(fs) / 2.0)   # нормированная, 0..1
    if not (0.0 < fc < 1.0):
        raise ValueError("cutoff должен быть между 0 и fs/2")

    n = np.arange(numtaps) - (numtaps - 1) / 2.0
    h = np.sinc(fc * n) * fc

    if window is None:
        w = np.ones(numtaps)
    elif isinstance(window, str) and window == "hamming":
        w = np.hamming(numtaps)
    elif callable(window):
        w = window(numtaps)
    else:
        raise NotImplementedError(f"окно {window!r} не поддержано")

    h = h * w
    if not pass_zero:
        h = -h
        h[(numtaps - 1) // 2] += 1.0
    if scale:
        h = h / h.sum()
    return h


def oaconvolve(a, v, mode="full"):
    """Свёртка через overlap-add на FFT (аналог scipy.signal.oaconvolve)."""
    a = np.asarray(a)
    v = np.asarray(v)
    if a.size == 0 or v.size == 0:
        raise ValueError("пустой вход")
    if a.size < v.size:
        a, v = v, a

    nv = v.size
    if nv == 1:
        full = a * v[0]
    else:
        nfft = 1 << (2 * nv - 1).bit_length()   # >= 2*nv, степень двойки
        step = nfft - nv + 1
        fv = np.fft.fft(v, nfft)
        full = np.zeros(a.size + nv - 1, dtype=np.complex128)
        for start in range(0, a.size, step):
            chunk = a[start:start + step]
            conv = np.fft.ifft(np.fft.fft(chunk, nfft) * fv)
            end = min(start + nfft, full.size)
            full[start:end] += conv[:end - start]

    if mode == "full":
        return full
    if mode == "same":
        start = (v.size - 1) // 2
        return full[start:start + a.size]
    if mode == "valid":
        start = v.size - 1
        return full[start:start + a.size - v.size + 1]
    raise ValueError(f"неизвестный mode {mode!r}")

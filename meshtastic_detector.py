#!/usr/bin/env python3
"""
Простой детектор активности Meshtastic (RU / LONG_FAST)
Частота: 869.075 МГц, полоса ~250 кГц

- сидит на частоте
- измеряет мощность в полосе
- детектирует всплески (bursty LoRa)
- логирует время + уровень
- пишет каждое событие в bursts.csv
- при сильном сигнале сохраняет короткий IQ-файл

Полноценный разбор NodeID/позывных требует LoRa-демодулятора
(rxx_lora, gr-lora_sdr и т.п.). Этот скрипт - первый этап.
"""

import os
import sys
import time
import csv
import argparse
import subprocess
from datetime import datetime

# --- DLL рядом со скриптом (как в твоём airband) ---
_here = os.path.dirname(os.path.abspath(__file__))
if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
    os.add_dll_directory(_here)
os.environ["PATH"] = _here + os.pathsep + os.environ.get("PATH", "")

import numpy as np

try:
    from rtlsdr import RtlSdr
    _HAVE_PYRTL = True
except Exception:
    RtlSdr = None
    _HAVE_PYRTL = False

# ===================== НАСТРОЙКИ =====================
FREQ_HZ          = 869.075e6      # центр (слот 2, RU LONG_FAST)
SAMPLE_RATE      = 1.024e6        # 1.024 МГц хватает с запасом на 250 кГц
GAIN             = 0.1            # ручной минимум 0 dB (0 в rtl_sdr = авто); LNA +32 дБ
PPM              = 45             # кварц донгла (rtl_test -p): +45 ppm

# Детектор
NFFT             = 2048
NAVG             = 8              # усреднение по нескольким FFT
DET_BW_HZ        = 280e3          # чуть шире 250 кГц (с запасом)
THRESH_DB        = 8.0            # порог над медианой шума (дБ)
HYST_DB          = 3.0            # гистерезис (чтобы не дребезжало)
MIN_BURST_S      = 0.08           # минимальная длительность всплеска
COOLDOWN_S       = 1.5            # пауза после сохранения IQ
MAX_BURST_S      = 10.0           # дольше - это не LoRa, а выросший шум

# Сохранение IQ
SAVE_IQ          = True
IQ_DIR           = "iq_bursts"
IQ_PRE_S         = 0.15           # сколько секунд ДО порога
IQ_POST_S        = 0.8            # сколько секунд ПОСЛЕ (LoRa пакеты короткие)
IQ_MAX_S         = 2.5            # жёсткий лимит длины записи

# Лог
LOG_EVERY_S      = 5.0            # строка "тишины" не чаще раза в N сек
CSV_PATH         = "bursts.csv"   # сюда пишем все пойманные передачи
# =====================================================


class RtlSdrPipe:
    """Источник IQ через утилиту rtl_sdr (не требует pyrtlsdr).
    rtl_sdr отдаёт поток unsigned 8-bit I/Q, мы превращаем его в complex64."""

    def __init__(self, freq, rate, gain, ppm):
        args = ["rtl_sdr", "-f", str(int(freq)), "-s", str(int(rate))]
        if ppm:
            args += ["-p", str(int(ppm))]
        if isinstance(gain, str) and gain.lower() == "auto":
            args += ["-g", "auto"]
        else:
            g = max(float(gain), 0.0)
            # rtl_sdr считает -g 0 автоусилением; 0.1 дБ подбирается к ручному минимуму 0 dB
            args += ["-g", f"{(0.1 if g == 0 else g):.1f}"]
        args.append("-")                       # писать IQ в stdout
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE)
        self.desc = "rtl_sdr pipe"

    def read_samples(self, n):
        need = n * 2                          # 2 байта на комплексный сэмпл
        buf = self.proc.stdout.read(need)
        if not buf or len(buf) < need:
            raise EOFError("rtl_sdr завершился - нет данных")
        u = np.frombuffer(buf, dtype=np.uint8).astype(np.float32)
        u = (u - 127.4) / 128.0               # как в pyrtlsdr
        return (u[0::2] + 1j * u[1::2]).astype(np.complex64)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def open_sdr():
    if _HAVE_PYRTL:
        try:
            sdr = RtlSdr()
            sdr.sample_rate = SAMPLE_RATE
            sdr.center_freq = FREQ_HZ
            if PPM:
                sdr.freq_correction = PPM
            if isinstance(GAIN, str) and GAIN.lower() == "auto":
                sdr.gain = "auto"
            else:
                sdr.gain = 0.0 if float(GAIN) <= 0.1 else float(GAIN)
            sdr.desc = "pyrtlsdr"
            return sdr
        except Exception as e:
            print(f"  ! pyrtlsdr не завёлся ({e.__class__.__name__}: {e}), "
                  f"переключаюсь на rtl_sdr")
    return RtlSdrPipe(FREQ_HZ, SAMPLE_RATE, GAIN, PPM)


def db(x):
    return 10.0 * np.log10(x + 1e-20)


def open_csv(path):
    """Открывает CSV на дозапись, при необходимости пишет заголовок."""
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    f = open(path, "a", newline="", encoding="utf-8")
    w = csv.writer(f)
    if new:
        w.writerow(["time_start_local", "time_end_local", "dur_ms",
                    "peak_snr_db", "noise_db", "iq_file"])
        f.flush()
    return f, w


def main():
    global GAIN, THRESH_DB, SAVE_IQ, PPM, CSV_PATH

    parser = argparse.ArgumentParser(description="Meshtastic activity detector (869.075 MHz)")
    parser.add_argument("--gain", type=float, default=GAIN,
                        help="gain dB (0.1 = ручной минимум 0 dB) or -1 for auto")
    parser.add_argument("--thresh", type=float, default=THRESH_DB, help="threshold above noise floor, dB")
    parser.add_argument("--no-iq", action="store_true", help="не сохранять IQ")
    parser.add_argument("--ppm", type=int, default=PPM)
    parser.add_argument("--csv", default=CSV_PATH, help="CSV-файл для событий")
    args = parser.parse_args()

    GAIN = "auto" if args.gain < 0 else max(float(args.gain), 0.1)
    THRESH_DB = args.thresh
    SAVE_IQ = not args.no_iq
    PPM = args.ppm
    CSV_PATH = args.csv

    if SAVE_IQ:
        os.makedirs(IQ_DIR, exist_ok=True)

    print("Meshtastic detector")
    print(f"  freq     = {FREQ_HZ/1e6:.3f} MHz")
    print(f"  rate     = {SAMPLE_RATE/1e6:.3f} Msps")
    print(f"  gain     = {GAIN}")
    print(f"  thresh   = {THRESH_DB} dB over noise")
    print(f"  save IQ  = {SAVE_IQ}")
    print(f"  csv      = {CSV_PATH}")
    print("-" * 50)

    sdr = open_sdr()
    print(f"  source   = {sdr.desc}")

    # индексы бинов, попадающих в полосу DET_BW_HZ
    df = SAMPLE_RATE / NFFT
    half = int(DET_BW_HZ / 2 / df)
    # без fftshift: 0 = DC
    bins = np.arange(-half, half + 1) % NFFT

    win = np.hanning(NFFT).astype(np.float32)
    block_len = NFFT * NAVG

    # кольцевой буфер для IQ (чтобы сохранить "до" события)
    pre_samples = int(IQ_PRE_S * SAMPLE_RATE)
    ring = np.zeros(pre_samples + int(IQ_MAX_S * SAMPLE_RATE) + block_len,
                    dtype=np.complex64)
    ring_pos = 0
    ring_filled = 0

    in_burst = False
    burst_start = 0.0
    burst_peak = -999.0
    last_log = 0.0
    last_save = 0.0
    noise_ref = None          # оценка шума (медленная)

    csv_f, csv_w = open_csv(CSV_PATH)

    try:
        while True:
            iq = sdr.read_samples(block_len).astype(np.complex64)

            # --- FFT усреднённый ---
            x = iq.reshape(NAVG, NFFT) * win
            S = np.fft.fft(x, axis=1)
            psd = (S.real**2 + S.imag**2).mean(axis=0)
            power_db = db(psd[bins].sum())          # суммарная мощность в полосе

            # медленная оценка шума (только когда тихо)
            if noise_ref is None:
                noise_ref = power_db
            else:
                if not in_burst:
                    # очень медленный трекинг шума
                    noise_ref = 0.995 * noise_ref + 0.005 * power_db

            snr = power_db - noise_ref
            now = time.time()

            # --- кольцевой буфер ---
            n = len(iq)
            if ring_pos + n <= len(ring):
                ring[ring_pos:ring_pos + n] = iq
            else:
                part = len(ring) - ring_pos
                ring[ring_pos:] = iq[:part]
                ring[:n - part] = iq[part:]
            ring_pos = (ring_pos + n) % len(ring)
            ring_filled = min(ring_filled + n, len(ring))

            # --- логика детекции ---
            thresh_on  = THRESH_DB
            thresh_off = THRESH_DB - HYST_DB

            if not in_burst:
                if snr >= thresh_on:
                    in_burst = True
                    burst_start = now
                    burst_peak = snr
                    print(f"{datetime.now():%H:%M:%S.%f}"[:-3],
                          f"BURST  {snr:+5.1f} dB  (noise {noise_ref:.1f})")
            else:
                burst_peak = max(burst_peak, snr)
                if now - burst_start > MAX_BURST_S:
                    # шум вырос ступенькой: без пересчёта опоры "всплеск" не кончится никогда
                    print(f"  уровень держится > {MAX_BURST_S:g} с - принимаю его за новый шум")
                    noise_ref = power_db
                    in_burst = False
                    burst_peak = -999.0
                elif snr < thresh_off:
                    dur = now - burst_start
                    if dur >= MIN_BURST_S:
                        t_start_local = datetime.fromtimestamp(burst_start)
                        t_end_local = datetime.fromtimestamp(now)
                        print(f"{datetime.now():%H:%M:%S.%f}"[:-3],
                              f"END    {burst_peak:+5.1f} dB peak, "
                              f"{dur*1000:.0f} ms")

                        # сохраняем IQ
                        iq_file = ""
                        if SAVE_IQ and (now - last_save) > COOLDOWN_S:
                            iq_file = save_iq(ring, ring_pos, ring_filled,
                                              burst_start, now, burst_peak) or ""
                            last_save = now

                        # пишем событие в CSV
                        csv_w.writerow([
                            t_start_local.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                            t_end_local.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                            f"{dur*1000:.0f}",
                            f"{burst_peak:.1f}",
                            f"{noise_ref:.1f}",
                            iq_file,
                        ])
                        csv_f.flush()
                    in_burst = False
                    burst_peak = -999.0

            # периодический лог тишины
            if not in_burst and (now - last_log) >= LOG_EVERY_S:
                print(f"{datetime.now():%H:%M:%S}  idle   "
                      f"snr={snr:+5.1f}  noise={noise_ref:.1f}")
                last_log = now

    except KeyboardInterrupt:
        print("\nstopped")
    except EOFError as e:
        print(f"\n{e}")
    finally:
        sdr.close()
        csv_f.close()


def save_iq(ring, ring_pos, ring_filled, t_start, t_end, peak_db):
    """Вырезает из кольцевого буфера кусок вокруг события и пишет .c64"""
    total_s = (t_end - t_start) + IQ_PRE_S + 0.1
    total_s = min(total_s, IQ_MAX_S)
    n_samp = int(total_s * SAMPLE_RATE)
    n_samp = min(n_samp, ring_filled)

    # конец буфера = текущая позиция
    end = ring_pos
    start = (end - n_samp) % len(ring)

    if start < end:
        data = ring[start:end].copy()
    else:
        data = np.concatenate((ring[start:], ring[:end]))

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = os.path.join(IQ_DIR, f"{ts}_{peak_db:+.0f}dB.c64")
    data.tofile(name)
    print(f"  -> saved {name}  ({len(data)/SAMPLE_RATE:.2f}s, {len(data)} samples)")
    return name


if __name__ == "__main__":
    main()

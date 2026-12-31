# SPDX-License-Identifier: GPL-3.0-or-later
"""
Режим диагностики: записывает несколько секунд в широкой полосе (2 MS/s, ±1 МГц вокруг канала),
ищет всплески RF в спектре, измеряет частоту/ширину/силу каждого, проверяет перегрузку
и одновременно гоняет декодер. Сохраняет запись для последующего разбора.
"""
from __future__ import annotations

import numpy as np

from lora_phy import LoRaReceiver, oversampling
from sources import FileSource, FrontEnd, RtlSource

NFFT = 4096


class BurstFinder:
    def __init__(self, fs: float, center_hz: float, frame_s: float = 0.05):
        self.fs, self.center = fs, center_hz
        self.frame = int(fs * frame_s)
        self.win = np.hanning(NFFT).astype(np.float32)
        self.frames: list[np.ndarray] = []
        self.pending = np.zeros(0, np.complex64)
        self.freqs = np.fft.fftshift(np.fft.fftfreq(NFFT, 1 / fs))

    def feed(self, x: np.ndarray):
        x = np.concatenate([self.pending, x])
        n = len(x) // self.frame
        for i in range(n):
            seg = x[i * self.frame:(i + 1) * self.frame]
            k = len(seg) // NFFT
            blk = seg[:k * NFFT].reshape(k, NFFT) * self.win
            p = np.mean(np.abs(np.fft.fft(blk, axis=1)) ** 2, axis=0)
            self.frames.append(10 * np.log10(np.fft.fftshift(p) + 1e-12))
        self.pending = x[n * self.frame:]

    def analyse(self, min_excess_db: float = 4.0):
        if not self.frames:
            return [], None, None
        S = np.array(self.frames)                     # время × частота (дБ)
        floor = np.median(S, axis=0)                  # уровень шума по бинам
        # сглаживание по частоте (~60 кГц), чтобы измерять энергию сигналов 125-500 кГц
        k = max(1, int(60e3 / (self.fs / NFFT)))
        ker = np.ones(k) / k
        lin = 10 ** ((S - floor) / 10)
        sm = np.array([np.convolve(r, ker, mode="same") for r in lin])
        exc = 10 * np.log10(sm + 1e-12)
        edge = int(NFFT * 0.05)
        exc[:, :edge] = 0
        exc[:, -edge:] = 0
        dc = NFFT // 2
        exc[:, dc - 3:dc + 4] = 0                     # игнорируем пик на нуле
        active = exc.max(axis=1) > min_excess_db
        bursts, i = [], 0
        dt = self.frame / self.fs
        while i < len(active):
            if not active[i]:
                i += 1
                continue
            j = i
            while j < len(active) and active[j]:
                j += 1
            # объединяет всплески с разрывом менее 100 мс
            while j < len(active):
                nxt = j
                while nxt < len(active) and not active[nxt] and (nxt - j) * dt < 0.1:
                    nxt += 1
                if nxt < len(active) and active[nxt] and (nxt - j) * dt < 0.1:
                    j = nxt
                    while j < len(active) and active[j]:
                        j += 1
                else:
                    break
            seg = exc[i:j].mean(axis=0)
            pk = int(np.argmax(seg))
            thr = max(seg[pk] - 6.0, 2.0)
            lo = hi = pk                      # непрерывная ширина выше порога вокруг пика
            while lo > 0 and seg[lo - 1] > thr:
                lo -= 1
            while hi < len(seg) - 1 and seg[hi + 1] > thr:
                hi += 1
            w = 10 ** (seg[lo:hi + 1] / 10)
            fc = float(np.sum(self.freqs[lo:hi + 1] * w) / np.sum(w))
            bursts.append(dict(t=i * dt, dur=(j - i) * dt, f_hz=self.center + fc,
                               bw_hz=(hi - lo + 1) * self.fs / NFFT, excess_db=float(seg[pk])))
            i = j
        return bursts, floor, S


def run_diag(a, freq_hz: float, sf: int, bw: float, ldro: bool, say):
    rate = 2_000_000
    offset = 500e3
    say(f"\n=== ДИАГНОСТИКА ({a.diag_segundos:g} с) ===", "bold cyan")
    clip_count = total = 0
    if a.arquivo:
        rate = a.taxa
        offset = a.deslocamento if a.deslocamento is not None else rate / 4
        src = FileSource(a.arquivo, a.formato)
        center = freq_hz - offset
        say(f"Файл {a.arquivo}, {rate / 1e6:g} MS/s", "cyan")
    else:
        center = freq_hz - offset
        rec = a.gravar or "diagnostico.cu8"
        src = RtlSource(center, rate, a.ganho, a.ppm, a.dispositivo, a.bias_tee, a.serial_sdr, rec)
        info = src.info()
        tuners = {1: "E4000", 2: "FC0012", 3: "FC0013", 4: "FC2580", 5: "R820T/R820T2", 6: "R828D"}
        say(f"Тюнер: {tuners.get(src.tuner, src.tuner)} · DLL: {src.dll_dir or 'встроена в pyrtlsdr'}", "cyan")
        say(f"Запрошено усиление {a.ganho} → донгл сообщает {info['ganho']} dB · допустимые значения: "
            f"{', '.join(f'{g:g}' for g in info['ganhos_validos']) or 'нет данных'}", "cyan")
        say(f"Центр {center / 1e6:.6f} MHz, наблюдаю {(center - rate / 2) / 1e6:.3f}–{(center + rate / 2) / 1e6:.3f} MHz", "cyan")
        say(f"Запись в {rec}", "cyan")
        for w in src.warnings:
            say(f"[внимание] {w}", "bold yellow")
        for w in getattr(src, "notes", []):
            say(f"[прим.] {w}", "cyan")
        say("\n>>> СЕЙЧАС отправьте 2–3 сообщения с вашего модуля (приложение на телефоне) во время записи <<<\n", "bold yellow")

    decim = int(round(rate / bw))
    if decim < 1 or abs(rate / bw - decim) > 1e-6:
        src.close()
        say(f"Частота {rate:.0f} должна быть целым кратным полосы {bw:.0f}", "bold red")
        return
    os_ = oversampling(decim)
    fe = FrontEnd(rate, decim // os_, offset, bw)
    rx = LoRaReceiver(sf, bw, ldro, os=os_, carrier_hz=freq_hz)
    bf = BurstFinder(rate, center)
    frames = []
    need = int(a.diag_segundos * rate)
    got = 0
    last = -1
    try:
        for chunk in src.chunks():
            if chunk is None:
                continue
            got += len(chunk)
            bf.feed(chunk)
            mag = np.maximum(np.abs(chunk.real), np.abs(chunk.imag))
            clip_count += int(np.sum(mag > 0.98))
            total += len(chunk)
            frames += rx.feed(fe.process(chunk))
            sec = int(got / rate)
            if sec != last and not a.arquivo:
                last = sec
                print(f"\r  запись... {sec:3d}/{a.diag_segundos:g} с   кадров LoRa: {len(frames)}", end="", flush=True)
            if not a.arquivo and got >= need:
                break
    except KeyboardInterrupt:
        pass
    finally:
        frames += rx.flush()
        src.close()
    print()

    bursts, floor, _ = bf.analyse()
    clip = clip_count / max(total, 1) * 100
    say(f"\nНасыщение АЦП: {clip:.3f}% отсчётов"
        + ("  ← ВЫСОКО: проверьте GAIN=0.1 (0 в rtl_sdr = авто) и аттенюатор при LNA +32 дБ"
           if clip > 0.5 else "  (ok)"),
        "bold red" if clip > 0.5 else "green")
    if floor is not None:
        say(f"Шумовой порог: {np.median(floor):.1f} dB (относительно) · разброс в полосе {np.ptp(np.percentile(floor, [5, 95])):.1f} dB")

    say(f"\nНайдено всплесков RF: {len(bursts)}", "bold")
    near = []
    for b in bursts:
        df = b["f_hz"] - freq_hz
        tag = ""
        if abs(df) < bw and b["bw_hz"] > bw * 0.4:
            tag = "  ← вероятно Meshtastic в канале"
            near.append(b)
        say(f"  t={b['t']:6.2f}s  длит. {b['dur'] * 1000:5.0f} ms  {b['f_hz'] / 1e6:.4f} MHz ({df / 1e3:+7.1f} kHz)  "
            f"ширина ~{b['bw_hz'] / 1e3:4.0f} kHz  +{b['excess_db']:4.1f} dB{tag}")
    say(f"\nДекодировано кадров LoRa: {len(frames)} (CRC ok {sum(1 for f in frames if f.payload and f.payload.crc_ok)})", "bold")
    for f in frames:
        ok = f.payload and f.payload.crc_ok
        say(f"  {f.header.length} bytes, CRC {'OK' if ok else 'плохой'}, отклонение {f.cfo_hz:+.0f} Hz, SNR {f.snr_db:.1f} dB"
            + f", дрейф {f.drift_bins * bw / (1 << sf):+.1f} Гц/символ"
            + (f", исправлено бит: {f.payload.corrected_bits}" if f.payload else ""),
            "green" if ok else "yellow")

    say("\nЗаключение:", "bold")
    if frames and any(f.payload and f.payload.crc_ok for f in frames):
        cfo = np.median([f.cfo_hz for f in frames])
        ppm = cfo / freq_hz * 1e6
        say(f"  SDR принимает и декодирует. Среднее отклонение {cfo:+.0f} Hz ({ppm:+.1f} ppm).", "green")
        if abs(ppm) > 20:
            # отклонение измерено уже с учётом текущей --ppm, поэтому поправка добавляется к ней
            say(f"  Совет: запустите с --ppm {int(round(a.ppm - ppm))} для центрирования.", "green")
    elif near:
        say("  В канале есть всплески, но ничего не декодировалось. Если было насыщение,", "yellow")
        say("  проверьте GAIN=0.1 (ручной минимум 0 dB; 0 = авто) и при LNA +32 дБ", "yellow")
        say("  поставьте аттенюатор. Без LNA можно попробовать 10–20 dB. Проверьте, что модуль", "yellow")
        say("  использует LongFast. Пришлите файл diagnostico.cu8, я его разберу.", "yellow")
    elif bursts:
        b = max(bursts, key=lambda x: x["excess_db"])
        say(f"  Всплески есть, но вне канала (сильнее всего на {b['f_hz'] / 1e6:.4f} MHz).", "yellow")
        say("  Если они совпали с отправленными сообщениями, донгл настраивается с", "yellow")
        say("  ошибкой: вероятно, кварц не тот, что ожидает DLL. Пришлите вывод на", "yellow")
        say("  экран и файл diagnostico.cu8.", "yellow")
    else:
        say("  Всплесков не видно. Возможные причины: антенна (штатная - телевизионная,", "red")
        say("  ~500 MHz), усиление не применилось, модуль передаёт на другой частоте или", "red")
        say("  в другом регионе, либо донгл настраивается на другое место (кварц R828D).", "red")
        say("  Проверьте с модулем вплотную к SDR и пришлите вывод на экран.", "red")

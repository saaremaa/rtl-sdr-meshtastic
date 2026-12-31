#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Калибровка частоты RTL-SDR по известным FM-станциям.

Читает CSV от rtl_power (диапазон 87-108 МГц). Для каждой станции из списка
берёт окно +-140 кГц вокруг номинала, вычитает шум и считает центроид
мощности (среднюю частоту спектра). У ЧМ средняя мгновенная частота равна
несущей, если модулирующий сигнал (MPX) имеет нулевой DC, поэтому центроид
не смещают ни пилот 19 кГц, ни RDS 57 кГц, ни асимметрия программы.
Края канала (пик минус 10 дБ) дают ширину и проверку: если середина краёв
сильно расходится с центроидом, канал загрязнён соседом или помехой.
Раньше брали пик спектра - он гуляет по каналу от программы к программе.
Оценка по центроиду на синтетическом ЧМ (MPX + пилот + RDS, шум как у
rtl_power с -i 2 и усреднением свипов) даёт ошибку порядка сотни Гц.

Ошибка e = измерено - номинал. Модели:
  * через ноль: e = k*f (ошибка кварца; ppm одинаков на всех частотах);
  * свободная прямая: e = a + k*(f - fсредн), a - постоянный сдвиг.
Через ноль - физически правильная для кварца; свободная прямая проверяет,
нет ли постоянного сдвига (тюнер/метод). Прогноз ошибки на 869.075 МГц
делается по модели через ноль.

Рекомендация: мост stations_csv.py получает --ppm отдельно от rtl_sdr -p
(переменная CSV_PPM в start_decoder.sh / start_bridge.sh). Чтобы убрать
остаточную ошибку на 869.075 МГц, нужно CSV_PPM = PPM + c, где
c = ошибка(869.075) / 869.075 МГц в ppm.

Только стандартная библиотека. Запуск:
  python3 calibrate_fm.py --csv fm_scan.csv
  python3 calibrate_fm.py --csv fm_scan.csv --target 869.075 --rtl-ppm 45
"""
import argparse
import json
import math
import statistics
import sys

# Реальные станции региона (МГц, имя). Можно заменить своим списком:
# --stations-file файл, по одной частоте в строке, после частоты можно имя.
STATIONS = [
    (87.7, "Радио Sputnik"),
    (88.8, "Радио Орфей"),
    (89.6, "Радио Родных Дорог"),
    (91.7, "Новое Радио"),
    (92.8, "DFM"),
    (93.6, "Радио 7"),
    (94.0, "Comedy Radio"),
    (95.1, "Вести ФМ"),
    (95.5, "Ретро FM"),
    (96.3, "Русское Радио"),
    (97.7, "Серебряный Дождь"),
    (98.1, "ПИ FM"),
    (98.5, "Радио ЭНЕРДЖИ"),
    (98.9, "Радио Гордость"),
    (99.5, "Радио ЗВЕЗДА"),
    (100.1, "Авторадио"),
    (100.5, "Радио Русский Край"),
    (100.9, "Радио Монте-Карло"),
    (101.3, "НАШЕ Радио"),
    (101.8, "Business FM"),
    (102.5, "Радио Маяк"),
    (102.9, "Love Radio"),
    (103.4, "STUDIO 21"),
    (103.9, "Радио России"),
    (104.5, "Европа Плюс"),
    (105.2, "Радио Балтик Плюс"),
    (105.9, "Дорожное радио"),
    (106.4, "Радио MAXIMUM"),
    (107.2, "Радио Комсомольская Правда"),
]


def percentile(values, q):
    """Линейно интерполированный процентиль (q от 0 до 1)."""
    if not values:
        return 0.0
    v = sorted(values)
    pos = (len(v) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(v) - 1)
    frac = pos - lo
    return v[lo] * (1.0 - frac) + v[hi] * frac


def read_power(path):
    """CSV rtl_power -> (бины [(Гц, дБ)], число строк).

    Строки разных свипов усредняются по линейной мощности (не по дБ).
    Привязка к сетке 1 кГц убирает дребезг центров чанков.
    """
    acc = {}
    rows = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split(",")
            if len(parts) < 7:
                continue
            try:
                lo = float(parts[2])
                step = float(parts[4])
            except ValueError:
                continue
            if step <= 0:
                continue
            rows += 1
            for i, raw in enumerate(parts[6:]):
                try:
                    db = float(raw)
                except ValueError:
                    continue
                fq = lo + step * (i + 0.5)
                key = int(round(fq / 1000.0))
                lin = 10.0 ** (db / 10.0)
                cur = acc.get(key)
                if cur is None:
                    acc[key] = [lin, 1]
                else:
                    cur[0] += lin
                    cur[1] += 1
    bins = [(key * 1000.0, 10.0 * math.log10(s / n))
            for key, (s, n) in acc.items() if s > 0 and n > 0]
    bins.sort()
    return bins, rows


def noise_floor(bins):
    """Уровень шума: 20-й процентиль по всему скану."""
    return percentile([p for _, p in bins], 0.2)


def measure(bins, f0, noise_db, halfwin=140e3, min_snr=8.0,
            edge_drop=10.0, min_width=60e3, max_width=300e3):
    """Центр FM-канала станции f0 по краям на уровне пик - edge_drop дБ."""
    win = [(f, p) for f, p in bins if abs(f - f0) <= halfwin]
    if len(win) < 12:
        return None
    lin = [10.0 ** (p / 10.0) for _, p in win]
    # сглаживание по 3 бинам, чтобы край не прыгал на шуме
    sm = []
    for i in range(len(lin)):
        part = lin[max(0, i - 1):i + 2]
        sm.append(sum(part) / len(part))
    db = [10.0 * math.log10(x) if x > 0 else -200.0 for x in sm]
    ipk = max(range(len(db)), key=lambda i: db[i])
    peak = db[ipk]
    snr = peak - noise_db
    if snr < min_snr:
        return None
    thr = peak - edge_drop
    il = ipk
    while il > 0 and db[il - 1] >= thr:
        il -= 1
    ir = ipk
    while ir < len(db) - 1 and db[ir + 1] >= thr:
        ir += 1
    if il == 0 or ir == len(db) - 1:
        return None  # канал не влез в окно

    def cross(i_out, i_in):
        fa, pa = win[i_out][0], db[i_out]
        fb, pb = win[i_in][0], db[i_in]
        if pb == pa:
            return fb
        t = (thr - pa) / (pb - pa)
        return fa + t * (fb - fa)

    fl = cross(il - 1, il)
    fr = cross(ir + 1, ir)
    width = fr - fl
    if width < min_width or width > max_width:
        return None
    edge = 0.5 * (fl + fr)
    floor_lin = 10.0 ** (noise_db / 10.0)
    w = [max(0.0, x - floor_lin) for x in lin]
    sw = sum(w)
    cent = sum(f * wi for (f, _), wi in zip(win, w)) / sw if sw > 0 else edge
    return {
        "center": cent,
        "edge": edge,
        "centroid": cent,
        "width": width,
        "peak": peak,
        "snr": snr,
        "asym": abs(edge - cent),
    }


def theil_sen(points):
    """Устойчивая прямая e = a + k*(f - fсредн): медиана парных наклонов."""
    if len(points) < 2:
        return None
    slopes = []
    for i in range(len(points)):
        f1, e1 = points[i]
        for j in range(i + 1, len(points)):
            f2, e2 = points[j]
            if abs(f2 - f1) > 1.0:
                slopes.append((e2 - e1) / (f2 - f1))
    if not slopes:
        return None
    k = statistics.median(slopes)
    a = statistics.median(e - k * f for f, e in points)
    return a, k


def fit_line(points):
    """МНК прямая e = a + k*(f - fсредн) со стандартными ошибками."""
    n = len(points)
    if n < 2:
        return None
    fbar = sum(f for f, _ in points) / n
    x = [f - fbar for f, _ in points]
    e = [v for _, v in points]
    sxx = sum(v * v for v in x)
    if sxx <= 0:
        return None
    k = sum(xi * ei for xi, ei in zip(x, e)) / sxx
    a = sum(e) / n
    rss = sum((ei - (a + k * xi)) ** 2 for xi, ei in zip(x, e))
    if n > 2:
        s2 = rss / (n - 2)
    else:
        s2 = 0.0
    sk = math.sqrt(s2 / sxx) if s2 > 0 else 0.0
    sa = math.sqrt(s2 / n) if s2 > 0 else 0.0
    return {"a": a, "k": k, "fbar": fbar, "sa": sa, "sk": sk, "n": n,
            "rss": rss}


def fit_origin(points):
    """МНК через ноль e = k*f (ошибка кварца) со стандартной ошибкой."""
    n = len(points)
    if n < 1:
        return None
    sff = sum(f * f for f, _ in points)
    if sff <= 0:
        return None
    k = sum(f * e for f, e in points) / sff
    rss = sum((e - k * f) ** 2 for f, e in points)
    s2 = rss / (n - 1) if n > 1 else 0.0
    sk = math.sqrt(s2 / sff) if s2 > 0 else 0.0
    return {"k": k, "sk": sk, "n": n, "rss": rss}


def robust_inliers(points):
    """Прямая Тейла-Сена + отбрасывание выбросов по MAD."""
    ts = theil_sen(points)
    if ts is None:
        return points, []
    a, k = ts
    res = [e - (a + k * f) for f, e in points]
    med = statistics.median(res)
    mad = statistics.median(abs(r - med) for r in res)
    sigma = 1.4826 * mad
    limit = max(3.0 * sigma, 1500.0)
    inl, out = [], []
    for pt, r in zip(points, res):
        if abs(r - med) <= limit:
            inl.append(pt)
        else:
            out.append(pt)
    if len(inl) < 2:
        return points, []
    return inl, out


def load_stations(path):
    if not path:
        return list(STATIONS)
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split(None, 1)
            try:
                mhz = float(parts[0].replace(",", "."))
            except ValueError:
                continue
            name = parts[1] if len(parts) > 1 else ""
            out.append((mhz, name))
    return out


def fmt_mhz(v):
    return ("%.4f" % v).replace(".", ",")


def main():
    ap = argparse.ArgumentParser(
        description="Калибровка RTL-SDR по известным FM-станциям")
    ap.add_argument("--csv", default="fm_scan.csv",
                    help="CSV от rtl_power (по умолчанию fm_scan.csv)")
    ap.add_argument("--stations-file", default="",
                    help="свой список станций: частота в МГц и имя в строке")
    ap.add_argument("--target", type=float, default=869.075,
                    help="целевая частота, МГц (по умолчанию 869.075)")
    ap.add_argument("--rtl-ppm", type=float, default=45.0,
                    help="текущее значение PPM в rtl_sdr -p (по умолчанию 45)")
    ap.add_argument("--json", action="store_true",
                    help="дополнительно вывести итог в JSON")
    args = ap.parse_args()

    try:
        bins, rows = read_power(args.csv)
    except OSError as e:
        print("не открыть %s: %s" % (args.csv, e))
        return 1
    if not bins:
        print("в скане нет данных - антенна/усиление?")
        return 1

    stations = load_stations(args.stations_file)
    noise_db = noise_floor(bins)
    target_hz = args.target * 1e6

    print("Файл: %s (строк %d, бинов %d, шум %.1f дБ)"
          % (args.csv, rows, len(bins), noise_db))
    print("Станций в списке: %d, цель: %s МГц, текущий PPM: %g"
          % (len(stations), ("%g" % args.target).replace(".", ","),
             args.rtl_ppm))
    print()

    measured = []
    skipped = []
    print("%-9s %-11s %11s %9s %6s %9s"
          % ("МГц", "измерено", "ошибка", "ширина", "SNR", "край-центр"))
    for mhz, name in sorted(stations):
        f0 = mhz * 1e6
        m = measure(bins, f0, noise_db)
        if m is None:
            skipped.append((mhz, name))
            continue
        err = m["center"] - f0
        if m["asym"] > 12e3:
            skipped.append((mhz, name + " (несимметричный спектр)"))
            continue
        measured.append((f0, err, mhz, name))
        label = ("%g" % mhz).replace(".", ",")
        print("%-9s %-11s %+11.0f %9.1f %6.1f %9.1f"
              % (label, fmt_mhz(m["center"] / 1e6), err,
                 m["width"] / 1e3, m["snr"], m["asym"] / 1e3))
        if name:
            print("          %s" % name)
    if not measured:
        print("ни одна станция из списка не найдена - слабый приём FM")
        print("попробуй: SECS=25 GAIN=0.1 ./check_calibration.sh (ручной минимум 0 dB, не авто)")
        return 1
    if skipped:
        names = ", ".join(("%g" % mhz).replace(".", ",") for mhz, _ in skipped)
        print()
        print("не измерены (слабо/не влезли/несимметричны): %s" % names)

    points = [(f, e) for f, e, _, _ in measured]
    inl, out = robust_inliers(points)
    print()
    print("Измерено: %d, в подгонке: %d, выброшено: %d"
          % (len(points), len(inl), len(out)))
    if out:
        for f, e in out:
            print("  выброс: %s МГц, ошибка %+.0f Гц"
                  % (fmt_mhz(f / 1e6), e))

    line = fit_line(inl)
    origin = fit_origin(inl)
    if line is None or origin is None or len(inl) < 2:
        errs = [e for _, e in inl]
        med = statistics.median(errs)
        print()
        print("точек мало для прямой; медианная ошибка %+.0f Гц" % med)
        return 0

    ppm_free = line["k"] * 1e6
    ppm_free_se = line["sk"] * 1e6
    ppm0 = origin["k"] * 1e6
    ppm0_se = origin["sk"] * 1e6
    a_hz = line["a"]
    sa_hz = line["sa"]
    e_target = origin["k"] * target_hz
    se_target = origin["sk"] * target_hz
    c_target = e_target / target_hz * 1e6
    recommended = args.rtl_ppm + c_target

    # остатки моделей
    r_origin = [e - origin["k"] * f for f, e in inl]
    mad_origin = statistics.median(abs(r) for r in r_origin)
    r_line = [e - (line["a"] + line["k"] * (f - line["fbar"]))
              for f, e in inl]
    mad_line = statistics.median(abs(r) for r in r_line)

    print()
    print("Свободная прямая e = a + k*(f - fсредн) (проверка модели):")
    print("  наклон:        %+.1f ppm +- %.1f ppm (1 сигма)"
          % (ppm_free, ppm_free_se))
    print("  ошибка на %.1f МГц: %+.0f +- %.0f Гц"
          % (line["fbar"] / 1e6, a_hz, sa_hz))
    print("  остаток (MAD): %.0f Гц" % mad_line)

    print()
    print("Через ноль (кварц, ошибка пропорциональна частоте):")
    print("  ppm:           %+.1f +- %.1f ppm (1 сигма)"
          % (ppm0, ppm0_se))
    print("  остаток (MAD): %.0f Гц" % mad_origin)
    print("  ошибка на %s МГц: %+.0f +- %.0f Гц (1 сигма)"
          % (("%g" % args.target).replace(".", ","), e_target, se_target))

    diff_ppm = ppm_free - ppm0
    se_diff = ppm_free_se
    warning = (len(inl) >= 6
               and abs(diff_ppm) > max(3.0 * se_diff, 1.0))

    print()
    if warning:
        print("ВНИМАНИЕ: свободная прямая даёт другой наклон: "
              "%+.1f ppm против %+.1f ppm через ноль"
              % (ppm_free, ppm0))
        print("(разница %+.1f ppm при ошибке %.1f ppm = %.1f сигмы)."
              % (diff_ppm, se_diff, abs(diff_ppm) / se_diff if se_diff else float("inf")))
        print("Данные FM не описываются чистой ошибкой кварца: мешает "
              "постоянный сдвиг или метод.")
        print("Калиброваться на 869 МГц по FM в этом случае нельзя - "
              "оставьте PPM/CSV_PPM как есть или нужен эталон рядом с 869.")
    else:
        print("Наклон свободной прямой согласуется с моделью кварца "
              "(разница %+.1f ppm при ошибке %.1f ppm)."
              % (diff_ppm, se_diff))

    print()
    if warning:
        print("Для справки: через ноль дал бы CSV_PPM = PPM + (%.1f) = %.1f,"
              % (c_target, recommended))
        print("но этой цифре верить нельзя (см. предупреждение).")
    else:
        if abs(e_target) <= max(se_target, 1000.0):
            print("Остаточная ошибка на %s МГц (%+.0f +- %.0f Гц) "
                  "в пределах точности - можно не менять."
                  % (("%g" % args.target).replace(".", ","),
                     e_target, se_target))
        print("ИТОГ:")
        print("  текущая схема (PPM=%g, CSV_PPM=PPM) оставляет ошибку "
              "на %s МГц: %+.0f Гц (%+.1f ppm)"
              % (args.rtl_ppm, ("%g" % args.target).replace(".", ","),
                 e_target, c_target))
        print("  чтобы убрать её: CSV_PPM = PPM + (%.1f) = %.1f"
              % (c_target, recommended))
        print("  или отдельно: PPM=0 CSV_PPM=%.1f" % c_target)

    if args.json:
        print()
        print(json.dumps({
            "measured": len(points),
            "inliers": len(inl),
            "outliers": len(out),
            "ppm_free": ppm_free,
            "ppm_free_se": ppm_free_se,
            "offset_hz": a_hz,
            "offset_se_hz": sa_hz,
            "ppm": ppm0,
            "ppm_se": ppm0_se,
            "slope_diff_ppm": diff_ppm,
            "slope_diff_se_ppm": se_diff,
            "warning": warning,
            "error_target_hz": e_target,
            "error_target_se_hz": se_target,
            "target_mhz": args.target,
            "csv_ppm": recommended,
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/bin/bash
# Абсолютная проверка частоты донгла по FM-вещанию (сетка 100 кГц).
#
#   ./check_calibration.sh          # ~15 секунд, донгл должен быть свободен
#   SECS=25 ./check_calibration.sh  # дольше = точнее
#   STEP=10k ./check_calibration.sh # грубее и вдвое быстрее
#
# Идея: FM-станции стоят на кратных 100 кГц. Если центры пиков в скане
# попадают на сетку — гетеродин донгла честный. Если все пики сдвинуты
# на −12 кГц на 100 МГц, это −120 ppm, и тогда «868.964» на самом деле 869.075.
#
# Точность метода — единицы ppm (пилот 19 кГц и RDS 57 кГц чуть смещают
# центроид вверх, плюс шаг сетки rtl_power). Для «есть ли грубая ошибка»
# этого хватает; точное значение ppm даёт `rtl_test -s 1000000 -p`.
cd "$(dirname "$0")" || exit 1

OUT="${OUT:-fm_scan.csv}"
SECS="${SECS:-12}"
GAIN="${GAIN:-40}"
STEP="${STEP:-5k}"

if pgrep -x rtl_sdr >/dev/null 2>&1; then
  echo "донгл занят (работает rtl_sdr). Сначала: ./stop_all.sh"
  exit 1
fi
if ! command -v rtl_power >/dev/null 2>&1; then
  echo "нет rtl_power — он входит в пакет rtl-sdr"
  exit 1
fi

echo "сканирую FM 87–108 МГц (шаг ${STEP}), ${SECS} с, усиление ${GAIN} дБ ..."
rm -f "$OUT"
rtl_power -f "87M:108M:${STEP}" -g "$GAIN" -i 2 -e "$SECS" "$OUT" || exit 1

python3 - "$OUT" <<'PY'
import statistics
import sys

path = sys.argv[1]
best = {}
rows = 0

with open(path, encoding="utf-8", errors="replace") as f:
    for line in f:
        parts = line.rstrip("\n").split(",")
        if len(parts) < 7:
            continue
        try:
            lo, hi, step = float(parts[2]), float(parts[3]), float(parts[4])
        except ValueError:
            continue
        rows += 1
        for i, raw in enumerate(parts[6:]):
            try:
                db = float(raw)
            except ValueError:
                continue
            fq = lo + step * (i + 0.5)
            if db > best.get(fq, -999.0):
                best[fq] = db

if not best:
    print("в скане нет данных — антенна/усиление?")
    sys.exit(1)

items = sorted(best.items())
top = max(best.values())

# Кандидат — максимум в окне ±200 кГц. Просто «локальный максимум» не годится:
# между двумя станциями через 200 кГц тоже есть локальный максимум («седло»),
# и его центроид уезжает на десятки кГц.
cands = []
for fq, db in items:
    if db < top - 15:
        continue
    if any(db2 > db for f2, db2 in items if abs(f2 - fq) <= 200e3 and f2 != fq):
        continue
    if any(abs(fq - c[0]) <= 500e3 for c in cands):
        continue
    cands.append((fq, db))

if len(cands) < 3:
    print(f"нашёл всего {len(cands)} уверенных пик(а) — слабый приём FM, "
          "попробуй GAIN=49.6 SECS=20")
    sys.exit(1)

def centroid(center, halfwin):
    sel = [(f, db) for f, db in items if abs(f - center) <= halfwin]
    if not sel:
        return center
    w = [10 ** (db / 10) for _, db in sel]
    return sum(f * wi for (f, _), wi in zip(sel, w)) / sum(w)

print(f"строк в скане: {rows}, уверенных пиков: {len(cands)}")
print(f"{'частота, МГц':>13} {'сдвиг от сетки':>16}")
offs = []       # (смещение, Гц; частота, Гц)
for fq, _ in sorted(cands):
    c = centroid(fq, 150e3)
    c = centroid(c, 120e3)
    off = ((c + 50e3) % 100e3) - 50e3
    offs.append((off, c))
    print(f"{c / 1e6:13.4f} {off:+13.0f} Гц")

# смещение пропорционально частоте: off = ppm * 1e-6 * f, МНК через ноль
num = sum(off * f for off, f in offs)
den = sum(f * f for _, f in offs)
ppm = num / den * 1e6
freq_mean = statistics.mean([f for _, f in offs])

# разброс остатков — насколько оценке можно верить
resid = [off - ppm * 1e-6 * f for off, f in offs]
spread = statistics.median(abs(r) for r in resid)

print()
print(f"станций: {len(offs)}, средняя частота {freq_mean / 1e6:.1f} МГц")
print(f"сдвиг: {ppm * freq_mean / 1e6:+.0f} Гц на {freq_mean / 1e6:.1f} МГц "
      f"= {ppm:+.1f} ppm (разброс остатков {spread:.0f} Гц)")
print(f"для 869.075 МГц это {ppm * 869.075 / 1000:+.0f} кГц")
if abs(ppm) < 15:
    print("итог: грубой ошибки нет — 868.964 в логах это настоящая частота узла")
elif abs(ppm) < 60:
    print("итог: небольшая ошибка, как у нашего донгла (+45 ppm) — коррекция нужна")
else:
    print("итог: у донгла заметная ошибка частоты — учтём этот ppm в пересчёте")
PY

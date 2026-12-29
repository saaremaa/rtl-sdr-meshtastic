#!/bin/bash
# Калибровка частоты донгла по известным FM-станциям (список в calibrate_fm.py).
#
#   ./check_calibration.sh            # ~20 с, донгл должен быть свободен
#   SECS=30 GAIN=0.1 ./check_calibration.sh    # дольше; 0.1 = ручной минимум 0 dB
#   STEP=10k ./check_calibration.sh   # грубее и быстрее
#   TARGET=869.075 RTL_PPM=45 ./check_calibration.sh
#
# В rtl_power -g 0 означает автоусиление, а не 0 dB, поэтому по умолчанию
# 0.1 (ближайшее ручное 0 dB). С внешним LNA +32 дБ не поднимайте усиление
# скана выше 0.1, если нет аттенюатора: перегрузка АЦП портит центроиды FM.
#
# Режим для скриптов запуска (start_decoder.sh):
#   ./check_calibration.sh --auto
# Отчёт печатается в stderr, а в stdout выводится только готовое CSV_PPM
# (одно число). Если станций мало или оценка ненадёжна, код выхода 1.
#
# Сканирует 87-108 МГц через rtl_power БЕЗ -p (меряем сырую ошибку донгла),
# затем calibrate_fm.py для каждой станции считает центроид мощности в окне
# ±140 кГц вокруг номинала (у ЧМ он равен несущей) и подгоняет ppm. Края
# канала (пик минус 10 дБ) дают ширину и проверку от помех. Пик спектра для
# этого не годится: он гуляет по каналу от программы к программе.
#
# Мост stations_csv.py получает --ppm отдельно от rtl_sdr -p: разница между
# ними и есть внесённая поправка. Итог подскажет CSV_PPM = PPM + c.
cd "$(dirname "$0")" || exit 1

MODE=manual
case "${1:-}" in
  --auto) MODE=auto; shift ;;
  -h|--help)
    echo "использование: ./check_calibration.sh [--auto] [ключи calibrate_fm.py]"
    echo "  --auto  отчёт в stderr, в stdout только число CSV_PPM"
    exit 0
    ;;
esac

OUT="${OUT:-fm_scan.csv}"
SECS="${CAL_SECS:-${SECS:-20}}"
GAIN="${CAL_GAIN:-${GAIN:-0.1}}"
STEP="${CAL_STEP:-${STEP:-5k}}"
TARGET="${TARGET:-${FREQ:-869.075}}"
RTL_PPM="${RTL_PPM:-${PPM:-45}}"
CAL_MIN_STATIONS="${CAL_MIN_STATIONS:-6}"

# В авторежиме stdout занят только числом, поэтому все сообщения в stderr.
say() {
  if [ "$MODE" = auto ]; then
    echo "$@" >&2
  else
    echo "$@"
  fi
}

if pgrep -x rtl_sdr >/dev/null 2>&1 || pgrep -x rtl_power >/dev/null 2>&1; then
  say "донгл занят (работает rtl_sdr или rtl_power). Сначала: ./stop_all.sh"
  exit 1
fi
if ! command -v rtl_power >/dev/null 2>&1; then
  say "нет rtl_power - он входит в пакет rtl-sdr"
  exit 1
fi
if [ ! -f calibrate_fm.py ]; then
  say "нет calibrate_fm.py рядом со скриптом"
  exit 1
fi

say "сканирую FM 87-108 МГц (шаг ${STEP}), ${SECS} с, усиление ${GAIN} дБ ..."
rm -f "$OUT"
if [ "$MODE" = auto ]; then
  rtl_power -f "87M:108M:${STEP}" -g "$GAIN" -i 2 -e "$SECS" "$OUT" >&2 || exit 1
else
  rtl_power -f "87M:108M:${STEP}" -g "$GAIN" -i 2 -e "$SECS" "$OUT" || exit 1
fi

if [ "$MODE" != auto ]; then
  python3 calibrate_fm.py --csv "$OUT" --target "$TARGET" --rtl-ppm "$RTL_PPM" "$@"
  exit $?
fi

if ! REPORT="$(python3 calibrate_fm.py --csv "$OUT" --target "$TARGET" --rtl-ppm "$RTL_PPM" --json "$@" 2>&1)"; then
  printf '%s\n' "$REPORT" >&2
  exit 1
fi
# Таблицу и пояснения показываем человеку, JSON оставляем для разбора.
printf '%s\n' "$REPORT" | grep -v '^{' >&2

LAST_JSON="$(printf '%s\n' "$REPORT" | grep '^{' | tail -n 1)"
if ! CAL_PPM="$(python3 - "$CAL_MIN_STATIONS" "$RTL_PPM" "$LAST_JSON" <<'PY'
import json
import math
import sys

minimum = int(sys.argv[1])
rtl_ppm = float(sys.argv[2])
raw = sys.argv[3]
if not raw:
    sys.exit("нет итогового JSON от calibrate_fm.py")
try:
    data = json.loads(raw)
except ValueError:
    sys.exit("не разобрать JSON от calibrate_fm.py")
if data.get("warning"):
    sys.exit("FM-оценка ненадёжна (предупреждение calibrate_fm.py)")
inliers = int(data.get("inliers") or 0)
if inliers < minimum:
    sys.exit("мало станций в подгонке: %d < %d" % (inliers, minimum))
value = data.get("csv_ppm")
if not isinstance(value, (int, float)) or not math.isfinite(value):
    sys.exit("calibrate_fm.py не вернул csv_ppm")
if abs(value - rtl_ppm) > 250.0:
    sys.exit("подозрительная поправка CSV_PPM=%+.1f при PPM=%g" % (value, rtl_ppm))
print("%.1f" % value)
PY
)"; then
  exit 1
fi
printf '%s\n' "$CAL_PPM"

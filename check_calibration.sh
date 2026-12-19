#!/bin/bash
# Калибровка частоты донгла по известным FM-станциям (список в calibrate_fm.py).
#
#   ./check_calibration.sh            # ~20 с, донгл должен быть свободен
#   SECS=30 GAIN=49.6 ./check_calibration.sh   # дольше и с усилением
#   STEP=10k ./check_calibration.sh   # грубее и быстрее
#   TARGET=869.075 RTL_PPM=45 ./check_calibration.sh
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

OUT="${OUT:-fm_scan.csv}"
SECS="${SECS:-20}"
GAIN="${GAIN:-40}"
STEP="${STEP:-5k}"
TARGET="${TARGET:-869.075}"
RTL_PPM="${RTL_PPM:-45}"

if pgrep -x rtl_sdr >/dev/null 2>&1; then
  echo "донгл занят (работает rtl_sdr). Сначала: ./stop_all.sh"
  exit 1
fi
if ! command -v rtl_power >/dev/null 2>&1; then
  echo "нет rtl_power - он входит в пакет rtl-sdr"
  exit 1
fi
if [ ! -f calibrate_fm.py ]; then
  echo "нет calibrate_fm.py рядом со скриптом"
  exit 1
fi

echo "сканирую FM 87-108 МГц (шаг ${STEP}), ${SECS} с, усиление ${GAIN} дБ ..."
rm -f "$OUT"
rtl_power -f "87M:108M:${STEP}" -g "$GAIN" -i 2 -e "$SECS" "$OUT" || exit 1

python3 calibrate_fm.py --csv "$OUT" --target "$TARGET" --rtl-ppm "$RTL_PPM" "$@"

#!/bin/bash
# Декодер Meshtastic: RU LongFast, слот 2 = 869.075 MHz (rtl_sdr | mesh_sdr.py)
#
# Декодер лежит в этой же папке (mesh_sdr.py + lora_phy.py, mesh_decode.py,
# sources.py, diagnostico.py, module_link.py) - копируй папку целиком, и всё
# работает. Если локального mesh_sdr.py нет, берётся установленный
# ~/src/meshtastic-rtlsdr-decoder/mesh_sdr.py.
#
# Кварц донгла: `rtl_test -s 1000000 -p` давал около +45 ppm, но FM-проверка
# (check_calibration.sh) его не подтвердила: реальная ошибка в пределах
# нескольких ppm. Положительное `-p` опускает гетеродин; с отрицательным
# (например -45) сигнал уходит за полосу 250 кГц и пакеты не декодируются.
#
# PPM - это `rtl_sdr -p`; CSV_PPM - это `stations_csv.py --ppm`.
# Раньше они были одним числом и взаимно сокращались, поэтому в CSV шла
# сырая (неоткалиброванная) частота донгла. Теперь CSV_PPM можно задать
# отдельно: разница CSV_PPM - PPM и есть внесённая поправка.
# После ./check_calibration.sh он подскажет: CSV_PPM = PPM + c.
#
# При старте, если CSV_PPM не задан явно, а AUTO_CALIB не 0, сначала идёт
# автокалибровка по FM (check_calibration.sh --auto, ~20 с) и мост получает
# CSV_PPM = PPM + c для частоты FREQ. Отключить: AUTO_CALIB=0.
# Настройки скана: CAL_SECS (20), CAL_GAIN (0.1).
#
# Внешний LNA +32 дБ: по умолчанию ручной минимум тюнера 0 дБ (GAIN=0.1,
# суммарно +32 дБ). В rtl_sdr/rtl_power -g 0 означает АВТОусиление, а не
# 0 дБ, поэтому 0.1 подбирается к ручному минимуму 0 dB. Тюнер R820T/R828D
# ниже 0 дБ не умеет; если декодер пишет "перегрузка АЦП", поставьте
# аттенюатор 10-20 дБ перед SDR или уменьшите/отключите LNA.
#
#   ./start_decoder.sh                           # PPM=45, автокалибровка CSV_PPM
#   CSV_PPM=42.5 ./start_decoder.sh              # явно, без автокалибровки
#   AUTO_CALIB=0 ./start_decoder.sh              # без калибровки, CSV_PPM=PPM
#   PPM=0 CSV_PPM=0 ./start_decoder.sh           # без коррекции
#   PPM=45 CSV_PPM=45 GAIN=0.1 ./start_decoder.sh
#
# Лог писать так:  ./start_decoder.sh > decoder.log 2>&1
# Пакеты: pacotes.jsonl (в каталоге скрипта), CSV: stations.csv
#
# AFC: AFC=1 включает подстройку смесителя по CFO расшифрованных пакетов.
# Если свой канал декодеру без ключа не расшифровать: AFC=1 AFC_HASH='xx' (хеш своего канала).
#
# Заодно поднимает мост stations_csv.py в фоне (если он ещё не запущен),
# чтобы pacotes.jsonl сразу превращался в stations.csv.
# Отключить: NO_BRIDGE=1 ./start_decoder.sh
#
# Фильтр CSV (что не писать): по умолчанию отбрасываются чужие каналы
# 0xf5 и 0x1e (чужая приватная сеть на 868.96 МГц). Декодер
# их всё равно видит, просто в таблицу они не попадают.
#   FILTER='' ./start_decoder.sh                 # писать всё
#   FILTER='--hash 08' ./start_decoder.sh        # только LongFast
#   FILTER='--freq-min 869.0' ./start_decoder.sh # только выше 869.0 МГц
cd "$(dirname "$0")" || exit 1

# донгл один: если rtl_sdr/rtl_power уже работает, второй получит EBUSY и тишину
if pgrep -x rtl_sdr >/dev/null 2>&1 || pgrep -x rtl_power >/dev/null 2>&1; then
  echo "донгл занят: уже запущен rtl_sdr или rtl_power"
  pgrep -ax rtl_sdr
  pgrep -ax rtl_power
  echo "остановить всё: ./stop_all.sh"
  exit 1
fi

PPM="${PPM:-45}"
CSV_PPM="${CSV_PPM:-}"
# 0.1 -> ручной минимум 0 дБ; 0 в rtl_sdr означает автоусиление
GAIN="${GAIN:-0.1}"
# достаточно задать одну из переменных: FREQ (МГц) или FREQ_HZ
FREQ="${FREQ:-$(awk -v h="${FREQ_HZ:-869075000}" 'BEGIN { printf "%.10g", h / 1e6 }')}"
FREQ_HZ="${FREQ_HZ:-$(awk -v f="$FREQ" 'BEGIN { printf "%.0f", f * 1e6 }')}"
PY="${PY:-$HOME/venvs/lora/bin/python}"
FILTER="${FILTER---exclude-hash f5 --exclude-hash 1e}"
AUTO_CALIB="${AUTO_CALIB:-1}"
CAL_SECS="${CAL_SECS:-20}"
CAL_GAIN="${CAL_GAIN:-0.1}"

# декодер: сначала локальная копия (папка самодостаточна), потом установленный
DEC="${DEC:-}"
if [ -z "$DEC" ]; then
  if [ -f mesh_sdr.py ] && [ -f lora_phy.py ] && [ -f mesh_decode.py ] && [ -f sources.py ]; then
    DEC="./mesh_sdr.py"
  else
    DEC="$HOME/src/meshtastic-rtlsdr-decoder/mesh_sdr.py"
  fi
fi
echo "декодер: $DEC"

# Автокалибровка: PPM идёт в rtl_sdr -p, CSV_PPM - в мост stations_csv.py.
# При явном CSV_PPM, AUTO_CALIB=0 или NO_BRIDGE скан FM не нужен.
if [ -n "$NO_BRIDGE" ]; then
  CSV_PPM="${CSV_PPM:-$PPM}"
  echo "мост CSV отключён (NO_BRIDGE=1), автокалибровка не нужна"
elif [ -n "$CSV_PPM" ]; then
  echo "CSV_PPM задан явно: $CSV_PPM (автокалибровка пропущена)"
elif [ "$AUTO_CALIB" = 0 ]; then
  CSV_PPM="$PPM"
  echo "автокалибровка отключена (AUTO_CALIB=0), CSV_PPM=PPM=$PPM"
elif [ ! -f check_calibration.sh ]; then
  CSV_PPM="$PPM"
  echo "автокалибровка пропущена: нет check_calibration.sh, CSV_PPM=$CSV_PPM"
else
  echo "автокалибровка частоты по FM (${CAL_SECS} с, донгл свободен)..."
  if CAL_PPM="$(CAL_SECS="$CAL_SECS" CAL_GAIN="$CAL_GAIN" TARGET="$FREQ" RTL_PPM="$PPM" bash ./check_calibration.sh --auto)"; then
    CSV_PPM="$CAL_PPM"
    echo "автокалибровка: CSV_PPM=$CSV_PPM (PPM=$PPM, цель $FREQ МГц)"
  else
    CSV_PPM="$PPM"
    echo "автокалибровка не удалась, оставляю CSV_PPM=$CSV_PPM"
  fi
fi

# мост JSONL -> CSV в фоне (идемпотентно: второй экземпляр не нужен)
start_bridge() {
  local args=(-u stations_csv.py --jsonl pacotes.jsonl --csv stations.csv --ppm "$CSV_PPM")
  if command -v setsid >/dev/null 2>&1; then
    setsid python3 "${args[@]}" $FILTER >> stations_csv.log 2>&1 < /dev/null &
  else
    nohup python3 "${args[@]}" $FILTER >> stations_csv.log 2>&1 < /dev/null &
  fi
}

if [ -n "$NO_BRIDGE" ]; then
  echo "мост CSV не запускаю: NO_BRIDGE=1"
elif pgrep -f '[s]tations_csv[.]py' >/dev/null 2>&1; then
  echo "мост CSV уже запущен, новый не нужен (старый процесс):"
  pgrep -af '[s]tations_csv[.]py'
else
  start_bridge
  sleep 1
  if pgrep -f '[s]tations_csv[.]py' >/dev/null 2>&1; then
    echo "мост CSV запущен (stations.csv, лог stations_csv.log, --ppm $CSV_PPM)"
    echo "фильтр CSV: ${FILTER:-(нет, пишем всё)}"
  else
    echo "мост CSV не поднялся, смотри stations_csv.log"
  fi
fi

AFC_ARGS=()
if [ "${AFC:-0}" = 1 ]; then
  AFC_ARGS=(--afc)
  for h in ${AFC_HASH:-}; do AFC_ARGS+=(--afc-hash "$h"); done
  echo "AFC включён${AFC_HASH:+, свои хеши: $AFC_HASH}"
fi

rtl_sdr -f "$FREQ_HZ" -s 1000000 -g "$GAIN" -p "$PPM" - | \
  "$PY" "$DEC" \
    --arquivo /dev/stdin --taxa 1000000 --deslocamento 0 \
    --freq "$FREQ" --sem-modulo --log pacotes.jsonl "${AFC_ARGS[@]}"

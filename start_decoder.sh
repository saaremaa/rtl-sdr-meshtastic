#!/bin/bash
# Декодер Meshtastic: RU LongFast, слот 2 = 869.075 MHz (rtl_sdr | mesh_sdr.py)
#
# Декодер лежит в этой же папке (mesh_sdr.py + lora_phy.py, mesh_decode.py,
# sources.py, diagnostico.py, module_link.py) - копируй папку целиком, и всё
# работает. Если локального mesh_sdr.py нет, берётся установленный
# ~/src/meshtastic-rtlsdr-decoder/mesh_sdr.py.
#
# Кварц донгла измерен через `rtl_test -s 1000000 -p`: около +45 ppm.
# Положительное значение `-p` опускает гетеродин; с отрицательным сигнал
# уходит за полосу 250 кГц и пакеты не декодируются.
#
#   ./start_decoder.sh            # коррекция +45 ppm (по умолчанию)
#   PPM=0 ./start_decoder.sh      # без коррекции
#   PPM=50 ./start_decoder.sh     # другая коррекция
#   GAIN=7.7 ./start_decoder.sh   # фиксированное усиление вместо auto
#
# Лог писать так:  ./start_decoder.sh > decoder.log 2>&1
# Пакеты: pacotes.jsonl (в каталоге скрипта), CSV: stations.csv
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

# донгл один: если rtl_sdr уже работает, второй получит EBUSY и тишину
if pgrep -x rtl_sdr >/dev/null 2>&1; then
  echo "донгл занят: rtl_sdr уже запущен"
  pgrep -ax rtl_sdr
  echo "остановить всё: ./stop_all.sh"
  exit 1
fi

PPM="${PPM:-45}"
GAIN="${GAIN:-0}"
FREQ_HZ="${FREQ_HZ:-869075000}"
FREQ="${FREQ:-869.075}"
PY="${PY:-$HOME/venvs/lora/bin/python}"
FILTER="${FILTER---exclude-hash f5 --exclude-hash 1e}"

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

# мост JSONL -> CSV в фоне (идемпотентно: второй экземпляр не нужен)
start_bridge() {
  local args=(-u stations_csv.py --jsonl pacotes.jsonl --csv stations.csv --ppm "$PPM")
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
    echo "мост CSV запущен (stations.csv, лог stations_csv.log)"
    echo "фильтр CSV: ${FILTER:-(нет, пишем всё)}"
  else
    echo "мост CSV не поднялся, смотри stations_csv.log"
  fi
fi

exec rtl_sdr -f "$FREQ_HZ" -s 1000000 -g "$GAIN" -p "$PPM" - | \
  "$PY" "$DEC" \
    --arquivo /dev/stdin --taxa 1000000 --deslocamento 0 \
    --freq "$FREQ" --sem-modulo --log pacotes.jsonl

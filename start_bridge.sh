#!/bin/bash
# Мост: pacotes.jsonl -> stations.csv (в фоне, переживает закрытие терминала)
#
#   ./start_bridge.sh            # запустить (если уже запущен — только покажет)
#   ./start_bridge.sh --once     # разобрать накопленное и выйти
#   ./start_bridge.sh --prune    # почистить готовый stations.csv тем же фильтром
#   ./start_bridge.sh --status   # что с мостом сейчас
#
# Лог: stations_csv.log, данные: stations.csv
#
# Фильтр (что не писать в CSV). По умолчанию отбрасываются чужие каналы
# 0xf5 и 0x1e — приватная сеть узла !f4b9814c на 868.96 МГц, чтобы она не
# засоряла таблицу. Своя сеть LongFast (0x08) проходит.
#   FILTER='' ./start_bridge.sh                       # писать всё
#   FILTER='--hash 08' ./start_bridge.sh              # только LongFast
#   FILTER='--exclude-id !f4b9814c' ./start_bridge.sh # по узлу
#   FILTER='--freq-min 869.0' ./start_bridge.sh       # только выше 869.0 МГц
cd "$(dirname "$0")" || exit 1

# коррекция кварца донгла: та же, что уходит в `rtl_sdr -p`
PPM="${PPM:-45}"
FILTER="${FILTER---exclude-hash f5 --exclude-hash 1e}"

running() {
  pgrep -af '[s]tations_csv[.]py'
}

case "$1" in
  --once)
    exec python3 -u stations_csv.py --jsonl pacotes.jsonl --csv stations.csv --ppm "$PPM" --once $FILTER
    ;;
  --prune)
    exec python3 -u stations_csv.py --csv stations.csv --prune $FILTER
    ;;
  --status)
    if running; then
      echo "мост работает:"
      running
    else
      echo "мост не запущен"
      exit 1
    fi
    exit 0
    ;;
esac

if running; then
  echo "мост уже запущен, второй не нужен:"
  running
  exit 0
fi

setsid_launch() {
  if command -v setsid >/dev/null 2>&1; then
    setsid "$@" >> stations_csv.log 2>&1 < /dev/null &
  else
    nohup "$@" >> stations_csv.log 2>&1 < /dev/null &
  fi
}

setsid_launch python3 -u stations_csv.py --jsonl pacotes.jsonl --csv stations.csv --ppm "$PPM" $FILTER

sleep 2
if running; then
  echo "мост запущен, лог: stations_csv.log"
  echo "фильтр CSV: ${FILTER:-(нет, пишем всё)}"
else
  echo "мост не поднялся, последние строки stations_csv.log:"
  tail -5 stations_csv.log 2>/dev/null
  exit 1
fi

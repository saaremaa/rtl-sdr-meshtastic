#!/bin/bash
# Один скрипт на всё: декодер, мост CSV и веб-просмотр stations.csv.
#
#   ./all.sh start      # поднять всё: веб-сервер, мост, декодер (в фоне)
#   ./all.sh stop       # погасить всё и освободить донгл
#   ./all.sh restart    # stop + start
#   ./all.sh status     # что запущено, кто слышен, что в CSV
#
# Настройки - теми же переменными, что у отдельных скриптов:
#   PPM=45 CSV_PPM=42.5 GAIN=0 FILTER='--hash 08' WEB_PORT=10103 WEB_PASS=secret ./all.sh start
#
# Логи: decoder.log (декодер), stations_csv.log (мост), web_stations.log (веб).
# Остановить только часть можно старыми скриптами: ./start_web.sh --stop,
# ./start_bridge.sh (мост сам не останавливается, см. stop_all.sh), ./stop_all.sh.
cd "$(dirname "$0")" || exit 1

PROCS='rtl_sdr|[m]esh_sdr[.]py|[s]tations_csv[.]py|[w]eb_stations[.]py'

start_all() {
  echo "== веб-просмотр:"
  bash ./start_web.sh

  echo
  echo "== декодер:"
  if pgrep -x rtl_sdr >/dev/null 2>&1 || pgrep -f '[m]esh_sdr[.]py' >/dev/null 2>&1; then
    echo "декодер уже запущен, второй не нужен:"
    pgrep -af 'rtl_sdr|[m]esh_sdr[.]py'
    if ! pgrep -f '[s]tations_csv[.]py' >/dev/null 2>&1; then
      bash ./start_bridge.sh
    fi
  else
    if command -v setsid >/dev/null 2>&1; then
      setsid bash ./start_decoder.sh >> decoder.log 2>&1 < /dev/null &
    else
      nohup bash ./start_decoder.sh >> decoder.log 2>&1 < /dev/null &
    fi
    sleep 3
    if pgrep -x rtl_sdr >/dev/null 2>&1 && pgrep -f '[m]esh_sdr[.]py' >/dev/null 2>&1; then
      echo "декодер запущен (лог: decoder.log)"
    else
      echo "декодер не поднялся, последние строки decoder.log:"
      tail -8 decoder.log 2>/dev/null
    fi
  fi

  echo
  if pgrep -x rtl_sdr >/dev/null 2>&1 && pgrep -f '[m]esh_sdr[.]py' >/dev/null 2>&1 \
     && pgrep -f '[s]tations_csv[.]py' >/dev/null 2>&1 \
     && pgrep -f '[w]eb_stations[.]py' >/dev/null 2>&1; then
    echo "всё запущено: декодер + мост + веб (http://<адрес>:${WEB_PORT:-10103}/)"
    echo "проверить: ./all.sh status    остановить: ./all.sh stop"
  else
    echo "запущено не всё, смотри ./all.sh status и логи:"
    echo "  decoder.log  stations_csv.log  web_stations.log"
    return 1
  fi
}

stop_all() {
  local killed=0
  if pkill -f '[m]esh_sdr[.]py'; then
    echo "декодер остановлен"
    killed=1
  fi
  if pkill -x rtl_sdr; then
    echo "rtl_sdr остановлен"
    killed=1
  fi
  sleep 1
  if pkill -f '[s]tations_csv[.]py'; then
    echo "мост остановлен"
    killed=1
  fi
  if pkill -f '[w]eb_stations[.]py'; then
    echo "веб-сервер остановлен"
    killed=1
  fi
  sleep 1

  local left
  left=$(pgrep -af "$PROCS")
  if [ -n "$left" ]; then
    echo "всё ещё работает:"
    echo "$left"
    return 1
  elif [ "$killed" = 0 ]; then
    echo "ничего не было запущено"
  else
    echo "всё остановлено, донгл свободен"
  fi
}

case "$1" in
  start)   start_all ;;
  stop)    stop_all ;;
  restart) stop_all; echo; start_all ;;
  status)  exec bash ./status.sh ;;
  *)
    echo "использование: ./all.sh start | stop | restart | status"
    exit 2
    ;;
esac

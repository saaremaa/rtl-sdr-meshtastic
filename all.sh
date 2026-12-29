#!/bin/bash
# Один скрипт на всё: декодер, мост CSV и веб-просмотр stations.csv.
#
#   ./all.sh start      # поднять всё: веб-сервер, мост, декодер (в фоне)
#   ./all.sh stop       # погасить всё и освободить донгл
#   ./all.sh restart    # stop + start
#   ./all.sh status     # что запущено, кто слышен, что в CSV
#
# Настройки - теми же переменными, что у отдельных скриптов:
#   PPM=45 CSV_PPM=42.5 GAIN=0.1 FILTER='--hash 08' WEB_PORT=10104 WEB_PASS=secret ./all.sh start
# При start/restart декодер сначала ~20 с калибруется по FM и сам задаёт CSV_PPM
# (если CSV_PPM не указан явно). Отключить: AUTO_CALIB=0 ./all.sh start.
# Длительность скана: CAL_SECS=20, усиление скана: CAL_GAIN=0.1.
# Внешний LNA +32 дБ: GAIN=0.1 = ручной минимум тюнера 0 dB (0 = автоусиление).
#
# Логи: decoder.log (декодер и автокалибровка), stations_csv.log (мост),
# web_stations.log (веб).
# Остановить только часть можно старыми скриптами: ./start_web.sh --stop,
# ./start_bridge.sh (мост сам не останавливается, см. stop_all.sh), ./stop_all.sh.
cd "$(dirname "$0")" || exit 1

PROCS='rtl_sdr|rtl_power|[m]esh_sdr[.]py|[s]tations_csv[.]py|[w]eb_stations[.]py'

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
    # Автокалибровка по FM занимает ~20 с: ждём, пока работает rtl_power,
    # затем ещё до 5 с на подъём декодера. Обычный старт укладывается в 3 с.
    local waited=0 calib=0 after_cal=0 calib_shown=0
    local timeout="${START_WAIT:-50}"
    while [ "$waited" -lt "$timeout" ]; do
      if pgrep -x rtl_sdr >/dev/null 2>&1 && pgrep -f '[m]esh_sdr[.]py' >/dev/null 2>&1; then
        break
      fi
      if pgrep -x rtl_power >/dev/null 2>&1; then
        if [ "$calib_shown" = 0 ]; then
          echo "идёт автокалибровка частоты по FM (~${CAL_SECS:-20} с, лог: decoder.log)"
          calib_shown=1
        fi
        calib=1
        after_cal=0
        sleep 1
        waited=$((waited + 1))
        continue
      fi
      if [ "$calib" = 1 ]; then
        after_cal=$((after_cal + 1))
        [ "$after_cal" -ge 5 ] && break
      elif [ "$waited" -ge 3 ]; then
        break
      fi
      sleep 1
      waited=$((waited + 1))
    done
    if pgrep -x rtl_sdr >/dev/null 2>&1 && pgrep -f '[m]esh_sdr[.]py' >/dev/null 2>&1; then
      echo "декодер запущен (лог: decoder.log)"
      local cal_line
      cal_line=$(tail -n 120 decoder.log 2>/dev/null | grep -aE '^(автокалибровка|CSV_PPM задан явно)' | tail -1)
      [ -n "$cal_line" ] && echo "$cal_line"
    else
      echo "декодер не поднялся, последние строки decoder.log:"
      tail -8 decoder.log 2>/dev/null
    fi
  fi

  echo
  if pgrep -x rtl_sdr >/dev/null 2>&1 && pgrep -f '[m]esh_sdr[.]py' >/dev/null 2>&1 \
     && pgrep -f '[s]tations_csv[.]py' >/dev/null 2>&1 \
     && pgrep -f '[w]eb_stations[.]py' >/dev/null 2>&1; then
    echo "всё запущено: декодер + мост + веб (http://<адрес>:${WEB_PORT:-10104}/)"
    echo "проверить: ./all.sh status    остановить: ./all.sh stop"
  else
    echo "запущено не всё, смотри ./all.sh status и логи:"
    echo "  decoder.log  stations_csv.log  web_stations.log"
    return 1
  fi
}

stop_all() {
  local killed=0
  if pkill -f '[s]tart_decoder[.]sh'; then
    echo "запуск декодера остановлен"
    killed=1
  fi
  if pkill -x rtl_power; then
    echo "rtl_power остановлен"
    killed=1
  fi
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

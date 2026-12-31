#!/bin/bash
# Веб-просмотр stations.csv (сводка, таблица пакетов, карточка каждого пакета).
# Только стандартный python3, ничего ставить не нужно.
#
#   ./start_web.sh                      # 0.0.0.0:10104, лог web_stations.log
#   WEB_PORT=8080 ./start_web.sh        # другой порт
#   WEB_PASS=secret ./start_web.sh      # закрыть Basic-авторизацией (user admin, или WEB_USER=...)
#   ./start_web.sh --status             # работает ли и на каком порту
#   ./start_web.sh --stop               # остановить
#
# Декодер и мост не трогает, можно держать запущенным всё время.
cd "$(dirname "$0")" || exit 1

HOST="${WEB_HOST:-0.0.0.0}"
PORT="${WEB_PORT:-10104}"
LOG="${WEB_LOG:-web_stations.log}"
CSV="${WEB_CSV:-stations.csv}"

running() {
  pgrep -af '[w]eb_stations[.]py'
}

case "$1" in
  --status)
    if running; then
      echo "веб-сервер работает:"
      running
    else
      echo "веб-сервер не запущен"
      exit 1
    fi
    exit 0
    ;;
  --stop)
    if pkill -f '[w]eb_stations[.]py'; then
      echo "веб-сервер остановлен"
    else
      echo "веб-сервер и так не запущен"
    fi
    exit 0
    ;;
esac

if running; then
  echo "веб-сервер уже запущен, новый не нужен:"
  running
  exit 0
fi

ARGS=(--csv "$CSV" --host "$HOST" --port "$PORT")
# Логин и пароль web_stations.py берёт из окружения: в аргументах процесса
# их видел бы любой через ps (и их печатал бы status.sh).
if [ -n "$WEB_PASS" ]; then
  export WEB_USER="${WEB_USER:-admin}" WEB_PASS
fi

if command -v setsid >/dev/null 2>&1; then
  setsid python3 -u web_stations.py "${ARGS[@]}" >> "$LOG" 2>&1 < /dev/null &
else
  nohup python3 -u web_stations.py "${ARGS[@]}" >> "$LOG" 2>&1 < /dev/null &
fi

sleep 1
if running; then
  echo "веб-сервер запущен: http://$HOST:$PORT/  (лог: $LOG)"
  if [ -n "$WEB_PASS" ]; then
    echo "вход: ${WEB_USER:-admin} / пароль из WEB_PASS"
  fi
else
  echo "веб-сервер не поднялся, последние строки $LOG:"
  tail -5 "$LOG" 2>/dev/null
  exit 1
fi

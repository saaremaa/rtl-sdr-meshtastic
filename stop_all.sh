#!/bin/bash
# Останавливает декодер и мост (донгл освобождается).
cd "$(dirname "$0")" || exit 1

pkill -f '[m]esh_sdr[.]py' && echo "декодер остановлен"
pkill -x rtl_sdr && echo "rtl_sdr остановлен"
sleep 1

pkill -f '[s]tations_csv[.]py' && echo "мост остановлен"
sleep 1

left=$(pgrep -af 'rtl_sdr|[m]esh_sdr[.]py|[s]tations_csv[.]py')
if [ -n "$left" ]; then
  echo "всё ещё работает:"
  echo "$left"
else
  echo "всё остановлено"
fi

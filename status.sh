#!/bin/bash
# Что запущено и что уже поймано. Ничего не меняет.
cd "$(dirname "$0")" || exit 1

echo "== процессы (в аргументах моста видно фильтр):"
pgrep -af 'rtl_sdr|rtl_power|[m]esh_sdr[.]py|[s]tations_csv[.]py|[w]eb_stations[.]py' || echo "  (ничего не запущено)"

echo
echo "== файлы:"
ls -l pacotes.jsonl stations.csv decoder.log stations_csv.log web_stations.log fm_scan.csv 2>/dev/null || true

if pgrep -af '[w]eb_stations[.]py' >/dev/null; then
  echo
  echo "== веб-просмотр:"
  pgrep -af '[w]eb_stations[.]py'
  tail -2 web_stations.log 2>/dev/null || true
fi

echo
if [ -f pacotes.jsonl ]; then
  echo "== пакетов в pacotes.jsonl: $(wc -l < pacotes.jsonl)"
else
  echo "== pacotes.jsonl ещё нет"
fi
if [ -f stations.csv ]; then
  echo "== строк в stations.csv:  $(( $(wc -l < stations.csv) - 1 ))"
else
  echo "== stations.csv ещё нет"
fi

if command -v python3 >/dev/null 2>&1 && [ -s stations.csv ]; then
  echo
  echo "== кто слышен (узел / канал / пакетов / SNR медиана / имя):"
  python3 - stations.csv <<'PY'
import csv
import statistics
import sys

try:
    rows = list(csv.DictReader(open(sys.argv[1], newline="", encoding="utf-8")))
except OSError:
    raise SystemExit(0)

groups = {}
for r in rows:
    key = (r.get("from_id") or "?", r.get("channel_hash") or "?")
    groups.setdefault(key, []).append(r)

for (nid, ch), rs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
    snr = [float(x["snr_db"]) for x in rs if x.get("snr_db")]
    name = next((x["from_name"] or x["from_short"] for x in rs
                 if x.get("from_name") or x.get("from_short")), "")
    med = statistics.median(snr) if snr else float("nan")
    enc = "зашифр." if rs[0].get("encrypted") == "yes" else "открыт"
    print(f"  {nid:<11} {ch:<6} {len(rs):>5}  {med:+6.1f} дБ  {enc:<8} {name}")
PY
fi

echo
echo "== последние строки stations.csv:"
tail -3 stations.csv 2>/dev/null || echo "  (пусто)"

echo
echo "== последние пакеты в логе декодера:"
grep -a 'статистика' decoder.log 2>/dev/null | tail -2 || echo "  (лога нет)"

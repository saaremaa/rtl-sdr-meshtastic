#!/usr/bin/env python3
"""
Веб-просмотр stations.csv: список пакетов, карточка каждого сообщения, аналитика.

Только стандартная библиотека, ничего ставить не нужно. Файл читается на
каждый запрос, если он изменился (по mtime/размеру), поэтому работает рядом
с мостом stations_csv.py, который дописывает CSV на ходу.

  python3 web_stations.py                          # 0.0.0.0:10104
  python3 web_stations.py --port 8080 --host 127.0.0.1
  python3 web_stations.py --user admin --password secret   # Basic-авторизация

Страницы:
  /            сводка и аналитика (узлы: карта, extra_json)
  /rows        таблица пакетов: кому (to_name), содержимое (текст и extra_json), карта, фильтры, сортировка
  /msg         карточка одного пакета (t=время, f=узел, i=id пакета):
               все поля, кому, раскрытый extra_json, карта taubetele/OSM
  /api/version JSON: версия файла, число строк (для автообновления страницы)
  /api/stats   JSON со сводкой
  /download    скачать stations.csv как есть
  /download?фильтры  скачать только найденные строки (те же параметры, что у /rows)
"""
from __future__ import annotations

import argparse
import base64
import csv
import hmac
import html
import io
import json
import math
import os
import statistics
import sys
import threading
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:                                    # порядок колонок один и тот же
    from stations_csv import FIELDS, plural
except Exception:                       # запуск без соседнего модуля
    FIELDS = [
        "time", "from_id", "from_name", "from_short", "to_id", "to_name",
        "packet_id", "port", "encrypted", "channel_hash", "snr_db", "freq_mhz",
        "toa_ms", "hops", "hop_start", "hop_limit", "text", "has_text",
        "lat", "lon", "extra_json",
    ]

    def plural(n, one, few, many):
        n10, n100 = n % 10, n % 100
        if n10 == 1 and n100 != 11:
            return one
        if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
            return few
        return many


# ----------------------------------------------------------------------------
# Чтение и сводка
# ----------------------------------------------------------------------------

def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def num(value):
    """Число из ячейки CSV или None."""
    try:
        s = str(value).strip()
        value = float(s) if s else None
        return value if value is None or math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def fmt_num(x, nd: int = 1) -> str:
    """Число с фиксированной точностью или пустая строка."""
    return "" if x is None else f"{x:.{nd}f}"


def fmt_freq(lo, med, hi) -> str:
    if med is None:
        return ""
    return f"{lo:.4f} / {med:.4f} / {hi:.4f}"


def snr_class(snr) -> str:
    if snr is None:
        return "dim"
    if snr <= -15:
        return "bad"
    if snr <= -10:
        return "weak"
    if snr <= -6:
        return "mid"
    if snr <= 0:
        return "good"
    return "best"


# ----------------------------------------------------------------------------
# extra_json и ссылки на карты
# ----------------------------------------------------------------------------

def parse_extra(raw) -> dict:
    """extra_json как словарь; пустая/битая строка -> {}."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def flatten_extra(data, prefix: str = "", depth: int = 0) -> list[tuple[str, object]]:
    """Вложенный JSON в плоские пары (ключ, значение), до 4 уровней."""
    out: list[tuple[str, object]] = []
    if not isinstance(data, dict):
        return out
    for k, v in data.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict) and v and depth < 3:
            out.extend(flatten_extra(v, key, depth + 1))
        elif isinstance(v, (dict, list)):
            out.append((key, json.dumps(v, ensure_ascii=False)))
        elif isinstance(v, bool):
            out.append((key, "да" if v else "нет"))
        elif v is None:
            out.append((key, ""))
        else:
            out.append((key, v))
    return out


def extra_items(raw) -> list[tuple[str, object]]:
    return flatten_extra(parse_extra(raw))


def short_val(value, n: int = 40) -> str:
    s = " ".join(str(value).split())
    if n and len(s) > n:
        return s[: n - 3] + "..."
    return s


def extra_compact(raw, limit: int = 0) -> str:
    """Строка вида key=value, key=value для колонки в таблице.

    limit=0 (по умолчанию) показывает всё целиком, без многоточия.
    """
    items = extra_items(raw)
    if not items:
        return ""
    parts = [f"{k}={short_val(v, 0)}" for k, v in items]
    s = ", ".join(parts)
    if limit and len(s) > limit:
        return s[: limit - 3] + "..."
    return s


def extra_table(raw) -> str:
    """Полная таблица полей extra_json (вложенные раскрыты через точку)."""
    raw = (raw or "").strip()
    if not raw:
        return "<div class=\"dim\">(пусто)</div>"
    items = extra_items(raw)
    if not items:
        return f"<pre>{esc(raw)}</pre>"
    rows = "".join(
        f'<tr><th class="mono">{esc(k)}</th>'
        f'<td class="mono small" style="word-break:break-all">{esc(v)}</td></tr>'
        for k, v in items)
    return f'<table class="kv">{rows}</table>'


def raw_extra_block(raw) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        pretty = json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
    except (ValueError, TypeError):
        pretty = raw
    return (f'<details><summary>сырой extra_json</summary>'
            f'<pre>{esc(pretty)}</pre></details>')


def maps_url(lat, lon, zoom: int = 12) -> str:
    """Ссылка на meshtastic-карту taubetele с центром в точке; пусто, если координат нет."""
    lat_s, lon_s = str(lat or "").strip(), str(lon or "").strip()
    if not lat_s or not lon_s:
        return ""
    try:
        flat, flon = float(lat_s), float(lon_s)
    except ValueError:
        return ""
    if not (-90.0 <= flat <= 90.0 and -180.0 <= flon <= 180.0):
        return ""
    return (f"https://meshtastic.taubetele.com/?lat={flat:.6f}&lng={flon:.6f}"
            f"&zoom={int(zoom)}")


def osm_url(lat, lon, zoom: int = 14) -> str:
    try:
        flat, flon = float(str(lat).strip()), float(str(lon).strip())
    except (TypeError, ValueError):
        return ""
    return (f"https://www.openstreetmap.org/?mlat={flat:.6f}&mlon={flon:.6f}"
            f"#map={int(zoom)}/{flat:.6f}/{flon:.6f}")


def map_links_html(lat, lon, zoom: int = 12, note: str = "") -> str:
    parts = []
    tb = maps_url(lat, lon, zoom)
    if tb:
        parts.append(f'<a href="{esc(tb)}" target="_blank" rel="noopener">'
                     f'открыть на карте taubetele</a>')
    osm = osm_url(lat, lon)
    if osm:
        parts.append(f'<a href="{esc(osm)}" target="_blank" rel="noopener">OpenStreetMap</a>')
    if not parts:
        return ""
    s = " · ".join(parts)
    if note:
        s += f' <span class="dim">({esc(note)})</span>'
    return s


def dest_label(row: dict, st: dict | None = None) -> tuple[str, str]:
    """(имя адресата, его id) для строки CSV: to_name, иначе имя узла по to_id."""
    to = (row.get("to_id") or "").strip()
    name = (row.get("to_name") or "").strip()
    if to in ("^all", "ffffffff"):
        return (name or "всем", "")
    if not to:
        return (name, "")
    if not name and st:
        nm = (st.get("names") or {}).get(to)
        if nm:
            name = nm[0] or nm[1]
    return (name or to, to)


# приоритетные поля из extra_json для колонки узлов на сводке
NODE_EXTRA_KEYS = (
    "hw_model", "role", "firmware_version",
    "device_metrics.battery_level", "device_metrics.voltage",
    "environment_metrics.temperature", "environment_metrics.voltage",
    "altitude", "ground_speed", "location_source",
)


def node_extra_summary(fields: dict, limit: int = 90) -> str:
    parts = []
    for k in NODE_EXTRA_KEYS:
        if k in fields and str(fields[k]) != "":
            parts.append(f"{k.split('.')[-1]}={short_val(fields[k], 24)}")
    if not parts:
        for k, v in list(fields.items())[:3]:
            if k != "time" and str(v) != "":
                parts.append(f"{k.split('.')[-1]}={short_val(v, 24)}")
    s = ", ".join(parts)
    return s if len(s) <= limit else s[: limit - 3] + "..."


def extra_title(fields: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in list(fields.items())[:30])


def node_map_cell(node: dict) -> str:
    u = maps_url(node.get("lat"), node.get("lon"), 12)
    if not u:
        return '<span class="dim">-</span>'
    return f'<a href="{esc(u)}" target="_blank" rel="noopener">карта</a>'


class Store:
    """stations.csv с кэшем: перечитываем, только если файл изменился."""

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.key = None
        self.rows: list[dict] = []
        self.stats: dict = {}
        self.error = ""
        self.version = "0"
        self.updated = ""

    def get(self):
        try:
            st = os.stat(self.path)
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            with self.lock:
                if self.key != "missing":
                    self.key, self.rows, self.stats = "missing", [], {}
                    self.error = f"нет файла {self.path}"
                    self.version, self.updated = "0", ""
                return self.rows, self.stats
        with self.lock:
            if key != self.key:
                self._load(key)
            return self.rows, self.stats

    def _load(self, key) -> None:
        rows = []
        try:
            with open(self.path, newline="", encoding="utf-8", errors="replace") as f:
                rows = list(csv.DictReader(f))
            self.error = ""
        except (OSError, csv.Error) as exc:
            self.error = f"не читается {self.path}: {exc}"
            rows = []
        self.rows = rows
        self.stats = build_stats(rows)
        self.key = key
        self.version = f"{key[0]}:{key[1]}"
        self.updated = datetime.now().strftime("%H:%M:%S")


def build_stats(rows: list[dict]) -> dict:
    by_node: dict[str, dict] = {}
    by_hash: dict[str, dict] = {}
    by_port: Counter = Counter()
    per_hour: Counter = Counter()
    hops: Counter = Counter()
    texts: list[dict] = []
    snr_all: list[float] = []
    names: dict[str, tuple[str, str]] = {}   # id -> (длинное имя, короткое)

    for r in rows:
        frm = r.get("from_id") or "?"
        snr = num(r.get("snr_db"))
        freq = num(r.get("freq_mhz"))
        h = r.get("hops") or ""
        port = r.get("port") or ""
        has_text = (r.get("has_text") or "").strip().lower() == "yes"
        t = r.get("time") or ""

        node = by_node.setdefault(frm, {
            "id": frm, "name": "", "short": "", "n": 0, "texts": 0,
            "first": t, "last": t, "snr": [], "ports": Counter(),
            "lat": "", "lon": "", "pos_time": "", "extra_fields": {},
        })
        node["n"] += 1
        node["texts"] += 1 if has_text else 0
        node["ports"][port or "-"] += 1
        if r.get("from_name"):
            node["name"] = r["from_name"]
        if r.get("from_short"):
            node["short"] = r["from_short"]
        if r.get("from_name") or r.get("from_short"):
            prev = names.get(frm, ("", ""))
            names[frm] = (r.get("from_name") or prev[0], r.get("from_short") or prev[1])
        to_id = (r.get("to_id") or "").strip()
        if to_id and to_id not in ("^all", "ffffffff") and r.get("to_name"):
            prev = names.get(to_id, ("", ""))
            names[to_id] = (r.get("to_name") or prev[0], prev[1])
        if t:
            node["first"] = min(node["first"] or t, t)
            node["last"] = max(node["last"] or t, t)
        if snr is not None:
            node["snr"].append(snr)
            snr_all.append(snr)

        # последняя известная позиция узла (из POSITION_APP)
        lat_s, lon_s = (r.get("lat") or "").strip(), (r.get("lon") or "").strip()
        if lat_s and lon_s:
            try:
                float(lat_s), float(lon_s)
            except ValueError:
                pass
            else:
                if not node["pos_time"] or t >= node["pos_time"]:
                    node["lat"], node["lon"], node["pos_time"] = lat_s, lon_s, t

        # последние значения всех полей extra_json по узлу
        for k, v in extra_items(r.get("extra_json")):
            if k != "time":
                node["extra_fields"][k] = v

        ch = (r.get("channel_hash") or "").strip()
        if ch:
            hh = by_hash.setdefault(ch, {
                "hash": ch, "n": 0, "texts": 0, "nodes": set(), "snr": [],
                "freq": [], "last": t,
            })
            hh["n"] += 1
            hh["texts"] += 1 if has_text else 0
            hh["nodes"].add(frm)
            if snr is not None:
                hh["snr"].append(snr)
            if freq is not None:
                hh["freq"].append(freq)
            if t:
                hh["last"] = max(hh["last"], t)

        if port:
            by_port[port] += 1
        if h.isdigit():
            hops[int(h)] += 1
        if t:
            per_hour[t[:13]] += 1
        if has_text:
            texts.append(r)

    for node in by_node.values():
        node["med_snr"] = statistics.median(node["snr"]) if node["snr"] else None
        node["top_port"] = node["ports"].most_common(1)[0][0] if node["ports"] else ""
        node["extra_summary"] = node_extra_summary(node["extra_fields"])
    for hh in by_hash.values():
        hh["med_snr"] = statistics.median(hh["snr"]) if hh["snr"] else None
        hh["med_freq"] = statistics.median(hh["freq"]) if hh["freq"] else None
        hh["min_freq"] = min(hh["freq"]) if hh["freq"] else None
        hh["max_freq"] = max(hh["freq"]) if hh["freq"] else None

    times = [r.get("time") for r in rows if r.get("time")]
    return {
        "total": len(rows),
        "nodes": by_node,
        "hashes": by_hash,
        "names": names,
        "ports": by_port,
        "hours": per_hour,
        "hops": hops,
        "texts": texts,
        "snr_all": snr_all,
        "first": min(times) if times else "",
        "last": max(times) if times else "",
        "encrypted": sum(1 for r in rows if (r.get("encrypted") or "") == "yes"),
        "with_text": len(texts),
        "med_snr": statistics.median(snr_all) if snr_all else None,
    }


# ----------------------------------------------------------------------------
# HTML
# ----------------------------------------------------------------------------

CSS = """
:root{color-scheme:dark;
  --bg:#0f141b;--fg:#dde5ef;--link:#7cc4ff;
  --hdr-bg:#151c26;--hdr-bd:#26313f;--h2:#a9b8ca;
  --card-bg:#161e29;--card-bd:#243040;--card-k:#8ea1b7;
  --table-bg:#141b24;--table-bd:#222d3b;--cell-bd:#1e2835;
  --th-bg:#18212c;--th-fg:#9fb1c6;--hover-bg:#17202b;--hot-bg:#203047;
  --dim:#7d8fa5;
  --bad:#ff7b7b;--weak:#ffab6b;--mid:#ffd76b;--good:#9ee27a;--best:#67e8b0;
  --badge-bg:#22303f;--badge-fg:#a9bdd4;--badge-bd:#2d3d50;
  --yes-bg:#173b2b;--yes-fg:#7ee2a8;--yes-bd:#20573e;
  --no-bg:#2a2320;--no-fg:#bda795;--no-bd:#3c3128;
  --input-bg:#0f141b;--input-bd:#2b394b;
  --btn-bg:#1d4f7c;--btn-fg:#eaf4ff;--btn-bd:#2b6ea8;--btn-hover:#24608f;
  --bar-bg:#1b2634;--bar-fg:#3f8fd2;
  --pre-bg:#101720;--kv-th-bg:#151d27;
  --note-bg:#1a2330;--note-bd:#2a3a4d;--note-fg:#a9bdd4;
  --extra:#b7c8da;
  --kbd-bg:#16202b;--kbd-bd:#33465c;--kbd-fg:#cbd9e8;
  --fresh-bg:#3a2f12;--fresh-bd:#6b571c;--fresh-fg:#ffd76b;
}
html[data-theme="light"]{color-scheme:light;
  --bg:#f4f7fa;--fg:#1b2430;--link:#0b63b5;
  --hdr-bg:#ffffff;--hdr-bd:#cfd9e4;--h2:#526275;
  --card-bg:#ffffff;--card-bd:#cfd9e4;--card-k:#526275;
  --table-bg:#ffffff;--table-bd:#cfd9e4;--cell-bd:#e1e8f0;
  --th-bg:#e9eff6;--th-fg:#33465c;--hover-bg:#edf4fb;--hot-bg:#d9e9fa;
  --dim:#66788c;
  --bad:#c62828;--weak:#b45309;--mid:#8a6500;--good:#2e7d32;--best:#00796b;
  --badge-bg:#e6edf5;--badge-fg:#33465c;--badge-bd:#c5d2e0;
  --yes-bg:#dff5e6;--yes-fg:#126b3a;--yes-bd:#a6ddb9;
  --no-bg:#f7ead9;--no-fg:#8a5a1f;--no-bd:#e3c497;
  --input-bg:#ffffff;--input-bd:#b9c7d8;
  --btn-bg:#1e6fb0;--btn-fg:#ffffff;--btn-bd:#16588f;--btn-hover:#175c95;
  --bar-bg:#dde5ee;--bar-fg:#2f7fc4;
  --pre-bg:#f0f4f8;--kv-th-bg:#eef3f8;
  --note-bg:#eaf2fa;--note-bd:#c3d4e6;--note-fg:#2f4358;
  --extra:#34495e;
  --kbd-bg:#ffffff;--kbd-bd:#a9bbcf;--kbd-fg:#1b2430;
  --fresh-bg:#fff4d1;--fresh-bd:#e4c46a;--fresh-fg:#7a5a00;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
     font:15px/1.5 system-ui,"Segoe UI",Roboto,Arial,sans-serif}
a{color:var(--link);text-decoration:none}
a:hover{text-decoration:underline}
header{background:var(--hdr-bg);border-bottom:1px solid var(--hdr-bd);padding:12px 22px;
       display:flex;gap:20px;align-items:baseline;flex-wrap:wrap}
header .brand{font-size:17px;font-weight:600}
header .dim{margin-left:auto}
#theme-btn{padding:5px 12px;white-space:nowrap}
main{max-width:2500px;margin:0 auto;padding:18px 22px 60px}
h1{font-size:22px;margin:6px 0 14px}
h2{font-size:16px;margin:28px 0 10px;color:var(--h2);font-weight:600;
   text-transform:uppercase;letter-spacing:.04em}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px}
.card{background:var(--card-bg);border:1px solid var(--card-bd);border-radius:8px;padding:12px 14px}
.card .k{color:var(--card-k);font-size:15px}
.card .v{font-size:22px;font-weight:600;margin-top:2px}
table{width:100%;border-collapse:collapse;background:var(--table-bg);
      border:1px solid var(--table-bd);border-radius:8px;overflow:hidden}
th,td{padding:9px 11px;border-bottom:1px solid var(--cell-bd);text-align:left;vertical-align:top}
th{background:var(--th-bg);color:var(--th-fg);font-weight:600;font-size:15px;
   text-transform:uppercase;letter-spacing:.03em;position:sticky;top:0}
tr:hover td{background:var(--hover-bg)}
tr:last-child td{border-bottom:none}
.mono{font-family:ui-monospace,Consolas,"Courier New",monospace;font-size:15px}
.dim{color:var(--dim)}
.small{font-size:15px}
.bad{color:var(--bad)}.weak{color:var(--weak)}.mid{color:var(--mid)}
.good{color:var(--good)}.best{color:var(--best)}
.badge{display:inline-block;padding:0 7px;border-radius:10px;font-size:15px;
       background:var(--badge-bg);color:var(--badge-fg);border:1px solid var(--badge-bd)}
.badge.yes{background:var(--yes-bg);color:var(--yes-fg);border-color:var(--yes-bd)}
.badge.no{background:var(--no-bg);color:var(--no-fg);border-color:var(--no-bd)}
form.filters{display:flex;gap:6px;flex-wrap:wrap;align-items:end;
             background:var(--table-bg);border:1px solid var(--table-bd);border-radius:8px;padding:12px}
label.f{display:flex;flex-direction:column;gap:3px;font-size:15px;color:var(--card-k);min-width:0}
form.filters label.f>input,
form.filters label.f>select{width:100%;min-width:0;max-width:100%}
/* одна строка на широком экране: поиск тянется, остальные поля сжаты до разумной ширины */
form.filters .f-q{flex:1 1 160px;min-width:130px;max-width:320px}
form.filters .f-from{width:180px}
form.filters .f-to{width:145px}
form.filters .f-hash{width:100px}
form.filters .f-port{width:160px}
form.filters .f-hops{width:170px}
form.filters .f-sort{width:105px}
form.filters .f-dir{width:140px}
form.filters .f-per{width:90px}
form.filters button,
form.filters .btn-cancel{padding:7px 11px;white-space:nowrap}
input,select{background:var(--input-bg);color:var(--fg);border:1px solid var(--input-bd);
             border-radius:6px;padding:6px 9px;font:inherit}
input[type=search]{min-width:0}
button{background:var(--btn-bg);color:var(--btn-fg);border:1px solid var(--btn-bd);
       border-radius:6px;padding:7px 14px;font:inherit;cursor:pointer}
button:hover{background:var(--btn-hover)}
.btn-cancel{display:inline-block;background:var(--card-bg);color:var(--fg);
            border:1px solid var(--input-bd);border-radius:6px;padding:7px 14px;
            font:inherit;cursor:pointer}
.btn-cancel:hover{background:var(--hover-bg);text-decoration:none}
.bar{height:8px;background:var(--bar-bg);border-radius:4px;overflow:hidden;min-width:60px}
.bar>i{display:block;height:100%;background:var(--bar-fg)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.pager{display:flex;gap:10px;align-items:center;margin:12px 0;flex-wrap:wrap}
pre{background:var(--pre-bg);border:1px solid var(--table-bd);border-radius:8px;padding:10px;
    overflow:auto;white-space:pre-wrap;word-break:break-word;
    font:15px/1.5 ui-monospace,Consolas,"Courier New",monospace}
.kv th{width:240px;background:var(--kv-th-bg);text-transform:none;letter-spacing:0}
.note{background:var(--note-bg);border:1px solid var(--note-bd);border-radius:8px;
      padding:10px 14px;color:var(--note-fg);margin:10px 0}
.scroll{overflow-x:auto}
table.wide{table-layout:auto;width:100%;min-width:0}
table.wide th,table.wide td,.wrap{overflow-wrap:anywhere;word-break:break-word}
/* ширины колонок закреплены, чтобы таблица не перекраивалась от новых строк */
table.wide th:nth-child(1){width:6.5%}
table.wide th:nth-child(2){width:7.5%}
table.wide th:nth-child(3){width:8%}
table.wide th:nth-child(4){width:5%}
table.wide th:nth-child(5){width:9%}
table.wide th:nth-child(6){width:4%}
table.wide th:nth-child(7){width:6.5%}
table.wide th:nth-child(8){width:3.5%}
table.wide th:nth-child(9){width:50%}
table.wide .c-from-name{overflow-wrap:normal;word-break:normal}
table.wide .c-id{white-space:nowrap}
table.wide .c-time{font-size:15px;line-height:1.35;white-space:nowrap}
table.wide .c-nw{white-space:nowrap}
.extra{color:var(--extra);font-size:15px}
details summary{cursor:pointer;color:var(--card-k);font-size:15px;margin-top:8px}
tr[data-from].hot td{background:var(--hot-bg)}
kbd{display:inline-block;border:1px solid var(--kbd-bd);border-bottom-width:2px;border-radius:4px;
    padding:0 6px;background:var(--kbd-bg);color:var(--kbd-fg);font:15px ui-monospace,Consolas,monospace}
.hint{margin:8px 0;color:var(--card-k)}
#fresh{display:none;background:var(--fresh-bg);border:1px solid var(--fresh-bd);color:var(--fresh-fg);
       padding:8px 12px;border-radius:8px;margin:0 0 14px}
"""

THEME_INIT = """
<script>
(function(){
  try{
    var t=localStorage.getItem('stations_theme');
    if(t==='light') document.documentElement.setAttribute('data-theme','light');
  }catch(e){}
})();
</script>
"""

JS = """
<script>
// Переключатель светлой и тёмной темы, выбор запоминается в localStorage.
(function(){
  var root=document.documentElement;
  var btn=document.getElementById('theme-btn');
  function label(){
    if(!btn) return;
    var light=root.getAttribute('data-theme')==='light';
    btn.textContent=light?'тёмная тема':'светлая тема';
    var hint=light?'Включить тёмную тему':'Включить светлую тему';
    btn.title=hint;
    btn.setAttribute('aria-label',hint);
  }
  if(btn){
    label();
    btn.addEventListener('click',function(){
      var light=root.getAttribute('data-theme')==='light';
      if(light) root.removeAttribute('data-theme');
      else root.setAttribute('data-theme','light');
      try{localStorage.setItem('stations_theme',light?'dark':'light');}catch(e){}
      label();
    });
  }
})();
</script>
<script>
// Автообновление: если в stations.csv появились новые строки, перезагрузить
// страницу с сохранением прокрутки. Пока пользователь заполняет фильтры или
// вкладка скрыта, показываем жёлтую плашку вместо перезагрузки.
(function(){
  var body=document.body||{};
  var _v=body.getAttribute?body.getAttribute('data-version'):null;
  var _rows=parseInt((body.getAttribute&&body.getAttribute('data-rows'))||'0',10)||0;
  var _grew=false, _dirty=false;
  function editing(){
    var a=document.activeElement;
    if(!a) return false;
    var t=a.tagName;
    return t==='INPUT'||t==='SELECT'||t==='TEXTAREA'||a.isContentEditable;
  }
  function busy(){ return editing()||_dirty; }
  function reloadNow(){
    try{sessionStorage.setItem('stations_scroll',String(window.scrollY||0));}catch(e){}
    location.reload();
  }
  function showFresh(){
    var box=document.getElementById('fresh');
    if(box) box.style.display='block';
  }
  document.querySelectorAll('form.filters input,form.filters select').forEach(function(el){
    el.addEventListener('input',function(){_dirty=true;});
    el.addEventListener('change',function(){_dirty=true;});
  });
  async function tick(){
    try{
      const r=await fetch('/api/version',{cache:'no-store'});
      const j=await r.json();
      if(_v===null){ _v=j.version; _rows=Number(j.rows)||0; return; }
      if(j.version!==_v){
        const grew=(Number(j.rows)||0)>_rows;
        _v=j.version; _rows=Number(j.rows)||0;
        _grew=grew;
        if(grew){
          if(!busy()&&!document.hidden){ reloadNow(); return; }
          showFresh();
        }else{
          showFresh();
        }
      }
    }catch(e){}
  }
  document.addEventListener('visibilitychange',function(){
    if(!document.hidden&&_grew){
      _grew=false;
      if(!busy()) reloadNow();
    }
  });
  (function(){
    try{
      const y=sessionStorage.getItem('stations_scroll');
      if(y===null) return;
      sessionStorage.removeItem('stations_scroll');
      const to=function(){ window.scrollTo(0,parseInt(y,10)||0); };
      if(document.readyState==='complete') to();
      else window.addEventListener('load',to);
    }catch(e){}
  })();
  tick(); setInterval(tick,5000);
})();
</script>
<script>
// Пробел над строкой узла - фильтр по этому узлу; Esc - сбросить фильтр.
(function(){
  let hot=null;
  function typing(el){
    const t=el && el.tagName;
    return t==='INPUT'||t==='SELECT'||t==='TEXTAREA'||(el&&el.isContentEditable);
  }
  function setHot(tr){
    if(tr===hot) return;
    if(hot) hot.classList.remove('hot');
    hot=tr;
    if(hot) hot.classList.add('hot');
  }
  document.addEventListener('mousemove',function(e){
    const tr=e.target&&e.target.closest?e.target.closest('tr[data-from]'):null;
    setHot(tr);
  });
  document.addEventListener('mouseout',function(e){
    if(!e.relatedTarget) setHot(null);
  });
  document.addEventListener('keydown',function(e){
    if(e.key==='Escape'||e.key==='Esc'){
      if(location.pathname==='/rows'&&location.search){
        e.preventDefault();
        location.href='/rows';
      }
      return;
    }
    if((e.key===' '||e.code==='Space')&&hot&&!typing(e.target)){
      const id=hot.getAttribute('data-from');
      if(id){
        e.preventDefault();
        location.href='/rows?from='+encodeURIComponent(id);
      }
    }
  });
})();
</script>
"""


def layout(title: str, body: str, store: Store) -> str:
    rows, st = store.get()
    info = f"{st.get('total', 0)} строк"
    if store.updated:
        info += f" · обновлено {store.updated}"
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} - stations.csv</title>
{THEME_INIT}<style>{CSS}</style></head>
<body data-version="{esc(store.version)}" data-rows="{len(rows)}">
<header>
  <span class="brand">stations.csv</span>
  <a href="/">сводка</a>
  <a href="/rows">пакеты</a>
  <a href="/download">скачать CSV</a>
  <span class="dim small">{esc(info)}</span>
  <button type="button" id="theme-btn" title="Включить светлую тему">светлая тема</button>
</header>
<main>
<div id="fresh">в stations.csv появились новые строки - <a href="">обновить страницу</a></div>
{body}
</main>
{JS}
</body></html>"""


def render_index(store: Store) -> str:
    rows, st = store.get()
    if not rows:
        msg = esc(store.error) if store.error else "файл пуст: пакетов пока нет"
        return layout("сводка", f'<div class="note">{msg}</div>', store)

    # На сводке узлы и каналы идут от самого свежего "последнего" пакета.
    nodes = sorted(st["nodes"].values(),
                   key=lambda n: (n["last"] or "", n["n"]), reverse=True)
    hashes = sorted(st["hashes"].values(),
                    key=lambda h: (h["last"] or "", h["n"]), reverse=True)
    cards = [
        ("пакетов", st["total"]),
        ("узлов", len(st["nodes"])),
        ("каналов", len(st["hashes"])),
        ("с текстом", st["with_text"]),
        ("зашифровано", st["encrypted"]),
        ("медиана SNR", "-" if st["med_snr"] is None else f"{st['med_snr']:.1f} дБ"),
    ]
    card_html = "".join(
        f'<div class="card"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div></div>'
        for k, v in cards)
    period = f'{esc(st["first"])} - {esc(st["last"])}' if st["first"] else "-"

    node_rows = "".join(
        f'<tr data-from="{esc(n["id"])}"><td><a href="/rows?from={quote(n["id"])}">{esc(n["name"] or n["id"])}</a>'
        f'<div class="dim mono small">{esc(n["id"])}</div></td>'
        f'<td class="mono">{esc(n["short"])}</td>'
        f'<td>{n["n"]}</td><td>{n["texts"]}</td>'
        f'<td class="{snr_class(n["med_snr"])}">{fmt_num(n["med_snr"])}</td>'
        f'<td class="small">{esc(n["top_port"])}</td>'
        f'<td class="small">{node_map_cell(n)}</td>'
        f'<td class="small" title="{esc(extra_title(n["extra_fields"]))}">'
        f'{esc(n["extra_summary"]) or "<span class=dim>-</span>"}</td>'
        f'<td class="mono small">{esc(n["last"])}</td></tr>'
        for n in nodes[:25])

    hash_rows = "".join(
        f'<tr><td class="mono"><a href="/rows?hash={quote(h["hash"])}">{esc(h["hash"])}</a></td>'
        f'<td>{h["n"]}</td><td>{len(h["nodes"])}</td><td>{h["texts"]}</td>'
        f'<td class="{snr_class(h["med_snr"])}">{fmt_num(h["med_snr"])}</td>'
        f'<td class="mono small">{fmt_freq(h["min_freq"], h["med_freq"], h["max_freq"])}</td>'
        f'<td class="mono small">{esc(h["last"])}</td></tr>'
        for h in hashes)

    port_max = max(st["ports"].values()) if st["ports"] else 1
    port_rows = "".join(
        f'<tr><td class="mono">{esc(p or "-")}</td><td>{n}</td>'
        f'<td><div class="bar"><i style="width:{100 * n / port_max:.1f}%"></i></div></td></tr>'
        for p, n in st["ports"].most_common(15))

    hours = sorted(st["hours"].items())[-24:]
    hmax = max((n for _, n in hours), default=1)
    hour_rows = "".join(
        f'<tr><td class="mono small">{esc(h)}</td><td>{n}</td>'
        f'<td><div class="bar"><i style="width:{100 * n / hmax:.1f}%"></i></div></td></tr>'
        for h, n in hours)

    edges = [(-99, -18), (-18, -15), (-15, -12), (-12, -9), (-9, -6), (-6, -3), (-3, 0), (0, 99)]
    snr_c = Counter()
    for s in st["snr_all"]:
        for lo, hi in edges:
            if lo <= s < hi:
                snr_c[f"{lo}..{hi}" if lo > -99 else f"<{hi}"] += 1
                break
    smax = max(snr_c.values()) if snr_c else 1
    snr_rows = "".join(
        f'<tr><td class="mono small">{esc(k)}</td><td>{v}</td>'
        f'<td><div class="bar"><i style="width:{100 * v / smax:.1f}%"></i></div></td></tr>'
        for k, v in snr_c.items())

    hops_rows = "".join(
        f'<tr><td class="mono"><a href="/rows?hops={k}">{k}</a></td><td>{v}</td></tr>'
        for k, v in sorted(st["hops"].items()))

    texts = st["texts"][-15:][::-1]
    text_rows = "".join(
        f'<tr><td class="mono small">{esc(r.get("time"))}</td>'
        f'<td><a href="/msg?{urlencode({"t": r.get("time", ""), "f": r.get("from_id", ""), "i": r.get("packet_id", "")})}">'
        f'{esc(r.get("from_name") or r.get("from_id"))}</a></td>'
        f'<td class="mono small">{esc(r.get("channel_hash"))}</td>'
        f'<td class="small wrap">{esc(r.get("text") or "")}</td></tr>'
        for r in texts)

    body = f"""
<h1>Сводка</h1>
<div class="note">Период: <span class="mono">{period}</span></div>
<div class="cards">{card_html}</div>

<h2>Узлы</h2>
<div class="hint small">Наведите мышь на строку узла и нажмите <kbd>Пробел</kbd> - пакеты этого узла.</div>
<div class="scroll"><table><tr><th>узел</th><th>short</th><th>пакетов</th><th>с текстом</th>
<th>медиана SNR, дБ</th><th>частый порт</th><th>карта</th>
<th>из extra_json (последнее)</th><th>последний</th></tr>{node_rows}</table></div>

<h2>Каналы</h2>
<table><tr><th>hash</th><th>пакетов</th><th>узлов</th><th>с текстом</th>
<th>медиана SNR, дБ</th><th>частота min / медиана / max, МГц</th><th>последний</th></tr>{hash_rows}</table>

<div class="grid2">
<div><h2>Порты</h2><table><tr><th>порт</th><th>пакетов</th><th></th></tr>{port_rows}</table></div>
<div><h2>Активность по часам (24)</h2><table><tr><th>час</th><th>пакетов</th><th></th></tr>{hour_rows}</table></div>
</div>

<div class="grid2">
<div><h2>SNR</h2><table><tr><th>дБ</th><th>пакетов</th><th></th></tr>{snr_rows}</table></div>
<div><h2>Прыжки</h2><table><tr><th>hops</th><th>пакетов</th></tr>{hops_rows}</table></div>
</div>

<h2>Последние сообщения с текстом</h2>
<table><tr><th>время</th><th>от</th><th>канал</th><th>текст</th></tr>{text_rows or '<tr><td colspan="4" class="dim">пока нет</td></tr>'}</table>
"""
    return layout("сводка", body, store)


SORTS = {
    "time": lambda r: r.get("time") or "",
    "snr": lambda r: num(r.get("snr_db")) if num(r.get("snr_db")) is not None else -999,
    "from": lambda r: r.get("from_id") or "",
    "port": lambda r: r.get("port") or "",
    "freq": lambda r: num(r.get("freq_mhz")) if num(r.get("freq_mhz")) is not None else 0,
    "hops": lambda r: int(r["hops"]) if (r.get("hops") or "").isdigit() else -1,
}


def param(params, name: str, default: str = "") -> str:
    """Первое значение параметра запроса."""
    return (params.get(name) or [default])[0]


def sort_order(params) -> tuple[str, bool]:
    """(колонка сортировки, по убыванию)."""
    sort = param(params, "sort", "time")
    return (sort if sort in SORTS else "time"), param(params, "dir", "desc") != "asc"


def filtered(rows, params, st=None) -> list[dict]:
    q = param(params, "q").strip().lower()
    frm = param(params, "from").strip()
    dst = param(params, "to").strip()
    ch = param(params, "hash").strip()
    port = param(params, "port").strip()
    txt = param(params, "text").strip()
    hop = param(params, "hops").strip()
    out = []
    for r in rows:
        if frm and r.get("from_id") != frm:
            continue
        if dst and (r.get("to_id") or "") != dst:
            continue
        if ch and (r.get("channel_hash") or "") != ch:
            continue
        if port and (r.get("port") or "") != port:
            continue
        if hop and (r.get("hops") or "") != hop:
            continue
        if txt == "yes" and (r.get("has_text") or "") != "yes":
            continue
        if txt == "no" and (r.get("has_text") or "") != "no":
            continue
        if q:
            parts = [str(r.get(k) or "") for k in
                     ("text", "from_name", "from_short", "from_id", "to_id", "to_name",
                      "packet_id", "extra_json", "port", "lat", "lon")]
            if st:
                parts.append(dest_label(r, st)[0])
            if q not in " ".join(parts).lower():
                continue
        out.append(r)
    return out


FILTER_KEYS = ("q", "from", "to", "hash", "port", "hops", "text")


def has_filters(params) -> bool:
    """Есть ли в запросе хотя бы один непустой фильтр (сортировка не в счёт)."""
    return any(param(params, k).strip() for k in FILTER_KEYS)


def filtered_csv(rows, params, st=None) -> bytes:
    """CSV только с найденными строками, в том же порядке, что и таблица."""
    found = filtered(rows, params, st)
    sort, desc = sort_order(params)
    found.sort(key=SORTS[sort], reverse=desc)
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(found)
    return buf.getvalue().encode("utf-8")


def render_rows(store: Store, params) -> str:
    rows, st = store.get()
    if not rows:
        msg = esc(store.error) if store.error else "файл пуст: пакетов пока нет"
        return layout("пакеты", f'<div class="note">{msg}</div>', store)

    def sel(name: str, value: str) -> str:
        return " selected" if param(params, name) == value else ""

    q = param(params, "q")
    sort, desc = sort_order(params)
    try:
        page = max(1, int(param(params, "page", "1")))
    except ValueError:
        page = 1
    try:
        per = min(500, max(20, int(param(params, "per", "100"))))
    except ValueError:
        per = 100

    found = filtered(rows, params, st)
    found.sort(key=SORTS[sort], reverse=desc)
    pages = max(1, (len(found) + per - 1) // per)
    page = min(page, pages)
    chunk = found[(page - 1) * per: page * per]

    node_opts = "".join(
        f'<option value="{esc(n["id"])}"{sel("from", n["id"])}>'
        f'{esc(n["name"] or n["id"])} ({esc(n["id"])})</option>'
        for n in sorted(st["nodes"].values(), key=lambda n: -n["n"]))
    to_counts = Counter((r.get("to_id") or "") for r in rows)

    def to_label(tid: str) -> str:
        if not tid:
            return "(не указан)"
        if tid in ("^all", "ffffffff"):
            return "всем"
        name, _ = dest_label({"to_id": tid, "to_name": ""}, st)
        return f"{name} ({tid})" if name and name != tid else tid

    to_opts = "".join(
        f'<option value="{esc(tid)}"{sel("to", tid)}>{esc(to_label(tid))} ({n})</option>'
        for tid, n in to_counts.most_common())
    hash_opts = "".join(
        f'<option value="{esc(h["hash"])}"{sel("hash", h["hash"])}>{esc(h["hash"])} ({h["n"]})</option>'
        for h in sorted(st["hashes"].values(), key=lambda h: -h["n"]))
    port_opts = "".join(
        f'<option value="{esc(p)}"{sel("port", p)}>{esc(p)} ({n})</option>'
        for p, n in st["ports"].most_common())
    hop_opts = "".join(
        f'<option value="{h}"{sel("hops", str(h))}>{h}{" - напрямую" if h == 0 else ""}'
        f' ({st["hops"][h]})</option>'
        for h in sorted(st["hops"]))

    def link(extra: dict) -> str:
        qs = {k: v[0] for k, v in params.items() if k not in extra and v and v[0]}
        qs.update(extra)
        return "/rows?" + urlencode(qs)

    def sort_link(key: str) -> str:
        d = "asc" if (sort == key and desc) else "desc"
        return link({"sort": key, "dir": d, "page": "1"})

    def arrow(key: str) -> str:
        if sort != key:
            return ""
        return " ↑" if not desc else " ↓"

    body_rows = []
    for r in chunk:
        snr = num(r.get("snr_db"))
        frm_id = r.get("from_id") or ""
        who = esc(r.get("from_name") or r.get("from_short") or frm_id or "?")
        node = st["nodes"].get(frm_id)
        from_map = ""
        if node:
            u = maps_url(node.get("lat"), node.get("lon"), 12)
            if u:
                from_map = (f' · <a href="{esc(u)}" target="_blank" rel="noopener" '
                            f'title="последняя позиция узла">карта</a>')
        d_name, d_id = dest_label(r, st)
        dest_cell = esc(d_name)
        if d_id:
            dest_cell += f'<div class="dim mono small">{esc(d_id)}</div>'

        raw_extra = r.get("extra_json") or ""
        ex = extra_compact(raw_extra)
        pos_link = ""
        lat_s, lon_s = r.get("lat") or "", r.get("lon") or ""
        mu = maps_url(lat_s, lon_s, 12)
        if mu:
            pos_link = (f'<a href="{esc(mu)}" target="_blank" rel="noopener">'
                        f'📍 {esc(lat_s)}, {esc(lon_s)}</a>')
        extra_cell = ""
        if pos_link:
            extra_cell += pos_link
            if ex:
                extra_cell += " · "
        if ex:
            extra_cell += f'<span class="extra">{esc(ex)}</span>'

        text_full = (r.get("text") or "").strip()
        content_parts = []
        if text_full:
            content_parts.append(f'<div>{esc(text_full)}</div>')
        if extra_cell:
            cls = "small" if text_full else "extra"
            content_parts.append(f'<div class="{cls}">{extra_cell}</div>')
        content_cell = "".join(content_parts) or '<span class="dim">-</span>'

        time_raw = r.get("time") or ""
        if " " in time_raw:
            t_date, t_clock = time_raw.split(" ", 1)
            time_cell = f'<div>{esc(t_date)}</div><div>{esc(t_clock)}</div>'
        else:
            time_cell = esc(time_raw)

        body_rows.append(
            f'<tr data-from="{esc(frm_id)}">'
            f'<td class="c-time mono">{time_cell}</td>'
            f'<td><a class="c-from-name" href="/msg?{urlencode({"t": r.get("time", ""), "f": frm_id, "i": r.get("packet_id", "")})}">'
            f'{who}</a><div class="dim mono small"><span class="c-id">{esc(frm_id)}</span>{from_map}</div></td>'
            f'<td class="small">{dest_cell}</td>'
            f'<td class="c-nw mono small">{esc(r.get("channel_hash"))}</td>'
            f'<td class="c-nw small">{esc(r.get("port"))}</td>'
            f'<td class="c-nw {snr_class(snr)}">{"" if snr is None else f"{snr:+.1f}"}</td>'
            f'<td class="c-nw mono small">{esc(r.get("freq_mhz"))}</td>'
            f'<td class="c-nw mono small">{esc(r.get("hops"))}</td>'
            f'<td class="small">{content_cell}</td>'
            f'</tr>')

    form = f"""
<form class="filters" method="get" action="/rows">
  <label class="f f-q">поиск<input type="search" name="q" value="{esc(q)}" placeholder="текст, имя, id, кому, extra_json"></label>
  <label class="f f-from">узел<select name="from"><option value="">все</option>{node_opts}</select></label>
  <label class="f f-to">кому<select name="to"><option value="">все</option>{to_opts}</select></label>
  <label class="f f-hash">канал<select name="hash"><option value="">все</option>{hash_opts}</select></label>
  <label class="f f-port">порт<select name="port"><option value="">все</option>{port_opts}</select></label>
  <label class="f f-hops">hops<select name="hops"><option value="">все</option>{hop_opts}</select></label>
  <label class="f f-sort">сортировка<select name="sort">
    {"".join(f'<option value="{k}"{sel("sort", k)}>{k}</option>' for k in SORTS)}</select></label>
  <label class="f f-dir">порядок<select name="dir">
    <option value="desc"{sel("dir", "desc")}>по убыванию</option>
    <option value="asc"{sel("dir", "asc")}>по возрастанию</option></select></label>
  <label class="f f-per">на странице<select name="per">
    {"".join(f'<option value="{n}"{sel("per", str(n))}>{n}</option>' for n in (50, 100, 200, 500))}</select></label>
  <button type="submit">показать</button>
  <button type="submit" formaction="/download" title="Скачать все найденные строки в CSV">скачать найденное</button>
  <a class="btn-cancel" href="/rows" title="Сбросить фильтры">отмена</a>
</form>
"""

    pager = f"""
<div class="pager small">
  <span>найдено {len(found)} {plural(len(found), "пакет", "пакета", "пакетов")},
        страница {page} из {pages}</span>
  {f'<a href="{esc(link({"page": "1"}))}">в начало</a>' if page > 1 else ""}
  {f'<a href="{esc(link({"page": str(page - 1)}))}">← назад</a>' if page > 1 else ""}
  {f'<a href="{esc(link({"page": str(page + 1)}))}">вперёд →</a>' if page < pages else ""}
  {f'<a href="{esc(link({"page": str(pages)}))}">в конец</a>' if page < pages else ""}
</div>"""

    table = f"""
<div class="scroll">
<table class="wide">
<tr>
  <th class="c-nw"><a href="{esc(sort_link("time"))}">время{arrow("time")}</a></th>
  <th><a href="{esc(sort_link("from"))}">от{arrow("from")}</a></th>
  <th>кому (<span class="dim">to_name</span>)</th>
  <th class="c-nw">канал</th>
  <th class="c-nw"><a href="{esc(sort_link("port"))}">порт{arrow("port")}</a></th>
  <th class="c-nw"><a href="{esc(sort_link("snr"))}">SNR{arrow("snr")}</a></th>
  <th class="c-nw"><a href="{esc(sort_link("freq"))}">МГц{arrow("freq")}</a></th>
  <th class="c-nw"><a href="{esc(sort_link("hops"))}">hops{arrow("hops")}</a></th>
  <th>содержимое</th>
</tr>
{''.join(body_rows) or '<tr><td colspan="9" class="dim">ничего не найдено</td></tr>'}
</table>
</div>
"""
    hint = ('<div class="hint small">Наведите мышь на строку и нажмите '
            '<kbd>Пробел</kbd> - фильтр по узлу-отправителю; '
            '<kbd>Esc</kbd> - сбросить фильтр.</div>')
    return layout("пакеты", "<h1>Пакеты</h1>" + form + hint + pager + table + pager, store)


def render_msg(store: Store, params) -> str:
    rows, st = store.get()
    t = param(params, "t")
    frm = param(params, "f")
    pid = param(params, "i")
    row = next((r for r in rows
                if r.get("time") == t and r.get("from_id") == frm and r.get("packet_id") == pid), None)
    if row is None:
        body = ('<div class="note">Такого пакета уже нет в stations.csv '
                '(файл обновился или строку удалили). <a href="/rows">к списку</a></div>')
        return layout("пакет не найден", body, store)

    raw_extra = row.get("extra_json") or ""
    extra_html = extra_table(raw_extra)
    extra_raw_html = raw_extra_block(raw_extra)
    extra_n = len(extra_items(raw_extra))

    snr = num(row.get("snr_db"))
    has = (row.get("has_text") or "") == "yes"
    snr_text = "-" if snr is None else f"{snr:+.1f} дБ"

    dest_name, dest_id = dest_label(row, st)
    dest_card = esc(dest_name)
    if dest_id:
        dest_card += f'<div class="dim mono small">{esc(dest_id)}</div>'

    # карта: координаты самого пакета, иначе последняя позиция отправителя
    lat_s, lon_s = (row.get("lat") or "").strip(), (row.get("lon") or "").strip()
    map_note = "координаты пакета" if (lat_s and lon_s) else ""
    if not (lat_s and lon_s):
        node = st.get("nodes", {}).get(row.get("from_id") or "")
        if node and node.get("lat") and node.get("lon"):
            lat_s, lon_s = node["lat"], node["lon"]
            map_note = "последняя позиция узла"
    map_html = map_links_html(lat_s, lon_s, 12, map_note)

    kv_parts = []
    for k in FIELDS:
        if k in ("extra_json", "text"):
            continue
        val = row.get(k)
        if k == "to_name" and not (val or "").strip():
            name, _did = dest_label(row, st)
            if name and name not in ("всем", row.get("to_id")):
                cell = f'{esc(name)} <span class="dim">(имя узла по to_id)</span>'
            else:
                cell = '<span class="dim">(пусто)</span>'
        else:
            cell = esc(val) or '<span class="dim">(пусто)</span>'
        kv_parts.append((k, cell))
    kv = "".join(
        f'<tr><th class="mono">{esc(k)}</th><td class="mono">{cell}</td></tr>'
        for k, cell in kv_parts)

    text_html = ""
    if row.get("text"):
        text_html = f'<h2>Текст</h2><pre>{esc(row.get("text"))}</pre>'

    to_link = ""
    to_id = (row.get("to_id") or "").strip()
    if to_id and to_id not in ("^all", "ffffffff"):
        to_link = f' · <a href="/rows?to={quote(to_id)}">пакеты этому адресату</a>'

    body = f"""
<h1>Пакет <span class="mono small dim">{esc(row.get("packet_id"))}</span></h1>
<div class="cards">
  <div class="card"><div class="k">время</div><div class="v small mono">{esc(row.get("time"))}</div></div>
  <div class="card"><div class="k">SNR</div><div class="v {snr_class(snr)}">{snr_text}</div></div>
  <div class="card"><div class="k">частота</div><div class="v small mono">{esc(row.get("freq_mhz"))} МГц</div></div>
  <div class="card"><div class="k">канал</div><div class="v small mono">{esc(row.get("channel_hash"))}</div></div>
  <div class="card"><div class="k">текст</div><div class="v"><span class="badge {"yes" if has else "no"}">{"да" if has else "нет"}</span></div></div>
  <div class="card"><div class="k">кому (to_name)</div><div class="v small">{dest_card}</div></div>
  <div class="card"><div class="k">extra_json</div><div class="v small">{extra_n} {"поле" if extra_n == 1 else ("поля" if 2 <= extra_n <= 4 else "полей")}</div></div>
</div>
{text_html}
<h2>Поля</h2>
<table class="kv">{kv}</table>
<h2>extra_json <span class="dim small">({extra_n})</span></h2>
{extra_html}
{extra_raw_html}
<p class="small">
  <a href="/rows?from={quote(row.get("from_id") or "")}">все пакеты этого узла</a>{to_link}{f' · {map_html}' if map_html else ''}
</p>
"""
    return layout("пакет", body, store)


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "stations-web/1.0"

    def log_message(self, fmt, *args):      # в лог - одной строкой
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code: int, body: bytes, ctype: str, extra=None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, text: str, code: int = 200) -> None:
        self._send(code, text.encode("utf-8"), "text/html; charset=utf-8")

    def _auth_ok(self) -> bool:
        srv = self.server
        if not srv.password:
            return True
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                user, _, pwd = base64.b64decode(hdr[6:]).decode("utf-8").partition(":")
            except Exception:
                user = pwd = ""
            # сравнение за постоянное время; & вместо and, чтобы проверялись оба поля
            if (hmac.compare_digest(user.encode(), srv.user.encode())
                    & hmac.compare_digest(pwd.encode(), srv.password.encode())):
                return True
        self._send(401, "нужна авторизация\n".encode("utf-8"), "text/plain; charset=utf-8",
                   {"WWW-Authenticate": 'Basic realm="stations.csv"'})
        return False

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._auth_ok():
            return
        u = urlparse(self.path)
        params = parse_qs(u.query)
        store = self.server.store
        try:
            if u.path in ("/", "/index.html"):
                self._html(render_index(store))
            elif u.path == "/rows":
                self._html(render_rows(store, params))
            elif u.path == "/msg":
                self._html(render_msg(store, params))
            elif u.path == "/api/version":
                rows, st = store.get()
                body = json.dumps({
                    "version": store.version,
                    "rows": len(rows),
                    "updated": store.updated,
                    "error": store.error,
                }, ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            elif u.path == "/api/stats":
                rows, st = store.get()
                data = {
                    "total": st.get("total", 0),
                    "nodes": {k: {"name": v["name"], "short": v["short"], "n": v["n"],
                                  "texts": v["texts"], "med_snr": v["med_snr"],
                                  "last": v["last"], "lat": v.get("lat", ""),
                                  "lon": v.get("lon", ""),
                                  "extra_json": v.get("extra_fields", {})}
                              for k, v in st.get("nodes", {}).items()},
                    "hashes": {k: {"n": v["n"], "texts": v["texts"],
                                   "nodes": len(v["nodes"]), "med_snr": v["med_snr"],
                                   "med_freq": v["med_freq"]}
                               for k, v in st.get("hashes", {}).items()},
                    "ports": dict(st.get("ports", {})),
                    "with_text": st.get("with_text", 0),
                    "encrypted": st.get("encrypted", 0),
                    "first": st.get("first", ""),
                    "last": st.get("last", ""),
                }
                self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            elif u.path == "/download":
                rows, st = store.get()
                if has_filters(params):
                    data = filtered_csv(rows, params, st)
                    name = "stations_filtered.csv"
                else:
                    try:
                        with open(store.path, "rb") as f:
                            data = f.read()
                    except OSError as exc:
                        self._html(f'<div class="note">не читается файл: {esc(exc)}</div>', 404)
                        return
                    name = "stations.csv"
                self._send(200, data, "text/csv; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="%s"' % name})
            elif u.path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._html('<div class="note">страница не найдена. '
                           '<a href="/">на сводку</a></div>', 404)
        except BrokenPipeError:
            pass
        except Exception as exc:            # noqa: BLE001 - сервер не должен падать
            import traceback
            traceback.print_exc()
            self._html(f'<div class="note">ошибка: {esc(exc)}</div>', 500)


def main() -> int:
    ap = argparse.ArgumentParser(description="веб-просмотр stations.csv")
    ap.add_argument("--csv", default="stations.csv")
    ap.add_argument("--host", default=os.environ.get("WEB_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("WEB_PORT", "10104")))
    ap.add_argument("--user", default=os.environ.get("WEB_USER", ""))
    ap.add_argument("--password", default=os.environ.get("WEB_PASS", ""))
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    srv.store = Store(os.path.abspath(args.csv))
    srv.user = args.user
    srv.password = args.password
    if args.password and not args.user:
        srv.user = "admin"

    print(f"stations.csv: {srv.store.path}", flush=True)
    print(f"слушаю http://{args.host}:{args.port}/"
          + ("  (Basic-авторизация)" if srv.password else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nостановлен", flush=True)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

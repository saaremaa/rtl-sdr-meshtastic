#!/usr/bin/env python3
"""
Мост: pacotes.jsonl (вывод meshtastic-rtlsdr-decoder) -> stations.csv

Декодер (concaki/meshtastic-rtlsdr-decoder) пишет каждую пойманную
Meshtastic-передачу в JSONL. Этот скрипт вытаскивает из него станции
(NodeID, имена из NODEINFO, SNR, частоту, текст/позицию) и дописывает
в человекочитаемый CSV. Дубликаты и ретрансляции отсеиваются по
(from_id, packet_id), поэтому можно запускать повторно без мусора.

В CSV узлы пишутся без '!' (1234abcd), а колонка has_text = yes, если
в пакете был текст сообщения (иначе no: телеметрия, позиция, шифр).

Фильтр (что вообще писать в CSV) задаётся каналами, узлами, SNR или
полосой частот - чтобы чужие сети не засоряли таблицу.

Примеры:
  python3 stations_csv.py                        # следит за pacotes.jsonl
  python3 stations_csv.py --once                 # разобрать файл и выйти
  python3 stations_csv.py --jsonl pacotes.jsonl --csv stations.csv

  # не писать чужой приватный канал (hash 0xf5) и его второй канал (0x1e)
  python3 stations_csv.py --exclude-hash f5 --exclude-hash 1e
  # оставить только публичный LongFast (hash 0x08)
  python3 stations_csv.py --hash 08
  # не писать конкретный узел
  python3 stations_csv.py --exclude-id '!xxxxxxxx'
  # отрезать всё, что ниже 869.0 МГц (чужая сеть на 868.965)
  python3 stations_csv.py --freq-min 869.0 --freq-max 869.2

  # почистить уже накопленный stations.csv тем же фильтром (с бэкапом)
  python3 stations_csv.py --prune --exclude-hash f5 --exclude-hash 1e
  # или заново собрать CSV из pacotes.jsonl
  python3 stations_csv.py --rebuild --exclude-hash f5
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import shutil
import sys
import time
from datetime import datetime

FIELDS = [
    "time", "from_id", "from_name", "from_short", "to_id", "to_name",
    "packet_id", "port", "encrypted", "channel_hash", "snr_db", "freq_mhz", "toa_ms",
    "hops", "hop_start", "hop_limit",
    "text", "has_text", "lat", "lon", "extra_json",
]


def bare_id(value) -> str:
    """'!f4b9814c' -> 'f4b9814c'. Служебные ('^all', '') не трогаем."""
    s = str(value or "")
    return s[1:] if s.startswith("!") else s


def text_flag(text) -> str:
    """Признак для колонки has_text: yes, если в пакете есть текст."""
    return "yes" if str(text or "").strip() else "no"


def migrate_row(row: dict) -> dict:
    """Строка старого CSV -> строка с колонками FIELDS.

    Новые правила колонок: from_id/to_id без '!', has_text считается по text.
    """
    out = {k: (row.get(k) if row.get(k) is not None else "") for k in FIELDS}
    out["from_id"] = bare_id(out["from_id"])
    out["to_id"] = bare_id(out["to_id"])
    if not str(out["has_text"]).strip():
        out["has_text"] = text_flag(out["text"])
    return out


def plural(n: int, one: str, few: str, many: str) -> str:
    """Русское склонение: 1 пакет, 2 пакета, 5 пакетов."""
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def parse_hash(text: str) -> int:
    """'08' / '0x08' / 'f5' -> 8 / 245."""
    s = str(text).strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    try:
        value = int(s, 16)
    except ValueError:
        raise argparse.ArgumentTypeError(f"это не хэш канала: {text!r} (нужно 08, 0x08, f5 ...)") from None
    if not 0 <= value <= 0xFF:
        raise argparse.ArgumentTypeError(f"хэш канала вне 0..ff: {text!r}")
    return value


class Filter:
    """Какие пакеты писать в CSV. Пустой фильтр пропускает всё."""

    def __init__(self, hashes=None, exclude_hashes=None, only_ids=None,
                 exclude_ids=None, min_snr=None, max_snr=None,
                 freq_min=None, freq_max=None):
        self.hashes = set(hashes or ())
        self.exclude_hashes = set(exclude_hashes or ())
        self.only_ids = {bare_id(x) for x in only_ids or ()}
        self.exclude_ids = {bare_id(x) for x in exclude_ids or ()}
        self.min_snr = min_snr
        self.max_snr = max_snr
        self.freq_min = freq_min          # МГц, настоящая частота
        self.freq_max = freq_max

    @property
    def active(self) -> bool:
        return bool(self.hashes or self.exclude_hashes or self.only_ids
                    or self.exclude_ids or self.min_snr is not None
                    or self.max_snr is not None or self.freq_min is not None
                    or self.freq_max is not None)

    def reject(self, frm: str, channel_hash, snr_db, freq_hz) -> str | None:
        """Причина отбраковки или None, если пакет нужен."""
        frm = bare_id(frm)          # в CSV и в --only-id формат без '!'
        if self.only_ids and frm not in self.only_ids:
            return f"узел {frm} не в списке --only-id"
        if frm in self.exclude_ids:
            return f"узел {frm} в --exclude-id"
        if channel_hash is not None:
            if self.hashes and channel_hash not in self.hashes:
                return f"канал 0x{channel_hash:02x} не в --hash"
            if channel_hash in self.exclude_hashes:
                return f"канал 0x{channel_hash:02x} в --exclude-hash"
        elif self.hashes:
            return "канал неизвестен, а задан --hash"
        if isinstance(snr_db, (int, float)):
            if self.min_snr is not None and snr_db < self.min_snr:
                return f"SNR {snr_db:.1f} дБ слабее --min-snr {self.min_snr:g}"
            if self.max_snr is not None and snr_db > self.max_snr:
                return f"SNR {snr_db:.1f} дБ сильнее --max-snr {self.max_snr:g}"
        if isinstance(freq_hz, (int, float)):
            mhz = freq_hz / 1e6
            if self.freq_min is not None and mhz < self.freq_min:
                return f"частота {mhz:.4f} МГц ниже --freq-min {self.freq_min:g}"
            if self.freq_max is not None and mhz > self.freq_max:
                return f"частота {mhz:.4f} МГц выше --freq-max {self.freq_max:g}"
        return None

    def describe(self) -> str:
        parts = []
        if self.hashes:
            parts.append("только каналы " + ", ".join(f"0x{h:02x}" for h in sorted(self.hashes)))
        if self.exclude_hashes:
            parts.append("без каналов " + ", ".join(f"0x{h:02x}" for h in sorted(self.exclude_hashes)))
        if self.only_ids:
            parts.append("только узлы " + ", ".join(sorted(self.only_ids)))
        if self.exclude_ids:
            parts.append("без узлов " + ", ".join(sorted(self.exclude_ids)))
        if self.min_snr is not None:
            parts.append(f"SNR >= {self.min_snr:g} дБ")
        if self.max_snr is not None:
            parts.append(f"SNR <= {self.max_snr:g} дБ")
        if self.freq_min is not None:
            parts.append(f"частота >= {self.freq_min:g} МГц")
        if self.freq_max is not None:
            parts.append(f"частота <= {self.freq_max:g} МГц")
        return "; ".join(parts) if parts else "нет (пишем всё)"


def backup_path(path: str) -> str:
    """Имя бэкапа, который не затрёт предыдущие."""
    return f"{path}.{datetime.now():%Y%m%d-%H%M%S}.bak"


def load_names(csv_path: str) -> dict[str, tuple[str, str]]:
    """Достаёт уже известные имена из существующего CSV."""
    names: dict[str, tuple[str, str]] = {}
    if not os.path.exists(csv_path):
        return names
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            nid = bare_id(row.get("from_id"))
            if nid and (row.get("from_name") or row.get("from_short")):
                names[nid] = (row.get("from_name") or "", row.get("from_short") or "")
    return names


def load_seen(csv_path: str) -> set[tuple[str, str]]:
    """Ключи (from_id, packet_id), уже записанные в CSV."""
    seen: set[tuple[str, str]] = set()
    if not os.path.exists(csv_path):
        return seen
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("from_id"):
                seen.add((bare_id(row["from_id"]), row.get("packet_id") or ""))
    return seen


def open_csv(path: str):
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    if not new:
        # старый CSV мог быть записан с другим набором колонок - переносим его
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames or []
            rows = list(reader) if header != FIELDS else None
        if rows is not None:
            bak = backup_path(path)
            shutil.copy2(path, bak)
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=FIELDS)
                w.writeheader()
                for row in rows:
                    w.writerow(migrate_row(row))
            print(f"{path}: старый набор колонок -> новый (ID без '!', has_text), "
                  f"строк {len(rows)}, бэкап {bak}", flush=True)
    f = open(path, "a", newline="", encoding="utf-8")
    w = csv.DictWriter(f, fieldnames=FIELDS)
    if new:
        w.writeheader()
        f.flush()
    return f, w


def handle(obj: dict, names, seen, f, w, ppm: float = 0.0,
           filt: Filter | None = None) -> tuple[bool, str]:
    """Разбирает одну запись.

    Возвращает (записано_в_CSV, причина_отказа). Причина пустая, если запись
    не про Meshtastic (мусор) - такие молча пропускаем.
    """
    mesh = obj.get("mesh")
    if not mesh:
        return False, ""

    frm = bare_id(str(mesh.get("de") or ""))
    pid = str(mesh.get("id") or "")
    if not frm or not pid:
        return False, ""

    conteudo = obj.get("conteudo") or {}
    campos = conteudo.get("campos") or {}

    # NODEINFO: запоминаем имена узлов (даже если сам пакет отфильтруем)
    if conteudo.get("porta") == "NODEINFO_APP":
        ln = str(campos.get("long_name") or "")
        sn = str(campos.get("short_name") or "")
        if ln or sn:
            names[frm] = (ln, sn)

    rf = obj.get("rf") or {}
    # декодер не знает про коррекцию `rtl_sdr -p`: его freq_hz смещён на ppm.
    # Снимаем это смещение, чтобы в CSV была настоящая частота в эфире.
    freq_hz = rf.get("freq_hz")
    if isinstance(freq_hz, (int, float)) and ppm:
        freq_hz = freq_hz * (1.0 - ppm * 1e-6)

    ch = mesh.get("canal_hash")
    channel_hash = ch if isinstance(ch, int) else None
    snr_db = rf.get("snr_db")

    # фильтр - до записи и до `seen`, чтобы отбракованное не мешало потом
    if filt is not None:
        reason = filt.reject(frm, channel_hash, snr_db, freq_hz)
        if reason:
            return False, reason

    key = (frm, pid)
    if key in seen:
        return False, ""
    seen.add(key)

    lat = campos.get("latitude_i")
    lon = campos.get("longitude_i")
    lat = lat / 1e7 if isinstance(lat, (int, float)) else ""
    lon = lon / 1e7 if isinstance(lon, (int, float)) else ""

    hop_start = mesh.get("hop_start")
    hop_limit = mesh.get("hop_limit")
    hops = (hop_start - hop_limit) if isinstance(hop_start, int) and isinstance(hop_limit, int) and hop_start else ""

    unix = obj.get("unix")
    ts = (datetime.fromtimestamp(float(unix)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
          if isinstance(unix, (int, float)) else str(obj.get("hora") or ""))

    extra = {k: v for k, v in campos.items()
             if k not in ("long_name", "short_name", "latitude_i", "longitude_i")}

    ln, sn = names.get(frm, ("", ""))
    dst = bare_id(mesh.get("para") or "")
    to_name = names.get(dst, ("", ""))[0]

    # нет conteudo -> пакет не расшифрован (нет ключа канала)
    encrypted = "no" if conteudo else "yes"
    text = (conteudo.get("texto") or "").replace("\n", " ").strip()

    w.writerow({
        "time": ts,
        "from_id": frm,
        "from_name": ln,
        "from_short": sn,
        "to_id": dst,
        "to_name": to_name,
        "packet_id": pid,
        "port": conteudo.get("porta") or "",
        "encrypted": encrypted,
        "channel_hash": f"0x{channel_hash:02x}" if channel_hash is not None else "",
        "snr_db": snr_db if snr_db is not None else "",
        "freq_mhz": f"{freq_hz / 1e6:.6f}" if isinstance(freq_hz, (int, float)) else "",
        "toa_ms": rf.get("toa_ms", ""),
        "hops": hops,
        "hop_start": hop_start if hop_start is not None else "",
        "hop_limit": hop_limit if hop_limit is not None else "",
        "text": text,
        "has_text": text_flag(text),
        "lat": lat,
        "lon": lon,
        "extra_json": json.dumps(extra, ensure_ascii=False) if extra else "",
    })
    f.flush()
    return True, ""


def describe(obj: dict, names) -> str:
    """Одна читаемая строка на пакет (английский, без португальского)."""
    mesh = obj.get("mesh") or {}
    rf = obj.get("rf") or {}
    conteudo = obj.get("conteudo") or {}
    campos = conteudo.get("campos") or {}

    hora = str(obj.get("hora") or "").strip()
    frm = bare_id(mesh.get("de") or "?")
    ln, sn = names.get(frm, ("", ""))
    who = frm + (f' "{ln}"' if ln else (f' "{sn}"' if sn else ""))

    snr = rf.get("snr_db")
    snr_s = f"{snr:+5.1f} dB" if isinstance(snr, (int, float)) else "  ?.? dB"

    porta = conteudo.get("porta")
    if porta:
        what = porta
        detail = ""
        if conteudo.get("texto"):
            detail = '  "' + str(conteudo["texto"]).replace("\n", " ").strip() + '"'
        lat, lon = campos.get("latitude_i"), campos.get("longitude_i")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            detail = f"  {lat / 1e7:.5f},{lon / 1e7:.5f}"
        elif porta == "TELEMETRY_APP":
            dm = campos.get("device_metrics") or {}
            b = dm.get("battery_level")
            if isinstance(b, (int, float)):
                detail = "  battery: " + ("powered" if b > 100 else f"{int(b)}%")
    else:
        what = "ENCRYPTED"
        ch = mesh.get("canal_hash")
        detail = f"  ch=0x{ch:02x}" if isinstance(ch, int) else "  ch=?"
        if mesh.get("repeticao"):
            detail += "  (relay)"

    return f"{hora:<12} {who:<30} {what:<18} {snr_s}{detail}"


def prune_csv(path: str, filt: Filter) -> tuple[int, int] | None:
    """Оставляет в готовом CSV только строки, проходящие фильтр.

    Нужно, чтобы почистить уже накопленную таблицу, не дожидаясь новых
    пакетов. Старый файл сохраняется рядом с меткой времени. Подмена файла
    безопасна и на ходу: мост замечает новый inode и переоткрывает CSV.
    """
    if not os.path.exists(path):
        print(f"нет файла {path}", file=sys.stderr)
        return None
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        old_header = reader.fieldnames or []
        raw_rows = list(reader)
    # привести старые строки к новым колонкам (from_id без '!', has_text) заодно
    rows = [migrate_row(row) for row in raw_rows]
    changed = old_header != FIELDS or any(
        {k: (r.get(k) if r.get(k) is not None else "") for k in FIELDS} != m
        for r, m in zip(raw_rows, rows)
    )

    kept, dropped = [], collections.Counter()
    for row in rows:
        ch = (row.get("channel_hash") or "").strip()
        try:
            channel_hash = parse_hash(ch) if ch else None
        except argparse.ArgumentTypeError:
            channel_hash = None
        try:
            snr_db = float(row["snr_db"]) if row.get("snr_db") else None
        except ValueError:
            snr_db = None
        try:
            freq_hz = float(row["freq_mhz"]) * 1e6 if row.get("freq_mhz") else None
        except ValueError:
            freq_hz = None

        reason = filt.reject(row.get("from_id") or "", channel_hash, snr_db, freq_hz)
        if reason:
            dropped[reason] += 1
        else:
            kept.append(row)

    if len(kept) == len(rows) and not changed:
        print(f"{path}: фильтр ничего не меняет (строк: {len(rows)})")
        return len(rows), len(rows)

    bak = backup_path(path)
    shutil.copy2(path, bak)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(kept)
    try:
        os.replace(tmp, path)
    except OSError as exc:
        # на Windows открытый мостом файл подменить нельзя (на Linux можно)
        os.remove(tmp)
        print(f"не смог подменить {path}: {exc}", file=sys.stderr)
        print("останови мост и повтори:  ./stop_all.sh  (или pkill -f stations_csv.py)",
              file=sys.stderr)
        return None

    n_drop = len(rows) - len(kept)
    print(f"{path}: оставлено {len(kept)} из {len(rows)}, "
          f"убрано {n_drop} {plural(n_drop, 'строка', 'строки', 'строк')}")
    for reason, n in dropped.most_common():
        print(f"  {n:5d}  {reason}")
    print(f"бэкап прежнего файла: {bak}")
    return len(rows), len(kept)


def main() -> int:
    ap = argparse.ArgumentParser(description="pacotes.jsonl -> stations.csv")
    ap.add_argument("--jsonl", default="pacotes.jsonl")
    ap.add_argument("--csv", default="stations.csv")
    ap.add_argument("--once", action="store_true", help="разобрать и выйти")
    ap.add_argument("--ppm", type=float, default=0.0,
                    help="коррекция кварца донгла, как в rtl_sdr -p (частоты в CSV станут настоящими)")

    flt = ap.add_argument_group("фильтр (что писать в CSV)")
    flt.add_argument("--hash", type=parse_hash, action="append", metavar="HH",
                     help="писать только эти каналы: 08, 0x08 (можно несколько)")
    flt.add_argument("--exclude-hash", type=parse_hash, action="append", metavar="HH",
                     help="не писать эти каналы: f5, 0x1e (можно несколько)")
    flt.add_argument("--only-id", action="append", metavar="ID",
                     help="писать только эти узлы (с '!' или без, можно несколько)")
    flt.add_argument("--exclude-id", action="append", metavar="ID",
                     help="не писать эти узлы (с '!' или без, можно несколько)")
    flt.add_argument("--min-snr", type=float, metavar="DB",
                     help="не писать пакеты слабее DB дБ")
    flt.add_argument("--max-snr", type=float, metavar="DB",
                     help="не писать пакеты сильнее DB дБ")
    flt.add_argument("--freq-min", type=float, metavar="MHZ",
                     help="не писать пакеты ниже MHZ (настоящая частота)")
    flt.add_argument("--freq-max", type=float, metavar="MHZ",
                     help="не писать пакеты выше MHZ (настоящая частота)")
    flt.add_argument("--show-dropped", action="store_true",
                     help="печатать каждый отфильтрованный пакет")
    flt.add_argument("--prune", action="store_true",
                     help="применить фильтр к уже готовому CSV и выйти")
    flt.add_argument("--rebuild", action="store_true",
                     help="заново собрать CSV из JSONL с фильтром")
    args = ap.parse_args()

    filt = Filter(
        hashes=args.hash, exclude_hashes=args.exclude_hash,
        only_ids=args.only_id, exclude_ids=args.exclude_id,
        min_snr=args.min_snr, max_snr=args.max_snr,
        freq_min=args.freq_min, freq_max=args.freq_max,
    )
    if args.prune:
        if not filt.active:
            print("--prune без фильтра ничего не делает: задайте --exclude-hash / "
                  "--exclude-id / --min-snr / --freq-min ...", file=sys.stderr)
            return 2
        result = prune_csv(args.csv, filt)
        return 0 if result is not None else 1

    if not os.path.exists(args.jsonl) and (args.once or args.rebuild):
        print(f"нет файла {args.jsonl}", file=sys.stderr)
        return 1

    # имена берём из старого CSV до любых обрезаний
    names = load_names(args.csv)
    seen = load_seen(args.csv)

    if args.rebuild:
        if os.path.exists(args.csv) and os.path.getsize(args.csv) > 0:
            bak = backup_path(args.csv)
            shutil.copy2(args.csv, bak)
            print(f"бэкап прежнего CSV: {bak}", flush=True)
            open(args.csv, "w").close()
        seen = set()
        args.once = True

    f, w = open_csv(args.csv)

    if args.once:
        print(f"разбираю {args.jsonl} -> {args.csv}", flush=True)
    else:
        print(f"watching {args.jsonl} -> {args.csv}  (Ctrl+C to stop)", flush=True)
    print(f"фильтр: {filt.describe()}", flush=True)
    print(f"{'time':<12} {'from':<30} {'port':<18} {'snr':>9}  detail", flush=True)
    print("-" * 104, flush=True)

    partial = b""
    dropped: collections.Counter[str] = collections.Counter()

    def ensure_csv() -> None:
        """CSV подменили (--prune), обрезали или удалили - старый дескриптор
        писал бы в уже удалённый файл, поэтому переоткрываем по пути."""
        nonlocal f, w
        try:
            cst = os.stat(args.csv)
            fst = os.fstat(f.fileno())
            same = ((cst.st_dev, cst.st_ino) == (fst.st_dev, fst.st_ino)
                    and cst.st_size >= f.tell())
        except OSError:
            same = False
        if not same:
            f.close()
            f, w = open_csv(args.csv)
            print(f"{args.csv} подменили - переоткрыл", flush=True)

    def feed(data: bytes) -> int:
        """Разбирает полные строки, хвост держит в partial. Возвращает число новых."""
        nonlocal partial
        added = 0
        buf = partial + data
        *lines, partial = buf.split(b"\n")
        if lines:
            ensure_csv()
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:          # битый JSON или не UTF-8
                continue
            if not isinstance(obj, dict):
                continue
            ok, reason = handle(obj, names, seen, f, w, args.ppm, filt)
            if ok:
                added += 1
                print(describe(obj, names), flush=True)
            elif reason:
                dropped[reason] += 1
                if args.show_dropped:
                    print(f"  пропуск: {reason}", flush=True)
        return added

    def open_jsonl():
        jf = open(args.jsonl, "rb")
        st = os.fstat(jf.fileno())
        return jf, (st.st_dev, st.st_ino)

    jf = None
    ident = None
    waited = False
    last_check = 0.0

    try:
        while True:
            if jf is None:
                if not os.path.exists(args.jsonl):
                    if not waited:
                        print(f"жду появления {args.jsonl} ...", flush=True)
                        waited = True
                    time.sleep(1)
                    continue
                jf, ident = open_jsonl()
                waited = False

            chunk = jf.read(1 << 16)
            if chunk:
                feed(chunk)
                continue

            if args.once:
                if partial.strip():
                    feed(b"\n")           # добить последнюю строку
                break

            # раз в секунду: пересоздали ли pacotes.jsonl и не удалили ли CSV
            now = time.monotonic()
            if now - last_check >= 1.0:
                last_check = now
                try:
                    st = os.stat(args.jsonl)
                    cur = (st.st_dev, st.st_ino)
                    # файл пересоздали (другой inode) или обрезали (< нашей позиции)
                    reopen = cur != ident or st.st_size < jf.tell()
                except OSError:
                    reopen = True
                if reopen:
                    jf.close()
                    jf = None
                    partial = b""
                    continue
                ensure_csv()

            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        f.close()
        if dropped:
            n = sum(dropped.values())
            print(f"отфильтровано {n} {plural(n, 'пакет', 'пакета', 'пакетов')}:", flush=True)
            for reason, n in dropped.most_common():
                print(f"  {n:5d}  {reason}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

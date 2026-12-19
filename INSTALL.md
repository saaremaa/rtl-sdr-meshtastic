# Установка и использование

Пассивный приём Meshtastic на RTL-SDR: слушаем эфир, декодируем пакеты и складываем
станции в CSV. Только приём - ничего не передаётся.

Инструкция рассчитана на свежую Linux-машину (Debian/Ubuntu), RTL-SDR-донгл
(R820T/R820T2/R828D) и антенну, настроенную на 868–869 МГц.

---

## Быстрый старт (для тех, кто уже в теме)

```bash
sudo apt install -y rtl-sdr python3-venv python3-pip
git clone https://github.com/ВАШ-ЛОГИН/rtl-sdr-meshtastic.git
cd rtl-sdr-meshtastic
chmod +x *.sh
python3 -m venv ~/venvs/lora
~/venvs/lora/bin/pip install numpy scipy cryptography protobuf meshtastic rich
./all.sh start
```

Дальше - `./all.sh status`, `stations.csv`, браузер на `http://АДРЕС_VDS:10103/`,
остановить - `./all.sh stop` (он же `stop_all.sh`). Если что-то не так - читай
по порядку ниже.

---

## 1. Что понадобится

| нужно                                           | зачем                                             |
| ----------------------------------------------- | ------------------------------------------------- |
| Linux (Debian 11+/Ubuntu 20.04+), root или sudo | скрипты на bash, `rtl_sdr`                        |
| RTL-SDR-донгл на R820T2 или R828D               | приём 869 МГц (дешёвые R820T тоже годятся)        |
| антенна на 868–869 МГц                          | штатная «телескопическая» на 869 МГц слышит плохо |
| Python 3.9+                                     | декодер                                           |
| 1 свободный USB-порт                            | донгл занимается монопольно                       |

Донгл нужен **один**: детектор, декодер и `rtl_test` одновременно не запускаются.

## 2. Системные пакеты

```bash
sudo apt update
sudo apt install -y rtl-sdr python3-venv python3-pip procps util-linux
```

- `rtl-sdr` - `rtl_sdr`, `rtl_test`, `rtl_power` и правила udev;
- `procps` - `pgrep`/`pkill` (скрипты ими проверяют, занят ли донгл);
- `util-linux` - `setsid` (чтобы мост CSV жил после закрытия терминала).

Права на донгл: добавь себя в группу `plugdev` и перелогинься.

```bash
sudo usermod -aG plugdev "$USER"
```

## 3. Python-зависимости

Отдельное окружение, чтобы не ломать системный Python:

```bash
python3 -m venv ~/venvs/lora
~/venvs/lora/bin/pip install --upgrade pip
~/venvs/lora/bin/pip install numpy scipy cryptography protobuf meshtastic rich
```

Проверка:

```bash
~/venvs/lora/bin/python -c "import numpy, scipy, cryptography, google.protobuf, meshtastic, rich; print('все модули на месте')"
```

Обязательны `numpy`, `scipy`, `cryptography`, `protobuf`, `meshtastic`;
`rich` - только для красивых карточек (без него вывод будет простым текстом).

Кто разбирает `pacotes.jsonl` в CSV (`stations_csv.py`, в том числе фоновый мост),
обходится стандартной библиотекой Python - ему venv не нужен. Поэтому в системе
должен быть обычный `python3`, а декодер берёт интерпретатор из venv
(`PY=~/venvs/lora/bin/python`). Если `python3` не в `PATH`, задай его явно:

```bash
PY=/usr/bin/python3.11 ./start_decoder.sh
```

Отдельный детектор всплесков (`meshtastic_detector.py`) умеет читать донгл сам,
через `pyrtlsdr`; это необязательно - основной путь берёт IQ из `rtl_sdr`:

```bash
~/venvs/lora/bin/pip install pyrtlsdr
```

Если `pip` не может собрать `numpy`/`scipy` (старый процессор, нет колёс под
твою версию Python), поставь системные и пересоздай venv с ними:

```bash
sudo apt install -y python3-numpy python3-scipy
rm -rf ~/venvs/lora
python3 -m venv --system-site-packages ~/venvs/lora
~/venvs/lora/bin/pip install cryptography protobuf meshtastic rich
```

Если нет и `scipy`, а ставить не хочется - в папке есть заглушка `lora_shim`
(реализует только `scipy.signal.firwin` и `oaconvolve` на numpy):

```bash
PYTHONPATH=./lora_shim ./start_decoder.sh
```

## 4. Скачать проект

```bash
cd ~
git clone https://github.com/ВАШ-ЛОГИН/rtl-sdr-meshtastic.git
cd rtl-sdr-meshtastic
chmod +x *.sh
```

Подставь свой адрес репозитория (или просто скачай ZIP с GitHub и распакуй).

Декодер уже лежит в этой папке (`mesh_sdr.py`, `lora_phy.py`, `mesh_decode.py`,
`sources.py`, `diagnostico.py`, `module_link.py`) - ничего отдельно устанавливать
и раскладывать по другим каталогам не нужно.

## 5. Проверить донгл

Донгл должен быть свободен:

```bash
./stop_all.sh          # если что-то уже запущено
rtl_test -s 1000000    # 10–20 секунд, Ctrl+C
```

Ожидаемый вывод: `Found 1 device(s)`, `Found Rafael Micro R820T tuner`,
`Reading samples in async mode...`. Если `No supported devices found` - кабель,
порт или права (см. раздел 12).

## 6. Измерить ppm (коррекция кварца)

У дешёвых донглов частота уезжает на десятки ppm, без коррекции пакеты не
декодируются. Запусти:

```bash
rtl_test -s 1000000 -p
```

Через 10–20 секунд в строках `cumulative ppm` / `ppm error` появится число,
например `+45`. Это и есть твой PPM. Останови `Ctrl+C`.

Запускай декодер с этим значением:

```bash
PPM=45 ./start_decoder.sh        # подставь своё число (идёт в rtl_sdr -p)
PPM=0 ./start_decoder.sh         # если ppm около нуля (донгл с TCXO)
```

Знак важен: `PPM=45` и `PPM=-45` - разные вещи. Если пакеты не декодируются,
хотя сигнал есть, первым делом проверь знак и величину.

`rtl_test -p` меряет кварц по внутреннему тону и может врать на десятки ppm
(наш донгл показал +45, а FM-проверка дала единицы ppm). `PPM` идёт в
`rtl_sdr -p`; на частоту в CSV влияет разница `CSV_PPM - PPM` (раздел 10).

Позже можно независимо проверить себя по FM-станциям (раздел 10).

## 7. Первый запуск

```bash
./start_decoder.sh
```

Что должно быть в выводе:

```
декодер: ./mesh_sdr.py
мост CSV запущен (stations.csv, лог stations_csv.log)
фильтр CSV: --exclude-hash f5 --exclude-hash 1e
Found 1 device(s):
...
Tuned to 869075000 Hz.
Tuner error set to 45 ppm.
Ключи каналов:
  • LongFast (AES-128-CTR, hash 0x08, по умолчанию)
```

Дальше по мере приёма печатаются карточки пакетов: частота, SNR, время в эфире,
параметры LoRa, отправитель, `hop_limit/hop_start`, хеш канала. Если канал
открытый - видно текст, имена узлов, телеметрию; если закрытый - `ЗАШИФРОВАНО`.
Рядом с SNR стоит словесная оценка: `оценка SNR -14.1 dB  (низкий)`. Пороги:
≤−15 «очень низкий», ≤−10 «низкий», ≤−6 «похуже», ≤0 «хорошие», выше «отличный».

Остановить: `Ctrl+C`. Остановить всё (включая фоновый мост): `./stop_all.sh`.

Что появляется в папке:

| файл               | что это                                                                   |
| ------------------ | ------------------------------------------------------------------------- |
| `pacotes.jsonl`    | все пойманные пакеты, по одному JSON на строку (сырьё для своих скриптов) |
| `stations.csv`     | таблица станций (см. раздел 8)                                            |
| `stations_csv.log` | лог моста: принятые строки и итог по отфильтрованным                      |
| `decoder.log`      | есть, если запускал `./start_decoder.sh > decoder.log 2>&1`               |

## 8. Таблица станций и фильтр

`stations.csv` пополняется автоматически (мост `stations_csv.py` читает
`pacotes.jsonl`). Колонок 21, порядок фиксированный:

| колонка | что значит |
|---|---|
| `time` | время приёма, локальное время машины с мостом, `ГГГГ-ММ-ДД ЧЧ:ММ:СС.ммм` |
| `from_id` | NodeID отправителя, 8 hex-цифр **без** `!` (`1234abcd`) |
| `from_name` | длинное имя из NODEINFO; пусто, пока узел не прислал NODEINFO или пакет не расшифрован |
| `from_short` | короткое имя из NODEINFO (до 4 символов) |
| `to_id` | адресат: `^all` - всем, `ffffffff` - широковещательный, иначе NodeID (без `!`) |
| `to_name` | длинное имя адресата, если известно |
| `packet_id` | id пакета из эфира (`0x558991f1`); пара `(from_id, packet_id)` - ключ дедупликации |
| `port` | приложение: `TEXT_MESSAGE_APP`, `TELEMETRY_APP`, `POSITION_APP`, `NODEINFO_APP`, `ROUTING_APP`, `ADMIN_APP`; пусто у зашифрованных |
| `encrypted` | `yes` - ключа канала нет, содержимое не разобрано; `no` - расшифровано |
| `channel_hash` | 8-битный хеш ключа канала: `0x08` - дефолтный LongFast, свой PSK даёт другой |
| `snr_db` | SNR пакета, дБ (≤−15 очень низкий, ≤−10 низкий, ≤−6 похуже, ≤0 хорошие, >0 отличный) |
| `freq_mhz` | частота, МГц, с поправкой `CSV_PPM` (в мосту `--ppm`); для слота 2 сетка 869.075 |
| `toa_ms` | время в эфире, мс (зависит от SF/BW и длины пакета) |
| `hops` | пройдено прыжков = `hop_start - hop_limit`; пусто, если `hop_start = 0` |
| `hop_start` | с каким `hop_limit` пакет вышел от отправителя (в своей сети 7) |
| `hop_limit` | сколько прыжков осталось на момент приёма |
| `text` | текст сообщения (переводы строк заменены пробелом) |
| `has_text` | `yes`, если `text` непустой, иначе `no` |
| `lat` | широта из `POSITION_APP`, градусы |
| `lon` | долгота из `POSITION_APP`, градусы |
| `extra_json` | остальные поля `conteudo.campos` одним JSON: `battery_level`, `voltage`, `hw_model`, `public_key`, `altitude` и т.д. |

Пустая ячейка - норма: у зашифрованного пакета нет `port`, `text` и координат, у нового
узла до первого NODEINFO - имени, у пакета с `hop_start = 0` - числа прыжков.

В `--only-id` / `--exclude-id` оба формата принимаются: `1234abcd` и `!1234abcd`.

Старый CSV с префиксом `!` и без `has_text` мост перепишет сам при первом
запуске (рядом останется `stations.csv.bak`), либо это сделает `--prune`.

Дубликаты и ретрансляции отсеиваются по `(from_id, packet_id)`. Частота в
`freq_mhz` - с учётом `CSV_PPM` (в мосту `--ppm`). По умолчанию `CSV_PPM = PPM`,
то есть сырая частота донгла без калибровки; как задать поправку - в разделе 10.

Выбрать только строки с текстом (csv, потому что в тексте бывают запятые):

```bash
python3 -c "import csv; [print(r['time'], r['from_id'], r['text']) for r in csv.DictReader(open('stations.csv')) if r['has_text'] == 'yes']"
```

Что писать в CSV, задаётся переменной `FILTER`:

```bash
FILTER='' ./start_decoder.sh                          # писать всё
FILTER='--hash 08' ./start_decoder.sh                 # только LongFast
FILTER='--exclude-hash f5' ./start_decoder.sh         # без канала 0xf5
FILTER='--exclude-id !xxxxxxxx' ./start_decoder.sh    # без конкретного узла
FILTER='--min-snr -15' ./start_decoder.sh             # без совсем слабых
FILTER='--freq-min 869.0 --freq-max 869.2' ./start_decoder.sh   # только эта полоса
```

По умолчанию в скрипте стоит `--exclude-hash f5 --exclude-hash 1e` - это каналы
одной чужой сети, замеченной у автора на 868.96 МГц. Если тебе такое не мешает,
поставь `FILTER=''` или поправь значение по умолчанию в `start_decoder.sh`.

Почистить уже накопленный CSV (бэкап `stations.csv.<дата>.bak` делается сам):

```bash
./start_bridge.sh --prune                               # фильтром по умолчанию
python3 stations_csv.py --prune --freq-min 869.0        # или своим
python3 stations_csv.py --rebuild --exclude-hash f5     # собрать заново из pacotes.jsonl
```

`--prune` можно запускать и при работающем мосте: он заметит подмену файла и
переоткроет его.

Мост можно держать отдельно (донгл не занимает):

```bash
./start_bridge.sh            # запустить в фоне
./start_bridge.sh --once     # разобрать накопленное и выйти
./start_bridge.sh --status   # запущен ли
```

## 9. Мониторинг и остановка

```bash
./all.sh start   # всё сразу: веб-просмотр, мост CSV, декодер в фоне
./all.sh status  # процессы, кто слышен (узел/канал/пакетов/SNR), размеры файлов
./all.sh stop    # погасить всё (декодер, мост, веб), освободить донгл
./all.sh restart # перезапустить всё
```

Отдельные скрипты (`start_decoder.sh`, `start_bridge.sh`, `start_web.sh`, `status.sh`,
`stop_all.sh`) остались для точечного запуска; `stop_all.sh` теперь просто вызывает
`./all.sh stop`. `status.sh` ничего не меняет и донгл не трогает - его можно запускать
в любой момент.

Веб-просмотр `stations.csv` (сводка, таблица пакетов, карточка каждого пакета):

```bash
./start_web.sh                     # 0.0.0.0:10103, лог web_stations.log
./start_web.sh --status            # работает ли
./start_web.sh --stop              # остановить
WEB_PORT=8080 ./start_web.sh       # другой порт
WEB_PASS=secret ./start_web.sh     # Basic-авторизация, логин admin (или WEB_USER=...)
```

Дальше в браузере `http://АДРЕС_VDS:10103/`. Порт 10103 должен быть открыт в
фаерволе VDS (`ufw allow 10103/tcp`, если используется ufw). Без `WEB_PASS`
страницу видит любой, кто дотянется до порта. Сервер только читает `stations.csv`,
декодер и мост не трогает; гасится `./all.sh stop` (он же `stop_all.sh`) или `./start_web.sh --stop`.
Если нужно смотреть CSV, а донгл держать выключенным: `./start_web.sh` + `./start_bridge.sh --once`.
Подробнее о страницах и фильтрах - в `README.md`, раздел «Веб-просмотр stations.csv».

## 10. Регион, слот и частота

Регион **RU**, пресет **LongFast** (SF11, BW 250 кГц), слот 2 = **869.075 МГц**.
Частота слота считается так:

```
freq = freqStart + BW/2 + n*BW
```

Для RU (868.7…869.2 МГц, BW 250 кГц): `n=0` → 868.825 (слот 1), `n=1` → 869.075
(слот 2). В приложении Meshtastic номер слота = `n+1`.

Другие частоты, которые часто встречаются: EU868 LongFast 869.525 МГц,
US LongFast 906.875 МГц. Свою частоту всегда можно посмотреть в приложении
Meshtastic (настройки LoRa) и подставить:

```bash
FREQ_HZ=868825000 FREQ=868.825 ./start_decoder.sh   # соседний слот RU
FREQ_HZ=869525000 FREQ=869.525 ./start_decoder.sh   # EU868
```

Попадание по частоте важнее усиления: полоса 250 кГц, ошибка в 100 кГц уже
съедает пакеты.

### Проверка по FM-станциям (необязательно)

Независимая калибровка абсолютной частоты по вещательным FM-станциям: они
стоят на кратных 100 кГц, а скрипт знает список реальных станций региона.

```bash
./stop_all.sh
./check_calibration.sh                 # ~20 секунд, таблица + ppm + CSV_PPM
SECS=30 GAIN=49.6 ./check_calibration.sh   # дольше и точнее
```

`rtl_power` сканирует 87-108 МГц **без** `-p`, `calibrate_fm.py` для каждой
станции из списка считает центроид мощности в окне ±140 кГц (у ЧМ он равен
несущей) и подгоняет ошибку. Модель кварца `e = k*f` даёт ppm; свободная
прямая проверяет, нет ли постоянного сдвига. Если модели расходятся больше
чем на 3 сигмы, скрипт предупреждает, что переносить FM-оценку на 869 МГц
нельзя, и советует не менять настройки.

В конце скрипт печатает готовое правило:

```
CSV_PPM = PPM + c
```

То есть поправка вносится разницей между `--ppm` моста и `-p` донгла:

```bash
CSV_PPM=42.5 ./all.sh restart          # PPM=45, c=-2.5 ppm
PPM=0 CSV_PPM=-2.5 ./all.sh restart    # или без -p
```

Если остаточная ошибка в пределах точности (единицы ppm), скрипт сам скажет,
что можно не менять. Для 869.075 МГц 1 ppm = 0.87 кГц.

## 11. Как понять, что поймал свою сеть

Признаки своего канала (RU, LongFast, слот 2, 7 прыжков):

- частота 869.075 ± пара кГц (в CSV - при запуске с `--ppm`);
- `channel_hash = 0x08` для дефолтного LongFast (свой пароль даёт другой hash);
- `hop_start = 7`;
- `encrypted = no`: видны имена узлов, текст, телеметрия.

Чужая сеть: другой hash, странные `hop_start`/`hop_limit`, другая частота, всё
зашифровано.

Если на своей частоте тишина:

1. отправь сообщение с телефона в свой канал и смотри карточки - пакет должен
   появиться в течение секунд;
2. проверь в приложении регион, пресет, слот и число прыжков;
3. послушай соседний слот (`FREQ_HZ=868825000 FREQ=868.825 ./start_decoder.sh`);
4. тихая сеть из одного-двух узлов даёт пакет раз в 15–60 минут, `nodeinfo`
   раз в 3 часа.

Свой канал с паролем: подключи Meshtastic-устройство по USB **в дополнение** к
донглу и запусти декодер с `--porta` - он прочитает каналы и ключи прямо из
модуля. Важно: в этом режиме нельзя ставить `--sem-modulo` (иначе декодер
работает только с SDR и модуль не опрашивает).

```bash
./stop_all.sh                       # освободить донгл
~/venvs/lora/bin/python ./mesh_sdr.py --listar-portas   # найти порт: /dev/ttyACM0, COM5, ...

rtl_sdr -f 869075000 -s 1000000 -g auto -p 45 - | \
  ~/venvs/lora/bin/python ./mesh_sdr.py \
      --porta /dev/ttyACM0 \
      --arquivo /dev/stdin --taxa 1000000 --deslocamento 0 \
      --freq 869.075 --log pacotes.jsonl
```

В выводе появится `Ключи каналов:` со списком твоих каналов (их хеши и PSK), после
чего пакеты своего канала расшифровываются: имена, текст, телеметрия. Приложение
Meshtastic на телефоне при этом лучше закрыть, если оно держит тот же порт по
Bluetooth/BLE.

## 12. Если что-то не работает

| симптом                                     | причина                           | что делать                                  |
| ------------------------------------------- | --------------------------------- | ------------------------------------------- |
| `донгл занят: rtl_sdr уже запущен`          | параллельный `rtl_sdr`/`rtl_test` | `./stop_all.sh`, затем запуск               |
| `usb_claim_interface error -6`              | два процесса на один донгл        | то же                                       |
| `No supported devices found`                | права, кабель, порт               | `plugdev`, другой порт/кабель               |
| преамбулы идут, пакетов нет                 | частота/слот/ppm/полоса           | сверь `FREQ`, `PPM`, знак ppm               |
| пакеты есть, всё `ЗАШИФРОВАНО`              | приватный канал (свой hash)       | это норма: ключа нет                        |
| `нет известного ключа для хеша канала 0xNN` | у канала свой PSK                 | см. `--porta` в разделе 11                  |
| `[R82XX] PLL not locked!`                   | предупреждение при перенастройке  | игнорировать, если пакеты декодируются      |
| `Permission denied` при запуске             | скрипты без +x                    | `chmod +x *.sh`                             |
| `command not found: pgrep`                  | нет `procps`                      | `sudo apt install procps`                   |
| `No module named scipy`                     | зависимости не в том Python       | поставь в venv или `PYTHONPATH=./lora_shim` |
| `No module named meshtastic`                | не доставлен пакет                | `~/venvs/lora/bin/pip install meshtastic`   |
| мост не поднялся                            | см. `stations_csv.log`            | там причина (нет `python3`, права и т.п.)   |

Логи: `stations_csv.log` (мост), `decoder.log` (если перенаправлял вывод).

## 13. Автозапуск (systemd, по желанию)

`/etc/systemd/system/meshtastic-decoder.service`:

```ini
[Unit]
Description=Meshtastic RTL-SDR decoder
After=network.target

[Service]
Type=simple
WorkingDirectory=/root/rtl-sdr-meshtastic
Environment=NO_BRIDGE=1
Environment=PPM=45
ExecStart=/bin/bash ./start_decoder.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/meshtastic-bridge.service`:

```ini
[Unit]
Description=Meshtastic CSV bridge
After=meshtastic-decoder.service

[Service]
Type=simple
WorkingDirectory=/root/rtl-sdr-meshtastic
ExecStart=/usr/bin/python3 -u stations_csv.py --jsonl pacotes.jsonl --csv stations.csv \
    --ppm 45 --exclude-hash f5 --exclude-hash 1e
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now meshtastic-decoder meshtastic-bridge
sudo systemctl status meshtastic-decoder
journalctl -u meshtastic-decoder -f
```

Поправь путь (`WorkingDirectory`), `PPM`, `CSV_PPM` и `FILTER` под себя. Чтобы
применить FM-калибровку, добавь в сервис моста `Environment=CSV_PPM=42.5` (или
своё число) и в `ExecStart` замени `--ppm 45` на `--ppm ${CSV_PPM}`. Донгл при
перезапуске сервиса освобождается не мгновенно - `RestartSec=10` это перекрывает.

## 14. Что внутри папки

| файл                         | назначение                                                         |
| ---------------------------- | ------------------------------------------------------------------ |
| `start_decoder.sh`           | `rtl_sdr                                                           |
| `mesh_sdr.py` и модули рядом | RU-версия декодера (сторонний `concaki/meshtastic-rtlsdr-decoder`) |
| `stations_csv.py`            | мост JSONL → CSV, фильтры, `--prune`/`--rebuild`                   |
| `start_bridge.sh`            | мост отдельно: `--once`, `--prune`, `--status`                     |
| `web_stations.py`            | веб-просмотр `stations.csv` (сводка, пакеты, карточка пакета)      |
| `start_web.sh`               | запуск веб-просмотра в фоне (`--status`, `--stop`)                 |
| `status.sh`                  | что запущено и кто слышен                                          |
| `all.sh`                     | всё сразу: `start`, `stop`, `restart`, `status`                    |
| `stop_all.sh`                | синоним `./all.sh stop`                                            |
| `check_calibration.sh`       | сканирует FM 87-108 МГц (`rtl_power` без `-p`), выдаёт ppm и `CSV_PPM` |
| `calibrate_fm.py`            | разбор скана FM: центроид станций, устойчивая подгонка ppm, прогноз на 869.075 |
| `meshtastic_detector.py`     | отдельный детектор всплесков (пишет `bursts.csv` и IQ)             |
| `lora_shim/`                 | заглушка `scipy.signal` на numpy                                   |

## 15. Оговорки

- Приём пассивный: программа ничего не передаёт и не занимает канал.
- Шифрование чужих каналов не ломается: пакет показывается как `ЗАШИФРОВАНО`,
  в CSV попадут только метаданные (время, частота, SNR, хеш канала).
- В некоторых странах радиомониторинг регулируется законом - ответственность на
  том, кто запускает.
- В эфире бывают чужие сети: не пугайся пакетов с незнакомым `channel_hash`,
  это нормально. Фильтр в `stations_csv.py` помогает держать таблицу чистой.
- Декодер и детектор не запускаются одновременно: донгл один.

## 16. Чек-лист «всё правильно»

Пройди сверху вниз одним взглядом:

1. `rtl_test -s 1000000` показывает донгл и `Reading samples in async mode`.
2. `~/venvs/lora/bin/python -c "import numpy, scipy, cryptography, meshtastic"` - без ошибок.
3. `./start_decoder.sh` печатает `декодер: ./mesh_sdr.py` (а не путь в чужой папке).
4. Он же печатает `мост CSV запущен`, `фильтр CSV: --exclude-hash f5 --exclude-hash 1e`.
5. `Tuned to 869075000 Hz`, `Tuner error set to 45 ppm` (или твоё значение ppm).
6. `Ключи каналов: • LongFast (AES-128-CTR, hash 0x08...)`.
7. В течение нескольких минут появляются карточки пакетов.
8. `./status.sh` показывает процессы, число строк в `stations.csv` и кто слышен.
9. `head -1 stations.csv` - заголовок с колонками `time,from_id,...,has_text,...,extra_json`.
10. `Ctrl+C`, потом `./stop_all.sh` - `всё остановлено`.

Если пункт 7 не выполняется, но 1–6 в порядке - почти всегда частота/слот
(раздел 10) или ppm (раздел 6), а не «плохая антенна».



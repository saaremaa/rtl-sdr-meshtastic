# Установка и использование

Все ключи и переменные запуска со значениями: [`OPTIONS.md`](OPTIONS.md).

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

Дальше - `./all.sh status`, `stations.csv`, браузер на `http://АДРЕС_VDS:10104/`,
остановить - `./all.sh stop` (он же `stop_all.sh`). Если что-то не так - читай
по порядку ниже.

---

## 1. Что понадобится

| нужно                                           | зачем                                             |
| ----------------------------------------------- | ------------------------------------------------- |
| Linux (Debian 11+/Ubuntu 20.04+), root или sudo | скрипты на bash, `rtl_sdr`                        |
| RTL-SDR-донгл на R820T2 или R828D               | приём 869 МГц (дешёвые R820T тоже годятся)        |
| антенна на 868–869 МГц                          | штатная «телескопическая» на 869 МГц слышит плохо |
| LNA +32 дБ (если стоит)                         | тогда тюнер ставится на ручной минимум `0.1`; при перегрузке нужен аттенюатор 10–20 дБ |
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

`CSV_PPM` при запуске декодер подбирает сам по FM-станциям (раздел 10):
автокалибровка не меняет `PPM` для приёма, а только поправляет частоту в CSV.
Отключается `AUTO_CALIB=0`; явно заданный `CSV_PPM` тоже пропускает скан.

## 7. Первый запуск

```bash
./start_decoder.sh
```

Что должно быть в выводе (первый запуск идёт примерно на 20 секунд дольше:
сначала сканируются FM-станции для автокалибровки):

```
декодер: ./mesh_sdr.py
автокалибровка частоты по FM (20 с, донгл свободен)...
сканирую FM 87-108 МГц ...
...
автокалибровка: CSV_PPM=17.1 (PPM=45, цель 869.075 МГц)
мост CSV запущен (stations.csv, лог stations_csv.log, --ppm 17.1)
фильтр CSV: --exclude-hash f5 --exclude-hash 1e
Found 1 device(s):
...
Tuned to 869075000 Hz.
Tuner error set to 45 ppm.
Ключи каналов:
  • LongFast (AES-128-CTR, hash 0x08, по умолчанию)
```

Число `CSV_PPM` будет своим; если FM-станций не слышно или нет `rtl_power`,
вместо него появится `автокалибровка не удалась, оставляю CSV_PPM=45`, и
декодер всё равно запустится. Отключить скан: `AUTO_CALIB=0 ./start_decoder.sh`.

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
| `decoder.log`      | лог при запуске через `./all.sh` (включая автокалибровку)                 |
| `fm_scan.csv`      | последний скан FM для автокалибровки (перезаписывается)                   |

## 8. Таблица станций и фильтр

Мост `stations_csv.py` читает `pacotes.jsonl` и дописывает `stations.csv`:
дедупликация по `(from_id, packet_id)`, ID без `!`, имена из `NODEINFO`,
частота с поправкой `CSV_PPM`. Все 21 колонка, пустые значения и фильтры
подробно описаны в README:

- [Колонки stations.csv](README.md#колонки-stationscsv)
- [Фильтр чужих сетей](README.md#фильтр-чужих-сетей)

Проверка после первого запуска:

```bash
head -1 stations.csv       # заголовок с 21 колонкой
wc -l stations.csv         # сколько строк уже принято
```

По умолчанию мост не пишет чужие каналы `0xf5` и `0x1e`:

```bash
FILTER='--exclude-hash f5 --exclude-hash 1e'
```

Это значение хранится прямо в `start_decoder.sh` и `start_bridge.sh`, отдельного
конфиг-файла нет. Как поменять фильтр навсегда и что поправить в systemd - в
README: [Где хранится фильтр](README.md#где-хранится-фильтр).

Если чужая сеть не мешает, поставьте `FILTER=''`. Почистить уже накопленный CSV
можно командой `./start_bridge.sh --prune`; бэкап `stations.csv.<дата>.bak`
создаётся сам. Остальные ключи, примеры и `--rebuild` - в README.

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

Веб-просмотр (сводка, пакеты, карточка пакета, фильтры) поднимается вместе с
`./all.sh start` или отдельно:

```bash
./start_web.sh                     # 0.0.0.0:10104, лог web_stations.log
./start_web.sh --status            # работает ли
./start_web.sh --stop              # остановить
```

Дальше в браузере `http://АДРЕС_VDS:10104/`. Порт 10104 открой в фаерволе VDS
(`ufw allow 10104/tcp`), без `WEB_PASS` страницу увидит любой, кто дотянется до
порта. Страницы, фильтры, скриншоты и переменные `WEB_PORT`/`WEB_PASS` описаны в
README: [Веб-интерфейс](README.md#веб-интерфейс).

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

### Калибровка по FM-станциям (автоматически при запуске)

При `./all.sh start`, `./all.sh restart` и `./start_decoder.sh` декодер сам
уточняет частоту для CSV по вещательным FM-станциям: они стоят на кратных
100 кГц, а `calibrate_fm.py` знает список реальных станций региона.

- Скан занимает ~20 секунд (`rtl_power` 87-108 МГц без `-p`, донгл должен быть
  свободен), затем мост получает `CSV_PPM = PPM + c` для частоты `FREQ`.
- Каждый запуск измеряет заново; результат в файл не сохраняется.
- Явно заданный `CSV_PPM=...` или `AUTO_CALIB=0` пропускают скан.
- Нет `rtl_power`, мало станций или предупреждение о ненадёжности: запуск не
  прерывается, остаётся `CSV_PPM = PPM`.
- Время и усиление скана: `CAL_SECS=30`, `CAL_GAIN=0.1` (ручной минимум 0 дБ; `-g 0` в `rtl_power` означает автоусиление).
- С внешним LNA +32 дБ не поднимайте `CAL_GAIN`/`GAIN`: перегрузка АЦП портит и скан FM, и декодирование; при предупреждении о насыщении поставьте аттенюатор 10–20 дБ.
- Подробности и таблица переменных - в README:
  [Автокалибровка при запуске](README.md#автокалибровка-при-запуске) и [Внешний LNA +32 дБ](README.md#внешний-lna-32-дб).

Ручной запуск с подробной таблицей (донгл освободить):

```bash
./stop_all.sh
./check_calibration.sh                     # ~20 секунд, таблица + ppm + CSV_PPM
CAL_SECS=30 CAL_GAIN=0.1 ./check_calibration.sh   # дольше; 0.1 = ручной минимум 0 дБ
```

Метод: `rtl_power` сканирует 87-108 МГц без `-p`, `calibrate_fm.py` считает
центроид станций и подгоняет ошибку двумя моделями. Подробнее - в README:
[Частоты и калибровка](README.md#частоты-и-калибровка).

В конце скрипт печатает готовое правило:

```
CSV_PPM = PPM + c
```

То есть поправка вносится разницей между `--ppm` моста и `-p` донгла. На VDS
получилось `c = -27.9 ppm`: при `PPM=45` автокалибровка сама подставит
`CSV_PPM=17.1`. Вручную то же самое:

```bash
CSV_PPM=17.1 ./all.sh restart          # PPM=45, c=-27.9 ppm
PPM=0 CSV_PPM=-27.9 ./all.sh restart   # или без -p
```

Если остаточная ошибка в пределах точности (единицы ppm), скрипт сам скажет,
что можно не менять. Для 869.075 МГц 1 ppm = 0.87 кГц.

## 11. Свой канал с паролем (`--porta`)

Признаки своей сети, чужие каналы и что делать при тишине - в README:
[Как понять, что поймана своя сеть](README.md#как-понять-что-поймана-своя-сеть).

Свой канал с паролем: подключи Meshtastic-устройство по USB **в дополнение** к
донглу и запусти декодер с `--porta` - он прочитает каналы и ключи прямо из
модуля. Важно: в этом режиме нельзя ставить `--sem-modulo` (иначе декодер
работает только с SDR и модуль не опрашивает).

```bash
./stop_all.sh                       # освободить донгл
~/venvs/lora/bin/python ./mesh_sdr.py --listar-portas   # найти порт: /dev/ttyACM0, COM5, ...

rtl_sdr -f 869075000 -s 1000000 -g 0.1 -p 45 - | \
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
| `перегрузка АЦП` / `насыщение АЦП` в логе   | LNA +32 дБ перегружает SDR        | `GAIN=0.1` (не `0`/`auto`), аттенюатор 10–20 дБ |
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

Поправь путь (`WorkingDirectory`), `PPM`, `CSV_PPM` и `FILTER` под себя.
Автокалибровка работает, когда `start_decoder.sh` сам поднимает мост (без
`NO_BRIDGE=1`). В схеме выше мост отдельный, поэтому калибровку передай в него
вручную: добавь в сервис моста `Environment=CSV_PPM=17.1` (или своё число) и в
`ExecStart` замени `--ppm 45` на `--ppm ${CSV_PPM}`; либо запускай всё через
`./all.sh start` и systemd для этого не используй. Донгл при перезапуске
сервиса освобождается не мгновенно - `RestartSec=10` это перекрывает.

## 14. Что внутри папки

Полная таблица файлов и скриптов - в README: [Файлы и скрипты](README.md#файлы-и-скрипты).
Декодер и его модули уже лежат в папке проекта, отдельно ничего раскладывать не
нужно.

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
4. Он же печатает `автокалибровка: CSV_PPM=...` (или `CSV_PPM=PPM`, если FM не слышно).
5. Он же печатает `мост CSV запущен`, `фильтр CSV: --exclude-hash f5 --exclude-hash 1e`.
6. `Tuned to 869075000 Hz`, `Tuner error set to 45 ppm` (или твоё значение ppm).
7. `Ключи каналов: • LongFast (AES-128-CTR, hash 0x08...)`.
8. В течение нескольких минут появляются карточки пакетов.
9. `./status.sh` показывает процессы, число строк в `stations.csv` и кто слышен.
10. `head -1 stations.csv` - заголовок с колонками `time,from_id,...,has_text,...,extra_json`.
11. `Ctrl+C`, потом `./stop_all.sh` - `всё остановлено`.

Если пункт 8 не выполняется, но 1–7 в порядке - почти всегда частота/слот
(раздел 10) или ppm (раздел 6), а не «плохая антенна».



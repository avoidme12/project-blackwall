# PROJECT BLACKWALL // AD ANALYZER

Кастомный анализатор трафика/логов для A/D (Кубок CTF, свой vulnbox).
Тема: Blackwall red/charcoal, фото `frontend/assets/photo.jpg` в фоне.
Backend — Python stdlib + SQLite, frontend — vanilla HTML/CSS/JS. Никаких pip-зависимостей
(кроме опциональных `tshark`/`tcpdump` на vulnbox).

## Запуск

```bash
cd ~/Research/projects/project-blackwall/ad/analyzer
cp config.example.yaml config.yaml
# поправь my_team_ip, checker_ips, team_cidrs, flag_format, tick_seconds
./run.sh
# или
python3 backend/server.py --config config.yaml --host 127.0.0.1 --port 8088
```

На vulnbox слушаем localhost, наружу пробрасываем по SSH:

```bash
ssh -L 8088:127.0.0.1:8088 user@10.60.0.3
# затем открыть http://127.0.0.1:8088 в браузере локально
```

Проверка:

```bash
curl -s http://127.0.0.1:8088/api/stats | python3 -m json.tool
```

## Что реализовано

### Ingestion
- Загрузка PCAP/PCAPNG через UI/API (`POST /api/upload`, `POST /api/ingest_path`).
- PCAP-парсинг через `tshark -T ek` (nested/flattened поля, IPv4/IPv6, TCP/UDP).
- **Live capture**: пассивный `tcpdump` с ротацией, авто-ingest завершённых файлов
  (`START CAPTURE` в UI или `POST /api/capture/start`). Требует root/CAP_NET_RAW.
- Nginx access.log + generic text-логи: флаги/flag_id по строкам.
- Watcher логов по `ingest.log_globs` при `SCAN NOW`.

### Dissection / decode
- HTTP/1.x request/response парсинг из payload (даже если tshark не разобрал ответ),
  заголовки, status, body, chunked, content-encoding.
- gzip/zlib/deflate-raw, br/zstd при наличии модулей.
- Base64, JWT, URL-decode, raw Protobuf wire decoder без `.proto`.
- **TCP stream reassembly**: склейка по sequence, отбрасывание ретрансмитов/перекрытий,
  gaps/segments, Follow TCP Stream (`CONVERSATION`, C2S, S2C, HEX, BASE64, HTTP).
- Бинарные pwn-сервисы: raw bytes, hex/ascii, export в pwntools.

### Detection / analytics
- **Flag leakage**: regex из `game.flag_format`; critical finding `flag_outbound`
  только когда флаг уходит команде/наружу (ответ чекеру не считается утечкой).
- **Роли**: `checker / self / team / external / internal` по `network.*`; роли
  канонизированы client → server, response не переворачивает метки.
- **Checker vs teams diff**: `team_only_endpoint`, `method_anomaly`,
  `response_size_anomaly`, `large_response`.
- **flag_id tracker**: список из config или API/UI; вхождение → `flag_id_hit` critical.
- **Кластеризация**: `METHOD host/normalized/path`, `/42` → `/{INT}`, hex/token.
- **Timeline по тикам**, поиск по payload/summary/http.
- **Rules dry-run**: `contains`, `regex`, `yara_like` (`$a = "..."`, `$a = { 90 90 ?? }`),
  `suricata_like` (`content:"..."; nocase;`). Правило сканирует историю и новые пакеты,
  пишет `rule_hits` + finding `rule_match`. Активной блокировки нет.

### Replay / collab
- Export: `python_requests`, `pwntools`, `raw`, reassembled conversation.
- **Replay/Repeater** из UI (`REPLAY / REPEATER`) — только при `replay.enabled: true`,
  с allow-list целей; отправляет reassembled C2S или свой payload, показывает ответ.
- Статусы/теги стримов, комментарии, закрепление через notes.
- **Notifications**: Telegram / Discord / Mattermost webhooks; flush pending critical/warn.

## API (кратко)

- `GET /api/stats`, `/api/config`, `/api/capture`
- `GET /api/streams?q=&status=&role=`, `GET /api/streams/<id>` (+ reassembly)
- `GET /api/reassembly/<id>`, `GET /api/findings`, `/api/timeline`, `/api/search?q=`
- `GET /api/diff`, `POST /api/diff/run`
- `POST /api/upload` (raw body + `X-Filename`), `POST /api/ingest_path {path}`
- `POST /api/capture/start|stop|scan`
- `GET/POST /api/flag_ids`, `POST /api/flag_ids/delete`
- `GET /api/rules`, `POST /api/rules`, `POST /api/rules/test`
- `GET /api/notifications`, `POST /api/notifications/test`, `POST /api/flush_notifications`
- `POST /api/replay {stream_id,target,port,payload_b64?,timeout?}`
- `GET /api/export/<id>?fmt=python_requests|pwntools|raw`

## Захват трафика вручную

```bash
# быстрый pcap
sudo tcpdump -i any -nn -s 0 -w /tmp/ad.pcap 'tcp or udp'
# ротация по минутам (удобно под тики)
sudo tcpdump -i any -nn -s 0 -G 60 -w /opt/caps/cap-%Y%m%d-%H%M%S.pcap 'tcp or udp'
```

Загрузи pcap через UI (`INGEST`) или:

```bash
curl -X POST http://127.0.0.1:8088/api/ingest_path \
  -H 'Content-Type: application/json' \
  -d '{"path":"/tmp/ad.pcap"}'
```

## Конфиг (единственная точка правки)

`config.example.yaml` → `config.yaml`:

- `game.tick_seconds`, `game.flag_format`, `game.flag_ttl_ticks`
- `network.my_team_ip`, `checker_ips`, `team_cidrs`, `ignore_ips`
- `capture.enabled/interface/bpf/pcap_dir/rotate_seconds/scan_interval`
- `ingest.log_globs`
- `flag_ids` — приватные id для трекера
- `analyzers.large_response_bytes`
- `notifications.*` — Telegram/Discord/Mattermost
- `replay.enabled/allowed_targets/timeout`
- `waf.mode` — всегда dry-run/disabled (см. ниже)

## Явно НЕ включено / extension points (честно)

- **AF_PACKET/TPACKET_V3, XDP/eBPF zero-copy** — не реализовано; live capture идёт через
  `tcpdump`, точка расширения `backend/capture.py`. Для финала этого достаточно, а
  zero-copy имеет смысл только при действительно огромном флуде.
- **TLS decrypt/MITM** — автоматически нет. Можно добавить `ssl.keys`/tshark или
  терминировать TLS на своём прокси; сейчас TLS-потоки видны как raw bytes.
- **HTTP/2/gRPC/WebSockets deep parse** — частично: payload/reassembly/hex; отдельные
  dissectors не подключены (можно через tshark-поля).
- **YARA/Suricata engine** — облегчённый встроенный matcher (contains/regex/yara_like/
  suricata_like), не полный libyara/Suricata.
- **auditd/tracee correlation** — можно кормить логи файлами; отдельного коррелятора нет.
- **Active WAF/eBPF/Nginx block, RST, fake flag** — **отключено by design**.
  Регламент Кубка CTF 2.0/2.5 п.16 запрещает фильтровать трафик других команд.
  UI/API дают только dry-run правила, алерты, теги, replay по явному действию.

## Регламент

Перед любым активным действием сверяйся с регламентом этапа.
Для Кубка CTF 2.0/2.5 п.16: **нельзя фильтровать трафик других команд**.
Поэтому блокировки в этом инструменте отключены by design.

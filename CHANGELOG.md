# CHANGELOG

## 2026.12 — Attack-Defense / AD (Кубок CTF России, этап 2.5)

### Added

- `-A <MODE>`: новый A/D-слой Blackwall, работающий без root на своих ноутах.
- `ad/ad.sh`: единая точка входа (`config`, `bootstrap`, `inventory`, `health`,
  `probe`, `patch`, `submit`, `proxy`, `roles`, `watch`).
- `ad/common.py` + `ad/config.example.yaml`: единственная точка правки под
  схему сети/токен/формат флага за сутки до финала.
- `ad/inventory.py`: генерация инвентаря и конфигов для S4DFarm и ctf_proxy.
- `ad/health.py`: состояния `UP / CORRUPT / MUMBLE / DOWN`, эталон закрытого часа.
- `ad/checker_probe.py`: свой мини-чекер записи/чтения тестового флага.
- `ad/patchman.py`: патчи с backup, health+probe до/после и авто-откатом.
- `ad/submit_adapter.py`: фильтрация `BWPROBE_*`, отчёты `/api/filter_flags`
  и `/api/summary` S4DFarm (сам сабмит остаётся в S4DFarm).
- `ad/proxy_feed.py`: **только пассивный** разбор логов ctf_proxy и сигнатуры
  для своего патчинга (п.16 регламента запрещает фильтрацию чужого трафика).
- `ad/roles.py` + `ad/watch.py`: владельцы сервисов и живой дашборд, в т.ч. tmux.
- `ad/analyzer/`: веб-анализатор трафика/логов (stdlib backend + Blackwall UI), ingest PCAP/логов, live-capture через tcpdump, TCP reassembly/Follow Stream, детект флагов и flag_id, роли checker/team, checker-vs-team diff, кластеры, timeline, export/replay, YARA/Suricata-like dry-run rules, Telegram/Discord/Mattermost уведомления. Активная блокировка отключена by design (п.16).
- `ad/README.md`: чеклист на сутки до финала, первый закрытый час, запреты.

### Compatibility

- KOTH/C2 (`-K`, `-Y`, `-E`, `-T`, `-Z`, `-X`) не изменены и в A/D не используются.

## 2026.11 — HTTPS C2 / Stage-0

### Added

- `-X` control plane: `build`, `server`, `ctl`, `fingerprint`, `deploy`,
  `stage`.
- `king/c2/`:
  - `c2_common.py` — HMAC signing, replay cache, sealed-blob helpers;
  - `c2_pack.py` — PKI, secrets, module sealing, stage-0 rendering;
  - `c2_server.py` — HTTPS listener, task queue, loot, admin API;
  - `c2_ctl.py` — operator CLI;
  - `c2_implant.py` — minimal stage-0 template;
  - `modules/` — `recon`, `persist`, `shadow`, `wall`, `capture`, `troll`,
    `diamorphine`.
- TLS 1.2+ with CA and SHA256 fingerprint pinning.
- HMAC-SHA256 request signing over method, path, timestamp, nonce and body
  hash; 5-minute skew; replay-protected nonce cache.
- Optional mTLS with a client certificate signed by the pinned CA.
- Sealed modules executed from memory (`/bin/sh -s`, `python3 -`, `memfd`).
- Modular loading: startup set at build time, runtime `add-module`, task
  queue, `upload` / `download` / `loot`.
- Diamorphine wrapper: builds/loads upstream LKM, patches `MAGIC_PREFIX` to
  `blk_`, installs boot persistence, supports `status | unload | hide-pid |
  give-root | toggle`.
- Secret scoping: `BW_SECRET_B64`, `BW_CA_PEM_B64`, `BW_FINGERPRINT` only
  for modules declaring `# SECRET: 1` (`persist`).
- Default artefact root `BW_PREFIX_DIR=/usr/local/sbin/blk_kit`; dry-run
  redirects it to `/tmp/blackwall-c2-dry`.
- Themed C2 output: coloured `[C2]`, banners, AI quotes in build/server/
  stage/ctl and `-B`.
- Detailed docs: `king/c2/README.md`, README update, this changelog.

### Fixed

- `-B` quick audit bottom border used an undefined `${TXT_}` variable and
  rendered uncoloured; now uses `${TXT_VOID}` and prints a closing quote.
- `server.json.key` could be clobbered by the `--env` parser in the builder.
- `/api/v1/result` now includes `session`, so per-task results are applied
  immediately instead of waiting for the next beacon.
- mTLS server certificate now carries `serverAuth,clientAuth` EKU so it can
  act as the CA for implant client certificates.
- C2 server log filters high-frequency beacon/task polling while keeping
  registrations, module pulls and errors.

### Verified

- Local HTTPS server + stage-0 registration.
- `shell`, `recon`, runtime `add-module`.
- `upload` / `download` / `loot`.
- mTLS handshake and operator CLI with a client certificate.
- Dry-run module execution.
- `bash -n`, `dash -n`, `py_compile`, `git diff --check`.

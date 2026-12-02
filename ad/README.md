# <font color="#ff0000">MX:// ATTACK-DEFENSE // BLACKWALL AD</font>

> Слой дисциплины вокруг A/D. **Не фарма, не прокси, не KOTH.**
> S4DFarm добывает и сабмитит флаги. ctf_proxy пассивно смотрит трафик.
> `/ad` отвечает на три вопроса, которые они не задают:
> **1) мой сервис UP или уже CORRUPT? 2) этот патч не уронит флаги? 3) кто из команды что делает прямо сейчас?**

---

## <font color="#ff0037">⚠️ РЕГЛАМЕНТ — читать перед включением чего бы то ни было</font>

Регламент 2.0/2.5 (этап 2.5 — школьный/СПО финал **4 декабря 2026**, задания 10:00–18:00 МСК):

- **Первый час после выдачи образа сеть закрыта.** Только свой сервер и анализ. Используй его на `health --baseline`, `probe`, `patch`, `roles init`.
- Затем **7 часов атак**.
- Состояния: `UP` (как ожидает чекер) / `CORRUPT` (доступен, но не отдаёт предыдущий флаг) / `MUMBLE` (доступен, но ведёт себя не так) / `DOWN` (недоступен).
- **п.16: запрещено фильтровать трафик от других команд.** Поэтому ctf_proxy — только логгер: `verbose`, `keyword`, PCAP. Никаких `iptables`, `drop`, `reset`, `dos`, никаких ответных блокировок.
- Запрещены атаки на инфраструктуру оргов и обмен уязвимостями с другими командами.
- **Свои ноуты, кабели, адаптеры** — Положение V.18 и VI.5. `/ad` рассчитан на свои ноуты, запускается без root.
- Схему сети и детали проверяющей системы публикуют в Telegram **не позднее чем за 24 часа** → правится только `config.yaml`.

> Мы **не переносим** в A/D KOTH-механику `HYDRA`, `SHADOW`, `TROLL`, `WALL`, C2, root persistence. Это другой этап и другой риск дисквалификации.

---

## <font color="#ff0037">🚀 БЫСТРЫЙ СТАРТ / ЧЕКЛИСТ ДЛЯ АГЕНТА ЗА СУТКИ ДО ФИНАЛА</font>

```bash
cd ~/Research/projects/project-blackwall
./ad/ad.sh config              # config.example.yaml -> config.yaml
$EDITOR ad/config.yaml         # ↓ ВОТ ТОЛЬКО ЭТО и правится под схему Кубка
./ad/ad.sh inventory --scan    # проверить IP/порты, получить конфиги для S4DFarm и proxy
./ad/ad.sh bootstrap           # эталон + probe + роли (в первый закрытый час!)
./ad/ad.sh watch --tmux        # экран правды: 3 панели
```

Что заменить в `ad/config.yaml` **обязательно**:

| Поле | Откуда взять |
| :--- | :--- |
| `network.my_team`, `network.host_template`, `team_count` | схема сети из Telegram (не позже чем за 24ч) |
| `network.my_host` | если свой IP не по шаблону — явно |
| `network.checker_host` | проверяющая система; **не атаковать** |
| `competition.round_seconds`, `flag_lifetime_seconds` | уточнить у оргов (`S4DFarm` по умолчанию 300с) |
| `submit.flag_format` | Положение: `ctfcup{flag}`; уточнить регламент финала |
| `submit.system_protocol`, `system_host`, `system_port`, `team_token` | детали проверяющей системы от оргов |
| `farm.server_url`, `farm.server_password` | свой S4DFarm; пароль лучше через env `SERVER_PASSWORD` |
| `proxy.path`, `proxy.log_file` | где лежит ctf_proxy и его verbose-лог |
| `services[]` | порты/протоколы своего образа + `probe` под реальный API сервиса |
| `team.members` | фактический состав команды |

**Не коммитить `config.yaml` с токеном.** В репозитории лежит только `config.example.yaml`.

---

## <font color="#ff0037">🧩 МОДУЛИ — кто что делает и чем дополняет соседей</font>

| Команда | Файл | Зачем, если уже есть S4DFarm / ctf_proxy |
| :--- | :--- | :--- |
| `inventory [--scan]` | `inventory.py` | Один конфиг → `state/inventory.json`, фрагмент `generated/s4dfarm_config.py` (TEAMS/FLAG_FORMAT/SYSTEM_*/FLAG_LIFETIME), `generated/ctf_proxy_config.json` (только пассивный режим), `teams.txt`. Баннеры/классификация сервисов. |
| `health [--baseline\|--watch]` | `health.py` | S4DFarm узнаёт о беде по отсутствию флагов. Здесь — TCP/HTTP + сравнение с эталоном закрытого часа → `UP / MUMBLE / DOWN`; `CORRUPT` подтягивается из probe. |
| `probe [--all\|--service NAME]` | `checker_probe.py` | Свой мини-чекер: записать тестовый `ctfcup{...}` → прочитать. Отвечает «патч сохранил бизнес-логику?». Тестовые флаги помечены `BWPROBE_*` и **никогда не сабмитятся**. |
| `patch apply\|rollback\|status\|diff` | `patchman.py` | Транзакция: backup → health+probe → apply → health+probe → commit **или авто-откат**. Журнал `state/patch_log.json`, бэкапы `ad/backups/`. |
| `submit check\|normalize\|report` | `submit_adapter.py` | Не сабмитит! Чистит/дедуплицирует флаги, выкидывает `BWPROBE_*`, читает `/api/filter_flags` и `/api/summary` S4DFarm, показывает accepted/expired и эффективность сплойтов. |
| `proxy [--tail\|--log FILE]` | `proxy_feed.py` | Пассивно читает логи ctf_proxy, считает источники/паттерны атак, пишет сигнатуры в `ad/exploits_incoming/` — это разведка для своего патча, **не блокировка**. |
| `roles init\|show\|set\|clear` | `roles.py` | Кто владелец сервиса: `attack / patch / watch`. Состояние `state/roles.json`. |
| `watch [--loop\|--tmux]` | `watch.py` | Один экран: сервисы, состояние, probe, роли, патчи, атаки, ответы S4DFarm. `--tmux` поднимает 3 панели. |
| `analyzer` | `analyzer/` | Веб-анализатор трафика/логов: ingest pcap/логов + live capture, TCP reassembly/Follow Stream, флаги и flag_id, роли checker/team, checker-vs-team diff, кластеры, timeline, export/replay, YARA/Suricata-like dry-run rules, Telegram/Discord/Mattermost. Запуск на vulnbox, просмотр по SSH tunnel. |
| `bootstrap` | `ad.sh` | Быстрый старт за 5 минут в первый закрытый час. |

Всё состояние — локально в `ad/state/*.json`, без баз и агентов. Скрипты идут с `--config`, `AD_CONFIG` и работают на чистом Python 3 + PyYAML (есть fallback-парсер).

---

## <font color="#ff0037">🔗 ИНТЕГРАЦИЯ С S4DFARM И CTF_PROXY</font>

**S4DFarm** (`~/S4DFarm`, C4T-BuT-S4D) остаётся единственным сабмитером:

- `inventory.py` генерирует `TEAMS` в формате `{'Team #i': '10.60.i.3'}` — ровно как в `server/app/config.py`;
- сплойт получает host первым аргументом, печатает флаги в stdout/stderr, **flush обязателен** (`print(..., flush=True)`);
- `start_sploit.py` сам тянет конфиг и отправляет флаги через `POST /api/post_flags`; `attack_period < FLAG_LIFETIME`;
- адаптер читает только GET-эндпоинты `/api/filter_flags`, `/api/summary` с заголовком `Authorization: <SERVER_PASSWORD>` (как в `server/app/auth.py`);
- не duplicate-логика: `/ad` не запускает сплойты и не пишет в `/post_flags`.

**ctf_proxy** — только пассивно:

- `proxy.passive_only: true` в конфиге; в сгенерированном конфиге `dos.enabled: false`, `verbose: true`;
- поток логов разбирается в `proxy_attacks.json`, уникальные паттерны — в `exploits_incoming/`;
- **не ставим прокси в разрыв поверх своего сервиса с фильтрацией**: это прямо запрещено п.16.

---

## <font color="#ff0037">📟 ПРИМЕРЫ КОМАНД</font>

```bash
# через Blackwall (из корня проекта), работает и без root:
./blackwall.sh -A bootstrap
./blackwall.sh -A health --baseline
./blackwall.sh -A probe --all
./blackwall.sh -A patch apply --service example-web --patch ./fix.diff
./blackwall.sh -A submit report --last 900
./blackwall.sh -A proxy --tail
./blackwall.sh -A roles set --service example-web --role patch --who teammate4
./blackwall.sh -A watch --tmux
./blackwall.sh -A analyzer --port 8088   # на vulnbox, потом ssh -L 8088:127.0.0.1:8088

# напрямую:
./ad/ad.sh inventory --scan
./ad/ad.sh health --watch
./ad/ad.sh submit normalize --in sploit.out --out clean.flags
```

Типичный сценарий патча:

```bash
./ad/ad.sh probe --service example-web          # ДО: UP
./ad/ad.sh patch apply --service example-web --src ./app.py.fixed
# при CORRUPT/DOWN patchman откатит сам и напишет в patch_log.json
./ad/ad.sh health                               # после: UP
```

---

## <font color="#ff0037">🧠 ПАМЯТКА ДЛЯ КОМАНДЫ В ДЕНЬ X</font>

1. **Час 1 (сеть закрыта):** снять baseline, настроить `probe` под каждый сервис, `roles init`, проверить, что S4DFarm видит свои же IP из `generated/teams.txt`.
2. **Сеть открылась:** включить `watch --tmux` на одном ноуте (дежурный), `proxy --tail` на другом (разведка), фарму — на остальных.
3. **Любой патч** — только через `patch apply`. `sed -i` на живом сервисе = лотерея `CORRUPT`.
4. **Подозрительный ответ** сервиса — сначала `health` + `probe`, потом решение: откат или патч. Не фильтруй чужой трафик, как бы ни хотелось.
5. **Обед:** в регламенте есть противоречие (VI.3 vs «игра не останавливается» в п.8) — уточнить у оргов, построить смены заранее.
6. **Свой флаг из probe не сабмитим:** `BWPROBE_*` вырезается `submit_adapter.py`.

---

<sub>«Same fate awaits your entire species» — но сервис останется UP.</sub>

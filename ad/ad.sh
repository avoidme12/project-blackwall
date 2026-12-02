#!/bin/bash
# ═══════════════════════════════════════════════════════════════════
# MX:// PROJECT BLACKWALL // AD  — единая точка входа Attack-Defense
# Дополняет S4DFarm (сабмит) и ctf_proxy (пассивные логи), не заменяет.
# Регламент 2.0/2.5 п.16: НЕ фильтруем трафик других команд.
# ═══════════════════════════════════════════════════════════════════
set -u
AD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON3:-python3}"
AD_CONFIG="${AD_CONFIG:-$AD_DIR/config.yaml}"
CFG=()
if [ -f "$AD_CONFIG" ]; then CFG=(--config "$AD_CONFIG"); fi

ad_help() {
  cat <<'EOF'

╓───[ MX:// ATTACK-DEFENSE ]────────────────────────────────────────╖
║  PROJECT BLACKWALL // AD    Кубок CTF России 2026, этап 2.5      ║
╙───────────────────────────────────────────────────────────────────✜

Использование: ./ad.sh <КОМАНДА> [аргументы]

  config              скопировать config.example.yaml -> config.yaml
  bootstrap           быстрый старт за сутки/в первый закрытый час
  inventory [--scan]  сеть/сервисы -> inventory.json + конфиги S4DFarm/proxy
  health [--baseline|--watch]   UP / CORRUPT / MUMBLE / DOWN своих сервисов
  probe [--all|--service NAME]  мини-чекер: флаг записался и читается?
  patch apply|rollback|status|diff   патч с backup/auto-rollback
  submit check|normalize|report      фильтр BWPROBE_* + ответы S4DFarm
  proxy [--tail|--log FILE]     ПАССИВНЫЙ разбор логов ctf_proxy
  roles init|show|set|clear     кто атакует / патчит / смотрит
  watch [--loop|--tmux]         единый экран правды для команды
  analyzer [--host H --port P]  веб-анализатор трафика/логов (SSH tunnel наружу)

Переменные:
  AD_CONFIG=/path/config.yaml   альтернативный конфиг (или --config у модулей)
  PYTHON3=/path/to/python       если системный python3 не подходит

Примеры:
  ./ad.sh config
  ./ad.sh inventory --scan
  ./ad.sh health --baseline
  ./ad.sh probe --all
  ./ad.sh patch apply --service web --patch fix.diff
  ./ad.sh submit report --last 900
  ./ad.sh roles init
  ./ad.sh watch --tmux
  ./ad.sh analyzer               # затем ssh -L 8088:127.0.0.1:8088 user@vulnbox

ЗАПРЕЩЕНО Регламентом 2.0/2.5 п.16: фильтровать трафик других команд.
Прокси используется только как логгер. Свои ноуты — Положение V.18, VI.5.
EOF
  exit 0
}

CMD="${1:-help}"
if [ "$CMD" != "help" ] && [ "$CMD" != "config" ]; then shift || true; fi

case "$CMD" in
  help|-h|--help|"") ad_help ;;
  config)
    if [ -f "$AD_DIR/config.yaml" ]; then
      echo "[AD] config.yaml уже есть: $AD_DIR/config.yaml"
    else
      cp "$AD_DIR/config.example.yaml" "$AD_DIR/config.yaml"
      echo "[AD+] создан config.yaml — теперь поправь схему сети/токен под финал"
    fi
    echo "[AD] мини-чеклист: network.my_team, host_template, submit.*, services[].probe, team.members"
    ;;
  bootstrap)
    echo "[AD] BOOTSTRAP: конфиг -> инвентарь -> эталон -> probe -> роли"
    [ -f "$AD_DIR/config.yaml" ] || cp "$AD_DIR/config.example.yaml" "$AD_DIR/config.yaml"
    CFG=(--config "$AD_DIR/config.yaml")
    "$PY" "$AD_DIR/inventory.py" --scan "${CFG[@]}" || true
    "$PY" "$AD_DIR/health.py" --baseline "${CFG[@]}" || true
    "$PY" "$AD_DIR/checker_probe.py" --all "${CFG[@]}" || true
    "$PY" "$AD_DIR/roles.py" init "${CFG[@]}" || true
    echo "[AD+] готово. Дальше: ./ad.sh watch --tmux"
    ;;
  inventory) exec "$PY" "$AD_DIR/inventory.py" "${CFG[@]}" "$@" ;;
  health)    exec "$PY" "$AD_DIR/health.py" "${CFG[@]}" "$@" ;;
  probe)     exec "$PY" "$AD_DIR/checker_probe.py" "${CFG[@]}" "$@" ;;
  patch)     exec "$PY" "$AD_DIR/patchman.py" "$@" "${CFG[@]}" ;;
  submit)    exec "$PY" "$AD_DIR/submit_adapter.py" "$@" "${CFG[@]}" ;;
  proxy)     exec "$PY" "$AD_DIR/proxy_feed.py" "${CFG[@]}" "$@" ;;
  roles)     exec "$PY" "$AD_DIR/roles.py" "$@" "${CFG[@]}" ;;
  watch)     exec "$PY" "$AD_DIR/watch.py" "${CFG[@]}" "$@" ;;
  analyzer)  exec "$AD_DIR/analyzer/run.sh" "$@" ;;
  *)
    echo "[AD!!] неизвестная команда: $CMD"
    ad_help
    ;;
esac

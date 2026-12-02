#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="$DIR/config.yaml"
[ -f "$CFG" ] || CFG="$DIR/config.example.yaml"
HOST="${ANALYZER_HOST:-}"
PORT="${ANALYZER_PORT:-}"
PASS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --config) CFG="$2"; shift 2 ;;
    --host) HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    *) PASS+=("$1"); shift ;;
  esac
done
ARGS=(--config "$CFG")
[ -n "$HOST" ] && ARGS+=(--host "$HOST")
[ -n "$PORT" ] && ARGS+=(--port "$PORT")
export PYTHONPATH="$DIR/backend${PYTHONPATH:+:$PYTHONPATH}"
echo "[MX:// ANALYZER] PROJECT BLACKWALL // AD ANALYZER"
echo "[MX:// ANALYZER] config=$CFG host=${HOST:-from-config} port=${PORT:-from-config}"
echo "[MX:// ANALYZER] SSH tunnel: ssh -L ${PORT:-8088}:127.0.0.1:${PORT:-8088} user@vulnbox"
exec python3 "$DIR/backend/server.py" "${ARGS[@]}" "${PASS[@]}"

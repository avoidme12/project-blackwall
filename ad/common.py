#!/usr/bin/env python3
"""PROJECT BLACKWALL // AD — shared core.

EDIT ME FIRST (за сутки до финала): все точки, которые зависят от
регламента Кубка, живут в config.yaml, а не в коде. Здесь — только
загрузка конфига, пути состояния, формат флага и вывод в тематике
Blackwall. Никакой логики фармы и прокси здесь нет: S4DFarm сабмитит,
ctf_proxy смотрит трафик, /ad отвечает за health/patch/probe/watch.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

AD_DIR = Path(__file__).resolve().parent
STATE_DIR = AD_DIR / "state"
BACKUP_DIR = AD_DIR / "backups"
GENERATED_DIR = AD_DIR / "generated"
INCOMING_DIR = AD_DIR / "exploits_incoming"

# Blackwall palette (core/colors.sh: TXT_*), без зависимости от bash.
R = "\033[38;2;255;45;45m"; M = "\033[38;2;255;130;130m"
S = "\033[38;2;255;180;180m"; V = "\033[38;2;120;20;30m"
G = "\033[38;2;120;255;160m"; Y = "\033[38;2;255;210;120m"
NC = "\033[0m"; IT = "\033[3m"
USE_COLOR = sys.stdout.isatty() and not os.getenv("NO_COLOR")

def c(colour: str, text: str) -> str:
    return f"{colour}{text}{NC}" if USE_COLOR else text

def banner(mode: str, extra: str = "") -> None:
    print(c(V, "\n╓───") + c(R, "[ MX:// ATTACK-DEFENSE ]") + c(V, "────────────────────────────────╖"))
    print(c(V, "║") + "  " + c(R, "PROJECT BLACKWALL // AD") + "  " + c(M, mode.upper()) + ("  " + c(S, extra) if extra else ""))
    print(c(V, "╙──────────────────────────────────────────────────────────────✜"))

def info(msg: str) -> None: print(f"{c(M, '[AD]')} {msg}")
def ok(msg: str) -> None: print(f"{c(G, '[AD+]')} {msg}")
def warn(msg: str) -> None: print(f"{c(Y, '[AD!]')} {msg}", file=sys.stderr)
def err(msg: str) -> None: print(f"{c(R, '[AD!!]')} {msg}", file=sys.stderr)

def _mini_yaml(text: str) -> dict:
    """Fallback-парсер подмножества YAML из config.example.yaml.
    Поддерживает: скаляры, вложенные dict по отступам, списки '- '.
    Если есть PyYAML — используется он, этот путь нужен на чистом ноуте."""
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except ImportError:
        pass
    root: dict = {}; stack: list[tuple[int, object]] = [(-1, root)]
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip()
        if not line.strip() or line.lstrip().startswith("#"): continue
        indent = len(line) - len(line.lstrip()); stripped = line.strip()
        while stack and indent <= stack[-1][0]: stack.pop()
        parent = stack[-1][1]
        if stripped.startswith("- "):
            item = stripped[2:].strip()
            if isinstance(parent, list): parent.append(item)
            continue
        if ":" not in stripped: continue
        key, _, val = stripped.partition(":"); key, val = key.strip(), val.strip()
        if isinstance(parent, dict):
            if val == "":
                nxt: dict = {}; parent[key] = nxt; stack.append((indent, nxt))
            elif val in ("[]",): parent[key] = []
            elif val.lower() in ("true", "false"): parent[key] = val.lower() == "true"
            else:
                try: parent[key] = int(val)
                except ValueError: parent[key] = val.strip("'\"")
    return root

def load_config(path: str | None = None) -> dict:
    p = Path(path) if path else (AD_DIR / "config.yaml")
    if not p.exists():
        p = AD_DIR / "config.example.yaml"
        warn(f"config.yaml не найден, использую {p.name} — скопируй и поправь под Кубок")
    cfg = _mini_yaml(p.read_text(encoding="utf-8"))
    cfg.setdefault("competition", {}); cfg.setdefault("network", {})
    cfg.setdefault("submit", {}); cfg.setdefault("services", [])
    cfg["_path"] = str(p)
    return cfg

def flag_regex(cfg: dict) -> re.Pattern:
    pat = (cfg.get("submit") or {}).get("flag_format") or r"ctfcup\{[A-Za-z0-9_!.-]+\}"
    return re.compile(pat)

def state_path(name: str) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True); return STATE_DIR / name

def load_json(name: str, default):
    p = state_path(name)
    try: return json.loads(p.read_text(encoding="utf-8"))
    except Exception: return default

def save_json(name: str, data) -> Path:
    p = state_path(name)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p); return p

def now() -> float: return time.time()
def ts() -> str: return time.strftime("%H:%M:%S")

def expand_host(template: str, team: int) -> str:
    """Шаблоны сети: '10.60.{team}.3' (как в S4DFarm), '10.10.{team}.10' и т.п."""
    return template.replace("{team}", str(team)).replace("{i}", str(team))

def my_host(cfg: dict) -> str:
    net = cfg.get("network") or {}
    tpl = net.get("host_template") or "10.60.{team}.3"
    return expand_host(tpl, int(net.get("my_team", 0)))

def team_hosts(cfg: dict) -> dict[str, str]:
    """Совместимо с S4DFarm CONFIG['TEAMS']: {'Team #i': ip}."""
    net = cfg.get("network") or {}
    tpl = net.get("host_template") or "10.60.{team}.3"
    count = int(net.get("team_count", 10)); start = int(net.get("team_start", 0))
    return {f"Team #{i}": expand_host(tpl, i) for i in range(start, start + count)}

def services(cfg: dict) -> list[dict]:
    out = []
    for i, svc in enumerate(cfg.get("services") or []):
        if isinstance(svc, dict):
            s = dict(svc); s.setdefault("name", f"svc{i+1}"); s.setdefault("port", 0)
            s.setdefault("proto", "http" if s.get("http") else "tcp")
            out.append(s)
    return out

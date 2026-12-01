#!/usr/bin/env python3
"""MX:// ROLES — кто за какой сервис отвечает прямо сейчас.

А/D в очном туре: 5 человек, 3 новичка, 7 часов атак. Без явных ролей
все смотрят на один сервис, а второй тихо уходит в DOWN. roles.py держит
простую таблицу в state/roles.json:

    service        attack        patch         watch
    web-1          @you          @teammate2    @teammate3

Команды:
  ./roles.py init                 # авто-распределение из config team.members
  ./roles.py show
  ./roles.py set --service web-1 --role patch --who teammate4
  ./roles.py set --service web-1 --role attack --none
  ./roles.py clear --service web-1
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import banner, c, err, info, load_config, load_json, ok, save_json, services, warn, M, S, G, Y

ROLES = ("attack", "patch", "watch")


def members(cfg: dict) -> list[str]:
    raw = (cfg.get("team") or {}).get("members") or ""
    return [m.strip().lstrip("@") for m in str(raw).replace(",", " ").split() if m.strip()]


def init(cfg: dict) -> dict:
    team = members(cfg); svcs = services(cfg); out = {}
    for i, svc in enumerate(svcs):
        out[svc["name"]] = {r: (team[(i + j) % len(team)] if team else "") for j, r in enumerate(ROLES)}
        out[svc["name"]]["since"] = time.time()
    save_json("roles.json", out); ok(f"роли инициализированы: {len(svcs)} сервисов, {len(team)} человек")
    return out


def show(state: dict) -> None:
    print(f"  {c(M, 'SERVICE'):24} {c(M, 'ATTACK'):16} {c(M, 'PATCH'):16} {c(M, 'WATCH'):16}")
    for name, r in state.items():
        if name.startswith("_"): continue
        cells = [r.get(role) or "—" for role in ROLES]
        print(f"  {name:24} " + " ".join(f"{x:16}" for x in cells))
    if not state: warn("ролей нет: ./roles.py init")


def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD roles")
    ap.add_argument("cmd", choices=["init", "show", "set", "clear"], nargs="?", default="show")
    ap.add_argument("--config"); ap.add_argument("--service"); ap.add_argument("--role", choices=ROLES)
    ap.add_argument("--who"); ap.add_argument("--none", action="store_true")
    a = ap.parse_args(); cfg = load_config(a.config); banner("roles", a.cmd)
    if a.cmd == "init": init(cfg); return 0
    state = load_json("roles.json", {})
    if a.cmd == "show": show(state); return 0
    if not a.service: err("нужен --service"); return 2
    if a.cmd == "clear":
        state.pop(a.service, None); save_json("roles.json", state); ok(f"{a.service}: роли сняты"); return 0
    if not a.role: err("нужен --role (attack|patch|watch)"); return 2
    who = "" if a.none else (a.who or "")
    if not who and not a.none: err("нужен --who ИЛИ --none"); return 2
    svc = state.setdefault(a.service, {r: "" for r in ROLES})
    svc[a.role] = who; svc["since"] = time.time()
    save_json("roles.json", state)
    ok(f"{a.service} / {a.role} -> {who or 'свободно'}")
    show(state)
    return 0


if __name__ == "__main__": raise SystemExit(main())

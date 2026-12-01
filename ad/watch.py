#!/usr/bin/env python3
"""MX:// WATCH — один экран правды для всей команды.

Собирает уже посчитанное состояние, НИКЕГО не атакует и ничего не блокирует:

  state/health.json         статусы UP / CORRUPT / MUMBLE / DOWN
  state/probe.json          результат мини-чекера (читается ли тестовый флаг)
  state/roles.json          кто атакует / патчит / смотрит
  state/patch_log.json      какие патчи коммичены/откачены
  state/proxy_attacks.json  пассивные атаки из логов ctf_proxy
  state/submit_report.json  ответы S4DFarm (/api/filter_flags, /api/summary)

  ./watch.py                # один кадр
  ./watch.py --loop         # обновление каждые N сек (по умолчанию 10)
  ./watch.py --tmux         # 3 панели: health --watch / proxy_feed --tail / watch --loop
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (AD_DIR, banner, c, load_config, load_json, my_host, G, M, R, S, V, Y, NC)

COLOURS = {"UP": G, "CORRUPT": Y, "MUMBLE": Y, "DOWN": R, "SKIP": S}


def bar(label: str, char: str = "─", width: int = 78) -> str:
    return c(V, char * max(0, width - len(label) - 3)) + c(R, f" {label} ") + c(V, "─" * 2)


def render(cfg: dict) -> None:
    comp = cfg.get("competition") or {}
    net = cfg.get("network") or {}
    health = load_json("health.json", {})
    probes = load_json("probe.json", {})
    roles = load_json("roles.json", {})
    patches = load_json("patch_log.json", [])
    attacks = load_json("proxy_attacks.json", {})
    submits = load_json("submit_report.json", {})
    svcs = sorted(set(list((health.get("services") or {}).keys()) + list(probes.keys()) + list(roles.keys())))
    host = net.get("my_host") or my_host(cfg)

    print(c(V, "\033[H\033[2J") if sys.stdout.isatty() else "")
    banner("watch", f"host={host}  team={net.get('my_team', '?')}")
    print(bar("MATCH CLOCK // REGLAMENT"))
    print(f"  {c(S, comp.get('name', 'ctfcup-2026'))}  |  раунд: {comp.get('round_seconds', '?')}с  |  "
          f"жизнь флага: {comp.get('flag_lifetime_seconds', '?')}с")
    print(f"  первый час: сеть закрыта = {comp.get('first_hour_closed', True)}  |  "
          f"пассивный proxy = {(cfg.get('proxy') or {}).get('passive_only', True)}  |  "
          f"РЕГЛАМЕНТ п.16: фильтрация чужого трафика ЗАПРЕЩЕНА")

    print(bar("SERVICES // STATE"))
    if not svcs:
        print("  нет данных: сначала ./ad.sh inventory и ./ad.sh health --baseline")
    print(f"  {c(M, 'SERVICE'):22} {c(M, 'STATE'):12} {c(M, 'PROBE'):10} {c(M, 'ATTACK'):12} {c(M, 'PATCH'):12} {c(M, 'WATCH'):12} MS")
    for name in svcs:
        h = (health.get("services") or {}).get(name, {})
        st = h.get("state", "—"); pr = probes.get(name, {}).get("state", "—")
        r = roles.get(name, {}) if isinstance(roles.get(name), dict) else {}
        colour = COLOURS.get(st, S)
        why = f"  {c(S, h.get('why', ''))}" if st not in ("UP", "—") else ""
        print(f"  {name:22} {c(colour, st):12} {c(COLOURS.get(pr, S), pr):10} "
              f"{str(r.get('attack') or '—'):12} {str(r.get('patch') or '—'):12} {str(r.get('watch') or '—'):12} "
              f"{h.get('ms', '—')}{why}")

    print(bar("PATCH QUEUE"))
    if patches:
        for e in patches[-6:]:
            res = str(e.get("result")); colour = G if res == "committed" else (Y if "rollback" in res else S)
            print(f"  {e.get('ts', '?')}  {c(M, str(e.get('service'))):22} {c(colour, res)}")
    else:
        print("  патчей ещё не было — patchman пишет журнал сюда")

    print(bar("INCOMING // PASSIVE PROXY FEED (НЕ БЛОКИРУЕМ)"))
    srcs = attacks.get("sources") or []; pats = attacks.get("patterns") or []
    if srcs:
        print("  источники: " + ", ".join(f"{ip}:{n}" for ip, n in srcs[:6]))
    if pats:
        print("  паттерны: " + ", ".join(f"{n}:{k}" for n, k in pats[:6]))
    if not srcs and not pats:
        print("  тихо. Логи ctf_proxy пока пусты или proxy_feed не запускался")

    print(bar("FLAGS // S4DFarm ADAPTER"))
    if submits:
        print(f"  всего флагов: {submits.get('total', '?')}  |  "
              + "  ".join(f"{k}:{v}" for k, v in (submits.get("counts") or {}).items()))
        print("  сабмитит S4DFarm; adapter только убирает BWPROBE_* и показывает ответы")
    else:
        print("  отчёта нет: ./ad.sh submit report")

    print(bar("TEAM CHANNEL"))
    print("  держи связь голосом; подозрительное изменение ответа -> в чат команды, не в чат оргов")
    print(c(V, "╙" + "─" * 74 + "✜") + "\n")


def tmux_session(cfg: dict) -> int:
    session = "blackwall-ad"
    if subprocess.run(["tmux", "has-session", "-t", session], capture_output=True).returncode == 0:
        subprocess.run(["tmux", "attach", "-t", session]); return 0
    py = sys.executable; ad = str(AD_DIR)
    base = ["tmux", "new-session", "-d", "-s", session]
    cmd = base + [f"{py} {ad}/watch.py --loop"]
    if subprocess.run(cmd).returncode != 0:
        err("tmux не найден — используй ./ad.sh watch --loop"); return 2
    subprocess.run(["tmux", "split-window", "-h", "-t", session, "-c", str(AD_DIR),
                    f"{py} {ad}/health.py --watch"])
    subprocess.run(["tmux", "split-window", "-v", "-t", session, "-c", str(AD_DIR),
                    f"{py} {ad}/proxy_feed.py --tail"])
    subprocess.run(["tmux", "select-layout", "-t", session, "even-horizontal"])
    print("MX:// tmux-сессия blackwall-ad создана. Подключение: tmux attach -t blackwall-ad")
    subprocess.run(["tmux", "attach", "-t", session]); return 0


def err(msg: str) -> None: print(f"[AD!!] {msg}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD watch")
    ap.add_argument("--config"); ap.add_argument("--loop", action="store_true")
    ap.add_argument("--tmux", action="store_true"); ap.add_argument("--interval", type=int, default=10)
    a = ap.parse_args(); cfg = load_config(a.config); banner("watch", "boot")
    if a.tmux: return tmux_session(cfg)
    while True:
        render(cfg)
        if not a.loop: break
        time.sleep(a.interval or 10)
    return 0


if __name__ == "__main__": raise SystemExit(main())

#!/usr/bin/env python3
"""MX:// HEALTH — UP / MUMBLE / CORRUPT / DOWN по Регламенту 2.0/2.5 п.12.

S4DFarm узнаёт о проблеме только когда перестали прилетать флаги.
health.py узнаёт раньше: опрашивает СВОИ сервисы, сравнивает ответ
с эталоном первого (закрытого) часа и пишет state/health.json.

  ./health.py --baseline   # первый час: снять эталон, пока сеть закрыта
  ./health.py              # один проход
  ./health.py --watch      # цикл, интервал из config.health.interval_seconds
Состояния: UP — как эталон; MUMBLE — отвечает, но не так; DOWN — нет связи;
CORRUPT — жив, но checker_probe не смог прочитать свой тестовый флаг
(см. checker_probe.py --all, результат читается из state/probe.json).
"""
from __future__ import annotations
import argparse, hashlib, socket, sys, time, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import banner, c, err, info, load_config, load_json, my_host, ok, save_json, services, warn, G, M, R, S, Y

def fetch(svc: dict, host: str, timeout: float) -> dict:
    port = int(svc.get("port") or 0)
    t0 = time.time()
    try:
        if svc.get("proto") == "http" or svc.get("http"):
            url = f"http://{host}:{port}{svc.get('path') or '/'}"
            req = urllib.request.Request(url, headers={"User-Agent": "blackwall-ad-health"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(65536).decode(errors="replace")
                return {"ok": True, "status": r.status, "body": body, "ms": round((time.time()-t0)*1000)}
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            try: data = s.recv(4096).decode(errors="replace")
            except Exception: data = ""
            return {"ok": True, "status": None, "body": data, "ms": round((time.time()-t0)*1000)}
    except Exception as e:
        return {"ok": False, "status": None, "body": "", "ms": round((time.time()-t0)*1000), "error": str(e)[:120]}

def digest(body: str) -> str:
    return hashlib.sha256(body.encode(errors="replace")).hexdigest()[:16]

def run_once(cfg: dict) -> dict:
    host = (cfg.get("network") or {}).get("my_host") or my_host(cfg)
    timeout = float((cfg.get("health") or {}).get("timeout_seconds", 3))
    baseline = load_json("baseline.json", {})
    probes = load_json("probe.json", {})
    out = {"ts": time.time(), "host": host, "services": {}}
    for svc in services(cfg):
        name = svc["name"]; r = fetch(svc, host, timeout)
        exp = svc.get("expect_substring") or ""
        base = baseline.get(name) or {}
        if not r["ok"]:
            state, why = "DOWN", r.get("error", "no connect")
        elif exp and exp not in r["body"]:
            state, why = "MUMBLE", f"expect_substring {exp!r} not in response"
        elif base and base.get("digest") and digest(r["body"]) != base["digest"] and not exp:
            state, why = "MUMBLE", "response digest != baseline (проверь, это может быть нормальная динамика)"
        elif probes.get(name, {}).get("state") == "CORRUPT":
            state, why = "CORRUPT", "checker_probe: тестовый флаг не читается"
        else:
            state, why = "UP", "ok"
        out["services"][name] = {"state": state, "why": why, "ms": r["ms"], "status": r["status"], "digest": digest(r["body"])}
        colour = G if state == "UP" else (Y if state in ("MUMBLE", "CORRUPT") else R)
        print(f"  {c(M, name):28} {c(colour, state):18} {r['ms']:>5}ms  {c(S, why)}")
    save_json("health.json", out)
    return out

def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD health")
    ap.add_argument("--config"); ap.add_argument("--baseline", action="store_true"); ap.add_argument("--watch", action="store_true")
    a = ap.parse_args(); cfg = load_config(a.config); banner("health", "baseline" if a.baseline else "watch" if a.watch else "once")
    if a.baseline:
        host = (cfg.get("network") or {}).get("my_host") or my_host(cfg)
        timeout = float((cfg.get("health") or {}).get("timeout_seconds", 3)); base = {}
        for svc in services(cfg):
            r = fetch(svc, host, timeout)
            base[svc["name"]] = {"digest": digest(r["body"]), "status": r["status"], "sample": r["body"][:500]}
            info(f"baseline {svc['name']}: {'ok' if r['ok'] else 'FAIL ' + r.get('error','')}")
        save_json("baseline.json", base); ok("эталон сохранён в state/baseline.json — делай это в первый закрытый час"); return 0
    interval = int((cfg.get("health") or {}).get("interval_seconds", 10))
    while True:
        run_once(cfg)
        if not a.watch: break
        time.sleep(interval)
    return 0

if __name__ == "__main__": raise SystemExit(main())

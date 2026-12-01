#!/usr/bin/env python3
"""MX:// CHECKER PROBE — твой мини-чекер. Главный модуль /ad.

Отвечает на один вопрос ДО патча и ПОСЛЕ него: сервис всё ещё умеет
принять флаг и отдать его обратно? Если нет — это CORRUPT по регламенту,
и patchman.py сам откатит патч. Ни S4DFarm, ни ctf_proxy этого не проверяют.

Настройка на сервис — секция probe в config.yaml:
  probe.kind: http | tcp | none
  http: write_method/write_path/write_body c {flag} и {id},
        read_path c {id}, id_json_path — где в ответе лежит id записи.
  tcp:  write_line / read_line c {flag}/{id} (одна строка = один запрос).
Тестовый флаг генерится из формата submit.flag_format, помечается
в state/probe.json и НИКОГДА не сабмитится (см. submit_adapter.py).

  ./checker_probe.py --service example-web
  ./checker_probe.py --all
"""
from __future__ import annotations
import argparse, json, re, secrets, socket, sys, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import banner, err, info, load_config, load_json, my_host, ok, save_json, services, warn

def make_flag(cfg: dict) -> str:
    token = "BWPROBE_" + secrets.token_hex(6)
    fmt = (cfg.get("submit") or {}).get("flag_format") or ""
    return f"ctfcup{{{token}}}" if "ctfcup" in fmt else token

def dig(obj, path: str):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict): cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit(): cur = cur[int(part)]
        else: return None
    return cur

def http_probe(svc: dict, host: str, flag: str, timeout: float) -> tuple[bool, str]:
    p = svc.get("probe") or {}; base = f"http://{host}:{int(svc.get('port') or 0)}"
    body = (p.get("write_body") or "{flag}").replace("{flag}", flag).encode()
    req = urllib.request.Request(base + (p.get("write_path") or "/"), data=body, method=p.get("write_method", "POST"), headers={"Content-Type": "application/json", "User-Agent": "blackwall-ad-probe"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: raw = r.read().decode(errors="replace")
    except Exception as e: return False, f"write failed: {e}"
    rec_id = ""
    if p.get("id_json_path"):
        try: rec_id = str(dig(json.loads(raw), p["id_json_path"]) or "")
        except Exception: rec_id = ""
    if not rec_id:
        m = re.search(r"\b[0-9a-fA-F-]{6,}\b|\b\d+\b", raw); rec_id = m.group(0) if m else ""
    read_path = (p.get("read_path") or "/").replace("{id}", rec_id).replace("{flag}", flag)
    try:
        with urllib.request.urlopen(base + read_path, timeout=timeout) as r: out = r.read().decode(errors="replace")
    except Exception as e: return False, f"read failed: {e}"
    return (flag in out), ("flag round-trip ok" if flag in out else "flag NOT in read response — CORRUPT risk")

def tcp_probe(svc: dict, host: str, flag: str, timeout: float) -> tuple[bool, str]:
    p = svc.get("probe") or {}; port = int(svc.get("port") or 0)
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(((p.get("write_line") or "{flag}").replace("{flag}", flag) + "\n").encode())
            first = s.recv(8192).decode(errors="replace")
            if flag in first: return True, "flag echoed on write"
            s.sendall(((p.get("read_line") or "{flag}").replace("{flag}", flag) + "\n").encode())
            out = s.recv(8192).decode(errors="replace")
            return (flag in out), ("flag round-trip ok" if flag in out else "flag NOT in read response — CORRUPT risk")
    except Exception as e: return False, f"tcp failed: {e}"

def probe_one(cfg: dict, svc: dict) -> dict:
    host = (cfg.get("network") or {}).get("my_host") or my_host(cfg)
    timeout = float((cfg.get("health") or {}).get("timeout_seconds", 3))
    kind = (svc.get("probe") or {}).get("kind", "none")
    if kind == "none": return {"state": "SKIP", "why": "probe.kind=none — настрой probe в config.yaml под API сервиса"}
    flag = make_flag(cfg)
    ok_, why = (http_probe if kind == "http" else tcp_probe)(svc, host, flag, timeout)
    return {"state": "UP" if ok_ else "CORRUPT", "why": why, "test_flag": flag}

def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD checker probe")
    ap.add_argument("--config"); ap.add_argument("--service"); ap.add_argument("--all", action="store_true")
    a = ap.parse_args(); cfg = load_config(a.config); banner("checker-probe")
    state = load_json("probe.json", {}); rc = 0
    for svc in services(cfg):
        if a.service and svc["name"] != a.service: continue
        res = probe_one(cfg, svc); state[svc["name"]] = res
        (ok if res["state"] in ("UP", "SKIP") else err)(f"{svc['name']}: {res['state']} — {res['why']}")
        if res["state"] == "CORRUPT": rc = 2
    save_json("probe.json", state); return rc

if __name__ == "__main__": raise SystemExit(main())

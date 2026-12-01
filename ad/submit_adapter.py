#!/usr/bin/env python3
"""MX:// SUBMIT ADAPTER — тонкий слой над S4DFarm, НЕ замена фармы.

S4DFarm уже получает флаги из сплойтов и сам их сабмитит. Здесь делается
только то, чего фарма не делает:

  1. normalize  — вытащить ctfcup{...} из любого текста, убрать дубли
                  и ВСЕГДА выкинуть тестовые флаги checker_probe (BWPROBE_*),
                  чтобы свой же probe-флаг не улетел в проверяющую систему;
  2. report     — прочитать /api/filter_flags и /api/summary S4DFarm,
                  показать accepted/duplicate/expired по сплойтам
                  и записать state/submit_report.json;
  3. check      — проверить флаг(и) без сабмита.

НЕ делаем здесь: запуск сплойтов, POST /api/post_flags, прямую отправку в
проверяющую систему. Это остаётся S4DFarm (client/start_sploit.py и
server/app/tasks.py).

Примеры:
  ./submit_adapter.py check 'flag ctfcup{secret} ctfcup{BWPROBE_deadbeef}'
  ./submit_adapter.py normalize --in sploit.out --out clean.flags
  ./submit_adapter.py report --last 900
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (banner, c, err, flag_regex, info, load_config, load_json,
                    ok, save_json, warn, G, M, R, S, Y)

PROBE_MARKER = "BWPROBE_"


def is_probe_flag(flag: str) -> bool:
    return PROBE_MARKER in flag.upper()


def normalize_text(text: str, cfg: dict) -> list[str]:
    """Вернуть уникальные валидные флаги из произвольного текста."""
    seen: set[str] = set(); out: list[str] = []
    rx = flag_regex(cfg)
    for m in rx.finditer(text or ""):
        flag = m.group(0).strip()
        if is_probe_flag(flag):
            warn(f"выкинут тестовый флаг checker_probe: {flag}")
            continue
        if flag in seen:
            continue
        seen.add(flag); out.append(flag)
    return out


def read_source(src: str | None) -> str:
    if not src or src == "-":
        return sys.stdin.read()
    p = Path(src).expanduser()
    if p.is_dir():
        chunks = []
        for f in sorted(p.rglob("*")):
            if f.is_file() and f.stat().st_size < 8 * 1024 * 1024:
                try: chunks.append(f.read_text(encoding="utf-8", errors="replace"))
                except Exception: pass
        return "\n".join(chunks)
    if not p.exists():
        err(f"нет файла/каталога: {src}"); return ""
    return p.read_text(encoding="utf-8", errors="replace")


def farm(cfg: dict) -> tuple[str, str]:
    url = ((cfg.get("farm") or {}).get("server_url") or "http://localhost:5000").rstrip("/")
    pwd = (cfg.get("farm") or {}).get("server_password") or os.getenv("SERVER_PASSWORD") or ""
    return url, pwd


def api_get(cfg: dict, endpoint: str, params: dict | None = None) -> dict:
    url, pwd = farm(cfg)
    q = urllib.parse.urlencode(params or {})
    req = urllib.request.Request(url + endpoint + ("?" + q if q else ""),
                                 headers={"Authorization": pwd, "User-Agent": "blackwall-ad-submit"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode(errors="replace"))


def status_map() -> dict[str, str]:
    # S4DFarm server/app/models.py: FlagStatus
    return {"QUEUED": "в очереди сабмита", "SUBMITTED": "отправлен",
            "ACCEPTED": "принят ✓", "WRONG_FLAGS": "неверный/старый",
            "ERROR": "ошибка сабмита", "TIMEOUT": "таймаут"}


def report(cfg: dict, last: int | None) -> int:
    params: dict[str, object] = {"page_size": 100, "page": 1}
    if last: params["last"] = last
    try:
        data = api_get(cfg, "/api/filter_flags", params)
        summary = api_get(cfg, "/api/summary", {"last": str(last)} if last else {})
    except Exception as e:
        err(f"S4DFarm API недоступен ({e}) — проверь farm.server_url и SERVER_PASSWORD")
        return 2
    smap = status_map(); counts: dict[str, int] = {}
    for f in data.get("flags", []):
        st = str(f.get("status", "?")); counts[st] = counts.get(st, 0) + 1
    out = {"ts": __import__("time").time(), "total": data.get("total"), "counts": counts,
           "flags": data.get("flags", []), "summary": summary}
    save_json("submit_report.json", out)
    info(f"флагов в S4DFarm: {data.get('total')} (показано {len(data.get('flags', []))})")
    for st, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {c(M, st):18} {n:>5}  {smap.get(st, '')}")
    print(f"  {c(S, 'по сплойтам / командам (/api/summary)')}:")
    for s in summary if isinstance(summary, list) else []:
        print(f"  {c(M, str(s.get('sploit_name'))):24} " +
              "; ".join(f"{t['team']}: {str(t.get('team_status','')).strip()[:60]}" for t in s.get("teams", [])[:4]))
    if last: info(f"окно: последние {last} сек")
    ok("report -> state/submit_report.json")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD submit adapter")
    ap.add_argument("mode", choices=["check", "normalize", "report"])
    ap.add_argument("flags", nargs="*", help="флаги для check (или '-' для stdin)")
    ap.add_argument("--config"); ap.add_argument("--in", dest="src"); ap.add_argument("--out", dest="dst")
    ap.add_argument("--last", type=int, help="окно для report, секунд")
    a = ap.parse_args(); cfg = load_config(a.config)
    banner("submit-adapter", "S4DFarm сабмитит — я только фильтрую")
    if a.mode == "report":
        return report(cfg, a.last)
    raw = " ".join(a.flags) if a.flags else read_source(a.src if a.src != "-" else None)
    if not raw and a.flags and a.flags[0] == "-": raw = sys.stdin.read()
    flags = normalize_text(raw, cfg)
    if a.dst:
        p = Path(a.dst).expanduser(); p.write_text("\n".join(flags) + ("\n" if flags else ""), encoding="utf-8")
        ok(f"{len(flags)} флагов -> {p} (можно скормить S4DFarm, но помни: он сабмитит сам)")
    for f in flags: print(f"  {c(G, f)}")
    if not flags: warn("валидных флагов нет (проверь submit.flag_format в config.yaml)")
    else: info(f"итого {len(flags)} уникальных, не сабмитирую — это делает S4DFarm")
    return 0 if flags else 1


if __name__ == "__main__": raise SystemExit(main())

#!/usr/bin/env python3
"""MX:// PROXY FEED — пассивная разведка по логам ctf_proxy. БЕЗ БЛОКИРОВОК.

Регламент 2.0/2.5 п.16: «Командам запрещено фильтровать трафик от других
Команд». Поэтому здесь НЕТ iptables / drop / reset / DoS. ctf_proxy работает
только как логгер (verbose + keyword), а этот модуль:

  * читает proxy/log.txt (или --log FILE),
  * считает источники атак, паттерны (LFI/SQLi/RCE/сканирование),
  * пишет state/proxy_attacks.json,
  * складывает уникальные сигнатуры в exploits_incoming/*.txt — это
    разведка для СВОЕГО патчинга, а не фильтрация чужого трафика.

  ./proxy_feed.py                  # один проход
  ./proxy_feed.py --tail           # следить за логом
  ./proxy_feed.py --log /path/log.txt
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (INCOMING_DIR, banner, c, err, info, load_config, load_json,
                    ok, save_json, warn, G, M, R, S, Y)

PATTERNS = {
    "LFI/traversal": re.compile(r"(\.\./|/etc/passwd|%2e%2e|file://)", re.I),
    "SQLi": re.compile(r"(union\s+select|'\s*or\s*'?1|or\s+1=1|sleep\()", re.I),
    "RCE/cmd": re.compile(r"(;\s*(cat|id|sh|bash|curl|wget)|\$\(|`|/bin/sh)", re.I),
    "XXE/SSRF": re.compile(r"(<!entity|169\.254\.169\.254|file:///)", re.I),
    "scan/fuzz": re.compile(r"(sqlmap|nmap|ffuf|gobuster|nikto|dirbuster)", re.I),
    "blackwall-keyword": re.compile(r"BLACKWALL", re.I),
}
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def default_log(cfg: dict) -> Path:
    proxy = cfg.get("proxy") or {}
    base = Path((proxy.get("path") or "~/ctf_proxy")).expanduser()
    return Path(os.path.expandvars(proxy.get("log_file") or "proxy/log.txt")).expanduser() if os.path.isabs(str(proxy.get("log_file") or "")) else base / (proxy.get("log_file") or "proxy/log.txt")


def parse_lines(lines: list[str]) -> tuple[Counter, Counter, dict[str, list[str]]]:
    ips: Counter = Counter(); kinds: Counter = Counter(); samples: dict[str, list[str]] = {}
    for line in lines:
        for ip in set(IP_RE.findall(line)):
            ips[ip] += 1
        for name, rx in PATTERNS.items():
            if rx.search(line):
                kinds[name] += 1
                bucket = samples.setdefault(name, [])
                if len(bucket) < 5:
                    bucket.append(line.strip()[:200])
    return ips, kinds, samples


def write_signatures(samples: dict[str, list[str]]) -> list[Path]:
    state = load_json("proxy_signature_index.json", {})
    written = []
    for name, lines in samples.items():
        for line in lines:
            key = hashlib.sha256(line.encode()).hexdigest()[:12]
            if key in state: continue
            p = INCOMING_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{name.replace('/', '_')}-{key}.txt"
            INCOMING_DIR.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# {name} — замечено в пассивном логе ctf_proxy, НЕ блокировать!\n{line}\n", encoding="utf-8")
            state[key] = str(p); written.append(p)
    save_json("proxy_signature_index.json", state)
    return written


def render(ips: Counter, kinds: Counter, samples: dict[str, list[str]], src: Path, n: int) -> None:
    info(f"пассивный лог: {src} ({n} строк)  |  Регламент п.16: НЕ фильтруем трафик")
    print(f"  {c(M, 'ИСТОЧНИКИ АТАК'):28} {c(S, 'пакетов/строк')}")
    for ip, cnt in ips.most_common(12):
        host = "свой/сервис" if ip.startswith(("127.", "10.60.", "192.168.")) else ip
        print(f"    {ip:18} {cnt:>6}  {host}")
    print(f"  {c(M, 'ПАТТЕРНЫ')}:")
    for name, cnt in kinds.most_common():
        print(f"    {name:22} {cnt:>6}")
        for s in samples.get(name, [])[:2]:
            print(f"      {c(S, s)}")
    if not ips and not kinds: warn("паттернов не найдено — проверь, что ctf_proxy пишет verbose-логи")


def read_all(p: Path) -> list[str]:
    try: return p.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError: return []
    except Exception as e: err(f"не могу прочитать {p}: {e}"); return []


def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD passive proxy feed")
    ap.add_argument("--config"); ap.add_argument("--log"); ap.add_argument("--tail", action="store_true")
    ap.add_argument("--no-signatures", action="store_true")
    a = ap.parse_args(); cfg = load_config(a.config)
    banner("proxy-feed", "PASSIVE ONLY / NO BLOCK")
    src = Path(a.log).expanduser() if a.log else default_log(cfg)
    if (cfg.get("proxy") or {}).get("passive_only") is False:
        warn("в config.yaml passive_only=false — это нарушение Регламента п.16, включи true")
    last_n = 0
    while True:
        lines = read_all(src)
        if len(lines) < last_n: last_n = 0
        fresh = lines[last_n:]; last_n = len(lines)
        if fresh or not a.tail:
            ips, kinds, samples = parse_lines(fresh if a.tail else lines)
            render(ips, kinds, samples, src, len(fresh if a.tail else lines))
            save_json("proxy_attacks.json", {"ts": time.time(), "sources": ips.most_common(), "patterns": kinds.most_common(), "samples": samples})
            if not a.no_signatures:
                w = write_signatures(samples)
                if w: ok(f"сигнатуры -> {len(w)} файлов в ad/exploits_incoming/ (изучай у себя, не блокируй чужое)")
        if not a.tail: break
        time.sleep(2)


if __name__ == "__main__": raise SystemExit(main())

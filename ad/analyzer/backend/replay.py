#!/usr/bin/env python3
"""Interactive replay/repeater. Только по явному действию аналитика.

По умолчанию выключен (replay.enabled: false), чтобы случайно не отправить
чужой эксплойт не туда. Это не блокировка и не фильтрация трафика.
"""
from __future__ import annotations
import ipaddress
import socket
import time


def _allowed(cfg: dict, target: str) -> tuple[bool, str]:
    r = cfg.get("replay") or {}
    if not r.get("enabled"):
        return False, "replay.enabled=false — включи в config.yaml (только для lab/своих целей)"
    nets = r.get("allowed_targets") or []
    if not nets:
        return True, ""
    try:
        addr = ipaddress.ip_address(target)
    except ValueError:
        return False, "target должен быть IP"
    for n in nets:
        try:
            if addr in ipaddress.ip_network(str(n), strict=False):
                return True, ""
        except Exception:
            if str(n) == target:
                return True, ""
    return False, f"target {target} не в replay.allowed_targets"


def send(cfg: dict, target: str, port: int, payload: bytes, timeout: float | None = None) -> dict:
    ok, err = _allowed(cfg, target)
    if not ok:
        return {"ok": False, "error": err}
    to = float(timeout or (cfg.get("replay") or {}).get("timeout") or 5)
    started = time.time()
    try:
        with socket.create_connection((target, int(port)), timeout=to) as s:
            s.settimeout(to)
            if payload:
                s.sendall(payload)
            chunks = []
            total = 0
            while total < 4_000_000:
                try:
                    data = s.recv(65536)
                except socket.timeout:
                    break
                if not data:
                    break
                chunks.append(data)
                total += len(data)
            raw = b"".join(chunks)
            return {
                "ok": True, "target": target, "port": int(port), "sent": len(payload),
                "received": len(raw), "elapsed": round(time.time() - started, 3),
                "response_b64": __import__("base64").b64encode(raw).decode("ascii"),
                "response_text": raw.decode("utf-8", "replace")[:100_000],
                "response_hex": " ".join(f"{b:02x}" for b in raw[:4096]),
            }
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "sent": len(payload)}

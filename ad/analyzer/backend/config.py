#!/usr/bin/env python3
"""Blackwall AD Analyzer — config loader (stdlib, no PyYAML required for basic use)."""
from __future__ import annotations
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_DIR = BASE_DIR / "state"
CAP_DIR = BASE_DIR / "captures"
RULES_DIR = BASE_DIR / "rules"
ASSETS_DIR = BASE_DIR / "frontend" / "assets"


def _mini_yaml(text: str) -> dict:
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except Exception:
        pass
    root: dict = {}; stack: list[tuple[int, object]] = [(-1, root)]
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = raw.split(" #", 1)[0].rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if stripped.startswith("- "):
            item = stripped[2:].strip()
            if isinstance(parent, list):
                # "- key: value" — элемент-словарь (например flag_ids)
                if ":" in item and not item.startswith(("http://", "https://")):
                    k, _, v = item.partition(":")
                    d: dict = {k.strip().strip("'\""): _val(v)}
                    parent.append(d)
                    stack.append((indent, d))
                else:
                    parent.append(_val(item))
            continue
        if ":" not in stripped:
            continue
        key, _, val = stripped.partition(":")
        key, val = key.strip(), val.strip()
        if isinstance(parent, dict):
            if val == "":
                # заглядываем вперёд: если дальше идут "- " — это список
                nxt_key: object = {}
                for j in range(i + 1, len(lines)):
                    nxt = lines[j].split(" #", 1)[0].rstrip()
                    if not nxt.strip() or nxt.lstrip().startswith("#"):
                        continue
                    n_indent = len(nxt) - len(nxt.lstrip())
                    if n_indent <= indent:
                        break
                    if nxt.strip().startswith("- "):
                        nxt_key = []
                    break
                parent[key] = nxt_key
                stack.append((indent, nxt_key))
            else:
                parent[key] = _val(val)
    return root


def _split_inline(s: str) -> list[str]:
    out, cur, quote = [], "", ""
    for ch in s:
        if quote:
            cur += ch
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
            cur += ch
        elif ch == ",":
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _val(s: str):
    s = s.strip()
    if s == "":
        return ""
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none", "~"):
        return None
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        return [_val(x) for x in _split_inline(inner)] if inner else []
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        out = {}
        for part in _split_inline(inner):
            if ":" in part:
                k, _, v = part.partition(":")
                out[k.strip().strip("'\"")] = _val(v)
        return out
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            import json
            return json.loads(s)
        except Exception:
            return s[1:-1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    try:
        return int(s)
    except Exception:
        try:
            return float(s)
        except Exception:
            return s


def load_config(path: str | None = None) -> dict:
    p = Path(path) if path else (BASE_DIR / "config.yaml")
    if not p.exists():
        p = BASE_DIR / "config.example.yaml"
    cfg = _mini_yaml(p.read_text(encoding="utf-8", errors="replace")) if p.exists() else {}
    cfg.setdefault("listen_host", "127.0.0.1")
    cfg.setdefault("listen_port", 8088)
    cfg.setdefault("db_path", "state/analyzer.db")
    cfg.setdefault("game", {})
    cfg.setdefault("network", {})
    cfg.setdefault("capture", {})
    cfg.setdefault("ingest", {})
    cfg.setdefault("alerts", {})
    cfg.setdefault("waf", {"mode": "disabled", "allow_active_block": False})
    cfg["_base_dir"] = str(BASE_DIR)
    cfg["_config_path"] = str(p)
    return cfg


def db_path(cfg: dict) -> Path:
    return (BASE_DIR / cfg.get("db_path", "state/analyzer.db")).resolve()

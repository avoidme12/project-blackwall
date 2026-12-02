#!/usr/bin/env python3
"""Dry-run rule engine: contains | regex | yara_like | suricata_like.

Активная блокировка намеренно отсутствует: движок только ищет совпадения
и возвращает snippet для аналитика. См. регламент п.16.
"""
from __future__ import annotations
import re
from typing import Any


def _decode_hex_pattern(tokens: str) -> bytes | None:
    out = bytearray()
    for tok in tokens.split():
        tok = tok.strip()
        if not tok or tok in ("??", "?"):
            out.append(0)
            continue
        if tok.startswith("?") or tok.endswith("?"):
            # nibble wildcard — упрощаем до 0
            out.append(0)
            continue
        try:
            out.append(int(tok, 16))
        except ValueError:
            return None
    return bytes(out) or None


def _yara_parts(pattern: str) -> tuple[list[str], list[bytes]]:
    strings: list[str] = []
    hexes: list[bytes] = []
    # $a = "text" [modifiers]
    for m in re.finditer(r'\$\w+\s*=\s*"((?:[^"\\]|\\.)*)"', pattern):
        txt = m.group(1).encode("utf-8").decode("unicode_escape", "replace")
        strings.append(txt)
    # $a = { 90 90 ?? }
    for m in re.finditer(r"\$\w+\s*=\s*\{([^}]*)\}", pattern):
        hx = _decode_hex_pattern(m.group(1))
        if hx:
            hexes.append(hx)
    # allow plain quoted strings without $a (short form)
    if not strings and not hexes:
        for m in re.finditer(r'"((?:[^"\\]|\\.)*)"', pattern):
            strings.append(m.group(1).encode("utf-8").decode("unicode_escape", "replace"))
    return strings, hexes


def _suricata_parts(pattern: str) -> tuple[list[bytes], bool]:
    contents = []
    for m in re.finditer(r'content\s*:\s*"((?:[^"\\]|\\.)*)"', pattern):
        raw = m.group(1)
        try:
            raw = raw.encode("utf-8").decode("unicode_escape")
        except Exception:
            pass
        contents.append(raw.encode("utf-8", "replace"))
    # hex content: content:"|90 90|";
    out: list[bytes] = []
    for c in contents:
        m = re.fullmatch(rb"\|([0-9a-fA-F ?]+)\|", c)
        if m:
            hx = _decode_hex_pattern(m.group(1).decode())
            if hx:
                out.append(hx)
        else:
            out.append(c)
    return out, bool(re.search(r"nocase", pattern, re.I))


def compile_rule(kind: str, pattern: str) -> dict[str, Any]:
    """Возвращает нормализованное правило или {'error': ...}."""
    kind = (kind or "contains").lower()
    if not pattern:
        return {"error": "пустой pattern"}
    if kind == "regex":
        try:
            return {"kind": kind, "re": re.compile(pattern, re.I | re.M)}
        except re.error as e:
            return {"error": f"bad regex: {e}"}
    if kind == "contains":
        return {"kind": kind, "needle": pattern.lower()}
    if kind in ("yara", "yara_like"):
        strings, hexes = _yara_parts(pattern)
        if not strings and not hexes:
            return {"error": "YARA-подобное правило без строк/hex-паттернов"}
        return {"kind": "yara_like", "strings": strings, "hexes": hexes}
    if kind in ("suricata", "suricata_like"):
        contents, nocase = _suricata_parts(pattern)
        if not contents:
            return {"error": "Suricata-подобное правило без content:\"...\""}
        return {"kind": "suricata_like", "contents": contents, "nocase": nocase}
    return {"error": f"неизвестный kind: {kind}"}


def match_rule(rule: dict[str, Any], text: str, raw: bytes = b"", http: dict | None = None) -> bool:
    if not rule or "error" in rule:
        return False
    kind = rule["kind"]
    if kind == "regex":
        return rule["re"].search(text or "") is not None
    if kind == "contains":
        return rule["needle"] in (text or "").lower()
    if kind == "yara_like":
        low = (text or "").lower()
        for s in rule["strings"]:
            if s.lower() in low:
                return True
        for hx in rule["hexes"]:
            if hx and hx in (raw or b""):
                return True
        return False
    if kind == "suricata_like":
        hay = (text or "").encode("utf-8", "replace") if not rule["nocase"] else (text or "").lower().encode("utf-8", "replace")
        for c in rule["contents"]:
            cc = c.lower() if rule["nocase"] else c
            if cc and cc in hay:
                return True
        return False
    return False


def snippet(text: str, maxlen: int = 220) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ")
    return text[:maxlen]

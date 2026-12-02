#!/usr/bin/env python3
"""Decoders, flag detection, clustering, protocol hints. Stdlib only."""
from __future__ import annotations
import base64
import binascii
import gzip
import hashlib
import ipaddress
import json
import re
import urllib.parse
import zlib
from typing import Any

PRINTABLE = set(range(32, 127)) | {9, 10, 13}


def safe_text(b: bytes, limit: int = 65536) -> str:
    b = b[:limit]
    return b.decode("utf-8", errors="replace")


def hex_preview(b: bytes, limit: int = 512) -> str:
    b = b[:limit]
    return " ".join(f"{x:02x}" for x in b)


def is_mostly_printable(b: bytes) -> bool:
    if not b:
        return True
    sample = b[:512]
    ok = sum(1 for x in sample if x in PRINTABLE)
    return ok / len(sample) > 0.85


def maybe_decompress(b: bytes) -> tuple[bytes, str]:
    for name, fn in [
        ("gzip", lambda x: gzip.decompress(x)),
        ("zlib", lambda x: zlib.decompress(x)),
        ("deflate-raw", lambda x: zlib.decompress(x, -15)),
    ]:
        try:
            out = fn(b)
            if out and out != b:
                return out, name
        except Exception:
            pass
    # brotli/zstd optional
    try:
        import brotli  # type: ignore
        out = brotli.decompress(b)
        if out != b:
            return out, "br"
    except Exception:
        pass
    try:
        import zstandard  # type: ignore
        out = zstandard.ZstdDecompressor().decompress(b)
        if out != b:
            return out, "zstd"
    except Exception:
        pass
    return b, ""


def decode_base64_blobs(text: str) -> list[dict[str, Any]]:
    out = []
    for m in re.finditer(r"(?<![A-Za-z0-9+/=])([A-Za-z0-9+/]{16,}={0,2})(?![A-Za-z0-9+/=])", text):
        s = m.group(1)
        if len(s) % 4 != 0:
            continue
        try:
            raw = base64.b64decode(s, validate=True)
            if len(raw) < 4:
                continue
            out.append({"kind": "base64", "input": s[:80], "text": safe_text(raw, 512), "hex": hex_preview(raw, 64)})
        except Exception:
            pass
    return out[:10]


def decode_jwt(text: str) -> list[dict[str, Any]]:
    out = []
    for m in re.finditer(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*", text):
        tok = m.group(0)
        parts = tok.split(".")
        try:
            def dec(p):
                p += "=" * (-len(p) % 4)
                return json.loads(base64.urlsafe_b64decode(p).decode("utf-8", "replace"))
            out.append({"kind": "jwt", "header": dec(parts[0]), "payload": dec(parts[1])})
        except Exception:
            pass
    return out[:10]


def decode_protobuf_wire(b: bytes, depth: int = 0) -> Any:
    """Best-effort raw protobuf wire decoder (no .proto)."""
    if depth > 3 or len(b) > 4096:
        return {"_raw_hex": hex_preview(b, 128)}
    pos = 0; fields: dict[str, list[Any]] = {}
    def read_varint():
        nonlocal pos
        val = 0; shift = 0
        for _ in range(10):
            if pos >= len(b): raise ValueError("eof")
            byte = b[pos]; pos += 1
            val |= (byte & 0x7f) << shift
            if not (byte & 0x80): return val
            shift += 7
        raise ValueError("varint too long")
    try:
        while pos < len(b):
            tag = read_varint()
            field_no = tag >> 3; wire = tag & 7
            if field_no == 0: break
            key = str(field_no)
            if wire == 0:
                v = read_varint(); fields.setdefault(key, []).append({"wire": 0, "varint": v})
            elif wire == 1:
                if pos + 8 > len(b): break
                v = int.from_bytes(b[pos:pos+8], "little"); pos += 8
                fields.setdefault(key, []).append({"wire": 1, "fixed64": v})
            elif wire == 2:
                ln = read_varint()
                if pos + ln > len(b): break
                chunk = b[pos:pos+ln]; pos += ln
                item: dict[str, Any] = {"wire": 2, "len": ln}
                if is_mostly_printable(chunk):
                    item["string"] = safe_text(chunk, 512)
                # try nested message
                try:
                    nested = decode_protobuf_wire(chunk, depth + 1)
                    if isinstance(nested, dict) and any(k.isdigit() for k in nested.keys()):
                        item["nested"] = nested
                except Exception:
                    pass
                if "string" not in item and "nested" not in item:
                    item["hex"] = hex_preview(chunk, 64)
                fields.setdefault(key, []).append(item)
            elif wire == 5:
                if pos + 4 > len(b): break
                v = int.from_bytes(b[pos:pos+4], "little"); pos += 4
                fields.setdefault(key, []).append({"wire": 5, "fixed32": v})
            else:
                break
        return fields or {"_raw_hex": hex_preview(b, 128)}
    except Exception:
        return {"_raw_hex": hex_preview(b, 128)}


def decode_payload(raw: bytes, content_type: str = "", content_encoding: str = "") -> dict[str, Any]:
    decoded: dict[str, Any] = {"encodings": [], "views": {}}
    body = raw
    if content_encoding:
        ce = content_encoding.lower()
        if "gzip" in ce:
            try: body = gzip.decompress(body); decoded["encodings"].append("gzip")
            except Exception: pass
        elif "deflate" in ce:
            try: body = zlib.decompress(body); decoded["encodings"].append("deflate")
            except Exception: pass
    body2, enc = maybe_decompress(body)
    if enc: decoded["encodings"].append(enc)
    body = body2
    decoded["size"] = len(body)
    decoded["hex"] = hex_preview(body, 256)
    if is_mostly_printable(body):
        txt = safe_text(body, 16384)
        decoded["text"] = txt
        decoded["views"]["base64_blobs"] = decode_base64_blobs(txt)
        decoded["views"]["jwts"] = decode_jwt(txt)
        decoded["views"]["url_decoded"] = urllib.parse.unquote_plus(txt[:4096]) if "%" in txt[:4096] else ""
    else:
        decoded["text"] = safe_text(body, 4096)
        # try protobuf wire for binary payloads
        if "protobuf" in content_type or "grpc" in content_type or (body[:1] in b"\x00\x08\x12\x1a" and len(body) > 4):
            decoded["views"]["protobuf_wire"] = decode_protobuf_wire(body)
    return decoded


# --- flags ---
FLAG_CACHE: dict[str, re.Pattern] = {}


def flag_re(fmt: str) -> re.Pattern:
    if fmt not in FLAG_CACHE:
        FLAG_CACHE[fmt] = re.compile(fmt)
    return FLAG_CACHE[fmt]


def find_flags(text: str, fmt: str) -> list[str]:
    if not text or not fmt:
        return []
    try:
        return list(dict.fromkeys(flag_re(fmt).findall(text)))
    except re.error:
        return []


# --- roles / network ---
def in_nets(ip: str, nets: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except Exception:
        return False
    for n in nets:
        try:
            if addr in ipaddress.ip_network(n, strict=False):
                return True
        except Exception:
            if ip == n:
                return True
    return False


def classify_ip(ip: str, cfg: dict) -> str:
    net = cfg.get("network") or {}
    if ip in set(net.get("checker_ips") or []):
        return "checker"
    if ip == net.get("my_team_ip"):
        return "self"
    if in_nets(ip, net.get("team_cidrs") or []):
        # could be self or other team; self already handled
        return "team"
    if ip.startswith("127.") or ip.startswith("10.") or ip.startswith("192.168.") or ip.startswith("172."):
        return "internal"
    return "external"


# --- clustering ---
def normalize_path(path: str) -> str:
    path = path.split("?", 1)[0]
    path = re.sub(r"/\d+(?=/|$)", "/{INT}", path)
    path = re.sub(r"/[0-9a-f]{8,}(?=/|$)", "/{HEX}", path)
    path = re.sub(r"/[A-Za-z0-9_-]{20,}(?=/|$)", "/{TOKEN}", path)
    return path or "/"


def cluster_key(method: str, path: str, host: str = "") -> str:
    return f"{method.upper()} {host}{normalize_path(path)}"


# --- tick ---
def tick_for(ts: float, game: dict, start_ts: float | None = None) -> int:
    tick = int(game.get("tick_seconds") or 60)
    if tick <= 0:
        tick = 60
    base = start_ts or 0
    if base <= 0:
        return 0
    return int((ts - base) // tick) + 1


# --- flag_id tracker ---
def find_flag_ids(text: str, flag_ids: list[str]) -> list[str]:
    if not text or not flag_ids:
        return []
    low = text.lower()
    return [fid for fid in flag_ids if fid and fid.lower() in low]


# --- TCP reassembly / Follow TCP Stream ---
def _merge_segments(segs: list[tuple[int, bytes]]) -> tuple[bytes, int, int]:
    """Склеивает (seq, data), убирая ретрансмиты/перекрытия. -> data, gaps, segments_used."""
    if not segs:
        return b"", 0, 0
    ordered = sorted(segs, key=lambda x: (x[0], len(x[1])))
    # если seq бесполезен (все 0), склеиваем как есть по времени
    if all(s == 0 for s, _ in ordered):
        return b"".join(d for _, d in ordered), 0, len(ordered)
    out = bytearray()
    cur_end = None
    gaps = 0
    used = 0
    for seq, data in ordered:
        if not data:
            continue
        if cur_end is None:
            out.extend(data)
            cur_end = seq + len(data)
            used += 1
            continue
        if seq > cur_end:
            gaps += 1
            out.extend(data)
            cur_end = seq + len(data)
            used += 1
        elif seq + len(data) > cur_end:
            overlap = max(0, cur_end - seq)
            out.extend(data[overlap:])
            cur_end = seq + len(data)
            used += 1
    return bytes(out), gaps, used


def parse_http_message(raw: bytes) -> dict[str, Any] | None:
    """Best-effort HTTP/1.x request/response parser."""
    if not raw or b"\r\n" not in raw[:8192]:
        return None
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1", "replace").split("\r\n")
    if not lines:
        return None
    start = lines[0]
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    out: dict[str, Any] = {"start_line": start, "headers": headers}
    if start.startswith("HTTP/"):
        out["type"] = "response"
        parts = start.split(" ", 2)
        out["status"] = parts[1] if len(parts) > 1 else ""
        out["reason"] = parts[2] if len(parts) > 2 else ""
    else:
        out["type"] = "request"
        parts = start.split(" ")
        out["method"] = parts[0] if parts else ""
        out["path"] = parts[1] if len(parts) > 1 else ""
        out["version"] = parts[2] if len(parts) > 2 else ""
    # dechunk if needed
    if headers.get("transfer-encoding", "").lower() == "chunked":
        body = _dechunk(body)
    body_dec, enc = maybe_decompress(body)
    if enc:
        out["decoded_with"] = enc
    out["body_len"] = len(body_dec)
    out["body_b64"] = base64.b64encode(body_dec[:1_000_000]).decode("ascii")
    out["body_text"] = safe_text(body_dec, 200_000) if is_mostly_printable(body_dec[:2048]) else ""
    return out


def _dechunk(body: bytes) -> bytes:
    out = bytearray()
    pos = 0
    try:
        while pos < len(body):
            nl = body.find(b"\r\n", pos)
            if nl < 0:
                break
            size_s = body[pos:nl].split(b";", 1)[0].strip()
            size = int(size_s, 16)
            pos = nl + 2
            if size == 0:
                break
            out.extend(body[pos:pos + size])
            pos += size + 2
    except Exception:
        return body
    return bytes(out) or body


def reassemble_stream(pkts: list[dict]) -> dict[str, Any]:
    """pkts: [{'direction','tcp_seq','payload','ts','tcp_flags'}].

    Возвращает ассемблированные c2s/s2c, разобранные HTTP-сообщения и
    conversation в стиле Follow TCP Stream.
    """
    dirs: dict[str, list[tuple[float, int, bytes]]] = {"c2s": [], "s2c": []}
    for p in pkts:
        d = p.get("direction")
        if d not in dirs:
            continue
        try:
            seq = int(p.get("tcp_seq") or 0)
        except Exception:
            seq = 0
        raw = p.get("payload") or b""
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        if raw:
            dirs[d].append((float(p.get("ts") or 0), seq, raw))
    result: dict[str, Any] = {"c2s": {}, "s2c": {}, "messages": [], "conversation": ""}
    conv_parts: list[tuple[float, str, bytes]] = []
    for d, items in dirs.items():
        items.sort(key=lambda x: (x[0], x[1]))
        merged, gaps, nsegs = _merge_segments([(seq, data) for _, seq, data in items])
        text = safe_text(merged, 2_000_000)
        result[d] = {
            "len": len(merged),
            "b64": base64.b64encode(merged[:2_000_000]).decode("ascii"),
            "text": text if is_mostly_printable(merged[:4096]) else "",
            "hex": hex_preview(merged, 2048),
            "gaps": gaps,
            "segments": nsegs,
        }
        # HTTP-сообщения внутри направления (по разделителю заголовков)
        for chunk in re.split(rb"(?<=HTTP/1\.[01]\r\n\r\n)", merged)[:50]:
            msg = parse_http_message(chunk)
            if msg:
                msg["direction"] = d
                result["messages"].append(msg)
        for ts, seq, raw in items:
            conv_parts.append((ts, d, raw))
    conv_parts.sort(key=lambda x: x[0])
    lines = []
    for _, d, raw in conv_parts:
        tag = "C2S >>>" if d == "c2s" else "<<< S2C"
        body = raw.decode("utf-8", "replace")
        lines.append(f"===== {tag} ({len(raw)}B) =====")
        lines.append(body)
    result["conversation"] = "\n".join(lines)[:2_000_000]
    return result

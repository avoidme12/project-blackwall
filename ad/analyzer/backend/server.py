#!/usr/bin/env python3
"""Blackwall AD Analyzer - stdlib HTTP API + static frontend."""
from __future__ import annotations
import base64
import json
import mimetypes
import os
import re
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from analyzer_core import decode_payload, find_flags, normalize_path as _norm_path, reassemble_stream, safe_text
from config import BASE_DIR, load_config, db_path
from db import DB
from ingest import Ingestor
from capture import CaptureManager
from notifier import channels as notif_channels, flush_pending
import replay as replay_mod
from rules_engine import compile_rule, match_rule, snippet as rule_snippet


def json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


class AnalyzerState:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.db = DB(db_path(cfg))
        self.ingestor = Ingestor(self.db, cfg)
        self.capture = CaptureManager(cfg, self.ingestor)
        self.start_ts = time.time()
        if (cfg.get("capture") or {}).get("enabled"):
            self.capture.start()

    def reload_cfg(self):
        self.cfg = load_config(self.cfg.get("_config_path"))
        self.capture.cfg = self.cfg
        self.ingestor.cfg = self.cfg
        self.ingestor.game = self.cfg.get("game") or {}
        self.ingestor.flag_fmt = self.ingestor.game.get("flag_format") or r"ctfcup\{[^}]+\}"
        self.ingestor.refresh_flag_ids()
        self.ingestor._rules_loaded_at = 0

    def flush_notifications(self):
        try:
            return flush_pending(self.db, self.cfg)
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}


STATE: AnalyzerState | None = None
FRONTEND = BASE_DIR / "frontend"


class Handler(BaseHTTPRequestHandler):
    server_version = "BlackwallAnalyzer/0.1"

    def log_message(self, fmt, *args):
        # quiet-ish: не засоряем лог успешными 200, ошибки оставляем
        try:
            if len(args) >= 2 and str(args[1]) == "200":
                return
        except Exception:
            pass
        super().log_message(fmt, *args)

    def _send(self, code: int, body: bytes, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json_bytes(obj))

    def _err(self, code, msg):
        self._json({"ok": False, "error": msg}, code)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {}

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")

    def do_GET(self):
        assert STATE
        u = urllib.parse.urlsplit(self.path)
        path = u.path
        qs = urllib.parse.parse_qs(u.query)
        try:
            if path == "/api/stats":
                return self._json({"ok": True, "stats": STATE.db.stats(), "config": safe_cfg(STATE.cfg)})
            if path == "/api/streams":
                return self.api_streams(qs)
            if path.startswith("/api/streams/"):
                sid = int(path.rsplit("/", 1)[-1])
                return self.api_stream_detail(sid)
            if path == "/api/packets":
                return self.api_packets(qs)
            if path == "/api/findings":
                return self.api_findings(qs)
            if path == "/api/search":
                return self.api_search(qs)
            if path == "/api/timeline":
                return self.api_timeline(qs)
            if path == "/api/rules":
                return self._json({"ok": True, "rules": STATE.db.q("SELECT * FROM rules ORDER BY id DESC"),
                                   "hits": STATE.db.q("SELECT * FROM rule_hits ORDER BY id DESC LIMIT 200")})
            if path == "/api/flag_ids":
                return self.api_flag_ids()
            if path == "/api/notifications":
                return self._json({"ok": True, "channels": notif_channels(STATE.cfg),
                                   "pending": len(STATE.db.pending_findings(200)),
                                   "config": safe_cfg(STATE.cfg).get("notifications", {})})
            if path == "/api/diff":
                return self.api_diff()
            if path == "/api/capture":
                return self._json({"ok": True, "capture": STATE.capture.status()})
            if path == "/api/config":
                return self._json({"ok": True, "config": safe_cfg(STATE.cfg)})
            if path.startswith("/api/reassembly/"):
                sid = int(path.rsplit("/", 1)[-1])
                return self.api_reassembly(sid)
            if path.startswith("/api/export/"):
                sid = int(path.rsplit("/", 1)[-1])
                fmt = (qs.get("fmt") or ["python_requests"])[0]
                return self.api_export(sid, fmt)
            # static
            return self.serve_static(path)
        except Exception as e:
            return self._err(500, f"{type(e).__name__}: {e}")

    def do_POST(self):
        assert STATE
        u = urllib.parse.urlsplit(self.path)
        path = u.path
        try:
            if path == "/api/upload":
                return self.api_upload()
            if path == "/api/ingest_path":
                body = self._read_json()
                return self.api_ingest_path(body)
            if path == "/api/notes":
                body = self._read_json()
                sid = int(body.get("stream_id") or 0)
                text = str(body.get("text") or "").strip()
                author = str(body.get("author") or "analyst").strip()[:64]
                if not sid or not text:
                    return self._err(400, "stream_id и text обязательны")
                STATE.db.ex("INSERT INTO notes(ts,stream_id,author,text) VALUES(?,?,?,?)", (time.time(), sid, author, text[:4000]))
                return self._json({"ok": True})
            if path == "/api/streams/tag":
                body = self._read_json()
                sid = int(body.get("stream_id") or 0); status = str(body.get("status") or ""); tag = str(body.get("tag") or "")
                if not sid: return self._err(400, "stream_id")
                STATE.db.ex("UPDATE streams SET status=COALESCE(NULLIF(?,''),status), tag=COALESCE(NULLIF(?,''),tag) WHERE id=?", (status, tag, sid))
                return self._json({"ok": True})
            if path == "/api/rules":
                body = self._read_json()
                name = str(body.get("name") or "rule")[:80]
                kind = str(body.get("kind") or "contains")
                pattern = str(body.get("pattern") or "")
                action = "dry-run"  # forced by reglement profile
                if not pattern: return self._err(400, "pattern обязателен")
                rid = STATE.db.ex("INSERT INTO rules(ts,name,kind,pattern,action,enabled,hits) VALUES(?,?,?,?,?,1,0)",
                                  (time.time(), name, kind, pattern, action))
                res = self._scan_rule({"id": rid, "name": name, "kind": kind, "pattern": pattern},
                                      limit=int(body.get("limit") or 20000), record=True)
                return self._json({"ok": True, "id": rid, "scan": res,
                                   "warning": "Active blocking отключён: Регламент 2.0/2.5 п.16 запрещает фильтровать трафик других команд. Правило работает только как dry-run."})
            if path == "/api/rules/test":
                body = self._read_json()
                return self.api_rules_test(body)
            if path == "/api/flag_ids":
                body = self._read_json()
                fid = str(body.get("flag_id") or body.get("id") or "").strip()
                if not fid: return self._err(400, "flag_id обязателен")
                row = STATE.db.add_flag_id(fid, str(body.get("service") or ""), str(body.get("note") or ""))
                STATE.ingestor.refresh_flag_ids()
                return self._json({"ok": True, "flag_id": row})
            if path == "/api/flag_ids/delete":
                body = self._read_json()
                fid = str(body.get("flag_id") or body.get("id") or "").strip()
                STATE.db.ex("DELETE FROM flag_ids WHERE flag_id=?", (fid,))
                STATE.ingestor.refresh_flag_ids()
                return self._json({"ok": True})
            if path == "/api/notifications/test":
                body = self._read_json()
                res = flush_pending(STATE.db, STATE.cfg, limit=int(body.get("limit") or 5))
                return self._json({"ok": True, "result": res})
            if path == "/api/flush_notifications":
                return self._json({"ok": True, "result": STATE.flush_notifications()})
            if path == "/api/diff/run":
                return self._json({"ok": True, "result": STATE.ingestor._checker_diff()})
            if path == "/api/capture/start":
                return self._json({"ok": True, "capture": STATE.capture.start()})
            if path == "/api/capture/stop":
                return self._json({"ok": True, "capture": STATE.capture.stop()})
            if path == "/api/capture/scan":
                res = STATE.capture.scan_once()
                return self._json({"ok": True, "result": res,
                                   "notifications": STATE.flush_notifications()})
            if path == "/api/replay":
                return self.api_replay(self._read_json())
            if path == "/api/decode":
                body = self._read_json()
                raw = base64.b64decode(body.get("b64") or "")
                return self._json({"ok": True, "decoded": decode_payload(raw, body.get("content_type",""), body.get("content_encoding",""))})
            return self._err(404, "not found")
        except Exception as e:
            return self._err(500, f"{type(e).__name__}: {e}")

    # --- API impl ---
    def api_streams(self, qs):
        q = (qs.get("q") or [""])[0].strip().lower()
        status = (qs.get("status") or [""])[0].strip()
        role = (qs.get("role") or [""])[0].strip()
        limit = min(int((qs.get("limit") or ["100"])[0]), 500)
        where, args = ["1=1"], []
        if status:
            where.append("status=?"); args.append(status)
        if role:
            where.append("(src_role=? OR dst_role=?)"); args += [role, role]
        if q:
            where.append("(lower(summary) LIKE ? OR lower(src_ip) LIKE ? OR lower(dst_ip) LIKE ? OR lower(cluster) LIKE ? OR lower(tag) LIKE ?)")
            like = f"%{q}%"; args += [like]*5
        sql = f"SELECT * FROM streams WHERE {' AND '.join(where)} ORDER BY last_ts DESC LIMIT ?"
        args.append(limit)
        rows = STATE.db.q(sql, tuple(args))
        return self._json({"ok": True, "streams": rows})

    def api_stream_detail(self, sid: int):
        s = STATE.db.one("SELECT * FROM streams WHERE id=?", (sid,))
        if not s: return self._err(404, "stream not found")
        pkts = STATE.db.q("SELECT * FROM packets WHERE stream_id=? ORDER BY ts ASC LIMIT 2000", (sid,))
        notes = STATE.db.q("SELECT * FROM notes WHERE stream_id=? ORDER BY ts ASC", (sid,))
        findings = STATE.db.q("SELECT * FROM findings WHERE stream_id=? ORDER BY ts DESC", (sid,))
        asm_input = []
        # decode payloads for UI
        for p in pkts:
            try: p["decoded"] = json.loads(p.get("decoded_json") or "{}")
            except Exception: p["decoded"] = {}
            try: p["http"] = json.loads(p.get("http_json") or "{}")
            except Exception: p["http"] = {}
            try: p["flags"] = json.loads(p.get("flags_json") or "[]")
            except Exception: p["flags"] = []
            try:
                raw = base64.b64decode(p.get("payload_b64") or "")
            except Exception:
                raw = b""
            p["hex"] = " ".join(f"{b:02x}" for b in raw[:512])
            p["ascii"] = "".join(chr(b) if 32 <= b < 127 else "." for b in raw[:512])
            asm_input.append({"direction": p.get("direction"), "tcp_seq": p.get("tcp_seq") or 0,
                              "payload": raw, "ts": p.get("ts")})
        try:
            s["meta"] = json.loads(s.get("meta_json") or "{}")
        except Exception:
            s["meta"] = {}
        return self._json({"ok": True, "stream": s, "packets": pkts, "notes": notes,
                           "findings": findings, "reassembly": reassemble_stream(asm_input)})

    def api_reassembly(self, sid: int):
        pkts = STATE.db.q("SELECT direction,tcp_seq,payload_b64,ts,tcp_flags FROM packets WHERE stream_id=? ORDER BY ts ASC", (sid,))
        asm_input = []
        for p in pkts:
            try:
                raw = base64.b64decode(p.get("payload_b64") or "")
            except Exception:
                raw = b""
            asm_input.append({"direction": p.get("direction"), "tcp_seq": p.get("tcp_seq") or 0,
                              "payload": raw, "ts": p.get("ts"), "tcp_flags": p.get("tcp_flags")})
        return self._json({"ok": True, "reassembly": reassemble_stream(asm_input)})

    def api_flag_ids(self):
        db_rows = STATE.db.q("SELECT * FROM flag_ids ORDER BY id DESC")
        seen = {r.get("flag_id") for r in db_rows}
        out = [dict(r) for r in db_rows]
        meta = getattr(STATE.ingestor, "flag_id_meta", {}) or {}
        for fid in STATE.ingestor.flag_ids:
            if fid in seen:
                continue
            m = meta.get(fid) or {}
            out.append({"id": None, "ts": None, "flag_id": fid,
                        "service": m.get("service", ""), "note": m.get("note", "") or "config",
                        "source": "config"})
        for r in out:
            r.setdefault("source", "db")
        return self._json({"ok": True, "flag_ids": out, "count": len(out)})

    def api_diff(self):
        rows = STATE.db.q(
            """SELECT s.id AS stream_id, s.src_role AS role, s.summary AS summary,
                      s.cluster AS cluster, p.http_json AS http_json, p.ts AS ts, p.tick AS tick,
                      p.src_ip AS src_ip, p.dst_ip AS dst_ip
               FROM packets p JOIN streams s ON s.id=p.stream_id
               WHERE p.http_json IS NOT NULL AND p.http_json NOT IN ('', '{}')
               ORDER BY p.ts ASC LIMIT 20000"""
        )
        checker, team = {}, {}
        for r in rows:
            try: h = json.loads(r.get("http_json") or "{}")
            except Exception: continue
            m, path = (h.get("method") or "").upper(), h.get("path") or ""
            if not m or not path: continue
            key = f"{m} {_norm_path(path)}"
            if r.get("role") == "checker": checker.setdefault(key, r)
            elif r.get("role") == "team": team.setdefault(key, r)
        team_only = {k: v for k, v in team.items() if k not in checker}
        return self._json({"ok": True, "checker_endpoints": list(checker.keys())[:500],
                           "team_only": list(team_only.keys())[:500],
                           "counts": {"checker": len(checker), "team": len(team), "team_only": len(team_only)}})

    def api_packets(self, qs):
        sid = int((qs.get("stream_id") or ["0"])[0])
        rows = STATE.db.q("SELECT * FROM packets WHERE stream_id=? ORDER BY ts ASC LIMIT 1000", (sid,))
        return self._json({"ok": True, "packets": rows})

    def api_findings(self, qs):
        kind = (qs.get("kind") or [""])[0]
        where, args = ["1=1"], []
        if kind: where.append("kind=?"); args.append(kind)
        rows = STATE.db.q(f"SELECT * FROM findings WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT 300", tuple(args))
        return self._json({"ok": True, "findings": rows})

    def api_search(self, qs):
        q = (qs.get("q") or [""])[0].strip()
        if not q: return self._json({"ok": True, "results": []})
        like = f"%{q.lower()}%"
        rows = STATE.db.q(
            """SELECT p.id, p.stream_id, p.ts, p.src_ip, p.dst_ip, p.direction, p.payload_text, s.summary
               FROM packets p LEFT JOIN streams s ON s.id=p.stream_id
               WHERE lower(p.payload_text) LIKE ? OR lower(s.summary) LIKE ?
               ORDER BY p.ts DESC LIMIT 100""",
            (like, like),
        )
        return self._json({"ok": True, "results": rows})

    def api_timeline(self, qs):
        rows = STATE.db.q(
            """SELECT tick,
                      COUNT(*) as packets,
                      SUM(CASE WHEN flags_json != '[]' THEN 1 ELSE 0 END) as flag_packets
               FROM packets WHERE tick > 0 GROUP BY tick ORDER BY tick ASC LIMIT 500"""
        )
        leaks = STATE.db.q("SELECT tick, COUNT(*) c FROM findings WHERE kind='flag_outbound' GROUP BY tick ORDER BY tick ASC")
        return self._json({"ok": True, "ticks": rows, "leaks": leaks})

    def api_replay(self, body):
        try:
            sid = int(body.get("stream_id") or 0)
        except Exception:
            sid = 0
        if not sid:
            return self._err(400, "stream_id обязателен")
        s = STATE.db.one("SELECT * FROM streams WHERE id=?", (sid,))
        if not s:
            return self._err(404, "stream not found")
        target = str(body.get("target") or s.get("dst_ip") or "")
        port = int(body.get("port") or s.get("dst_port") or 0)
        if not target or not port:
            return self._err(400, "target/port не определены")
        if body.get("payload_b64"):
            try:
                payload = base64.b64decode(body["payload_b64"])
            except Exception as e:
                return self._err(400, f"bad payload_b64: {e}")
        else:
            pkts = STATE.db.q(
                "SELECT direction,tcp_seq,payload_b64,ts FROM packets WHERE stream_id=? ORDER BY ts ASC", (sid,)
            )
            asm_input = []
            for p in pkts:
                try:
                    raw = base64.b64decode(p.get("payload_b64") or "")
                except Exception:
                    raw = b""
                asm_input.append({"direction": p.get("direction"), "tcp_seq": p.get("tcp_seq") or 0,
                                  "payload": raw, "ts": p.get("ts")})
            payload = base64.b64decode(reassemble_stream(asm_input)["c2s"].get("b64") or "")
        res = replay_mod.send(STATE.cfg, target, port, payload, body.get("timeout"))
        if res.get("ok"):
            STATE.db.add_finding(
                ts=time.time(), tick=0, kind="replay_sent", severity="info", stream_id=sid,
                src_ip="self", dst_ip=target,
                detail=f"Replay {len(payload)}B -> {target}:{port}; получено {res.get('received')}B",
                evidence={"target": target, "port": port, "received": res.get("received")},
            )
        return self._json(res, 200 if res.get("ok") else 403)

    def api_export(self, sid: int, fmt: str):
        s = STATE.db.one("SELECT * FROM streams WHERE id=?", (sid,))
        if not s: return self._err(404, "not found")
        pkts = STATE.db.q("SELECT * FROM packets WHERE stream_id=? ORDER BY ts ASC", (sid,))
        if fmt == "raw":
            chunks = []
            for p in pkts:
                raw = base64.b64decode(p.get("payload_b64") or "")
                chunks.append(raw)
            body = b"".join(chunks)
            self._send(200, body, "application/octet-stream")
            return
        if fmt == "pwntools":
            code = self._export_pwntools(s, pkts)
        else:
            code = self._export_requests(s, pkts)
        self._send(200, code.encode("utf-8"), "text/plain; charset=utf-8")

    def _export_requests(self, s, pkts):
        host = s.get("dst_ip") or "TARGET"
        port = s.get("dst_port") or 80
        req = next((p for p in pkts if (json.loads(p.get("http_json") or "{}").get("method"))), None)
        http = json.loads(req.get("http_json") or "{}") if req else {}
        method = (http.get("method") or "GET").upper()
        pathh = http.get("path") or "/"
        body = base64.b64decode(req.get("payload_b64") or "") if req else b""
        # try extract body after \r\n\r\n
        if b"\r\n\r\n" in body:
            body = body.split(b"\r\n\r\n", 1)[1]
        return f'''#!/usr/bin/env python3
# Exported by PROJECT BLACKWALL // AD ANALYZER
# WARNING: verify target/scope before use. For A/D training/lab use.
import requests

TARGET = "{host}"
PORT = {int(port)}
URL = f"http://{{TARGET}}:{{PORT}}{pathh}"

headers = {{
    "User-Agent": "blackwall-ad-replay/1.0",
}}
data = {body!r}

r = requests.request({method!r}, URL, headers=headers, data=data if data else None, timeout=5)
print(r.status_code)
print(r.text[:500])
'''

    def _export_pwntools(self, s, pkts):
        host = s.get("dst_ip") or "TARGET"
        port = int(s.get("dst_port") or 0)
        chunks = []
        for p in pkts:
            if p.get("direction") == "c2s":
                raw = base64.b64decode(p.get("payload_b64") or "")
                if raw: chunks.append(raw)
        sends = "\n".join(f"    io.send({c!r})  # {len(c)}B" for c in chunks[:20]) or "    # no client payloads captured"
        return f'''#!/usr/bin/env python3
# Exported by PROJECT BLACKWALL // AD ANALYZER
# Raw TCP replay skeleton (pwntools)
from pwn import *

context.log_level = "debug"
HOST = "{host}"
PORT = {port}

io = remote(HOST, PORT)
{sends}
try:
    print(io.recvrepeat(timeout=2))
except EOFError:
    pass
io.close()
'''

    def api_upload(self):
        # multipart not fully parsed; accept raw body with X-Filename
        name = self.headers.get("X-Filename") or f"upload-{int(time.time())}.bin"
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        if not raw:
            return self._err(400, "empty upload")
        # if multipart, crude extraction
        ctype = self.headers.get("Content-Type", "")
        if "multipart/form-data" in ctype:
            raw, name = extract_multipart(raw, ctype, name)
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name).name)[:120]
        out = BASE_DIR / "captures" / safe
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        STATE.ingestor.refresh_flag_ids()
        res = ingest_any(STATE, out)
        return self._json({"ok": True, "file": str(out), "result": res,
                           "notifications": STATE.flush_notifications()})

    def api_ingest_path(self, body):
        p = Path(str(body.get("path") or "")).expanduser()
        if not p.exists(): return self._err(404, f"not found: {p}")
        STATE.ingestor.refresh_flag_ids()
        res = ingest_any(STATE, p)
        return self._json({"ok": True, "result": res,
                           "notifications": STATE.flush_notifications()})

    def _scan_rule(self, rule: dict, limit: int = 1000, record: bool = False) -> dict:
        comp = compile_rule(rule.get("kind") or "contains", rule.get("pattern") or "")
        if "error" in comp:
            return {"error": comp["error"], "matches": []}
        matches = []
        rows = STATE.db.q(
            "SELECT id,stream_id,payload_text,payload_b64,decoded_json,http_json,ts,src_ip,dst_ip,tick FROM packets ORDER BY ts DESC LIMIT ?",
            (limit,),
        )
        for p in rows:
            try:
                raw = base64.b64decode(p.get("payload_b64") or "")
            except Exception:
                raw = b""
            # payload_text — уже декодированный текст; для hex-правил используем payload_b64 отдельно
            text = p.get("payload_text") or ""
            try:
                decoded = json.loads(p.get("decoded_json") or "{}")
            except Exception:
                decoded = {}
            try:
                http = json.loads(p.get("http_json") or "{}")
            except Exception:
                http = {}
            hay = " ".join([text, json.dumps(http, ensure_ascii=False)])
            ok = match_rule(comp, hay, raw, http)
            if not ok:
                continue
            snip = rule_snippet(text, 180)
            matches.append({"packet_id": p["id"], "stream_id": p["stream_id"], "src_ip": p["src_ip"],
                            "dst_ip": p["dst_ip"], "ts": p["ts"], "tick": p["tick"], "snippet": snip})
            if record and rule.get("id"):
                STATE.db.add_rule_hit(rule["id"], p["id"], p["stream_id"], snip)
                STATE.db.add_finding(
                    ts=p.get("ts") or time.time(), tick=p.get("tick") or 0, kind="rule_match",
                    severity="warn", stream_id=p["stream_id"], src_ip=p["src_ip"], dst_ip=p["dst_ip"],
                    detail=f"DRY-RUN {rule.get('name')}: {snip}",
                    evidence={"rule_id": rule.get("id"), "rule": rule.get("name"),
                              "kind": rule.get("kind"), "packet_id": p["id"], "mode": "dry-run"},
                )
            if len(matches) >= 200:
                break
        return {"matches": matches, "count": len(matches), "recorded": bool(record)}

    def api_rules_test(self, body):
        pattern = str(body.get("pattern") or "")
        kind = str(body.get("kind") or "contains")
        if not pattern: return self._err(400, "pattern required")
        res = self._scan_rule({"pattern": pattern, "kind": kind, "name": "test"})
        if "error" in res:
            return self._err(400, res["error"])
        return self._json({"ok": True, **res, "mode": "dry-run",
                           "warning": "Только симуляция. Активная блокировка запрещена регламентом п.16."})

    # --- static ---
    def serve_static(self, path):
        if path == "/": path = "/index.html"
        # prevent traversal
        fs = (FRONTEND / path.lstrip("/")).resolve()
        if FRONTEND.resolve() not in fs.parents and fs != FRONTEND.resolve():
            return self._err(403, "forbidden")
        if not fs.exists() or not fs.is_file():
            # SPA fallback
            fs = FRONTEND / "index.html"
        ctype = mimetypes.guess_type(str(fs))[0] or "application/octet-stream"
        body = fs.read_bytes()
        self._send(200, body, ctype)


def safe_cfg(cfg):
    c = json.loads(json.dumps(cfg, default=str))
    # redact secrets
    for section in ("alerts", "notifications"):
        sec = c.get(section) or {}
        for k in ("telegram_bot_token", "discord_webhook", "mattermost_webhook"):
            if k in sec and sec[k]:
                sec[k] = "***"
    return c


def extract_multipart(raw: bytes, ctype: str, default_name: str):
    m = re.search(r'boundary=(?P<b>[^;]+)', ctype)
    if not m: return raw, default_name
    b = m.group('b').strip('"').encode()
    parts = raw.split(b"--" + b)
    for part in parts:
        if b"\r\n\r\n" not in part: continue
        head, body = part.split(b"\r\n\r\n", 1)
        body = body.rstrip(b"\r\n--")
        if b"filename=" in head:
            fn = re.search(br'filename="([^"]+)"', head)
            name = fn.group(1).decode(errors="replace") if fn else default_name
            return body, name
    return raw, default_name


def ingest_any(state: AnalyzerState, p: Path):
    suf = p.suffix.lower()
    if suf in (".pcap", ".pcapng", ".cap"):
        return state.ingestor.ingest_pcap(p)
    if suf in (".log", ".txt", ".jsonl", ".ndjson"):
        # try ndjson packets first? simple heuristic
        return state.ingestor.ingest_log_file(p)
    # fallback: try pcap, then log
    r = state.ingestor.ingest_pcap(p)
    if r.get("ok") or r.get("skipped"):
        return r
    return state.ingestor.ingest_log_file(p)


def serve(cfg: dict):
    global STATE
    STATE = AnalyzerState(cfg)
    host = str(cfg.get("listen_host") or "127.0.0.1")
    port = int(cfg.get("listen_port") or 8088)
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"[BLACKWALL ANALYZER] http://{host}:{port}  db={db_path(cfg)}")
    print(f"[BLACKWALL ANALYZER] SSH tunnel: ssh -L {port}:127.0.0.1:{port} user@vulnbox")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        STATE.capture.stop()
        srv.server_close(); STATE.db.close()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    a = ap.parse_args()
    cfg = load_config(a.config)
    if a.host: cfg["listen_host"] = a.host
    if a.port: cfg["listen_port"] = a.port
    serve(cfg)

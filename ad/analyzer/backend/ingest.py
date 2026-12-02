#!/usr/bin/env python3
"""Ingestion: pcap/pcapng via tshark, nginx logs, raw text. Stdlib + tshark."""
from __future__ import annotations
import base64
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from analyzer_core import (
    classify_ip, cluster_key, decode_payload, find_flag_ids, find_flags, flag_re,
    normalize_path, parse_http_message, reassemble_stream, safe_text, tick_for,
)
from rules_engine import compile_rule, match_rule, snippet as rule_snippet

NGINX_RE = re.compile(
    r'(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] "(?P<method>\S+) (?P<path>\S+) (?P<proto>[^"]+)" '
    r'(?P<status>\d{3}) (?P<size>\S+) "(?P<ref>[^"]*)" "(?P<ua>[^"]*)"(?P<rest>.*)'
)


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _stream_key(proto, src, sport, dst, dport, tcp_stream=None):
    # Направление НЕ должно влиять на ключ: request и response — один стрим.
    a, b = (str(src), int(sport or 0)), (str(dst), int(dport or 0))
    lo, hi = sorted([a, b])
    ends = f"{lo[0]}:{lo[1]}<->{hi[0]}:{hi[1]}"
    if tcp_stream not in (None, ""):
        return f"{proto}:stream:{tcp_stream}:{ends}"
    return f"{proto}:{ends}"


class Ingestor:
    def __init__(self, db, cfg: dict):
        self.db = db
        self.cfg = cfg
        self.game = cfg.get("game") or {}
        self.flag_fmt = self.game.get("flag_format") or r"ctfcup\{[^}]+\}"
        self._start_ts: float | None = None
        self.flag_ids: list[str] = []
        self._rules_cache: list[dict] = []
        self._rules_loaded_at = 0.0
        self._rule_seen: set[tuple[int, int, str]] = set()
        self._flagid_seen: set[tuple[str, int]] = set()
        self.refresh_flag_ids()

    def refresh_flag_ids(self):
        ids = []
        meta: dict[str, dict] = {}
        for x in (self.cfg.get("flag_ids") or []):
            if isinstance(x, str) and x.strip():
                ids.append(x.strip())
            elif isinstance(x, dict) and x.get("id"):
                fid = str(x["id"]).strip()
                ids.append(fid)
                meta[fid] = {"service": str(x.get("service") or ""),
                             "note": str(x.get("note") or "")}
        try:
            ids.extend(r["flag_id"] for r in self.db.q("SELECT flag_id FROM flag_ids") if r.get("flag_id"))
        except Exception:
            pass
        self.flag_id_meta = meta
        self.flag_ids = list(dict.fromkeys(ids))

    def _rules(self) -> list[dict]:
        now = time.time()
        if now - self._rules_loaded_at < 5:
            return self._rules_cache
        self._rules_loaded_at = now
        rows = self.db.q("SELECT * FROM rules WHERE enabled=1")
        out = []
        for r in rows:
            comp = compile_rule(r.get("kind") or "contains", r.get("pattern") or "")
            if "error" in comp:
                continue
            comp["_id"] = r["id"]
            comp["_name"] = r.get("name") or f"rule-{r['id']}"
            out.append(comp)
        self._rules_cache = out
        return out

    def _apply_rules(self, sid, ts, tick, src, dst, text, raw, http):
        blob = text or ""
        for rule in self._rules():
            try:
                hit = match_rule(rule, blob, raw, http)
            except Exception:
                hit = False
            if not hit:
                continue
            key = (rule["_id"], int(sid or 0), rule_snippet(blob or raw.decode("utf-8", "replace"), 80))
            if key in self._rule_seen:
                continue
            self._rule_seen.add(key)
            pack_id = self.db.one(
                "SELECT id FROM packets WHERE stream_id=? ORDER BY id DESC LIMIT 1", (sid,)
            )
            pid = pack_id["id"] if pack_id else None
            self.db.add_rule_hit(rule["_id"], pid, sid, rule_snippet(blob or "", 400))
            self.db.add_finding(
                ts=ts, tick=tick, kind="rule_match", severity="warn", stream_id=sid,
                src_ip=src, dst_ip=dst,
                detail=f"DRY-RUN {rule['_name']} ({rule['kind']}): {rule_snippet(blob, 180)}",
                evidence={"rule_id": rule["_id"], "rule": rule["_name"], "kind": rule["kind"],
                          "mode": "dry-run", "packet_id": pid},
            )

    def _tick(self, ts: float) -> int:
        if self._start_ts is None:
            self._start_ts = ts
        return tick_for(ts, self.game, self._start_ts)

    def _roles(self, src, dst):
        return classify_ip(src, self.cfg), classify_ip(dst, self.cfg)

    def ingest_packet(self, pkt: dict):
        ts = float(pkt.get("ts") or time.time())
        tick = self._tick(ts)
        src, dst = str(pkt.get("src_ip", "")), str(pkt.get("dst_ip", ""))
        sport, dport = int(pkt.get("src_port") or 0), int(pkt.get("dst_port") or 0)
        proto = str(pkt.get("proto") or "tcp").lower()
        raw = pkt.get("raw") or b""
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        http = dict(pkt.get("http") or {})
        # tshark не всегда разбирает HTTP-ответ; добираем сами из payload
        sniffed = parse_http_message(raw) if raw else None
        if sniffed:
            if sniffed.get("type") == "request":
                http.setdefault("method", sniffed.get("method", ""))
                http.setdefault("path", sniffed.get("path", ""))
                http.setdefault("host", sniffed.get("headers", {}).get("host", ""))
                http.setdefault("user_agent", sniffed.get("headers", {}).get("user-agent", ""))
                http.setdefault("summary", f"{http.get('method')} {http.get('path')}")
            else:
                http.setdefault("status", sniffed.get("status", ""))
                http.setdefault("summary", f"HTTP {sniffed.get('status', '')}")
                http.setdefault("content_type", sniffed.get("headers", {}).get("content-type", ""))
                http.setdefault("content_encoding", sniffed.get("headers", {}).get("content-encoding", ""))
                http.setdefault("body_b64", sniffed.get("body_b64", ""))
                http.setdefault("body_text", sniffed.get("body_text", ""))
            http.setdefault("headers", [f"{k}: {v}" for k, v in (sniffed.get("headers") or {}).items()][:30])
        decoded = pkt.get("decoded") or decode_payload(raw, http.get("content_type", ""), http.get("content_encoding", ""))
        text = decoded.get("text", "") or safe_text(raw, 8192)
        flags = find_flags(text, self.flag_fmt)
        # also look in URL/headers
        blob = " ".join([text, json.dumps(http, ensure_ascii=False)])
        flags = list(dict.fromkeys(flags + find_flags(blob, self.flag_fmt)))
        flag_id_hits = find_flag_ids(blob, self.flag_ids)
        src_role, dst_role = self._roles(src, dst)
        direction = "c2s" if src_role in ("team", "external", "internal", "checker") and dst_role == "self" else "s2c"
        if src_role == "self" and dst_role != "self":
            direction = "s2c"
        elif dst_role == "self":
            direction = "c2s"

        flags_out = len(flags) if direction == "s2c" else 0
        flags_in = len(flags) if direction == "c2s" else 0
        key = _stream_key(proto, src, sport, dst, dport, pkt.get("stream_id"))
        summary = http.get("summary") or pkt.get("summary") or ""
        cluster = ""
        if http.get("method") and http.get("path"):
            cluster = cluster_key(http["method"], http["path"], http.get("host", ""))
            if not summary:
                summary = f"{http['method']} {http['path']}"[:160]
        if not summary and direction == "c2s":
            summary = f"{proto.upper()} {src}:{sport} -> {dst}:{dport} {len(raw)}B"
        if direction == "s2c" and not http.get("method"):
            # не перезаписываем осмысленное описание ответом
            summary = ""

        # роли в stream всегда в каноническом порядке client -> server,
        # чтобы response не переворачивал checkpoint/team метки.
        if direction == "c2s":
            role_c, role_s = src_role, dst_role
        else:
            role_c, role_s = dst_role, src_role

        service = str(dport if dst_role == "self" else sport)
        srow = self.db.upsert_stream(
            key, proto=proto, src_ip=src, src_port=sport, dst_ip=dst, dst_port=dport,
            first_ts=ts, last_ts=ts, tick=tick, packets=1, bytes=len(raw),
            flags_out=flags_out, flags_in=flags_in, src_role=role_c, dst_role=role_s,
            summary=summary, cluster=cluster, service=service,
        )
        sid = srow["id"] if srow else None
        self.db.add_packet(
            stream_id=sid, ts=ts, tick=tick, direction=direction, src_ip=src, src_port=sport,
            dst_ip=dst, dst_port=dport, proto=proto, payload_b64=_b64(raw), payload_text=text[:16384],
            decoded=decoded, http=http, flags=flags, size=len(raw),
            tcp_seq=int(pkt.get("tcp_seq") or 0), tcp_flags=str(pkt.get("tcp_flags") or ""),
        )
        # flag_id tracker: ищем известные приватные идентификаторы в любом трафике
        for fid in flag_id_hits:
            dedupe = (fid, int(sid or 0))
            if dedupe in self._flagid_seen:
                continue
            self._flagid_seen.add(dedupe)
            self.db.add_finding(
                ts=ts, tick=tick, kind="flag_id_hit", severity="critical", stream_id=sid,
                src_ip=src, dst_ip=dst,
                detail=f"FLAG_ID в трафике: {fid} ({src}->{dst})",
                evidence={"flag_id": fid, "direction": direction, "summary": summary},
            )
        # dry-run rules: только совпадения/алерты, никакой блокировки
        self._apply_rules(sid, ts, tick, src, dst, blob, raw, http)
        if flags_out and dst_role in ("team", "external", "internal", "unknown"):
            self.db.add_finding(
                ts=ts, tick=tick, kind="flag_outbound", severity="critical", stream_id=sid,
                src_ip=src, dst_ip=dst,
                detail=f"FLAG LEAK: {len(flags)} flag(s) в ответе {src}:{sport}->{dst}:{dport}",
                evidence={"flags": flags, "summary": summary, "direction": direction},
            )
        if http.get("path"):
            self._maybe_new_endpoint(http, sid, ts, tick, src, dst)
        return sid

    def _maybe_new_endpoint(self, http, sid, ts, tick, src, dst):
        path = normalize_path(http.get("path", "/"))
        method = http.get("method", "GET").upper()
        key = f"endpoint:{method}:{path}"
        seen = self.db.one("SELECT v FROM meta WHERE k=?", (key,))
        if not seen:
            self.db.ex("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (key, str(ts)))
            # don't alert on common checker noise too aggressively; still record
            self.db.add_finding(
                ts=ts, tick=tick, kind="new_endpoint", severity="warn", stream_id=sid,
                src_ip=src, dst_ip=dst,
                detail=f"Новый endpoint: {method} {path}",
                evidence={"method": method, "path": path, "raw_path": http.get("path")},
            )

    # --- pcap via tshark ---
    def ingest_pcap(self, path: Path) -> dict:
        st = path.stat()
        if self.db.seen_file(str(path), st.st_size, st.st_mtime):
            return {"skipped": True, "reason": "already_ingested"}
        if not shutil_which("tshark"):
            return {"ok": False, "error": "tshark не найден; установи tshark или загрузи JSON/логи"}
        cmd = [
            "tshark", "-r", str(path), "-T", "ek",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
        if proc.returncode != 0 and not proc.stdout:
            return {"ok": False, "error": (proc.stderr or "tshark error")[:500]}
        count = 0
        touched: list[int] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            # ek format: {"index":...} or {"timestamp":..., "layers":...}
            layers = obj.get("layers")
            if not layers:
                continue
            pkt = self._ek_to_pkt(layers, obj.get("timestamp"))
            if pkt:
                sid = self.ingest_packet(pkt)
                if sid:
                    touched.append(int(sid))
                count += 1
        post = self._postprocess(sorted(set(touched))) if touched else {}
        stats = {"packets": count, **post}
        self.db.mark_file(str(path), st.st_size, st.st_mtime, "pcap", stats)
        return {"ok": True, **stats}

    def _ek_to_pkt(self, layers: dict, ts_ms) -> dict | None:
        """tshark -T ek: поля лежат во вложенных dict (layers['ip'], layers['tcp'], ...)."""
        flat: dict = {}

        def walk(d):
            if not isinstance(d, dict):
                return
            for k, v in d.items():
                flat.setdefault(k, v)
                if isinstance(v, dict):
                    walk(v)

        walk(layers)

        def g(*keys, all_values=False):
            for k in keys:
                v = flat.get(k)
                if v is None:
                    continue
                if isinstance(v, list):
                    return v if all_values else (v[0] if v else None)
                return v
            return None

        def parse_ts(value):
            if value is None:
                return None
            if isinstance(value, (int, float)):
                v = float(value)
            else:
                s = str(value).strip()
                if not s:
                    return None
                try:
                    v = float(s)
                except ValueError:
                    if s.endswith("Z"):
                        s = s[:-1] + "+00:00"
                    try:
                        from datetime import datetime
                        return datetime.fromisoformat(s).timestamp()
                    except Exception:
                        return None
            return v / 1000.0 if v > 1e11 else v

        ts = parse_ts(ts_ms) or parse_ts(g("frame_frame_time_epoch", "frame_frame_time_utc", "frame_frame_time"))
        if ts is None:
            ts = time.time()

        ip = layers.get("ip") or {}
        tcp = layers.get("tcp") or {}
        udp = layers.get("udp") or {}
        addrs = g("ip_ip_addr", "ip_ip_host", all_values=True) or []
        src = g("ip_ip_src", "ip_ip_src_host", "ip_src", "ipv6_ip_src", "ipv6_src")
        dst = g("ip_ip_dst", "ip_ip_dst_host", "ip_dst", "ipv6_ip_dst", "ipv6_dst")
        if not src and len(addrs) >= 1:
            src = addrs[0]
        if not dst and len(addrs) >= 2:
            dst = addrs[1]
        sport = g("tcp_tcp_srcport", "tcp_srcport", "udp_udp_srcport", "udp_srcport")
        dport = g("tcp_tcp_dstport", "tcp_dstport", "udp_udp_dstport", "udp_dstport")
        ports = g("tcp_tcp_port", all_values=True) or []
        if sport in (None, "") and len(ports) >= 2:
            sport, dport = ports[0], ports[1]
        proto = "tcp" if (tcp or g("tcp_tcp_srcport") is not None) else (
            "udp" if (udp or g("udp_udp_srcport") is not None) else "ip"
        )
        stream_id = g("tcp_tcp_stream", "tcp_stream", "udp_udp_stream", "udp_stream")

        payload = g(
            "tcp_tcp_payload", "tcp_payload", "tcp_tcp_segment_data", "tcp_segment_data",
            "udp_udp_payload", "udp_payload", "data_data", "data_data_data",
        ) or ""
        if isinstance(payload, list):
            payload = "".join(str(x) for x in payload)
        raw = b""
        if isinstance(payload, str) and payload:
            norm = payload.replace(":", "").replace(" ", "").replace("\n", "")
            try:
                raw = bytes.fromhex(norm)
            except ValueError:
                # уже текстовый payload — не теряем его
                if all(c.isprintable() or c in "\r\n\t" for c in payload[:256]):
                    raw = payload.encode("utf-8", "replace")

        http = {}
        method = g("http_http_request_method", "http_request_method")
        uri = g("http_http_request_uri", "http_http_request_full_uri", "http_request_uri", "http_request_full_uri")
        hosth = g("http_http_host", "http_host")
        ua = g("http_http_user_agent", "http_user_agent")
        code = g("http_http_response_code", "http_response_code")
        ctype = g("http_http_content_type", "http_content_type")
        cenc = g("http_http_content_encoding", "http_content_encoding")
        headers = g("http_http_request_line", "http_http_response_line", all_values=True) or []
        if isinstance(headers, str):
            headers = [headers]
        if method or uri or code:
            http = {
                "method": str(method or ""), "path": str(uri or ""), "host": str(hosth or ""),
                "user_agent": str(ua or ""), "status": str(code or ""),
                "content_type": str(ctype or ""), "content_encoding": str(cenc or ""),
                "headers": [str(h) for h in headers if isinstance(h, str)][:30],
            }
            if method:
                http["summary"] = f"{method} {uri or '/'}"
            elif code:
                http["summary"] = f"HTTP {code}"
        if not raw and method and uri:
            raw = f"{method} {uri} HTTP/1.1\r\nHost: {hosth or ''}\r\n".encode("utf-8", "replace")
        if not src and not dst and not raw:
            return None
        tcp_seq = g("tcp_tcp_seq", "tcp_seq") or 0
        tcp_flags = g("tcp_tcp_flags_str", "tcp_tcp_flags", "tcp_flags") or ""
        return {
            "ts": ts, "src_ip": str(src or ""), "dst_ip": str(dst or ""),
            "src_port": int(sport or 0), "dst_port": int(dport or 0),
            "proto": proto, "raw": raw, "http": http, "stream_id": stream_id,
            "tcp_seq": tcp_seq, "tcp_flags": str(tcp_flags),
        }

    # --- batch post-processing: reassembly + checker/team diff ---
    def _postprocess(self, sids: list[int]) -> dict:
        reassembled = 0
        messages_total = 0
        for sid in sids:
            stream = self.db.one("SELECT * FROM streams WHERE id=?", (sid,))
            if not stream:
                continue
            rows = self.db.q("SELECT * FROM packets WHERE stream_id=? ORDER BY ts ASC, id ASC", (sid,))
            pkts = []
            for p in rows:
                try:
                    raw = base64.b64decode(p.get("payload_b64") or "")
                except Exception:
                    raw = b""
                pkts.append({
                    "direction": p.get("direction"), "tcp_seq": p.get("tcp_seq") or 0,
                    "payload": raw, "ts": p.get("ts"), "tcp_flags": p.get("tcp_flags") or "",
                })
            asm = reassemble_stream(pkts)
            msgs = asm.get("messages") or []
            messages_total += len(msgs)
            if any(asm[d].get("len") for d in ("c2s", "s2c")):
                reassembled += 1
            meta_patch = {
                "reassembly": {
                    "c2s_len": asm["c2s"].get("len", 0),
                    "s2c_len": asm["s2c"].get("len", 0),
                    "c2s_gaps": asm["c2s"].get("gaps", 0),
                    "s2c_gaps": asm["s2c"].get("gaps", 0),
                    "c2s_segments": asm["c2s"].get("segments", 0),
                    "s2c_segments": asm["s2c"].get("segments", 0),
                    "http_messages": len(msgs),
                },
                "conversation": (asm.get("conversation") or "")[:120_000],
                "http_messages": [_short_http(m) for m in msgs[:30]],
            }
            self.db.update_stream_meta(sid, meta_patch)
            # если summary был пустой/технический — поднимем первый HTTP request
            req = next((m for m in msgs if m.get("type") == "request"), None)
            if req and (not stream.get("summary") or stream["summary"].startswith("TCP ")):
                summ = f"{req.get('method')} {req.get('path')}"[:160]
                self.db.ex("UPDATE streams SET summary=?, cluster=? WHERE id=?",
                           (summ, cluster_key(req.get("method", ""), req.get("path", ""),
                                              req.get("headers", {}).get("host", "")), sid))
        diff = self._checker_diff()
        return {"reassembled": reassembled, "http_messages": messages_total, "diff": diff}

    def _checker_diff(self) -> dict:
        rows = self.db.q(
            """SELECT s.id AS stream_id, s.src_role AS role, p.http_json AS http_json,
                      p.ts AS ts, p.tick AS tick, p.src_ip AS src_ip, p.dst_ip AS dst_ip
               FROM packets p JOIN streams s ON s.id=p.stream_id
               WHERE p.http_json IS NOT NULL AND p.http_json NOT IN ('', '{}')
               ORDER BY p.ts ASC LIMIT 20000"""
        )
        checker: set[str] = set()
        team: dict[str, dict] = {}
        checker_methods: set[str] = set()
        team_methods: dict[str, dict] = {}
        for r in rows:
            try:
                h = json.loads(r["http_json"] or "{}")
            except Exception:
                continue
            method = (h.get("method") or "").upper()
            path = h.get("path") or ""
            if not method or not path:
                continue
            key = f"{method} {normalize_path(path)}"
            role = r.get("role") or ""
            if role == "checker":
                checker.add(key)
                checker_methods.add(method)
            elif role == "team":
                team.setdefault(key, r)
                team_methods.setdefault(method, r)
        out = {"checker_endpoints": len(checker), "team_endpoints": len(team), "new": 0}
        if not checker:
            out["note"] = "no checker baseline yet"
            return out
        added = 0
        for key, r in team.items():
            if key in checker:
                continue
            mk = f"diff:endpoint:{key}"
            if self.db.one("SELECT v FROM meta WHERE k=?", (mk,)):
                continue
            self.db.ex("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (mk, str(time.time())))
            self.db.add_finding(
                ts=float(r.get("ts") or time.time()), tick=int(r.get("tick") or 0),
                kind="team_only_endpoint", severity="warn", stream_id=int(r.get("stream_id") or 0),
                src_ip=r.get("src_ip") or "", dst_ip=r.get("dst_ip") or "",
                detail=f"DIFF: endpoint есть у команды, но не у чекера — {key}",
                evidence={"endpoint": key, "mode": "checker-vs-team"},
            )
            added += 1
        for method, r in team_methods.items():
            if method in checker_methods:
                continue
            mk = f"diff:method:{method}"
            if self.db.one("SELECT v FROM meta WHERE k=?", (mk,)):
                continue
            self.db.ex("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (mk, str(time.time())))
            self.db.add_finding(
                ts=float(r.get("ts") or time.time()), tick=int(r.get("tick") or 0),
                kind="method_anomaly", severity="warn", stream_id=int(r.get("stream_id") or 0),
                src_ip=r.get("src_ip") or "", dst_ip=r.get("dst_ip") or "",
                detail=f"DIFF: HTTP-метод {method} не встречался у чекера",
                evidence={"method": method, "mode": "checker-vs-team"},
            )
            added += 1
        # diff по размеру ответа: команда получает заметно больше, чем чекер
        sizes = self.db.q(
            """SELECT id, src_role AS role, cluster, bytes, tick, src_ip, dst_ip
               FROM streams WHERE cluster != '' AND src_role IN ('checker','team')"""
        )
        checker_sizes: dict[str, list[int]] = {}
        team_sizes: dict[str, list[dict]] = {}
        for r in sizes:
            c = r.get("cluster") or ""
            try:
                b = int(r.get("bytes") or 0)
            except Exception:
                b = 0
            if r.get("role") == "checker":
                checker_sizes.setdefault(c, []).append(b)
            elif r.get("role") == "team":
                team_sizes.setdefault(c, []).append(r)
        for cluster, rows in team_sizes.items():
            base = checker_sizes.get(cluster)
            if not base:
                continue
            avg = max(1, sum(base) // len(base))
            biggest = max(rows, key=lambda x: int(x.get("bytes") or 0))
            bb = int(biggest.get("bytes") or 0)
            if bb > max(4096, avg * 3):
                mk = f"diff:size:{cluster}"
                if not self.db.one("SELECT v FROM meta WHERE k=?", (mk,)):
                    self.db.ex("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (mk, str(time.time())))
                    self.db.add_finding(
                        ts=time.time(), tick=int(biggest.get("tick") or 0),
                        kind="response_size_anomaly", severity="warn",
                        stream_id=int(biggest.get("id") or 0),
                        src_ip=biggest.get("src_ip") or "", dst_ip=biggest.get("dst_ip") or "",
                        detail=f"DIFF: ответ команде {bb}B против ~{avg}B у чекера для {cluster}",
                        evidence={"cluster": cluster, "team_bytes": bb, "checker_avg": avg},
                    )
                    added += 1
        # абсолютно большой ответ от команды
        try:
            limit = int((self.cfg.get("analyzers") or {}).get("large_response_bytes") or 1048576)
        except Exception:
            limit = 1048576
        for r in self.db.q(
            """SELECT id,tick,src_ip,dst_ip,bytes,summary FROM streams
               WHERE src_role='team' AND bytes >= ? ORDER BY bytes DESC LIMIT 50""", (limit,)
        ):
            mk = f"diff:large:{r['id']}"
            if self.db.one("SELECT v FROM meta WHERE k=?", (mk,)):
                continue
            self.db.ex("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (mk, str(time.time())))
            self.db.add_finding(
                ts=time.time(), tick=int(r.get("tick") or 0), kind="large_response", severity="warn",
                stream_id=int(r.get("id") or 0), src_ip=r.get("src_ip") or "", dst_ip=r.get("dst_ip") or "",
                detail=f"Большой ответ команде: {r.get('bytes')}B — {r.get('summary')}",
                evidence={"bytes": r.get("bytes"), "limit": limit},
            )
            added += 1
        out["new"] = added
        return out

    # --- logs ---
    def ingest_log_file(self, path: Path) -> dict:
        st = path.stat()
        if self.db.seen_file(str(path), st.st_size, st.st_mtime):
            return {"skipped": True}
        text = path.read_text(encoding="utf-8", errors="replace")
        count = 0
        touched: list[int] = []
        for line in text.splitlines():
            m = NGINX_RE.match(line)
            if m:
                sid = self._ingest_nginx_line(m, line)
                if sid:
                    touched.append(int(sid))
                count += 1
            else:
                # generic line: search flags/flag_ids
                flags = find_flags(line, self.flag_fmt)
                fids = find_flag_ids(line, self.flag_ids)
                ts = time.time(); tick = self._tick(ts)
                if flags:
                    self.db.add_finding(ts=ts, tick=tick, kind="flag_in_log", severity="critical",
                                        detail=f"Флаг в логе {path.name}: {line[:180]}", evidence={"flags": flags})
                for fid in fids:
                    self.db.add_finding(ts=ts, tick=tick, kind="flag_id_hit", severity="critical",
                                        detail=f"FLAG_ID в логе {path.name}: {fid}",
                                        evidence={"flag_id": fid, "line": line[:300]})
                if flags or fids:
                    count += 1
        post = self._postprocess(sorted(set(touched))) if touched else {}
        self.db.mark_file(str(path), st.st_size, st.st_mtime, "log", {"lines": count, **post})
        return {"ok": True, "lines": count, **post}

    def _ingest_nginx_line(self, m: re.Match, raw_line: str):
        d = m.groupdict()
        # nginx time format: 10/Oct/2000:13:55:36 -0700 - rough parse
        ts = time.time()
        try:
            from datetime import datetime
            ts = datetime.strptime(d["ts"].split()[0], "%d/%b/%Y:%H:%M:%S").timestamp()
        except Exception:
            pass
        tick = self._tick(ts)
        src = d["ip"]
        method = d["method"]
        path = d["path"]
        status = d["status"]
        ua = d.get("ua", "")
        http = {"method": method, "path": path, "status": status, "user_agent": ua, "summary": f"{method} {path} -> {status}"}
        raw = raw_line.encode("utf-8", "replace")
        pkt = {
            "ts": ts, "src_ip": src, "dst_ip": (self.cfg.get("network") or {}).get("my_team_ip", "self"),
            "src_port": 0, "dst_port": 80, "proto": "http", "raw": raw, "http": http,
        }
        return self.ingest_packet(pkt)


def _short_http(m: dict) -> dict:
    h = m.get("headers") or {}
    return {
        "type": m.get("type"), "method": m.get("method"), "path": m.get("path"),
        "status": m.get("status"), "host": h.get("host"), "content_type": h.get("content-type"),
        "body_len": m.get("body_len"), "body_text": (m.get("body_text") or "")[:4000],
    }


def shutil_which(name: str) -> str | None:
    from shutil import which
    return which(name)

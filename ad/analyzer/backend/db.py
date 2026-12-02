#!/usr/bin/env python3
"""SQLite storage for Blackwall AD Analyzer. Stdlib only."""
from __future__ import annotations
import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS ingested_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT UNIQUE,
  size INTEGER,
  mtime REAL,
  ingested_at REAL,
  kind TEXT,
  stats_json TEXT
);
CREATE TABLE IF NOT EXISTS streams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  stream_key TEXT UNIQUE,
  proto TEXT,
  src_ip TEXT, src_port INTEGER,
  dst_ip TEXT, dst_port INTEGER,
  first_ts REAL, last_ts REAL,
  tick INTEGER,
  packets INTEGER DEFAULT 0,
  bytes INTEGER DEFAULT 0,
  flags_out INTEGER DEFAULT 0,
  flags_in INTEGER DEFAULT 0,
  status TEXT DEFAULT 'new',
  tag TEXT DEFAULT '',
  src_role TEXT DEFAULT 'unknown',
  dst_role TEXT DEFAULT 'unknown',
  service TEXT DEFAULT '',
  summary TEXT DEFAULT '',
  cluster TEXT DEFAULT '',
  meta_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS packets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  stream_id INTEGER,
  ts REAL,
  tick INTEGER,
  direction TEXT,   -- c2s | s2c | other
  src_ip TEXT, src_port INTEGER,
  dst_ip TEXT, dst_port INTEGER,
  proto TEXT,
  payload_b64 TEXT,
  payload_text TEXT,
  decoded_json TEXT,
  http_json TEXT,
  flags_json TEXT,
  size INTEGER,
  tcp_seq INTEGER DEFAULT 0,
  tcp_flags TEXT DEFAULT '',
  FOREIGN KEY(stream_id) REFERENCES streams(id)
);
CREATE INDEX IF NOT EXISTS idx_packets_stream ON packets(stream_id, ts);
CREATE INDEX IF NOT EXISTS idx_packets_ts ON packets(ts);
CREATE TABLE IF NOT EXISTS findings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL,
  tick INTEGER,
  kind TEXT,
  severity TEXT,
  stream_id INTEGER,
  src_ip TEXT, dst_ip TEXT,
  detail TEXT,
  evidence_json TEXT,
  ack INTEGER DEFAULT 0,
  notified INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_findings_ts ON findings(ts);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL,
  stream_id INTEGER,
  author TEXT,
  text TEXT
);
CREATE TABLE IF NOT EXISTS rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL,
  name TEXT,
  kind TEXT,          -- regex | contains | yara_like | suricata_like
  pattern TEXT,
  action TEXT,        -- dry-run | alert
  enabled INTEGER DEFAULT 1,
  hits INTEGER DEFAULT 0,
  last_hit_ts REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS flag_ids (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL,
  flag_id TEXT UNIQUE,
  service TEXT DEFAULT '',
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rule_hits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL,
  rule_id INTEGER,
  packet_id INTEGER,
  stream_id INTEGER,
  snippet TEXT
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self):
        """Безопасные ALTER для БД, созданных до расширения схемы."""
        want = {
            "packets": {"tcp_seq": "INTEGER DEFAULT 0", "tcp_flags": "TEXT DEFAULT ''"},
            "findings": {"notified": "INTEGER DEFAULT 0"},
            "rules": {"last_hit_ts": "REAL DEFAULT 0"},
        }
        for table, cols in want.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col, typ in cols.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")

    def close(self):
        self.conn.close()

    def q(self, sql: str, args: tuple = ()):  # fetchall
        cur = self.conn.execute(sql, args)
        return [dict(r) for r in cur.fetchall()]

    def one(self, sql: str, args: tuple = ()):
        cur = self.conn.execute(sql, args)
        r = cur.fetchone()
        return dict(r) if r else None

    def ex(self, sql: str, args: tuple = ()):
        cur = self.conn.execute(sql, args)
        self.conn.commit()
        return cur.lastrowid

    def executemany(self, sql: str, rows):
        self.conn.executemany(sql, rows)
        self.conn.commit()

    # --- ingested files ---
    def seen_file(self, path: str, size: int, mtime: float) -> bool:
        r = self.one("SELECT 1 FROM ingested_files WHERE path=? AND size=? AND mtime=?", (path, size, mtime))
        return bool(r)

    def mark_file(self, path: str, size: int, mtime: float, kind: str, stats: dict):
        self.ex(
            "INSERT OR REPLACE INTO ingested_files(path,size,mtime,ingested_at,kind,stats_json) VALUES(?,?,?,?,?,?)",
            (path, size, mtime, time.time(), kind, json.dumps(stats, ensure_ascii=False)),
        )

    # --- streams/packets ---
    def upsert_stream(self, key: str, **kw):
        now = kw.get("last_ts") or time.time()
        row = self.one("SELECT * FROM streams WHERE stream_key=?", (key,))
        if not row:
            self.ex(
                """INSERT INTO streams(stream_key,proto,src_ip,src_port,dst_ip,dst_port,first_ts,last_ts,tick,packets,bytes,flags_out,flags_in,status,tag,src_role,dst_role,service,summary,cluster,meta_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, kw.get("proto",""), kw.get("src_ip",""), kw.get("src_port",0), kw.get("dst_ip",""), kw.get("dst_port",0),
                 kw.get("first_ts",now), now, kw.get("tick",0), kw.get("packets",0), kw.get("bytes",0),
                 kw.get("flags_out",0), kw.get("flags_in",0), kw.get("status","new"), kw.get("tag",""),
                 kw.get("src_role","unknown"), kw.get("dst_role","unknown"), kw.get("service",""), kw.get("summary",""),
                 kw.get("cluster",""), json.dumps(kw.get("meta",{}), ensure_ascii=False)),
            )
            return self.one("SELECT * FROM streams WHERE stream_key=?", (key,))
        # update aggregate fields
        sets = ["last_ts=?", "packets=packets+?", "bytes=bytes+?", "flags_out=flags_out+?", "flags_in=flags_in+?"]
        args = [now, kw.get("packets",0), kw.get("bytes",0), kw.get("flags_out",0), kw.get("flags_in",0)]
        for f in ["summary","cluster","service","src_role","dst_role","status","tag"]:
            if f in kw and kw[f]:
                sets.append(f"{f}=?"); args.append(kw[f])
        args.append(key)
        self.ex(f"UPDATE streams SET {', '.join(sets)} WHERE stream_key=?", tuple(args))
        return self.one("SELECT * FROM streams WHERE stream_key=?", (key,))

    def add_packet(self, **p):
        return self.ex(
            """INSERT INTO packets(stream_id,ts,tick,direction,src_ip,src_port,dst_ip,dst_port,proto,payload_b64,payload_text,decoded_json,http_json,flags_json,size,tcp_seq,tcp_flags)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (p.get("stream_id"), p.get("ts"), p.get("tick"), p.get("direction"), p.get("src_ip"), p.get("src_port"),
             p.get("dst_ip"), p.get("dst_port"), p.get("proto"), p.get("payload_b64"), p.get("payload_text"),
             json.dumps(p.get("decoded",{}), ensure_ascii=False), json.dumps(p.get("http",{}), ensure_ascii=False),
             json.dumps(p.get("flags",[]), ensure_ascii=False), p.get("size",0),
             p.get("tcp_seq",0), p.get("tcp_flags","")),
        )

    def add_finding(self, **f):
        return self.ex(
            "INSERT INTO findings(ts,tick,kind,severity,stream_id,src_ip,dst_ip,detail,evidence_json,notified) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f.get("ts",time.time()), f.get("tick",0), f.get("kind"), f.get("severity","info"), f.get("stream_id"),
             f.get("src_ip",""), f.get("dst_ip",""), f.get("detail",""), json.dumps(f.get("evidence",{}), ensure_ascii=False),
             1 if f.get("notified") else 0),
        )

    def update_stream_meta(self, sid: int, patch: dict):
        row = self.one("SELECT meta_json FROM streams WHERE id=?", (sid,))
        if not row:
            return
        try:
            meta = json.loads(row.get("meta_json") or "{}")
        except Exception:
            meta = {}
        meta.update(patch)
        self.ex("UPDATE streams SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), sid))

    def pending_findings(self, limit: int = 20):
        return self.q(
            "SELECT * FROM findings WHERE notified=0 AND severity IN ('critical','warn') ORDER BY id ASC LIMIT ?",
            (limit,),
        )

    def mark_notified(self, ids: list[int]):
        if not ids:
            return
        qs = ",".join("?" for _ in ids)
        self.ex(f"UPDATE findings SET notified=1 WHERE id IN ({qs})", tuple(ids))

    def add_rule_hit(self, rule_id, packet_id, stream_id, snippet):
        self.ex(
            "INSERT INTO rule_hits(ts,rule_id,packet_id,stream_id,snippet) VALUES(?,?,?,?,?)",
            (time.time(), rule_id, packet_id, stream_id, snippet[:500]),
        )
        self.ex("UPDATE rules SET hits=hits+1, last_hit_ts=? WHERE id=?", (time.time(), rule_id))

    def add_flag_id(self, flag_id: str, service: str = "", note: str = ""):
        self.ex(
            "INSERT OR IGNORE INTO flag_ids(ts,flag_id,service,note) VALUES(?,?,?,?)",
            (time.time(), flag_id.strip(), service, note),
        )
        return self.one("SELECT * FROM flag_ids WHERE flag_id=?", (flag_id.strip(),))

    def stats(self):
        s = {}
        for k, sql in {
            "streams": "SELECT COUNT(*) c FROM streams",
            "packets": "SELECT COUNT(*) c FROM packets",
            "findings": "SELECT COUNT(*) c FROM findings",
            "flag_out": "SELECT COUNT(*) c FROM findings WHERE kind='flag_outbound'",
            "flag_ids": "SELECT COUNT(*) c FROM flag_ids",
            "flag_id_hits": "SELECT COUNT(*) c FROM findings WHERE kind='flag_id_hit'",
            "rule_hits": "SELECT COUNT(*) c FROM rule_hits",
            "ack": "SELECT COUNT(*) c FROM findings WHERE ack=1",
        }.items():
            s[k] = self.one(sql)["c"]
        return s

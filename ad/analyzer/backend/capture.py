#!/usr/bin/env python3
"""Пассивный live capture через tcpdump + auto-ingest. Никакой блокировки."""
from __future__ import annotations
import glob
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path


class CaptureManager:
    def __init__(self, cfg: dict, ingestor):
        self.cfg = cfg
        self.ingestor = ingestor
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.last_scan = 0.0
        self.ingested: list[str] = []
        self.error = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def cap_cfg(self) -> dict:
        return self.cfg.get("capture") or {}

    def pcap_dir(self) -> Path:
        raw = self.cap_cfg.get("pcap_dir") or "captures"
        p = Path(raw)
        if not p.is_absolute():
            p = Path(self.cfg.get("_base_dir") or ".") / p
        p.mkdir(parents=True, exist_ok=True)
        return p

    def command(self) -> list[str]:
        iface = str(self.cap_cfg.get("interface") or "any")
        bpf = str(self.cap_cfg.get("bpf") or "tcp or udp")
        rotate = int(self.cap_cfg.get("rotate_seconds") or 60)
        pattern = str(self.pcap_dir() / "blackwall-%Y%m%d-%H%M%S.pcap")
        return ["tcpdump", "-i", iface, "-nn", "-s", "0", "-U",
                "-G", str(rotate), "-w", pattern, bpf]

    def status(self) -> dict:
        return {
            "running": bool(self.proc and self.proc.poll() is None),
            "pid": self.proc.pid if self.proc else None,
            "cmd": " ".join(self.command()),
            "pcap_dir": str(self.pcap_dir()),
            "started_at": self.started_at,
            "last_scan": self.last_scan,
            "ingested": self.ingested[-20:],
            "error": self.error,
            "tcpdump": bool(shutil.which("tcpdump")),
        }

    def start(self) -> dict:
        with self._lock:
            if self.proc and self.proc.poll() is None:
                return {"ok": True, "already": True, **self.status()}
            if not shutil.which("tcpdump"):
                self.error = "tcpdump не найден"
                return {"ok": False, "error": self.error}
            self.error = ""
            try:
                self.proc = subprocess.Popen(self.command(), stdout=subprocess.DEVNULL,
                                             stderr=subprocess.PIPE, text=True)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                return {"ok": False, "error": self.error}
            self.started_at = time.time()
            self._stop.clear()
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="bw-capture-scan", daemon=True)
                self._thread.start()
            time.sleep(0.3)
            if self.proc.poll() is not None:
                try:
                    err = (self.proc.stderr.read() or "")[:500] if self.proc.stderr else ""
                except Exception:
                    err = ""
                self.error = err or "tcpdump завершился сразу (нет root/CAP_NET_RAW?)"
                return {"ok": False, "error": self.error, **self.status()}
            return {"ok": True, **self.status()}

    def stop(self) -> dict:
        with self._lock:
            self._stop.set()
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except Exception:
                    self.proc.kill()
            self.proc = None
            return {"ok": True, **self.status()}

    def _loop(self):
        interval = max(5, int(self.cap_cfg.get("scan_interval") or 10))
        while not self._stop.wait(interval):
            try:
                self.scan_once()
            except Exception as e:
                self.error = f"scan: {type(e).__name__}: {e}"

    def scan_once(self) -> dict:
        """Ингестит завершённые pcap и новые строки логов."""
        now = time.time()
        self.last_scan = now
        results = []
        # pcap: не трогаем файл, который tcpdump ещё пишет (свежий mtime)
        for path in sorted(self.pcap_dir().glob("*.pcap*")):
            try:
                if now - path.stat().st_mtime < 2:
                    continue
                res = self.ingestor.ingest_pcap(path)
                if not res.get("skipped"):
                    results.append({"file": str(path), **res})
                    self.ingested.append(str(path))
            except Exception as e:
                results.append({"file": str(path), "error": f"{type(e).__name__}: {e}"})
        # логи
        for pat in (self.cfg.get("ingest") or {}).get("log_globs") or []:
            for path_s in glob.glob(pat):
                path = Path(path_s)
                if not path.is_file():
                    continue
                try:
                    res = self.ingestor.ingest_log_file(path)
                    if not res.get("skipped"):
                        results.append({"file": str(path), **res})
                except Exception as e:
                    results.append({"file": str(path), "error": f"{type(e).__name__}: {e}"})
        return {"ok": True, "results": results, "ts": now}

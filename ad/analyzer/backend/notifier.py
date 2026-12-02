#!/usr/bin/env python3
"""Optional notifications: Telegram / Discord / Mattermost. Stdlib only.

Ничего не блокирует. Если канал не настроен — просто помечает алерты
как обработанные, чтобы не спамить при каждом ingest.
"""
from __future__ import annotations
import json
import time
import urllib.parse
import urllib.request


def _cfg(cfg: dict) -> dict:
    n = (cfg.get("notifications") or {})
    # backward compat: alerts.telegram_* из первого черновика
    a = (cfg.get("alerts") or {})
    if not n.get("telegram_bot_token") and a.get("telegram_bot_token"):
        n = dict(n)
        n["telegram_bot_token"] = a.get("telegram_bot_token")
        n["telegram_chat_id"] = a.get("telegram_chat_id")
    return n


def _post(url: str, payload: dict, timeout: float = 5.0) -> tuple[bool, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status < 300, r.read(200).decode("utf-8", "replace")
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def channels(cfg: dict) -> list[str]:
    n = _cfg(cfg)
    out = []
    if n.get("telegram_bot_token") and n.get("telegram_chat_id"):
        out.append("telegram")
    if n.get("discord_webhook"):
        out.append("discord")
    if n.get("mattermost_webhook"):
        out.append("mattermost")
    return out


def format_finding(f: dict) -> str:
    return (
        "PROJECT BLACKWALL // AD ANALYZER\n"
        f"[{str(f.get('severity', 'info')).upper()}] {f.get('kind')}\n"
        f"{f.get('detail')}\n"
        f"{f.get('src_ip')} -> {f.get('dst_ip')} | tick {f.get('tick')} | stream {f.get('stream_id')}"
    )


def send_finding(cfg: dict, finding: dict) -> dict:
    n = _cfg(cfg)
    text = format_finding(finding)
    results: dict[str, str] = {}
    token = n.get("telegram_bot_token")
    chat = n.get("telegram_chat_id")
    if token and chat:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        ok, msg = _post(url, {"chat_id": str(chat), "text": text, "disable_web_page_preview": True})
        results["telegram"] = "ok" if ok else msg
    if n.get("discord_webhook"):
        ok, msg = _post(str(n["discord_webhook"]), {"content": text})
        results["discord"] = "ok" if ok else msg
    if n.get("mattermost_webhook"):
        ok, msg = _post(str(n["mattermost_webhook"]), {"text": text})
        results["mattermost"] = "ok" if ok else msg
    return results


def flush_pending(db, cfg: dict, limit: int = 10) -> dict:
    """Отправляет неотправленные critical/warn находки. Возвращает отчёт."""
    pending = db.pending_findings(limit=limit)
    if not pending:
        return {"sent": 0, "channels": channels(cfg)}
    chans = channels(cfg)
    if not chans:
        # каналов нет — помечаем, чтобы не читать их повторно
        db.mark_notified([f["id"] for f in pending])
        return {"sent": 0, "channels": [], "note": "notifications disabled"}
    sent = 0
    errors = []
    for f in pending:
        try:
            res = send_finding(cfg, f)
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")
            continue
        if any(v == "ok" for v in res.values()):
            db.mark_notified([f["id"]])
            sent += 1
        else:
            errors.append(str(res)[:300])
    return {"sent": sent, "channels": chans, "errors": errors[:5], "ts": time.time()}

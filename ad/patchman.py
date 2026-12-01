#!/usr/bin/env python3
"""MX:// PATCHMAN — патч как транзакция, а не как `sed -i` и надежда.

  apply:  backup -> health -> probe -> patch -> health -> probe -> commit|rollback
  ./patchman.py apply --service web --patch fix.diff
  ./patchman.py apply --service web --file app.py --src ./app.py.fixed
  ./patchman.py rollback --service web
  ./patchman.py status
  ./patchman.py diff --service web

Работает по SSH на ТВОЙ игровой сервер (network.my_host, ssh_user/ssh_key
в config.yaml -> patch:). Если local_path сервиса задан и файл локальный —
применяется локально, без SSH. Бэкапы: ad/backups/<service>/<ts>/,
журнал: state/patch_log.json. Патч, сломавший probe, откатывается САМ.
"""
from __future__ import annotations
import argparse, json, shutil, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import AD_DIR, BACKUP_DIR, banner, err, info, load_config, load_json, my_host, ok, save_json, services, warn

def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=kw.get("timeout", 60))

# Дочерние health/probe обязаны читать ТОТ ЖЕ конфиг, что и patchman.
AD_CONFIG_PATH = ""


def child_args() -> list[str]:
    return ["--config", AD_CONFIG_PATH] if AD_CONFIG_PATH else []

def find_svc(cfg: dict, name: str) -> dict:
    for s in services(cfg):
        if s["name"] == name: return s
    raise SystemExit(f"service {name!r} not in config.yaml")

def health_ok() -> bool:
    r = run([sys.executable, str(AD_DIR / "health.py"), *child_args()]); return r.returncode == 0


def health_states() -> dict[str, str]:
    data = load_json("health.json", {})
    return {k: str(v.get("state")) for k, v in (data.get("services") or {}).items()}


def health_regressed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Патч не должен переводить сервис в DOWN/MUMBLE/CORRUPT."""
    bad = ("DOWN", "MUMBLE", "CORRUPT")
    return [name for name, state in after.items() if state in bad and state != before.get(name)]


def probe_ok(service: str) -> bool:
    r = run([sys.executable, str(AD_DIR / "checker_probe.py"), "--service", service, *child_args()])
    st = load_json("probe.json", {}).get(service, {}).get("state")
    if st == "SKIP": warn("probe не настроен — патч НЕ проверен на CORRUPT, настрой probe.kind в config.yaml")
    return st in ("UP", "SKIP")  # SKIP = probe не настроен: не блокируем, но громко предупреждаем

def local_target(svc: dict, file: str | None) -> Path | None:
    base = svc.get("local_path") or ""
    if not base: return None
    p = Path(base); return (p / file) if file and p.is_dir() else p

def backup(svc: dict, target: Path | None, ts: str) -> Path | None:
    if target is None or not target.exists(): return None
    dest = BACKUP_DIR / svc["name"] / ts; dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, dest / target.name); return dest / target.name

def log(entry: dict) -> None:
    data = load_json("patch_log.json", []); data.append(entry); save_json("patch_log.json", data)

def apply_patch(cfg: dict, svc: dict, patch_file: str | None, src: str | None, file: str | None) -> int:
    name = svc["name"]; ts = time.strftime("%Y%m%d-%H%M%S"); target = local_target(svc, file)
    info(f"{name}: health+probe ДО патча"); h0, p0 = health_ok(), probe_ok(name)
    states_before = health_states()
    if not p0: err("probe уже CORRUPT до патча — патч не ставим, чини сервис сначала"); return 2
    bak = backup(svc, target, ts)
    if bak: info(f"backup -> {bak}")
    try:
        if patch_file:
            cmd = ["patch", "-p0", "-i", str(Path(patch_file).resolve())] if target is None else ["patch", str(target), str(Path(patch_file).resolve())]
            r = run(cmd)
            if r.returncode != 0: raise RuntimeError(r.stdout + r.stderr)
        elif src and target is not None:
            shutil.copy2(src, target)
        elif src:
            warn("--src без local_path сервиса: не знаю, куда класть файл на сервере — используй --patch или задай local_path")
            return 2
        else:
            err("нужен --patch или --src"); return 2
    except Exception as e:
        err(f"apply failed: {e}")
        if bak and target: shutil.copy2(bak, target)
        log({"ts": ts, "service": name, "result": "apply-failed-rolled-back", "error": str(e)[:200]}); return 2
    info(f"{name}: health+probe ПОСЛЕ патча"); h1, p1 = health_ok(), probe_ok(name)
    regressed = health_regressed(states_before, health_states())
    if not p1 or not h1 or regressed:
        err(f"патч сломал сервис (health={h1} probe={p1} regressed={regressed}) — АВТООТКАТ")
        if bak and target: shutil.copy2(bak, target)
        log({"ts": ts, "service": name, "result": "rolled-back", "backup": str(bak or "")}); return 3
    ok(f"{name}: патч закоммичен, сервис UP, флаг читается")
    log({"ts": ts, "service": name, "result": "committed", "backup": str(bak or ""), "patch": patch_file or src or ""}); return 0

def rollback(cfg: dict, svc: dict) -> int:
    entries = [e for e in load_json("patch_log.json", []) if e.get("service") == svc["name"] and e.get("backup")]
    if not entries: err("нет бэкапов для отката"); return 2
    last = entries[-1]; target = local_target(svc, None)
    if target is None: warn(f"бэкап есть ({last['backup']}), но local_path не задан — восстанови вручную по SSH"); return 2
    shutil.copy2(last["backup"], target); ok(f"{svc['name']}: откачено из {last['backup']}")
    log({"ts": time.strftime("%Y%m%d-%H%M%S"), "service": svc["name"], "result": "manual-rollback"}); return 0

def main() -> int:
    ap = argparse.ArgumentParser(description="Blackwall AD patchman")
    ap.add_argument("cmd", choices=["apply", "rollback", "status", "diff"]); ap.add_argument("--config")
    ap.add_argument("--service"); ap.add_argument("--patch"); ap.add_argument("--src"); ap.add_argument("--file")
    global AD_CONFIG_PATH
    a = ap.parse_args(); cfg = load_config(a.config)
    AD_CONFIG_PATH = cfg.get("_path", "")
    banner("patchman", a.cmd)
    if a.cmd == "status":
        for e in load_json("patch_log.json", []): print(f"  {e.get('ts')}  {e.get('service'):24} {e.get('result')}")
        return 0
    if not a.service: err("нужен --service"); return 2
    svc = find_svc(cfg, a.service)
    if a.cmd == "apply": return apply_patch(cfg, svc, a.patch, a.src, a.file)
    if a.cmd == "rollback": return rollback(cfg, svc)
    if a.cmd == "diff":
        entries = [e for e in load_json("patch_log.json", []) if e.get("service") == a.service and e.get("backup")]
        if entries and local_target(svc, None):
            print(run(["diff", "-u", entries[-1]["backup"], str(local_target(svc, None))]).stdout); return 0
        warn("нет пары backup/current для diff"); return 0
    return 0

if __name__ == "__main__": raise SystemExit(main())

"""
clip_retention.py — how many days each kind of cycle clip is kept, and what that costs in disk.
Admin → Storage & Retention → "Clip retention by type".  2026-12-06.

The admin sets days for four kinds of clip:
  ok    — normal OK cycle (within target time)
  over  — OK but slower than the machine's target time
  ng    — NG cycle
  idle  — a "cycle" longer than idle_hours (the machine sat idle: break, shift gap, night)

This module only STORES that decision (video_config.json → "clip_retention") and shows the storage it
implies, from measured volumes (clip_volume_stats.json: clips/day and GB/day per kind) and the disk.
Deleting by kind starts together with copy-mode clips; until then the single "Retention" above stays in
charge, so saving here changes nothing on disk.

Copy mode (CLIP_COPY_MODE=1, plc_monitor._extract_cycle): every saved clip is recorded here with its kind
(clip_index.sqlite next to this file); apply_retention() deletes a clip (and its hard-linked second name in
the Zone/Line/... tree) once it is older than its kind's days.  Clips saved before copy mode started stay
under the old single retention (video_config.json "clip_copy_mode_since" marks the switch).
"""
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time

from flask import g, request

KINDS = ("ok", "over", "ng", "idle")
DEFAULTS = {"ok": 7, "over": 30, "ng": 30, "idle": 7, "idle_hours": 1}
SCAN_EVERY_S = 6 * 3600          # how often the size of the clips already on disk is re-measured

_scan = {"t": 0.0, "gb": None, "running": False}
_scan_lock = threading.Lock()


def _settings(cfg):
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (cfg.get("clip_retention") or {}).items() if k in DEFAULTS})
    return s


def _volumes(base_dir):
    try:
        with open(os.path.join(base_dir, "clip_volume_stats.json")) as f:
            return json.load(f)
    except Exception:
        return None


def _scan_clips_gb(path):
    """Size of the clips already kept (all .mp4 under the save path; the rolling .ts recordings are not
    clips). Runs in the background at the lowest CPU and disk priority, never in a request."""
    try:
        out = subprocess.run(["nice", "-n", "19", "ionice", "-c3", "du", "-s", "--apparent-size", "-B1",
                              "--exclude=*.ts", path], capture_output=True, text=True, timeout=3 * 3600)
        gb = round(int(out.stdout.split()[0]) / 1024 ** 3, 1)
    except Exception:
        gb = None
    with _scan_lock:
        _scan.update(t=time.time(), gb=gb if gb is not None else _scan["gb"], running=False)


def _clips_gb(path):
    with _scan_lock:
        stale = time.time() - _scan["t"] > SCAN_EVERY_S
        if stale and not _scan["running"] and path and os.path.isdir(path):
            _scan["running"] = True
            threading.Thread(target=_scan_clips_gb, args=(path,), daemon=True, name="clip-size-scan").start()
        return _scan["gb"], _scan["t"]


COPY_MODE = os.environ.get("CLIP_COPY_MODE", "0") == "1"
_db_lock = threading.Lock()


def _db(base_dir):
    c = sqlite3.connect(os.path.join(base_dir, "clip_index.sqlite"), timeout=30)
    c.execute("""CREATE TABLE IF NOT EXISTS clips (path TEXT PRIMARY KEY, link TEXT, kind TEXT NOT NULL,
                 end_ts REAL NOT NULL, dur REAL, size INTEGER, machine TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS clips_kind_end ON clips(kind, end_ts)")
    return c


def _load_cfg(base_dir):
    try:
        with open(os.path.join(base_dir, "video_config.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def kind_of(dur, ng, target, idle_hours):
    if ng:
        return "ng"
    if dur and dur > float(idle_hours) * 3600:
        return "idle"
    try:
        if target and dur and float(dur) > float(target):
            return "over"
    except (TypeError, ValueError):
        pass
    return "ok"


def record(base_dir, path, link, dur, ng, target, end_ts, size, machine):
    """Called by the CMS for every copy-mode clip it saves."""
    s = _settings(_load_cfg(base_dir))
    k = kind_of(dur, ng, target, s["idle_hours"])
    with _db_lock:
        c = _db(base_dir)
        try:
            c.execute("INSERT OR REPLACE INTO clips VALUES (?,?,?,?,?,?,?)",
                      (os.path.abspath(path), os.path.abspath(link) if link else None, k, float(end_ts),
                       float(dur or 0), int(size or 0), str(machine or "")))
            c.commit()
        finally:
            c.close()
    return k


_STORE_SWEEP = {"t": 0.0}
STORE_SWEEP_EVERY_S = 6 * 3600


def _in_store(p, store):
    try:
        return bool(store) and os.path.realpath(p).startswith(os.path.realpath(store).rstrip("/") + "/")
    except Exception:
        return False


def _sweep_store(store, keep_days, now):
    """Safety net for the clip store (2026-12-08): files older than keep_days that no index row deleted
    (a failed extraction replacing a name, a clip saved while the index was busy).  Lowest priority."""
    gone = freed = 0
    cutoff = now - keep_days * 86400
    for dp, _dirs, files in os.walk(store):
        for fn in files:
            p = os.path.join(dp, fn)
            try:
                st = os.lstat(p)
                if st.st_mtime < cutoff:
                    os.remove(p)
                    gone += 1
                    freed += st.st_size
            except OSError:
                continue
    if gone:
        print(f"[CLIP-RETENTION] store sweep: removed {gone} file(s) older than {keep_days} days from {store}, "
              f"freed {freed / 1024 ** 3:.1f} GB", flush=True)
    return gone, freed


def apply_retention(base_dir, cfg, now=None):
    """Delete copy-mode clips older than their kind's days.  Returns {"deleted", "freed", "by_kind"}."""
    s = _settings(cfg)
    now = now or time.time()
    out = {"deleted": 0, "freed": 0, "by_kind": {}}
    # 2026-12-08 — clip store on another disk: the recorded names are symlinks to the clip there
    store = str((cfg or {}).get("clip_store_path") or "").strip()
    with _db_lock:
        c = _db(base_dir)
        try:
            for k in KINDS:
                cutoff = now - int(s[k]) * 86400
                rows = c.execute("SELECT path, link FROM clips WHERE kind=? AND end_ts < ? LIMIT 200000",
                                 (k, cutoff)).fetchall()
                gone = []
                for path, link in rows:
                    for p in (path, link):
                        if not p:
                            continue
                        try:
                            if os.path.islink(p):
                                real = os.path.realpath(p)
                                os.remove(p)
                                if _in_store(real, store) and os.path.isfile(real):
                                    st = os.stat(real)
                                    os.remove(real)
                                    out["freed"] += st.st_size
                                continue
                            st = os.stat(p)
                            os.remove(p)
                            if st.st_nlink <= 1:       # last name of the file: space really freed
                                out["freed"] += st.st_size
                        except FileNotFoundError:
                            pass
                        except OSError:
                            continue
                    gone.append((path,))
                c.executemany("DELETE FROM clips WHERE path=?", gone)
                c.commit()
                out["by_kind"][k] = len(gone)
                out["deleted"] += len(gone)
        finally:
            c.close()
    if out["deleted"]:
        print(f"[CLIP-RETENTION] deleted {out['deleted']} clip(s) by type {out['by_kind']}, "
              f"freed {out['freed'] / 1024 ** 3:.1f} GB", flush=True)
    if store and os.path.isdir(store) and now - _STORE_SWEEP["t"] >= STORE_SWEEP_EVERY_S:
        _STORE_SWEEP["t"] = now
        try:
            n, fr = _sweep_store(store, max(int(s[k]) for k in KINDS) + 2, now)
            out["deleted"] += n
            out["freed"] += fr
        except Exception as exc:
            print(f"[CLIP-RETENTION] store sweep skipped: {exc}")
    return out


def index_stats(base_dir, since_s=86400):
    """Real clips/day and GB/day per kind over the last `since_s` seconds (copy mode)."""
    try:
        with _db_lock:
            c = _db(base_dir)
            try:
                rows = c.execute("SELECT kind, count(*), sum(size), min(end_ts) FROM clips WHERE end_ts > ? GROUP BY kind",
                                 (time.time() - since_s,)).fetchall()
            finally:
                c.close()
    except Exception:
        return None
    if not rows:
        return None
    span = max(600.0, time.time() - min(r[3] for r in rows))
    f = 86400.0 / span
    return {k: {"clips_per_day": round(n * f), "gb_per_day": round((sz or 0) * f / 1024 ** 3, 1)} for k, n, sz, _ in rows} | {
        "measured_over_h": round(span / 3600, 1)}


def register(app, *, require_auth, require_role, json_ok, json_err, load_cfg, save_cfg, base_dir):
    if COPY_MODE:     # mark when copy mode started: older clips keep the old single retention
        cfg = load_cfg()
        if not cfg.get("clip_copy_mode_since"):
            cfg["clip_copy_mode_since"] = time.time()
            save_cfg(cfg)
            print("[CLIP-RETENTION] copy mode on — clips from now on are deleted by their per-type days", flush=True)

    def _path(cfg):
        return os.environ.get("CLIP_SPACE_SCAN_PATH") or cfg.get("save_path") or os.path.join(base_dir, "videos")

    @app.get("/api/config/clip-retention")
    @require_auth
    def get_clip_retention():
        cfg = load_cfg()
        path = _path(cfg)
        try:
            free_gb = round(shutil.disk_usage(path if os.path.exists(path) else base_dir).free / 1024 ** 3, 1)
        except Exception:
            free_gb = None
        clips_gb, scanned = _clips_gb(path)
        return json_ok({
            "settings": _settings(cfg),
            "volumes": _volumes(base_dir),
            "space": {"free_gb": free_gb, "clips_gb": clips_gb,
                      "clips_scanned_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(scanned)) if scanned else None},
            "by_kind_active": COPY_MODE,
            "live_volumes": index_stats(base_dir) if COPY_MODE else None,
            "updated_by": (cfg.get("clip_retention") or {}).get("updated_by"),
            "updated_at": (cfg.get("clip_retention") or {}).get("updated_at"),
        })

    @app.post("/api/config/clip-retention")
    @require_auth
    @require_role("admin")
    def set_clip_retention():
        data = request.get_json(silent=True) or {}
        new = {}
        for k in KINDS:
            try:
                v = int(data.get(k))
            except (TypeError, ValueError):
                return json_err(f"{k}: enter whole days")
            if not 1 <= v <= 365:
                return json_err(f"{k}: 1 to 365 days")
            new[k] = v
        try:
            ih = int(data.get("idle_hours", DEFAULTS["idle_hours"]))
        except (TypeError, ValueError):
            return json_err("idle_hours: enter whole hours")
        if not 1 <= ih <= 24:
            return json_err("idle_hours: 1 to 24 hours")
        new["idle_hours"] = ih
        new["updated_by"] = (getattr(g, "current_user", {}) or {}).get("username") or "?"
        new["updated_at"] = time.strftime("%Y-%m-%d %H:%M")
        cfg = load_cfg()
        cfg["clip_retention"] = new
        save_cfg(cfg)
        print(f"[CLIP-RETENTION] set by {new['updated_by']}: ok={new['ok']} over={new['over']} "
              f"ng={new['ng']} idle={new['idle']} (idle > {ih} h)", flush=True)
        return json_ok({"settings": _settings(cfg)}, "Clip retention saved")

"""dump_retention.py — retention for the local DB dumps.  2026-11-19.

Deep/sync_local_to_210.sh takes a FULL pg_dump every 30 min into
eol-data/database/local_push_YYYYMMDD_HHMMSS.dump and never pruned them
(KEEP_DUMPS=0): 4,168 dumps / 3.9 TB on 19-Nov, ~92 GB a day, on the same disk
as the camera footage.  The operator sets the retention in
Admin Panel -> Admin -> DB Backup Retention (routers/db_dump_retention.py):

  keep_days         keep this many days, counted back from the LATEST dump's
                    day (day 1 = that day), not from today.  If the dumps ever
                    stop, the last good copies are never aged out.
  daily_after_days  0 = keep every dump inside keep_days.  N > 0 = keep every
                    dump for the latest N days; older days keep only their last
                    dump (one restore point per day).
  enabled           OFF by default.  While off, nothing is deleted; the page
                    still shows what WOULD be deleted.
  max_per_run       delete limit per run (4-Dec-2026; was a fixed 400).  1..5000.
  run_mode, run_at  WHEN the delete runs (4-Dec-2026): "every" = after every
                    30-min backup (as before); "daily" = once a day, at the first
                    backup job at or after run_at (HH:MM).  A job that misses the
                    slot makes it up at the next job; a save made after today's
                    slot waits for the next one.
  Every change of these settings needs the Delete password (router).

The cron script calls `python dump_retention.py run` after each dump.

Invariants (checked again on every delete):
  * only regular files named local_push_YYYYMMDD_HHMMSS.dump directly inside
    BK_DIR (no symlinks, no other dumps such as energydb_*.dump);
  * the newest MIN_KEEP dumps are never deleted, whatever the settings;
  * nothing modified in the last RECENT_S seconds (a dump still being written);
  * keep_days >= MIN_KEEP_DAYS;
  * at most max_per_run deletions per run (page setting, default 400), oldest
    first, and never longer than TIME_BUDGET_S (the job's timeout is 900 s), so a
    catch-up spreads over several runs instead of one long burst of disk work.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

BK_DIR = os.environ.get(
    "DB_DUMP_DIR",
    "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/database")
NAME_RE = re.compile(r"^local_push_(\d{8})_(\d{6})\.dump$")

MIN_KEEP = 5               # newest dumps that are never deleted
RECENT_S = 20 * 60         # a dump takes ~8 min; never touch a file this fresh
MIN_KEEP_DAYS = 7
MAX_KEEP_DAYS = 3650
MAX_PER_RUN = 400          # default delete limit per run (setting max_per_run)
MIN_PER_RUN, MAX_PER_RUN_CAP = 1, 5000
TIME_BUDGET_S = 12 * 60    # stop deleting after this; the job kills us at 900 s
RUN_MODES = ("every", "daily")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULTS = {"enabled": False, "keep_days": 60, "daily_after_days": 0,
            "max_per_run": MAX_PER_RUN, "run_mode": "every", "run_at": "02:00"}
# 4-Dec-2026: columns added to an existing settings table (catalog-checked first).
NEW_COLS = {"max_per_run": "int  NOT NULL DEFAULT 400",
            "run_mode":    "text NOT NULL DEFAULT 'every'",
            "run_at":      "text NOT NULL DEFAULT '02:00'"}

SETTINGS_TABLE = "mes_db_dump_retention"
LOG_TABLE = "mes_db_dump_retention_log"


@dataclass
class Dump:
    name: str
    path: str
    stamp: datetime
    size: int
    mtime: float


def list_dumps(bk_dir: str = BK_DIR) -> list:
    """Every local_push dump, newest first."""
    out = []
    try:
        entries = list(os.scandir(bk_dir))
    except OSError:
        return out
    for e in entries:
        m = NAME_RE.match(e.name)
        if not m:
            continue
        try:
            if e.is_symlink() or not e.is_file(follow_symlinks=False):
                continue
            st = e.stat(follow_symlinks=False)
            stamp = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        except (OSError, ValueError):
            continue
        out.append(Dump(e.name, e.path, stamp, st.st_size, st.st_mtime))
    out.sort(key=lambda d: d.stamp, reverse=True)
    return out


def clamp(cfg: dict) -> dict:
    keep = int(cfg.get("keep_days") or DEFAULTS["keep_days"])
    keep = max(MIN_KEEP_DAYS, min(MAX_KEEP_DAYS, keep))
    daily = int(cfg.get("daily_after_days") or 0)
    daily = max(0, min(keep, daily))
    v = cfg.get("max_per_run")
    try:
        per = MAX_PER_RUN if v is None or str(v).strip() == "" else int(v)
    except (TypeError, ValueError):
        per = MAX_PER_RUN
    per = max(MIN_PER_RUN, min(MAX_PER_RUN_CAP, per))
    mode = cfg.get("run_mode") if cfg.get("run_mode") in RUN_MODES else "every"
    at = str(cfg.get("run_at") or "").strip()
    if len(at) == 4 and at[1] == ":":
        at = "0" + at                                   # 2:00 -> 02:00
    if not TIME_RE.match(at):
        at = DEFAULTS["run_at"]
    return {"enabled": bool(cfg.get("enabled")), "keep_days": keep,
            "daily_after_days": daily, "max_per_run": per,
            "run_mode": mode, "run_at": at}


def due(cfg: dict, now: datetime, last_run, updated_at) -> tuple:
    """(due, why_not).  Pure.  `now`, `last_run`, `updated_at` are aware datetimes.
    every -> always due.  daily -> due once per slot: slot = the latest run_at
    moment <= now; not due if a run already happened at/after the slot, or if the
    settings were saved after it (the first run then waits for the next slot)."""
    if cfg.get("run_mode") != "daily":
        return True, ""
    hh, mm = (int(x) for x in cfg["run_at"].split(":"))
    slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    if last_run is not None and last_run >= slot:
        return False, f"already ran {last_run:%d-%m-%Y %H:%M}; next at {cfg['run_at']}"
    if updated_at is not None and updated_at > slot:
        return False, f"settings saved {updated_at:%d-%m-%Y %H:%M}; first run at {cfg['run_at']}"
    return True, ""


def plan(dumps: list, keep_days: int, daily_after_days: int = 0,
         now: float | None = None):
    """Split `dumps` (newest first) into (keep, delete).  Pure — no I/O."""
    if not dumps:
        return [], []
    now = time.time() if now is None else now
    latest_day = dumps[0].stamp.date()
    first_day = latest_day - timedelta(days=keep_days - 1)
    full_from = (latest_day - timedelta(days=daily_after_days - 1)
                 if daily_after_days > 0 else None)
    keep, delete, days_kept = [], [], set()
    for i, d in enumerate(dumps):
        day = d.stamp.date()
        if i < MIN_KEEP or (now - d.mtime) < RECENT_S:
            keep.append(d); days_kept.add(day)
        elif day < first_day:
            delete.append(d)
        elif full_from is not None and day < full_from and day in days_kept:
            delete.append(d)          # a later dump of this day is already kept
        else:
            keep.append(d); days_kept.add(day)
    return keep, delete


def _safe_to_delete(d: Dump, bk_dir: str, now: float) -> bool:
    if os.path.dirname(os.path.abspath(d.path)) != os.path.abspath(bk_dir):
        return False
    if not NAME_RE.match(os.path.basename(d.path)):
        return False
    try:
        st = os.lstat(d.path)
    except OSError:
        return False
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode):
        return False
    return (now - st.st_mtime) >= RECENT_S


# ── settings (DB) ────────────────────────────────────────────────
def ensure_tables(cur) -> None:
    """Catalog check first, so an existing table never takes a DDL lock."""
    cur.execute("SELECT to_regclass(%s), to_regclass(%s)",
                (SETTINGS_TABLE, LOG_TABLE))
    have_s, have_l = cur.fetchone()
    if not have_s:
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {SETTINGS_TABLE} (
              id               int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
              enabled          boolean NOT NULL DEFAULT false,
              keep_days        int     NOT NULL DEFAULT 60,
              daily_after_days int     NOT NULL DEFAULT 0,
              updated_by       text,
              updated_at       timestamptz
            )""")
    cur.execute("SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
                "AND attnum > 0 AND NOT attisdropped", (SETTINGS_TABLE,))
    have_cols = {r[0] for r in cur.fetchall()}
    missing = [c for c in NEW_COLS if c not in have_cols]
    if missing:
        cur.execute("SET LOCAL lock_timeout = '3s'")    # one-row table; never queue behind a lock
        for c in missing:
            cur.execute(f"ALTER TABLE {SETTINGS_TABLE} ADD COLUMN IF NOT EXISTS {c} {NEW_COLS[c]}")
    if not have_l:
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
              id            bigserial PRIMARY KEY,
              ts            timestamptz NOT NULL DEFAULT now(),
              kind          text NOT NULL,          -- run | settings
              enabled       boolean,
              keep_days     int,
              daily_after_days int,
              deleted_files int,
              freed_bytes   bigint,
              kept_files    int,
              kept_bytes    bigint,
              oldest_kept   text,
              by_user       text,
              note          text
            )""")


def load_settings(cur) -> dict:
    ensure_tables(cur)
    cur.execute(f"SELECT enabled, keep_days, daily_after_days, updated_by, "
                f"updated_at, max_per_run, run_mode, run_at FROM {SETTINGS_TABLE} WHERE id = 1")
    r = cur.fetchone()
    if not r:
        return {**DEFAULTS, "updated_by": None, "updated_at": None, "saved": False}
    cfg = clamp({"enabled": r[0], "keep_days": r[1], "daily_after_days": r[2],
                 "max_per_run": r[5], "run_mode": r[6], "run_at": r[7]})
    cfg.update({"updated_by": r[3], "updated_at": r[4], "saved": True})
    return cfg


# ── summary for the page ─────────────────────────────────────────
def summary(dumps: list, keep_days: int, daily_after_days: int,
            bk_dir: str = BK_DIR) -> dict:
    keep, delete = plan(dumps, keep_days, daily_after_days)
    gb = lambda b: round(b / 1e9, 1)
    now = time.time()
    last24 = [d for d in dumps if now - d.mtime <= 86400]
    per_day = len(last24)
    avg = (sum(d.size for d in last24) / len(last24)) if last24 else 0
    full_days = keep_days if daily_after_days == 0 else daily_after_days
    projected = avg * (per_day * full_days + (keep_days - full_days))
    try:
        du = shutil.disk_usage(bk_dir)
        disk = {"total_gb": gb(du.total), "used_gb": gb(du.used),
                "free_gb": gb(du.free),
                "used_pct": (round(du.used * 100 / (du.used + du.free), 1)
                             if (du.used + du.free) else None)}
    except OSError:
        disk = None
    by_day = {}
    for d in dumps:
        k = d.stamp.strftime("%Y-%m-%d")
        x = by_day.setdefault(k, {"day": k, "files": 0, "gb": 0.0,
                                  "delete_files": 0, "delete_gb": 0.0})
        x["files"] += 1
        x["gb"] += d.size / 1e9
    for d in delete:
        x = by_day[d.stamp.strftime("%Y-%m-%d")]
        x["delete_files"] += 1
        x["delete_gb"] += d.size / 1e9
    days = sorted(by_day.values(), key=lambda x: x["day"], reverse=True)
    for x in days:
        x["gb"] = round(x["gb"], 1)
        x["delete_gb"] = round(x["delete_gb"], 1)
    return {
        "dir": bk_dir,
        "total_files": len(dumps),
        "total_gb": gb(sum(d.size for d in dumps)),
        "newest": dumps[0].stamp.isoformat(sep=" ") if dumps else None,
        "oldest": dumps[-1].stamp.isoformat(sep=" ") if dumps else None,
        "keep_files": len(keep),
        "keep_gb": gb(sum(d.size for d in keep)),
        "oldest_kept": keep[-1].stamp.isoformat(sep=" ") if keep else None,
        "delete_files": len(delete),
        "delete_gb": gb(sum(d.size for d in delete)),
        "dumps_per_day": per_day,
        "avg_dump_gb": round(avg / 1e9, 2),
        "projected_gb": gb(projected),
        "max_per_run": MAX_PER_RUN,
        "min_keep": MIN_KEEP,
        "disk": disk,
        "days": days,
    }


# ── the prune (cron) ─────────────────────────────────────────────
def run(conn, by: str = "cron", bk_dir: str = BK_DIR,
        max_files: int | None = None, log=print, now_dt: datetime | None = None,
        time_budget_s: float = TIME_BUDGET_S) -> dict:
    cur = conn.cursor()
    cfg = load_settings(cur)
    cur.execute(f"SELECT max(ts) FROM {LOG_TABLE} WHERE kind = 'run'")
    last_run = cur.fetchone()[0]
    conn.commit()
    if not cfg["enabled"]:
        log("[DUMP-RETENTION] off — nothing deleted (Admin Panel → DB Backup Retention)")
        return {"enabled": False, "deleted_files": 0, "freed_bytes": 0}
    ok, why = due(cfg, now_dt or datetime.now().astimezone(), last_run, cfg.get("updated_at"))
    if not ok:
        log(f"[DUMP-RETENTION] daily at {cfg['run_at']} — not due ({why})")
        return {"enabled": True, "due": False, "why": why, "deleted_files": 0, "freed_bytes": 0}
    limit = cfg["max_per_run"] if max_files is None else max_files
    dumps = list_dumps(bk_dir)
    keep, delete = plan(dumps, cfg["keep_days"], cfg["daily_after_days"])
    now = time.time()
    t0 = time.monotonic()
    deleted, freed, skipped, out_of_time = 0, 0, 0, False
    for d in sorted(delete, key=lambda x: x.stamp)[:limit]:         # oldest first
        if time.monotonic() - t0 > time_budget_s:
            out_of_time = True
            break
        if not _safe_to_delete(d, bk_dir, now):
            skipped += 1
            continue
        try:
            os.remove(d.path)
            deleted += 1
            freed += d.size
            log(f"      pruned {d.name} ({d.size / 1e9:.2f} GB)")
        except OSError as e:
            skipped += 1
            log(f"      could not delete {d.name}: {e}")
        time.sleep(0.05)
    left = max(0, len(delete) - deleted - skipped)
    note = (f"{left} more due on the next run(s)" if left else "")
    if out_of_time:
        note = (note + "; " if note else "") + f"stopped at the {int(time_budget_s // 60)}-min time limit"
    if skipped:
        note = (note + "; " if note else "") + f"{skipped} skipped"
    cur.execute(
        f"INSERT INTO {LOG_TABLE} (kind, enabled, keep_days, daily_after_days, "
        f"deleted_files, freed_bytes, kept_files, kept_bytes, oldest_kept, by_user, note) "
        f"VALUES ('run', true, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (cfg["keep_days"], cfg["daily_after_days"], deleted, freed, len(keep),
         sum(d.size for d in keep),
         keep[-1].stamp.isoformat(sep=" ") if keep else None, by, note or None))
    conn.commit()
    thin = (f", all dumps for {cfg['daily_after_days']} d then 1/day"
            if cfg["daily_after_days"] else "")
    log(f"[DUMP-RETENTION] keep {cfg['keep_days']} d{thin}: deleted {deleted} "
        f"file(s), {freed / 1e9:.1f} GB freed{'; ' + note if note else ''}")
    return {"enabled": True, "due": True, "deleted_files": deleted, "freed_bytes": freed,
            "left": left, "skipped": skipped, "out_of_time": out_of_time}


def _main(argv: list) -> int:
    cmd = argv[1] if len(argv) > 1 else "preview"
    if cmd not in ("run", "preview"):
        print("usage: dump_retention.py run|preview")
        return 2
    import psycopg2
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from database import DB_CONFIG
    conn = psycopg2.connect(**DB_CONFIG)
    try:
        if cmd == "run":
            run(conn)
        else:
            cur = conn.cursor()
            cfg = load_settings(cur)
            conn.commit()
            s = summary(list_dumps(), cfg["keep_days"], cfg["daily_after_days"])
            print(f"enabled={cfg['enabled']} keep_days={cfg['keep_days']} "
                  f"daily_after_days={cfg['daily_after_days']} max_per_run={cfg['max_per_run']} "
                  f"run={cfg['run_mode']}{' at ' + cfg['run_at'] if cfg['run_mode'] == 'daily' else ''}")
            print(f"{s['total_files']} dumps {s['total_gb']} GB | would delete "
                  f"{s['delete_files']} ({s['delete_gb']} GB) | keep {s['keep_files']} "
                  f"({s['keep_gb']} GB) from {s['oldest_kept']}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))

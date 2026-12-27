"""routers/db_dump_retention.py — Admin → DB Backup Retention.  2026-11-19.

Settings + preview for the local DB dump retention (logic in dump_retention.py;
the prune itself runs from the 30-min backup cron, never from this API).

  GET /api/db-dump-retention                saved settings, preview, last runs
      ?keep_days=&daily_after_days=         preview other values without saving
  PUT /api/db-dump-retention                save {enabled, keep_days, daily_after_days,
                                            max_per_run, run_mode, run_at}

Admin / plant_head only.  Auto-delete is OFF until switched on here.

4-Dec-2026 (operator): the delete limit per run (was a fixed 400) and the time the
delete runs (after every backup / once a day at HH:MM) are settings too, and EVERY
save needs the Delete password (Settings -> Delete password), sent URI-encoded in
X-Delete-Password like a DELETE.  No Delete password set -> saving is refused.
5 wrong tries in 10 min from one address -> locked 10 min (same counter as deletes).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

import dump_retention as dr
from auth import require_admin
from database import get_conn
from routers import delete_guard as dg

router = APIRouter(prefix="/api/db-dump-retention", tags=["DB Backup Retention"])


class RetentionIn(BaseModel):
    enabled: bool = False
    keep_days: int = dr.DEFAULTS["keep_days"]
    daily_after_days: int = 0
    max_per_run: int = dr.MAX_PER_RUN
    run_mode: str = "every"
    run_at: str = dr.DEFAULTS["run_at"]


_PW_MSG = {"required": "Enter the Delete password to save these settings",
           "wrong": "Wrong Delete password - nothing was saved",
           "locked": "Too many wrong Delete passwords - try again in 10 minutes"}


def _require_delete_password(request: Request) -> None:
    """Every settings change needs the Delete password.  Fails closed: with no
    Delete password set, nothing can be saved until an admin sets one."""
    if not dg._current_hash():
        raise HTTPException(403, "Set the Delete password in Settings first - "
                                 "it is needed to change these settings")
    ip = request.client.host if request.client else "?"
    ok, why = dg.check(request.headers.get("x-delete-password"), ip)
    if not ok:
        raise HTTPException(429 if why == "locked" else 403, _PW_MSG.get(why, _PW_MSG["required"]))


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _payload(conn, keep_days=None, daily_after_days=None) -> dict:
    cur = conn.cursor()
    cfg = dr.load_settings(cur)
    want = dr.clamp({
        "enabled": cfg["enabled"],
        "keep_days": keep_days if keep_days is not None else cfg["keep_days"],
        "daily_after_days": (daily_after_days if daily_after_days is not None
                             else cfg["daily_after_days"]),
    })
    preview = dr.summary(dr.list_dumps(), want["keep_days"], want["daily_after_days"])
    cur.execute(f"""SELECT ts, kind, enabled, keep_days, daily_after_days,
                           deleted_files, freed_bytes, kept_files, oldest_kept,
                           by_user, note
                    FROM {dr.LOG_TABLE} ORDER BY ts DESC LIMIT 12""")
    cols = [c[0] for c in cur.description]
    log = [{k: _iso(v) for k, v in zip(cols, r)} for r in cur.fetchall()]
    return {
        "settings": {**{k: cfg[k] for k in ("enabled", "keep_days", "daily_after_days",
                                            "max_per_run", "run_mode", "run_at")},
                     "saved": cfg["saved"], "updated_by": cfg["updated_by"],
                     "updated_at": _iso(cfg["updated_at"])},
        "preview_for": want,
        "preview": preview,
        "log": log,
        "limits": {"min_keep_days": dr.MIN_KEEP_DAYS, "max_keep_days": dr.MAX_KEEP_DAYS,
                   "min_keep": dr.MIN_KEEP, "max_per_run": cfg["max_per_run"],
                   "min_per_run": dr.MIN_PER_RUN, "max_per_run_cap": dr.MAX_PER_RUN_CAP,
                   "time_budget_min": dr.TIME_BUDGET_S // 60},
        "password_set": bool(dg._current_hash()),
    }


@router.get("")
def get_retention(keep_days: Optional[int] = Query(None),
                  daily_after_days: Optional[int] = Query(None),
                  user: dict = Depends(require_admin)):
    with get_conn() as conn:
        return _payload(conn, keep_days, daily_after_days)


def _when_note(cfg: dict) -> str:
    return ("after every backup" if cfg["run_mode"] != "daily"
            else f"daily at {cfg['run_at']}")


@router.put("")
def put_retention(body: RetentionIn, request: Request, user: dict = Depends(require_admin)):
    _require_delete_password(request)
    cfg = dr.clamp(body.model_dump() if hasattr(body, "model_dump") else body.dict())
    who = str(user.get("username") or user.get("name") or "admin")
    with get_conn() as conn:
        cur = conn.cursor()
        dr.ensure_tables(cur)
        cur.execute(f"""
            INSERT INTO {dr.SETTINGS_TABLE}
                   (id, enabled, keep_days, daily_after_days, max_per_run, run_mode, run_at,
                    updated_by, updated_at)
            VALUES (1, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (id) DO UPDATE SET
                   enabled = EXCLUDED.enabled, keep_days = EXCLUDED.keep_days,
                   daily_after_days = EXCLUDED.daily_after_days,
                   max_per_run = EXCLUDED.max_per_run, run_mode = EXCLUDED.run_mode,
                   run_at = EXCLUDED.run_at,
                   updated_by = EXCLUDED.updated_by, updated_at = now()""",
                    (cfg["enabled"], cfg["keep_days"], cfg["daily_after_days"],
                     cfg["max_per_run"], cfg["run_mode"], cfg["run_at"], who))
        cur.execute(f"""INSERT INTO {dr.LOG_TABLE}
                          (kind, enabled, keep_days, daily_after_days, by_user, note)
                        VALUES ('settings', %s, %s, %s, %s, %s)""",
                    (cfg["enabled"], cfg["keep_days"], cfg["daily_after_days"], who,
                     f"auto-delete {'ON' if cfg['enabled'] else 'OFF'} · "
                     f"{cfg['max_per_run']} per run · {_when_note(cfg)}"))
        conn.commit()
        return _payload(conn)

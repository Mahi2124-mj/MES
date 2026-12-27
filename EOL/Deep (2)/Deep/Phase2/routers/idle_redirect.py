"""routers/idle_redirect.py — Admin → Admin → Idle Page Redirect.  2026-11-29.

A screen nobody has touched for N minutes goes back to a chosen page (e.g. a
panel left on the Hourly Sheet returns to its dashboard).  One rule for the
whole plant: every screen reads it here and the watcher in the app
(mes-frontend/src/components/IdleRedirect.jsx) does the rest in the browser.

  GET /api/idle-redirect     the rule (any login); admins also get the change log
  PUT /api/idle-redirect     save (admin / plant_head)

Tables, created by the first save (a GET never runs DDL):
  mes_idle_redirect       one row, id = 1, settings JSONB
  mes_idle_redirect_log   one row per save (who, when, what)
Until the first save the rule is OFF (DEFAULTS).
"""
from __future__ import annotations

import json
import re
import time
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/idle-redirect", tags=["Idle Page Redirect"])

TABLE = "mes_idle_redirect"
LOG_TABLE = "mes_idle_redirect_log"

DEFAULTS = {
    "enabled": False,
    "target": "/dashboard",     # page to open after the idle time
    "panel_home": True,         # LAN panel with a Panel Displays mapping → its own dashboard
    "idle_minutes": 10,
    "warn_seconds": 15,         # countdown notice before the page changes (0 = none)
    "apply_on": "lan",          # lan | web | both
    "skip_walls": True,         # never leave the TV wall dashboards
    "skip_typing": True,        # wait while a box with text in it has the cursor
    "skip_video": True,         # wait while a video is playing
    "exclude_paths": [],        # pages never redirected from (path prefixes)
    "exempt_users": [],         # logins never redirected
}

_PATH = re.compile(r"^/[A-Za-z0-9_\-./?=&%:#+~]*$")


def _path(v, default=None):
    s = str(v or "").strip()
    if not s or len(s) > 200 or s.startswith("//") or not _PATH.match(s):
        return default
    return s


def clamp(d: dict) -> dict:
    d = d or {}
    out = dict(DEFAULTS)
    out["enabled"] = bool(d.get("enabled", DEFAULTS["enabled"]))
    out["target"] = _path(d.get("target"), DEFAULTS["target"])
    out["panel_home"] = bool(d.get("panel_home", DEFAULTS["panel_home"]))
    try:
        out["idle_minutes"] = max(1, min(240, int(d.get("idle_minutes", DEFAULTS["idle_minutes"]))))
    except (TypeError, ValueError):
        pass
    try:
        out["warn_seconds"] = max(0, min(120, int(d.get("warn_seconds", DEFAULTS["warn_seconds"]))))
    except (TypeError, ValueError):
        pass
    a = str(d.get("apply_on") or "").lower()
    out["apply_on"] = a if a in ("lan", "web", "both") else DEFAULTS["apply_on"]
    for k in ("skip_walls", "skip_typing", "skip_video"):
        out[k] = bool(d.get(k, DEFAULTS[k]))
    seen, paths = set(), []
    for p in (d.get("exclude_paths") or [])[:60]:
        p = _path(p)
        if p and p.rstrip("/") not in seen:
            seen.add(p.rstrip("/"))
            paths.append(p.rstrip("/") or "/")
    out["exclude_paths"] = paths[:50]
    seen, users = set(), []
    for u in (d.get("exempt_users") or [])[:400]:
        u = str(u or "").strip()[:64]
        if u and u.lower() not in seen:
            seen.add(u.lower())
            users.append(u)
    out["exempt_users"] = users[:300]
    return out


class IdleIn(BaseModel):
    enabled: bool = False
    target: str = "/dashboard"
    panel_home: bool = True
    idle_minutes: int = 10
    warn_seconds: int = 15
    apply_on: str = "lan"
    skip_walls: bool = True
    skip_typing: bool = True
    skip_video: bool = True
    exclude_paths: List[str] = []
    exempt_users: List[str] = []


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


# Every screen polls this every few minutes; keep it off the DB most of the time.
_CACHE = {"at": 0.0, "val": None}
_CACHE_S = 15


def _exists(cur, name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) AS r", (f"public.{name}",))
    r = cur.fetchone()
    return bool(r and r["r"])


def _read(cur) -> dict:
    out = {"settings": dict(DEFAULTS), "saved": False, "updated_by": None, "updated_at": None}
    if not _exists(cur, TABLE):
        return out
    cur.execute(f"SELECT settings, updated_by, updated_at FROM {TABLE} WHERE id = 1")
    r = cur.fetchone()
    if r:
        s = r["settings"]
        if isinstance(s, str):
            s = json.loads(s)
        out = {"settings": clamp(s), "saved": True,
               "updated_by": r["updated_by"], "updated_at": _iso(r["updated_at"])}
    return out


def _log(cur, limit: int = 15) -> list:
    if not _exists(cur, LOG_TABLE):
        return []
    cur.execute(f"""SELECT ts, by_user, note FROM {LOG_TABLE}
                     ORDER BY ts DESC, id DESC LIMIT %s""", (limit,))
    return [{"ts": _iso(r["ts"]), "by_user": r["by_user"], "note": r["note"]} for r in cur.fetchall()]


def _is_admin(user: dict) -> bool:
    return (user or {}).get("role") in ("admin", "plant_head")


@router.get("")
def get_idle(log: int = 0, user: dict = Depends(get_current_user)):
    now = time.monotonic()
    want_log = bool(log) and _is_admin(user)
    if not want_log and _CACHE["val"] is not None and now - _CACHE["at"] < _CACHE_S:
        return _CACHE["val"]
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            out = _read(cur)
            if want_log:
                out = {**out, "log": _log(cur)}
            conn.commit()
    except Exception as e:                       # a hiccup here only means "no redirect"
        print(f"[IDLE] read failed: {str(e)[:160]}", flush=True)
        return {"settings": dict(DEFAULTS), "saved": False, "updated_by": None,
                "updated_at": None, "error": "read failed"}
    base = {k: out[k] for k in ("settings", "saved", "updated_by", "updated_at")}
    _CACHE.update(at=now, val=base)
    return out


def _ensure(cur):
    """Create the two tables if missing.  Checks first, so a normal save takes no DDL lock."""
    cur.execute("SET LOCAL lock_timeout = '3s'")
    if _exists(cur, TABLE) and _exists(cur, LOG_TABLE):
        return
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                      id         SMALLINT PRIMARY KEY,
                      settings   JSONB NOT NULL,
                      updated_by TEXT,
                      updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
                      id       BIGSERIAL PRIMARY KEY,
                      ts       TIMESTAMPTZ NOT NULL DEFAULT now(),
                      by_user  TEXT,
                      settings JSONB NOT NULL,
                      note     TEXT)""")


def _note(s: dict) -> str:
    if not s["enabled"]:
        return "Turned OFF"
    where = {"lan": "LAN panels", "web": "website", "both": "LAN panels + website"}[s["apply_on"]]
    bits = [f"ON · {s['idle_minutes']} min → {s['target']}"]
    if s["panel_home"] and s["apply_on"] != "web":
        bits.append("panels → own dashboard")
    bits.append(where)
    bits.append(f"notice {s['warn_seconds']} s" if s["warn_seconds"] else "no notice")
    if s["exclude_paths"]:
        bits.append(f"{len(s['exclude_paths'])} page(s) excluded")
    if s["exempt_users"]:
        bits.append(f"{len(s['exempt_users'])} login(s) exempt")
    return " · ".join(bits)


def _save(cur, s: dict, who: str) -> None:
    _ensure(cur)
    cur.execute(f"""INSERT INTO {TABLE} (id, settings, updated_by, updated_at)
                    VALUES (1, %s::jsonb, %s, now())
                    ON CONFLICT (id) DO UPDATE SET settings = EXCLUDED.settings,
                           updated_by = EXCLUDED.updated_by, updated_at = now()""",
                (json.dumps(s), who))
    cur.execute(f"INSERT INTO {LOG_TABLE} (by_user, settings, note) VALUES (%s, %s::jsonb, %s)",
                (who, json.dumps(s), _note(s)))


@router.put("")
def put_idle(body: IdleIn, user: dict = Depends(require_admin)):
    s = clamp(body.model_dump() if hasattr(body, "model_dump") else body.dict())
    who = str(user.get("username") or "admin")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _save(cur, s, who)
        conn.commit()
        out = {**_read(cur), "log": _log(cur)}
        conn.commit()
    _CACHE.update(at=0.0, val=None)
    return out

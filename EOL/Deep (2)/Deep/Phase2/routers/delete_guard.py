"""
routers/delete_guard.py - one DELETE PASSWORD for every delete in the MES.
2026-11-20.

Operator (20-Nov): "koi bhi file ya sheet delete karne par password mangna
chahiye and password setting option setting page me de dena".

* An admin sets the password on the Settings page (their own login password
  confirms it).  Stored as a bcrypt hash in mes_delete_guard (one row).
* DeleteGuard (ASGI middleware, main.py): while a password is set, every
  DELETE /api/... request must carry it in the X-Delete-Password header
  (URI-encoded), for every login, admin too.  No / wrong password -> 403 with
  {"delete_password": "required" | "wrong"}; nothing is deleted.  5 wrong in
  10 minutes from one address -> 429 for 10 minutes.
  The page asks for it (src/utils/deleteGuard.js) and repeats the request.
* Not guarded (not a file or sheet): removing an operator from the Shift
  Allocation pool (/api/manpower/punches) and the CMS loopback sync.
* No password set -> deletes work exactly as before.

Also here: mes_deleted_items, the backup of everything the Historical Data
"Delete" buttons remove (restorable), and its "do not save again" mark.

GET  /api/delete-guard/status               {enabled, set_by, set_at}
PUT  /api/delete-guard/password  (admin)    {login_password, new_password}
POST /api/delete-guard/off       (admin)    {login_password}
"""
from __future__ import annotations

import json
import re
import threading
import time as _time
from typing import Optional
from urllib.parse import unquote

import anyio
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user, require_admin, verify_password, hash_password
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/delete-guard", tags=["delete-guard"])

EXEMPT = re.compile(r"^/api/(manpower/punches|cms-sync/)")
MIN_LEN = 4
CACHE_S = 10.0
LOCK_N, LOCK_S = 5, 600

_ready = False
_cache = {"at": 0.0, "hash": None}
_clock = threading.Lock()
_fails: dict = {}                      # ip -> [timestamps of wrong tries]


# ── schema ───────────────────────────────────────────────────────────────
def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    cur.execute("""SELECT count(*) AS n FROM pg_class
                    WHERE relname IN ('mes_delete_guard', 'mes_deleted_items') AND relkind = 'r'""")
    if int((cur.fetchone() or {}).get("n") or 0) < 2:
        with get_conn() as c2:                      # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_delete_guard (
                    id       INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
                    pw_hash  TEXT,
                    set_by   TEXT,
                    set_at   TIMESTAMPTZ)""")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_deleted_items (
                    id           SERIAL PRIMARY KEY,
                    kind         TEXT        NOT NULL,
                    ref          JSONB       NOT NULL,
                    data         JSONB       NOT NULL,
                    deleted_by   TEXT,
                    deleted_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                    skip_autosave BOOLEAN    NOT NULL DEFAULT TRUE)""")
            k.execute("CREATE INDEX IF NOT EXISTS ix_deleted_items_kind_ref ON mes_deleted_items (kind, ref)")
            c2.commit()
    _ready = True


# ── the password ─────────────────────────────────────────────────────────
def _current_hash() -> Optional[str]:
    now = _time.time()
    with _clock:
        if now - _cache["at"] < CACHE_S:
            return _cache["hash"]
    h = None
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT to_regclass('mes_delete_guard') IS NOT NULL AS ok")
            if (cur.fetchone() or {}).get("ok"):
                cur.execute("SELECT pw_hash FROM mes_delete_guard WHERE id = 1")
                h = (cur.fetchone() or {}).get("pw_hash") or None
            conn.rollback()
    except Exception as e:
        print(f"[DEL-GUARD] could not read the password: {str(e)[:120]}", flush=True)
        with _clock:
            return _cache["hash"]                   # keep the last known state
    with _clock:
        _cache.update(at=now, hash=h)
    return h


def _drop_cache() -> None:
    with _clock:
        _cache["at"] = 0.0


def check(header_value: Optional[str], ip: str) -> tuple:
    """(ok, reason).  reason: '' | 'required' | 'wrong' | 'locked'."""
    h = _current_hash()
    if not h:
        return True, ""
    now = _time.time()
    with _clock:
        tries = [t for t in _fails.get(ip, []) if now - t < LOCK_S]
        _fails[ip] = tries
        if len(tries) >= LOCK_N:
            return False, "locked"
    if not header_value:
        return False, "required"
    if verify_password(unquote(header_value), h):
        with _clock:
            _fails.pop(ip, None)
        return True, ""
    with _clock:
        _fails.setdefault(ip, []).append(now)
    return False, "wrong"


_MSG = {"required": "Enter the delete password",
        "wrong": "Wrong delete password",
        "locked": "Too many wrong delete passwords - try again in 10 minutes"}


class DeleteGuard:
    """ASGI middleware: DELETE /api/... needs the delete password while one is set."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "DELETE":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if not path.startswith("/api/") or EXEMPT.match(path):
            await self.app(scope, receive, send)
            return
        hv = None
        for k, v in scope.get("headers") or []:
            if k == b"x-delete-password":
                hv = v.decode("latin-1")
                break
        ip = (scope.get("client") or ("?",))[0]
        for k, v in scope.get("headers") or []:
            if k == b"x-forwarded-for":
                ip = v.decode("latin-1").split(",")[0].strip() or ip
                break
        ok, why = await anyio.to_thread.run_sync(check, hv, ip)
        if ok:
            await self.app(scope, receive, send)
            return
        if why in ("wrong", "locked"):
            print(f"[DEL-GUARD] {ip} DELETE {path}: {why}", flush=True)
        body = json.dumps({"detail": _MSG[why], "delete_password": why}).encode()
        await send({"type": "http.response.start", "status": 429 if why == "locked" else 403,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


# ── backup of what the Historical Data "Delete" removes ──────────────────
def trash(cur, kind: str, ref: dict, data, who: str, skip_autosave: bool = True) -> int:
    """Keep a removed record (restorable).  `cur` is a dict cursor in the caller's
    transaction, so the backup and the delete commit together."""
    _ensure(cur)
    cur.execute("""INSERT INTO mes_deleted_items (kind, ref, data, deleted_by, skip_autosave)
                   VALUES (%s, %s::jsonb, %s::jsonb, %s, %s) RETURNING id""",
                (kind, json.dumps(ref, sort_keys=True), json.dumps(data, default=str), who, skip_autosave))
    return int(cur.fetchone()["id"])


def skipped(cur, kind: str) -> set:
    """Refs (as sorted JSON text) the automatic savers must not save again."""
    _ensure(cur)
    cur.execute("""SELECT DISTINCT ref::text AS r FROM mes_deleted_items
                    WHERE kind = %s AND skip_autosave""", (kind,))
    return {json.dumps(json.loads(r["r"]), sort_keys=True) for r in cur.fetchall()}


def ref_key(ref: dict) -> str:
    return json.dumps(ref, sort_keys=True)


def allow_autosave(cur, kind: str, ref: dict) -> None:
    """A real save on the sheet brings its saved copy back: stop skipping it."""
    _ensure(cur)
    cur.execute("""UPDATE mes_deleted_items SET skip_autosave = FALSE
                    WHERE kind = %s AND ref = %s::jsonb AND skip_autosave""", (kind, ref_key(ref)))


# ── API ──────────────────────────────────────────────────────────────────
class PwBody(BaseModel):
    login_password: str
    new_password: Optional[str] = None


@router.get("/status")
def status(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SELECT pw_hash IS NOT NULL AS on_, set_by, set_at FROM mes_delete_guard WHERE id = 1")
        r = cur.fetchone() or {}
    return {"enabled": bool(r.get("on_")), "set_by": r.get("set_by"),
            "set_at": r["set_at"].isoformat(timespec="seconds") if r.get("set_at") else None}


def _confirm_login(user, pw: str) -> None:
    if not verify_password(pw or "", user.get("password_hash") or ""):
        raise HTTPException(400, "Your login password is incorrect")


def _audit(cur, user, action: str) -> None:
    try:
        cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details, user_id, username)
                       VALUES (%s, 'setting', 0, 'delete password', %s, %s)""",
                    (action, user.get("id"), user.get("username")))
    except Exception as e:
        print(f"[DEL-GUARD] audit write failed: {str(e)[:100]}", flush=True)


@router.put("/password")
def set_password(body: PwBody, user=Depends(require_admin)):
    _confirm_login(user, body.login_password)
    pw = (body.new_password or "").strip()
    if len(pw) < MIN_LEN:
        raise HTTPException(400, f"The delete password needs at least {MIN_LEN} characters")
    h = hash_password(pw)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""INSERT INTO mes_delete_guard (id, pw_hash, set_by, set_at) VALUES (1, %s, %s, now())
                       ON CONFLICT (id) DO UPDATE SET pw_hash = EXCLUDED.pw_hash,
                                                      set_by = EXCLUDED.set_by, set_at = now()""",
                    (h, user.get("username")))
        _audit(cur, user, "DELETE_PASSWORD_SET")
        conn.commit()
    _drop_cache()
    print(f"[DEL-GUARD] delete password set by {user.get('username')}", flush=True)
    return {"ok": True, "enabled": True}


@router.post("/off")
def turn_off(body: PwBody, user=Depends(require_admin)):
    _confirm_login(user, body.login_password)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""INSERT INTO mes_delete_guard (id, pw_hash, set_by, set_at) VALUES (1, NULL, %s, now())
                       ON CONFLICT (id) DO UPDATE SET pw_hash = NULL, set_by = EXCLUDED.set_by, set_at = now()""",
                    (user.get("username"),))
        _audit(cur, user, "DELETE_PASSWORD_OFF")
        conn.commit()
    _drop_cache()
    print(f"[DEL-GUARD] delete password turned off by {user.get('username')}", flush=True)
    return {"ok": True, "enabled": False}

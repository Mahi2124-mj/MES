"""
routers/page_lock.py - a password to open a page (first: Admin -> Standard Data).
2026-11-26.

Operator (26-Nov): "Standard data tab me enter hone ke liye password laga de
aur setting me uska password option rakh dena".

* An admin sets the password on the Settings page (their own login password
  confirms it).  Stored as a bcrypt hash in mes_page_lock (one row per page).
* Opening the page asks for it, every time, for every login (admin too).
  The right password returns an unlock token (signed, 12 h, this user only,
  void as soon as the password is changed or turned off).
* The page's own saves / deletes need that token (X-Page-Unlock header):
  require_unlock("standard-data") on the write endpoints of
  routers/standard_data.py.  Reads stay open: the Control Board sheets use them.
* 5 wrong passwords in 10 minutes from one address -> 429 for 10 minutes.
* No password set -> the page opens as before.

GET  /api/page-lock/{key}/status              {enabled, set_by, set_at}
POST /api/page-lock/{key}/unlock              {password} -> {ok, enabled, token}
PUT  /api/page-lock/{key}/password  (admin)   {login_password, new_password}
POST /api/page-lock/{key}/off       (admin)   {login_password}
"""
from __future__ import annotations

import threading
import time as _time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from jose import JWTError, jwt
from pydantic import BaseModel

from auth import (ALGORITHM, SECRET_KEY, get_current_user, hash_password,
                  require_admin, verify_password)
from database import dict_cursor, get_conn

router = APIRouter(prefix="/api/page-lock", tags=["page-lock"])

PAGES = {"standard-data": "Standard Data",
         "hrms-attendance": "HRMS Attendance"}       # 2026-12-03: every read of the page needs the unlock token
MIN_LEN = 4
MIN_LEN_BY = {"hrms-attendance": 3}                   # 2026-12-03 operator: a 3-digit password for HRMS Attendance
CACHE_S = 10.0
LOCK_N, LOCK_S = 5, 600
TOKEN_S = 12 * 3600
HEADER = "x-page-unlock"

_ready = False
_cache: dict = {}                      # key -> {"at", "hash", "v"}
_clock = threading.Lock()
_fails: dict = {}                      # (ip, key) -> [timestamps of wrong tries]


def _page(key: str) -> str:
    if key not in PAGES:
        raise HTTPException(404, "Unknown page")
    return key


# ── schema ───────────────────────────────────────────────────────────────
def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    cur.execute("SELECT to_regclass('mes_page_lock') IS NOT NULL AS ok")
    if not (cur.fetchone() or {}).get("ok"):
        with get_conn() as c2:                      # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_page_lock (
                    key      TEXT PRIMARY KEY,
                    pw_hash  TEXT,
                    set_by   TEXT,
                    set_at   TIMESTAMPTZ)""")
            c2.commit()
    _ready = True


# ── the password ─────────────────────────────────────────────────────────
def _state(key: str) -> dict:
    """{'hash': bcrypt hash or None, 'v': version (set_at, epoch ms)}; cached 10 s."""
    now = _time.time()
    with _clock:
        c = _cache.get(key)
        if c and now - c["at"] < CACHE_S:
            return c
    h, v = None, 0
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT to_regclass('mes_page_lock') IS NOT NULL AS ok")
            if (cur.fetchone() or {}).get("ok"):
                cur.execute("SELECT pw_hash, set_at FROM mes_page_lock WHERE key = %s", (key,))
                r = cur.fetchone() or {}
                h = r.get("pw_hash") or None
                v = int(r["set_at"].timestamp() * 1000) if r.get("set_at") else 0
            conn.rollback()
    except Exception as e:
        print(f"[PAGE-LOCK] could not read the {key} password: {str(e)[:120]}", flush=True)
        with _clock:
            if key in _cache:
                return _cache[key]                  # keep the last known state
        raise HTTPException(503, "Could not check the page password - try again")
    c = {"at": now, "hash": h, "v": v}
    with _clock:
        _cache[key] = c
    return c


def _drop_cache(key: str) -> None:
    with _clock:
        _cache.pop(key, None)


def _ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip() or "?"
    return request.client.host if request.client else "?"


def _make_token(key: str, user: dict, v: int) -> str:
    return jwt.encode({"typ": "page-unlock", "pl": key, "uid": str(user.get("id")), "v": v,
                       "exp": int(_time.time()) + TOKEN_S}, SECRET_KEY, algorithm=ALGORITHM)


def _token_ok(tok: Optional[str], key: str, user: dict, v: int) -> bool:
    if not tok:
        return False
    try:
        p = jwt.decode(tok, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return False
    return (p.get("typ") == "page-unlock" and p.get("pl") == key
            and p.get("uid") == str(user.get("id")) and p.get("v") == v)


def require_unlock(key: str):
    """Dependency for a locked page's write endpoints: while its password is set,
    the request must carry the unlock token from POST /api/page-lock/{key}/unlock."""
    _page(key)
    label = PAGES[key]

    def _dep(request: Request, user=Depends(get_current_user)):
        st = _state(key)
        if st["hash"] and not _token_ok(request.headers.get(HEADER), key, user, st["v"]):
            raise HTTPException(403, f"{label} is locked - open it again and enter its password")
        return True
    return _dep


# ── API ──────────────────────────────────────────────────────────────────
class UnlockBody(BaseModel):
    password: str


class PwBody(BaseModel):
    login_password: str
    new_password: Optional[str] = None


@router.get("/{key}/status")
def status(key: str, user=Depends(get_current_user)):
    _page(key)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SELECT pw_hash IS NOT NULL AS on_, set_by, set_at FROM mes_page_lock WHERE key = %s", (key,))
        r = cur.fetchone() or {}
        conn.rollback()
    return {"key": key, "page": PAGES[key], "enabled": bool(r.get("on_")), "set_by": r.get("set_by"),
            "set_at": r["set_at"].isoformat(timespec="seconds") if r.get("set_at") else None}


@router.post("/{key}/unlock")
def unlock(key: str, body: UnlockBody, request: Request, user=Depends(get_current_user)):
    _page(key)
    st = _state(key)
    if not st["hash"]:
        return {"ok": True, "enabled": False, "token": None}
    ip, now = _ip(request), _time.time()
    fk = (ip, key)
    with _clock:
        tries = [t for t in _fails.get(fk, []) if now - t < LOCK_S]
        _fails[fk] = tries
        if len(tries) >= LOCK_N:
            raise HTTPException(429, "Too many wrong passwords - try again in 10 minutes")
    if not verify_password(body.password or "", st["hash"]):
        with _clock:
            _fails.setdefault(fk, []).append(now)
        print(f"[PAGE-LOCK] {ip} {user.get('username')} {key}: wrong password", flush=True)
        raise HTTPException(403, "Wrong password")
    with _clock:
        _fails.pop(fk, None)
    return {"ok": True, "enabled": True, "token": _make_token(key, user, st["v"])}


def _confirm_login(user, pw: str) -> None:
    if not verify_password(pw or "", user.get("password_hash") or ""):
        raise HTTPException(400, "Your login password is incorrect")


def _audit(cur, user, action: str, key: str) -> None:
    try:
        cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details, user_id, username)
                       VALUES (%s, 'setting', 0, %s, %s, %s)""",
                    (action, f"{PAGES[key]} page password", user.get("id"), user.get("username")))
    except Exception as e:
        print(f"[PAGE-LOCK] audit write failed: {str(e)[:100]}", flush=True)


def _write(key: str, h: Optional[str], user, action: str) -> None:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""INSERT INTO mes_page_lock (key, pw_hash, set_by, set_at) VALUES (%s, %s, %s, clock_timestamp())
                       ON CONFLICT (key) DO UPDATE SET pw_hash = EXCLUDED.pw_hash,
                                                       set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at""",
                    (key, h, user.get("username")))
        _audit(cur, user, action, key)
        conn.commit()
    _drop_cache(key)
    print(f"[PAGE-LOCK] {key}: {action} by {user.get('username')}", flush=True)


@router.put("/{key}/password")
def set_password(key: str, body: PwBody, user=Depends(require_admin)):
    _page(key)
    _confirm_login(user, body.login_password)
    pw = (body.new_password or "").strip()
    mn = MIN_LEN_BY.get(key, MIN_LEN)
    if len(pw) < mn:
        raise HTTPException(400, f"The password needs at least {mn} characters")
    _write(key, hash_password(pw), user, "PAGE_PASSWORD_SET")
    return {"ok": True, "enabled": True}


@router.post("/{key}/off")
def turn_off(key: str, body: PwBody, user=Depends(require_admin)):
    _page(key)
    _confirm_login(user, body.login_password)
    _write(key, None, user, "PAGE_PASSWORD_OFF")
    return {"ok": True, "enabled": False}

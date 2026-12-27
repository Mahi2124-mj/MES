"""routers/hrms_attendance.py — HRMS Attendance: In / Out and status from the Savvy HRMS
attendance API next to the MES Manpower Data list.  2026-12-03.

Operator, 3-Dec: show the HRMS attendance in the MES, and also list the people
whose data the API does not send.

This router never calls HRMS.  hrms_sync.py (user timer mes-hrms-sync, every
30 min, or "Fetch now" here) copies the API into:
  mes_hrms_attendance  one row per paycode per day
  mes_hrms_emp_info    HRMS master details of people the API does not send (portal, 03-12-2026)
  mes_hrms_sync_log    one row per sync run
The API login sits in .secrets/hrms_api.json (mode 600) and never goes to a browser.

Access: page key "hrms-attendance".  admin / plant_head: everything; other logins need
a grant in Admin → Users → Access (Read = view, Full = view + Fetch now).
API settings: admin / plant_head only.
Page password (operator, 3-Dec): routers/page_lock.py key "hrms-attendance", set in
Settings → HRMS Attendance Password.  While it is set, every call here needs the unlock
token (X-Page-Unlock), for every login.  While it is not set, only admins get in.

GET  /api/hrms-attendance?date=YYYY-MM-DD   attendance rows, people not sent, summary
GET  /api/hrms-attendance/settings          URL, user, mode, password saved?, last syncs (admin)
PUT  /api/hrms-attendance/settings          save URL / user / password / mode (admin)
POST /api/hrms-attendance/sync              start hrms_sync.py now, outside the API (Full)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from routers.page_lock import require_unlock, _state as _lock_state

router = APIRouter(prefix="/api/hrms-attendance", tags=["hrms-attendance"])

PAGE_KEY = "hrms-attendance"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRETS = os.path.join(HERE, ".secrets", "hrms_api.json")
SYNC_SCRIPT = os.path.join(HERE, "hrms_sync.py")
SYNC_LOG = os.path.join(HERE, "logs", "hrms_sync.log")
DEFAULT_URL = ("https://toyotaboshoku.savvyhrms.com/SavvyattendanceAPi/"
               "RestServiceImpel.svc/GetAttendance")

# status code -> (label, group).  Groups drive the summary cards.
STATUS = {
    "P": ("Present", "present"), "OD": ("On duty", "present"), "WFH": ("Work from home", "present"),
    "HP": ("Half day present", "half"), "HA": ("Half day absent", "half"), "HD": ("Half day", "half"),
    "A": ("Absent", "absent"), "AB": ("Absent", "absent"), "LWP": ("Leave without pay", "absent"),
    "WO": ("Weekly off", "off"), "HO": ("Holiday", "off"), "H": ("Holiday", "off"), "CO": ("Comp. off", "off"),
    "BC": ("Block closure", "off"), "WOP": ("Weekly off (worked)", "present"), "HOP": ("Holiday (worked)", "present"),
    "SL": ("Sick leave", "leave"), "CL": ("Casual leave", "leave"), "EL": ("Earned leave", "leave"),
    "PL": ("Privilege leave", "leave"), "ML": ("Maternity leave", "leave"), "LV": ("Leave", "leave"),
}


def _norm(s) -> str:
    return str(s or "").strip().upper().lstrip("0")


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _level(user) -> str:
    """'full', 'read' or '' for this login."""
    if (user or {}).get("role") in ("admin", "plant_head"):
        return "full"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT perm_level FROM mes_user_page_permissions WHERE user_id = %s AND page_key = %s",
                    ((user or {}).get("id"), PAGE_KEY))
        r = cur.fetchone()
    lv = (r or {}).get("perm_level") or ""
    return lv if lv in ("read", "full") else ""


def _need(user, want: str = "read") -> str:
    lv = _level(user)
    if not lv or (want == "full" and lv != "full"):
        raise HTTPException(403, "HRMS Attendance: " + ("no access" if not lv else "view only for this login"))
    return lv


def _is_admin(user) -> bool:
    return (user or {}).get("role") in ("admin", "plant_head")


_unlock_dep = require_unlock(PAGE_KEY)


def page_user(request: Request, user: dict = Depends(get_current_user)) -> dict:
    """The login, after the page password check (see the module note)."""
    _unlock_dep(request, user)                       # 403 "... is locked" without a valid unlock token
    if not _lock_state(PAGE_KEY)["hash"] and not _is_admin(user):
        raise HTTPException(403, "HRMS Attendance has no page password yet - an admin sets it in Settings")
    return user


def _ready(cur) -> bool:
    cur.execute("SELECT to_regclass('mes_hrms_attendance') IS NOT NULL AND to_regclass('mes_hrms_emp_info') IS NOT NULL"
                " AND to_regclass('mes_hrms_sync_log') IS NOT NULL AS ok")
    return bool((cur.fetchone() or {}).get("ok"))


def _hhmm_min(s) -> int:
    try:
        h, m = str(s or "").strip().split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, TypeError):
        return 0


def _status(code: str, in_time: Optional[str], day: date, today: date):
    c = (code or "").strip().upper()
    if c:
        label, grp = STATUS.get(c, (c, "leave" if c.endswith("L") else "other"))
        return c, label, grp
    if in_time:
        return "", "Punched in (not processed)", "present"
    return "", ("No punch yet" if day >= today else "Not processed"), "none"


def _settings_public() -> dict:
    try:
        with open(SECRETS) as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    return {"configured": bool(s.get("user") and s.get("password")), "url": s.get("url") or DEFAULT_URL,
            "user": s.get("user") or "", "password_saved": bool(s.get("password")), "mode": s.get("mode") or "test",
            "updated_by": s.get("updated_by"), "updated_at": s.get("updated_at")}


def _last_syncs(cur, n: int = 8) -> list:
    cur.execute("""SELECT id, started_at, finished_at, from_date, to_date, by_user, ok, http, seconds,
                          rows_got, rows_new, rows_changed, people, note
                     FROM mes_hrms_sync_log ORDER BY id DESC LIMIT %s""", (n,))
    return [{k: (_iso(v) if k in ("started_at", "finished_at", "from_date", "to_date") else
                 (float(v) if k == "seconds" and v is not None else v)) for k, v in r.items()} for r in cur.fetchall()]


@router.get("")
def get_attendance(day: Optional[str] = Query(None, alias="date"), user: dict = Depends(page_user)):
    lv = _need(user)
    today = date.today()
    try:
        d = date.fromisoformat(day) if day else today
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    s = _settings_public()
    out = {"date": d.isoformat(), "level": lv, "is_admin": _is_admin(user),
           "password_set": bool(_lock_state(PAGE_KEY)["hash"]),
           "source": {"configured": s["configured"], "mode": s["mode"]},
           "ready": False, "rows": [], "missing": [], "days": [], "last_sync": None, "last_ok": None}
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '15s'")
        if not _ready(cur):
            return out
        out["ready"] = True
        cur.execute("""SELECT att_date, count(*) AS n FROM mes_hrms_attendance
                        WHERE att_date >= %s GROUP BY att_date ORDER BY att_date DESC""", (today - timedelta(days=62),))
        out["days"] = [{"date": _iso(r["att_date"]), "n": r["n"]} for r in cur.fetchall()]
        syncs = _last_syncs(cur, 20)
        out["last_sync"] = syncs[0] if syncs else None
        out["last_ok"] = next((x for x in syncs if x.get("ok")), None)

        cur.execute("""SELECT paycode, card_no, name, dept, designation, shift_start, in_time, out_time, hrs_work,
                              late_arrival, early_arrival, ot, status, manual, changed_at
                         FROM mes_hrms_attendance WHERE att_date = %s""", (d,))
        api_rows = cur.fetchall()
        cur.execute("""SELECT code, name, emp_type, status, department, designation, grade, zone
                         FROM mes_manpower_data""")
        mes = cur.fetchall()
        mes_by = {}
        for m in mes:
            mes_by.setdefault(_norm(m["code"]), m)
        sent = set()
        rows = []
        for r in api_rows:
            p, c = _norm(r["paycode"]), _norm(r["card_no"])
            sent.add(p)
            if c:
                sent.add(c)
            m = mes_by.get(p) or mes_by.get(c)
            code, label, grp = _status(r["status"], r["in_time"], d, today)
            late = _hhmm_min(r["late_arrival"])
            ss = r["shift_start"]
            rows.append({
                "paycode": r["paycode"], "name": (r["name"] or "").strip(), "dept": r["dept"] or "",
                "designation": r["designation"] or "", "shift": ss.strftime("%H:%M") if ss else "",
                "in": r["in_time"] or "", "out": r["out_time"] or "", "hours": r["hrs_work"] or "",
                "late": r["late_arrival"] if late else "", "late_min": late, "ot": r["ot"] or "",
                "status": code, "status_label": label, "group": grp, "manual": (r["manual"] or "") == "Y",
                "in_mes": bool(m), "mes_type": (m or {}).get("emp_type") or "", "mes_status": (m or {}).get("status") or "",
                "zone": (m or {}).get("zone") or "",
            })
        missing = []
        if api_rows:                       # a day with no API rows at all has no "not sent" list
            cur.execute("""SELECT code, in_hrms, hrms_name, grade, designation, department, emp_type, status, source
                             FROM mes_hrms_emp_info""")
            info = {_norm(x["code"]): x for x in cur.fetchall()}
            for m in mes:
                if (m["status"] or "") == "LEFT":
                    continue
                k = _norm(m["code"])
                if not k or k in sent:
                    continue
                i = info.get(k)
                missing.append({
                    "code": m["code"], "name": (m["name"] or "").strip(), "mes_type": m["emp_type"] or "",
                    "department": m["department"] or "", "designation": m["designation"] or "", "zone": m["zone"] or "",
                    "in_hrms": None if i is None else bool(i["in_hrms"]),
                    "hrms_grade": (i or {}).get("grade") or "", "hrms_designation": (i or {}).get("designation") or "",
                    "hrms_department": (i or {}).get("department") or "", "hrms_type": (i or {}).get("emp_type") or "",
                    "hrms_status": (i or {}).get("status") or "",
                })
        conn.commit()
    out["rows"] = rows
    out["missing"] = missing
    return out


class SettingsIn(BaseModel):
    url: Optional[str] = None
    user: Optional[str] = None
    password: Optional[str] = None       # blank = keep the saved one
    mode: Optional[str] = None           # test | live


@router.get("/settings")
def get_settings(user: dict = Depends(page_user)):
    if not _is_admin(user):
        raise HTTPException(403, "Admin only")
    out = {"settings": _settings_public(), "syncs": []}
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if _ready(cur):
            out["syncs"] = _last_syncs(cur, 15)
        conn.commit()
    return out


@router.put("/settings")
def put_settings(body: SettingsIn, user: dict = Depends(page_user)):
    if not _is_admin(user):
        raise HTTPException(403, "Admin only")
    try:
        with open(SECRETS) as f:
            cur = json.load(f)
    except (OSError, ValueError):
        cur = {}
    url = (body.url if body.url is not None else cur.get("url") or DEFAULT_URL).strip()
    if not url.startswith("https://") or len(url) > 300:
        raise HTTPException(400, "The API address must start with https://")
    new = {"url": url,
           "user": (body.user if body.user is not None else cur.get("user") or "").strip()[:100],
           "password": body.password if body.password else cur.get("password") or "",
           "mode": body.mode if body.mode in ("test", "live") else cur.get("mode") or "test",
           "updated_by": str(user.get("username") or user.get("id"))[:100],
           "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    if len(new["password"]) > 200:
        raise HTTPException(400, "Password too long")
    os.makedirs(os.path.dirname(SECRETS), exist_ok=True)
    tmp = SECRETS + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(new, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SECRETS)
    return {"ok": True, "settings": _settings_public()}


class SyncIn(BaseModel):
    from_date: Optional[str] = None
    to_date: Optional[str] = None


@router.post("/sync")
def start_sync(body: SyncIn = SyncIn(), user: dict = Depends(page_user)):
    _need(user, "full")
    args = [sys.executable, "-u", SYNC_SCRIPT, "--by", str(user.get("username") or user.get("id"))[:60]]
    try:
        if body.from_date or body.to_date:
            t = date.fromisoformat(body.to_date) if body.to_date else date.today()
            f = date.fromisoformat(body.from_date) if body.from_date else t
            if f > t or (t - f).days > 31:
                raise HTTPException(400, "Pick at most 31 days")
            args += ["--from", f.isoformat(), "--to", t.isoformat()]
    except ValueError:
        raise HTTPException(400, "dates must be YYYY-MM-DD")
    if not _settings_public()["configured"]:
        raise HTTPException(400, "The HRMS API login is not saved yet")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if _ready(cur):
            cur.execute("""SELECT count(*) AS n FROM mes_hrms_sync_log
                            WHERE finished_at IS NULL AND started_at > now() - interval '5 minutes'""")
            if (cur.fetchone() or {}).get("n"):
                conn.commit()
                return {"started": False, "note": "A fetch is already running"}
        conn.commit()
    os.makedirs(os.path.dirname(SYNC_LOG), exist_ok=True)
    with open(SYNC_LOG, "ab") as lf:
        # setsid -f: the job runs in its own session, outside this worker; nothing waits for HRMS here
        p = subprocess.Popen(["setsid", "-f", "nice", "-n", "10"] + args, cwd=HERE, stdout=lf,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, close_fds=True)
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    return {"started": True}

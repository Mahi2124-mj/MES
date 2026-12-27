"""
routers/manpower_data.py — Manpower Data: one editable list of every employee.  2026-11-14.

Operator: "ye le mera asli data ise dalde system me or iski ek tabular form me
sabki ek jagah list bhi rakhiyo jaha m ye sab edit kr sku jo hi m krna chahu
add delete ya frr kuch bhi edit" — files "ZONE DETAILS CE & FTE.xlsx" (staff = CE,
FTE) and "Zone wise data.xlsb" (contract workers, sheet NOV.-26).

  emp_type  CE (staff) / FTE / CONTRACT
  code      the employee code (unique per type)
  the rest  the columns of the two files; Aadhaar numbers are NOT kept.

Access: page key "manpower-data".  admin / plant_head edit; other logins need a
grant in Admin → Users → Access (read = view, full = view + edit).
Every add / edit / delete goes to mes_manpower_data_log (the whole row on delete),
so nothing is lost.

GET    /api/manpower-data            {rows, can_edit}
POST   /api/manpower-data            add one person
PUT    /api/manpower-data/{id}       change fields of one person
DELETE /api/manpower-data/{id}       remove one person (kept in the log)
GET    /api/manpower-data/log        the latest changes
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/manpower-data", tags=["manpower-data"])

PAGE_KEY = "manpower-data"
TYPES = ("CE", "FTE", "CONTRACT")
STATUSES = ("WORKING", "LEFT")
TEXT_FIELDS = ("name", "father_name", "agency", "category", "qualification", "grade", "designation",
               "department", "sub_department", "tehsil", "village", "distance_km", "district", "state",
               "zone", "mobile", "gender", "joining_type", "bus_stop", "bus_route", "remarks")
DATE_FIELDS = ("dob", "doj", "portal_doj")
FIELDS = ("emp_type", "code", "status") + TEXT_FIELDS + DATE_FIELDS
MAX_LEN = 200
_ready = False


def _ensure(cur) -> None:
    """Tables on first use.  to_regclass follows the search path, so a test copy's
    temporary tables are found first and nothing is created in the live schema."""
    global _ready
    if _ready:
        return
    cur.execute("SELECT to_regclass('mes_manpower_data') IS NOT NULL AS a, to_regclass('mes_manpower_data_log') IS NOT NULL AS b")
    r = cur.fetchone() or {}
    if not (r.get("a") and r.get("b")):
        with get_conn() as c2:                      # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_manpower_data (
                    id             SERIAL PRIMARY KEY,
                    emp_type       VARCHAR(10)  NOT NULL,
                    code           VARCHAR(40)  NOT NULL,
                    name           VARCHAR(200) NOT NULL,
                    status         VARCHAR(10)  NOT NULL DEFAULT 'WORKING',
                    father_name    VARCHAR(200), agency VARCHAR(200), category VARCHAR(200),
                    qualification  VARCHAR(200), grade VARCHAR(200), designation VARCHAR(200),
                    department     VARCHAR(200), sub_department VARCHAR(200), tehsil VARCHAR(200),
                    village        VARCHAR(200), distance_km VARCHAR(200), district VARCHAR(200),
                    state          VARCHAR(200), zone VARCHAR(200), mobile VARCHAR(200),
                    gender         VARCHAR(200), joining_type VARCHAR(200), bus_stop VARCHAR(200),
                    bus_route      VARCHAR(200), remarks VARCHAR(200),
                    dob DATE, doj DATE, portal_doj DATE,
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_by     VARCHAR(100),
                    UNIQUE (emp_type, code))""")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_manpower_data_log (
                    id         BIGSERIAL PRIMARY KEY,
                    person_id  INTEGER,
                    action     VARCHAR(10) NOT NULL,
                    changes    JSONB,
                    changed_by VARCHAR(100),
                    changed_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
    _ready = True


def _level(user) -> str:
    """'full' (view + edit), 'read' or '' for this login."""
    if (user or {}).get("role") in ("admin", "plant_head"):
        return "full"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT perm_level FROM mes_user_page_permissions WHERE user_id = %s AND page_key = %s",
                    ((user or {}).get("id"), PAGE_KEY))
        r = cur.fetchone()
    lv = (r or {}).get("perm_level") or ""
    return lv if lv in ("read", "full") else ""


def _need(user, want: str) -> None:
    lv = _level(user)
    if not lv or (want == "full" and lv != "full"):
        raise HTTPException(403, "Manpower Data: " + ("no access" if not lv else "view only for this login"))


def _who(user) -> str:
    return str((user or {}).get("username") or (user or {}).get("id") or "user")[:100]


def _clean(field: str, v: Any) -> Optional[Any]:
    """One field from the page: trimmed text, upper-case keys, ISO dates."""
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    if field in DATE_FIELDS:
        if not s:
            return None
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            raise HTTPException(400, f"{field}: use a date (YYYY-MM-DD)")
    if len(s) > MAX_LEN:
        raise HTTPException(400, f"{field}: at most {MAX_LEN} characters")
    if field in ("emp_type", "code", "status"):
        s = s.upper()
    if field == "emp_type" and s not in TYPES:
        raise HTTPException(400, "Type must be CE, FTE or CONTRACT")
    if field == "status" and s not in STATUSES:
        raise HTTPException(400, "Status must be WORKING or LEFT")
    if field in ("code", "name") and not s:
        raise HTTPException(400, f"{'Code' if field == 'code' else 'Name'} cannot be empty")
    return s or None


def _out(r: Dict[str, Any]) -> Dict[str, Any]:
    o = dict(r)
    for f in DATE_FIELDS:
        o[f] = o[f].isoformat() if o.get(f) else None
    for f in ("created_at", "updated_at"):
        o[f] = o[f].isoformat(timespec="seconds") if o.get(f) else None
    return o


def _json(d: Dict[str, Any]) -> str:
    return json.dumps({k: (v.isoformat() if isinstance(v, date) else v) for k, v in d.items()}, default=str)


@router.get("")
def list_people(user=Depends(get_current_user)):
    _need(user, "read")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SELECT * FROM mes_manpower_data ORDER BY emp_type, code")
        rows = [_out(r) for r in cur.fetchall()]
    return {"rows": rows, "can_edit": _level(user) == "full"}


@router.post("")
def add_person(body: Dict[str, Any], user=Depends(get_current_user)):
    _need(user, "full")
    vals = {f: _clean(f, body.get(f)) for f in FIELDS if f in body}
    for f in ("emp_type", "code", "name"):
        if not vals.get(f):
            raise HTTPException(400, "Type, Code and Name are needed")
    vals["status"] = vals.get("status") or "WORKING"
    cols = list(vals)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT id FROM mes_manpower_data WHERE emp_type = %s AND code = %s", (vals["emp_type"], vals["code"]))
        if cur.fetchone():
            raise HTTPException(409, f"Code {vals['code']} is already in the {vals['emp_type']} list")
        cur.execute(f"""INSERT INTO mes_manpower_data ({', '.join(cols)}, updated_by)
                        VALUES ({', '.join(['%s'] * len(cols))}, %s) RETURNING *""",
                    [vals[c] for c in cols] + [_who(user)])
        row = cur.fetchone()
        cur.execute("INSERT INTO mes_manpower_data_log (person_id, action, changes, changed_by) VALUES (%s,'add',%s,%s)",
                    (row["id"], _json(vals), _who(user)))
    return {"ok": True, "row": _out(row)}


@router.put("/{pid}")
def edit_person(pid: int, body: Dict[str, Any], user=Depends(get_current_user)):
    _need(user, "full")
    vals = {f: _clean(f, body.get(f)) for f in FIELDS if f in body}
    if not vals:
        raise HTTPException(400, "nothing to save")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_manpower_data WHERE id = %s FOR UPDATE", (pid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "This person is no longer in the list")
        t, c = vals.get("emp_type", old["emp_type"]), vals.get("code", old["code"])
        if (t, c) != (old["emp_type"], old["code"]):
            cur.execute("SELECT id FROM mes_manpower_data WHERE emp_type = %s AND code = %s AND id <> %s", (t, c, pid))
            if cur.fetchone():
                raise HTTPException(409, f"Code {c} is already in the {t} list")
        ch = {k: v for k, v in vals.items() if old.get(k) != v}
        if not ch:
            return {"ok": True, "row": _out(old)}
        cur.execute(f"""UPDATE mes_manpower_data SET {', '.join(f'{k} = %s' for k in ch)},
                               updated_at = now(), updated_by = %s
                         WHERE id = %s RETURNING *""", list(ch.values()) + [_who(user), pid])
        row = cur.fetchone()
        cur.execute("INSERT INTO mes_manpower_data_log (person_id, action, changes, changed_by) VALUES (%s,'edit',%s,%s)",
                    (pid, json.dumps({k: {"old": old.get(k), "new": v} for k, v in ch.items()}, default=str),
                     _who(user)))
    return {"ok": True, "row": _out(row)}


@router.delete("/{pid}")
def delete_person(pid: int, user=Depends(get_current_user)):
    _need(user, "full")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("DELETE FROM mes_manpower_data WHERE id = %s RETURNING *", (pid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "This person is no longer in the list")
        cur.execute("INSERT INTO mes_manpower_data_log (person_id, action, changes, changed_by) VALUES (%s,'delete',%s,%s)",
                    (pid, json.dumps(dict(old), default=str), _who(user)))
    return {"ok": True}


@router.get("/log")
def change_log(limit: int = Query(200, ge=1, le=2000), user=Depends(get_current_user)):
    _need(user, "full")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT l.*, m.name, m.code FROM mes_manpower_data_log l
                         LEFT JOIN mes_manpower_data m ON m.id = l.person_id
                        ORDER BY l.id DESC LIMIT %s""", (limit,))
        out = []
        for r in cur.fetchall():
            o = dict(r)
            o["changed_at"] = o["changed_at"].isoformat(timespec="seconds") if o.get("changed_at") else None
            out.append(o)
    return {"rows": out}

"""
routers/operators.py
====================
Per-operator productivity tracking.

The shop-floor has a USB barcode/RFID reader on the dashboard PC.
When an operator starts their shift they scan their badge — the reader
fires "<badge_code>\\n" into the keyboard buffer.  The Dashboard widget
catches that, POSTs `/api/operators/login`, and the row goes into
`mes_operator_sessions`.  When they leave they scan again (toggle) and
the session is closed with `ended_at`.

OK/NG cycles produced while a session is open are attributed to that
operator by joining `mes_operator_sessions` to the line's ct_log on
timestamp range — no per-cycle write needed, which keeps the collector
hot loop unchanged.

Endpoints
---------
POST   /api/operators                          (admin; Employee Master 'full' logins = add new only) create operator
PUT    /api/operators/{operator_id}/skill      (admin; 'full' logins = own zone's operators) skill level only
GET    /api/operators                          (any)   list operators
DELETE /api/operators/{operator_id}            (admin)

POST   /api/operators/login                    badge_code + line_id   → start session
POST   /api/operators/logout                   line_id                → close active session
GET    /api/operators/active/{line_id}                                → who's on duty now
GET    /api/operators/shift-summary?line_id=&date=&shift=             productivity per operator
"""
from __future__ import annotations

import re
from datetime import datetime, date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from database import get_conn, dict_cursor
from auth import require_admin, get_current_user, FLOOR_SCOPED_ROLES
from ddl_once import once

router = APIRouter(prefix="/api/operators", tags=["operators"])


@once
def _ensure_tables() -> None:
    """Idempotent — runs on every endpoint hit but trivial cost."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_operators (
                id           SERIAL PRIMARY KEY,
                badge_code   VARCHAR(64) UNIQUE NOT NULL,
                full_name    VARCHAR(120) NOT NULL,
                employee_id  VARCHAR(40),
                department   VARCHAR(40),
                is_active    BOOLEAN NOT NULL DEFAULT TRUE,
                created_at   TIMESTAMP DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_operator_sessions (
                id           SERIAL PRIMARY KEY,
                operator_id  INTEGER NOT NULL REFERENCES mes_operators(id),
                line_id      INTEGER NOT NULL,
                started_at   TIMESTAMP NOT NULL DEFAULT NOW(),
                ended_at     TIMESTAMP,
                shift_name   VARCHAR(10),
                notes        TEXT
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_op_sess_line_active
                ON mes_operator_sessions (line_id) WHERE ended_at IS NULL
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_op_sess_range
                ON mes_operator_sessions (line_id, started_at, ended_at)
        """)
        # 2026-09-19 — both column adds live here, run once per process.  The
        # skill_level add used to run on EVERY list/create request; an ALTER
        # takes an exclusive lock even when the column already exists, which
        # is the per-request-DDL pattern that deadlocked handlers elsewhere.
        cur.execute("""ALTER TABLE mes_operators
            ADD COLUMN IF NOT EXISTS skill_level INTEGER NOT NULL DEFAULT 1
            CHECK (skill_level BETWEEN 0 AND 4)""")
        # Which zone the operator belongs to (Employee Master → Zone column).
        # Nullable: existing operators show "—" until someone sets it.
        cur.execute("ALTER TABLE mes_operators ADD COLUMN IF NOT EXISTS zone_id INTEGER")
        # 12-Dec-2026 — every skill-level change (zone login's "Skill" button or admin Edit): who, when, from -> to
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_operator_skill_log (
                id          BIGSERIAL PRIMARY KEY,
                operator_id INTEGER NOT NULL,
                old_level   INTEGER,
                new_level   INTEGER NOT NULL,
                changed_by  VARCHAR(100),
                changed_at  TIMESTAMPTZ NOT NULL DEFAULT now())""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_op_skill_log_op ON mes_operator_skill_log (operator_id, changed_at)")
        conn.commit()


# ── Operator master CRUD ─────────────────────────────────────────────

class OperatorUpsert(BaseModel):
    badge_code:  str
    full_name:   str
    employee_id: Optional[str] = None
    department:  Optional[str] = None
    skill_level: int  = 1   # 0=OJT, 1=L1 … 4=L4 (30-Oct: OJT added, L5 removed); matched against process.required_skill_level
    is_active:   bool = True
    zone_id:     Optional[int] = None


# 2026-11-19 (operator: "OJT ke case mai operator ka name save ho jana chaiye bina
# employee code ke bhi") — an OJT operator (skill 0) may be saved with only a name.
# badge_code is UNIQUE NOT NULL, so such a person gets a placeholder badge OJT-001,
# OJT-002 … until the real code is put in with Edit.  Every other level still needs
# its badge / employee code.  An empty badge used to be stored as "" — and a second
# empty one then overwrote the first through the ON CONFLICT upsert.
OJT_BADGE = re.compile(r"^OJT-[0-9]+$")


def _next_ojt_badge(cur) -> str:
    # one at a time: two saves at the same moment must not get the same number
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_operators_ojt_badge'))")
    cur.execute("""SELECT COALESCE(MAX(substring(badge_code FROM 5)::int), 0)
                     FROM mes_operators WHERE badge_code ~ '^OJT-[0-9]+$'""")
    return f"OJT-{cur.fetchone()[0] + 1:03d}"


def _need_badge(badge: str, skill: int) -> None:
    if not badge and skill != 0:
        raise HTTPException(400, "Badge / employee code required (only an OJT operator can be saved without it)")


# 12-Dec-2026 (operator: "Employee master me new operator add karne ka option zone id ko bhi de de … only new
# operator add karne ka dena hai, delete and deactivate karne ka nahi … old operator … koi change nahi kar sakte").
# A non-admin login granted Employee Master = Full (the zone logins ss / rc / lp / sa / ywd) may ADD a new operator
# and nothing else: only into a zone of its own lines, always active, and never over an operator already on file
# (the admin's add upserts on the badge — for these logins an existing badge or employee code is refused).
# Edit and Delete stay admin-only.  Every new name is saved in capitals.
# 12-Dec-2026 (operator: "zone id apne apne zone ke old operator ke skill level ko edit kar sakta hai kyonki wo timely
# skill upgrade karte hai") — the same logins may change the SKILL LEVEL (only) of an operator of their own zone:
# PUT /{id}/skill.  Every change is kept in mes_operator_skill_log.
PAGE_KEY = "operators"


def _is_admin(user) -> bool:
    return (user or {}).get("role") in ("admin", "plant_head")


def _add_only_zones(cur, user, what: str = "adding operators") -> Optional[set]:
    """Zones a non-admin login may add operators to / change skills in; None = any zone.  403 without a Full grant."""
    cur.execute("SELECT perm_level FROM mes_user_page_permissions WHERE user_id = %s AND page_key = %s",
                (user.get("id"), PAGE_KEY))
    r = cur.fetchone()
    if not r or r[0] != "full":
        raise HTTPException(403, f"Employee Master: {what} is not allowed for this login")
    cur.execute("""SELECT DISTINCT l.zone_id FROM mes_operator_lines ol JOIN mes_lines l ON l.id = ol.line_id
                    WHERE ol.admin_id = %s AND l.is_active AND l.zone_id IS NOT NULL""", (user.get("id"),))
    zones = {z for (z,) in cur.fetchall()}
    if zones:
        return zones
    if user.get("role") in FLOOR_SCOPED_ROLES:
        raise HTTPException(403, "Employee Master: this login has no zone assigned")
    return None


@router.post("", status_code=201)
def create_operator(body: OperatorUpsert, user=Depends(get_current_user)):
    _ensure_tables()
    badge = (body.badge_code or "").strip()
    name = " ".join((body.full_name or "").split()).upper()
    skill = max(0, min(4, body.skill_level))
    if not name:
        raise HTTPException(400, "Name required")
    _need_badge(badge, skill)
    admin = _is_admin(user)
    is_active = body.is_active if admin else True
    with get_conn() as conn:
        cur = conn.cursor()
        if not admin:
            zones = _add_only_zones(cur, user)
            if body.zone_id is None:
                raise HTTPException(400, "Zone required")
            cur.execute("SELECT 1 FROM mes_zones WHERE id = %s AND is_active", (body.zone_id,))
            if not cur.fetchone() or (zones is not None and body.zone_id not in zones):
                raise HTTPException(403, "You can add operators to your own zone only")
            emp = (body.employee_id or "").strip()
            keys = [k for k in {badge, emp} if k]
            if keys:
                cur.execute("""SELECT o.full_name, o.badge_code, z.zone_name FROM mes_operators o
                                 LEFT JOIN mes_zones z ON z.id = o.zone_id
                                WHERE o.badge_code = ANY(%s) OR o.employee_id = ANY(%s) LIMIT 1""", (keys, keys))
                old = cur.fetchone()
                if old:
                    raise HTTPException(409, f"{old[1]} is already in the Employee Master as {old[0]}"
                                             f"{' (' + old[2] + ')' if old[2] else ''} — only admin can change it")
        try:
            if not badge:
                # OJT without a code: refuse a second one with the same name (a double
                # tap on Save would otherwise add the trainee twice)
                cur.execute("""SELECT badge_code FROM mes_operators
                                WHERE badge_code ~ '^OJT-[0-9]+$' AND lower(full_name) = lower(%s)""", (name,))
                same = cur.fetchone()
                if same:
                    conn.rollback()
                    raise HTTPException(409, f"{name} is already saved as OJT without a code ({same[0]})"
                                             f" — {'use Edit' if admin else 'only admin can change it'}")
                badge = _next_ojt_badge(cur)
            # admin: the add upserts on the badge (as before); add-only logins never touch an existing row
            on_conflict = """ON CONFLICT (badge_code) DO UPDATE
                    SET full_name   = EXCLUDED.full_name,
                        employee_id = EXCLUDED.employee_id,
                        department  = EXCLUDED.department,
                        skill_level = EXCLUDED.skill_level,
                        is_active   = EXCLUDED.is_active,
                        zone_id     = EXCLUDED.zone_id""" if admin else "ON CONFLICT (badge_code) DO NOTHING"
            cur.execute(f"""
                INSERT INTO mes_operators
                    (badge_code, full_name, employee_id, department,
                     skill_level, is_active, zone_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                {on_conflict}
                RETURNING id
            """, (badge, name,
                  body.employee_id, body.department,
                  skill, is_active, body.zone_id))
            row = cur.fetchone()
            if not row:
                conn.rollback()
                raise HTTPException(409, f"{badge} is already in the Employee Master — only admin can change it")
            new_id = row[0]
            conn.commit()
            if not admin:
                print(f"[OPERATORS] {user.get('username')} added operator {new_id} {badge} {name} zone {body.zone_id}",
                      flush=True)
        except HTTPException:
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(400, f"Could not save operator: {exc}")
    return {"id": new_id, "ok": True, "badge_code": badge}


@router.get("")
def list_operators(user=Depends(get_current_user)):
    _ensure_tables()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT o.id, o.badge_code, o.full_name, o.employee_id, o.department,
                              o.skill_level, o.is_active, o.created_at,
                              o.zone_id, z.zone_name
                         FROM mes_operators o
                         LEFT JOIN mes_zones z ON z.id = o.zone_id
                        ORDER BY o.full_name""")
        return cur.fetchall()


@router.put("/{operator_id}")
def edit_operator(operator_id: int, body: OperatorUpsert, admin=Depends(require_admin)):
    """Edit one operator in place (Employee Master → Edit).

    The create route upserts on badge_code, so it cannot change a badge — a
    corrected badge would have made a second operator.  This updates the row
    by id; a badge already used by another operator is refused.
    """
    _ensure_tables()
    badge = (body.badge_code or "").strip()
    name = (body.full_name or "").strip()
    skill = max(0, min(4, body.skill_level))
    if not name:
        raise HTTPException(400, "Name required")
    _need_badge(badge, skill)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT skill_level FROM mes_operators WHERE id=%s", (operator_id,))
        old_skill = (cur.fetchone() or [None])[0]
        if not badge:
            # OJT still without a code: keep its placeholder, or give it one
            cur.execute("SELECT badge_code FROM mes_operators WHERE id=%s", (operator_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Operator not found")
            badge = row[0] if OJT_BADGE.match(row[0] or "") else _next_ojt_badge(cur)
        cur.execute("SELECT full_name FROM mes_operators WHERE badge_code=%s AND id<>%s",
                    (badge, operator_id))
        clash = cur.fetchone()
        if clash:
            raise HTTPException(409, f"Badge {badge} already belongs to {clash[0]}")
        if body.zone_id is not None:
            cur.execute("SELECT 1 FROM mes_zones WHERE id=%s", (body.zone_id,))
            if not cur.fetchone():
                raise HTTPException(400, "Unknown zone")
        cur.execute("""UPDATE mes_operators
                          SET badge_code=%s, full_name=%s, employee_id=%s, department=%s,
                              skill_level=%s, is_active=%s, zone_id=%s
                        WHERE id=%s""",
                    (badge, name, body.employee_id, body.department,
                     skill, body.is_active, body.zone_id,
                     operator_id))
        if cur.rowcount == 0:
            conn.rollback()
            raise HTTPException(404, "Operator not found")
        if old_skill != skill:
            cur.execute("""INSERT INTO mes_operator_skill_log (operator_id, old_level, new_level, changed_by)
                           VALUES (%s, %s, %s, %s)""", (operator_id, old_skill, skill, str(admin.get("username") or "")[:100]))
        conn.commit()
    return {"id": operator_id, "ok": True, "badge_code": badge}


class SkillBody(BaseModel):
    skill_level: int


@router.put("/{operator_id}/skill")
def set_operator_skill(operator_id: int, body: SkillBody, user=Depends(get_current_user)):
    """Skill level only (OJT = 0 … L4).  Admin: any operator.  A login with Employee Master = Full: an operator of
    its own zone (the zones of its assigned lines).  Logged in mes_operator_skill_log."""
    _ensure_tables()
    if body.skill_level is None or not (0 <= body.skill_level <= 4):
        raise HTTPException(400, "Skill level must be OJT or L1 to L4")
    with get_conn() as conn:
        cur = conn.cursor()
        zones = None if _is_admin(user) else _add_only_zones(cur, user, "changing skill levels")
        cur.execute("SELECT full_name, skill_level, zone_id FROM mes_operators WHERE id = %s FOR UPDATE", (operator_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Operator not found")
        name, old, zone = row
        if zones is not None and zone not in zones:
            raise HTTPException(403, "You can change the skill level of your own zone's operators only")
        if old == body.skill_level:
            return {"id": operator_id, "ok": True, "changed": False, "skill_level": old}
        cur.execute("UPDATE mes_operators SET skill_level = %s WHERE id = %s", (body.skill_level, operator_id))
        cur.execute("""INSERT INTO mes_operator_skill_log (operator_id, old_level, new_level, changed_by)
                       VALUES (%s, %s, %s, %s)""", (operator_id, old, body.skill_level, str(user.get("username") or "")[:100]))
        conn.commit()
    print(f"[OPERATORS] {user.get('username')} skill {operator_id} {name}: {old} -> {body.skill_level}", flush=True)
    return {"id": operator_id, "ok": True, "changed": True, "old_level": old, "skill_level": body.skill_level}


@router.delete("/{operator_id}")
def delete_operator(operator_id: int, admin=Depends(require_admin)):
    _ensure_tables()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM mes_operators WHERE id = %s", (operator_id,))
        conn.commit()
    return {"ok": True}


# ── Session login / logout ───────────────────────────────────────────

class LoginBody(BaseModel):
    badge_code: str
    line_id:    int
    shift_name: Optional[str] = None


@router.post("/login")
def operator_login(body: LoginBody, user=Depends(get_current_user)):
    """Open a session.  If the operator already has an open session on
    this line, no-op (returns the existing row).  If a *different*
    operator is currently active on the line, close that session first
    (auto-logout the previous operator)."""
    _ensure_tables()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT * FROM mes_operators
                        WHERE badge_code = %s AND is_active = TRUE""",
                    (body.badge_code.strip(),))
        op = cur.fetchone()
        if not op:
            raise HTTPException(404, f"No active operator with badge {body.badge_code!r}")

        # Is this operator already logged in on this line?
        cur.execute("""SELECT * FROM mes_operator_sessions
                        WHERE line_id = %s AND ended_at IS NULL
                          AND operator_id = %s""", (body.line_id, op["id"]))
        existing_same = cur.fetchone()
        if existing_same:
            return {"id": existing_same["id"], "operator": op["full_name"],
                    "already_active": True}

        # Auto-close any OTHER operator's open session on this line.
        cur2 = conn.cursor()
        cur2.execute("""UPDATE mes_operator_sessions
                            SET ended_at = NOW(), notes = COALESCE(notes,'') || ' [auto-closed on new login]'
                          WHERE line_id = %s AND ended_at IS NULL""",
                     (body.line_id,))
        cur2.execute("""INSERT INTO mes_operator_sessions
                            (operator_id, line_id, shift_name)
                        VALUES (%s, %s, %s)
                        RETURNING id""",
                     (op["id"], body.line_id, body.shift_name))
        sess_id = cur2.fetchone()[0]
        # Daily punch row — feeds the supervisor's "pool of punched-in
        # operators" on the Shift Allocation page.  Best-effort: table
        # is auto-created by manpower._ensure_tables on first hit there.
        try:
            cur2.execute("""
                CREATE TABLE IF NOT EXISTS mes_operator_punches (
                    id          SERIAL PRIMARY KEY,
                    operator_id INTEGER NOT NULL,
                    line_id     INTEGER NOT NULL,
                    shift_date  DATE    NOT NULL,
                    shift_name  VARCHAR(10),
                    punched_at  TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur2.execute("""INSERT INTO mes_operator_punches
                              (operator_id, line_id, shift_date, shift_name)
                            VALUES (%s, %s, CURRENT_DATE, %s)""",
                          (op["id"], body.line_id, body.shift_name))
        except Exception as exc:
            print(f"[OPERATOR-LOGIN] punch insert skipped: {exc}")
        conn.commit()
    return {"id": sess_id, "operator": op["full_name"], "started": True}


class LogoutBody(BaseModel):
    line_id: int


@router.post("/logout")
def operator_logout(body: LogoutBody, user=Depends(get_current_user)):
    _ensure_tables()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE mes_operator_sessions
                          SET ended_at = NOW()
                        WHERE line_id = %s AND ended_at IS NULL
                        RETURNING id""", (body.line_id,))
        rows = cur.fetchall()
        conn.commit()
    return {"closed": len(rows)}


@router.get("/active/{line_id}")
def active_operator(line_id: int, user=Depends(get_current_user)):
    _ensure_tables()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT s.id AS session_id, s.started_at, s.shift_name,
                              o.id AS operator_id, o.full_name, o.badge_code,
                              o.employee_id, o.department
                         FROM mes_operator_sessions s
                         JOIN mes_operators o ON o.id = s.operator_id
                        WHERE s.line_id = %s AND s.ended_at IS NULL
                        ORDER BY s.started_at DESC LIMIT 1""", (line_id,))
        row = cur.fetchone()
    if not row:
        return {"active": False}
    return {"active": True, **row}


# ── Per-shift productivity summary ───────────────────────────────────

@router.get("/shift-summary")
def shift_summary(line_id: int = Query(...),
                   date: str   = Query(...),
                   shift: str  = Query(...),
                   user=Depends(get_current_user)):
    """For each operator session that overlapped this shift, count how
    many OK / NG cycles fell inside the session's [started_at, ended_at]
    window from the line's ct_log."""
    _ensure_tables()
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")

    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        ln = cur.fetchone()
        if not ln:
            raise HTTPException(404, "line not found")
        table = ln["db_table_name"]
        ct_table = f"{table}_ct_log"

        cur.execute(f"""
            SELECT o.id AS operator_id, o.full_name, o.employee_id, o.department,
                   s.id AS session_id, s.started_at, s.ended_at,
                   COALESCE(SUM(CASE WHEN ct.is_ng = FALSE THEN 1 ELSE 0 END), 0)::int AS oks,
                   COALESCE(SUM(CASE WHEN ct.is_ng = TRUE  THEN 1 ELSE 0 END), 0)::int AS ngs,
                   COALESCE(COUNT(ct.id), 0)::int                                       AS cycles,
                   COALESCE(AVG(ct.ct_value), 0)::float                                  AS avg_ct
              FROM mes_operator_sessions s
              JOIN mes_operators o ON o.id = s.operator_id
         LEFT JOIN {ct_table} ct
                ON ct.record_date = %s
               AND ct.shift_name  = %s
               AND ct.ts >= s.started_at
               AND ct.ts <  COALESCE(s.ended_at, NOW())
             WHERE s.line_id = %s
               AND s.started_at::date <= %s
               AND COALESCE(s.ended_at, NOW())::date >= %s
             GROUP BY o.id, o.full_name, o.employee_id, o.department,
                      s.id, s.started_at, s.ended_at
             ORDER BY s.started_at
        """, (d, shift, line_id, d, d))
        return cur.fetchall()

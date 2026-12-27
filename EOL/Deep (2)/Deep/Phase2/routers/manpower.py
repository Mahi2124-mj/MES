"""
routers/manpower.py
===================
Skill-based manpower planning + daily allocation + alert engine.

End-to-end:
  1. Section Incharge defines processes per line (with required skill
     level + manpower count) — Admin → Processes UI.
  2. Admin assigns skill_level (0=OJT, 1-4) to each operator — already in
     mes_operators (extended below).
  3. At shift start, operators badge-punch (existing widget) → row
     lands in mes_operator_punches.
  4. Within the per-line allocation_deadline_minutes (default 60),
     Shift Supervisor opens "Shift Allocation" and bulk-assigns
     punched-in operators to processes.  Save fires skill_match check
     and (on mismatch) immediate email to Quality + Section Incharge.
  5. Background watcher every 2 min:
       - If deadline elapsed and slots unfilled → UNALLOCATED alert
         (popup on Quality + Section Incharge dashboards + email).
       - If any new SKILL_MISMATCH lacking the email send → fire it.
       - For any unacknowledged alert older than ack_timeout_minutes
         → fire ESCALATION email to the escalation_to list, mark
         escalated_at so we don't keep escalating.
  6. Both Quality and Section Incharge must "Acknowledge" via the
     dashboard banner — separate ack columns track each side.
  7. Editable while shift is RUNNING; locked once shift ends.

History: allocations are append-only.  Removing an operator from a
process writes `removed_at` on the old row instead of DELETE, so the
"who-was-on-what-when" history stays intact and visible in the UI.

DB tables (auto-created idempotently in _ensure_tables):
  mes_processes
  mes_operator_punches
  mes_manpower_allocations
  mes_manpower_alerts
  mes_manpower_config
  mes_operators.skill_level   (ALTER TABLE ADD COLUMN)
"""
from __future__ import annotations

import os
import smtplib
import threading
import traceback
from datetime import datetime, date, timedelta, time as dt_time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional, List

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from database import get_conn, dict_cursor
from auth import require_admin, get_current_user
from ddl_once import once
import maint_master


def _skill_tag(n) -> str:
    """Operator skill label: 0 = OJT (below L1, added 30-Oct), else L1..L4."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "—"
    return "OJT" if n == 0 else f"L{n}"

router = APIRouter(prefix="/api/manpower", tags=["manpower"])


# ════════════════════════════════════════════════════════════════════
#  Schema
# ════════════════════════════════════════════════════════════════════

@once
def _ensure_tables() -> None:
    """Idempotent.  Called on every endpoint hit; trivial cost."""
    with get_conn() as conn:
        cur = conn.cursor()
        # 0) Operators master — normally created by routers/operators.py,
        # but the watcher runs at boot before any UI hit, so we mirror
        # the schema here to make the manpower module standalone-safe.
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
        # 1) Section Incharge's process plan — auto-seeded from the
        # line's machines (mes_plc_configs since 8-Oct; before that the
        # old mes_machines list, dropped 16-Nov).  Each row maps 1:1 to a
        # machine; Section Incharge only sets required_skill_level +
        # required_manpower_count + machines_covered.  process_name
        # always mirrors the machine name so a rename propagates.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_processes (
                id                       SERIAL PRIMARY KEY,
                line_id                  INTEGER NOT NULL,
                machine_id               INTEGER,
                process_name             VARCHAR(120) NOT NULL,
                required_skill_level     INTEGER NOT NULL DEFAULT 3 CHECK (required_skill_level BETWEEN 1 AND 4),
                required_manpower_count  INTEGER NOT NULL DEFAULT 1 CHECK (required_manpower_count >= 1),
                machines_covered         INTEGER NOT NULL DEFAULT 1,
                display_order            INTEGER NOT NULL DEFAULT 0,
                is_active                BOOLEAN NOT NULL DEFAULT TRUE,
                created_at               TIMESTAMP DEFAULT NOW(),
                updated_at               TIMESTAMP DEFAULT NOW()
            )
        """)
        # Late-migration for installs created before machine_id column
        cur.execute("ALTER TABLE mes_processes ADD COLUMN IF NOT EXISTS machine_id INTEGER")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_processes_line_machine ON mes_processes (line_id, machine_id) WHERE machine_id IS NOT NULL")
        # 2026-10-08 — columns now follow the MES machine editor
        # (mes_plc_configs); this links a column to its machine there.
        # Catalog check first: ALTER takes an exclusive lock even when the
        # column already exists (see the energy_per_part convoy).
        cur.execute("""SELECT 1 FROM pg_attribute
                        WHERE attrelid = 'mes_processes'::regclass
                          AND attname = 'plc_config_id' AND NOT attisdropped""")
        if not cur.fetchone():
            cur.execute("ALTER TABLE mes_processes ADD COLUMN IF NOT EXISTS plc_config_id INTEGER")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_processes_line_plc ON mes_processes (line_id, plc_config_id) WHERE plc_config_id IS NOT NULL")
        # 16-Nov-2026 — mes_machines was dropped.  Its machine_no was the
        # tie-break of the column order (same display_order); old_master_no
        # keeps that value for the rows that had it, so the order is unchanged.
        cur.execute("""SELECT 1 FROM pg_attribute
                        WHERE attrelid = 'mes_processes'::regclass
                          AND attname = 'old_master_no' AND NOT attisdropped""")
        if not cur.fetchone():
            cur.execute("ALTER TABLE mes_processes ADD COLUMN IF NOT EXISTS old_master_no VARCHAR(60)")
        # 2) Operator skill column on existing master
        cur.execute("""
            ALTER TABLE mes_operators
                ADD COLUMN IF NOT EXISTS skill_level INTEGER NOT NULL DEFAULT 1
                CHECK (skill_level BETWEEN 0 AND 4)
        """)
        # 3) Daily punches (badge scan-in)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_operator_punches (
                id          SERIAL PRIMARY KEY,
                operator_id INTEGER NOT NULL REFERENCES mes_operators(id),
                line_id     INTEGER NOT NULL,
                shift_date  DATE    NOT NULL,
                shift_name  VARCHAR(10),
                punched_at  TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""CREATE INDEX IF NOT EXISTS idx_punch_lookup
                       ON mes_operator_punches (line_id, shift_date, shift_name)""")
        # 4) Append-only allocations (history-preserving)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_manpower_allocations (
                id                SERIAL PRIMARY KEY,
                line_id           INTEGER NOT NULL,
                shift_date        DATE    NOT NULL,
                shift_name        VARCHAR(10) NOT NULL,
                process_id        INTEGER NOT NULL REFERENCES mes_processes(id),
                operator_id       INTEGER NOT NULL REFERENCES mes_operators(id),
                skill_match_flag  BOOLEAN NOT NULL,
                operator_skill_at INTEGER,
                process_req_at    INTEGER,
                allocated_by      VARCHAR(120),
                allocated_at      TIMESTAMP NOT NULL DEFAULT NOW(),
                removed_at        TIMESTAMP,
                removed_by        VARCHAR(120),
                notes             TEXT
            )
        """)
        cur.execute("""CREATE INDEX IF NOT EXISTS idx_alloc_active
                       ON mes_manpower_allocations
                          (line_id, shift_date, shift_name)
                          WHERE removed_at IS NULL""")
        # 5) Per-line config (deadlines + recipient lists)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_manpower_config (
                line_id                      INTEGER PRIMARY KEY,
                allocation_deadline_minutes  INTEGER NOT NULL DEFAULT 60,
                ack_timeout_minutes          INTEGER NOT NULL DEFAULT 30,
                quality_to_addresses         TEXT NOT NULL DEFAULT '',
                section_incharge_to_addresses TEXT NOT NULL DEFAULT '',
                escalation_to_addresses      TEXT NOT NULL DEFAULT '',
                is_active                    BOOLEAN NOT NULL DEFAULT TRUE,
                updated_at                   TIMESTAMP DEFAULT NOW()
            )
        """)
        # 6) Alerts (single source for popups + emails + escalation)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_manpower_alerts (
                id                  SERIAL PRIMARY KEY,
                line_id             INTEGER NOT NULL,
                shift_date          DATE    NOT NULL,
                shift_name          VARCHAR(10) NOT NULL,
                alert_kind          VARCHAR(40) NOT NULL,
                process_id          INTEGER,
                operator_id         INTEGER,
                context_text        TEXT,
                fired_at            TIMESTAMP NOT NULL DEFAULT NOW(),
                ack_quality_at      TIMESTAMP,
                ack_quality_by      VARCHAR(120),
                ack_incharge_at     TIMESTAMP,
                ack_incharge_by     VARCHAR(120),
                escalated_at        TIMESTAMP,
                resolved_at         TIMESTAMP
            )
        """)
        cur.execute("""CREATE INDEX IF NOT EXISTS idx_alert_pending
                       ON mes_manpower_alerts (line_id, shift_date, shift_name)
                       WHERE resolved_at IS NULL""")
        conn.commit()


# ════════════════════════════════════════════════════════════════════
#  Helpers
# ════════════════════════════════════════════════════════════════════

def _shift_start_today(line_id: int, shift_name: str) -> Optional[datetime]:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT start_time FROM mes_shift_configs
                        WHERE line_id=%s AND shift_name=%s""", (line_id, shift_name))
        r = cur.fetchone()
        if not r or not r.get("start_time"):
            return None
        return datetime.combine(date.today(), r["start_time"])


def _shift_end_today(line_id: int, shift_name: str) -> Optional[datetime]:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT end_time, crosses_midnight FROM mes_shift_configs
                        WHERE line_id=%s AND shift_name=%s""", (line_id, shift_name))
        r = cur.fetchone()
        if not r or not r.get("end_time"):
            return None
        end_dt = datetime.combine(date.today(), r["end_time"])
        if r.get("crosses_midnight"):
            end_dt += timedelta(days=1)
        return end_dt


def _send_mail(subject: str, html: str, to: List[str], cc: List[str]) -> None:
    """Reuses the SMTP config from .env (SMTP_HOST/PORT/USER/PASS).
    Silently no-ops if creds missing — watcher keeps running."""
    if not to:
        return
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_pass = os.getenv("SMTP_PASS", "")
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587") or 587)
    if not (smtp_user and smtp_pass):
        print("[MANPOWER-ALERT] SMTP not configured, skipping send.")
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = smtp_user
    msg["To"]      = ", ".join(to)
    if cc: msg["Cc"] = ", ".join(cc)
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as srv:
        srv.ehlo(); srv.starttls(); srv.login(smtp_user, smtp_pass)
        srv.sendmail(smtp_user, to + cc, msg.as_string())


# ════════════════════════════════════════════════════════════════════
#  Processes  (Section Incharge — derived from machine master)
# ════════════════════════════════════════════════════════════════════
#
# Processes are NOT manually entered.  They are auto-seeded from the
# line's machines (mes_plc_configs) on every GET — see below.  Section
# Incharge only edits skill level, manpower count, machines covered and
# display order.  (The old seeder from mes_machines was removed on
# 16-Nov-2026 together with that table; it had not run since 8-Oct.)

# ── 2026-10-08 — columns follow the MES machine editor ───────────────────
# Operator: "shift allocation me jo machine line me hai hi nahi vo kyu aa rahi".
# The columns used to come from mes_machines (the maintenance machine master),
# which for several lines is a copied template: YNC-SS showed Rail Assy /
# E-Ring / Advance Bending although the line has Ball Guide 1/2, Loop Pipe-2
# had duplicates, recliners lacked ST #1 / ST #2.  Now the source is
# mes_plc_configs — the machines the line actually runs with (the dashboards
# use the same list).
#
# First run per line ADOPTS the existing column that matches a machine by name,
# so its skill / manpower / order and every past allocation stay with it.
# Leftover machine columns are hidden (never deleted — history keeps them),
# except E-Ring, which has no PLC but is a manned station: it becomes a manual
# column like Manual Movement (operator's decision).  Manual columns are never
# touched, and a column an admin hid stays hidden.
import difflib
import re as _re

_ADOPT_MIN = 0.80
_ERING = _re.compile(r"\be[\s_-]*ring", _re.I)


def _pname(s: str) -> str:
    s = _re.sub(r"[^a-z0-9]", "", (s or "").lower())
    return s.replace("machine", "mc")


def _name_score(a: str, b: str) -> float:
    x, y = _pname(a), _pname(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    r = difflib.SequenceMatcher(None, x, y).ratio()
    short, long_ = sorted((x, y), key=len)
    if len(short) >= 6 and long_.startswith(short):
        r = max(r, 0.85)                     # "Semi-Auto" vs "Semi Automatic & Bending"
    if len(_os_commonprefix(x, y)) >= 14:
        r = max(r, 0.82)                     # "LOWER RAIL GREASING" vs "Lower Rail Grease & Bar Coding"
    return r


def _os_commonprefix(a: str, b: str) -> str:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


def _plan_columns(cfgs: list, rows: list) -> dict:
    """What has to change so a line's columns match its machines.

    cfgs: [{id, machine_name}] in editor order.  rows: the line's mes_processes.
    Pure — the seed applies it, the dry run only prints it."""
    plan = {"rename": [], "adopt": [], "hide": [], "manual": [], "new": []}
    cfg_ids = {c["id"] for c in cfgs}
    linked = {r["plc_config_id"]: r for r in rows if r.get("plc_config_id") is not None}
    for cid, r in linked.items():
        if cid not in cfg_ids and r["is_active"]:
            plan["hide"].append((r["id"], r["process_name"], "machine removed from the line"))
    legacy = [r for r in rows if r.get("plc_config_id") is None and r.get("machine_id") is not None]
    want = [c for c in cfgs if c["id"] not in linked]
    pairs = sorted(((_name_score(c["machine_name"], r["process_name"]), c["id"], r["id"])
                    for c in want for r in legacy), reverse=True)
    took_c, took_r, row_of = set(), set(), {}
    for s, cid, rid in pairs:
        if s < _ADOPT_MIN or cid in took_c or rid in took_r:
            continue
        took_c.add(cid); took_r.add(rid); row_of[cid] = rid
    # A one-machine line (2UA RECLINER "2UA" vs "Hinge Pin Push Nut In
    # Recliner 2UA M/c") names the same station differently in the two
    # masters: one machine, one active machine column → the same thing.
    if len(cfgs) == 1 and not took_c and want:
        lone = [r for r in legacy if r["is_active"] and not _ERING.search(r["process_name"] or "")]
        if len(lone) == 1:
            took_c.add(want[0]["id"]); took_r.add(lone[0]["id"]); row_of[want[0]["id"]] = lone[0]["id"]
    by_id = {r["id"]: r for r in rows}
    for c in cfgs:
        name = c["machine_name"].strip()
        if c["id"] in linked and linked[c["id"]]["process_name"] != name:
            plan["rename"].append((linked[c["id"]]["id"], name))
        if c["id"] in row_of:
            plan["adopt"].append((row_of[c["id"]], c["id"], name, by_id[row_of[c["id"]]]["process_name"]))
    for r in legacy:
        if r["id"] in took_r or not r["is_active"]:
            continue
        if _ERING.search(r["process_name"] or ""):
            plan["manual"].append((r["id"], r["process_name"]))
        else:
            plan["hide"].append((r["id"], r["process_name"], "no such machine on the line"))
    # new machines go right after their predecessor in the editor's order
    order_of = {}
    for r in rows:
        if r.get("plc_config_id") is not None:
            order_of[r["plc_config_id"]] = r["display_order"]
    for rid, cid, _n, _o in plan["adopt"]:
        order_of[cid] = by_id[rid]["display_order"]
    last = 0
    for c in cfgs:
        if c["id"] in order_of:
            last = order_of[c["id"]]
        else:
            last += 1
            plan["new"].append((c["id"], c["machine_name"].strip(), last))
    return plan


def _seed_processes_from_plc_configs(line_id: int) -> Optional[dict]:
    """Apply _plan_columns for one line.  Serialised per line with an advisory
    lock, since every API worker seeds on GET."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (7_202_610, line_id))
        cur.execute("""SELECT id, machine_name FROM mes_plc_configs
                        WHERE line_id = %s ORDER BY machine_seq NULLS LAST, id""", (line_id,))
        cfgs = [r for r in cur.fetchall() if (r["machine_name"] or "").strip()]
        if not cfgs:
            return None                      # no machines in the editor → leave the columns alone
        cur.execute("""SELECT id, machine_id, plc_config_id, process_name, display_order, is_active
                         FROM mes_processes WHERE line_id = %s""", (line_id,))
        plan = _plan_columns(cfgs, cur.fetchall())
        w = conn.cursor()
        for rid, name in plan["rename"]:
            w.execute("UPDATE mes_processes SET process_name=%s, updated_at=NOW() WHERE id=%s",
                      (name[:120], rid))
        for rid, cid, name, _old in plan["adopt"]:
            w.execute("""UPDATE mes_processes SET plc_config_id=%s, process_name=%s,
                                is_active=TRUE, updated_at=NOW() WHERE id=%s""",
                      (cid, name[:120], rid))
        for rid, _name, _why in plan["hide"]:
            w.execute("UPDATE mes_processes SET is_active=FALSE, updated_at=NOW() WHERE id=%s", (rid,))
        for rid, _name in plan["manual"]:
            w.execute("UPDATE mes_processes SET machine_id=NULL, old_master_no=NULL, updated_at=NOW() WHERE id=%s", (rid,))
        for cid, name, order in plan["new"]:
            w.execute("""INSERT INTO mes_processes
                             (line_id, plc_config_id, process_name, required_skill_level,
                              required_manpower_count, machines_covered, display_order, is_active)
                         VALUES (%s, %s, %s, 3, 1, 1, %s, TRUE)""",
                      (line_id, cid, name[:120], order))
        conn.commit()
        return plan


class ProcessUpdate(BaseModel):
    """What Section Incharge is allowed to change."""
    required_skill_level:    int = 3
    required_manpower_count: int = 1
    machines_covered:        int = 1
    display_order:           int = 0
    is_active:               bool = True


@router.get("/processes")
def list_processes(line_id: Optional[int] = None, user=Depends(get_current_user)):
    """Auto-seeds from the MES machine editor (mes_plc_configs) on every call
    so the columns always match the line's machines.  Renames propagate,
    new machines appear automatically, removed ones are hidden (kept, so
    historical allocations resolve their name)."""
    _ensure_tables()
    if line_id is not None:
        try:
            _seed_processes_from_plc_configs(line_id)
        except Exception as exc:
            # Seeding failure shouldn't kill the GET — log and continue
            # with whatever's already in the table.
            print(f"[MANPOWER] seed from machines failed for line {line_id}: {exc}")
    # 16-Nov-2026: machine_no now comes from the column's machine
    # (mes_plc_configs) and machine_master_name from the maintenance master;
    # the old mes_machines list is gone.  old_master_no keeps the old
    # tie-break, so the column order is exactly what it was.
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if line_id is not None:
            cur.execute("""SELECT p.*, COALESCE(NULLIF(TRIM(pc.machine_no), ''), p.old_master_no) AS machine_no
                             FROM mes_processes p
                        LEFT JOIN mes_plc_configs pc ON pc.id = p.plc_config_id
                            WHERE p.line_id=%s
                            ORDER BY p.display_order, p.old_master_no, p.process_name""",
                        (line_id,))
        else:
            cur.execute("""SELECT p.*, COALESCE(NULLIF(TRIM(pc.machine_no), ''), p.old_master_no) AS machine_no
                             FROM mes_processes p
                        LEFT JOIN mes_plc_configs pc ON pc.id = p.plc_config_id
                            ORDER BY p.line_id, p.display_order, p.process_name""")
        rows = cur.fetchall()
    master = maint_master.by_machine_no()
    for r in rows:
        r.pop("old_master_no", None)
        m = master.get(r["machine_no"]) if r["machine_no"] else None
        r["machine_master_name"] = m["machine_name"] if m else None
    return rows


@router.put("/processes/{process_id}")
def update_process(process_id: int, body: ProcessUpdate, admin=Depends(require_admin)):
    """Edit skill/manpower/display fields only.  process_name and
    machine_id are owned by the machine master — re-seeded on every GET."""
    _ensure_tables()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            UPDATE mes_processes SET
                required_skill_level    = %s,
                required_manpower_count = %s,
                machines_covered        = %s,
                display_order           = %s,
                is_active               = %s,
                updated_at              = NOW()
            WHERE id = %s
        """, (max(1, min(4, body.required_skill_level)), body.required_manpower_count,
              body.machines_covered, body.display_order, body.is_active,
              process_id))
        conn.commit()
    return {"ok": True}


# ════════════════════════════════════════════════════════════════════
#  Punches  (badge scan extends this)
# ════════════════════════════════════════════════════════════════════

class PunchBody(BaseModel):
    operator_id: int
    line_id:     int
    shift_name:  Optional[str] = None
    shift_date:  Optional[str] = None  # YYYY-MM-DD; default today


@router.post("/punches", status_code=201)
def add_punch(body: PunchBody, user=Depends(get_current_user)):
    _ensure_tables()
    d = (datetime.strptime(body.shift_date, "%Y-%m-%d").date()
         if body.shift_date else date.today())
    if body.shift_name:
        _alloc_gate(body.line_id, d, body.shift_name, user)     # 2026-12-07: running shift only
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO mes_operator_punches (operator_id, line_id, shift_date, shift_name)
            VALUES (%s, %s, %s, %s) RETURNING id
        """, (body.operator_id, body.line_id, d, body.shift_name))
        pid = cur.fetchone()[0]
        conn.commit()
    return {"id": pid, "ok": True}


@router.delete("/punches")
def remove_punch(operator_id: int = Query(...),
                 line_id: int = Query(...),
                 date: str = Query(...),
                 shift: Optional[str] = None,
                 user=Depends(get_current_user)):
    """Remove an operator from the shift pool (delete their punch)."""
    _ensure_tables()
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    if shift:
        _alloc_gate(line_id, d, shift, user)                     # 2026-12-07: running shift only
    with get_conn() as conn:
        cur = conn.cursor()
        if shift:
            cur.execute("""DELETE FROM mes_operator_punches
                            WHERE operator_id=%s AND line_id=%s AND shift_date=%s AND shift_name=%s""",
                        (operator_id, line_id, d, shift))
        else:
            cur.execute("""DELETE FROM mes_operator_punches
                            WHERE operator_id=%s AND line_id=%s AND shift_date=%s""",
                        (operator_id, line_id, d))
        n = cur.rowcount
        conn.commit()
    return {"ok": True, "removed": n}


@router.get("/punches")
def list_punches(line_id: int = Query(...),
                  date: str   = Query(...),
                  shift: Optional[str] = None,
                  user=Depends(get_current_user)):
    """Return the punched-in operator pool for a shift."""
    _ensure_tables()
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        params = [line_id, d]
        q = """SELECT DISTINCT ON (o.id)
                      o.id, o.badge_code, o.full_name, o.employee_id,
                      o.department, o.skill_level,
                      p.punched_at, p.shift_name
                 FROM mes_operator_punches p
                 JOIN mes_operators o ON o.id = p.operator_id
                WHERE p.line_id=%s AND p.shift_date=%s"""
        if shift:
            q += " AND p.shift_name=%s"
            params.append(shift)
        q += " ORDER BY o.id, p.punched_at DESC"
        cur.execute(q, tuple(params))
        return cur.fetchall()


# ════════════════════════════════════════════════════════════════════
#  Allocations  (with history)
# ════════════════════════════════════════════════════════════════════

class AllocRow(BaseModel):
    process_id:   int
    operator_id:  int


class AllocSaveBody(BaseModel):
    line_id:    int
    shift_date: str
    shift_name: str
    rows:       List[AllocRow]
    allocated_by: Optional[str] = None


# 2026-12-07 (operator): "shift allocation page me next shift allocation nahi hona chahiye … aaj day shift me
# night shift ki allocation nahi … night shift chal rahi hai toh kal morning ki nahi … only current shift"
# (chose: it opens at the shift start).  A shift is OPEN from its start to its end on its production date —
# A 08:30-17:15, B 18:30-03:15 the next morning (so the night shift keeps its own date after midnight; the
# old rule compared with today's date and locked it at 00:00).  Before its start it is FUTURE (refused for
# everyone, admin included), after its end PAST (locked; admin / plant_head may still correct it).
def _shift_window(line_id: int, shift_date: date, shift_name: str):
    """(start, end) of this line's shift on that production date; (None, None) without a config."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT start_time, end_time, crosses_midnight FROM mes_shift_configs
                        WHERE line_id=%s AND shift_name=%s""", (line_id, shift_name))
        r = cur.fetchone()
    if not r or not r.get("start_time") or not r.get("end_time"):
        return None, None
    st = datetime.combine(shift_date, r["start_time"])
    en = datetime.combine(shift_date, r["end_time"])
    if r.get("crosses_midnight") or en <= st:
        en += timedelta(days=1)
    return st, en


def _shift_state(line_id: int, shift_date: date, shift_name: str) -> str:
    """'open' (running now), 'future' (not started) or 'past' (ended)."""
    st, en = _shift_window(line_id, shift_date, shift_name)
    now = datetime.now()
    if st is None:                                   # no shift config: the day rule
        t = date.today()
        return "open" if shift_date == t else ("past" if shift_date < t else "future")
    return "future" if now < st else ("past" if now >= en else "open")


def _is_shift_open(line_id: int, shift_date: date, shift_name: str) -> bool:
    return _shift_state(line_id, shift_date, shift_name) == "open"


def _dmy(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def _alloc_gate(line_id: int, d: date, shift_name: str, user) -> bool:
    """Raise unless this shift may be changed now; True = an admin correction of an ended shift."""
    state = _shift_state(line_id, d, shift_name)
    if state == "open":
        return False
    if state == "future":
        raise HTTPException(409, f"{shift_name} shift of {_dmy(d)} has not started yet: only the running "
                                 f"shift can be allocated.")
    if not _is_admin(user):
        raise HTTPException(423, "Shift is over — allocations are locked.")
    return True


@router.get("/shift-state")
def shift_state(line_id: int = Query(...), date_: Optional[str] = Query(None, alias="date"),
                shift: Optional[str] = None, user=Depends(get_current_user)):
    """The running shift of the line (and the next one), plus the state of the asked date + shift."""
    now = datetime.now()
    today = now.date()
    cur_s = nxt = None
    for d in (today - timedelta(days=1), today, today + timedelta(days=1)):
        for sh in ("A", "B"):
            st, en = _shift_window(line_id, d, sh)
            if st is None:
                continue
            if st <= now < en:
                cur_s = {"date": d.isoformat(), "shift": sh, "start": st.isoformat(timespec="minutes"),
                         "end": en.isoformat(timespec="minutes")}
            elif st > now and (nxt is None or st.isoformat() < nxt["start"]):
                nxt = {"date": d.isoformat(), "shift": sh, "start": st.isoformat(timespec="minutes")}
    out = {"now": now.isoformat(timespec="seconds"), "current": cur_s, "next": nxt}
    if date_ and shift:
        try:
            d = datetime.strptime(date_, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")
        st, en = _shift_window(line_id, d, shift)
        out.update({"state": _shift_state(line_id, d, shift),
                    "start": st.isoformat(timespec="minutes") if st else None,
                    "end": en.isoformat(timespec="minutes") if en else None,
                    "admin": _is_admin(user)})
    return out


# 2026-12-07 (operator): "projection welding, round rec mag welding par same operator work karta hai … ek par
# assign karun toh baki linked process par auto assign … aise sabhi zone me" (chose the groups found in 45 days
# of saved allocations; taking him off one takes him off the group).  One row per linked process; same `grp`
# on a line = one operator runs them together.  The page does the filling; nothing else reads it.
@router.get("/process-links")
def process_links(line_id: int = Query(...), user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT to_regclass('public.mes_process_links') AS t")
        if not (cur.fetchone() or {}).get("t"):
            return {"links": {}}
        cur.execute("""SELECT k.process_id, k.grp FROM mes_process_links k
                         JOIN mes_processes p ON p.id = k.process_id AND p.is_active
                        WHERE k.line_id = %s""", (line_id,))
        rows = cur.fetchall()
    cnt = {}
    for r in rows:
        cnt[r["grp"]] = cnt.get(r["grp"], 0) + 1
    return {"links": {str(r["process_id"]): int(r["grp"]) for r in rows if cnt[r["grp"]] > 1}}


# 2026-12-07 (operator): "jis shift me operator pool me jo operator add hote hai unko pool me hi save rakh …
# operator rarely change hote hai … agar koi change hoga toh user add kar lega aur remove kar lega".  The pool
# of the line + shift is carried from its most recent earlier day (up to 30 days back); the page offers it as
# staged additions (saved with Save Allocation, like the carried crew).
@router.get("/punches/carry")
def carry_punches(line_id: int = Query(...), date_: str = Query(..., alias="date"),
                  shift: str = Query(...), user=Depends(get_current_user)):
    _ensure_tables()
    try:
        d = datetime.strptime(date_, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT MAX(shift_date) AS sd FROM mes_operator_punches
                        WHERE line_id=%s AND shift_name=%s AND shift_date < %s AND shift_date >= %s""",
                    (line_id, shift, d, d - timedelta(days=30)))
        sd = (cur.fetchone() or {}).get("sd")
        if not sd:
            return {"carried_from": None, "items": []}
        cur.execute("""SELECT DISTINCT ON (o.id) o.id, o.badge_code, o.full_name, o.employee_id,
                              o.department, o.skill_level, p.shift_name
                         FROM mes_operator_punches p JOIN mes_operators o ON o.id = p.operator_id
                        WHERE p.line_id=%s AND p.shift_date=%s AND p.shift_name=%s AND o.is_active
                        ORDER BY o.id""", (line_id, sd, shift))
        items = cur.fetchall()
    return {"carried_from": sd.isoformat(), "items": items}


@router.get("/allocations")
def list_allocations(line_id: int = Query(...),
                      date: str   = Query(...),
                      shift: str  = Query(...),
                      include_history: bool = False,
                      user=Depends(get_current_user)):
    """Return current ACTIVE allocations (removed_at IS NULL) by default;
    with include_history=True returns every row ever written for this
    shift so the UI can show the full change log."""
    _ensure_tables()
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        sql = """SELECT a.*, p.process_name, p.required_skill_level,
                        p.required_manpower_count,
                        o.full_name, o.badge_code, o.skill_level AS op_skill,
                        o.employee_id
                   FROM mes_manpower_allocations a
                   JOIN mes_processes  p ON p.id = a.process_id
                   JOIN mes_operators  o ON o.id = a.operator_id
                  WHERE a.line_id=%s AND a.shift_date=%s AND a.shift_name=%s"""
        if not include_history:
            sql += " AND a.removed_at IS NULL"
        sql += " ORDER BY p.display_order, a.allocated_at"
        cur.execute(sql, (line_id, d, shift))
        return cur.fetchall()


def _carry_source_date(cur, line_id: int, shift: str, d: date):
    """Most recent prior shift_date (same line + shift, same ISO week as `d`)
    that still has active allocations — the source to carry forward from."""
    cur.execute("""
        SELECT MAX(shift_date) AS sd
          FROM mes_manpower_allocations
         WHERE line_id=%s AND shift_name=%s AND removed_at IS NULL
           AND shift_date < %s
           AND date_trunc('week', shift_date) = date_trunc('week', %s::date)
    """, (line_id, shift, d, d))
    r = cur.fetchone()
    return r["sd"] if r and r["sd"] else None


@router.get("/allocations/carry")
def carry_allocations(line_id: int = Query(...), date: str = Query(...),
                      shift: str = Query(...), user=Depends(get_current_user)):
    """The same operators stay put through the week: for a day with no
    allocation yet, suggest the crew from the most recent same-shift day
    earlier THIS week.  Rows are shaped like the pool (id = operator_id) so the
    page can pre-fill; the supervisor Saves to commit (or changes first)."""
    _ensure_tables()
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        sd = _carry_source_date(cur, line_id, shift, d)
        if not sd:
            return {"carried_from": None, "items": []}
        cur.execute("""
            SELECT a.process_id, o.id AS operator_id, o.full_name, o.badge_code,
                   o.employee_id, o.department, o.skill_level
              FROM mes_manpower_allocations a
              JOIN mes_operators o ON o.id = a.operator_id
             WHERE a.line_id=%s AND a.shift_name=%s AND a.shift_date=%s
               AND a.removed_at IS NULL
             ORDER BY a.process_id
        """, (line_id, shift, sd))
        rows = cur.fetchall()
    return {"carried_from": str(sd),
            "items": [{"process_id": r["process_id"], "id": r["operator_id"],
                       "full_name": r["full_name"], "badge_code": r["badge_code"],
                       "employee_id": r["employee_id"], "department": r["department"],
                       "skill_level": r["skill_level"]} for r in rows]}


def _shift_leader_id(line_id: int, d, shift_name: str):
    """The leader assigned to this line for this date+shift, or None.

    Reads the same row routers/leaders.py writes.  A missing table means the
    feature has never been used on this install, which must not block a save.
    """
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT to_regclass('public.mes_leader_shift_alloc')")
            if not cur.fetchone()[0]:
                return "no-table"          # truthy: nothing to enforce yet
            cur.execute("""SELECT leader_id FROM mes_leader_shift_alloc
                            WHERE line_id=%s AND shift_date=%s AND shift_name=%s""",
                        (line_id, d, shift_name))
            row = cur.fetchone()
            conn.rollback()
        return row[0] if row else None
    except Exception as exc:
        print(f"[MANPOWER] leader lookup failed, not blocking save: {exc}",
              flush=True)
        return "lookup-failed"             # never turn a DB hiccup into a block


# 2026-10-30 — operator: "agar galti se wrong operator assign ho jaaye aur data
# save ho jaaye uske baad single time edit ka option … sirf ek baar hi edit ho
# barbar nahi".  One row per (line, date, shift) counts the saves that CHANGED
# the crew: save 1 = the allocation, save 2 = the one correction, then locked.
# admin / plant_head may still correct after that (logged like any save).
ALLOC_MAX_SAVES = 2
_EDIT_TABLE_READY = False


def _ensure_edit_table(cur) -> None:
    global _EDIT_TABLE_READY
    if _EDIT_TABLE_READY:
        return
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_manpower_alloc_edits (
            line_id        INTEGER     NOT NULL,
            shift_date     DATE        NOT NULL,
            shift_name     VARCHAR(16) NOT NULL,
            saves          INTEGER     NOT NULL DEFAULT 0,
            first_saved_at TIMESTAMPTZ,
            first_saved_by TEXT,
            edited_at      TIMESTAMPTZ,
            edited_by      TEXT,
            PRIMARY KEY (line_id, shift_date, shift_name))""")
    _EDIT_TABLE_READY = True


def _is_admin(user) -> bool:
    return isinstance(user, dict) and user.get("role") in ("admin", "plant_head")


@router.get("/allocations/edit-status")
def allocation_edit_status(line_id: int = Query(...),
                           date: str   = Query(...),
                           shift: str  = Query(...),
                           user=Depends(get_current_user)):
    """How many crew-changing saves this shift has had, and whether one more is
    allowed.  A shift saved before this rule existed (no row, but active
    allocations) counts as saved once, so it still gets its one correction."""
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_edit_table(cur)
        cur.execute("""SELECT saves, first_saved_at, first_saved_by, edited_at, edited_by
                         FROM mes_manpower_alloc_edits
                        WHERE line_id=%s AND shift_date=%s AND shift_name=%s""",
                    (line_id, d, shift))
        row = cur.fetchone()
        if row is None:
            cur.execute("""SELECT 1 FROM mes_manpower_allocations
                            WHERE line_id=%s AND shift_date=%s AND shift_name=%s
                              AND removed_at IS NULL LIMIT 1""", (line_id, d, shift))
            row = {"saves": 1 if cur.fetchone() else 0, "first_saved_at": None,
                   "first_saved_by": None, "edited_at": None, "edited_by": None}
        conn.commit()
    saves = int(row["saves"] or 0)
    return {
        "saves":          saves,
        "edits_left":     max(0, ALLOC_MAX_SAVES - saves) if saves else None,
        "locked":         saves >= ALLOC_MAX_SAVES,
        "admin_override": _is_admin(user),
        "first_saved_at": row["first_saved_at"].isoformat() if row["first_saved_at"] else None,
        "first_saved_by": row["first_saved_by"],
        "edited_at":      row["edited_at"].isoformat() if row["edited_at"] else None,
        "edited_by":      row["edited_by"],
    }


@router.post("/allocations")
def save_allocations(body: AllocSaveBody,
                      user=Depends(get_current_user)):
    """Replace current active allocations with the supplied set.
    Implementation:
      1. For every active row not in the new set → set removed_at=NOW().
      2. For every new (process_id, operator_id) pair not currently
         active → INSERT a fresh row with skill_match_flag computed.
    Result: history is append-only.  Skill mismatches fire an email
    to Quality + Section Incharge on save (NOT just on watcher tick).
    """
    _ensure_tables()
    try:
        d = datetime.strptime(body.shift_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "shift_date must be YYYY-MM-DD")

    # 2026-11-20 — operator: admin may edit ALL data, past days included.
    # Admin / plant_head may correct any earlier shift (never a future date);
    # such a correction does not use up the leader's one edit and sends no
    # skill-mismatch mail for an old shift.
    # 2026-12-07: only the RUNNING shift (see _shift_state); admin may still correct an ended one
    admin_fix = _alloc_gate(body.line_id, d, body.shift_name, user)

    # 2026-09-25 — a shift's crew is not allocated until somebody owns it.
    # The page used to grey out its Save button only for the incharge roles,
    # so anyone else with edit rights could still save a crew with no Line
    # Leader against it — and everything downstream that asks "who ran this
    # line this shift" (cycle comments, Shift Compile, escalation) then had
    # nobody to name.  The rule belongs here, where no client can skip it.
    if not _shift_leader_id(body.line_id, d, body.shift_name):
        raise HTTPException(
            400, "Assign a Line Leader for this shift before saving the "
                 "allocation.")

    who = body.allocated_by or (user.get("username") if isinstance(user, dict) else "system")

    with get_conn() as conn:
        cur = dict_cursor(conn)
        # Process + operator lookup tables
        cur.execute("""SELECT id, process_name, required_skill_level
                         FROM mes_processes WHERE line_id=%s AND is_active=TRUE""",
                    (body.line_id,))
        procs = {int(r["id"]): r for r in cur.fetchall()}
        cur.execute("""SELECT id, full_name, skill_level
                         FROM mes_operators WHERE is_active=TRUE""")
        ops   = {int(r["id"]): r for r in cur.fetchall()}

        # Snapshot of currently active allocations (so we can diff)
        cur.execute("""SELECT id, process_id, operator_id
                         FROM mes_manpower_allocations
                        WHERE line_id=%s AND shift_date=%s AND shift_name=%s
                          AND removed_at IS NULL""",
                    (body.line_id, d, body.shift_name))
        active = {(int(r["process_id"]), int(r["operator_id"])): int(r["id"])
                  for r in cur.fetchall()}

        new_set = {(r.process_id, r.operator_id) for r in body.rows}

        # 1) Close removed rows
        to_close = [aid for k, aid in active.items() if k not in new_set]

        # 2026-10-30 — one correction after the first save, then locked.  Only
        # a save that changes the crew counts; the row lock serialises two
        # people saving the same shift at once.
        # (2026-11-20: an admin / plant_head save never counts — it must not use
        # up the leader's one correction.)
        if (to_close or (new_set - set(active.keys()))) and not _is_admin(user):
            _ensure_edit_table(cur)
            cur.execute("""INSERT INTO mes_manpower_alloc_edits
                               (line_id, shift_date, shift_name, saves)
                           VALUES (%s, %s, %s, %s)
                           ON CONFLICT DO NOTHING""",
                        (body.line_id, d, body.shift_name, 1 if active else 0))
            cur.execute("""SELECT saves FROM mes_manpower_alloc_edits
                            WHERE line_id=%s AND shift_date=%s AND shift_name=%s
                              FOR UPDATE""", (body.line_id, d, body.shift_name))
            saves_before = int(cur.fetchone()["saves"] or 0)
            if saves_before >= ALLOC_MAX_SAVES and not _is_admin(user):
                raise HTTPException(
                    423, "This shift's allocation was already corrected once and is "
                         "locked. Ask an admin if it must change again.")
            cur.execute("""UPDATE mes_manpower_alloc_edits
                              SET saves = saves + 1,
                                  first_saved_at = CASE WHEN %s = 0 THEN NOW() ELSE first_saved_at END,
                                  first_saved_by = CASE WHEN %s = 0 THEN %s ELSE first_saved_by END,
                                  edited_at = CASE WHEN %s >= 1 THEN NOW() ELSE edited_at END,
                                  edited_by = CASE WHEN %s >= 1 THEN %s ELSE edited_by END
                            WHERE line_id=%s AND shift_date=%s AND shift_name=%s""",
                        (saves_before, saves_before, who, saves_before, saves_before, who,
                         body.line_id, d, body.shift_name))

        cur2 = conn.cursor()
        for aid in to_close:
            cur2.execute("""UPDATE mes_manpower_allocations
                                SET removed_at=NOW(), removed_by=%s
                              WHERE id=%s""", (who, aid))

        # 2) Insert genuinely-new pairs
        mismatch_rows = []
        for pair in new_set - set(active.keys()):
            p_id, o_id = pair
            proc = procs.get(p_id)
            op   = ops.get(o_id)
            if not proc or not op:
                continue
            need  = int(proc["required_skill_level"] or 1)
            has   = int(op["skill_level"] if op["skill_level"] is not None else 1)   # 0 = OJT, below L1
            match = has >= need
            cur2.execute("""
                INSERT INTO mes_manpower_allocations
                    (line_id, shift_date, shift_name, process_id, operator_id,
                     skill_match_flag, operator_skill_at, process_req_at,
                     allocated_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
            """, (body.line_id, d, body.shift_name, p_id, o_id,
                  match, has, need, who))
            new_id = cur2.fetchone()[0]
            if not match:
                mismatch_rows.append({
                    "process": proc["process_name"],
                    "operator": op["full_name"],
                    "need": need, "has": has,
                    "alloc_id": new_id,
                })
        conn.commit()

    # 3) Fire skill-mismatch alerts (one per row) + email — live shifts only;
    #    an admin correction of an old shift keeps the flag on the row, no mail.
    if mismatch_rows and not admin_fix:
        _fire_skill_mismatch_alerts(body.line_id, d, body.shift_name, mismatch_rows)

    return {"ok": True,
            "closed": len(to_close),
            "added": len(new_set - set(active.keys())),
            "mismatches": len(mismatch_rows),
            "admin_correction": admin_fix}


# ════════════════════════════════════════════════════════════════════
#  Alerts
# ════════════════════════════════════════════════════════════════════

def _fire_skill_mismatch_alerts(line_id: int, shift_date: date, shift_name: str,
                                  rows: List[dict]) -> None:
    """Called from save_allocations on every NEW mismatch row."""
    _ensure_tables()
    cfg = _load_config(line_id)
    if not cfg:
        return
    line_name = _line_name(line_id) or "Unknown line"

    with get_conn() as conn:
        cur = conn.cursor()
        for r in rows:
            cur.execute("""
                INSERT INTO mes_manpower_alerts
                    (line_id, shift_date, shift_name, alert_kind,
                     context_text)
                VALUES (%s, %s, %s, 'SKILL_MISMATCH', %s)
                RETURNING id
            """, (line_id, shift_date, shift_name,
                  f"{r['operator']} ({_skill_tag(r['has'])}) allocated to "
                  f"{r['process']} which needs {_skill_tag(r['need'])}"))
        conn.commit()

    to_list = _addr_list(cfg["quality_to_addresses"]) + \
              _addr_list(cfg["section_incharge_to_addresses"])
    if not to_list:
        return
    rows_html = "".join(
        f"<tr><td style='padding:4px 12px;'>{r['process']}</td>"
        f"<td style='padding:4px 12px;'>{r['operator']}</td>"
        f"<td style='padding:4px 12px;color:#dc2626;'>{_skill_tag(r['has'])}</td>"
        f"<td style='padding:4px 12px;color:#0f172a;'>{_skill_tag(r['need'])}</td></tr>"
        for r in rows
    )
    subject = f"[MES · Skill mismatch] {line_name} — Shift {shift_name} — {len(rows)} row(s)"
    html = f"""
    <div style="font-family:Arial;color:#0f172a;border-left:5px solid #d97706;padding:18px 22px;">
      <h2 style="margin:0 0 6px;color:#d97706;">⚠ SKILL LEVEL MISMATCH</h2>
      <p style="margin:0 0 10px;color:#475569;font-size:13px;">
        Supervisor saved manpower allocation with operators whose skill level is
        below the process requirement.  Review on the dashboard.
      </p>
      <table style="border-collapse:collapse;font-size:12px;">
        <tr style="background:#f1f5f9;text-align:left;">
          <th style="padding:6px 12px;">Process</th>
          <th style="padding:6px 12px;">Operator</th>
          <th style="padding:6px 12px;">Has</th>
          <th style="padding:6px 12px;">Needs</th>
        </tr>{rows_html}
      </table>
    </div>"""
    try:
        _send_mail(subject, html, to_list, [])
    except Exception as exc:
        print(f"[MANPOWER-ALERT] mail send failed: {exc}")


def _line_name(line_id: int) -> Optional[str]:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT line_name FROM mes_lines WHERE id=%s", (line_id,))
        r = cur.fetchone()
        return r.get("line_name") if r else None


def _load_config(line_id: int) -> Optional[dict]:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_manpower_config WHERE line_id=%s AND is_active=TRUE",
                    (line_id,))
        return cur.fetchone()


def _addr_list(s: Optional[str]) -> List[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


# ── Alerts CRUD ────────────────────────────────────────────────────

@router.get("/alerts")
def list_alerts(line_id: Optional[int] = None,
                 pending_only: bool = True,
                 user=Depends(get_current_user)):
    """Return alerts.  Default `pending_only=True` filters to unresolved.
    Dashboards poll this every 30 s to render the banner."""
    _ensure_tables()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        # 2026-09-16 — carry line_name so the alert banner can show the LINE NAME
        # ("Y17-SS") instead of "Line #15": the payload had no name at all, so
        # the UI had nothing to fall back to but the id.
        q = """SELECT a.*, p.process_name, o.full_name AS operator_name,
                      l.line_name
                 FROM mes_manpower_alerts a
            LEFT JOIN mes_processes  p ON p.id = a.process_id
            LEFT JOIN mes_operators  o ON o.id = a.operator_id
            LEFT JOIN mes_lines      l ON l.id = a.line_id"""
        wh = []
        params: List = []
        if line_id is not None:
            wh.append("a.line_id=%s")
            params.append(line_id)
        if pending_only:
            wh.append("a.resolved_at IS NULL")
        if wh:
            q += " WHERE " + " AND ".join(wh)
        q += " ORDER BY a.fired_at DESC"
        cur.execute(q, tuple(params))
        return cur.fetchall()


class AckBody(BaseModel):
    alert_id: int
    side:     str   # "quality" | "incharge"


@router.post("/alerts/ack")
def acknowledge(body: AckBody, user=Depends(get_current_user)):
    _ensure_tables()
    side = body.side.strip().lower()
    if side not in ("quality", "incharge"):
        raise HTTPException(400, "side must be 'quality' or 'incharge'")
    who = user.get("username") if isinstance(user, dict) else "system"
    col = "ack_quality" if side == "quality" else "ack_incharge"
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(f"""UPDATE mes_manpower_alerts
                            SET {col}_at = NOW(), {col}_by = %s
                          WHERE id = %s AND {col}_at IS NULL
                       RETURNING ack_quality_at, ack_incharge_at""",
                    (who, body.alert_id))
        row = cur.fetchone()
        if not row:
            conn.commit()
            return {"ok": True, "noop": True}
        # If BOTH sides have now acked, mark resolved.
        aq, ai = row
        if aq is not None and ai is not None:
            cur.execute("UPDATE mes_manpower_alerts SET resolved_at = NOW() WHERE id = %s",
                        (body.alert_id,))
        conn.commit()
    return {"ok": True}


# ════════════════════════════════════════════════════════════════════
#  Config CRUD  (admin)
# ════════════════════════════════════════════════════════════════════

class ConfigUpsert(BaseModel):
    line_id:                       int
    allocation_deadline_minutes:   int  = 60
    ack_timeout_minutes:           int  = 30
    quality_to_addresses:          str  = ""
    section_incharge_to_addresses: str  = ""
    escalation_to_addresses:       str  = ""
    is_active:                     bool = True


@router.get("/config")
def list_config(user=Depends(get_current_user)):
    _ensure_tables()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_manpower_config ORDER BY line_id")
        return cur.fetchall()


@router.put("/config")
def upsert_config(body: ConfigUpsert, admin=Depends(require_admin)):
    _ensure_tables()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO mes_manpower_config
                (line_id, allocation_deadline_minutes, ack_timeout_minutes,
                 quality_to_addresses, section_incharge_to_addresses,
                 escalation_to_addresses, is_active, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (line_id) DO UPDATE
                SET allocation_deadline_minutes   = EXCLUDED.allocation_deadline_minutes,
                    ack_timeout_minutes           = EXCLUDED.ack_timeout_minutes,
                    quality_to_addresses          = EXCLUDED.quality_to_addresses,
                    section_incharge_to_addresses = EXCLUDED.section_incharge_to_addresses,
                    escalation_to_addresses       = EXCLUDED.escalation_to_addresses,
                    is_active                     = EXCLUDED.is_active,
                    updated_at                    = NOW()
        """, (body.line_id, body.allocation_deadline_minutes, body.ack_timeout_minutes,
              body.quality_to_addresses, body.section_incharge_to_addresses,
              body.escalation_to_addresses, body.is_active))
        conn.commit()
    return {"ok": True}


# ════════════════════════════════════════════════════════════════════
#  Watcher  —  unallocated detection + escalation
# ════════════════════════════════════════════════════════════════════

_STOP   = threading.Event()
_THREAD: Optional[threading.Thread] = None
_unalloc_fired: dict = {}   # (line_id, date, shift) -> alert_id (dedupe)


def _current_active_shift(line_id: int) -> Optional[str]:
    """Return the shift the line is CURRENTLY in (not GAP)."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT shift_name, start_time, end_time, crosses_midnight
                         FROM mes_shift_configs
                        WHERE line_id=%s AND NOT shift_name LIKE 'GAP%%'""",
                    (line_id,))
        now = datetime.now()
        for r in cur.fetchall():
            st = datetime.combine(date.today(), r["start_time"])
            et = datetime.combine(date.today(), r["end_time"])
            if r["crosses_midnight"]:
                et += timedelta(days=1)
            if st <= now < et:
                return r["shift_name"]
    return None


def _watcher_tick() -> None:
    try:
        _ensure_tables()
    except Exception as exc:
        print(f"[MANPOWER-ALERT] schema ensure failed: {exc}")
        return

    # Load all active configs
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT c.*, l.line_name FROM mes_manpower_config c
                         JOIN mes_lines l ON l.id = c.line_id
                        WHERE c.is_active=TRUE""")
        cfgs = cur.fetchall()

    now = datetime.now()
    for cfg in cfgs:
        line_id   = int(cfg["line_id"])
        shift     = _current_active_shift(line_id)
        if not shift:
            continue
        shift_start = _shift_start_today(line_id, shift)
        if not shift_start:
            continue
        deadline = shift_start + timedelta(minutes=int(cfg["allocation_deadline_minutes"] or 60))
        if now < deadline:
            continue   # still within first-N-minutes window

        key = (line_id, date.today(), shift)

        # ── UNALLOCATED check ──
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("""SELECT COALESCE(SUM(required_manpower_count), 0)::int AS req
                             FROM mes_processes
                            WHERE line_id=%s AND is_active=TRUE""", (line_id,))
            required = int(cur.fetchone()["req"] or 0)
            cur.execute("""SELECT COUNT(*)::int AS got
                             FROM mes_manpower_allocations
                            WHERE line_id=%s AND shift_date=CURRENT_DATE
                              AND shift_name=%s AND removed_at IS NULL""",
                        (line_id, shift))
            got = int(cur.fetchone()["got"] or 0)

        if required > 0 and got < required and key not in _unalloc_fired:
            # Fire UNALLOCATED alert (one-shot per shift)
            with get_conn() as conn:
                c2 = conn.cursor()
                c2.execute("""INSERT INTO mes_manpower_alerts
                                (line_id, shift_date, shift_name, alert_kind, context_text)
                              VALUES (%s, %s, %s, 'UNALLOCATED', %s)
                              RETURNING id""",
                            (line_id, date.today(), shift,
                             f"Allocation incomplete: {got}/{required} slots filled "
                             f"after deadline ({int(cfg['allocation_deadline_minutes'])} min)."))
                aid = c2.fetchone()[0]
                conn.commit()
            _unalloc_fired[key] = aid

            line_name = cfg.get("line_name") or "Unknown line"
            # 2026-09-15 — also drop it into the line team's Inbox (/my-escalations).
            try:
                from routers.push import send_to_line
                send_to_line(line_id, f"Manpower allocation pending — {line_name}",
                             f"Shift {shift}: only {got}/{required} slots filled after "
                             f"the allocation deadline.",
                             url="/shift-allocation", tag="manpower_pending")
            except Exception as _ex:
                print("[manpower] inbox notify failed:", str(_ex)[:120])
            to_list = _addr_list(cfg["quality_to_addresses"]) + \
                      _addr_list(cfg["section_incharge_to_addresses"])
            subject = f"[MES · Manpower] {line_name} — Shift {shift} — Allocation incomplete"
            html = f"""
            <div style="font-family:Arial;color:#0f172a;border-left:5px solid #dc2626;padding:18px 22px;">
              <h2 style="margin:0 0 6px;color:#dc2626;">🛑 Manpower allocation INCOMPLETE</h2>
              <p style="margin:0 0 10px;color:#475569;font-size:13px;">
                Allocation deadline of <b>{cfg['allocation_deadline_minutes']} min</b> after shift
                start has elapsed.  <b>{got}/{required}</b> manpower slots are filled.
              </p>
              <p style="font-size:11.5px;color:#64748b;">
                Acknowledge the alert on the dashboard.  If not acknowledged within
                <b>{cfg['ack_timeout_minutes']} min</b>, an escalation email goes to the next senior.
              </p>
            </div>"""
            try:
                _send_mail(subject, html, to_list, [])
            except Exception as exc:
                print(f"[MANPOWER-ALERT] unalloc mail fail: {exc}")
            print(f"[MANPOWER-ALERT] UNALLOCATED line={line_id} shift={shift}: {got}/{required}")

        # ── ESCALATION on stale alerts ──
        ack_timeout = int(cfg["ack_timeout_minutes"] or 30)
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("""SELECT * FROM mes_manpower_alerts
                            WHERE line_id=%s AND resolved_at IS NULL
                              AND escalated_at IS NULL
                              AND fired_at < NOW() - %s::interval""",
                        (line_id, f"{ack_timeout} minutes"))
            stale = cur.fetchall()
        if stale:
            to_esc = _addr_list(cfg["escalation_to_addresses"])
            if to_esc:
                rows_html = "".join(
                    f"<tr><td style='padding:4px 12px;'>{a['alert_kind']}</td>"
                    f"<td style='padding:4px 12px;'>{a.get('process_name') or '—'}</td>"
                    f"<td style='padding:4px 12px;'>{a.get('operator_name') or '—'}</td>"
                    f"<td style='padding:4px 12px;color:#475569;'>{(a['context_text'] or '')[:140]}</td>"
                    f"<td style='padding:4px 12px;color:#94a3b8;'>{a['fired_at'].strftime('%H:%M:%S')}</td></tr>"
                    for a in stale
                )
                line_name = cfg.get("line_name") or "Unknown line"
                subject = f"[MES · ESCALATION] {line_name} — Shift {shift} — {len(stale)} unacked manpower alerts"
                html = f"""
                <div style="font-family:Arial;color:#0f172a;border-left:5px solid #7f1d1d;padding:18px 22px;">
                  <h2 style="margin:0 0 6px;color:#7f1d1d;">🚨 ESCALATION</h2>
                  <p style="margin:0 0 10px;color:#475569;font-size:13px;">
                    The following manpower alert(s) have NOT been acknowledged
                    within <b>{ack_timeout} min</b> by either Quality or Section Incharge.
                  </p>
                  <table style="border-collapse:collapse;font-size:12px;">
                    <tr style="background:#f1f5f9;text-align:left;">
                      <th style="padding:6px 12px;">Kind</th>
                      <th style="padding:6px 12px;">Process</th>
                      <th style="padding:6px 12px;">Operator</th>
                      <th style="padding:6px 12px;">Detail</th>
                      <th style="padding:6px 12px;">Fired</th>
                    </tr>{rows_html}
                  </table>
                </div>"""
                try:
                    _send_mail(subject, html, to_esc, [])
                except Exception as exc:
                    print(f"[MANPOWER-ALERT] escalation mail fail: {exc}")

            # Mark all as escalated so we don't re-send
            with get_conn() as conn:
                c2 = conn.cursor()
                c2.execute("""UPDATE mes_manpower_alerts SET escalated_at=NOW()
                                WHERE id = ANY(%s)""",
                            ([a["id"] for a in stale],))
                conn.commit()
            print(f"[MANPOWER-ALERT] Escalated {len(stale)} alert(s) for line {line_id}")


def _loop() -> None:
    while not _STOP.is_set():
        try:
            _watcher_tick()
        except Exception as exc:
            print(f"[MANPOWER-ALERT] loop error: {exc}")
            traceback.print_exc()
        # Midnight reset of the "fired" memory so tomorrow's shifts
        # can re-arm.
        if datetime.now().hour == 0 and datetime.now().minute < 2:
            _unalloc_fired.clear()
        _STOP.wait(60)   # 1-min cadence is plenty for human deadlines


def start_watcher() -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, daemon=True, name="manpower-alert")
    _THREAD.start()
    print("[MANPOWER-ALERT] Worker started — checks every 60 s")

"""
routers/standard_data.py — Admin Panel → Production → Standard Data.  2026-11-05.

Per-line standard values for the Control Board sheets.  First set: Track
Record — the Track Record Sheet's "Cycle Time / Effective Cycle Time (sec.)"
and "Target" boxes (operator: every line with cycle time, target, Edit and
Save).  This module only stores the values; nothing reads them yet.

2026-11-19 — Work Centre (operator: "work centre ke name se bhi ek page …
edit, delete aur add new line").  One work-centre code per line, kept in
mes_lines.peff_wc — the same value the PEFF "Work Center" page sets and the
PEFF sheet prints (shift letter A / B added there), so the two pages always
agree.  Several lines may share a code (Loop Pipe 1-3 = Q31L01).  Every change
is written to mes_std_wc_log (who / when, shown as "Last updated").

2026-11-22 (operator: "standard data page par jo bhi data stored hai us data ko
agar mai change karta hu toh naye data ke according calculation past data ko
affect nahi karni chahiye, past calculation purane data ke hisab se hi save
rahegi") — every value is DATED:
  * Track Record: each save adds a row to mes_std_track_record_hist (valid_from =
    the moment it was saved).  The first change of a line first records the
    value it had until then (valid_from 1970 = "always before").  A month uses
    the value in force at its end (the 1st of the next month, 08:30), so a past
    month keeps its old cycle time / target and the running month uses the new.
  * Work Centre: mes_std_wc_log already holds every change; a shift uses the code
    in force when it ended (wc_at), so earlier shifts keep their old code.
  * A FIRST value (the line had none) also covers the time before it — there was
    no old value to keep, and past sheets would otherwise lose it.
mes_std_track_record / mes_lines.peff_wc stay the CURRENT value (as before).

2026-11-25 — Retro: retro-check parameters + specification per machine (machine
picked from the maintenance master); see the Retro section at the end.

2026-11-25 (night) — Format No. (operator: "ek aur tab format number ke name se jisme saare
sheets rahenge control board ke aur hourly sheet bhi … format number ke input … edit save
delete … by default input me FORMAT NO.:- rahega"); see the Format No. section at the end.

2026-11-25 (later; operator: "track record me Loop Pipe zone me teeno lines ke liye double
input … ek line pe 2 cycle time aur 2 target … edit save ke sath delete button bhi"):
  * Lines of a TWO_PAIR_ZONES zone (Loop Pipe) keep a second pair, cycle_time2 /
    target2 (columns on mes_std_track_record and its _hist; added by the deploy's
    migration, lock_timeout 3 s).  The rows say `pairs` (1 or 2); the Track Record
    Sheet shows "a / b sec." and draws one target line per target.
  * DELETE /track-record/{line_id} clears a line's values (delete password; the old
    row is kept in mes_deleted_items, kind "std-track-record").  It is a dated change
    like any save, so past months keep the values they had.

2026-12-01 — Track Record REMARK (operator: "target ke side me ek aur column remark ka, jisme mai kuchh
likhoon toh track record sheet me target ki red line ke right side end par chhote se box me"): remark /
remark2 (one per target; Loop Pipe has two), dated with the values (a past month never shows a remark
written later: remarks do not reach back like a first number does).  Columns added by the deploy.

2026-12-01 — Line Groups (operator): a zone's lines in groups; an operator put on a line of their
own group needs no Change Information Note, another group or another zone does.  Dated by
production day; see the Line Groups section at the end.
"""
from __future__ import annotations

import base64
import re
import secrets
from datetime import date as _date, datetime, time as _time, timedelta
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from ddl_once import once
from routers.page_lock import require_unlock

# 26-Nov-2026: saves and deletes need the Standard Data unlock token while its
# page password is set (routers/page_lock.py; Settings → Standard Data password).
_STD_LOCK = require_unlock("standard-data")

router = APIRouter(prefix="/api/standard-data", tags=["standard-data"])


@once
def _ensure_table(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_track_record (
                     line_id     INTEGER PRIMARY KEY,
                     cycle_time  NUMERIC(10,2),
                     target      NUMERIC(10,2),
                     cycle_time2 NUMERIC(10,2),
                     target2     NUMERIC(10,2),
                     remark      TEXT,
                     remark2     TEXT,
                     updated_by  TEXT,
                     updated_at  TIMESTAMPTZ NOT NULL DEFAULT now())""")


# ── dated values (2026-11-22) ─────────────────────────────────────────────
IST = ZoneInfo("Asia/Kolkata")
_BEFORE = datetime(1970, 1, 1, tzinfo=IST)          # "always, before the first change"
MONTH_RE = r"^\d{4}-(0[1-9]|1[0-2])$"
# 2026-11-25: lines of these zones keep two cycle times + two targets (Loop Pipe 1-3)
TWO_PAIR_ZONES = {"LOOP_PIPE"}
FIELDS = ("cycle_time", "target", "cycle_time2", "target2")
# 2026-12-01: a remark per target, shown at the right end of its red line on the Track Record Sheet
REMARKS = ("remark", "remark2")
ALL_FIELDS = FIELDS + REMARKS
REMARK_MAX = 60
_LABEL = {"cycle_time": "Cycle time", "target": "Target", "cycle_time2": "Cycle time 2", "target2": "Target 2",
          "remark": "Remark", "remark2": "Remark 2"}


def pairs_of(zone_name, line_code=None) -> int:
    """2026-12-23: + the two-model lines (routers/track_record.SPLIT_LINES: pair 1 = OTR, pair 2 = INR)."""
    from routers.track_record import SPLIT_LINES
    if str(line_code or "").strip().upper() in SPLIT_LINES:
        return 2
    return 2 if str(zone_name or "").strip().upper() in TWO_PAIR_ZONES else 1


def pair_labels(line_code):
    """["OTR", "INR"] for a two-model line (its two inputs are named so), else None (Loop Pipe: 1 and 2)."""
    from routers.track_record import SPLIT_LINES
    p = SPLIT_LINES.get(str(line_code or "").strip().upper())
    return list(p) if p else None


@once
def _ensure_hist(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_track_record_hist (
                     id          BIGSERIAL PRIMARY KEY,
                     line_id     INTEGER NOT NULL,
                     cycle_time  NUMERIC(10,2),
                     target      NUMERIC(10,2),
                     cycle_time2 NUMERIC(10,2),
                     target2     NUMERIC(10,2),
                     remark      TEXT,
                     remark2     TEXT,
                     valid_from  TIMESTAMPTZ NOT NULL,
                     by_name     TEXT,
                     at          TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_mes_std_tr_hist_line ON mes_std_track_record_hist (line_id, valid_from)")


def _exists(cur, table: str) -> bool:
    """Read paths never run DDL (lock convoy lesson): a missing table = no history."""
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (table,))
    r = cur.fetchone()
    return bool(r["ok"] if isinstance(r, dict) else r[0])


def as_ist(t: datetime) -> datetime:
    return t.replace(tzinfo=IST) if t.tzinfo is None else t


def month_end(month: str) -> datetime:
    """The end of a production month: the 1st of the next month, 08:30 (08:30 -> 08:30 rule)."""
    y, m = int(month[:4]), int(month[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return datetime(y, m, 1, 8, 30, tzinfo=IST)


def day_end(d: _date) -> datetime:
    """The end of production day d: the next day, 08:30."""
    return datetime.combine(d + timedelta(days=1), _time(8, 30), tzinfo=IST)


def _pick(rows: list, at: datetime, field: str):
    """A field's value at `at` from a line's history rows (oldest first): the last
    row in force then; when that is empty (never set) the first value set later
    reaches back (a first fill, not a change).  A remark never reaches back."""
    val, seen = None, False
    for r in rows:
        if r["valid_from"] <= at:
            val, seen = r.get(field), True
    if val is None and field not in REMARKS:
        for r in rows:
            if r[field] is not None and (not seen or r["valid_from"] > at):
                return r[field]
    return val


def _hist_rows(cur, line_ids=None) -> dict:
    """{line_id: [history rows, oldest first]} (empty when there is no history yet)."""
    if not _exists(cur, "mes_std_track_record_hist"):
        return {}
    if line_ids is None:
        cur.execute("""SELECT line_id, cycle_time, target, cycle_time2, target2, remark, remark2, valid_from
                         FROM mes_std_track_record_hist ORDER BY line_id, valid_from, id""")
    else:
        cur.execute("""SELECT line_id, cycle_time, target, cycle_time2, target2, remark, remark2, valid_from
                         FROM mes_std_track_record_hist
                        WHERE line_id = ANY(%s) ORDER BY line_id, valid_from, id""", (list(line_ids),))
    out = {}
    for r in cur.fetchall():
        r = dict(r) if isinstance(r, dict) else dict(zip(("line_id",) + ALL_FIELDS + ("valid_from",), r))
        out.setdefault(r["line_id"], []).append(r)
    return out


def track_record_at(cur, line_id: int, at: datetime) -> dict:
    """{cycle_time, target, cycle_time2, target2, remark, remark2} of a line in force at
    `at` (a line with no history yet: its current values, which then held all along)."""
    at = as_ist(at)
    rows = _hist_rows(cur, [line_id]).get(line_id)
    if rows:
        return {f: _pick(rows, at, f) for f in ALL_FIELDS}
    cur.execute("SELECT cycle_time, target, cycle_time2, target2, remark, remark2 FROM mes_std_track_record WHERE line_id = %s",
                (line_id,))
    r = cur.fetchone() or {}
    if not isinstance(r, dict):
        r = dict(zip(ALL_FIELDS, r)) if r else {}
    return {f: r.get(f) for f in ALL_FIELDS}


def wc_at(cur, line_id: int, at: datetime, current: Optional[str]) -> str:
    """A line's work-centre code in force at `at`, from mes_std_wc_log: the value
    before the first change made after `at` (no change since: the current code).
    A first code (there was none) reaches back."""
    if not _exists(cur, "mes_std_wc_log"):
        return (current or "").strip()
    cur.execute("""SELECT old_wc, new_wc FROM mes_std_wc_log WHERE line_id = %s AND at > %s
                    ORDER BY at, id LIMIT 1""", (line_id, as_ist(at)))
    r = cur.fetchone()
    if not r:
        return (current or "").strip()
    old, new = (r["old_wc"], r["new_wc"]) if isinstance(r, dict) else (r[0], r[1])
    return (old or "").strip() or (new or "").strip() or (current or "").strip()


def _n(v):
    return None if v is None else Decimal(str(v)).quantize(Decimal("0.01"))


def _t(v):
    """A remark as stored: spaces tidied, empty = None."""
    v = re.sub(r"\s+", " ", str(v or "")).strip()
    return v or None


class TrackRecordIn(BaseModel):
    cycle_time: Optional[float] = None
    target: Optional[float] = None
    cycle_time2: Optional[float] = None       # 2026-11-25: TWO_PAIR_ZONES lines only
    target2: Optional[float] = None
    remark: Optional[str] = None              # 2026-12-01: shown at the right end of the red target line
    remark2: Optional[str] = None


def _row(r: dict) -> dict:
    num = lambda v: float(v) if isinstance(v, Decimal) else v
    out = {"line_id": r["line_id"], "line_name": r.get("line_name"), "line_code": r.get("line_code"),
           "zone_name": r.get("zone_name"), "pairs": pairs_of(r.get("zone_name"), r.get("line_code")),
           "pair_labels": pair_labels(r.get("line_code")),
           "updated_by": r.get("updated_by"),
           "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None}
    for f in FIELDS:
        out[f] = num(r.get(f))
    for f in REMARKS:
        out[f] = _t(r.get(f))
    return out


@router.get("/track-record")
def list_track_record(month: Optional[str] = Query(None, pattern=MONTH_RE), user=Depends(get_current_user)):
    """Every active line with its saved Track Record values (null when not set).
    ?month=YYYY-MM (2026-11-22): the values in force for that month (its end),
    so a past month keeps the values it had; no month = the current values."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_table(cur)
        _ensure_hist(cur)
        conn.commit()
        cur.execute("""SELECT l.id AS line_id, l.line_name, l.line_code, z.zone_name,
                              t.cycle_time, t.target, t.cycle_time2, t.target2, t.remark, t.remark2,
                              t.updated_by, t.updated_at
                         FROM mes_lines l
                         LEFT JOIN mes_zones z ON z.id = l.zone_id
                         LEFT JOIN mes_std_track_record t ON t.line_id = l.id
                        WHERE COALESCE(l.is_active, TRUE)
                        ORDER BY z.zone_name NULLS LAST, l.line_name""")
        rows = [dict(r) for r in cur.fetchall()]
        if month:
            at, hist = month_end(month), _hist_rows(cur)
            for r in rows:
                h = hist.get(r["line_id"])
                if h:
                    for f in ALL_FIELDS:
                        r[f] = _pick(h, at, f)
        # 2026-12-23: a two-model line (YWD_SS) has two Track Record Sheets from routers/track_record.SPLIT_FROM —
        # "split" names them (the sheet's LINE NAME dropdown lists both); before that one sheet, no second pair shown
        from routers.track_record import split_parts
        out = []
        for r in rows:
            o = _row(r)
            if o.get("pair_labels"):
                sp = split_parts(r.get("line_code"), month)
                if sp:
                    o["split"] = list(sp)
                elif month:
                    o["cycle_time2"] = o["target2"] = o["remark2"] = None
            out.append(o)
        return out


def _write_values(cur, line_id: int, new: dict, who) -> dict:
    """Store a line's values (missing keys = empty) as a DATED change (2026-11-22):
    what the line had until now is recorded first (once), so past months keep it.
    Caller holds the transaction and commits."""
    cur.execute("SELECT cycle_time, target, cycle_time2, target2, remark, remark2, updated_by, updated_at "
                "FROM mes_std_track_record WHERE line_id = %s FOR UPDATE", (line_id,))
    old = cur.fetchone()
    newn = {f: _n(new.get(f)) for f in FIELDS}
    newn.update({f: _t(new.get(f)) for f in REMARKS})
    if not (old and all(_n(old[f]) == newn[f] for f in FIELDS) and all(_t(old[f]) == newn[f] for f in REMARKS)):
        cur.execute("SELECT 1 FROM mes_std_track_record_hist WHERE line_id = %s LIMIT 1", (line_id,))
        if not cur.fetchone() and old and any(old[f] is not None for f in ALL_FIELDS):
            cur.execute("""INSERT INTO mes_std_track_record_hist
                                  (line_id, cycle_time, target, cycle_time2, target2, remark, remark2, valid_from, by_name, at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()))""",
                        (line_id, old["cycle_time"], old["target"], old["cycle_time2"], old["target2"],
                         old["remark"], old["remark2"], _BEFORE, old["updated_by"], old["updated_at"]))
        cur.execute("""INSERT INTO mes_std_track_record_hist
                              (line_id, cycle_time, target, cycle_time2, target2, remark, remark2, valid_from, by_name)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, now(), %s)""",
                    (line_id, newn["cycle_time"], newn["target"], newn["cycle_time2"], newn["target2"],
                     newn["remark"], newn["remark2"], who))
    cur.execute("""INSERT INTO mes_std_track_record (line_id, cycle_time, target, cycle_time2, target2,
                                                     remark, remark2, updated_by, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                   ON CONFLICT (line_id) DO UPDATE SET cycle_time = EXCLUDED.cycle_time,
                          target = EXCLUDED.target, cycle_time2 = EXCLUDED.cycle_time2,
                          target2 = EXCLUDED.target2, remark = EXCLUDED.remark, remark2 = EXCLUDED.remark2,
                          updated_by = EXCLUDED.updated_by, updated_at = now()
                   RETURNING line_id, cycle_time, target, cycle_time2, target2, remark, remark2, updated_by, updated_at""",
                (line_id, new.get("cycle_time"), new.get("target"), new.get("cycle_time2"), new.get("target2"),
                 newn["remark"], newn["remark2"], who))
    return dict(cur.fetchone())


def _line_zone(cur, line_id: int) -> dict:
    cur.execute("""SELECT l.line_name, l.line_code, z.zone_name FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE l.id = %s""", (line_id,))
    r = cur.fetchone()
    if not r:
        raise HTTPException(404, "Line not found")
    return dict(r)


# 2026-12-22: {line_id:int} -- a plain {line_id} also caught /track-record/admin-day (routers/track_record.py, the
# Control Board admin edit / delete of a shift's day), which then failed with "Standard Data is locked"
@router.put("/track-record/{line_id:int}")
def save_track_record(line_id: int, body: TrackRecordIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    vals = {f: getattr(body, f) for f in FIELDS}
    for f, v in vals.items():
        if v is not None and not (0 <= v < 100000):
            raise HTTPException(400, f"{_LABEL[f]} must be between 0 and 99999 sec.")
    for f in REMARKS:
        vals[f] = _t(getattr(body, f))
        if vals[f] and len(vals[f]) > REMARK_MAX:
            raise HTTPException(400, f"{_LABEL[f]}: {REMARK_MAX} characters at most")
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_table(cur)
        _ensure_hist(cur)
        conn.commit()                         # the tables exist before anything can roll back
        cur.execute("SET LOCAL lock_timeout = '3s'")
        ln = _line_zone(cur, line_id)
        if pairs_of(ln["zone_name"], ln.get("line_code")) < 2:     # one pair only: a second pair is never stored
            vals["cycle_time2"] = vals["target2"] = vals["remark2"] = None
        row = _write_values(cur, line_id, vals, who)
        conn.commit()
    return {"ok": True, **_row({**row, **ln})}


@router.delete("/track-record/{line_id:int}")
def delete_track_record(line_id: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Clear a line's cycle time(s) and target(s) (the line stays).  Delete password
    (DeleteGuard); the old row is kept in mes_deleted_items, and the change is dated,
    so past months keep the values they had."""
    from routers import delete_guard as dg
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_table(cur)
        _ensure_hist(cur)
        conn.commit()
        cur.execute("SET LOCAL lock_timeout = '3s'")
        ln = _line_zone(cur, line_id)
        cur.execute("SELECT * FROM mes_std_track_record WHERE line_id = %s FOR UPDATE", (line_id,))
        old = cur.fetchone()
        if not old or all(old.get(f) is None for f in ALL_FIELDS):
            raise HTTPException(404, f"{ln['line_name']} has no cycle time / target to delete")
        bid = dg.trash(cur, "std-track-record", {"line_id": line_id}, {**dict(old), **ln}, who)
        row = _write_values(cur, line_id, {}, who)
        conn.commit()
    return {"ok": True, **_row({**row, **ln}), "backup_id": bid}


# ════════════════════════════════════════════════════════════════════
#  Work Centre  (line → work-centre code, in mes_lines.peff_wc)
# ════════════════════════════════════════════════════════════════════
WC_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,15}$")          # fits mes_lines.peff_wc VARCHAR(16)


@once
def _ensure_wc_log(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_wc_log (
                     id       BIGSERIAL PRIMARY KEY,
                     line_id  INTEGER NOT NULL,
                     old_wc   VARCHAR(16),
                     new_wc   VARCHAR(16),
                     by_name  TEXT,
                     at       TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_mes_std_wc_log_line ON mes_std_wc_log (line_id, at)")


def wc_log(cur, line_id: int, old: Optional[str], new: Optional[str], who: Optional[str]) -> None:
    """One history row per change (also used by the PEFF Work Center page)."""
    _ensure_wc_log(cur)
    cur.execute("INSERT INTO mes_std_wc_log (line_id, old_wc, new_wc, by_name) VALUES (%s, %s, %s, %s)",
                (line_id, old, new, who))


def wc_choices(used=()) -> list:
    from routers.peff import WC_CHOICES
    return list(WC_CHOICES) + sorted({c for c in used if c and c not in WC_CHOICES})


@router.get("/work-center")
def list_work_center(user=Depends(get_current_user)):
    """Lines that have a work centre, the active lines that have none yet (for
    "Add line"), and the known codes (for the input's suggestions)."""
    from routers.peff import _ensure_wc_col
    _ensure_wc_col()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        try:
            _ensure_wc_log(cur)
            conn.commit()
        except Exception:
            conn.rollback()
        cur.execute("SELECT to_regclass('mes_std_wc_log') IS NOT NULL AS ok")
        has_log = bool((cur.fetchone() or {}).get("ok"))
        last = ("""LEFT JOIN LATERAL (SELECT by_name, at FROM mes_std_wc_log w
                                       WHERE w.line_id = l.id ORDER BY at DESC LIMIT 1) g ON TRUE"""
                if has_log else "LEFT JOIN (SELECT NULL::text AS by_name, NULL::timestamptz AS at) g ON TRUE")
        cur.execute(f"""SELECT l.id AS line_id, l.line_name, z.zone_name,
                               NULLIF(TRIM(l.peff_wc), '') AS work_center, g.by_name, g.at
                          FROM mes_lines l
                          LEFT JOIN mes_zones z ON z.id = l.zone_id
                          {last}
                         WHERE COALESCE(l.is_active, TRUE)
                         ORDER BY z.zone_name NULLS LAST, l.line_name""")
        all_rows = cur.fetchall()
    out = lambda r: {"line_id": r["line_id"], "line_name": r["line_name"], "zone_name": r.get("zone_name"),
                     "work_center": r.get("work_center"), "updated_by": r.get("by_name"),
                     "updated_at": r["at"].isoformat() if r.get("at") else None}
    rows = [out(r) for r in all_rows if r.get("work_center")]
    free = [out(r) for r in all_rows if not r.get("work_center")]
    return {"rows": rows, "lines_free": free, "choices": wc_choices(r["work_center"] for r in rows)}


class WorkCenterIn(BaseModel):
    work_center: str


def _set_wc(line_id: int, wc: Optional[str], user) -> dict:
    from routers.peff import _ensure_wc_col
    _ensure_wc_col()
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT line_name, NULLIF(TRIM(peff_wc), '') AS wc FROM mes_lines WHERE id = %s", (line_id,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Line not found")
        old = r.get("wc")
        cur.execute("UPDATE mes_lines SET peff_wc = %s WHERE id = %s", (wc, line_id))
        if old != wc:
            wc_log(cur, line_id, old, wc, who)
        conn.commit()
    return {"ok": True, "line_id": line_id, "line_name": r["line_name"], "work_center": wc,
            "old": old, "updated_by": who}


@router.put("/work-center/{line_id}")
def save_work_center(line_id: int, body: WorkCenterIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Set or change a line's work-centre code (Edit, and Add line)."""
    wc = (body.work_center or "").strip().upper()
    if not WC_RE.match(wc):
        raise HTTPException(400, "Work centre code: 2-16 letters / digits (e.g. Q31S01)")
    return _set_wc(line_id, wc, user)


@router.delete("/work-center/{line_id}")
def delete_work_center(line_id: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Remove a line's work-centre code (the line itself is not touched)."""
    return _set_wc(line_id, None, user)


# ════════════════════════════════════════════════════════════════════
#  Retro  (machine → parameters + specification)   2026-11-25
# ════════════════════════════════════════════════════════════════════
# Operator (25-Nov): "Standard data me ek naya tab Retro ke name se — M/C No.,
# M/C Name, Parameter, Specification; machine number maintenance machine se
# pick, machine name auto; ek machine ke bahut saare parameters (Add parameter),
# edit aur delete bhi".
#   * One row per (machine_no, parameter).  machine_no is the key and must be in
#     the maintenance master (maint_master, read-only); name / line / zone are
#     read from the master when shown, so they follow its renames (the copy
#     kept in the row is only a fallback for a machine that left the master).
#   * Every add / edit / delete is logged in mes_std_retro_log (old -> new, who,
#     when), so the values in force at any past moment can be read back.
#   * DELETE -> the delete password (DeleteGuard); the row is kept in
#     mes_deleted_items first (kind "std-retro").
#   * Operator (25-Nov, later): everything in CAPITALS, and the breakdown slip's
#     Retro check sheet fills its "SPEC. (PROCESS & PRODUCT)" rows from here for
#     the slip's machine number (routers/bd_retro.py, retro_specs below).
_RETRO_MAX = 200


@once
def _ensure_retro(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_retro_params (
                     id            BIGSERIAL PRIMARY KEY,
                     machine_no    TEXT NOT NULL,
                     machine_name  TEXT,
                     line_name     TEXT,
                     zone_name     TEXT,
                     parameter     TEXT NOT NULL,
                     specification TEXT NOT NULL,
                     variant       TEXT,
                     created_by    TEXT,
                     created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                     updated_by    TEXT,
                     updated_at    TIMESTAMPTZ NOT NULL DEFAULT now())""")
    if _has_retro_variant(cur):               # 25-Dec: one parameter name per machine AND model set
        cur.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_mes_std_retro_param_v
                         ON mes_std_retro_params (machine_no, COALESCE(variant, ''), upper(parameter))""")
    else:
        cur.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_mes_std_retro_param
                         ON mes_std_retro_params (machine_no, upper(parameter))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_retro_log (
                     id                BIGSERIAL PRIMARY KEY,
                     param_id          BIGINT,
                     machine_no        TEXT,
                     action            TEXT NOT NULL,
                     old_parameter     TEXT,
                     old_specification TEXT,
                     new_parameter     TEXT,
                     new_specification TEXT,
                     by_name           TEXT,
                     at                TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_mes_std_retro_log_mc ON mes_std_retro_log (machine_no, at)")


def _retro_txt(v, what: str, upper: bool = True) -> str:
    # 2026-12-19 (operator: "Specifications me lower case font bhi allow kar de"): the
    # Specification is kept as typed (0.30 ~ 0.35 MPa); the Parameter stays in CAPITALS.
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    if upper:
        s = s.upper()
    if not s:
        raise HTTPException(400, f"{what} is empty")
    if len(s) > _RETRO_MAX:
        raise HTTPException(400, f"{what}: at most {_RETRO_MAX} characters")
    return s


def _retro_master() -> dict:
    """machine_no -> master row (cached 60 s in maint_master; read-only)."""
    import maint_master
    return {r["machine_no"]: r for r in maint_master.active() if r.get("machine_no")}


def _retro_out(r: dict, master: Optional[dict]) -> dict:
    m = (master or {}).get(r["machine_no"])
    return {"id": r["id"], "machine_no": r["machine_no"],
            "machine_name": (m or {}).get("machine_name") or r.get("machine_name"),
            "line_name": (m or {}).get("line_name") or r.get("line_name"),
            "zone_name": (m or {}).get("zone_name") or r.get("zone_name"),
            "in_master": bool(m) if master is not None else None,
            "parameter": r["parameter"], "specification": r["specification"],
            "before_mode": r.get("before_mode"), "value_mode": r.get("value_mode"),
            "sort_order": r.get("sort_order"), "variant": r.get("variant"),
            "updated_by": r.get("updated_by"),
            "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None}


# 2026-12-05 (operator): per parameter, how the retro sheet's OBSERVATION boxes are
# filled ("before ke liye by default - rahega ya OK/NG, kisme only numeric value
# rahegi and kisme text").  NULL = Auto: from the specification as before (a measured
# value -> "-" / numbers, a visual check -> OK / NG; bd_retro._num_spec).
#   before_mode: "dash" = the three BEFORE boxes start with "-";  "okng" = picked OK / NG;
#                "number" = numbers only, no "-" (operator, 5-Dec evening)
#   value_mode:  "number" = numbers only;  "text" = any text;
#                "okng" = AFTER picked OK / NG, END typed
RETRO_BEFORE_MODES = ("dash", "okng", "number")
RETRO_VALUE_MODES = ("number", "text", "okng")
_retro_mode_cols = False


def _has_retro_modes(cur) -> bool:
    """The two mode columns exist (added on the first mode change; read paths never run DDL)."""
    global _retro_mode_cols
    if not _retro_mode_cols:
        cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                        WHERE table_name = 'mes_std_retro_params' AND column_name IN ('before_mode', 'value_mode')""")
        r = cur.fetchone()
        _retro_mode_cols = (r["n"] if isinstance(r, dict) else r[0]) == 2
    return _retro_mode_cols


def _ensure_retro_modes(cur, conn) -> None:
    if _has_retro_modes(cur):
        return
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("ALTER TABLE mes_std_retro_params ADD COLUMN IF NOT EXISTS before_mode TEXT, "
                "ADD COLUMN IF NOT EXISTS value_mode TEXT")
    conn.commit()
    global _retro_mode_cols
    _retro_mode_cols = True


# 2026-12-07 (operator: "parameter ko move karne ka option … requirements ke according sequence change"):
# a machine's parameters can be moved up / down.  sort_order (added on the first move, like the mode
# columns) holds the position; NULL = never moved = entry order (id), and a parameter added later lands at
# the end.  The list and the retro sheet's SPEC rows (retro_specs) follow it; a sheet already saved keeps
# the rows it saved (bd_retro auto_specs).
_retro_sort_col = False


def _has_retro_sort(cur) -> bool:
    global _retro_sort_col
    if not _retro_sort_col:
        cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                        WHERE table_name = 'mes_std_retro_params' AND column_name = 'sort_order'""")
        r = cur.fetchone()
        _retro_sort_col = (r["n"] if isinstance(r, dict) else r[0]) == 1
    return _retro_sort_col


def _ensure_retro_sort(cur, conn) -> None:
    if _has_retro_sort(cur):
        return
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("ALTER TABLE mes_std_retro_params ADD COLUMN IF NOT EXISTS sort_order INTEGER")
    conn.commit()
    global _retro_sort_col
    _retro_sort_col = True


def _retro_pos(r) -> tuple:
    """A parameter's place within its machine: moved ones by sort_order, the rest after them by id."""
    so = r.get("sort_order") if isinstance(r, dict) else None
    return (so is None, so or 0, r["id"])


# 2026-12-25 (operator: "sub assy zone me 4 way ync and 6 way yra ke liye otr and inr ke liye alag se bana de and
# parameter ko dono ke liye fill kar dena and jab breakdown ho toh model ke according hi parameter reflect hone
# chahiye retro sheet me") — the machines of these lines keep one parameter set per model group.  variant
# (column added by the 25-Dec migration, retrovar_1225/migrate.py; read paths never run DDL) = "OTR" / "INR";
# NULL = every model (all other lines).  Standard Data shows each set as its own line chip ("SA_4W_YNC · OTR"); the
# breakdown slip's retro sheet takes the set of the slip's model (bd_retro._slip_variant: the slip's model text,
# else the line's MES model at the breakdown).  A sheet already saved keeps the rows it saved.
RETRO_VARIANT_LINES = {"SA_4W_YNC": ("OTR", "INR"), "SA_6W_YRA": ("OTR", "INR")}
_retro_variant_col = False


def _has_retro_variant(cur) -> bool:
    global _retro_variant_col
    if not _retro_variant_col:
        cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                        WHERE table_name = 'mes_std_retro_params' AND column_name = 'variant'""")
        r = cur.fetchone()
        _retro_variant_col = (r["n"] if isinstance(r, dict) else r[0]) == 1
    return _retro_variant_col


def retro_variant_of(text) -> Optional[str]:
    """A model text -> "INR" / "OTR" (4WAY INNER, 6 WAY OTR LH, OUTER LH, 6_WAY_INR_RH ...); None = not clear."""
    t = str(text or "").upper()
    inr = bool(re.search(r"INR|INNER|\bIN\b", t))
    otr = bool(re.search(r"OTR|OUTER|OUTTER|\bOUT\b", t))
    return "INR" if inr and not otr else "OTR" if otr and not inr else None


def _variant_in(line_name, variant) -> Optional[str]:
    """The model set a new parameter goes to: required (and one of the line's sets) on a split line, else none."""
    sets = RETRO_VARIANT_LINES.get(str(line_name or "").strip().upper())
    v = str(variant or "").strip().upper() or None
    if not sets:
        if v:
            raise HTTPException(400, f"{line_name} has one parameter set for every model")
        return None
    if v not in sets:
        raise HTTPException(400, f"{line_name}: pick the model set ({' / '.join(sets)})")
    return v


def _retro_log(cur, pid, mno, action, old, new, who, variant=None) -> None:
    if variant and _has_retro_variant(cur):    # the migration adds the log column with the params column
        cur.execute("""INSERT INTO mes_std_retro_log (param_id, machine_no, action, old_parameter, old_specification,
                                                      new_parameter, new_specification, by_name, variant)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (pid, mno, action, (old or {}).get("parameter"), (old or {}).get("specification"),
                     (new or {}).get("parameter"), (new or {}).get("specification"), who, variant))
        return
    cur.execute("""INSERT INTO mes_std_retro_log (param_id, machine_no, action, old_parameter, old_specification,
                                                  new_parameter, new_specification, by_name)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (pid, mno, action, (old or {}).get("parameter"), (old or {}).get("specification"),
                 (new or {}).get("parameter"), (new or {}).get("specification"), who))


@router.get("/retro")
def list_retro(user=Depends(get_current_user)):
    """Every machine's retro parameters, sorted zone → line → machine → entry order."""
    try:
        master, master_ok = _retro_master(), True
    except Exception:                      # master unreachable: show the stored names
        master, master_ok = None, False
    with get_conn() as conn:
        cur = dict_cursor(conn)
        rows, has_v = [], False
        if _exists(cur, "mes_std_retro_params"):        # read path never runs DDL
            cur.execute("SELECT * FROM mes_std_retro_params ORDER BY id")
            rows = [_retro_out(r, master) for r in cur.fetchall()]
            has_v = _has_retro_variant(cur)
    def _vpos(r):
        sets = RETRO_VARIANT_LINES.get(str(r["line_name"] or "").upper()) or ()
        v = r.get("variant")
        return (sets.index(v) if v in sets else len(sets)) if v else -1
    rows.sort(key=lambda r: (r["zone_name"] or "~", r["line_name"] or "~", _vpos(r), r["machine_no"], *_retro_pos(r)))
    return {"rows": rows, "master_ok": master_ok,
            "variant_lines": {k: list(v) for k, v in RETRO_VARIANT_LINES.items()} if has_v else {}}


class RetroItem(BaseModel):
    parameter: str
    specification: str


class RetroAddIn(BaseModel):
    machine_no: str
    items: list[RetroItem]
    variant: Optional[str] = None             # 25-Dec: "OTR" / "INR" on a split line (RETRO_VARIANT_LINES)


@router.post("/retro")
def add_retro(body: RetroAddIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Add one or more parameters to a machine (picked from the maintenance master)."""
    master = _retro_master()
    mno = body.machine_no or ""
    if mno not in master:                     # exact number first (master numbers may hold spaces)
        mno = mno.strip()
    m = master.get(mno)
    if not m:
        raise HTTPException(400, f"Machine {mno or '(none)'} is not in the maintenance master")
    items = [(_retro_txt(i.parameter, "Parameter"), _retro_txt(i.specification, "Specification", upper=False)) for i in body.items]
    if not items:
        raise HTTPException(400, "Add at least one parameter")
    seen = set()
    for p, _s in items:
        if p.upper() in seen:
            raise HTTPException(400, f"Parameter '{p}' is entered twice")
        seen.add(p.upper())
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_retro(cur)
        conn.commit()                         # the tables exist before anything can roll back
        has_v = _has_retro_variant(cur)
        var = _variant_in(m.get("line_name"), body.variant) if has_v else None     # 25-Dec
        tag = f"{mno} ({var})" if var else mno
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT parameter FROM mes_std_retro_params WHERE machine_no = %s AND upper(parameter) = ANY(%s)"
                    + (" AND COALESCE(variant, '') = %s" if has_v else ""),
                    (mno, list(seen), var or "") if has_v else (mno, list(seen)))
        dup = [r["parameter"] for r in cur.fetchall()]
        if dup:
            raise HTTPException(409, f"{tag} already has: {', '.join(dup)}")
        out = []
        for p, s in items:
            if has_v:
                cur.execute("""INSERT INTO mes_std_retro_params (machine_no, machine_name, line_name, zone_name,
                                                                 parameter, specification, created_by, updated_by, variant)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                            (mno, m.get("machine_name"), m.get("line_name"), m.get("zone_name"), p, s, who, who, var))
            else:
                cur.execute("""INSERT INTO mes_std_retro_params (machine_no, machine_name, line_name, zone_name,
                                                                 parameter, specification, created_by, updated_by)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                            (mno, m.get("machine_name"), m.get("line_name"), m.get("zone_name"), p, s, who, who))
            r = cur.fetchone()
            _retro_log(cur, r["id"], mno, "add", None, r, who, var)
            out.append(r)
        conn.commit()
    return {"ok": True, "rows": [_retro_out(r, {mno: m}) for r in out]}


@router.put("/retro/{pid}")
def edit_retro(pid: int, body: RetroItem, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Change a parameter's name and / or specification."""
    p, s = _retro_txt(body.parameter, "Parameter"), _retro_txt(body.specification, "Specification", upper=False)
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_retro_params"):
            raise HTTPException(404, "Parameter not found")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_std_retro_params WHERE id = %s FOR UPDATE", (pid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Parameter not found")
        if (old["parameter"], old["specification"]) == (p, s):
            return {"ok": True, "changed": False, "row": _retro_out(old, None)}
        var = old.get("variant")              # 25-Dec: a name is unique within the machine's model set
        cur.execute("SELECT 1 FROM mes_std_retro_params WHERE machine_no = %s AND upper(parameter) = upper(%s) AND id <> %s"
                    + (" AND COALESCE(variant, '') = %s" if "variant" in old else ""),
                    (old["machine_no"], p, pid, var or "") if "variant" in old else (old["machine_no"], p, pid))
        if cur.fetchone():
            raise HTTPException(409, f"{old['machine_no']}{f' ({var})' if var else ''} already has a parameter '{p}'")
        cur.execute("""UPDATE mes_std_retro_params SET parameter = %s, specification = %s,
                              updated_by = %s, updated_at = now() WHERE id = %s RETURNING *""", (p, s, who, pid))
        r = cur.fetchone()
        _retro_log(cur, pid, old["machine_no"], "edit", old, r, who, var)
        conn.commit()
    return {"ok": True, "changed": True, "row": _retro_out(r, None)}


class RetroModeIn(BaseModel):
    before: Optional[str] = None       # "auto" / None / "dash" / "okng" / "number"
    value: Optional[str] = None        # "auto" / None / "number" / "text" / "okng"


def _mode_txt(b, v) -> str:
    return f"BEFORE {(b or 'auto').upper()} · AFTER/END {(v or 'auto').upper()}"


@router.put("/retro/{pid}/mode")
def set_retro_mode(pid: int, body: RetroModeIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """How the retro sheet fills this parameter's BEFORE and AFTER / END boxes (Auto = from the spec)."""
    b = (body.before or "").strip().lower() or None
    v = (body.value or "").strip().lower() or None
    b = None if b == "auto" else b
    v = None if v == "auto" else v
    if b is not None and b not in RETRO_BEFORE_MODES:
        raise HTTPException(400, "BEFORE: Auto, -, OK / NG or Number")
    if v is not None and v not in RETRO_VALUE_MODES:
        raise HTTPException(400, "AFTER / END: Auto, Number, Text or OK / NG")
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_retro_params"):
            raise HTTPException(404, "Parameter not found")
        try:
            _ensure_retro_modes(cur, conn)
        except Exception as e:                # lock_timeout: the table is busy
            conn.rollback()
            raise HTTPException(503, f"Could not save just now, try again ({str(e)[:80]})")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_std_retro_params WHERE id = %s FOR UPDATE", (pid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Parameter not found")
        if (old.get("before_mode"), old.get("value_mode")) == (b, v):
            return {"ok": True, "changed": False, "row": _retro_out(old, None)}
        cur.execute("""UPDATE mes_std_retro_params SET before_mode = %s, value_mode = %s,
                              updated_by = %s, updated_at = now() WHERE id = %s RETURNING *""", (b, v, who, pid))
        r = cur.fetchone()
        _retro_log(cur, pid, old["machine_no"], "mode",
                   {"parameter": old["parameter"], "specification": _mode_txt(old.get("before_mode"), old.get("value_mode"))},
                   {"parameter": r["parameter"], "specification": _mode_txt(b, v)}, who, old.get("variant"))
        conn.commit()
    return {"ok": True, "changed": True, "row": _retro_out(r, None)}


class RetroMoveIn(BaseModel):
    dir: str                                  # "up" | "down"


@router.put("/retro/{pid}/move")
def move_retro(pid: int, body: RetroMoveIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """2026-12-07: move a parameter one place up or down within its machine (sets every place 1..n)."""
    d = (body.dir or "").strip().lower()
    if d not in ("up", "down"):
        raise HTTPException(400, "Move up or down")
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_retro_params"):
            raise HTTPException(404, "Parameter not found")
        try:
            _ensure_retro_sort(cur, conn)
        except Exception as e:                # lock_timeout: the table is busy
            conn.rollback()
            raise HTTPException(503, f"Could not move just now, try again ({str(e)[:80]})")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        has_v = _has_retro_variant(cur)
        cur.execute(f"SELECT id, machine_no, parameter{', variant' if has_v else ''} FROM mes_std_retro_params WHERE id = %s", (pid,))
        me = cur.fetchone()
        if not me:
            raise HTTPException(404, "Parameter not found")
        # 25-Dec: the places count within the machine's model set (OTR / INR), not across both
        cur.execute("""SELECT id, parameter, sort_order FROM mes_std_retro_params
                        WHERE machine_no = %s""" + (" AND COALESCE(variant, '') = %s" if has_v else "") + " FOR UPDATE",
                    (me["machine_no"], me.get("variant") or "") if has_v else (me["machine_no"],))
        lst = sorted(cur.fetchall(), key=_retro_pos)
        ids = [x["id"] for x in lst]
        i = ids.index(pid)
        j = i - 1 if d == "up" else i + 1
        if j < 0 or j >= len(ids):
            return {"ok": True, "changed": False, "order": ids}
        ids[i], ids[j] = ids[j], ids[i]
        cur_so = {x["id"]: x.get("sort_order") for x in lst}
        for n, x in enumerate(ids, 1):
            if cur_so.get(x) != n:
                cur.execute("UPDATE mes_std_retro_params SET sort_order = %s WHERE id = %s", (n, x))
        _retro_log(cur, pid, me["machine_no"], "move",
                   {"parameter": me["parameter"], "specification": f"POSITION {i + 1}"},
                   {"parameter": me["parameter"], "specification": f"POSITION {j + 1}"}, who, me.get("variant"))
        conn.commit()
    return {"ok": True, "changed": True, "order": ids}


@router.delete("/retro/{pid}")
def delete_retro(pid: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Remove one parameter (delete password; kept in mes_deleted_items)."""
    from routers import delete_guard as dg
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_retro_params"):
            raise HTTPException(404, "Parameter not found")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_std_retro_params WHERE id = %s FOR UPDATE", (pid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Parameter not found")
        bid = dg.trash(cur, "std-retro", {"id": pid, "machine_no": old["machine_no"]}, dict(old), who)
        cur.execute("DELETE FROM mes_std_retro_params WHERE id = %s", (pid,))
        _retro_log(cur, pid, old["machine_no"], "delete", old, None, who, old.get("variant"))
        conn.commit()
    return {"ok": True, "id": pid, "backup_id": bid}


def _variant_sql(cur, variant):
    """25-Dec: rows for every model plus the slip's model set (a split machine with no set known = every-model rows only)."""
    if not _has_retro_variant(cur):
        return "", ()
    return " AND (variant IS NULL OR variant = %s)", (str(variant or "").upper() or None,)


def retro_specs(cur, machine_no, variant=None) -> list:
    """The machine's retro parameters as the retro sheet's SPEC text
    ("PARAMETER : SPECIFICATION"), in the machine's order (Standard Data, moved up / down; else the
    order they were entered).  variant (25-Dec): the slip's model set on a split line ("OTR" / "INR").
    Read only: no table yet / no machine number = no rows."""
    mno = str(machine_no or "").strip()
    if not mno or not _exists(cur, "mes_std_retro_params"):
        return []
    order = "sort_order IS NULL, sort_order, id" if _has_retro_sort(cur) else "id"   # 2026-12-07: moved order
    vs, va = _variant_sql(cur, variant)
    cur.execute(f"""SELECT parameter, specification FROM mes_std_retro_params
                    WHERE machine_no = %s{vs} ORDER BY {order}""", (mno, *va))
    out = []
    for r in cur.fetchall():
        r = r if isinstance(r, dict) else {"parameter": r[0], "specification": r[1]}
        # 2026-12-19: the specification as typed (lowercase allowed), the parameter in CAPITALS
        out.append(f"{str(r['parameter'] or '').upper()} : {r['specification'] or ''}")
    return out


def _mode_key(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().upper()


def retro_modes(cur, machine_no, variant=None) -> dict:
    """2026-12-05: the machine's parameters that have a BEFORE / AFTER-END mode set,
    keyed by the SPEC text ("PARAMETER : SPECIFICATION") and by the parameter alone:
    {key: {"b": "dash"|"okng"|None, "v": "number"|"text"|"okng"|None}}.  Read only."""
    mno = str(machine_no or "").strip()
    if not mno or not _exists(cur, "mes_std_retro_params") or not _has_retro_modes(cur):
        return {}
    vs, va = _variant_sql(cur, variant)       # 25-Dec: the slip's model set only
    cur.execute(f"""SELECT parameter, specification, before_mode, value_mode FROM mes_std_retro_params
                    WHERE machine_no = %s AND (before_mode IS NOT NULL OR value_mode IS NOT NULL){vs}""", (mno, *va))
    out = {}
    for r in cur.fetchall():
        r = r if isinstance(r, dict) else dict(zip(("parameter", "specification", "before_mode", "value_mode"), r))
        m = {"b": r["before_mode"], "v": r["value_mode"]}
        out[_mode_key(f"{r['parameter']} : {r['specification']}")] = m
        out.setdefault(_mode_key(r["parameter"]), m)
    return out


# ════════════════════════════════════════════════════════════════════
#  Format No.  (sheet → its format number)   2026-11-25
# ════════════════════════════════════════════════════════════════════
# One format number per sheet: every Control Board sheet (Front 01-11, Back 12-14;
# sheets with two formats have one row per format) + the Change Information Note
# + the Hourly Sheet.  The text is kept as typed (the page starts it with
# "FORMAT NO.:-"); a value that is only that prefix counts as empty.  Every change
# is logged in mes_std_format_log (old -> new, who, when).  DELETE clears the value
# (delete password; backed up to mes_deleted_items, kind "std-format-no").
# Keys are stable: the Control Board sheet key (+ variant), so a sheet can read its
# own number later.  Nothing prints the numbers yet.
FORMAT_PREFIX = "FORMAT NO.:-"
_FORMAT_MAX = 100
FORMAT_SHEETS = [            # (key, group, sheet no., label) in Control Board order
    ("cb:layout-yamazumi", "Control Board · Front side", "01", "Layout / Yamazumi Chart"),
    ("cb:4m-change", "Control Board · Front side", "02", "4M Change Control Sheet"),
    ("cb:operator-visual", "Control Board · Front side", "03", "Operator Visualization Sheet"),
    ("cb:track-sheet", "Control Board · Front side", "04", "Track Record Sheet"),
    ("cb:annual-safety", "Control Board · Front side", "05", "Annual Safety Chart"),
    # 24-12-2026 (operator): the Recliner defect sheet row removed (one common sheet since 22-12), "(Standard)" dropped
    ("cb:defect-recording", "Control Board · Front side", "06", "Defect Recording Sheet"),
    ("cb:dwm-jkk-leader", "Control Board · Front side", "07", "DWM JKK Leader"),
    ("cb:manpower-alloc", "Control Board · Front side", "08", "Allocation of Manpower"),
    ("cb:skill-matrix", "Control Board · Front side", "09", "Skill Matrix"),
    ("cb:q-chart", "Control Board · Front side", "10", "Q Chart"),
    ("cb:abnormal-handling", "Control Board · Front side", "11", "Abnormal Handling Rule"),
    ("cb:5s-daily", "Control Board · Back side", "12", "5S Daily Check Sheet"),
    ("cb:std-work-monitor", "Control Board · Back side", "13", "Standard Work Monitoring Check Sheet"),
    ("cb:std-work-monitor:swct-daily", "Control Board · Back side", "13", "SWCT Daily Check Sheet"),
    ("cb:oits", "Control Board · Back side", "14", "OITS"),
    ("cb:change-info-note", "Control Board · other", "", "Change Information Note"),
    ("ojt", "Control Board · other", "", "On Job Training (OJT)"),          # 2026-11-26: CIN page → OJT
    ("hourly-sheet", "Hourly Sheet", "", "Hourly Sheet"),
]
_FORMAT_KEYS = {k for k, *_ in FORMAT_SHEETS}


@once
def _ensure_format(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_format_no (
                     sheet_key   TEXT PRIMARY KEY,
                     format_no   TEXT NOT NULL,
                     updated_by  TEXT,
                     updated_at  TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_format_log (
                     id         BIGSERIAL PRIMARY KEY,
                     sheet_key  TEXT NOT NULL,
                     old_value  TEXT,
                     new_value  TEXT,
                     by_name    TEXT,
                     at         TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_mes_std_format_log_key ON mes_std_format_log (sheet_key, at)")


def format_empty(v) -> bool:
    """True when nothing but the FORMAT NO.:- prefix (any case / spacing) was typed."""
    t = re.sub(r"\s+", " ", str(v or "")).strip()
    if t.upper().startswith(FORMAT_PREFIX):
        t = t[len(FORMAT_PREFIX):]
    return not t.strip(" :-")


def _format_key(key: str) -> str:
    if key not in _FORMAT_KEYS:
        raise HTTPException(404, "Unknown sheet")
    return key


@router.get("/format-no")
def list_format_no(user=Depends(get_current_user)):
    """Every sheet with its format number (null when not set).  Read path: no DDL."""
    saved = {}
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if _exists(cur, "mes_std_format_no"):
            cur.execute("SELECT sheet_key, format_no, updated_by, updated_at FROM mes_std_format_no")
            saved = {r["sheet_key"]: r for r in cur.fetchall()}
    rows = []
    for key, group, no, label in FORMAT_SHEETS:
        r = saved.get(key) or {}
        rows.append({"key": key, "group": group, "sheet_no": no, "label": label,
                     "format_no": r.get("format_no"), "updated_by": r.get("updated_by"),
                     "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None})
    return {"rows": rows, "prefix": FORMAT_PREFIX}


class FormatNoIn(BaseModel):
    format_no: str


def _format_set(key: str, value: Optional[str], user) -> dict:
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_format(cur)
        conn.commit()                         # the tables exist before anything can roll back
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_std_format_no WHERE sheet_key = %s FOR UPDATE", (key,))
        old = cur.fetchone()
        bid = None
        if value is None:
            if not old:
                raise HTTPException(404, "This sheet has no format number to delete")
            from routers import delete_guard as dg
            label = next(l for k, _g, _n, l in FORMAT_SHEETS if k == key)
            bid = dg.trash(cur, "std-format-no", {"sheet_key": key}, {**dict(old), "label": label}, who)
            cur.execute("DELETE FROM mes_std_format_no WHERE sheet_key = %s", (key,))
            row = {"format_no": None, "updated_by": who, "updated_at": None}
        else:
            if old and old["format_no"] == value:
                return {"ok": True, "changed": False, "key": key, "format_no": value,
                        "updated_by": old["updated_by"], "updated_at": old["updated_at"].isoformat()}
            cur.execute("""INSERT INTO mes_std_format_no (sheet_key, format_no, updated_by, updated_at)
                           VALUES (%s, %s, %s, now())
                           ON CONFLICT (sheet_key) DO UPDATE SET format_no = EXCLUDED.format_no,
                                  updated_by = EXCLUDED.updated_by, updated_at = now()
                           RETURNING format_no, updated_by, updated_at""", (key, value, who))
            row = dict(cur.fetchone())
        cur.execute("INSERT INTO mes_std_format_log (sheet_key, old_value, new_value, by_name) VALUES (%s, %s, %s, %s)",
                    (key, old["format_no"] if old else None, value, who))
        conn.commit()
    return {"ok": True, "changed": True, "key": key, "format_no": row["format_no"], "updated_by": row["updated_by"],
            "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
            **({"backup_id": bid} if bid else {})}


@router.put("/format-no/{key}")
def save_format_no(key: str, body: FormatNoIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Set or change a sheet's format number (Edit → Save)."""
    key = _format_key(key)
    v = re.sub(r"\s+", " ", body.format_no or "").strip()
    if format_empty(v):
        raise HTTPException(400, f"Type the format number after {FORMAT_PREFIX}")
    if len(v) > _FORMAT_MAX:
        raise HTTPException(400, f"Format number: at most {_FORMAT_MAX} characters")
    return _format_set(key, v, user)


@router.delete("/format-no/{key}")
def delete_format_no(key: str, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Clear a sheet's format number (delete password; kept in mes_deleted_items)."""
    return _format_set(_format_key(key), None, user)


# ── 2026-11-26 (operator): OJT per zone ─────────────────────────────────────
# "Standard data me ek aur tab OJT ke name se, jisme alag alag zone ki OJT rahegi, process wise
# detail … OJT me do process merge hote hai (rec zone: projection welding + round rec mag welding
# ek hi OJT) — training subject me dono process ka name".  One OJT = a zone, its process group
# (Shift Allocation process names: the master machine name, or the column's own name for a
# process without a machine — routers/ojt_records.proc_name) and the training details as typed
# (Hindi as written; never upper-cased).  One process belongs to one OJT of its zone.  It applies
# to that process on every line of the zone (operator's choice).  A Change Information Note for
# an operator put on such a process gets this OJT attached (ojt_records.attach_cin_ojts).
_OJT_DETAILS_MAX = 8000
# 2026-11-27 (operator): "Standard data me OJT tab me YRA line ka option alag se chahiye kyonki wo
# baki line se different hai, toh uske process alag se merge karne padenge".  A line can have its
# OWN OJTs (mes_std_ojt.line_id): its process groups are made from that line's processes only, and
# its processes leave the zone's list.  A note on such a line gets the line's OJT; a process the
# line has no OJT for falls back to the zone's OJT (routers/ojt_records.attach_cin_ojts).
# YRA_SS (Seat Slider) is such a line from the start; any other line becomes one with its first OJT.
OJT_OWN_LINES = ("YRA_SS",)


@once
def _ensure_std_ojt(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_ojt (
                     id          SERIAL PRIMARY KEY,
                     zone_name   TEXT NOT NULL,
                     processes   JSONB NOT NULL DEFAULT '[]'::jsonb,
                     duration    TEXT NOT NULL DEFAULT '',
                     details     TEXT NOT NULL DEFAULT '',
                     created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     created_by  TEXT,
                     updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     updated_by  TEXT)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_ojt_log (
                     id          SERIAL PRIMARY KEY,
                     std_id      INTEGER NOT NULL,
                     action      TEXT NOT NULL,
                     old_values  JSONB,
                     new_values  JSONB,
                     by_user     TEXT,
                     at          TIMESTAMPTZ NOT NULL DEFAULT now())""")
    if not _has_line_col(cur):                       # 2026-11-27: OJTs of one line
        cur.execute("SET LOCAL lock_timeout = '5s'")
        cur.execute("ALTER TABLE mes_std_ojt ADD COLUMN IF NOT EXISTS line_id INTEGER")
    # 2026-12-07 (operator: "final inspection wali … usko 4 way final inspection kar de or ek or 6 way final
    # machine ke name se ek or add kar de"): an OJT can carry its own NAME, shown on the tab and used as the
    # OJT form's training subject; empty = the process names as before.
    cur.execute("""SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'mes_std_ojt' AND column_name = 'title'""")
    if cur.fetchone() is None:
        cur.execute("SET LOCAL lock_timeout = '5s'")
        cur.execute("ALTER TABLE mes_std_ojt ADD COLUMN IF NOT EXISTS title TEXT")


def _has_line_col(cur) -> bool:
    cur.execute("""SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'mes_std_ojt' AND column_name = 'line_id'""")
    return cur.fetchone() is not None


def _ojt_std_rows(cur) -> list:
    if not _exists(cur, "mes_std_ojt"):
        return []
    cur.execute("SELECT * FROM mes_std_ojt ORDER BY zone_name, id")
    return [dict(r) for r in cur.fetchall()]


def _ojt_catalog(cur, std_rows: list) -> tuple:
    """(zones, lines): zones = {zone: [process names]} from the active Shift Allocation processes of
    the active lines that have no OJTs of their own; lines = every active line with its own process
    list and `own` (YRA_SS, or a line that has its own OJT)."""
    from routers.ojt_records import proc_name, pkey
    cur.execute("""SELECT l.id, l.line_name, z.zone_name, p.process_name FROM mes_lines l
                     JOIN mes_zones z ON z.id = l.zone_id
                     LEFT JOIN mes_processes p ON p.line_id = l.id AND p.is_active
                    WHERE l.is_active IS NOT FALSE AND z.zone_name IS NOT NULL
                    ORDER BY z.zone_name, l.line_name""")
    own_ids = {r.get("line_id") for r in std_rows if r.get("line_id")}
    own_names = {pkey(n) for n in OJT_OWN_LINES}
    lines: dict = {}
    for r in cur.fetchall():
        ln = lines.setdefault(r["id"], {"line_id": r["id"], "line_name": r["line_name"], "zone_name": r["zone_name"],
                                        "own": r["id"] in own_ids or pkey(r["line_name"]) in own_names, "_p": {}})
        n = proc_name(r["process_name"]) if r["process_name"] else ""
        if n:
            ln["_p"].setdefault(pkey(n), n)
    zones: dict = {}
    for ln in lines.values():
        z = zones.setdefault(ln["zone_name"], {})
        if not ln["own"]:
            for k, n in ln["_p"].items():
                z.setdefault(k, n)
        ln["processes"] = sorted(ln.pop("_p").values(), key=str.upper)
    keep = {ln["zone_name"] for ln in lines.values() if ln["processes"]}    # zones / lines with processes only
    return ({z: sorted(v.values(), key=str.upper) for z, v in sorted(zones.items()) if z in keep},
            sorted((x for x in lines.values() if x["processes"]), key=lambda x: (x["zone_name"], x["line_name"])))


def _ojt_row(r: dict, names: Optional[dict] = None) -> dict:
    lid = r.get("line_id")
    return {"id": r["id"], "zone_name": r["zone_name"], "line_id": lid,
            "line_name": (names or {}).get(lid) if lid else None,
            "processes": list(r.get("processes") or []), "title": r.get("title") or "",
            "duration": r.get("duration") or "", "details": r.get("details") or "",
            "updated_by": r.get("updated_by"),
            "updated_at": r["updated_at"].isoformat(timespec="minutes") if r.get("updated_at") else None}


class OjtStdIn(BaseModel):
    zone_name: str
    line_id: Optional[int] = None                    # 2026-11-27: an OJT of this line only
    processes: list = []
    duration: Optional[str] = ""
    details: Optional[str] = ""
    title: Optional[str] = ""                        # 2026-12-07: name of the OJT (empty = the process names)


def _ojt_clean(cur, body: OjtStdIn, sid: Optional[int] = None) -> dict:
    from routers.ojt_records import pkey, details_of
    std_rows = _ojt_std_rows(cur)
    zones, lines = _ojt_catalog(cur, std_rows)
    zone = next((z for z in zones if pkey(z) == pkey(body.zone_name)), None)
    if not zone:
        raise HTTPException(400, "Pick a zone")
    lid = body.line_id or None
    if lid:
        ln = next((x for x in lines if x["line_id"] == lid), None)
        if not ln or pkey(ln["zone_name"]) != pkey(zone):
            raise HTTPException(400, f"Pick a line of {zone}")
        offer, where = ln["processes"], ln["line_name"]
    else:
        offer, where = zones[zone], zone
    names = {pkey(n): n for n in offer}
    procs, seen = [], set()
    for p in body.processes or []:
        k = pkey(p)
        if k not in names:
            raise HTTPException(400, f"{p} is not a process of {where}")
        if k not in seen:
            seen.add(k); procs.append(names[k])
    if not procs:
        raise HTTPException(400, "Pick at least one process")
    details = details_of(body.details, _OJT_DETAILS_MAX)
    if not details:
        raise HTTPException(400, "Write the details of the training")
    for r in std_rows:                               # one process = one OJT of its zone (or of its own line)
        if r["id"] == sid or pkey(r["zone_name"]) != pkey(zone) or (r.get("line_id") or None) != lid:
            continue
        clash = [p for p in (r["processes"] or []) if pkey(p) in seen]
        if clash:
            raise HTTPException(409, f"{', '.join(clash)} already has an OJT in {where}")
    title = re.sub(r"\s+", " ", str(body.title or "")).strip().upper()[:120]
    return {"zone_name": zone, "line_id": lid, "processes": procs, "title": title,
            "duration": re.sub(r"\s+", " ", str(body.duration or "")).strip()[:80], "details": details}


@router.get("/ojt")
def list_std_ojt(user=Depends(get_current_user)):
    """Every zone's (and own line's) OJTs, the process list each zone offers and every line's
    processes.  Read path: no DDL."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        std = _ojt_std_rows(cur)
        zones, lines = _ojt_catalog(cur, std)
        names = {x["line_id"]: x["line_name"] for x in lines}
        return {"rows": [_ojt_row(r, names) for r in std], "catalog": zones, "lines": lines}


@router.post("/ojt")
def add_std_ojt(body: OjtStdIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    from psycopg2.extras import Json
    who = str((user or {}).get("username") or "admin")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_std_ojt(cur)
        conn.commit()                                # the table / column stay even if this save is refused
        v = _ojt_clean(cur, body)
        cur.execute("""INSERT INTO mes_std_ojt (zone_name, line_id, processes, title, duration, details, created_by, updated_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (v["zone_name"], v["line_id"], Json(v["processes"]), v["title"] or None, v["duration"], v["details"], who, who))
        r = dict(cur.fetchone())
        cur.execute("INSERT INTO mes_std_ojt_log (std_id, action, new_values, by_user) VALUES (%s,'add',%s,%s)",
                    (r["id"], Json(v), who))
        conn.commit()
    return _ojt_row(r)


@router.put("/ojt/{sid}")
def edit_std_ojt(sid: int, body: OjtStdIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    from psycopg2.extras import Json
    who = str((user or {}).get("username") or "admin")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_ojt"):
            raise HTTPException(404, "OJT not found")
        _ensure_std_ojt(cur)
        conn.commit()
        cur.execute("SELECT * FROM mes_std_ojt WHERE id = %s FOR UPDATE", (sid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "OJT not found")
        old = dict(old)
        v = _ojt_clean(cur, body, sid)
        cur.execute("""UPDATE mes_std_ojt SET zone_name=%s, line_id=%s, processes=%s, title=%s, duration=%s, details=%s,
                              updated_at=now(), updated_by=%s WHERE id=%s RETURNING *""",
                    (v["zone_name"], v["line_id"], Json(v["processes"]), v["title"] or None, v["duration"], v["details"], who, sid))
        r = dict(cur.fetchone())
        cur.execute("INSERT INTO mes_std_ojt_log (std_id, action, old_values, new_values, by_user) VALUES (%s,'edit',%s,%s,%s)",
                    (sid, Json({k: old.get(k) for k in v}), Json(v), who))
        conn.commit()
    return _ojt_row(r)


@router.delete("/ojt/{sid}")
def delete_std_ojt(sid: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Delete one zone OJT (delete password; kept in mes_deleted_items, kind "std-ojt").
    OJTs already attached to notes keep their text."""
    from psycopg2.extras import Json
    from routers import delete_guard as dg
    who = str((user or {}).get("username") or "admin")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_ojt"):
            raise HTTPException(404, "OJT not found")
        cur.execute("SELECT * FROM mes_std_ojt WHERE id = %s FOR UPDATE", (sid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "OJT not found")
        data = _ojt_row(dict(old))
        bid = dg.trash(cur, "std-ojt", {"id": sid}, data, who, skip_autosave=False)
        cur.execute("DELETE FROM mes_std_ojt WHERE id = %s", (sid,))
        cur.execute("INSERT INTO mes_std_ojt_log (std_id, action, old_values, by_user) VALUES (%s,'delete',%s,%s)",
                    (sid, Json(data), who))
        conn.commit()
    return {"ok": True, "id": sid, "backup_id": bid}


# ── 2026-11-27 (operator): pictures in the OJT details ("slider zone ki OJT me images bhi hai,
# toh image bhi insert honi chahiye").  The editor shrinks a picture (longest side 1400 px) and
# sends it here; it is kept once in mes_std_ojt_image and the details point at
# /api/standard-data/ojt-image/<key>, so the OJTs MES attaches to notes copy only that link.
# The key is 32 random hex characters; the picture is served without a login (an <img> sends no
# token) and cached for good (a key never changes its picture).
_IMG_DATA_RE = re.compile(r"^data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=\s]+)$")
_IMG_MAX = 1_500_000
_IMG_MAGIC = {"image/png": lambda b: b[:8] == b"\x89PNG\r\n\x1a\n",
              "image/jpeg": lambda b: b[:3] == b"\xff\xd8\xff",
              "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"}


@once
def _ensure_ojt_image(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_ojt_image (
                     key         TEXT PRIMARY KEY,
                     mime        TEXT NOT NULL,
                     data        BYTEA NOT NULL,
                     bytes       INTEGER NOT NULL,
                     created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     created_by  TEXT)""")


class OjtImageIn(BaseModel):
    data: str


@router.post("/ojt-image")
def add_ojt_image(body: OjtImageIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    m = _IMG_DATA_RE.match(str(body.data or "").strip())
    if not m:
        raise HTTPException(400, "Pick a PNG, JPEG or WebP picture")
    try:
        raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
    except Exception:
        raise HTTPException(400, "The picture could not be read")
    if not raw or len(raw) > _IMG_MAX:
        raise HTTPException(400, "The picture is too large (1.5 MB at most)")
    if not _IMG_MAGIC[m.group(1)](raw):
        raise HTTPException(400, "The picture could not be read")
    who = str((user or {}).get("username") or "admin")[:100]
    key = secrets.token_hex(16)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_ojt_image(cur)
        cur.execute("INSERT INTO mes_std_ojt_image (key, mime, data, bytes, created_by) VALUES (%s,%s,%s,%s,%s)",
                    (key, m.group(1), raw, len(raw), who))
        conn.commit()
    return {"key": key, "url": f"/api/standard-data/ojt-image/{key}", "bytes": len(raw)}


@router.get("/ojt-image/{key}")
def get_ojt_image(key: str):
    if not re.fullmatch(r"[0-9a-f]{32}", key or ""):
        raise HTTPException(404, "Picture not found")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        r = None
        if _exists(cur, "mes_std_ojt_image"):
            cur.execute("SELECT mime, data FROM mes_std_ojt_image WHERE key = %s", (key,))
            r = cur.fetchone()
    if not r:
        raise HTTPException(404, "Picture not found")
    return Response(content=bytes(r["data"]), media_type=r["mime"],
                    headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})


# ════════════════════════════════════════════════════════════════════
#  Line Groups  (Change Information Note: operator moved to another line)   2026-12-01
# ════════════════════════════════════════════════════════════════════
# Operator, 1-Dec: "ek zone me jo line hai unme se mai kuchh select karunga aur unke group
# banaunga … jis group me jo lines hongi unke operator agar us group ki kisi bhi line par assign
# hote hai toh CIN form fill nahi hoga, us group ke alawa dusre group ki kisi bhi line me assign
# hota hai toh CIN fill karna padega, and khud ke zone ke alawa dusre zone me bhi CIN compulsory
# … group me line minimum ek … aaj se hi apply, A shift bhi consider".
#  * A zone's lines are put in groups (one or more lines each; a line in one group at most).
#    A line in no group counts as a group of its own (the rule as before).
#  * control_board_cin._alloc_triggers: an operator's own group = the group most worked in
#    the 30 days before; a first shift on a line of that group needs no note, any other line
#    (other group, other zone) does.
#  * DATED by production day: a save writes, for every line whose group changes, a row in
#    mes_std_line_group_hist with valid_from = the production date of the save (08:30 -> 08:30),
#    so it covers that whole day, A shift included; earlier days keep the groups they had.
#  * mes_std_line_group keeps every group (deleted_at on delete); mes_std_line_group_log has
#    every add / edit / delete.  DELETE = delete password, copy in mes_deleted_items.
_LG_NAME_MAX = 40


@once
def _ensure_line_groups(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_line_group (
                     id          SERIAL PRIMARY KEY,
                     zone_id     INTEGER NOT NULL,
                     name        TEXT NOT NULL,
                     created_by  TEXT,
                     created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     updated_by  TEXT,
                     updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     deleted_at  TIMESTAMPTZ)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_line_group_hist (
                     id          BIGSERIAL PRIMARY KEY,
                     line_id     INTEGER NOT NULL,
                     group_id    INTEGER,
                     valid_from  DATE NOT NULL,
                     by_name     TEXT,
                     at          TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_mes_std_lg_hist_line ON mes_std_line_group_hist (line_id, valid_from, id)")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_line_group_log (
                     id          BIGSERIAL PRIMARY KEY,
                     group_id    INTEGER NOT NULL,
                     action      TEXT NOT NULL,
                     old_values  JSONB,
                     new_values  JSONB,
                     by_user     TEXT,
                     at          TIMESTAMPTZ NOT NULL DEFAULT now())""")


def prod_date(now: Optional[datetime] = None) -> _date:
    """Production date of a moment (08:30 -> 08:30)."""
    t = (now or datetime.now(IST))
    t = t.astimezone(IST) if t.tzinfo else t
    return (t - timedelta(hours=8, minutes=30)).date()


def line_groups_at(cur, d: _date) -> dict:
    """{line_id: group_id} in force on production date d (lines in no group are left out).
    Read only: no table yet = no groups (every line its own group)."""
    if not _exists(cur, "mes_std_line_group_hist"):
        return {}
    cur.execute("""SELECT DISTINCT ON (line_id) line_id, group_id FROM mes_std_line_group_hist
                    WHERE valid_from <= %s ORDER BY line_id, valid_from DESC, id DESC""", (d,))
    out = {}
    for r in cur.fetchall():
        r = r if isinstance(r, dict) else {"line_id": r[0], "group_id": r[1]}
        if r["group_id"] is not None:
            out[int(r["line_id"])] = int(r["group_id"])
    return out


def _lg_current(cur) -> dict:
    """The groups as they stand now (the latest row of every line)."""
    if not _exists(cur, "mes_std_line_group_hist"):
        return {}
    cur.execute("""SELECT DISTINCT ON (line_id) line_id, group_id FROM mes_std_line_group_hist
                    ORDER BY line_id, valid_from DESC, id DESC""")
    return {int(r["line_id"]): int(r["group_id"]) for r in cur.fetchall() if r["group_id"] is not None}


def _lg_row(g: dict, cur_map: dict) -> dict:
    return {"id": g["id"], "zone_id": g["zone_id"], "name": g["name"],
            "line_ids": sorted(l for l, gid in cur_map.items() if gid == g["id"]),
            "updated_by": g.get("updated_by"),
            "updated_at": g["updated_at"].isoformat() if g.get("updated_at") else None}


@router.get("/line-groups")
def list_line_groups(user=Depends(get_current_user)):
    """Every zone with its lines, and the groups as they stand now.  Read path: no DDL."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur_map = _lg_current(cur)
        cur.execute("""SELECT l.id, l.line_name, l.zone_id, z.zone_name, COALESCE(l.is_active, TRUE) AS active
                         FROM mes_lines l JOIN mes_zones z ON z.id = l.zone_id
                        ORDER BY z.zone_name, l.line_name""")
        zones = {}
        for r in cur.fetchall():
            if not r["active"] and r["id"] not in cur_map:
                continue
            z = zones.setdefault(r["zone_id"], {"zone_id": r["zone_id"], "zone_name": r["zone_name"], "lines": []})
            z["lines"].append({"line_id": r["id"], "line_name": r["line_name"], "active": bool(r["active"])})
        groups = []
        since = None
        if _exists(cur, "mes_std_line_group"):
            cur.execute("SELECT * FROM mes_std_line_group WHERE deleted_at IS NULL ORDER BY zone_id, id")
            groups = [_lg_row(g, cur_map) for g in cur.fetchall()]
            cur.execute("SELECT MIN(valid_from) AS d FROM mes_std_line_group_hist")
            r = cur.fetchone()
            since = str(r["d"]) if r and r["d"] else None
        return {"zones": list(zones.values()), "groups": groups, "since": since, "today": str(prod_date())}


class LineGroupIn(BaseModel):
    zone_id: Optional[int] = None
    name: Optional[str] = ""
    line_ids: list[int] = []


def _lg_save(cur, gid: Optional[int], body: LineGroupIn, who: str) -> dict:
    """Check and write one group (new when gid is None).  Caller commits."""
    from psycopg2.extras import Json
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_std_line_group'))")   # one group save at a time
    old = None
    if gid is not None:
        cur.execute("SELECT * FROM mes_std_line_group WHERE id = %s AND deleted_at IS NULL", (gid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Group not found")
        old = dict(old)
        zone_id = old["zone_id"]
    else:
        zone_id = body.zone_id
    cur.execute("SELECT id, zone_name FROM mes_zones WHERE id = %s", (zone_id,))
    z = cur.fetchone()
    if not z:
        raise HTTPException(400, "Pick a zone")
    ids = []
    for x in body.line_ids or []:
        if int(x) not in ids:
            ids.append(int(x))
    if not ids:
        raise HTTPException(400, "Pick at least one line")
    cur.execute("SELECT id, line_name, zone_id FROM mes_lines WHERE id = ANY(%s)", (ids,))
    lines = {r["id"]: r for r in cur.fetchall()}
    for x in ids:
        if x not in lines:
            raise HTTPException(400, f"Line {x} not found")
        if lines[x]["zone_id"] != zone_id:
            raise HTTPException(400, f"{lines[x]['line_name']} is not in {z['zone_name']}")
    cur_map = _lg_current(cur)
    cur.execute("SELECT id, name FROM mes_std_line_group WHERE zone_id = %s AND deleted_at IS NULL", (zone_id,))
    live = {r["id"]: r["name"] for r in cur.fetchall()}
    for x in ids:
        g = cur_map.get(x)
        if g is not None and g != gid and g in live:
            raise HTTPException(409, f"{lines[x]['line_name']} is already in {live[g]}")
    name = re.sub(r"\s+", " ", str(body.name or "")).strip().upper()[:_LG_NAME_MAX]
    if not name:
        used = {n.upper() for k, n in live.items() if k != gid}
        n = 1
        while f"GROUP {n}" in used:
            n += 1
        name = f"GROUP {n}"
    if any(n.upper() == name and k != gid for k, n in live.items()):
        raise HTTPException(409, f"{z['zone_name']} already has a group named {name}")
    if old is None:
        cur.execute("""INSERT INTO mes_std_line_group (zone_id, name, created_by, updated_by)
                       VALUES (%s,%s,%s,%s) RETURNING *""", (zone_id, name, who, who))
        g = dict(cur.fetchone())
        gid = g["id"]
    else:
        cur.execute("UPDATE mes_std_line_group SET name = %s, updated_by = %s, updated_at = now() WHERE id = %s RETURNING *",
                    (name, who, gid))
        g = dict(cur.fetchone())
    vf = prod_date()
    was = sorted(l for l, k in cur_map.items() if k == gid)
    for x in sorted(set(was) - set(ids)):
        cur.execute("INSERT INTO mes_std_line_group_hist (line_id, group_id, valid_from, by_name) VALUES (%s,NULL,%s,%s)",
                    (x, vf, who))
    for x in ids:
        if cur_map.get(x) != gid:
            cur.execute("INSERT INTO mes_std_line_group_hist (line_id, group_id, valid_from, by_name) VALUES (%s,%s,%s,%s)",
                        (x, gid, vf, who))
    new_v = {"zone_id": zone_id, "name": name, "line_ids": sorted(ids), "valid_from": str(vf)}
    old_v = {"zone_id": zone_id, "name": old["name"], "line_ids": was} if old else None
    cur.execute("INSERT INTO mes_std_line_group_log (group_id, action, old_values, new_values, by_user) VALUES (%s,%s,%s,%s,%s)",
                (gid, "edit" if old else "add", Json(old_v) if old_v else None, Json(new_v), who))
    cur_map = {**{k: v for k, v in cur_map.items() if v != gid}, **{x: gid for x in ids}}
    return _lg_row(g, cur_map)


@router.post("/line-groups")
def add_line_group(body: LineGroupIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    who = str((user or {}).get("username") or "admin")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_line_groups(cur)
        conn.commit()                                # the tables stay even if this save is refused
        out = _lg_save(cur, None, body, who)
        conn.commit()
    return out


@router.put("/line-groups/{gid}")
def edit_line_group(gid: int, body: LineGroupIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    who = str((user or {}).get("username") or "admin")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_line_group"):
            raise HTTPException(404, "Group not found")
        _ensure_line_groups(cur)
        conn.commit()
        out = _lg_save(cur, gid, body, who)
        conn.commit()
    return out


@router.delete("/line-groups/{gid}")
def delete_line_group(gid: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Delete a group (delete password; kept in mes_deleted_items, kind "std-line-group").
    Its lines become lines of their own from this production day on; earlier days keep it."""
    from psycopg2.extras import Json
    from routers import delete_guard as dg
    who = str((user or {}).get("username") or "admin")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_std_line_group"):
            raise HTTPException(404, "Group not found")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_std_line_group'))")
        cur.execute("SELECT * FROM mes_std_line_group WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (gid,))
        g = cur.fetchone()
        if not g:
            raise HTTPException(404, "Group not found")
        data = _lg_row(dict(g), _lg_current(cur))
        bid = dg.trash(cur, "std-line-group", {"id": gid}, data, who, skip_autosave=False)
        vf = prod_date()
        for x in data["line_ids"]:
            cur.execute("INSERT INTO mes_std_line_group_hist (line_id, group_id, valid_from, by_name) VALUES (%s,NULL,%s,%s)",
                        (x, vf, who))
        cur.execute("UPDATE mes_std_line_group SET deleted_at = now(), updated_by = %s, updated_at = now() WHERE id = %s",
                    (who, gid))
        cur.execute("INSERT INTO mes_std_line_group_log (group_id, action, old_values, new_values, by_user) VALUES (%s,'delete',%s,%s,%s)",
                    (gid, Json(data), Json({"valid_from": str(vf)}), who))
        conn.commit()
    return {"ok": True, "id": gid, "backup_id": bid}


# ── 2026-12-02 (operator): Standard Data → 4M Sheet ─────────────────────────
# "standard data me ek tab bana de 4M sheet ke name se, usme ek input production head — jo bhi
# name hoga wo 4M sheet ke Name me dikhega; name poora aaye, cutoff na ho".  One name for every
# line; dated like every standard value (a month shows the name in force at its end; the first
# name set reaches back).  Shown in the 4M Change Sheet's 'Deptt Head - Production' Name box
# (routers/cb_approval.signs → head_name; the sheet fits the text to the box).
_HEAD_MAX = 60


class FourMSheetIn(BaseModel):
    production_head: str = ""


@once
def _ensure_4m_head(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_4m_head (
            id          SERIAL PRIMARY KEY,
            name        TEXT,
            valid_from  TIMESTAMPTZ NOT NULL DEFAULT now(),
            by_name     TEXT,
            at          TIMESTAMPTZ NOT NULL DEFAULT now())""")


def head_at(cur, at: datetime) -> str:
    """The Production Head's name in force at `at` ('' when never set).  Read only."""
    if not _exists(cur, "mes_std_4m_head"):
        return ""
    cur.execute("SELECT name, valid_from FROM mes_std_4m_head ORDER BY valid_from, id")
    rows = cur.fetchall()
    val, seen = None, False
    for r in rows:
        if r["valid_from"] <= at:
            val, seen = r["name"], True
    if not seen and rows:
        val = rows[0]["name"]                     # a first fill reaches back
    return val or ""


def _head_now(cur) -> dict:
    if not _exists(cur, "mes_std_4m_head"):
        return {"production_head": "", "updated_by": None, "updated_at": None}
    cur.execute("SELECT name, by_name, at FROM mes_std_4m_head ORDER BY valid_from DESC, id DESC LIMIT 1")
    r = cur.fetchone() or {}
    return {"production_head": r.get("name") or "", "updated_by": r.get("by_name"),
            "updated_at": r["at"].isoformat() if r.get("at") else None}


@router.get("/4m-sheet")
def get_4m_sheet(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = _head_now(cur)
        conn.rollback()
    return out


@router.put("/4m-sheet")
def save_4m_sheet(body: FourMSheetIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Set or change the Production Head's name (dated: past months keep the name they had)."""
    name = re.sub(r"\s+", " ", str(body.production_head or "")).strip().upper()
    if len(name) > _HEAD_MAX:
        raise HTTPException(400, f"Production Head: at most {_HEAD_MAX} characters")
    who = (user or {}).get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        _ensure_4m_head(cur)
        old = _head_now(cur)
        if old["production_head"] == name:
            conn.rollback()
            return {"ok": True, "changed": False, **old}
        cur.execute("INSERT INTO mes_std_4m_head (name, by_name) VALUES (%s, %s)", (name or None, who))
        conn.commit()
        out = _head_now(cur)
        conn.rollback()
    return {"ok": True, "changed": True, **out}


# ════════════════════════════════════════════════════════════════════════
# Skill Matrix (2026-12-12, operator: "Standard data me ek naya tab skill Matrix … process number process name ke sath")
# ════════════════════════════════════════════════════════════════════════
# Skill Matrix sheet: process number, nature of process (A = MARU-A, I = inspection) and minimum desired skill level (1-4)
# per process name as the sheet shows it (Machine Master, see mes-frontend utils/skillMatrix.js).  The Control Board puts
# them into the sheet (PROCESS NUMBER of a block = its processes' numbers joined by "/", e.g. 40/50).
# 2026-12-12 (operator: "skill Matrix me line ki jagah zone kar de kyonki ek zone ke liye process number same hote hai bas
# seat slider zone me yra line ka alag se add kar dena wo line different hai") — ONE mapping per zone (scope "Z<zone id>");
# YRA_SS has its own (scope "L18").  The first per-line table (mes_std_skill_matrix, filled for YHB_RC only) is kept as it
# was; its rows were copied into the zone mapping by smzone_1212/migrate.py.  A row with nothing left is deleted; every
# change is logged.  The GETs never run DDL (no table yet = nothing mapped).
_SM_NAME_MAX = 120
_SM_NO_RE = re.compile(r"^[A-Z0-9][A-Z0-9 ./_-]{0,19}$")
SM_OWN_LINES = {18}                      # YRA_SS (Seat Slider zone): a mapping of its own
_SM_SCOPE_RE = re.compile(r"^[ZL]\d{1,6}$")


def _ensure_sm(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_skill_matrix_scope (
                     id           SERIAL PRIMARY KEY,
                     scope        TEXT NOT NULL,
                     process_name TEXT NOT NULL,
                     process_no   TEXT,
                     nature       TEXT,
                     min_skill    SMALLINT,
                     updated_by   TEXT,
                     updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                     UNIQUE (scope, process_name))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_std_skill_matrix_scope_log (
                     id           BIGSERIAL PRIMARY KEY,
                     scope        TEXT NOT NULL,
                     process_name TEXT NOT NULL,
                     old_values   JSONB,
                     new_values   JSONB,
                     by_user      TEXT,
                     at           TIMESTAMPTZ NOT NULL DEFAULT now())""")


def sm_scope_of(cur, line_id: int) -> Optional[str]:
    """The mapping a line uses: "L<id>" for SM_OWN_LINES (and a line without a zone), else "Z<zone id>"; None = no such line."""
    cur.execute("SELECT zone_id FROM mes_lines WHERE id = %s", (line_id,))
    r = cur.fetchone()
    if not r:
        return None
    if int(line_id) in SM_OWN_LINES or r.get("zone_id") is None:
        return f"L{int(line_id)}"
    return f"Z{int(r['zone_id'])}"


def _sm_scopes(cur) -> list:
    """Every mapping with its active lines: [{key, label, zone_id, zone_name, lines: [{id, line_name}]}], zone order."""
    cur.execute("""SELECT l.id, l.line_name, l.zone_id, z.zone_name
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE l.is_active IS NOT FALSE
                    ORDER BY z.zone_name NULLS LAST, l.line_name""")
    out, at = [], {}
    for r in cur.fetchall():
        lid = int(r["id"])
        zn = str(r["zone_name"] or "").replace("_", " ").strip().upper()
        own = lid in SM_OWN_LINES or r["zone_id"] is None
        key = f"L{lid}" if own else f"Z{int(r['zone_id'])}"
        if key not in at:
            label = (f"{zn} · {r['line_name']}" if zn else str(r["line_name"])) if own else zn
            at[key] = {"key": key, "label": label, "zone_id": r["zone_id"], "zone_name": zn, "lines": []}
            out.append(at[key])
        at[key]["lines"].append({"id": lid, "line_name": r["line_name"]})
    for s in out:                         # "SEAT SLIDER (without YRA_SS)"
        if s["key"][0] == "Z":
            sep = [l["line_name"] for x in out if x["key"][0] == "L" and x["zone_id"] == s["zone_id"] for l in x["lines"]]
            if sep:
                s["label"] += " (without " + ", ".join(sep) + ")"
    return out


def _sm_rows(cur, scope: str) -> list:
    if not scope or not _exists(cur, "mes_std_skill_matrix_scope"):
        return []
    cur.execute("""SELECT process_name, process_no, nature, min_skill, updated_by, updated_at
                     FROM mes_std_skill_matrix_scope WHERE scope = %s ORDER BY process_name""", (scope,))
    return [{"process_name": r["process_name"], "process_no": r["process_no"] or "", "nature": r["nature"] or "",
             "min_skill": r["min_skill"], "updated_by": r["updated_by"],
             "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None} for r in cur.fetchall()]


@router.get("/skill-matrix")
def get_skill_matrix(line_id: Optional[int] = Query(None), scope: Optional[str] = Query(None),
                     user=Depends(get_current_user)):
    """The mapping of a line (its zone's, or its own) or of a scope ("Z<zone id>" / "L<line id>")."""
    if scope is not None and not _SM_SCOPE_RE.match(scope):
        raise HTTPException(400, "Unknown mapping")
    if scope is None and not line_id:
        raise HTTPException(400, "line_id or scope is needed")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        sc = scope or sm_scope_of(cur, int(line_id))
        rows = _sm_rows(cur, sc)
        conn.rollback()
    return {"line_id": line_id, "scope": sc, "rows": rows}


@router.get("/skill-matrix/scopes")
def get_skill_matrix_scopes(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = _sm_scopes(cur)
        conn.rollback()
    return {"scopes": out}


class SkillMatrixItem(BaseModel):
    process_name: str
    process_no: Optional[str] = None
    nature: Optional[str] = None
    min_skill: Optional[int] = None


class SkillMatrixIn(BaseModel):
    items: list[SkillMatrixItem] = []


def _sm_clean(it: SkillMatrixItem) -> tuple:
    name = re.sub(r"\s+", " ", str(it.process_name or "")).strip().upper()
    if not name or len(name) > _SM_NAME_MAX:
        raise HTTPException(400, f"Process name: 1 to {_SM_NAME_MAX} characters")
    no = re.sub(r"\s+", " ", str(it.process_no or "")).strip().upper()
    if no and not _SM_NO_RE.match(no):
        raise HTTPException(400, f"{name}: process number '{no}' - letters, digits, space . / - _ (at most 20)")
    nat = str(it.nature or "").strip().upper()
    if nat not in ("", "A", "I"):
        raise HTTPException(400, f"{name}: nature of process is A or I")
    ms = it.min_skill
    if ms is not None and not (1 <= int(ms) <= 4):
        raise HTTPException(400, f"{name}: min. skill level is L1 to L4")
    return name, (no or None), (nat or None), (int(ms) if ms is not None else None)


def _sm_save(scope: str, body: SkillMatrixIn, user) -> dict:
    """Write one mapping (only the rows sent; a row sent with nothing in it is removed)."""
    from psycopg2.extras import Json
    if len(body.items) > 120:
        raise HTTPException(400, "Too many processes")
    items = [_sm_clean(it) for it in body.items]
    if len({i[0] for i in items}) != len(items):
        raise HTTPException(400, "A process name is sent twice")
    who = (user or {}).get("username")
    changed = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT 1 FROM mes_zones WHERE id = %s" if scope[0] == "Z" else "SELECT 1 FROM mes_lines WHERE id = %s",
                    (int(scope[1:]),))
        if not cur.fetchone():
            raise HTTPException(404, "Zone not found" if scope[0] == "Z" else "Line not found")
        _ensure_sm(cur)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_std_skill_matrix_scope'), hashtext(%s))", (scope,))
        cur.execute("SELECT process_name, process_no, nature, min_skill FROM mes_std_skill_matrix_scope WHERE scope = %s", (scope,))
        old = {r["process_name"]: r for r in cur.fetchall()}
        for name, no, nat, ms in items:
            o = old.get(name)
            ov = {"process_no": o["process_no"], "nature": o["nature"], "min_skill": o["min_skill"]} if o else None
            nv = {"process_no": no, "nature": nat, "min_skill": ms}
            empty = no is None and nat is None and ms is None
            if empty and not o:
                continue
            if o and ov == nv:
                continue
            if empty:
                cur.execute("DELETE FROM mes_std_skill_matrix_scope WHERE scope = %s AND process_name = %s", (scope, name))
                nv = None
            else:
                cur.execute("""INSERT INTO mes_std_skill_matrix_scope (scope, process_name, process_no, nature, min_skill, updated_by, updated_at)
                               VALUES (%s, %s, %s, %s, %s, %s, now())
                               ON CONFLICT (scope, process_name) DO UPDATE
                                  SET process_no = EXCLUDED.process_no, nature = EXCLUDED.nature, min_skill = EXCLUDED.min_skill,
                                      updated_by = EXCLUDED.updated_by, updated_at = now()""",
                            (scope, name, no, nat, ms, who))
            cur.execute("""INSERT INTO mes_std_skill_matrix_scope_log (scope, process_name, old_values, new_values, by_user)
                           VALUES (%s, %s, %s, %s, %s)""", (scope, name, Json(ov) if ov else None, Json(nv) if nv else None, who))
            changed += 1
        conn.commit()
        rows = _sm_rows(cur, scope)
        conn.rollback()
    return {"ok": True, "scope": scope, "changed": changed, "rows": rows}


@router.put("/skill-matrix/scope/{scope}")
def save_skill_matrix_scope(scope: str, body: SkillMatrixIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    if not _SM_SCOPE_RE.match(scope):
        raise HTTPException(400, "Unknown mapping")
    return _sm_save(scope, body, user)


@router.put("/skill-matrix/{line_id}")
def save_skill_matrix(line_id: int, body: SkillMatrixIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """A page opened before 12-Dec saves by line: that line's mapping (its zone's, or its own)."""
    with get_conn() as conn:
        sc = sm_scope_of(dict_cursor(conn), line_id)
        conn.rollback()
    if not sc:
        raise HTTPException(404, "Line not found")
    return _sm_save(sc, body, user)

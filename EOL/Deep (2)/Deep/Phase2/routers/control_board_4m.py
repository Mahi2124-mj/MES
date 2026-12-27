"""
routers/control_board_4m.py — 4M Change Control Sheet (Control Board), saved.
2026-11-10.

Operator spec (10-Nov):
  * a RED circle (A or B shift block, any 4M / unexpected-change row, any day)
    adds one row to "4M CHANGE DETAILS": Date = DD-MM-YYYY (shift), in date
    order, A before B on the same day, as many rows as red circles;
  * all text in CAPITALS;
  * Man / Machine / Method / Material / Unexpected Change Details: ONE column
    per row — filling another clears the first;
  * Name of Supervisor = the line leader saved in Shift Allocation for that
    date + shift;
  * OK / NG Qty = typed by the user (12-Nov: the parts checked after the
    change, as on the paper board — no longer the shift's OK / NG count),
    open from 15 min before to 15 min after the shift end only;
  * Product Details, Action Taken, Quality Result and Status are compulsory;
  * a red circle still missing one of them when its shift ends is PENDING:
    an alarm goes to the line team (repeated hourly) and Shift Compile refuses
    to close that shift until it is filled.

GET  /api/control-board/4m?line_id=&month=YYYY-MM
PUT  /api/control-board/4m/mark   {line_id, date, shift, param, state}
PUT  /api/control-board/4m/row    {line_id, date, shift, param, fields:{...}}
Counting / OEE untouched; own tables only.

2026-12-02 (operator): rows from 02-12-2026 fill themselves (3-Dec, operator: from 01-12-2026) —
  * MAN (manpower change): Quality Result "ALL PARTS CHECKED FOUND OK" when empty;
    OK Qty = the shift's OK production (shift total);
  * TOOL BREAKAGE / M/C B/D (breakdown): Quality Result "100% PARTS CHECKED AND FOUND OK"
    when empty; OK Qty = OK production from the slip's breakdown end to the shift end
    (incl. the parts routers/shift_tail adds after the end);
  * NG Qty stays typed by the user.  A Change Information Note's own Quality Result /
    OK Qty still win.  The OK Qty filled here is frozen (MES data), Quality Result is
    only a default (typing replaces it).
  * 3-Dec (operator: "shift end pe hi fill honge"): both appear only once the row's shift has ended (the parts
    checked up to the shift end); until then the sheet shows "Fills at shift end" (auto_at_end) and the
    values count as filled for the missing / pending checks.

2026-12-03 (operator): a Change Information Note's details row is on its FIRST day only.  The
later days of its span (7 days after ●, 3 after a direct □) keep the MAN circle red but add no row,
so they are never pending (Shift Compile, alarm, Pending Tasks).  A row someone typed into on such a
day stays in the DB and is not shown; the circle's own row shows only if it holds typed text.
"""
from __future__ import annotations

import calendar
import re
import threading
import time as _time
from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code

# 2026-11-20: refresh the Historical copy right after a save (routers/cb_history.py)
from routers.cb_history import refresh_after, touch as _hist_touch

router = APIRouter(prefix="/api/control-board", tags=["control-board"])

SHIFTS = ("A", "B")
PARAMS = ("MAN", "MATERIAL", "MACHINE", "METHOD",
          "TOOL_BREAKAGE", "POWER_FAILURE", "UNPLANNED_LEAVE")
CHANGE_COLS = ("MAN", "MACHINE", "METHOD", "MATERIAL", "UNEXPECTED")
STATUSES = ("RETURNED", "NOT_RETURNED")
REQUIRED = (("product", "Product Details"), ("action_taken", "Action Taken"),
            ("quality_result", "Quality Result"), ("status", "Status"))
TEXT_FIELDS = ("product", "action_taken", "quality_result", "manager")
# 2026-12-18 (operator: "4m sheet par last me status ka input hai wo tabhi hi open ho jab uske pahle wale required
# column fill ho jaye ... iski close time next day 12 baje tak"; then "Ok/ng qty required"): a Status mark needs
# these filled first (as the sheet shows them: typed, from the note / slip, or the MES value once the shift has
# ended; a Qty of 0 is filled), and Status stays open after the day's lock until 12:00 of the next working day
# (the NG Qty close, _ng_window).
ST_NEED = (("product", "Product Details"), ("action_taken", "Action Taken"), ("quality_result", "Quality Result"),
           ("ok_qty", "OK Qty"), ("ng_qty", "NG Qty"))
MAX_TEXT = 300
# 2026-11-13 (operator): every breakdown slip (Maintenance_DX auto slips in
# maintenance_db, maintenance + tool room) turns the line's "TOOL BREAKAGE /
# M/C B/D" circle red for its date / shift and gets its OWN detail row, filled
# from the slip — "breakdown slip 4M ka strong backup hai, koi gap na rahe".
SLIP_PARAM = "TOOL_BREAKAGE"
SLIP_SRC = {"maintenance": ("maintenance_auto_breakdown_slip", "M", "MAINT."),
            "toolroom": ("toolroom_auto_breakdown_slip", "T", "TOOL ROOM")}
SLIP_KEY_RE = re.compile(r"^(?:[MTC][0-9]{1,9})?$")     # C<id> = a Change Information Note row (17-Nov)
SLIP_SYNC_DAYS = 3          # besides the current month, a few days back (month change)
ALARM_EVERY_MIN = 60        # reminder while still pending
ALARM_FOR_H = 24            # stop reminding this long after the shift end
QTY_WINDOW_MIN = 15         # OK / NG Qty: shift end -15 min .. +15 min (operator, 12-Nov)
# 2026-12-16 (operator: "close ko change karke shift ke next day 12:00 baje tak … working calender consider karna,
# holiday ho toh holiday ke next day"): NG Qty stays open until 12:00 of the first working day after the shift's day
NG_CLOSE = time(12, 0)
NG_LOOK_DAYS = 31           # a working day is looked for this far ahead (else the next day)
QTY_MAX = 99999
# 2026-12-02 (operator): default Quality Result + MES OK Qty (see the module docstring)
FILL_GRACE_MIN = 15          # 3-Dec (operator): a shift's circles can be marked up to 15 min after its end
AUTO_FROM = date(2026, 12, 1)               # 3-Dec (operator): from 1-Dec, was 2-Dec
Q_MAN = "ALL PARTS CHECKED FOUND OK"
Q_BD = "100% PARTS CHECKED AND FOUND OK"
# 2026-12-16 (operator: "manpower change case me action taken me … training has been given to operator kar de and user
# chahe toh khud bhi type kar sakta hai"): default Action Taken of a MAN row; editable (not frozen), typed text wins.
# Same words as the Change Information Note's training line (control_board_cin.TRAINING_LINE).
A_MAN = "TRAINING HAS BEEN GIVEN TO OPERATOR."
# 2026-12-07 (operator: "4m change sheet me agar koi change na ho toh shift end pe auto green ho jaye"):
# see _auto_green_sweep().  The marks it writes carry AUTO_GREEN_BY (cb_approval leaves them out of
# "this week has entries", so weekly approval works as before).
AUTO_GREEN_FROM = date(2026, 12, 7)          # shifts from 07-12-2026 on; earlier days are left as they are
AUTO_GREEN_BY = "AUTO: NO CHANGE"
AUTO_GREEN_WINDOW_H = 12                     # a shift that ended up to 12 h ago (API down at its end) still gets it
_AUTO_GREEN_DONE: set = set()                # (line, date, shift) already handled in this process
# 2026-12-08 (operator): no auto green on a Sunday or a Working Calendar off day (the user fills a worked one),
# and "the line ran" = parts in the shift's own hourly columns, not the PLC's running counter (see _line_ran).
RAN_MIN_PARTS = 50                           # fewer = stray / test cycles, not a worked shift (Track Record rule)
_HOUR_COL_RE = re.compile(r"^hour_\d{4}_\d{4}_(ok|ng)$")
_HOUR_COLS: dict = {}                        # line table -> its hourly OK / NG columns (cached per process)
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_ready = False


def _ensure(cur) -> None:
    """Own tables, created once per process (catalog check first: no DDL lock
    on a table that already exists)."""
    global _ready
    if _ready:
        if not _qty_cols:
            _ensure_qty(cur)
        if not _slip_cols:
            _ensure_slip(cur)
        return
    cur.execute("""SELECT count(*) AS n FROM pg_class
                    WHERE relname IN ('mes_cb_4m_mark','mes_cb_4m_detail','mes_cb_4m_alarm','mes_cb_settings',
                                      'mes_cb_ops_cell','mes_cb_ops_alarm')
                      AND relkind = 'r'""")
    if int((cur.fetchone() or {}).get("n") or 0) < 6:
        with get_conn() as c2:                      # own transaction: committed even if the caller rolls back
            _create(c2.cursor())
    _ensure_qty(cur)
    _ensure_slip(cur)
    _ready = True


# 2026-11-12: typed OK / NG Qty.  Two nullable columns on our own table, added
# once (catalog check first, so no DDL lock once they exist; short lock timeout
# — a busy moment just retries on a later request).  Until they exist the sheet
# shows the boxes empty and a save says so; nothing else depends on them.
_qty_cols = False
_qty_tried = 0.0


def _ensure_qty(cur) -> bool:
    global _qty_cols, _qty_tried
    if _qty_cols:
        return True
    try:
        cur.execute("""SELECT count(*) AS n FROM pg_attribute
                        WHERE attrelid = 'mes_cb_4m_detail'::regclass
                          AND attname IN ('ok_qty', 'ng_qty') AND NOT attisdropped""")
        if int((cur.fetchone() or {}).get("n") or 0) >= 2:
            _qty_cols = True
            return True
    except Exception as e:
        print(f"[4M] qty column check failed: {str(e)[:120]}", flush=True)
        return False
    if _time.time() - _qty_tried < 300:
        return False
    _qty_tried = _time.time()
    try:
        with get_conn() as c2:
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '2s'")
            k.execute("""ALTER TABLE mes_cb_4m_detail ADD COLUMN IF NOT EXISTS ok_qty INTEGER,
                                                  ADD COLUMN IF NOT EXISTS ng_qty INTEGER""")
        _qty_cols = True
        print("[4M] OK / NG Qty columns added to mes_cb_4m_detail", flush=True)
    except Exception as e:
        print(f"[4M] OK / NG Qty columns not added yet (retry later): {str(e)[:120]}", flush=True)
    return _qty_cols


# 2026-11-13: breakdown-slip rows.  mes_cb_4m_detail gets slip_key ('' = the
# circle's own row, 'M<id>' / 'T<id>' = a maintenance / tool room slip) in its
# primary key, so one red circle can hold one row per slip; mes_cb_4m_slip
# links each slip to its line / date / shift and keeps the slip's text.  Done
# once, in its own transaction, short lock timeout, retried every 5 min.
_slip_cols = False
_slip_tried = 0.0


def _ensure_slip(cur) -> bool:
    global _slip_cols, _slip_tried
    if _slip_cols:
        return True
    try:
        cur.execute("""SELECT
              (SELECT count(*) FROM pg_attribute WHERE attrelid = 'mes_cb_4m_detail'::regclass
                  AND attname = 'slip_key' AND NOT attisdropped) AS col,
              (SELECT count(*) FROM pg_index i JOIN pg_attribute a
                   ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                WHERE i.indrelid = 'mes_cb_4m_detail'::regclass AND i.indisprimary
                  AND a.attname = 'slip_key') AS pk,
              (SELECT count(*) FROM pg_class WHERE relname = 'mes_cb_4m_slip' AND relkind = 'r') AS tbl""")
        r = cur.fetchone() or {}
        if r.get("col") and r.get("pk") and r.get("tbl"):
            _slip_cols = True
            return True
    except Exception as e:
        print(f"[4M] slip column check failed: {str(e)[:120]}", flush=True)
        return False
    if _time.time() - _slip_tried < 300:
        return False
    _slip_tried = _time.time()
    try:
        with get_conn() as c2:
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '2s'")
            k.execute("ALTER TABLE mes_cb_4m_detail ADD COLUMN IF NOT EXISTS slip_key VARCHAR(20) NOT NULL DEFAULT ''")
            k.execute("""SELECT c.conname,
                                bool_or(a.attname = 'slip_key') AS has
                           FROM pg_constraint c
                           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
                          WHERE c.conrelid = 'mes_cb_4m_detail'::regclass AND c.contype = 'p'
                          GROUP BY c.conname""")
            pk = k.fetchone()
            if not pk or not pk[1]:
                if pk:
                    k.execute(f'ALTER TABLE mes_cb_4m_detail DROP CONSTRAINT "{pk[0]}"')
                k.execute("ALTER TABLE mes_cb_4m_detail ADD PRIMARY KEY (line_id, mark_date, shift_name, param, slip_key)")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_4m_slip (
                           src          VARCHAR(12) NOT NULL,
                           slip_id      INTEGER NOT NULL,
                           line_id      INTEGER NOT NULL,
                           mark_date    DATE NOT NULL,
                           shift_name   VARCHAR(10) NOT NULL,
                           slip_line    TEXT,
                           machine      TEXT,
                           problem      TEXT,
                           observed     TEXT,
                           action       TEXT,
                           model        TEXT,
                           bd_start     TEXT,
                           bd_ok        TEXT,
                           downtime_min INTEGER,
                           stage        TEXT,
                           andon_event_id INTEGER,
                           slip_created TIMESTAMPTZ,
                           linked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                           synced_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                           PRIMARY KEY (src, slip_id))""")
            k.execute("CREATE INDEX IF NOT EXISTS ix_cb_4m_slip_line ON mes_cb_4m_slip (line_id, mark_date, shift_name)")
            c2.commit()
        _slip_cols = True
        print("[4M] breakdown-slip link ready (mes_cb_4m_detail.slip_key + mes_cb_4m_slip)", flush=True)
    except Exception as e:
        print(f"[4M] breakdown-slip link not ready yet (retry later): {str(e)[:160]}", flush=True)
    return _slip_cols


def _qty_window(end: Optional[datetime]):
    """(open_from, open_to) of the OK / NG Qty boxes for a shift ending at `end`."""
    if not end:
        return None, None
    return end - timedelta(minutes=QTY_WINDOW_MIN), end + timedelta(minutes=QTY_WINDOW_MIN)


def _next_working(cur, d: date, cache: dict) -> date:
    """The first Working Calendar working day after d (holidays / weekly off skipped); d + 1 when none is found."""
    if d not in cache:
        from routers.working_calendar import is_working          # savepoint-safe; falls back to "not Sunday"
        x = d + timedelta(days=1)
        for _ in range(NG_LOOK_DAYS):
            if is_working(cur, x):
                break
            x += timedelta(days=1)
        else:
            x = d + timedelta(days=1)
        cache[d] = x
    return cache[d]


def _ng_window(cur, d: date, end: Optional[datetime], cache: dict):
    """2026-12-16: (open_from, open_to) of the NG Qty box of the shift of production day d ending at `end`:
    15 min before the shift end (as OK Qty) until 12:00 of the first working day after d."""
    if not end:
        return None, None
    return end - timedelta(minutes=QTY_WINDOW_MIN), datetime.combine(_next_working(cur, d, cache), NG_CLOSE)


def _st_need(cur, k: tuple, skey: str, sets: dict, end: Optional[datetime], now: datetime) -> list:
    """2026-12-18: the ST_NEED labels still empty for the row k / skey, with this save's own values on top."""
    r = next((x for x in _rows(cur, k[0], k[1], k[1], k[2])
              if x["param"] == k[3] and (x.get("slip_key") or "") == skey), None) or {}
    hide = set(r.get("_mes") or ()) if not (end and now >= end) else set()   # MES default not shown yet
    out = []
    for key, label in ST_NEED:
        v = sets[key] if key in sets else (None if key in hide else r.get(key))
        if v is None or not str(v).strip():
            out.append(label)
    return out


def _and(labels: list) -> str:
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


def _qty_open(end: Optional[datetime], now: datetime) -> bool:
    a, b = _qty_window(end)
    return bool(a and a <= now <= b)


def _create(cur) -> None:
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_4m_mark (
                     line_id    INTEGER NOT NULL,
                     mark_date  DATE NOT NULL,
                     shift_name VARCHAR(10) NOT NULL,
                     param      VARCHAR(20) NOT NULL,
                     state      VARCHAR(10) NOT NULL,
                     updated_by TEXT,
                     updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                     PRIMARY KEY (line_id, mark_date, shift_name, param))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_4m_detail (
                     line_id        INTEGER NOT NULL,
                     mark_date      DATE NOT NULL,
                     shift_name     VARCHAR(10) NOT NULL,
                     param          VARCHAR(20) NOT NULL,
                     change_col     VARCHAR(12),
                     change_text    TEXT,
                     product        TEXT,
                     action_taken   TEXT,
                     quality_result TEXT,
                     manager        TEXT,
                     status         VARCHAR(14),
                     updated_by     TEXT,
                     updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                     PRIMARY KEY (line_id, mark_date, shift_name, param))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_4m_alarm (
                     line_id    INTEGER NOT NULL,
                     mark_date  DATE NOT NULL,
                     shift_name VARCHAR(10) NOT NULL,
                     first_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                     last_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                     sent       INTEGER NOT NULL DEFAULT 1,
                     PRIMARY KEY (line_id, mark_date, shift_name))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_settings (
                     key        TEXT PRIMARY KEY,
                     value      BOOLEAN NOT NULL,
                     updated_by TEXT,
                     updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
    # Operator Visualization Sheet: one row per filled cell of a line's month sheet
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_ops_cell (
                     line_id    INTEGER NOT NULL,
                     month      CHAR(7) NOT NULL,
                     sheet_no   SMALLINT NOT NULL,
                     cell_key   VARCHAR(16) NOT NULL,
                     value      TEXT NOT NULL DEFAULT '',
                     set_date   DATE,
                     set_shift  VARCHAR(10),
                     updated_by TEXT,
                     updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                     PRIMARY KEY (line_id, month, sheet_no, cell_key))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_ops_alarm (
                     line_id    INTEGER NOT NULL,
                     mark_date  DATE NOT NULL,
                     shift_name VARCHAR(10) NOT NULL,
                     first_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                     last_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                     sent       INTEGER NOT NULL DEFAULT 1,
                     PRIMARY KEY (line_id, mark_date, shift_name))""")


# 2026-11-10 (operator): the Control Board documents are still in development —
# Admin → Admin → Control Board switches their shift-close rules on / off.
SETTINGS = {
    "4m_close_block": "Shift Compile cannot close a shift while a 4M change of that shift is open",
    "4m_alarm": "Line-team alarm at shift end (then hourly) while a 4M change is open",
    "ops_close_block": "Shift Compile cannot close a shift of a running line while the day's operator status is not filled",
    "ops_alarm": "Line-team alarm at shift end (then hourly) while the day's operator status is not filled",
    # 2026-11-17 (operator): Change Information Note — compulsory on the first day of
    # a ● / □ operator and for an operator from another line / zone (routers/control_board_cin)
    "cin_close_block": "Shift Compile cannot close a shift while a Change Information Note of that shift "
                       "(new / training / other-line operator) has Part A open",
    "cin_alarm": "Line-team alarm as soon as a Change Information Note is needed (then hourly) until Part A is filled",
    "cin_quality_alert": "Urgent alert to Quality when a Change Information Note is needed, and again when Part A is filled",
}


def _settings(cur) -> dict:
    """Current switches (default ON = the rules as built)."""
    out = {k: True for k in SETTINGS}
    try:
        _ensure(cur)
        cur.execute("SELECT key, value FROM mes_cb_settings WHERE key = ANY(%s)", (list(SETTINGS),))
        for r in cur.fetchall():
            out[r["key"]] = bool(r["value"])
    except Exception as e:                                   # a settings hiccup never blocks anything new
        print(f"[4M] settings read failed: {str(e)[:120]}", flush=True)
    return out


def _label(d: date, shift: str) -> str:
    return f"{d.strftime('%d-%m-%Y')} ({shift})"


def _shift_ends(cur, line_id: int) -> dict:
    cur.execute("""SELECT shift_name, end_time, crosses_midnight FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name = ANY(%s)""", (line_id, list(SHIFTS)))
    return {r["shift_name"]: (r["end_time"], bool(r["crosses_midnight"])) for r in cur.fetchall()}


def _end_dt(ends: dict, d: date, shift: str) -> Optional[datetime]:
    e = ends.get(shift)
    if not e or e[0] is None:
        return None
    dt = datetime.combine(d, e[0])
    return dt + timedelta(days=1) if e[1] else dt


def _current_shift(cur, line_id: int, now: Optional[datetime] = None, grace_min: int = 0):
    """(record_date, shift, end) of the production shift running now on this line
    (shift timing from mes_shift_configs; B after midnight = the day it began).
    2026-12-03: grace_min > 0 — when no shift is running, the shift that ended less than
    grace_min minutes ago still counts (operator: fill up to 15 min after the shift end)."""
    now = now or datetime.now()
    cur.execute("""SELECT shift_name, start_time, end_time, crosses_midnight FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name = ANY(%s)""", (line_id, list(SHIFTS)))
    after = None
    for r in cur.fetchall():
        if r["start_time"] is None or r["end_time"] is None:
            continue
        for d in (now.date(), now.date() - timedelta(days=1)):
            st = datetime.combine(d, r["start_time"])
            en = datetime.combine(d, r["end_time"]) + timedelta(days=1 if r["crosses_midnight"] else 0)
            if st <= now < en:
                return d, r["shift_name"], en
            if grace_min and en <= now < en + timedelta(minutes=grace_min):
                after = (d, r["shift_name"], en)
    return after


def _prod_today(cur, line_id: int, now: Optional[datetime] = None) -> date:
    """2026-11-13 (operator: manual entries editable "today ke liye hi", never back
    dated): the line's PRODUCTION day — from its first shift start (08:30) to the
    next, so the night shift still fills its own date after midnight."""
    from routers.control_board_cells import prod_day_fn
    return prod_day_fn(cur, line_id)(now or datetime.now())


def _no_future(cur, line_id: int, d: date, what: str = "filled") -> None:
    """2026-11-14 (operator: "future date ka data bhi fill ho raha hai"): a day
    after the line's production day is never filled — admin included."""
    if d > _prod_today(cur, line_id):
        raise HTTPException(409, f"Future dates cannot be {what}.")


def _reopen_days(cur, doc: str, line_id: int, y: int, m: int) -> set:
    """2026-11-28 (operator: a rejected weekly sheet goes back to the line leader for correction):
    the days of this sheet's REJECTED weeks in the month (cb_approval) — open again until it is
    sent again.  doc: "4m" or "operator"."""
    try:
        from routers.cb_approval import reopen_ranges
        out = set()
        for a, b in reopen_ranges(cur, doc, line_id, f"{y:04d}-{m:02d}"):
            d = a
            while d <= b:
                if (d.year, d.month) == (y, m):
                    out.add(d.day)
                d += timedelta(days=1)
        return out
    except Exception as e:                     # never break the sheet
        print(f"[4M] reopen lookup skipped: {str(e)[:120]}", flush=True)
        return set()


def _reopened(cur, doc: str, line_id: int, d: date) -> bool:
    return d.day in _reopen_days(cur, doc, line_id, d.year, d.month)


def _admin(user) -> bool:
    """2026-11-13 (operator): the admin login may edit every Control Board sheet
    on any day (circles, rows, OK / NG Qty, Operator sheet).  Data that comes
    automatically (breakdown slips) stays frozen for everyone."""
    from routers.control_board_cells import is_admin
    return is_admin(user)


def _missing(row: dict) -> list:
    return [label for key, label in REQUIRED if not (row.get(key) or "").strip()]


def _slip_key(src: str, slip_id) -> str:
    return SLIP_SRC.get(src, ("", "?", ""))[1] + str(slip_id)


def _slip_text(sl: dict) -> str:
    """Unexpected Change Details of a slip row (operator 13-Nov): only the
    machine number and the problem PRODUCTION reported, shown once production
    has filled its half of the slip (CAPITALS, like every 4M entry)."""
    if str(sl.get("stage") or "").upper() == "PENDING_PRODUCTION":
        return ""
    parts = [str(sl.get("machine") or "").strip(), str(sl.get("problem") or "").strip()]
    return re.sub(r"\s+", " ", " - ".join(x for x in parts if x)).strip().upper()[:MAX_TEXT]


_DETAIL_KEYS = ("change_col", "change_text", "product", "action_taken", "quality_result",
                "manager", "status", "ok_qty", "ng_qty")


def _has_content(d: Optional[dict]) -> bool:
    return bool(d) and any(d.get(k) not in (None, "") for k in _DETAIL_KEYS)


def _rows(cur, line_id: int, d0: date, d1: date, shift: Optional[str] = None) -> list:
    """Red marks in [d0, d1] (optionally one shift) with their details, in sheet
    order: date, A before B, then the sheet's row order.  A TOOL BREAKAGE / M/C
    B/D circle with breakdown slips gives one row per slip (filled from the
    slip), plus its own row only if someone typed into it."""
    q = "d.ok_qty, d.ng_qty" if _qty_cols else "NULL::int AS ok_qty, NULL::int AS ng_qty"
    sk = "d.slip_key" if _slip_cols else "''::text AS slip_key"
    cur.execute("""SELECT m.mark_date, m.shift_name, m.param FROM mes_cb_4m_mark m
                    WHERE m.line_id = %s AND m.state = 'red' AND m.mark_date BETWEEN %s AND %s
                      AND (%s::text IS NULL OR m.shift_name = %s)""",
                (line_id, d0, d1, shift, shift))
    marks = [(r["mark_date"], r["shift_name"], r["param"]) for r in cur.fetchall()]
    if not marks:
        return []
    cur.execute(f"""SELECT d.mark_date, d.shift_name, d.param, {sk}, d.change_col, d.change_text, d.product,
                           d.action_taken, d.quality_result, d.manager, d.status, {q}
                      FROM mes_cb_4m_detail d
                     WHERE d.line_id = %s AND d.mark_date BETWEEN %s AND %s
                       AND (%s::text IS NULL OR d.shift_name = %s)""",
                (line_id, d0, d1, shift, shift))
    det = {(r["mark_date"], r["shift_name"], r["param"], r["slip_key"] or ""): dict(r) for r in cur.fetchall()}
    slips = {}
    if _slip_cols:
        cur.execute("""SELECT * FROM mes_cb_4m_slip
                        WHERE line_id = %s AND mark_date BETWEEN %s AND %s
                          AND (%s::text IS NULL OR shift_name = %s)
                        ORDER BY slip_created NULLS LAST, slip_id""",
                    (line_id, d0, d1, shift, shift))
        for r in cur.fetchall():
            slips.setdefault((r["mark_date"], r["shift_name"]), []).append(dict(r))
    # 2026-11-17 (operator): a Change Information Note (new / training / other-line
    # operator) keeps the MAN circle red and fills its own row, like a slip
    cins = {}
    if _slip_cols:
        try:
            from routers.control_board_cin import rows_for_4m
            cins = rows_for_4m(cur, line_id, d0, d1, shift)
        except Exception as e:                                # never break the 4M sheet
            print(f"[4M] CIN rows skipped: {str(e)[:120]}", flush=True)
    out = []
    for md, sh, p in marks:
        base = {"mark_date": md, "shift_name": sh, "param": p}
        here = slips.get((md, sh), []) if p == SLIP_PARAM else []
        for n, sl in enumerate(here):
            key = _slip_key(sl["src"], sl["slip_id"])
            d = det.get((md, sh, p, key)) or {}
            model = (sl.get("model") or "").strip().upper()
            action = (sl.get("action") or "").strip().upper()
            out.append({**base, **{k: d.get(k) for k in _DETAIL_KEYS}, "_o": n,
                        "slip_key": key, "change_col": "UNEXPECTED", "change_text": _slip_text(sl),
                        # 2026-11-13 (operator): data that comes automatically is frozen —
                        # the slip's model / action win over anything typed earlier
                        "product": model or d.get("product") or None,
                        "action_taken": action or d.get("action_taken") or None,
                        "auto": {"product": bool(model), "action_taken": bool(action)},
                        "slip": {"src": sl["src"], "id": sl["slip_id"], "key": key,
                                 "no": f"{SLIP_SRC[sl['src']][2]} #{sl['slip_id']}" if sl["src"] in SLIP_SRC else str(sl["slip_id"]),
                                 "stage": sl.get("stage"), "machine": sl.get("machine"),
                                 "bd_start": sl.get("bd_start"), "bd_ok": sl.get("bd_ok"),
                                 "downtime_min": sl.get("downtime_min")}})
        # 2026-12-03 (operator): a note's later span days (2..7 after ●, 2..3 after □) keep the
        # MAN circle red but add no details row — the row is on the note's first day only
        span_c = cins.get((md, sh), []) if p == "MAN" else []
        here_c = [cr for cr in span_c if int((cr.get("cin") or {}).get("day") or 1) <= 1]
        for n, cr in enumerate(here_c):
            key = f"C{cr['id']}"
            d = det.get((md, sh, p, key)) or {}
            v = cr["v4m"]
            out.append({**base, **{k: d.get(k) for k in _DETAIL_KEYS}, "_o": n,
                        "slip_key": key, "change_col": "MAN", "change_text": v["text"],
                        # what the note holds is frozen; the rest is typed in the 4M row
                        "product": v["product"] or d.get("product") or None,
                        "action_taken": v["action"] or d.get("action_taken") or None,
                        "quality_result": v["quality"] or d.get("quality_result") or None,
                        "ok_qty": v["ok"] if v["ok"] is not None else d.get("ok_qty"),
                        "ng_qty": v["ng"] if v["ng"] is not None else d.get("ng_qty"),
                        "auto": {"product": bool(v["product"]), "action_taken": bool(v["action"]),
                                 "quality_result": bool(v["quality"]), "ok_qty": v["ok"] is not None,
                                 "ng_qty": v["ng"] is not None},
                        "slip": None, "cin": cr["cin"]})
        here = here or here_c
        own = det.get((md, sh, p, ""))
        if (not here and not span_c) or _has_content(own):
            out.append({**base, **{k: (own or {}).get(k) for k in _DETAIL_KEYS}, "_o": 9999,
                        "slip_key": "", "slip": None, "auto": {}})
    out.sort(key=lambda r: (r["mark_date"], SHIFTS.index(r["shift_name"]) if r["shift_name"] in SHIFTS else 9,
                            PARAMS.index(r["param"]) if r["param"] in PARAMS else 99, r["_o"]))
    try:
        cur.execute("SAVEPOINT _4m_auto")
        _auto_fill(cur, line_id, out)
        cur.execute("RELEASE SAVEPOINT _4m_auto")
    except Exception as e:                                    # never break the 4M sheet
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _4m_auto")
            cur.execute("RELEASE SAVEPOINT _4m_auto")
        except Exception:
            pass
        print(f"[4M] auto Quality / OK Qty skipped: {str(e)[:120]}", flush=True)
    return out


def _auto_fill(cur, line_id: int, rows: list) -> None:
    """2026-12-02 (operator): default Quality Result and the MES OK Qty of MAN and
    breakdown rows (from AUTO_FROM); 16-Dec: default Action Taken of MAN rows.  Changes `rows` in place, reads only."""
    todo = [r for r in rows if r["mark_date"] >= AUTO_FROM and r["param"] in ("MAN", SLIP_PARAM)]
    if not todo:
        return
    for r in todo:
        r["auto"] = dict(r.get("auto") or {})
        if not (r.get("quality_result") or "").strip():
            r["quality_result"] = Q_MAN if r["param"] == "MAN" else Q_BD
            r.setdefault("_mes", set()).add("quality_result")      # 3-Dec: shown once the shift has ended
        if r["param"] == "MAN" and not (r.get("action_taken") or "").strip() and not r["auto"].get("action_taken"):
            r["action_taken"] = A_MAN                                 # 16-Dec: shown at once, the user may type over it
    cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
    tbl = (cur.fetchone() or {}).get("db_table_name") or ""
    if not _TABLE_RE.match(tbl):
        return
    ct = tbl + "_ct_log"
    cur.execute("SELECT to_regclass(%s) AS t, to_regclass(%s) AS c", (tbl, ct))
    ex = cur.fetchone() or {}
    # MAN: the shift's OK total (the shift row, as every dashboard shows it)
    man = sorted({(r["mark_date"], r["shift_name"]) for r in todo
                  if r["param"] == "MAN" and not r["auto"].get("ok_qty")})
    tot = {}
    if man and ex.get("t"):
        cur.execute(f"""SELECT DISTINCT ON (record_date, shift_name) record_date, shift_name, ok_count
                          FROM {tbl} WHERE record_date = ANY(%s) AND shift_name = ANY(%s)
                         ORDER BY record_date, shift_name, id DESC""",
                    (sorted({k[0] for k in man}), list(SHIFTS)))
        tot = {(x["record_date"], x["shift_name"]): x["ok_count"] for x in cur.fetchall()}
    cur.execute("""SELECT shift_name, start_time, crosses_midnight FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name = ANY(%s)""", (line_id, list(SHIFTS)))
    starts = {x["shift_name"]: (x["start_time"], bool(x["crosses_midnight"])) for x in cur.fetchall()}
    tails = {}
    for r in todo:
        if r["auto"].get("ok_qty"):
            continue                                          # the Change Information Note's own count
        md, sh = r["mark_date"], r["shift_name"]
        if r["param"] == "MAN":
            v = tot.get((md, sh))
            if v is not None:
                r["ok_qty"] = int(v)
                r["auto"]["ok_qty"] = True
                r.setdefault("_mes", set()).add("ok_qty")
                r["auto_tip"] = {"ok_qty": "OK production of the whole shift (from MES)"}
            continue
        sl = r.get("slip") or {}
        m = re.match(r"^\s*(\d{1,2}):(\d{2})", str(sl.get("bd_ok") or ""))
        if not m or not ex.get("c"):
            continue
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh > 23 or mm > 59:
            continue
        bd_end = datetime.combine(md, datetime.min.time()).replace(hour=hh, minute=mm)
        st = starts.get(sh)
        if st and st[0] is not None and st[1] and bd_end.time() < st[0]:
            bd_end += timedelta(days=1)                       # B shift, after midnight
        cur.execute(f"""SELECT count(*) AS n FROM {ct}
                         WHERE record_date = %s AND shift_name = %s AND ts >= %s
                           AND NOT COALESCE(is_ng, FALSE)""", (md, sh, bd_end))
        n = int((cur.fetchone() or {}).get("n") or 0)
        if (md, sh) not in tails:
            from routers.shift_tail import tail_ct_ids
            tails[(md, sh)] = tail_ct_ids(cur, line_id, md, sh)
        if tails[(md, sh)]:
            cur.execute(f"""SELECT count(*) AS n FROM {ct} WHERE id = ANY(%s) AND ts >= %s
                               AND NOT COALESCE(is_ng, FALSE)""", (tails[(md, sh)], bd_end))
            n += int((cur.fetchone() or {}).get("n") or 0)
        r["ok_qty"] = n
        r["auto"]["ok_qty"] = True
        r.setdefault("_mes", set()).add("ok_qty")
        r["auto_tip"] = {"ok_qty": f"OK production from the breakdown end ({hh:02d}:{mm:02d}) "
                                   "to the shift end (from MES)"}


def _slips_linked(cur, line_id: int, d: date, shift: str) -> list:
    if not _slip_cols:
        return []
    cur.execute("""SELECT src, slip_id FROM mes_cb_4m_slip
                    WHERE line_id = %s AND mark_date = %s AND shift_name = %s ORDER BY slip_id""",
                (line_id, d, shift))
    return [_slip_key(r["src"], r["slip_id"]) for r in cur.fetchall()]


def pending_4m(cur, line_id: int, d: date, shift: str) -> list:
    """Red circles of this line / date / shift still missing a compulsory field
    — [{label, param, missing:[...]}].  Used by Shift Compile (close gate)."""
    base = (shift or "").upper()
    if base.endswith("_OT"):
        base = base[:-3]
    if base not in SHIFTS:
        return []
    if not _settings(cur).get("4m_close_block", True):
        return []
    try:
        _ensure(cur)
        rows = _rows(cur, line_id, d, d, base)
    except Exception as e:                                    # never break Shift Compile
        print(f"[4M] pending check failed: {str(e)[:120]}", flush=True)
        return []
    out = []
    for r in rows:
        miss = _missing(r)
        if miss:
            out.append({"label": _label(r["mark_date"], r["shift_name"]),
                        "param": r["param"], "missing": miss})
    return out


@router.get("/4m")
def get_4m(line_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
           user=Depends(get_current_user)):
    y, m = int(month[:4]), int(month[5:7])
    if not (1 <= m <= 12):
        raise HTTPException(400, "month must be YYYY-MM")
    ndays = calendar.monthrange(y, m)[1]
    d0, d1 = date(y, m, 1), date(y, m, ndays)
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
        line = cur.fetchone()
        if not line:
            raise HTTPException(404, "Line not found")
        cur.execute("""SELECT mark_date, shift_name, param, state FROM mes_cb_4m_mark
                        WHERE line_id = %s AND mark_date BETWEEN %s AND %s""", (line_id, d0, d1))
        marks = {s: {} for s in SHIFTS}
        for r in cur.fetchall():
            if r["shift_name"] in marks:
                marks[r["shift_name"]].setdefault(r["param"], {})[str(r["mark_date"].day)] = r["state"]
        rows = _rows(cur, line_id, d0, d1)
        ends = _shift_ends(cur, line_id)
        cs = _current_shift(cur, line_id, now, grace_min=FILL_GRACE_MIN)   # 3-Dec: + 15 min after the end
        ptoday = _prod_today(cur, line_id, now)
        adm = _admin(user)
        back = _reopen_days(cur, "4m", line_id, y, m)          # 28-Nov: rejected weeks, open again
        keys = sorted({(r["mark_date"], r["shift_name"]) for r in rows})
        _wd: dict = {}                                          # 2026-12-16: NG Qty window per shift
        ngw = {kk: _ng_window(cur, kk[0], _end_dt(ends, *kk), _wd) for kk in keys}
        sup = {}
        if keys:
            cur.execute("""SELECT sa.shift_date, sa.shift_name, a.username
                             FROM mes_leader_shift_alloc sa JOIN mes_admin a ON a.id = sa.leader_id
                            WHERE sa.line_id = %s AND sa.shift_date BETWEEN %s AND %s""", (line_id, d0, d1))
            sup = {(r["shift_date"], r["shift_name"]): sheet_name(r["username"]).upper() for r in cur.fetchall()}
    out_rows, n_pend = [], 0
    for r in rows:
        k = (r["mark_date"], r["shift_name"])
        end = _end_dt(ends, *k)
        ended = bool(end and now >= end)
        miss = _missing(r)
        pend = ended and bool(miss)
        n_pend += pend
        qa, qb = _qty_window(end)
        # 2026-12-03 (operator: "shift end pe hi fill honge"): the MES Quality Result / OK Qty of a
        # shift still running are not shown yet (the sheet says "Fills at shift end"); they count as
        # filled for the missing / pending checks, so nothing nags before the end
        hide = set(r.get("_mes") or ()) if not ended else set()
        out_rows.append({
            "key": f"{r['mark_date']}|{r['shift_name']}|{r['param']}" + (f"|{r['slip_key']}" if r.get("slip_key") else ""),
            "slip_key": r.get("slip_key") or "", "slip": r.get("slip"), "auto": r.get("auto") or {},
            "auto_tip": {k: v for k, v in (r.get("auto_tip") or {}).items() if k not in hide},
            "auto_at_end": sorted(hide),
            "cin": r.get("cin"),
            "date": str(r["mark_date"]), "shift": r["shift_name"], "param": r["param"],
            "label": _label(*k),
            "change_col": r["change_col"], "change_text": r["change_text"] or "",
            "product": r["product"] or "", "action_taken": r["action_taken"] or "",
            "quality_result": "" if "quality_result" in hide else (r["quality_result"] or ""),
            "manager": r["manager"] or "",
            "status": r["status"] or "",
            "supervisor": sup.get(k, ""), "ok_qty": None if "ok_qty" in hide else r.get("ok_qty"),
            "ng_qty": r.get("ng_qty"),
            # typed OK / NG Qty: open from 15 min before to 15 min after the shift end,
            # also when the rest of the row is locked
            "qty_open": (adm and r["mark_date"] <= ptoday) or _qty_open(end, now),
            "qty_from": qa.isoformat(timespec="minutes") if qa else None,
            "qty_to": qb.isoformat(timespec="minutes") if qb else None,
            # 2026-12-16 (operator): NG Qty from 15 min before the shift end to 12:00 of the next working day
            "ng_open": (adm and r["mark_date"] <= ptoday) or bool(ngw.get(k, (None, None))[0]
                                                               and ngw[k][0] <= now <= ngw[k][1]),
            "ng_from": ngw[k][0].isoformat(timespec="minutes") if ngw.get(k, (None, None))[0] else None,
            "ng_to": ngw[k][1].isoformat(timespec="minutes") if ngw.get(k, (None, None))[1] else None,
            # 2026-12-18 (operator): Status open while the row is editable, else until 12:00 of the next working day
            "st_open": (adm and r["mark_date"] <= ptoday)
                       or bool(cs and (r["mark_date"], r["shift_name"]) == (cs[0], cs[1]))
                       or r["mark_date"] == ptoday
                       or (r["mark_date"].day in back and r["mark_date"] <= ptoday)
                       or bool(ngw.get(k, (None, None))[1] and r["mark_date"] <= ptoday and now <= ngw[k][1]),
            "st_to": ngw[k][1].isoformat(timespec="minutes") if ngw.get(k, (None, None))[1] else None,
            "shift_end": end.isoformat() if end else None, "shift_ended": ended,
            "missing": miss, "pending": pend,
            # 2026-11-13 (operator): rows of today (production day) only — a
            # change of an earlier day is locked, open or not
            "editable": (adm and r["mark_date"] <= ptoday)
                        or bool(cs and (r["mark_date"], r["shift_name"]) == (cs[0], cs[1]))
                        or r["mark_date"] == ptoday
                        or (r["mark_date"].day in back and r["mark_date"] <= ptoday),
        })
    current = ({"date": str(cs[0]), "shift": cs[1], "label": _label(cs[0], cs[1]),
                "end": cs[2].isoformat(timespec="seconds")} if cs else None)
    return {"line_id": line_id, "line_name": line["line_name"], "month": month, "days": ndays,
            "marks": marks, "rows": out_rows, "pending": n_pend, "current": current,
            "reopen": sorted(back),
            "today": ptoday.isoformat(), "admin": adm, "now": now.isoformat(timespec="seconds")}


@router.get("/4m/settings")
def get_settings(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        vals = _settings(cur)
        cur.execute("SELECT key, updated_by, updated_at FROM mes_cb_settings WHERE key = ANY(%s)", (list(SETTINGS),))
        meta = {r["key"]: r for r in cur.fetchall()}
    return {"settings": [{"key": k, "label": SETTINGS[k], "on": vals[k],
                          "updated_by": (meta.get(k) or {}).get("updated_by"),
                          "updated_at": (meta[k]["updated_at"].isoformat(timespec="seconds") if k in meta else None)}
                         for k in SETTINGS]}


class SettingBody(BaseModel):
    key: str
    on: bool


@router.put("/4m/settings")
def put_setting(body: SettingBody, admin=Depends(require_admin)):
    if body.key not in SETTINGS:
        raise HTTPException(400, "unknown setting")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""INSERT INTO mes_cb_settings (key, value, updated_by) VALUES (%s,%s,%s)
                       ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by,
                                                       updated_at=now()""",
                    (body.key, body.on, admin.get("username")))
        conn.commit()
    print(f"[4M] setting {body.key} -> {'ON' if body.on else 'OFF'} by {admin.get('username')}", flush=True)
    return get_settings(user=admin)


def _key(line_id, d: str, shift: str, param: str):
    try:
        dd = date.fromisoformat(d)
    except Exception:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    if shift not in SHIFTS:
        raise HTTPException(400, "shift must be A or B")
    if param not in PARAMS:
        raise HTTPException(400, "unknown 4M row")
    return int(line_id), dd, shift, param


class MarkBody(BaseModel):
    line_id: int
    date: str
    shift: str
    param: str
    state: str


@router.put("/4m/mark")
@refresh_after(lambda kw, out: [(kw["body"].line_id, str(kw["body"].date)[:7], {"4m"})])
def put_mark(body: MarkBody, user=Depends(get_current_user)):
    k = _key(body.line_id, body.date, body.shift, body.param)
    state = (body.state or "").lower()
    if state not in ("blank", "green", "red"):
        raise HTTPException(400, "state must be blank, green or red")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        _no_future(cur, k[0], k[1], "marked")
        cs = _current_shift(cur, k[0], grace_min=FILL_GRACE_MIN)            # 3-Dec: + 15 min after the end
        if not _admin(user) and (not cs or (k[1], k[2]) != (cs[0], cs[1])) and not _reopened(cur, "4m", k[0], k[1]):
            raise HTTPException(409, ("Only the running shift can be marked: " + _label(cs[0], cs[1])) if cs
                                else "No shift is running now: circles can be marked during the shift "
                                     f"and up to {FILL_GRACE_MIN} min after it.")
        if state != "red" and k[3] == SLIP_PARAM:
            linked = _slips_linked(cur, k[0], k[1], k[2])
            if linked:
                raise HTTPException(409, "This circle is linked to breakdown slip(s) "
                                         + ", ".join(linked) + ": it stays red.")
        if state != "red" and k[3] == "MAN":
            from routers.control_board_cin import linked as _cin_linked, _no as _cin_no
            ids = _cin_linked(cur, k[0], k[1], k[2])
            if ids:
                raise HTTPException(409, "This circle is linked to Change Information Note(s) "
                                         + ", ".join(_cin_no(i) for i in ids) + ": it stays red.")
        if state == "blank":
            cur.execute("""DELETE FROM mes_cb_4m_mark WHERE line_id=%s AND mark_date=%s
                             AND shift_name=%s AND param=%s""", k)
        else:
            cur.execute("""INSERT INTO mes_cb_4m_mark (line_id, mark_date, shift_name, param, state, updated_by)
                           VALUES (%s,%s,%s,%s,%s,%s)
                           ON CONFLICT (line_id, mark_date, shift_name, param)
                           DO UPDATE SET state=EXCLUDED.state, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                        k + (state, user.get("username")))
        conn.commit()
    # a filled detail row is kept when its circle goes back from red, and
    # comes back with it — never lost by a stray click
    return {"ok": True, "saved_at": datetime.now().isoformat(timespec="seconds")}


class RowBody(BaseModel):
    line_id: int
    date: str
    shift: str
    param: str
    fields: dict
    slip_key: str = ""


def _clean(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().upper()[:MAX_TEXT]


@router.put("/4m/row")
@refresh_after(lambda kw, out: [(kw["body"].line_id, str(kw["body"].date)[:7], {"4m"})])
def put_row(body: RowBody, user=Depends(get_current_user)):
    k = _key(body.line_id, body.date, body.shift, body.param)
    f = body.fields or {}
    skey = (body.slip_key or "").strip().upper()
    if not SLIP_KEY_RE.match(skey):
        raise HTTPException(400, "bad slip key")
    if skey and "change" in f:
        raise HTTPException(409, "The change details of this row come from the "
                                 + ("Change Information Note." if skey[:1] == "C" else "breakdown slip."))
    sets = {}
    if "change" in f:
        ch = f.get("change") or {}
        col = str(ch.get("col") or "").upper() or None
        text = _clean(ch.get("text"))
        if col is not None and col not in CHANGE_COLS:
            raise HTTPException(400, "unknown change column")
        # one change column per row: the new one replaces the old (text and column)
        sets["change_col"] = col if text else None
        sets["change_text"] = text or None
    for name in TEXT_FIELDS:
        if name in f:
            sets[name] = _clean(f.get(name)) or None
    if "status" in f:
        st = str(f.get("status") or "").upper().replace("-", "_") or None
        if st is not None and st not in STATUSES:
            raise HTTPException(400, "status must be RETURNED or NOT_RETURNED")
        sets["status"] = st
    qty = {}
    for name in ("ok_qty", "ng_qty"):
        if name in f:
            v = str(f.get(name) if f.get(name) is not None else "").strip()
            if v and (not v.isdigit() or int(v) > QTY_MAX):
                raise HTTPException(400, "OK / NG Qty must be a whole number")
            qty[name] = int(v) if v else None
    if not sets and not qty:
        raise HTTPException(400, "nothing to save")
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        _no_future(cur, k[0], k[1])
        if skey[:1] == "C":
            # 2026-11-17: a Change Information Note row — what the note holds is frozen
            from routers.control_board_cin import linked as _cin_linked, four_m_values
            if not _slip_cols or k[3] != "MAN" or int(skey[1:]) not in _cin_linked(cur, k[0], k[1], k[2]):
                raise HTTPException(404, "This Change Information Note is not linked to this 4M row.")
            cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s", (int(skey[1:]),))
            v = four_m_values(dict(cur.fetchone() or {}), k[1], k[2])
            for name, col in (("product", "product"), ("action_taken", "action"), ("quality_result", "quality")):
                if name in sets and v[col]:
                    raise HTTPException(409, "This field comes from the Change Information Note: change it there.")
            for name, col in (("ok_qty", "ok"), ("ng_qty", "ng")):
                if name in qty and v[col] is not None:
                    raise HTTPException(409, "OK / NG Qty come from the Change Information Note: change them there.")
        elif skey:
            if not _slip_cols:
                raise HTTPException(503, "Breakdown-slip rows cannot be saved yet: try again in a few minutes.")
            if k[3] != SLIP_PARAM or skey not in _slips_linked(cur, k[0], k[1], k[2]):
                raise HTTPException(404, "This breakdown slip is not linked to this 4M row.")
            # 2026-11-13 (operator): what comes from the slip is frozen
            cur.execute("""SELECT model, action FROM mes_cb_4m_slip
                            WHERE line_id=%s AND mark_date=%s AND shift_name=%s
                              AND src=%s AND slip_id::text=%s""",
                        (k[0], k[1], k[2], "toolroom" if skey[:1] == "T" else "maintenance", skey[1:]))
            sl = cur.fetchone() or {}
            for name, col in (("product", "model"), ("action_taken", "action")):
                if name in sets and (sl.get(col) or "").strip():
                    raise HTTPException(409, "This field comes from the breakdown slip and cannot be changed.")
        end = _end_dt(_shift_ends(cur, k[0]), k[1], k[2])
        if qty:
            if not _qty_cols:
                raise HTTPException(503, "OK / NG Qty cannot be saved yet: try again in a few minutes.")
            a, b = _qty_window(end)
            if not _admin(user) and "ok_qty" in qty and not _qty_open(end, now):
                raise HTTPException(409, "OK Qty can be filled only from 15 min before to 15 min after "
                                         "the shift end" + (f" ({a:%H:%M}-{b:%H:%M})." if a else "."))
            # 2026-12-16 (operator): NG Qty until 12:00 of the next working day
            na, nb = _ng_window(cur, k[1], end, {})
            if not _admin(user) and "ng_qty" in qty and not (na and na <= now <= nb):
                raise HTTPException(409, "NG Qty can be filled from 15 min before the shift end until 12:00 of the "
                                         "next working day" + (f" ({na:%d-%m %H:%M} to {nb:%d-%m %H:%M})." if na else "."))
            cur.execute("""SELECT 1 FROM mes_cb_4m_mark WHERE line_id=%s AND mark_date=%s AND shift_name=%s
                              AND param=%s AND state='red'""", k)
            if not cur.fetchone():
                raise HTTPException(409, "No 4M change (red circle) for this row.")
            sets.update(qty)
        txt = set(sets) - set(qty) - {"status"}
        if txt or "status" in sets:
            # 2026-11-13 (operator): manual entries only for today (production
            # day) — an earlier day's row is locked, open or not
            cs = _current_shift(cur, k[0], now)
            ptoday = _prod_today(cur, k[0], now)
            day_ok = _admin(user) or bool(cs and (k[1], k[2]) == (cs[0], cs[1])) or k[1] == ptoday \
                or _reopened(cur, "4m", k[0], k[1])
            if txt and not day_ok:
                raise HTTPException(409, "Only today's entries (" + ptoday.strftime("%d-%m-%Y") + ") can be "
                                         "changed: earlier days are locked.")
            if "status" in sets and not day_ok:
                # 2026-12-18 (operator): Status until 12:00 of the next working day
                _sa, sb = _ng_window(cur, k[1], end, {})
                if not (sb and k[1] <= ptoday and now <= sb):
                    raise HTTPException(409, "Status can be marked until 12:00 of the next working day"
                                             + (f" ({sb:%d-%m-%Y %H:%M})." if sb else "."))
            if sets.get("status"):
                need = _st_need(cur, k, skey, sets, end, now)
                if need:
                    raise HTTPException(409, "Fill " + _and(need) + " first: Status opens when they are filled.")
        cols = list(sets)
        if _slip_cols:
            cur.execute(f"""INSERT INTO mes_cb_4m_detail
                              (line_id, mark_date, shift_name, param, slip_key, {', '.join(cols)}, updated_by)
                            VALUES (%s,%s,%s,%s,%s, {', '.join(['%s'] * len(cols))}, %s)
                            ON CONFLICT (line_id, mark_date, shift_name, param, slip_key) DO UPDATE SET
                              {', '.join(f'{c}=EXCLUDED.{c}' for c in cols)},
                              updated_by=EXCLUDED.updated_by, updated_at=now()""",
                        k + (skey,) + tuple(sets[c] for c in cols) + (user.get("username"),))
        else:
            cur.execute(f"""INSERT INTO mes_cb_4m_detail
                              (line_id, mark_date, shift_name, param, {', '.join(cols)}, updated_by)
                            VALUES (%s,%s,%s,%s, {', '.join(['%s'] * len(cols))}, %s)
                            ON CONFLICT (line_id, mark_date, shift_name, param) DO UPDATE SET
                              {', '.join(f'{c}=EXCLUDED.{c}' for c in cols)},
                              updated_by=EXCLUDED.updated_by, updated_at=now()""",
                        k + tuple(sets[c] for c in cols) + (user.get("username"),))
        conn.commit()
    return {"ok": True, "saved": {c: sets[c] for c in cols},
            "saved_at": datetime.now().isoformat(timespec="seconds")}


# ── Operator Visualization Sheet (saved, filled by the user) ───────────────
# 2026-11-10 (operator): no auto-fill from Shift Allocation any more — the user
# fills the sheet; same shift-time limits as the 4M sheet; a new row once all
# rows are used; same alarm / close rule, switchable in Alarm Permission.
# 2026-11-10 (later, operator): EMP. CODE / NAME / PROCESS stay auto-filled from
# Shift Allocation (routers/operator_status — saved crews only); the user fills
# only the day-wise marks.  A mark is keyed by the OPERATOR (not the row), so a
# crew change in the month never moves a mark to another person, and it is kept
# line-wide (sheet_no 0) so it follows the operator whichever sheet shows him.
# Cell keys: o<operator id>.d<day>  (operator marks, sheet 0),
#            skill|m4|sup .e|d<day>  (the three day rows), mgr.e|w<1-5>  (per sheet).
OPS_KEY_RE = re.compile(r"^(?:o(?P<op>\d{1,9})\.d(?P<od>\d{1,2})"
                        r"|(?P<p>skill|m4|sup)\.(?:e|d(?P<pd>\d{1,2}))|mgr\.(?:e|w(?P<w>[1-5])))$")
OPS_MARKS = {"", "●", "□", "○", "△", "▲"}        # P removed 13-Nov (operator: never filled)
# 2026-11-12 (operator): the two day rows take the legend's symbols — ✓ (yes),
# ✕ (no), □ (multi skill) — instead of YES; "YES" / "X" saved before still count.
# 2026-11-12 (operator, later): the skill-matrix row takes ✓ / ✕ / □; the 4M row
# below it is "-" when the skill row is ✓ (all deployed as per the skill matrix,
# shown by the sheet, not saved) and YES / NO when it is ✕ or □.  Saved before:
# skill "YES" = ✓, "X" = ✕; 4M "X" / "✕" = NO, "✓" = YES (read that way, not rewritten).
OPS_SKILL = {"", "✓", "✕", "□"}
OPS_SKILL_OLD = {"YES": "✓", "X": "✕"}
OPS_M4 = {"", "YES", "NO"}
OPS_M4_OLD = {"X": "NO", "✕": "NO", "✓": "YES"}


def _skill_v(v) -> str:
    v = str(v or "").strip()
    return OPS_SKILL_OLD.get(v, v)


def _m4_v(v) -> str:
    v = str(v or "").strip()
    return OPS_M4_OLD.get(v, v)
OPS_WEEKS = {1: (1, 6), 2: (7, 12), 3: (13, 18), 4: (19, 24), 5: (25, 31)}


def _week_of(day: int) -> int:
    return next((k for k, (a, b) in OPS_WEEKS.items() if a <= day <= b), 0)


def _hour_cols(cur, tbl: str) -> list:
    if tbl not in _HOUR_COLS:
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", (tbl,))
        _HOUR_COLS[tbl] = sorted(r["column_name"] for r in cur.fetchall() if _HOUR_COL_RE.match(r["column_name"]))
    return _HOUR_COLS[tbl]


def _line_ran(cur, line_id: int, d: date, shift: str) -> bool:
    """The line made parts in that shift (a line that did not run needs no sheet).
    2026-12-08: counted from the shift's own hourly columns (hour_*_ok + hour_*_ng), at least RAN_MIN_PARTS.
    ok_count is the PLC's running counter: on a day the line stands it keeps the last day's value."""
    cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
    tbl = (cur.fetchone() or {}).get("db_table_name") or ""
    if not _TABLE_RE.match(tbl):
        return False
    cur.execute("SELECT to_regclass(%s) AS r", (tbl,))
    if not (cur.fetchone() or {}).get("r"):
        return False
    hc = _hour_cols(cur, tbl)
    if hc:
        expr = " + ".join(f"COALESCE({c}, 0)" for c in hc)
        cur.execute(f"""SELECT COALESCE(MAX({expr}), 0) AS n
                          FROM {tbl} WHERE record_date = %s AND shift_name = %s""", (d, shift))
        return int((cur.fetchone() or {}).get("n") or 0) >= RAN_MIN_PARTS
    cur.execute(f"""SELECT COALESCE(MAX(ok_count), 0) + COALESCE(MAX(ng_count), 0) AS n
                      FROM {tbl} WHERE record_date = %s AND shift_name = %s""", (d, shift))
    return int((cur.fetchone() or {}).get("n") or 0) > 0


def _auto_green_day(cur, d: date) -> bool:
    """2026-12-08: auto green only on a working day of the Working Calendar that is not a Sunday."""
    if d.weekday() == 6:
        return False
    from routers.working_calendar import is_working          # savepoint-safe; falls back to "not Sunday"
    return is_working(cur, d)


def _ops_day_filled(cur, line_id: int, d: date) -> bool:
    """Any operator mark in that day's column, on any sheet of the line."""
    cur.execute("""SELECT 1 FROM mes_cb_ops_cell
                    WHERE line_id = %s AND month = %s AND value <> ''
                      AND cell_key ~ %s LIMIT 1""",
                (line_id, d.strftime("%Y-%m"), rf"^o[0-9]+\.d{d.day}$"))
    return cur.fetchone() is not None


def _ops_pending(cur, line_id: int, d: date, shift: str) -> bool:
    return _line_ran(cur, line_id, d, shift) and not _ops_day_filled(cur, line_id, d)


def pending_ops(cur, line_id: int, d: date, shift: str) -> list:
    """Shift Compile close gate: the line ran and the day's operator status is empty."""
    base = (shift or "").upper()
    if base.endswith("_OT"):
        base = base[:-3]
    if base not in SHIFTS or not _settings(cur).get("ops_close_block", True):
        return []
    try:
        _ensure(cur)
        if _ops_pending(cur, line_id, d, base):
            return [{"label": _label(d, base), "param": "OPERATOR_STATUS", "sheet": "operator-visual",
                     "missing": ["the day's operator status (Operator Visualization Sheet)"]}]
    except Exception as e:
        print(f"[OPS] pending check failed: {str(e)[:120]}", flush=True)
    return []


def _ops_open_days(cur, line_id: int, y: int, m: int, now: datetime) -> list:
    """Days of an ended shift (last 24 h) that are still pending — they may be
    filled late so the alarm / close rule can be satisfied.  Only while one of
    the two operator-sheet rules is ON; otherwise today only."""
    cfg = _settings(cur)
    if not (cfg.get("ops_close_block", True) or cfg.get("ops_alarm", True)):
        return []
    ends, out = _shift_ends(cur, line_id), set()
    for d in (now.date() - timedelta(days=1), now.date()):
        if (d.year, d.month) != (y, m):
            continue
        for sh in SHIFTS:
            end = _end_dt(ends, d, sh)
            if end and end <= now <= end + timedelta(hours=ALARM_FOR_H) and _ops_pending(cur, line_id, d, sh):
                out.add(d.day)
    return sorted(out)


@router.get("/ops")
def get_ops(line_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
            sheet: int = Query(..., ge=1, le=2), user=Depends(get_current_user)):
    y, m = int(month[:4]), int(month[5:7])
    if not (1 <= m <= 12):
        raise HTTPException(400, "month must be YYYY-MM")
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
        line = cur.fetchone()
        if not line:
            raise HTTPException(404, "Line not found")
        cur.execute("""SELECT cell_key, value, set_date, set_shift FROM mes_cb_ops_cell
                        WHERE line_id = %s AND month = %s AND sheet_no IN (0, %s)""", (line_id, month, sheet))
        cells = {r["cell_key"]: {"v": r["value"], "d": str(r["set_date"]) if r["set_date"] else None,
                                 "s": r["set_shift"]} for r in cur.fetchall()}
        cs = _current_shift(cur, line_id, now)
        ptoday = _prod_today(cur, line_id, now)
        # 2026-11-13 (operator): earlier days are never filled late (no back-dated entries)
        # 2026-11-28: except the days of a REJECTED week (sent back for correction)
        open_days = sorted(d for d in _reopen_days(cur, "operator", line_id, y, m) if date(y, m, d) <= ptoday)
        # 2026-11-17: Change Information Notes of the month, by operator + day
        cin_map = {}
        try:
            from routers.control_board_cin import ops_map
            cin_map = ops_map(cur, line_id, y, m)
        except Exception as e:                                # never break the sheet
            print(f"[OPS] CIN map skipped: {str(e)[:120]}", flush=True)
    # the sheet's crew (EMP. CODE / NAME / PROCESS) from Shift Allocation
    operators, crew_shift, process_nos = [], {}, {}
    try:
        from routers.operator_status import operator_status
        sd = operator_status(line_id=line_id, month=month, user=user)
        crew = (sd.get("sheets") or [{}, {}])[sheet - 1] or {}
        operators = [{"id": o.get("id"), "code": o.get("code") or "", "name": o.get("name") or "",
                      "process": o.get("process") or "",
                      # 2026-11-13: process number(s) of the first day / of days on another process
                      "pno": o.get("pno") or "", "day_pno": o.get("day_pno") or {},
                      # 2026-12-09: days on another line -> that line's name in the day box
                      "day_line": o.get("day_line") or {},
                      # 2026-12-09: listed on both sheets -> the other sheet's days stay blank here
                      "day_off": o.get("day_off") or {}}
                     for o in (crew.get("operators") or [])]
        process_nos = sd.get("process_nos") or {}
        crew_shift = crew.get("shifts") or {}
    except Exception as e:
        print(f"[OPS] crew load failed: {str(e)[:120]}", flush=True)
    sup_sign, leaders = _ops_sup_sign(line_id, y, m, cells, crew_shift)
    return {"line_id": line_id, "line_name": line["line_name"], "month": month, "sheet": sheet,
            "days": calendar.monthrange(y, m)[1], "cells": cells, "open_days": open_days, "admin": _admin(user),
            "operators": operators, "process_nos": process_nos, "sup_sign": sup_sign, "leaders": leaders,
            "cin": cin_map,
            "current": ({"date": str(cs[0]), "shift": cs[1], "label": _label(cs[0], cs[1])} if cs else None),
            "today": ptoday.isoformat(), "now": now.isoformat(timespec="seconds")}


def _ops_sup_sign(line_id: int, y: int, m: int, cells: dict, crew_shift: dict):
    """2026-11-12 (operator): "Name / Signature of Supervisor (Daily)" = the line
    leader's signature, fetched ONLY for a day whose rows above are filled: the
    skill-matrix row ✓ (the 4M row is then "-"), or ✕ / □ with YES / NO in the
    4M row — never a signature without values.
    Leader (operator, later): the one saved in Shift Allocation with THIS crew —
    the leader of the shift this sheet's operators were allocated to that day —
    never simply the leader of the shift running now.  No saved allocation for
    the crew that day = no signature.  Image = Employee Master.
    -> ({day: {leader, shift}} for every filled day (leader / shift None when
        not saved), {leader id: {name, signature}})"""
    want, out = {}, {}
    for day in range(1, calendar.monthrange(y, m)[1] + 1):
        sk = _skill_v((cells.get(f"skill.d{day}") or {}).get("v"))
        m4 = _m4_v((cells.get(f"m4.d{day}") or {}).get("v"))
        if not sk or (sk != "✓" and m4 not in ("YES", "NO")):
            continue
        sh = crew_shift.get(str(day))
        out[str(day)] = {"leader": None, "shift": sh if sh in SHIFTS else None}
        if sh in SHIFTS:
            want[day] = sh
    leaders = {}
    if not want:
        return out, leaders
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("""SELECT sa.shift_date, sa.shift_name, sa.leader_id, ad.username, lm.signature_image
                             FROM mes_leader_shift_alloc sa
                             JOIN mes_admin ad ON ad.id = sa.leader_id
                             LEFT JOIN mes_leader_meta lm ON lm.admin_id = sa.leader_id
                            WHERE sa.line_id = %s AND sa.shift_date = ANY(%s)""",
                        (line_id, [date(y, m, d) for d in want]))
            for r in cur.fetchall():
                d = r["shift_date"].day
                if want.get(d) != r["shift_name"] or not r["leader_id"]:
                    continue
                lid = str(r["leader_id"])
                out[str(d)] = {"leader": lid, "shift": r["shift_name"]}
                sig = r.get("signature_image") or None
                leaders[lid] = {"name": sheet_name(r["username"]),
                                "signature": sig if sig and str(sig).startswith("data:image/") else None}
    except Exception as e:
        print(f"[OPS] supervisor sign load failed: {str(e)[:120]}", flush=True)
    return out, leaders


class OpsCellBody(BaseModel):
    line_id: int
    month: str
    sheet: int
    key: str
    value: str = ""


@router.put("/ops/cell")
@refresh_after(lambda kw, out: [(kw["body"].line_id, kw["body"].month, {"ops", "4m"})])   # a mark can raise / cancel a CIN -> 4M
def put_ops_cell(body: OpsCellBody, user=Depends(get_current_user)):
    if not re.match(r"^\d{4}-\d{2}$", body.month or "") or body.sheet not in (1, 2):
        raise HTTPException(400, "month must be YYYY-MM and sheet 1 or 2")
    mt = OPS_KEY_RE.match(body.key or "")
    if not mt:
        raise HTTPException(400, "unknown cell")
    y, m = int(body.month[:4]), int(body.month[5:7])
    ndays = calendar.monthrange(y, m)[1]
    day = int(mt.group("od") or mt.group("pd") or 0)
    week = int(mt.group("w") or 0)
    val = re.sub(r"\s+", " ", str(body.value or "")).strip()[:120]
    if day and not (1 <= day <= ndays):
        raise HTTPException(400, "no such day in this month")
    if mt.group("op") and val not in OPS_MARKS:
        raise HTTPException(400, "use the sheet's status marks")
    if mt.group("p") == "skill" and day:
        val = OPS_SKILL_OLD.get(val, val)
        if val not in OPS_SKILL:
            raise HTTPException(400, "use ✓, ✕ or □")
    if mt.group("p") == "m4" and day:
        val = OPS_M4_OLD.get(val, val)
        if val not in OPS_M4:
            raise HTTPException(400, "use YES or NO")
    sheet_no = 0 if mt.group("op") else body.sheet          # operator marks are line-wide
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        if day or week:                                     # 2026-11-14: never a future day / week
            _no_future(cur, body.line_id, date(y, m, day or OPS_WEEKS.get(week, (1, 1))[0]))
        cs = _current_shift(cur, body.line_id, now)
        same_month = bool(cs and (cs[0].year, cs[0].month) == (y, m))
        if day:
            ok = same_month and cs[0].day == day      # 2026-11-13: no late fill of earlier days
            ok = ok or _reopened(cur, "operator", body.line_id, date(y, m, day))   # 28-Nov: a rejected week
            why = "Only the running shift's date can be filled"
        elif week:
            ok = same_month and _week_of(cs[0].day) == week
            why = "Only the current week can be signed"
        else:
            cur.execute("""SELECT value, set_date, set_shift FROM mes_cb_ops_cell
                            WHERE line_id=%s AND month=%s AND sheet_no=%s AND cell_key=%s""",
                        (body.line_id, body.month, sheet_no, body.key))
            old = cur.fetchone()
            ok = same_month and (not old or not (old["value"] or "").strip()
                                 or (old["set_date"], old["set_shift"]) == (cs[0], cs[1]))
            why = "Filled in an earlier shift: it cannot be changed"
        if not ok and not _admin(user):
            raise HTTPException(409, why + (f" (running shift: {_label(cs[0], cs[1])})." if cs
                                            else " (no shift is running now)."))
        if mt.group("p") == "m4" and day and val:
            cur.execute("""SELECT value FROM mes_cb_ops_cell
                            WHERE line_id=%s AND month=%s AND sheet_no=%s AND cell_key=%s""",
                        (body.line_id, body.month, sheet_no, f"skill.d{day}"))
            sk = _skill_v((cur.fetchone() or {}).get("value"))
            if not sk:
                raise HTTPException(409, "Mark the skill-matrix row first: YES / NO is filled when it is ✕ or □.")
            if sk == "✓":
                raise HTTPException(409, "Not needed: all operators are deployed as per the skill matrix (✓), "
                                         "so this row shows \"-\".")
        cur.execute("""INSERT INTO mes_cb_ops_cell (line_id, month, sheet_no, cell_key, value, set_date, set_shift, updated_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (line_id, month, sheet_no, cell_key) DO UPDATE SET
                         value=EXCLUDED.value, set_date=EXCLUDED.set_date, set_shift=EXCLUDED.set_shift,
                         updated_by=EXCLUDED.updated_by, updated_at=now()""",
                    (body.line_id, body.month, sheet_no, body.key, val,
                     cs[0] if cs else date(y, m, day) if day else None, cs[1] if cs else None,
                     user.get("username")))
        # 2026-11-17 (operator): ● / □ on the first day of a run needs a Change
        # Information Note — raised (or dropped, if the mark changed) right here;
        # a failure never loses the mark (savepoint; the background sync retries)
        cin = None
        if mt.group("op"):
            cur.execute("SAVEPOINT cin_sync")
            try:
                from routers.control_board_cin import sync as _cin_sync, for_cell as _cin_cell
                _cin_sync(cur, line_ids=[body.line_id], d_from=date(y, m, day), op=int(mt.group("op")),
                          kinds=("mark",), who=user.get("username") or "user")
                cin = _cin_cell(cur, body.line_id, int(mt.group("op")), date(y, m, day))
                cur.execute("RELEASE SAVEPOINT cin_sync")
            except Exception as e:
                cur.execute("ROLLBACK TO SAVEPOINT cin_sync")
                print(f"[OPS] CIN sync failed (background retries): {str(e)[:160]}", flush=True)
        conn.commit()
    return {"ok": True, "key": body.key, "value": val, "saved_at": now.isoformat(timespec="seconds"),
            "cin": cin}


def _ops_sweep() -> int:
    """Operator sheet: a line that ran in an ended shift (last 24 h) with an empty
    day column → line-team alarm, then hourly until filled."""
    now = datetime.now()
    sent = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cfg = _settings(cur)
        if not cfg.get("ops_alarm", True):
            return 0
        cur.execute("SELECT id, line_name FROM mes_lines WHERE COALESCE(is_active, TRUE) ORDER BY id")
        lines = cur.fetchall()
        for ln in lines:
            lid = ln["id"]
            ends = _shift_ends(cur, lid)
            for d in (now.date() - timedelta(days=1), now.date()):
                for sh in SHIFTS:
                    end = _end_dt(ends, d, sh)
                    if not end or now < end or now > end + timedelta(hours=ALARM_FOR_H):
                        continue
                    if not _ops_pending(cur, lid, d, sh):
                        continue
                    cur.execute("""SELECT last_at, sent FROM mes_cb_ops_alarm
                                    WHERE line_id=%s AND mark_date=%s AND shift_name=%s""", (lid, d, sh))
                    a = cur.fetchone()
                    if a and a["last_at"].replace(tzinfo=None) > now - timedelta(minutes=ALARM_EVERY_MIN):
                        continue
                    body = (f"{ln['line_name']} · {_label(d, sh)}: the Operator Visualization Sheet is not "
                            f"filled for the day. Fill the operator status."
                            + (" The shift cannot be closed until then." if cfg.get("ops_close_block", True) else ""))
                    try:
                        from routers.push import send_to_line
                        send_to_line(lid, "Operator sheet pending", body,
                                     url="/control-board?sheet=operator-visual", tag=f"ops:{lid}:{d}:{sh}")
                    except Exception as e:
                        print(f"[OPS] alarm send failed: {str(e)[:120]}", flush=True)
                        continue
                    cur.execute("""INSERT INTO mes_cb_ops_alarm (line_id, mark_date, shift_name)
                                   VALUES (%s,%s,%s)
                                   ON CONFLICT (line_id, mark_date, shift_name)
                                   DO UPDATE SET last_at=now(), sent=mes_cb_ops_alarm.sent+1""", (lid, d, sh))
                    conn.commit()
                    sent += 1
                    print(f"[OPS] alarm: {ln['line_name']} {_label(d, sh)} (#{(a['sent'] + 1) if a else 1})", flush=True)
        conn.commit()
    return sent


# ── shift-end alarm ─────────────────────────────────────────────────────────
def _alarm_sweep() -> int:
    """Pending red circles of ended shifts (last 2 days) → line-team alarm, then
    a reminder every ALARM_EVERY_MIN until filled, for ALARM_FOR_H hours."""
    now = datetime.now()
    sent = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cfg = _settings(cur)
        if not cfg.get("4m_alarm", True):
            return 0
        cur.execute("""SELECT DISTINCT m.line_id FROM mes_cb_4m_mark m
                        WHERE m.state = 'red' AND m.mark_date >= %s""", (now.date() - timedelta(days=2),))
        line_ids = [r["line_id"] for r in cur.fetchall()]
        for lid in line_ids:
            ends = _shift_ends(cur, lid)
            groups: dict = {}
            for r in _rows(cur, lid, now.date() - timedelta(days=2), now.date()):
                end = _end_dt(ends, r["mark_date"], r["shift_name"])
                if not end or now < end or now > end + timedelta(hours=ALARM_FOR_H) or not _missing(r):
                    continue
                groups.setdefault((r["mark_date"], r["shift_name"]), []).append(r)
            if not groups:
                continue
            cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (lid,))
            ln = ((cur.fetchone() or {}).get("line_name")) or f"Line {lid}"
            for (d, sh), rs in groups.items():
                cur.execute("""SELECT last_at, sent FROM mes_cb_4m_alarm
                                WHERE line_id=%s AND mark_date=%s AND shift_name=%s""", (lid, d, sh))
                a = cur.fetchone()
                if a and a["last_at"].replace(tzinfo=None) > now - timedelta(minutes=ALARM_EVERY_MIN):
                    continue
                what = ", ".join(r["param"].replace("_", " ") for r in rs)
                body = (f"{ln} · {_label(d, sh)}: {len(rs)} 4M change(s) not closed ({what}). "
                        f"Fill Product Details, Action Taken, Quality Result and Status in the "
                        f"4M Change Control Sheet."
                        + (" The shift cannot be closed until then." if cfg.get("4m_close_block", True) else ""))
                try:
                    from routers.push import send_to_line
                    send_to_line(lid, "4M change pending", body,
                                 url="/control-board?sheet=4m-change", tag=f"4m:{lid}:{d}:{sh}")
                except Exception as e:
                    print(f"[4M] alarm send failed: {str(e)[:120]}", flush=True)
                    continue
                cur.execute("""INSERT INTO mes_cb_4m_alarm (line_id, mark_date, shift_name)
                               VALUES (%s,%s,%s)
                               ON CONFLICT (line_id, mark_date, shift_name)
                               DO UPDATE SET last_at=now(), sent=mes_cb_4m_alarm.sent+1""", (lid, d, sh))
                conn.commit()
                sent += 1
                print(f"[4M] alarm: {ln} {_label(d, sh)} {len(rs)} pending "
                      f"(#{(a['sent'] + 1) if a else 1})", flush=True)
        conn.commit()
    return sent


def _slip_aliases(cur) -> dict:
    """{normalised slip line: MES line_id} — the Breakdown Slip page's map, plus
    the Sub-Assembly codes (SA_4W_YRA = YRA-SA-4WAY, SA_LPS = the LPS line)."""
    from routers.prod_breakdown_slips import _line_aliases, _norm
    al = dict(_line_aliases(cur))
    cur.execute("SELECT id, line_name FROM mes_lines")
    for r in cur.fetchall():
        n = _norm(r["line_name"])
        m = re.match(r"^([A-Z0-9]+?)SA([0-9])WAY$", n)
        if m:
            al.setdefault(f"SA{m.group(2)}W{m.group(1)}", r["id"])
        if "LPS" in n:
            al.setdefault("SALPS", r["id"])
    return al


def _slip_sync() -> int:
    """Link every breakdown slip of this month (and the last few days) to the 4M
    sheet: TOOL BREAKAGE / M/C B/D circle red for its line / date / shift, the
    slip's text cached for its row.  maintenance_db is only read."""
    from routers.prod_breakdown_slips import _maint_conn, _norm
    import psycopg2.extras
    today = date.today()
    since = min(today.replace(day=1), today - timedelta(days=SLIP_SYNC_DAYS))
    got = []
    with _maint_conn() as mc:
        mc.set_session(readonly=True)
        mk = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        for src, (tbl, _l, _lab) in SLIP_SRC.items():
            mk.execute(f"""SELECT id, line, slip_date, shift, machine_no, machine_name,
                                  problem_reported_by_production, problem_observed_by_maintenance,
                                  action_taken_on_problem, model_no, bd_start_time, bd_ok_time,
                                  mc_down_time_minutes, prod_stage, andon_event_id, created_at
                             FROM {tbl} WHERE slip_date >= %s""", (since,))
            got += [(src, dict(r)) for r in mk.fetchall()]
    new = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        if not _slip_cols:
            return 0
        al = _slip_aliases(cur)
        seen = []
        for src, r in got:
            line_id = al.get(_norm(r.get("line")))
            sh = str(r.get("shift") or "").strip().upper()
            if not line_id or sh not in SHIFTS or not r.get("slip_date"):
                continue
            # the machine NUMBER (operator 13-Nov); the name only when no number was filled
            mach = str(r.get("machine_no") or "").strip() or str(r.get("machine_name") or "").strip()
            try:
                dt_min = int(float(r["mc_down_time_minutes"])) if r.get("mc_down_time_minutes") not in (None, "") else None
            except (TypeError, ValueError):
                dt_min = None
            try:
                andon = int(r["andon_event_id"]) if r.get("andon_event_id") not in (None, "") else None
            except (TypeError, ValueError):
                andon = None
            vals = (src, int(r["id"]), line_id, r["slip_date"], sh, r.get("line"), mach or None,
                    (r.get("problem_reported_by_production") or None), (r.get("problem_observed_by_maintenance") or None),
                    (r.get("action_taken_on_problem") or None), (r.get("model_no") or None),
                    (str(r["bd_start_time"]) if r.get("bd_start_time") else None),
                    (str(r["bd_ok_time"]) if r.get("bd_ok_time") else None),
                    dt_min, r.get("prod_stage"), andon, r.get("created_at"))
            cur.execute("""INSERT INTO mes_cb_4m_slip
                             (src, slip_id, line_id, mark_date, shift_name, slip_line, machine, problem, observed,
                              action, model, bd_start, bd_ok, downtime_min, stage, andon_event_id, slip_created)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                           ON CONFLICT (src, slip_id) DO UPDATE SET
                             line_id=EXCLUDED.line_id, mark_date=EXCLUDED.mark_date, shift_name=EXCLUDED.shift_name,
                             slip_line=EXCLUDED.slip_line, machine=EXCLUDED.machine, problem=EXCLUDED.problem,
                             observed=EXCLUDED.observed, action=EXCLUDED.action, model=EXCLUDED.model,
                             bd_start=EXCLUDED.bd_start, bd_ok=EXCLUDED.bd_ok, downtime_min=EXCLUDED.downtime_min,
                             stage=EXCLUDED.stage, andon_event_id=EXCLUDED.andon_event_id,
                             slip_created=EXCLUDED.slip_created, synced_at=now()
                           WHERE (mes_cb_4m_slip.line_id, mes_cb_4m_slip.mark_date, mes_cb_4m_slip.shift_name,
                                  mes_cb_4m_slip.machine, mes_cb_4m_slip.problem, mes_cb_4m_slip.observed,
                                  mes_cb_4m_slip.action, mes_cb_4m_slip.model, mes_cb_4m_slip.bd_start,
                                  mes_cb_4m_slip.bd_ok, mes_cb_4m_slip.downtime_min, mes_cb_4m_slip.stage)
                             IS DISTINCT FROM
                                 (EXCLUDED.line_id, EXCLUDED.mark_date, EXCLUDED.shift_name, EXCLUDED.machine,
                                  EXCLUDED.problem, EXCLUDED.observed, EXCLUDED.action, EXCLUDED.model,
                                  EXCLUDED.bd_start, EXCLUDED.bd_ok, EXCLUDED.downtime_min, EXCLUDED.stage)
                           RETURNING (xmax = 0) AS inserted""", vals)
            x = cur.fetchone()
            if x and x["inserted"]:
                new += 1
            cur.execute("""INSERT INTO mes_cb_4m_mark (line_id, mark_date, shift_name, param, state, updated_by)
                           VALUES (%s,%s,%s,%s,'red','BREAKDOWN SLIP')
                           ON CONFLICT (line_id, mark_date, shift_name, param)
                           DO UPDATE SET state='red', updated_by='BREAKDOWN SLIP', updated_at=now()
                           WHERE mes_cb_4m_mark.state <> 'red'""",
                        (line_id, r["slip_date"], sh, SLIP_PARAM))
            seen.append(f"{src}:{int(r['id'])}")
        # a slip deleted on the maintenance side: drop its link (the circle stays red)
        cur.execute("""DELETE FROM mes_cb_4m_slip WHERE mark_date >= %s
                          AND NOT ((src || ':' || slip_id) = ANY(%s))""", (since, seen))
        gone = cur.rowcount
        conn.commit()
    if new or gone:
        print(f"[4M] breakdown slips linked: {new} new, {gone} removed ({len(seen)} in window since {since})", flush=True)
    return new


def _auto_green_sweep(now: Optional[datetime] = None) -> int:
    """2026-12-07: when a shift's marking window closes (shift end + FILL_GRACE_MIN), every circle of that
    shift that is still EMPTY turns green — no change in that shift.  Only for a line that ran that shift
    (_line_ran: parts in its hourly columns; a line that did not run keeps an empty column), and only on a
    Working Calendar working day that is not a Sunday (8-Dec: the user fills a worked Sunday / holiday).  A red circle and any circle someone set
    are never touched (INSERT … ON CONFLICT DO NOTHING); a breakdown slip or a Change Information Note
    that comes later still turns its circle red (their writes replace any state that is not red).
    Returns the number of circles turned green."""
    now = now or datetime.now()
    total = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT DISTINCT c.line_id FROM mes_shift_configs c JOIN mes_lines l ON l.id = c.line_id
                        WHERE l.is_active IS NOT FALSE AND c.shift_name = ANY(%s) ORDER BY 1""", (list(SHIFTS),))
        line_ids = [int(r["line_id"]) for r in cur.fetchall()]
        for lid in line_ids:
            try:
                ends = _shift_ends(cur, lid)
                for d in (now.date() - timedelta(days=1), now.date()):      # B after midnight = the day it began
                    if d < AUTO_GREEN_FROM:
                        continue
                    for sh in SHIFTS:
                        key = (lid, d, sh)
                        if key in _AUTO_GREEN_DONE:
                            continue
                        end = _end_dt(ends, d, sh)
                        if not end or now < end + timedelta(minutes=FILL_GRACE_MIN):
                            continue                                       # still open for marking
                        if (now > end + timedelta(hours=AUTO_GREEN_WINDOW_H) or not _auto_green_day(cur, d)
                                or not _line_ran(cur, lid, d, sh)):
                            _AUTO_GREEN_DONE.add(key)
                            continue
                        n = 0
                        for p in PARAMS:
                            cur.execute("""INSERT INTO mes_cb_4m_mark (line_id, mark_date, shift_name, param, state, updated_by)
                                           VALUES (%s,%s,%s,%s,'green',%s)
                                           ON CONFLICT (line_id, mark_date, shift_name, param) DO NOTHING""",
                                        (lid, d, sh, p, AUTO_GREEN_BY))
                            n += max(cur.rowcount, 0)
                        conn.commit()
                        _AUTO_GREEN_DONE.add(key)
                        if n:
                            total += n
                            _hist_touch(lid, d.strftime("%Y-%m"), {"4m"})       # Historical copy follows
                            print(f"[4M] auto green: line {lid} {_label(d, sh)}: {n} empty circle(s) -> green "
                                  f"(no change)", flush=True)
            except Exception as e:                       # one line's problem never stops the others
                try:
                    conn.rollback()
                except Exception:
                    pass
                print(f"[4M] auto green skipped line {lid}: {str(e)[:120]}", flush=True)
    return total


def start_4m_alarm(every_s: int = 60) -> None:
    def _loop():
        _time.sleep(30)
        while True:
            try:
                _slip_sync()
            except Exception as e:
                print(f"[4M] breakdown-slip sync error: {str(e)[:160]}", flush=True)
            try:
                _auto_green_sweep()          # after the slip sync: a slip of that shift is red first
            except Exception as e:
                print(f"[4M] auto green error: {str(e)[:160]}", flush=True)
            try:
                _alarm_sweep()
            except Exception as e:
                print(f"[4M] alarm sweep error: {str(e)[:160]}", flush=True)
            try:
                _ops_sweep()
            except Exception as e:
                print(f"[OPS] alarm sweep error: {str(e)[:160]}", flush=True)
            try:
                from routers.control_board_cin import sweep as _cin_sweep
                _cin_sweep()
            except Exception as e:
                print(f"[CIN] sweep error: {str(e)[:160]}", flush=True)
            try:
                # 2026-12-22: Final vs station count check after each shift (routers/count_check.py)
                from routers.count_check import sweep as _cc_sweep
                _cc_sweep()
            except Exception as e:
                print(f"[COUNT-CHECK] sweep error: {str(e)[:160]}", flush=True)
            _time.sleep(every_s)
    threading.Thread(target=_loop, name="cb-4m-alarm", daemon=True).start()
    print("[4M] shift-end alarm watcher started", flush=True)

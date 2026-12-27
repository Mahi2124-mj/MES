"""
routers/control_board_cin.py — Change Information Note (CIN): saved, and linked
to the Operator Visualization Sheet, Shift Allocation, the 4M Change Control
Sheet, Quality and Shift Compile.  2026-11-17.

Operator spec (17-Nov):
  * Operator Visualization Sheet: when an operator gets ● (first day) or □
    (training done), the Change Information Note is COMPULSORY and Quality gets
    an urgent alert — on the FIRST day only.  ● is one day and □ follows it, so
    the ● day's note covers the □ days; a □ put directly (no ● before it) needs
    the note on its first day and the later □ days use the same note;
  * an operator brought from ANOTHER LINE or ANOTHER ZONE needs the note too;
  * either way the 4M Change Control Sheet's MAN circle turns red for that day /
    shift and its details row is filled from the note — as the breakdown slips
    fill TOOL BREAKAGE / M/C B/D — "strong link, koi gap na rahe";
  * switches in Admin → Alarm Permission, like the 4M sheet.

Rules:
  * a RUN of an operator on a line: ● always starts one; □ starts one unless the
    operator's previous mark before that day is ● or □ (△ ▲ and empty days do not
    break a run; ○ "after training" ends it);
  * another line / zone: the operator's usual line = the line with the most
    saved Shift Allocation shifts in the 30 days before; with no history there,
    the zone in Employee Master.  The note is needed on the FIRST shift of a stint
    on this line when the usual line (or zone) is another one; the next shifts of
    the same stint use that note;
  * 2026-12-01 (operator): LINE GROUPS (Standard Data → Line Groups).  A zone's lines
    can be put in groups; a line in no group is a group of its own.  The operator's
    own group = the group with the most saved Shift Allocation shifts in the 30 days
    before (the usual line = the line most worked in it); a first shift on a line
    of that group needs no note; a line of another group or another zone does.  The
    groups in force on the shift's production date are used (dated: a change counts
    from the production day it is saved, A shift included);
  * one note per line + operator + date (reasons merged), from CIN_START on;
  * 2026-11-24 (operator): the MAN circle stays red for the operator's first
    7 working days on the process after a ● (the ● day + the □ days after it,
    "confuse mat hona": those □ are the same run), 3 after a □ put directly
    (multi-skill) — each day on the shift he works (Shift Allocation; A this
    week, B the next), as long as he stays on that process (_span,
    mes_cb_cin_span; from SPAN_FROM on);
  * 2026-11-24 (operator, later): the DATEWISE DETAILED STATUS OF OK / NG QTY
    table follows those days — row 1 = the note's own day, then one row per
    monitoring day / shift with DATE + SHIFT by MES (_q_fill), OK / NG typed;
    each day whose shift has begun is a Pending Task (Supervisor dashboard) until
    its OK / NG are in.  Then the closing part: END BATCH CODE, QTY PRODUCED, NG
    QTY and RETROACTIVE CHECK STATUS (now production's; it was Quality's) — as
    soon as the retroactive check is filled the button reads "Send to Quality"
    (POST /cin/{id}/submit?stage=end; needs the monitoring over and every row's
    OK / NG); those boxes then lock and Quality closes with the TERMINATION DATE
    (status END_PENDING -> CLOSED);
  * a note whose trigger goes away (mark changed the same day, allocation
    removed) is no longer required: nothing typed in it is lost, it just leaves
    the 4M sheet, alarms and the shift-close check;
  * Part A (production) / Part B (Quality feedback: change acceptance, customer
    intimation, QA remarks, retroactive check, termination) — Part B by Quality
    (quality incharge / Quality department) or admin only.
  * 2026-11-28 (operator): Quality's "✓ Approve" and "Approve & Close" get a "✕ Reject" with a
    reason (POST /cin/{id}/reject).  The note goes back to the production login that sent it:
    Part A opens again (part_a_at cleared → A_PENDING; "Submit to Quality" again), or the
    closing part opens again (end_at cleared → OPEN; "Send to Quality" again).  The reason is
    kept in reject_reason / reject_by / reject_at / reject_stage ('a' | 'end') and shown until
    it is sent again; the sender gets an app notification (Awaiting Approval → Rejected).

  * 2026-12-13 (operator): "jo okay qty hai wo shift end me auto fill ho jaye, ng qty user fill karega, agar
    wo fill nahi karta hai toh next day CIN popup ke sath usko remind kara de according to monitoring days …
    monitoring day complete hone ke baad again popup se remind kara user ko quality ko send karne ke liye".
    fill_ok(): every date-wise row's OK QTY = the line's OK parts of that shift (the hourly OK columns of its
    dashboard row = the Hourly Sheet's actual), written 15 min after the shift ends and kept up to date (OT
    parts) for 12 h while it is still MES's value; the line can change it (operator: editable); the finished
    days of the notes already open were filled too (operator).  NG QTY stays the line's.  reminders(): the
    ● / □ notes (monitoring days) whose rows of an earlier production day still lack OK / NG, and those whose
    monitoring is over with every row filled (Send to Quality) — shown by the frontend's CIN pop-up on the
    Supervisor, Management and Control Board pages (operator's choice) to the line's production logins.
  * 2026-12-14 (operator): "Other line CIN ko bhi reminder me add kar de".  The notes of an operator from
    another line / zone (no monitoring days: one row, the note's own shift) are reminded too, from CIN_START:
    its NG qty from the next production day, then Send to Quality once the row is filled and the note is
    approved by Quality (OPEN).  The ● / □ notes are unchanged (from SPAN_FROM).
  * 2026-12-14 (operator, NEW ASSOCIATE TRAINING / SKILL UPGRADATION Annexure-1, TBDI/PROD/WI/003 rev 02 of
    01-12-2026): "training days ka criteria hai new manpower ke case me zone wise and process wise … agar kisi
    process pe 5 din hai toh 5th day wo close ho".  A ● note (new operator) is monitored for the training days
    of his process (train_days(): Seat Slider, Recliner, Sub-Assembly, Loop Pipe, YWD) instead of 7; a process
    the sheet does not list keeps 7.  □ stays 3 days, other-line notes 1 (operator).  The days are kept in
    mes_cb_cin.span_need (set by sync_spans while the note runs; running notes took them too — operator).

Tables (own): mes_cb_cin, mes_cb_cin_log (every change, old -> new),
mes_cb_cin_alarm (line-team reminders).  The 4M tables are written only for
the MAN circle (updated_by 'CIN'), exactly as the breakdown-slip link does.
Counting / OEE untouched.
"""
from __future__ import annotations

import calendar
import re
import threading
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2.extras import Json
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code

# 2026-11-20: refresh the Historical copy right after a save (routers/cb_history.py)
from routers.cb_history import refresh_after, _cin_place

router = APIRouter(prefix="/api/control-board", tags=["control-board"])

CIN_START = date(2026, 11, 18)     # notes are raised from the go-live day on
SHIFTS = ("A", "B")
MAN = "MAN"
FIRST, TRAIN, OTHER = "FIRST_DAY", "TRAINING", "OTHER_LINE"
REASON_ORDER = (FIRST, TRAIN, OTHER)
MARK_REASONS = {FIRST, TRAIN}
ALLOC_REASONS = {OTHER}
REASON_TEXT = {FIRST: "● first day", TRAIN: "□ training done", OTHER: "from another line / zone"}
HOME_DAYS = 30          # usual line = most shifts in the 30 days before
# 16-Dec-2026 (operator: SATISH SAINI is Recliner, CIN-00150 said "from SA_6W_YRA (SUB_ASSEMBLY)") — one stray shift
# is no usual line: the Recliner lines saved hardly any Shift Allocation in November, so a single shift elsewhere
# (21-11 on SA_6W_YRA) became his "usual line".  With fewer saved shifts than this in the 30 days, the Employee
# Master zone decides, as with no history.
HOME_MIN_SHIFTS = 3
RUN_LOOKBACK = 62       # marks read back to find where a run of □ began
SWEEP_DAYS = 2          # the background sync re-checks today and the 2 days before
ALERT_DELAY_S = 60      # a mark clicked through (● -> □ -> ○) never alerts anyone
ALERT_FOR_H = 24
ALARM_EVERY_MIN = 60
# 2026-11-24 (operator): the 4M MAN circle stays red for the operator's first
# days on the process — 7 days from a ● (the ● day + the □ days after it), 3
# from a □ put directly (multi-skill) — each day on the shift the operator works
# (Shift Allocation), while he stays on that process.  See _span().
SPAN_DAYS = {FIRST: 7, TRAIN: 3}       # FIRST: 7 = only for a process train_days() does not know
SPAN_MAX_DAYS = 30      # his working days are looked for within 30 calendar days

# 2026-12-14 (operator): TRAINING DAYS FOR OJT [L1] of a new associate, by zone and process — NEW ASSOCIATE
# TRAINING / SKILL UPGRADATION Annexure-1 (TBDI/PROD/WI/003 rev 02, 01-12-2026).  A ● note is monitored for
# these days.  Rows: (zone, line name prefix or "", words in the process name, days); the first row that
# matches wins.  The process name is compared in capitals with everything but letters and digits removed.
# Processes the sheet does not list but which run merged with one it does (Shift Allocation linked
# processes) take that one's days (operator: "jo process kisi dusre process ke sath merged hai … merged wale
# process ki tarah"): Advance Bending with E-Ring / Lighter protector, YRA_SS Stopper & Tab Bending with
# Lower Rail Greasing, Slide Force Inspection with Fr. Lighter protector.
#   Seat Slider: Upper Rail Greasing / Lock-Bar 5, Lower Rail Greasing / Semi Auto 2, Seat Track (ball guide
#     insert, rail assy) 5, Light Ejector (Lighter protector) / End Cap 2, Manual Movement 5, Final
#     Inspection + Harness BKT 7;  Recliner: every process 5, Final Inspection 7;  Loop Pipe: 5;
#   Sub-Assembly: 4-Way welding 4, Final 5; 6-Way Type-1 (SA_6W_YRA, operator): RF + Rail welding 4, riser
#     stacking 3, T-Nut welding 7, Final 3; Type-2 (SA_6W_YNC): RF + Rail welding 3, stacking 3, T-Nut
#     welding 7, Final 7; Location Pin stacking (SA_LPS) 2; Nut welding (SA_PWM) 5;
#   YWD: YWD SS tape pasting 2, visual inspection 1, sticker print & pasting 5 (with Bkt fitment + visual
#     insp. + packing); YWD Recliner, 2UA Recliner, Gear Lifter 5.
TRAIN_DAYS = (
    ("SEAT_SLIDER", "", ("FINALINSPECTION", "HARNESS"), 7),
    ("SEAT_SLIDER", "", ("LIGHTERPROTECTOR", "ADVANCEBENDING", "SLIDEFORCEINSPECTION", "ENDCAP"), 2),
    ("SEAT_SLIDER", "", ("MANUALMOVEMENT",), 5),
    ("SEAT_SLIDER", "", ("LOWERRAILGREASING", "STOPPERANDTABBENDING", "SEMIAUTO"), 2),
    ("SEAT_SLIDER", "", ("UPPERRAILGREASING", "LOCKMECHANISM", "BALLGUIDEINSERT", "RAILASSY"), 5),
    ("RECLINER", "", ("FINALINSPECTION",), 7),
    ("RECLINER", "", ("",), 5),
    ("LOOP_PIPE", "", ("",), 5),
    ("SUB_ASSEMBLY", "SA_4W_", ("FINALINSPECTION",), 5),
    ("SUB_ASSEMBLY", "SA_4W_", ("WELDING",), 4),
    ("SUB_ASSEMBLY", "SA_6W_YRA", ("FINALINSPECTION",), 3),
    ("SUB_ASSEMBLY", "SA_6W_YRA", ("TNUT",), 7),
    ("SUB_ASSEMBLY", "SA_6W_YRA", ("STACKING",), 3),
    ("SUB_ASSEMBLY", "SA_6W_YRA", ("PROJECTIONWELDING",), 4),
    ("SUB_ASSEMBLY", "SA_6W_YNC", ("FINALINSPECTION", "TNUT"), 7),
    ("SUB_ASSEMBLY", "SA_6W_YNC", ("STACKING", "PROJECTIONWELDING"), 3),
    ("SUB_ASSEMBLY", "SA_LPS", ("STACKING",), 2),
    ("SUB_ASSEMBLY", "SA_PWM", ("NUTPROJECTIONWELDING",), 5),
    ("YWD", "YWD_SS", ("TAPE",), 2),
    ("YWD", "YWD_SS", ("VISUALINSPECTION",), 1),
    ("YWD", "YWD_SS", ("STICKER",), 5),
    ("YWD", "YWD_RC", ("",), 5),
    ("YWD", "TWO_UA_REC", ("",), 5),
    ("YWD", "TWO_UA_GEAR_LIFT", ("",), 5),
)
SPAN_FROM = date(2026, 11, 24)    # go-live: 4M days before it are not changed
# 2026-12-13 (operator): OK qty by MES at shift end, reminders (see fill_ok / reminders)
OK_FILL_AFTER_MIN = 15  # = control_board_4m.FILL_GRACE_MIN: the shift's parts are all in by then
OK_REFRESH_H = 12       # MES keeps its own OK up to date (OT parts) this long after the shift end
REMIND_ROLES = {"operator", "leader", "shift_incharge", "section_incharge", "production_incharge", "production"}
REMIND_CACHE_S = 60

# ── the form ────────────────────────────────────────────────────────────────
# Keys in the sheet's own order (install_sheets.py CIN_SCRIPT gives every box
# its key by position — the format is fixed).
_Q = [f"q{n}.{c}" for i in range(1, 8) for n in (i, i + 7) for c in ("date", "shift", "ok", "ng")]
KEYS_A = ("part_name", "model", "cust_part_no", "issue_date", "tbdi_part_no", "shift", "start_batch",
          "originator", "cp_man", "cp_machine", "cp_material", "cp_method", "cp_tool", "cp_others",
          "details", "child_part", "supplier")
KEYS_B = ("acceptance", "cust_intimation", "qa_remarks")
KEYS_END = ("end_batch", "qty_produced", "ng_qty", "retro", "comments", "termination_date")
FORM_KEYS = KEYS_A + KEYS_B + tuple(_Q) + KEYS_END
FORM_KEY_SET = set(FORM_KEYS)
CP_KEYS = ("cp_man", "cp_machine", "cp_material", "cp_method", "cp_tool", "cp_others")
YESNO_KEYS = {"acceptance", "cust_intimation"}
NUM_KEYS = {k for k in _Q if k.endswith((".ok", ".ng"))} | {"qty_produced", "ng_qty"}
LONG_KEYS = {"details", "qa_remarks", "retro", "comments"}
# 2026-11-24 (operator): RETROACTIVE CHECK STATUS is filled by production with the
# closing part (it was Quality's); Quality closes with the TERMINATION DATE.
# 2026-11-26 (operator): COMMENTS IF ANY is Quality's (written when closing, saved by
# "Approve & Close" with the termination date).
QUALITY_KEYS = set(KEYS_B) | {"termination_date", "comments"}
END_KEYS = ("end_batch", "qty_produced", "ng_qty", "retro")
REQ_END = (("end_batch", "End batch code"), ("qty_produced", "Qty produced"), ("ng_qty", "NG qty"),
           ("retro", "Retroactive check status (OK/NG)"))
_QROW = re.compile(r"^q(\d+)\.(date|shift|ok|ng)$")
PART_A_KEYS = set(KEYS_A)
# filled by MES on a note raised from the sheet / Shift Allocation — frozen
AUTO_KEYS = {"issue_date", "shift", "cp_man", "q1.date", "q1.shift"}
# 2026-12-14 (operator): PART NAME by default from the zone: Seat Slider "SEAT SLIDER", Recliner
# "RECLINER", Loop Pipe "LOOP HANDLE"; the YWD zone by line ("YWD SS", "YWD REC", "GEAR LIFTER",
# "2UA REC").  Sub-Assembly has none (typed).  Set when a note is raised, and filled into open notes not
# yet sent to Quality whose box is empty (sweep); it stays editable.
ZONE_PART = {"SEAT_SLIDER": "SEAT SLIDER", "RECLINER": "RECLINER", "LOOP_PIPE": "LOOP HANDLE"}
LINE_PART = {"YWD_SS": "YWD SS", "YWD_RC": "YWD REC", "TWO_UA_GEAR_LIFT": "GEAR LIFTER",
             "TWO_UA_REC": "2UA REC", "NUT LIFTING": "NUT LIFTING"}
PART_DEFAULTS = set(ZONE_PART.values()) | set(LINE_PART.values())
# 2026-11-19 (operator): every Part A box is compulsory except CUSTOMER PART NO
# and TBDI PART NO; the "IF SUPPLIER RELATED CHANGE" boxes (child part, supplier)
# only when MATERIAL is ticked.  Part A goes to Quality with "Submit to Quality".
REQ_A = (("part_name", "Part name"), ("model", "Model"), ("issue_date", "Issue date"), ("shift", "Shift"),
         ("start_batch", "Start batch code"), ("originator", "Originator name"),
         ("details", "Details of changing points"))
REQ_SUPPLIER = (("child_part", "Child part name"), ("supplier", "Supplier name"))
REQ_B = (("acceptance", "Change acceptance (YES / NO)"), ("qa_remarks", "QA remarks (confirmation method)"))
STATUS_TEXT = {"A_PENDING": "Part A pending", "QA_PENDING": "Waiting for Quality approval",
               "OPEN": "Approved by Quality", "END_PENDING": "Sent to Quality for closing", "CLOSED": "Closed",
               "CANCELLED": "Not required (mark removed)", "NOT_REQUIRED": "Not required any more"}
# 2026-11-26 (operator): "change acceptance me by default yes and neeche wale me by default no …
# remarks wale area me by default training has been given to operator … part a wale detail
# section me bhi yeh line … har letter type karne par save na ho … approve kare tab hi save ho
# aur tab hi sign add ho jaye … qty produced me ok qty ka sum and ng qty me ng qty ka sum … end
# batch code me 3rd ya 7th day ki date holiday ko hatakar … retroactive check status me by
# default ok yadi ng qty 0 hai … termination date end batch code wali hi hogi … comments me kuchh
# likhega tab hi approve and close ka button".
#  * Part B opens with B_DEFAULTS (Quality can change them); nothing is saved until Quality's
#    "Approve" (POST /submit?stage=b), which saves Part B and puts the QA sign (part_b_by).
#  * QTY PRODUCED / NG QTY / END BATCH CODE are worked out from the date-wise rows (CALC_KEYS);
#    the retroactive check opens as RETRO_OK when no part was NG.
#  * Quality closes with "Approve & Close" (stage=close): the comments are saved, the termination
#    date = the end batch code, and the closing QA sign is who pressed it.
TRAINING_LINE = "TRAINING HAS BEEN GIVEN TO OPERATOR."
B_DEFAULTS = {"acceptance": "YES", "cust_intimation": "NO", "qa_remarks": TRAINING_LINE}
RETRO_OK = "OK\nALL PARTS CHECKED, FOUND OK."
CALC_KEYS = ("end_batch", "qty_produced", "ng_qty")


def _now() -> datetime:
    return datetime.now()


def _naive(ts) -> Optional[datetime]:
    """TIMESTAMPTZ from the DB (session time zone = plant time) -> naive local."""
    return ts.replace(tzinfo=None) if ts is not None and getattr(ts, "tzinfo", None) else ts


def _label(d: date, shift) -> str:
    return d.strftime("%d-%m-%Y") + (f" ({shift})" if shift else "")


def _no(cid) -> str:
    return f"CIN-{int(cid):05d}"


def _reasons(s) -> set:
    return {x for x in str(s or "").split(",") if x in REASON_ORDER}


def _rs(st) -> str:
    return ",".join(r for r in REASON_ORDER if r in st)


# ── tables ──────────────────────────────────────────────────────────────────
_ready = False


def _create(cur) -> None:
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_cin (
                     id           SERIAL PRIMARY KEY,
                     line_id      INTEGER NOT NULL,
                     mark_date    DATE NOT NULL,
                     shift_name   VARCHAR(10),
                     operator_id  INTEGER,
                     op_code      TEXT,
                     op_name      TEXT,
                     process      TEXT,
                     reasons      TEXT NOT NULL DEFAULT '',
                     from_line    TEXT,
                     source       VARCHAR(10) NOT NULL DEFAULT 'AUTO',
                     active       BOOLEAN NOT NULL DEFAULT TRUE,
                     fields       JSONB NOT NULL DEFAULT '{}'::jsonb,
                     auto_text    TEXT,
                     part_a_at    TIMESTAMPTZ,
                     part_a_by    TEXT,
                     part_b_at    TIMESTAMPTZ,
                     part_b_by    TEXT,
                     q_alert_at   TIMESTAMPTZ,
                     q_filled_at  TIMESTAMPTZ,
                     created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                     created_by   TEXT,
                     updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                     updated_by   TEXT)""")
    cur.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_cb_cin_trigger
                     ON mes_cb_cin (line_id, operator_id, mark_date) WHERE operator_id IS NOT NULL""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_cb_cin_line ON mes_cb_cin (line_id, mark_date)")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_cin_log (
                     id         BIGSERIAL PRIMARY KEY,
                     cin_id     INTEGER NOT NULL,
                     at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                     by_user    TEXT,
                     what       TEXT,
                     old_values JSONB,
                     new_values JSONB)""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_cb_cin_log ON mes_cb_cin_log (cin_id, at)")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_cin_alarm (
                     cin_id   INTEGER PRIMARY KEY,
                     first_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                     last_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     sent     INTEGER NOT NULL DEFAULT 1)""")


def ensure(cur) -> None:
    """Own tables, created once per process (catalog check first: no DDL when
    they exist; created in their own transaction, short lock timeout)."""
    global _ready
    if _ready:
        return
    cur.execute("""SELECT count(*) AS n FROM pg_class
                    WHERE relname IN ('mes_cb_cin', 'mes_cb_cin_log', 'mes_cb_cin_alarm') AND relkind = 'r'""")
    if int((cur.fetchone() or {}).get("n") or 0) < 3:
        with get_conn() as c2:
            _create(c2.cursor())
            c2.commit()
        print("[CIN] tables ready (mes_cb_cin, mes_cb_cin_log, mes_cb_cin_alarm)", flush=True)
    cur.execute("SELECT to_regclass('mes_cb_cin_span') IS NOT NULL AS ok")
    if not (cur.fetchone() or {}).get("ok"):
        with get_conn() as c2:                          # a NEW table: nothing else is locked
            _create_span(c2.cursor())
            c2.commit()
        print("[CIN] table ready (mes_cb_cin_span)", flush=True)
    if not _end_cols(cur):
        return                                          # retried on a later call
    _need_col(cur)
    _ready = True


_need_ok = False


def _need_col(cur) -> bool:
    """2026-12-14: mes_cb_cin.span_need (a ● note's training days) — added by the deploy before the restart
    (no DDL here).  Without it span_need is not written and a ● note keeps 7 days, as before."""
    global _need_ok
    if not _need_ok:
        cur.execute("""SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'mes_cb_cin' AND column_name = 'span_need'""")
        _need_ok = bool(cur.fetchone())
    return _need_ok


_REJ_COLS = ("reject_reason", "reject_by", "reject_at", "reject_stage")    # 2026-11-28
_rej_ok = False
_rej_alter_at = 0.0


def _reject_cols(cur) -> bool:
    """2026-11-28: mes_cb_cin.reject_* (Quality's reject with a reason).  Added by the deploy
    before the restart; if not, tried here at most once a minute with a short lock timeout."""
    global _rej_ok, _rej_alter_at
    if _rej_ok:
        return True
    cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                    WHERE table_name = 'mes_cb_cin' AND column_name = ANY(%s)""", (list(_REJ_COLS),))
    if int((cur.fetchone() or {}).get("n") or 0) >= len(_REJ_COLS):
        _rej_ok = True
        return True
    import time as _t
    if _t.time() - _rej_alter_at < 60:
        return False
    _rej_alter_at = _t.time()
    try:
        with get_conn() as c2:
            x = c2.cursor()
            x.execute("SET LOCAL lock_timeout = '2s'")
            x.execute("""ALTER TABLE mes_cb_cin ADD COLUMN IF NOT EXISTS reject_reason TEXT,
                                            ADD COLUMN IF NOT EXISTS reject_by TEXT,
                                            ADD COLUMN IF NOT EXISTS reject_at TIMESTAMPTZ,
                                            ADD COLUMN IF NOT EXISTS reject_stage TEXT""")
            c2.commit()
        print("[CIN] reject columns added", flush=True)
        _rej_ok = True
        return True
    except Exception as e:
        print(f"[CIN] reject columns not added yet: {str(e)[:120]}", flush=True)
        return False


def rejected_of(r: dict) -> Optional[dict]:
    """The last Quality reject while the note still waits for production's correction:
    stage 'a' → Part A pending again, stage 'end' → the closing part not sent again yet."""
    if not r.get("reject_at"):
        return None
    st = status_of(r)
    stage = r.get("reject_stage") or ""
    if (stage == "a" and st == "A_PENDING") or (stage == "end" and st == "OPEN"):
        return {"reason": r.get("reject_reason") or "", "by": r.get("reject_by"), "stage": stage,
                "at": _naive(r["reject_at"]).isoformat(timespec="minutes")}
    return None


_END_COLS = ("end_at", "end_by", "span_days", "span_end")
_alter_at = 0.0
_cols_ok = False


def _end_cols(cur) -> bool:
    """2026-11-24: mes_cb_cin.end_at / end_by (closing part sent) and span_days /
    span_end (monitoring days).  Normally added by the deploy before the restart;
    if not, tried here at most once a minute with a short lock timeout."""
    global _alter_at, _cols_ok
    cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                    WHERE table_name = 'mes_cb_cin' AND column_name = ANY(%s)""", (list(_END_COLS),))
    if int((cur.fetchone() or {}).get("n") or 0) >= len(_END_COLS):
        _cols_ok = True
        return True
    import time as _t
    if _t.time() - _alter_at < 60:
        return False
    _alter_at = _t.time()
    try:
        with get_conn() as c2:
            x = c2.cursor()
            x.execute("SET LOCAL lock_timeout = '2s'")
            x.execute("""ALTER TABLE mes_cb_cin ADD COLUMN IF NOT EXISTS end_at TIMESTAMPTZ,
                                            ADD COLUMN IF NOT EXISTS end_by TEXT,
                                            ADD COLUMN IF NOT EXISTS span_days INTEGER,
                                            ADD COLUMN IF NOT EXISTS span_end TEXT""")
            c2.commit()
        print("[CIN] closing / monitoring columns added", flush=True)
        _cols_ok = True
        return True
    except Exception as e:
        print(f"[CIN] closing columns not added yet: {str(e)[:120]}", flush=True)
        return False


def _create_span(cur) -> None:
    """2026-11-24: the days after the note's own day whose MAN circle the note
    keeps red (day_no = the operator's working day on the process, 2..7)."""
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_cin_span (
                     cin_id     INTEGER NOT NULL,
                     line_id    INTEGER NOT NULL,
                     mark_date  DATE NOT NULL,
                     shift_name VARCHAR(10) NOT NULL,
                     day_no     INTEGER,
                     created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                     PRIMARY KEY (cin_id, mark_date, shift_name))""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_cb_cin_span_line ON mes_cb_cin_span (line_id, mark_date)")


def _create_okfill(cur) -> None:
    """2026-12-13: the OK qty MES wrote into a date-wise row (kept up to date only while the row still holds it)."""
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_cb_cin_okfill (
                     cin_id     INTEGER NOT NULL,
                     row_i      INTEGER NOT NULL,
                     mark_date  DATE NOT NULL,
                     shift_name VARCHAR(10) NOT NULL,
                     qty        INTEGER NOT NULL,
                     filled_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                     PRIMARY KEY (cin_id, row_i))""")


_okfill_ready = False


def okfill_ready(cur) -> bool:
    """The OK-qty table, made once by the background fill (never by a page: a failure only skips the fill)."""
    global _okfill_ready
    if _okfill_ready:
        return True
    cur.execute("SELECT to_regclass('mes_cb_cin_okfill') IS NOT NULL AS ok")
    if not (cur.fetchone() or {}).get("ok"):
        try:
            with get_conn() as c2:                      # a NEW table: nothing else is locked
                _create_okfill(c2.cursor())
                c2.commit()
            print("[CIN] table ready (mes_cb_cin_okfill)", flush=True)
        except Exception as e:
            print(f"[CIN] mes_cb_cin_okfill not made yet: {str(e)[:120]}", flush=True)
            return False
    _okfill_ready = True
    return True


def _log(cur, cin_id, who, what, old=None, new=None) -> None:
    cur.execute("""INSERT INTO mes_cb_cin_log (cin_id, at, by_user, what, old_values, new_values)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (cin_id, _now(), str(who or "")[:100], what, Json(old) if old is not None else None,
                 Json(new) if new is not None else None))


# ── state ───────────────────────────────────────────────────────────────────
def _txt(f: dict, k: str) -> str:
    return str((f or {}).get(k) or "").strip()


def req_a_keys(f: dict) -> list:
    """Compulsory Part A boxes for this note (the supplier block only with MATERIAL ticked)."""
    return [k for k, _ in REQ_A] + ([k for k, _ in REQ_SUPPLIER] if _txt(f, "cp_material") else [])


def missing_a(f: dict) -> list:
    miss = [lab for k, lab in REQ_A if not _txt(f, k)]
    if _txt(f, "cp_material"):
        miss += [lab for k, lab in REQ_SUPPLIER if not _txt(f, k)]
    if "details" not in [k for k, _ in REQ_A if not _txt(f, k)] and not details_core(f.get("details")):
        miss.append("Details of changing points")       # only the "AT <line> -" start
    if not any(_txt(f, k) for k in CP_KEYS):
        miss.append("Changing point (tick at least one)")
    return miss


def missing_b(f: dict) -> list:
    return [lab for k, lab in REQ_B if not _txt(f, k)]


def _typed(r: dict) -> bool:
    """Anything a person entered (not just what MES filled in)."""
    f = r.get("fields") or {}
    for k, v in f.items():
        if not str(v or "").strip() or k in AUTO_KEYS or re.match(r"^q\d+\.(date|shift)$", k):
            continue
        if k == "details" and str(v).strip().upper() == str(r.get("auto_text") or "").strip().upper():
            continue
        if k == "part_name" and str(v).strip().upper() in PART_DEFAULTS:
            continue
        return True
    return False


def status_of(r: dict) -> str:
    f = r.get("fields") or {}
    if r.get("source") == "AUTO" and not r.get("active"):
        return "NOT_REQUIRED" if _typed(r) else "CANCELLED"
    if missing_a(f) or not r.get("part_a_at"):        # 2026-11-19: until "Submit to Quality"
        return "A_PENDING"
    if missing_b(f) or not r.get("part_b_at"):      # 2026-11-26: until Quality's "Approve"
        return "QA_PENDING"
    if _txt(f, "termination_date"):
        return "CLOSED"
    if r.get("end_at"):                             # 2026-11-24: closing part sent
        return "END_PENDING"
    return "OPEN"


def _who_text(r: dict) -> str:
    name, code = (r.get("op_name") or "").strip(), (r.get("op_code") or "").strip()
    return f"{name} ({code})" if name and code else name or code


def span_of(r: dict) -> int:
    """Monitoring days of a note: from a ● the training days of the operator's process (span_need,
    2026-12-14; 7 when not known), 3 from a direct □, else 1 (an operator from another line / zone)."""
    rs = _reasons(r.get("reasons"))
    if FIRST in rs and r.get("span_need"):
        return int(r["span_need"])
    return max([SPAN_DAYS.get(x, 1) for x in rs] or [1])


def marked(r: dict) -> bool:
    """A ● / □ note (monitoring days from SPAN_FROM), not only an operator from another line / zone."""
    return bool(_reasons(r.get("reasons")) & MARK_REASONS)


def _tkey(s) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(s or "").upper())


def train_days(zone, line_name, process) -> Optional[int]:
    """2026-12-14: the TRAINING DAYS FOR OJT of a new associate on this process (TRAIN_DAYS), or None."""
    z, ln, k = str(zone or "").strip().upper(), str(line_name or "").strip().upper(), _tkey(process)
    if not k:
        return None
    for tz, pre, words, n in TRAIN_DAYS:
        if tz == z and ln.startswith(pre) and any(w in k for w in words):
            return n
    return None


def need_days(zone, line_name, processes) -> int:
    """Days a ● note is monitored: the most training days among the processes the operator works (a linked
    group, e.g. 6-Way T-Nut welding + Final); SPAN_DAYS[FIRST] when none of them is known."""
    got = [d for d in (train_days(zone, line_name, p) for p in processes or ()) if d]
    return max(got) if got else SPAN_DAYS[FIRST]


def span_ready(r: dict) -> bool:
    """The monitoring days are over (or there are none): the closing part can go."""
    return r.get("source") != "AUTO" or span_of(r) <= 1 or bool(r.get("span_end"))


def _open_text(r: dict) -> str:
    n = span_of(r)
    if r.get("source") == "AUTO" and n > 1 and not r.get("span_end"):
        return f"Approved by Quality · monitoring day {int(r.get('span_days') or 1)} of {n}"
    return "Approved by Quality · fill the OK / NG qty, then Send to Quality"


def delete_block(r: dict) -> Optional[str]:
    """2026-12-02 (operator): why an admin may not delete this note yet, or None.
    An automatic note is re-checked by the background sync while its day is within
    SWEEP_DAYS of today: deleting it then would only raise it again, so it is
    refused, naming what still needs it (an Operator sheet mark and / or the Shift
    Allocation).  After that window MES no longer re-checks the day, so it may go."""
    if r.get("source") != "AUTO" or not r.get("active"):
        return None
    d = r.get("mark_date")
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    if not isinstance(d, date):
        return None
    free = d + timedelta(days=SWEEP_DAYS + 1)
    if _now().date() >= free:
        return None
    rs = _reasons(r.get("reasons"))
    mark, alloc = bool(rs & MARK_REASONS), bool(rs & ALLOC_REASONS)
    frm = f" (operator from {r.get('from_line')})" if r.get("from_line") else " (operator from another line / zone)"
    if mark and alloc:
        need = "the Operator sheet mark (● / □) and the Shift Allocation of that day" + frm
    elif mark:
        need = "the Operator sheet mark (● / □) of that day"
    elif alloc:
        need = "the Shift Allocation of that day" + frm
    else:
        need = "a trigger of that day"
    when = f"{free:%d-%m-%Y}, when MES stops re-checking that day."
    if mark and not alloc:
        return (f"This note is still required by {need}. Remove the mark (the note then reads "
                f'"Not required") to delete it now, or delete it from {when}')
    return f"This note is still required by {need}. It can be deleted from {when}"


def summary(r: dict) -> dict:
    st = status_of(r)
    rs = _reasons(r.get("reasons"))
    why = [REASON_TEXT[x] + (f" ({r.get('from_line')})" if x == OTHER and r.get("from_line") else "") for x in REASON_ORDER if x in rs]
    return {"id": r["id"], "no": _no(r["id"]), "line_id": r["line_id"], "line_name": r.get("line_name"),
            "zone_name": r.get("zone_name"), "date": str(r["mark_date"]), "shift": r.get("shift_name"),
            "label": _label(r["mark_date"], r.get("shift_name")), "operator_id": r.get("operator_id"),
            "op_code": r.get("op_code") or "", "op_name": r.get("op_name") or "", "who": _who_text(r),
            "process": r.get("process") or "", "reasons": [x for x in REASON_ORDER if x in rs],
            "reason_text": ", ".join(why), "from_line": r.get("from_line"), "source": r.get("source"),
            "active": bool(r.get("active")), "status": st,
            "del_block": delete_block(r),           # 2026-12-02: why it cannot be deleted yet (None = it can)
            "status_text": ("Part A filled: Submit to Quality" if st == "A_PENDING" and not missing_a(r.get("fields") or {})
                            else _open_text(r) if st == "OPEN" else STATUS_TEXT.get(st, st)),
            "submitted": bool(r.get("part_a_at")),
            # 2026-11-24: the closing part ("Send to Quality") and the monitoring days
            "end_sent": bool(r.get("end_at")), "end_by": r.get("end_by"),
            "end_at": _naive(r["end_at"]).isoformat(timespec="minutes") if r.get("end_at") else None,
            "span_days": r.get("span_days"), "span_of": span_of(r), "span_end": r.get("span_end"),
            "pending": st == "A_PENDING" and r.get("source") == "AUTO" and bool(r.get("active")),
            "missing_a": missing_a(r.get("fields") or {}), "missing_b": missing_b(r.get("fields") or {}),
            "part_a_by": r.get("part_a_by"), "part_b_by": r.get("part_b_by"),
            "part_a_at": _naive(r["part_a_at"]).isoformat(timespec="minutes") if r.get("part_a_at") else None,
            "part_b_at": _naive(r["part_b_at"]).isoformat(timespec="minutes") if r.get("part_b_at") else None,
            "rejected": rejected_of(r),                  # 2026-11-28: Quality's reject, until sent again
            "created_at": _naive(r["created_at"]).isoformat(timespec="minutes") if r.get("created_at") else None}


# ── who ─────────────────────────────────────────────────────────────────────
def is_admin(user) -> bool:
    from routers.control_board_cells import is_admin as _a
    return _a(user)


def can_b(cur, user) -> bool:
    """Part B (Quality feedback): quality incharge, the Quality department, admin."""
    if is_admin(user):
        return True
    role = (user or {}).get("role")
    if role == "quality_incharge":
        return True
    if role != "department":
        return False
    cur.execute("""SELECT lower(COALESCE(d.slug, d.name, '')) AS s FROM mes_admin a
                     LEFT JOIN mes_departments d ON d.id = a.department_id WHERE a.id = %s""", ((user or {}).get("id"),))
    return ((cur.fetchone() or {}).get("s") or "") == "quality"


def quality_users(cur) -> list:
    cur.execute("""SELECT a.id FROM mes_admin a LEFT JOIN mes_departments d ON d.id = a.department_id
                    WHERE a.role = 'quality_incharge'
                       OR (a.role = 'department' AND lower(COALESCE(d.slug, d.name, '')) = 'quality')""")
    ids = [r["id"] for r in cur.fetchall()]
    if not ids:                                   # never lost: admins instead
        cur.execute("SELECT id FROM mes_admin WHERE role IN ('admin', 'plant_head')")
        ids = [r["id"] for r in cur.fetchall()]
    return ids


def _prod_today(cur, line_id: int) -> date:
    from routers.control_board_cells import prod_day_fn
    return prod_day_fn(cur, line_id)(_now())


# 2026-11-17 (operator, later): "details of changing points always starting 'At
# line name' se" — the details always begin "AT <LINE> - "; the originator is
# the line leader saved in Shift Allocation for the note's line / date / shift,
# and the originator sign is that leader's signature (Employee Master), as on
# the other Control Board sheets; no note counts as filled without a tick in
# CHANGING POINT.
def line_prefix(line_name) -> str:
    ln = str(line_name or "").strip().upper()
    return f"AT {ln} - " if ln else ""


def details_core(text, line_name=None) -> str:
    """The details without their "AT <line> -" start."""
    t = str(text or "").strip()
    pat = (r"^AT\s+" + re.escape(str(line_name).strip()) + r"\b\s*[-:,.]*\s*") if line_name \
        else r"^AT\s+[A-Za-z0-9_]+\s*-\s*"
    m = re.match(pat, t, re.I)
    return t[m.end():].strip() if m else t


def with_prefix(text, line_name) -> str:
    core = details_core(text, line_name)
    return (line_prefix(line_name) + core) if core else ""


def _shift_of(r: dict) -> Optional[str]:
    sh = r.get("shift_name") or str((r.get("fields") or {}).get("shift") or "").strip().upper()
    return sh if sh in SHIFTS else None


def leader_of(cur, line_id: int, d: date, shift: Optional[str]) -> Optional[dict]:
    """The line leader saved in Shift Allocation for this line / date / shift,
    with the signature from Employee Master (None when not saved)."""
    if shift not in SHIFTS:
        return None
    cur.execute("""SELECT a.id, a.username, lm.signature_image FROM mes_leader_shift_alloc sa
                     JOIN mes_admin a ON a.id = sa.leader_id
                     LEFT JOIN mes_leader_meta lm ON lm.admin_id = sa.leader_id
                    WHERE sa.line_id = %s AND sa.shift_date = %s AND sa.shift_name = %s
                    ORDER BY sa.leader_id LIMIT 1""", (line_id, d, shift))
    r = cur.fetchone()
    if not r or not (r.get("username") or "").strip():
        return None
    sig = r.get("signature_image")
    return {"id": r["id"], "name": sheet_name(r["username"]),
            "signature": sig if sig and str(sig).startswith("data:image/") else None}


def part_default(cur, line_id) -> str:
    """The note's PART NAME by default: by zone, the YWD zone by line ("" = none, typed)."""
    cur.execute("""SELECT l.line_name, z.zone_name FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE l.id = %s""", (line_id,))
    r = cur.fetchone() or {}
    zone = str(r.get("zone_name") or "").strip().upper()
    line = str(r.get("line_name") or "").strip().upper()
    if zone == "YWD":
        return LINE_PART.get(line) or line.replace("_", " ")
    return ZONE_PART.get(zone, "")


def fill_part_names(cur) -> int:
    """Open notes not yet sent to Quality with an empty PART NAME get the zone's default."""
    cur.execute("""SELECT id, line_id, mark_date FROM mes_cb_cin
                    WHERE part_a_at IS NULL AND (active OR source <> 'AUTO')
                      AND COALESCE(TRIM(fields->>'part_name'), '') = ''
                      AND COALESCE(fields->>'termination_date', '') = '' ORDER BY id""")
    rows = [dict(x) for x in cur.fetchall()]
    names, n = {}, 0
    for r in rows:
        L = r["line_id"]
        if L not in names:
            names[L] = part_default(cur, L)
        pn = names[L]
        if not pn:
            continue
        cur.execute("""UPDATE mes_cb_cin SET fields = fields || jsonb_build_object('part_name', %s::text)
                        WHERE id = %s AND part_a_at IS NULL AND COALESCE(TRIM(fields->>'part_name'), '') = ''
                        RETURNING id""", (pn, r["id"]))
        if not cur.fetchone():
            continue
        _log(cur, r["id"], "MES", "part name by zone", {"part_name": ""}, {"part_name": pn})
        n += 1
        try:
            from routers.cb_history import touch
            touch(L, str(r["mark_date"])[:7], {"4m"})
        except Exception:
            pass
    return n


def fill_leaders(cur, d_from: date, d_to: date) -> int:
    """Originator = the Shift Allocation line leader, once saved (it wins)."""
    cur.execute("""SELECT * FROM mes_cb_cin WHERE mark_date BETWEEN %s AND %s
                      AND (active OR source <> 'AUTO')""", (d_from, d_to))
    n, now = 0, _now()
    for r in [dict(x) for x in cur.fetchall()]:
        ld = leader_of(cur, r["line_id"], r["mark_date"], _shift_of(r))
        f = dict(r.get("fields") or {})
        # 2026-11-19 (operator): an open note's empty START BATCH CODE = its date
        batch = (not _txt(f, "start_batch") and not r.get("part_a_at")
                 and (_txt(f, "issue_date") or r["mark_date"].strftime("%d-%m-%Y")))
        if batch:
            f["start_batch"] = batch
            _log(cur, r["id"], "MES", "start batch code = date", {"start_batch": ""}, {"start_batch": batch})
        if not ld or f.get("originator") == ld["name"]:
            if batch:
                cur.execute("UPDATE mes_cb_cin SET fields=%s, updated_at=%s, updated_by='MES' WHERE id=%s",
                            (Json(f), now, r["id"]))
                n += 1
            continue
        old = f.get("originator") or ""
        f["originator"] = ld["name"]
        sets = {"fields": Json(f), "updated_at": now, "updated_by": "MES"}
        cols = list(sets)
        cur.execute(f"UPDATE mes_cb_cin SET {', '.join(c + '=%s' for c in cols)} WHERE id=%s",
                    tuple(sets[c] for c in cols) + (r["id"],))
        _log(cur, r["id"], "MES", "originator from Shift Allocation", {"originator": old}, {"originator": ld["name"]})
        n += 1
    return n


# ── triggers ────────────────────────────────────────────────────────────────
def _months(d0: date, d1: date) -> list:
    out, d = [], d0.replace(day=1)
    while d <= d1:
        out.append(d.strftime("%Y-%m"))
        d = (d + timedelta(days=32)).replace(day=1)
    return out


def _mark_triggers(cur, line_id: int, d_from: date, d_to: date, op: Optional[int] = None) -> dict:
    """{(operator, date): (reason, set_shift)} — first days of ● / □ runs in [d_from, d_to]."""
    lo = d_from - timedelta(days=RUN_LOOKBACK)
    cur.execute("""SELECT cell_key, value, month, set_shift FROM mes_cb_ops_cell
                    WHERE line_id = %s AND sheet_no = 0 AND month = ANY(%s) AND value <> ''
                      AND cell_key ~ %s""",
                (line_id, _months(lo, d_to), rf"^o{int(op)}\.d[0-9]+$" if op else r"^o[0-9]+\.d[0-9]+$"))
    per: dict = {}
    for r in cur.fetchall():
        m = re.match(r"^o(\d+)\.d(\d+)$", r["cell_key"] or "")
        if not m:
            continue
        y, mo, dd = int(r["month"][:4]), int(r["month"][5:7]), int(m.group(2))
        if not (1 <= dd <= calendar.monthrange(y, mo)[1]):
            continue
        d = date(y, mo, dd)
        if lo <= d <= d_to:
            per.setdefault(int(m.group(1)), []).append((d, (r["value"] or "").strip(), r.get("set_shift")))
    out = {}
    for o, lst in per.items():
        run = False
        for d, v, ss in sorted(lst):
            start = FIRST if v == "●" else TRAIN if (v == "□" and not run) else None
            if v in ("●", "□"):
                run = True
            elif v == "○":
                run = False
            if start and d_from <= d <= d_to:
                out[(o, d)] = (start, ss if ss in SHIFTS else None)
    return out


def _groups_at(cur, d: date) -> dict:
    """{line_id: group_id} of Standard Data → Line Groups on production date d."""
    try:
        from routers.standard_data import line_groups_at
    except Exception as e:                       # never stops the notes: every line its own group
        print(f"[CIN] line groups not read: {str(e)[:120]}", flush=True)
        return {}
    return line_groups_at(cur, d)


def _alloc_triggers(cur, d_from: date, d_to: date) -> dict:
    """{(line, operator, date): (shift, from text)} — the first shift of a stint
    on a line outside the operator's own line group (or zone).  2026-12-01: a line
    in no group is a group of its own, so with no groups this is the rule of 17-Nov
    (usual line = the line he worked most in the 30 days before)."""
    lo = d_from - timedelta(days=HOME_DAYS + 1)
    cur.execute("""SELECT operator_id, shift_date, shift_name, line_id FROM mes_manpower_allocations
                    WHERE removed_at IS NULL AND shift_date BETWEEN %s AND %s AND shift_name = ANY(%s)""",
                (lo, d_to, list(SHIFTS)))
    slots: dict = {}
    for r in cur.fetchall():
        slots.setdefault(r["operator_id"], {}).setdefault(
            (r["shift_date"], SHIFTS.index(r["shift_name"])), set()).add(r["line_id"])
    if not slots:
        return {}
    cur.execute("SELECT id, line_name, zone_id FROM mes_lines")
    lines = {r["id"]: r for r in cur.fetchall()}
    cur.execute("SELECT id, zone_name FROM mes_zones")
    zones = {r["id"]: r["zone_name"] for r in cur.fetchall()}
    cur.execute("SELECT id, zone_id FROM mes_operators WHERE id = ANY(%s)", (list(slots),))
    opz = {r["id"]: r["zone_id"] for r in cur.fetchall()}
    gmaps: dict = {}

    def grp(x, d):                                 # the line's group on day d; no group = the line itself
        m = gmaps.get(d)
        if m is None:
            m = gmaps[d] = _groups_at(cur, d)
        g = m.get(x)
        return ("g", g) if g is not None else ("l", x)

    out = {}
    for o, sl in slots.items():
        keys = sorted(sl)
        for i, k in enumerate(keys):
            d = k[0]
            if not (d_from <= d <= d_to):
                continue
            prev = sl[keys[i - 1]] if i else set()
            for L in sorted(sl[k]):
                if L in prev:                              # the stint on this line began earlier
                    continue
                lz = (lines.get(L) or {}).get("zone_id")
                cnt, last, lcnt, llast = Counter(), {}, Counter(), {}
                nsh = 0                                    # saved shifts in the 30 days
                for kk in keys[:i]:
                    if d - timedelta(days=HOME_DAYS) <= kk[0] < d:
                        nsh += 1
                        for x in sl[kk]:
                            g = grp(x, d)
                            cnt[g] += 1
                            last[g] = kk
                            lcnt[x] += 1
                            llast[x] = kk
                if cnt and nsh >= HOME_MIN_SHIFTS:
                    home_g = max(cnt, key=lambda g: (cnt[g], last[g]))
                    if home_g == grp(L, d):                # the operator's own group (or usual line): no note
                        continue
                    home = max((x for x in lcnt if grp(x, d) == home_g), key=lambda x: (lcnt[x], llast[x]))
                    hl = lines.get(home) or {}
                    txt = hl.get("line_name") or f"line {home}"
                    if hl.get("zone_id") and lz and hl["zone_id"] != lz:
                        txt += f" ({zones.get(hl['zone_id']) or 'another zone'})"
                else:                                      # no / too little recent history: Employee Master zone
                    oz = opz.get(o)
                    if not (oz and lz and oz != lz):
                        continue
                    txt = f"{zones.get(oz) or 'another'} zone"
                out.setdefault((L, o, d), (SHIFTS[k[1]], txt))
    return out


def _alloc_day(cur, line_id: int, op: int, d: date):
    """(shift, process) of the operator on this line that day (Shift Allocation)."""
    cur.execute("""SELECT a.shift_name, p.process_name FROM mes_manpower_allocations a
                     LEFT JOIN mes_processes p ON p.id = a.process_id
                    WHERE a.line_id = %s AND a.operator_id = %s AND a.shift_date = %s
                      AND a.removed_at IS NULL AND a.shift_name = ANY(%s)
                    ORDER BY a.shift_name, p.display_order NULLS LAST""", (line_id, op, d, list(SHIFTS)))
    r = cur.fetchone()
    return (r["shift_name"], r["process_name"] or "") if r else (None, "")


def _auto_text(reasons: set, who: str, process: str, from_line: Optional[str], line_name=None) -> str:
    on = f" ON {process}" if process else ""
    parts = []
    if FIRST in reasons:
        parts.append(f"NEW OPERATOR {who} - FIRST DAY{on}")
    if TRAIN in reasons:
        parts.append(f"OPERATOR {who} - TRAINING DONE, STARTED{on}")
    if OTHER in reasons:
        parts.append(f"OPERATOR {who} FROM {from_line or 'ANOTHER LINE'} - DEPLOYED{on}")
    base = re.sub(r"\s+", " ", line_prefix(line_name) + "; ".join(parts)).strip().upper()
    return (base[:560] + "\n" + TRAINING_LINE)[:600]          # 2026-11-26 (operator): the training line after it


def sync(cur, line_ids=None, d_from: Optional[date] = None, d_to: Optional[date] = None,
         op: Optional[int] = None, kinds=("mark", "alloc"), who: str = "MES") -> set:
    """Bring the notes raised by MES (source AUTO) of [d_from, d_to] in line with
    the Operator sheet marks ("mark") and Shift Allocation ("alloc"); then the 4M
    MAN circles.  Returns the (line, date, shift) circles touched.  Runs inside
    the caller's transaction (the caller commits)."""
    ensure(cur)
    today = _now().date()
    d_to = min(d_to or today, today)
    d_from = max(CIN_START, d_from or (d_to - timedelta(days=SWEEP_DAYS)))
    if d_from > d_to:
        return set()
    want: dict = {}

    def w_of(k):
        return want.setdefault(k, {"reasons": set(), "shift": None, "set_shift": None, "from": None})

    if "mark" in kinds:
        lids = list(line_ids) if line_ids else None
        if lids is None:
            cur.execute("""SELECT DISTINCT line_id FROM mes_cb_ops_cell
                            WHERE sheet_no = 0 AND month = ANY(%s) AND value IN ('●', '□')""",
                        (_months(d_from - timedelta(days=RUN_LOOKBACK), d_to),))
            lids = [r["line_id"] for r in cur.fetchall()]
        for L in lids:
            for (o, d), (reason, ss) in _mark_triggers(cur, L, d_from, d_to, op).items():
                w = w_of((L, o, d))
                w["reasons"].add(reason)
                w["set_shift"] = ss
    if "alloc" in kinds:
        for (L, o, d), (sh, txt) in _alloc_triggers(cur, d_from, d_to).items():
            if (line_ids and L not in line_ids) or (op and o != op):
                continue
            w = w_of((L, o, d))
            w["reasons"].add(OTHER)
            w["shift"], w["from"] = sh, txt
    redo = (MARK_REASONS if "mark" in kinds else set()) | (ALLOC_REASONS if "alloc" in kinds else set())

    q = ["source = 'AUTO'", "mark_date BETWEEN %s AND %s"]
    a = [d_from, d_to]
    if line_ids:
        q.append("line_id = ANY(%s)")
        a.append(list(line_ids))
    if op:
        q.append("operator_id = %s")
        a.append(op)
    cur.execute(f"SELECT * FROM mes_cb_cin WHERE {' AND '.join(q)}", a)
    existing = cur.fetchall()
    ops_needed = {o for (_l, o, _d) in want} | {e["operator_id"] for e in existing if e.get("operator_id")}
    info = {}
    if ops_needed:
        cur.execute("SELECT id, full_name, employee_id, badge_code FROM mes_operators WHERE id = ANY(%s)", (list(ops_needed),))
        info = {r["id"]: r for r in cur.fetchall()}
    now = _now()
    touched = set()
    cur.execute("SELECT id, line_name FROM mes_lines")
    lnames = {x["id"]: x["line_name"] for x in cur.fetchall()}

    def op_who(o):
        r = info.get(o) or {}
        name = (r.get("full_name") or f"Operator {o}").strip()
        code = str(r.get("employee_id") or r.get("badge_code") or "").strip()
        return name, code

    for e in existing:
        k = (e["line_id"], e["operator_id"], e["mark_date"])
        w = want.pop(k, None)
        old = _reasons(e["reasons"])
        new = (old - redo) | (w["reasons"] if w else set())
        frm = (w["from"] if w and w["from"] else e.get("from_line")) if OTHER in new else None
        shift = e.get("shift_name")
        process = e.get("process") or ""
        if w and (not shift or w["shift"]):
            sh_a, proc_a = _alloc_day(cur, e["line_id"], e["operator_id"], e["mark_date"])
            shift = w["shift"] or sh_a or shift or w["set_shift"]
            process = proc_a or process
        if new == old and bool(new) == bool(e["active"]) and shift == e.get("shift_name") \
                and frm == e.get("from_line") and process == (e.get("process") or ""):
            continue
        name, code = op_who(e["operator_id"])
        who_s = f"{name} ({code})" if code else name
        f = dict(e.get("fields") or {})
        auto = _auto_text(new, who_s, process, frm, lnames.get(e["line_id"])) if new else (e.get("auto_text") or "")
        if new and _txt(f, "details") in ("", (e.get("auto_text") or "").strip()):
            f["details"] = auto                     # still MES's own text: follow the reasons
        if shift and shift != e.get("shift_name"):
            f["shift"] = shift
            if _txt(f, "q1.date") == e["mark_date"].strftime("%d-%m-%Y"):
                f["q1.shift"] = shift
        cur.execute("""UPDATE mes_cb_cin SET reasons=%s, active=%s, shift_name=%s, from_line=%s, process=%s,
                              auto_text=%s, fields=%s, updated_at=%s, updated_by=%s WHERE id=%s""",
                    (_rs(new), bool(new), shift, frm, process, auto, Json(f), now, who, e["id"]))
        _log(cur, e["id"], who, "trigger", {"reasons": _rs(old), "active": bool(e["active"]), "shift": e.get("shift_name")},
             {"reasons": _rs(new), "active": bool(new), "shift": shift})
        print(f"[CIN] {_no(e['id'])} line {e['line_id']} {e['mark_date']}: {_rs(old) or '-'} -> {_rs(new) or '- (not required)'}", flush=True)
        touched.add((e["line_id"], e["mark_date"], e.get("shift_name")))
        touched.add((e["line_id"], e["mark_date"], shift))

    for (L, o, d), w in want.items():
        if not w["reasons"]:
            continue
        sh_a, process = _alloc_day(cur, L, o, d)
        shift = w["shift"] or sh_a or w["set_shift"]
        name, code = op_who(o)
        who_s = f"{name} ({code})" if code else name
        auto = _auto_text(w["reasons"], who_s, process, w["from"], lnames.get(L))
        ds = d.strftime("%d-%m-%Y")
        f = {"issue_date": ds, "shift": shift or "", "cp_man": "1", "details": auto, "q1.date": ds, "q1.shift": shift or "",
             "start_batch": ds}                     # 2026-11-19 (operator): start batch code = the date
        pn = part_default(cur, L)                   # 2026-12-14 (operator): part name by zone
        if pn:
            f["part_name"] = pn
        ld = leader_of(cur, L, d, shift)
        if ld:
            f["originator"] = ld["name"]
        cur.execute("""INSERT INTO mes_cb_cin (line_id, mark_date, shift_name, operator_id, op_code, op_name, process,
                                               reasons, from_line, source, active, fields, auto_text,
                                               created_at, created_by, updated_at, updated_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'AUTO',TRUE,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (line_id, operator_id, mark_date) WHERE operator_id IS NOT NULL DO NOTHING
                       RETURNING id""",
                    (L, d, shift, o, code, name, process, _rs(w["reasons"]), w["from"], Json(f), auto,
                     now, who, now, who))
        x = cur.fetchone()
        if x:
            _log(cur, x["id"], who, "raised", None, {"reasons": _rs(w["reasons"]), "shift": shift, "from": w["from"]})
            print(f"[CIN] raised {_no(x['id'])}: line {L} {_label(d, shift)} {who_s} [{_rs(w['reasons'])}]", flush=True)
            touched.add((L, d, shift))
    # 2026-11-24: the days after the note's own day (7 from a ●, 3 from a direct □)
    touched |= sync_spans(cur, line_ids, op)
    if touched:
        sync_4m(cur, touched)
    return touched


def _cell_day(month, cell_key) -> Optional[date]:
    m = re.match(r"^o\d+\.d(\d+)$", cell_key or "")
    try:
        return date(int(month[:4]), int(month[5:7]), int(m.group(1))) if m else None
    except ValueError:
        return None


def _span(cur, c: dict, upto: date) -> tuple:
    """({(date, shift): day_no}, days counted, why it ended) — why: DONE (all 7 /
    3 days), MOVED (another process), MARK (his next ● / ○), MAX (30 days), or
    None while it runs.  The circles are the MAN circles this note keeps red BESIDES its
    own one.  2026-11-24 (operator): "first day assign hota hai toh man ke liye
    input 7 din tak red hoga, lekin wo operator usi process par assign hona
    chahiye 7 din tak lagatar; shift change ho jati hai toh red shift ke
    according" — and a □ put directly (multi-skill): 3 days.
      * a day = a day the operator is in Shift Allocation on THIS line (A / B);
        the note's own day is day 1 (● + 6 □ = 7).  Days without one (weekly
        off, leave) are skipped; each counted day is red on the shift(s) he
        worked that day;
      * the run on the process ends at the first day on another process of
        this line, at his next ● (a new note) or ○ on this sheet, or after
        SPAN_MAX_DAYS calendar days;
      * an operator from another line only (OTHER): his first shift, as before.
    2026-12-14 (operator): a ● note runs for the TRAINING DAYS of the operator's process (need_days() of the
    processes of his first allocated day, else of the note's process; 7 when not known) — the 4th value
    returned (None for a □ / other-line note)."""
    first = FIRST in _reasons(c.get("reasons"))
    n = span_of(c)
    L, o, d0 = c["line_id"], c.get("operator_id"), c["mark_date"]
    if (n <= 1 and not first) or not o or not c.get("active") or c.get("source") != "AUTO":
        return {}, 1, None, None
    end = min(upto, d0 + timedelta(days=SPAN_MAX_DAYS))
    if end < d0:
        return {}, 1, None, None
    marked = None
    cur.execute("""SELECT cell_key, month FROM mes_cb_ops_cell
                    WHERE line_id = %s AND sheet_no = 0 AND month = ANY(%s) AND value IN ('●', '○')
                      AND cell_key ~ %s""", (L, _months(d0, end), rf"^o{int(o)}\.d[0-9]+$"))
    for r in cur.fetchall():
        dd = _cell_day(r["month"], r["cell_key"])
        if dd and d0 < dd <= end:
            end = dd - timedelta(days=1)                # a new ● / a ○ ends this run
            marked = True
    cur.execute("""SELECT a.shift_date, a.shift_name, a.process_id, p.process_name
                     FROM mes_manpower_allocations a LEFT JOIN mes_processes p ON p.id = a.process_id
                    WHERE a.line_id = %s AND a.operator_id = %s AND a.removed_at IS NULL
                      AND a.shift_date BETWEEN %s AND %s AND a.shift_name = ANY(%s)""",
                (L, o, d0, end, list(SHIFTS)))
    days: dict = {}
    names: dict = {}
    for r in cur.fetchall():
        x = days.setdefault(r["shift_date"], (set(), set()))
        x[0].add(r["shift_name"])
        if r["process_id"]:
            x[1].add(int(r["process_id"]))
            names[int(r["process_id"])] = r.get("process_name") or ""
    ref = days[d0][1] if d0 in days and days[d0][1] else \
        next((days[d][1] for d in sorted(days) if days[d][1]), set())
    need = None
    if first:
        zone, line_name = _line_meta(cur, L)
        procs = [names.get(p) for p in sorted(ref)] if ref else [c.get("process")]
        n = need = need_days(zone, line_name, procs)
    out = {}
    for sh in (days[d0][0] if d0 in days else ()):
        if sh != c.get("shift_name"):                   # both shifts on the first day
            out[(d0, sh)] = 1
    k, why = 1, None
    for d in sorted(x for x in days if x > d0):
        if k >= n:
            break
        shs, procs = days[d]
        if ref and procs and not (procs & ref):
            why = "MOVED"                               # moved to another process
            break
        k += 1
        for sh in shs:
            out[(d, sh)] = k
    if k >= n:
        why = "DONE"
    elif not why and marked:
        why = "MARK"
    elif not why and upto >= d0 + timedelta(days=SPAN_MAX_DAYS):
        why = "MAX"
    return out, k, why, need


_LMETA: dict = {}
_LMETA_AT = 0.0


def _line_meta(cur, line_id: int) -> tuple:
    """(zone name, line name) of a line; the line master read at most every 10 min."""
    global _LMETA, _LMETA_AT
    import time as _t
    if line_id not in _LMETA or _t.time() - _LMETA_AT > 600:
        cur.execute("""SELECT l.id, l.line_name, z.zone_name FROM mes_lines l
                         LEFT JOIN mes_zones z ON z.id = l.zone_id""")
        _LMETA = {int(r["id"]): (r.get("zone_name") or "", r.get("line_name") or "") for r in cur.fetchall()}
        _LMETA_AT = _t.time()
    return _LMETA.get(int(line_id), ("", ""))


def sync_spans(cur, line_ids=None, op: Optional[int] = None) -> set:
    """mes_cb_cin_span in line with _span() for the notes of the last
    SPAN_MAX_DAYS days (days from SPAN_FROM only).  Returns the (line, date,
    shift) MAN circles whose cover changed (the caller runs sync_4m)."""
    ensure(cur)
    touched = set()
    cur.execute("""SELECT s.cin_id, s.line_id, s.mark_date, s.shift_name FROM mes_cb_cin_span s
                     LEFT JOIN mes_cb_cin c ON c.id = s.cin_id
                    WHERE c.id IS NULL OR NOT c.active OR c.source <> 'AUTO'""")
    for g in cur.fetchall():                            # note gone / not required any more
        cur.execute("DELETE FROM mes_cb_cin_span WHERE cin_id=%s AND mark_date=%s AND shift_name=%s",
                    (g["cin_id"], g["mark_date"], g["shift_name"]))
        touched.add((g["line_id"], g["mark_date"], g["shift_name"]))
    q = ["source = 'AUTO'", "active", "operator_id IS NOT NULL", "mark_date >= %s"]
    a: list = [_now().date() - timedelta(days=SPAN_MAX_DAYS + 1)]
    if line_ids:
        q.append("line_id = ANY(%s)")
        a.append(list(line_ids))
    if op:
        q.append("operator_id = %s")
        a.append(op)
    cur.execute(f"SELECT * FROM mes_cb_cin WHERE {' AND '.join(q)} ORDER BY id", a)
    notes = [dict(r) for r in cur.fetchall()]
    if not notes:
        return touched
    cur.execute("SELECT cin_id, mark_date, shift_name, day_no FROM mes_cb_cin_span WHERE cin_id = ANY(%s)",
                ([c["id"] for c in notes],))
    have: dict = {}
    for r in cur.fetchall():
        have.setdefault(r["cin_id"], {})[(r["mark_date"], r["shift_name"])] = r["day_no"]
    upto: dict = {}
    for c in notes:
        L = c["line_id"]
        if c.get("end_at") or _txt(c.get("fields") or {}, "termination_date"):
            continue                    # 2026-11-24: sent for closing / closed -> its days are final
        if L not in upto:
            upto[L] = _prod_today(cur, L)
        span, days_n, why, need = _span(cur, c, upto[L])
        want = {k: v for k, v in span.items() if k[0] >= SPAN_FROM}
        old = have.get(c["id"], {})
        if _cols_ok and (c.get("span_days"), c.get("span_end")) != (days_n, why):
            cur.execute("UPDATE mes_cb_cin SET span_days = %s, span_end = %s WHERE id = %s", (days_n, why, c["id"]))
        # 2026-12-14: a ● note's training days (process-wise); a □ / other-line note keeps none
        if need is not None and c.get("span_need") != need and _need_col(cur):
            cur.execute("UPDATE mes_cb_cin SET span_need = %s WHERE id = %s", (need, c["id"]))
            _log(cur, c["id"], "MES", "monitoring days = training days of the process",
                 {"monitoring_days": str(c.get("span_need") or SPAN_DAYS[FIRST])}, {"monitoring_days": str(need)})
            print(f"[CIN] {_no(c['id'])} line {L}: training days of the process = {need}", flush=True)
            c["span_need"] = need
        _q_sync(cur, c, want, old)                      # the date-wise rows (date + shift by MES)
        if want == old:
            continue
        for (d, sh) in old.keys() - want.keys():
            cur.execute("DELETE FROM mes_cb_cin_span WHERE cin_id=%s AND mark_date=%s AND shift_name=%s",
                        (c["id"], d, sh))
        for (d, sh), k in want.items():
            if old.get((d, sh)) != k:
                cur.execute("""INSERT INTO mes_cb_cin_span (cin_id, line_id, mark_date, shift_name, day_no)
                               VALUES (%s,%s,%s,%s,%s)
                               ON CONFLICT (cin_id, mark_date, shift_name) DO UPDATE SET day_no = EXCLUDED.day_no""",
                            (c["id"], L, d, sh, k))
        touched |= {(L, d, sh) for (d, sh) in old.keys() ^ want.keys()}
        print(f"[CIN] {_no(c['id'])} line {L}: MAN red also on "
              + (", ".join(f"{_label(d, sh)} day {k}" for (d, sh), k in sorted(want.items())) or "no other day"), flush=True)
    return touched


def _q_fill(f: dict, want, old, mes_ok: Optional[dict] = None) -> dict:
    """2026-11-24 (operator): DATEWISE DETAILED STATUS OF OK / NG QTY — row 1 is
    the note's own day (set when it is raised); then one row per monitoring day
    and shift: DATE + SHIFT by MES, OK / NG typed by the line.  A row keeps its
    day once given (typed quantities never move to another day); a day that left
    the monitoring loses its row only when nothing was typed in it.
    Returns {key: value, or None to clear}."""
    def fmt(d):
        return d.strftime("%d-%m-%Y")

    def has(i, cols):
        return any(str(f.get(f"q{i}.{x}") or "").strip() for x in cols)
    rows = {}
    for i in range(2, 15):
        dt = str(f.get(f"q{i}.date") or "").strip()
        if dt:
            rows[(dt, str(f.get(f"q{i}.shift") or "").strip().upper())] = i
    free = [i for i in range(2, 15) if not has(i, ("date", "shift", "ok", "ng"))]
    wk = [(fmt(d), sh) for (d, sh) in sorted(want, key=lambda x: (x[0], SHIFTS.index(x[1]) if x[1] in SHIFTS else 9))]
    ch: dict = {}
    for key in wk:
        if key in rows or not free:
            continue
        i = free.pop(0)
        ch[f"q{i}.date"], ch[f"q{i}.shift"] = key
    gone = {(fmt(d), sh) for (d, sh) in old} - set(wk)
    for key, i in rows.items():
        if key in gone and not has(i, ("ok", "ng")):
            ch[f"q{i}.date"] = ch[f"q{i}.shift"] = None
        # 2026-12-14: a day that left the monitoring (fewer training days) also loses its row when only MES
        # filled it — its OK qty still MES's own value for that day (mes_cb_cin_okfill), no NG typed
        elif key in gone and not has(i, ("ng",)) and (mes_ok or {}).get(i) == (key[0], key[1], _txt(f, f"q{i}.ok")):
            ch[f"q{i}.date"] = ch[f"q{i}.shift"] = ch[f"q{i}.ok"] = None
    return ch


def _mes_ok(cur, cid: int) -> dict:
    """{row: (date dd-mm-yyyy, shift, qty)} — the OK qty MES itself wrote into the note's date-wise rows."""
    cur.execute("SELECT to_regclass('mes_cb_cin_okfill') IS NOT NULL AS ok")
    if not (cur.fetchone() or {}).get("ok"):
        return {}
    cur.execute("SELECT row_i, mark_date, shift_name, qty FROM mes_cb_cin_okfill WHERE cin_id = %s", (cid,))
    return {int(r["row_i"]): (r["mark_date"].strftime("%d-%m-%Y"), str(r["shift_name"] or "").upper(), str(r["qty"]))
            for r in cur.fetchall()}


def _q_sync(cur, c: dict, want, old) -> None:
    mes_ok = _mes_ok(cur, c["id"]) if set(old) - set(want) else {}
    if not _q_fill(c.get("fields") or {}, want, old, mes_ok):
        return
    cur.execute("SELECT fields FROM mes_cb_cin WHERE id = %s FOR UPDATE", (c["id"],))
    f = dict((cur.fetchone() or {}).get("fields") or {})
    ch = _q_fill(f, want, old, mes_ok)                  # again on the locked row (a save may be in between)
    if not ch:
        return
    gone_ok = [int(k[1:-3]) for k, v in ch.items() if v is None and k.endswith(".ok")]
    if gone_ok:                                         # MES's own OK qty went with its row
        cur.execute("DELETE FROM mes_cb_cin_okfill WHERE cin_id = %s AND row_i = ANY(%s)", (c["id"], gone_ok))
    before = {k: f.get(k, "") for k in ch}
    for k, v in ch.items():
        if v is None:
            f.pop(k, None)
        else:
            f[k] = v
    cur.execute("UPDATE mes_cb_cin SET fields = %s WHERE id = %s", (Json(f), c["id"]))
    c["fields"] = f
    _log(cur, c["id"], "MES", "monitoring days", before, {k: v or "" for k, v in ch.items()})


def mes_rows(cur, r: dict) -> list:
    """The date-wise rows MES gave a day to: the note's own day (row 1) and its
    monitoring days — [{i, date, shift, day, ok, ng}], OK / NG as typed."""
    if r.get("source") != "AUTO" or not r.get("id"):
        return []
    f = r.get("fields") or {}
    out = [{"i": 1, "date": r["mark_date"], "shift": r.get("shift_name"), "day": 1}]
    pos = {}
    for i in range(2, 15):
        dt = _txt(f, f"q{i}.date")
        if dt:
            pos[(dt, _txt(f, f"q{i}.shift").upper())] = i
    cur.execute("SELECT mark_date, shift_name, day_no FROM mes_cb_cin_span WHERE cin_id = %s ORDER BY 1, 2", (r["id"],))
    for x in cur.fetchall():
        i = pos.get((x["mark_date"].strftime("%d-%m-%Y"), x["shift_name"]))
        if i:
            out.append({"i": i, "date": x["mark_date"], "shift": x["shift_name"], "day": x["day_no"]})
    for o in out:
        o["ok"], o["ng"] = _txt(f, f"q{o['i']}.ok"), _txt(f, f"q{o['i']}.ng")
    return out


def _hand_rows(f: dict) -> list:
    """Date-wise rows typed by hand (a note raised by hand has no MES rows):
    [(i, date text, ok, ng)] for every row with anything in it."""
    out = []
    for i in range(1, 15):
        v = [_txt(f, f"q{i}.{x}") for x in ("date", "ok", "ng")]
        if any(v):
            out.append((i, *v))
    return out


def end_calc(r: dict, rows: list) -> dict:
    """2026-11-26 (operator): the closing part from the date-wise rows —
    QTY PRODUCED = every OK qty added up, NG QTY = every NG qty added up; END BATCH
    CODE = the date of the last monitoring day (the 3rd / 7th day the operator
    worked: days off and holidays are not monitoring days, a B shift counts on its
    production date) once the monitoring is over; RETROACTIVE CHECK = RETRO_OK when
    every row is filled and no part was NG.  {key: text, "" = not known yet}."""
    f = r.get("fields") or {}
    ok = ng = 0
    seen = False
    for i in range(1, 15):
        o, n = _txt(f, f"q{i}.ok"), _txt(f, f"q{i}.ng")
        if o.isdigit():
            ok += int(o); seen = True
        if n.isdigit():
            ng += int(n); seen = True
    year = (r.get("mark_date") or _now().date()).year
    if rows:
        days = [o["date"] for o in rows]
        complete = all(o["ok"] and o["ng"] for o in rows)
    else:
        hand = _hand_rows(f)
        days = [d for d in (_parse_day(x[1], year) for x in hand) if d]
        complete = bool(hand) and all(x[1] and x[2] and x[3] for x in hand)
    ready = span_ready(r)
    end = max(days).strftime("%d-%m-%Y") if ready and days else ""
    return {"qty_produced": str(ok) if seen else "", "ng_qty": str(ng) if seen else "", "end_batch": end,
            "retro": RETRO_OK if ready and complete and seen and ng == 0 else ""}


def missing_end(cur, r: dict, rows: Optional[list] = None) -> list:
    """What the closing part ("Send to Quality") still needs."""
    f = r.get("fields") or {}
    rows = mes_rows(cur, r) if rows is None else rows
    out = []
    if not span_ready(r):
        out.append(f"Monitoring runs until day {span_of(r)} (now day {int(r.get('span_days') or 1)})")
    for o in rows:
        if not (o["ok"] and o["ng"]):
            out.append(f"OK / NG qty {o['date'].strftime('%d-%m')}" + (f" ({o['shift']})" if o.get("shift") else ""))
    if not rows:                                      # a note raised by hand: its own rows, typed
        hand = _hand_rows(f)
        if not hand:
            out.append("OK / NG qty (at least one day)")
        for i, dt, o, n in hand:
            if not (dt and o and n):
                out.append(f"OK / NG qty row {i} (date, OK and NG)")
    calc = end_calc(r, rows)
    if span_ready(r) and not out and not calc["end_batch"]:
        out.append("End batch code (a date in the OK / NG rows)")
    if not (_txt(f, "retro") or calc["retro"]):
        out.append("Retroactive check status (OK/NG)")
    return out


_COVERS = """((c.mark_date = %s AND c.shift_name = %s)
              OR EXISTS (SELECT 1 FROM mes_cb_cin_span s
                          WHERE s.cin_id = c.id AND s.mark_date = %s AND s.shift_name = %s))"""


def sync_4m(cur, circles) -> None:
    """MAN circle red while a note needs it (updated_by 'CIN'); back to blank
    only when the note turned it red, no note needs it any more and nothing was
    typed into the circle's own row."""
    from routers import control_board_4m as cb4m
    cb4m._ensure(cur)
    for (L, d, sh) in circles:
        if sh not in SHIFTS:
            continue
        cur.execute(f"""SELECT count(*) AS n FROM mes_cb_cin c
                         WHERE c.line_id=%s AND c.source='AUTO' AND c.active AND {_COVERS}""", (L, d, sh, d, sh))
        if int((cur.fetchone() or {}).get("n") or 0):
            cur.execute("""INSERT INTO mes_cb_4m_mark (line_id, mark_date, shift_name, param, state, updated_by)
                           VALUES (%s,%s,%s,%s,'red','CIN')
                           ON CONFLICT (line_id, mark_date, shift_name, param)
                           DO UPDATE SET state='red', updated_by='CIN', updated_at=now()
                           WHERE mes_cb_4m_mark.state <> 'red'""", (L, d, sh, MAN))
            continue
        own = "AND COALESCE(slip_key, '') = ''" if cb4m._slip_cols else ""
        qty = "OR ok_qty IS NOT NULL OR ng_qty IS NOT NULL" if cb4m._qty_cols else ""
        cur.execute(f"""SELECT 1 FROM mes_cb_4m_detail
                         WHERE line_id=%s AND mark_date=%s AND shift_name=%s AND param=%s {own}
                           AND (COALESCE(change_text,'') <> '' OR COALESCE(product,'') <> ''
                                OR COALESCE(action_taken,'') <> '' OR COALESCE(quality_result,'') <> ''
                                OR COALESCE(manager,'') <> '' OR COALESCE(status,'') <> '' {qty}) LIMIT 1""",
                    (L, d, sh, MAN))
        if not cur.fetchone():
            cur.execute("""DELETE FROM mes_cb_4m_mark WHERE line_id=%s AND mark_date=%s AND shift_name=%s
                              AND param=%s AND updated_by='CIN'""", (L, d, sh, MAN))


# ── 4M sheet link ───────────────────────────────────────────────────────────
_DATE_RES = (re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$"),
             re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})$"),
             re.compile(r"^(\d{1,2})[-/.](\d{1,2})$"))


def _parse_day(s, year: int) -> Optional[date]:
    s = re.sub(r"\s+", "", str(s or ""))
    try:
        m = _DATE_RES[0].match(s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _DATE_RES[1].match(s)
        if m:
            y = int(m.group(3))
            return date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
        m = _DATE_RES[2].match(s)
        if m:
            return date(year, int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    return None


def four_m_values(r: dict, md: date, sh: str) -> dict:
    """What the 4M details row takes from the note (CAPITALS, as every 4M entry):
    MAN change details = operator name (code) - process; Product = part name / model;
    Action Taken = QA remarks (confirmation method); Quality Result = change
    acceptance (+ retroactive check); OK / NG Qty = the note's date-wise row for
    this date and shift."""
    f = r.get("fields") or {}

    def U(s, n=300):
        return re.sub(r"\s+", " ", str(s or "")).strip().upper()[:n]
    prod = " / ".join(x for x in (U(f.get("part_name")), U(f.get("model"))) if x)
    q = {"YES": "ACCEPTED", "NO": "NOT ACCEPTED"}.get(U(f.get("acceptance")), "")
    if q and U(f.get("retro")):
        q = (q + " - RETROACTIVE CHECK: " + U(f.get("retro")))[:300]
    ok = ng = None
    for i in range(1, 15):
        if _parse_day(f.get(f"q{i}.date"), md.year) != md:
            continue
        s2 = U(f.get(f"q{i}.shift"))
        if s2 and s2 != sh:
            continue
        o, n = _txt(f, f"q{i}.ok"), _txt(f, f"q{i}.ng")
        if o.isdigit() or n.isdigit():
            ok = int(o) if o.isdigit() else None
            ng = int(n) if n.isdigit() else None
            break
    # 2026-11-23 (operator): the MAN change details show only the operator's name,
    # code and the process deployed on; the rest (line, from-line, reason) is in
    # the CIN itself.  A note without an operator keeps its typed details.
    name, code, proc = U(r.get("op_name"), 120), U(r.get("op_code"), 40), U(r.get("process"), 160)
    if name:
        text = (f"{name} ({code})" if code else name) + (f" - {proc}" if proc else "")
    else:
        text = U(f.get("details")) or U(r.get("auto_text"))
    return {"text": text, "product": prod, "action": U(f.get("qa_remarks")),
            "quality": q, "ok": ok, "ng": ng}


def rows_for_4m(cur, line_id: int, d0: date, d1: date, shift: Optional[str] = None) -> dict:
    """{(date, shift): [note, …]} — the notes that keep a MAN circle red: on the
    note's own day and (2026-11-24) on the days of its span (7 from ●, 3 from a
    direct □; mes_cb_cin_span), one 4M row per note and day."""
    ensure(cur)
    cur.execute("""SELECT c.*, x.on_date, x.on_shift, x.day_no FROM mes_cb_cin c
                     JOIN LATERAL (SELECT c.mark_date AS on_date, c.shift_name AS on_shift, 1 AS day_no
                                   UNION ALL
                                   SELECT s.mark_date, s.shift_name, s.day_no FROM mes_cb_cin_span s
                                    WHERE s.cin_id = c.id) x ON TRUE
                    WHERE c.line_id = %s AND c.source = 'AUTO' AND c.active
                      AND c.mark_date BETWEEN %s AND %s
                      AND x.on_date BETWEEN %s AND %s AND x.on_shift = ANY(%s)
                      AND (%s::text IS NULL OR x.on_shift = %s)
                    ORDER BY c.created_at, c.id, x.on_date, x.on_shift""",
                (line_id, d0 - timedelta(days=SPAN_MAX_DAYS + 1), d1, d0, d1, list(SHIFTS), shift, shift))
    out: dict = {}
    seen = set()
    for r in cur.fetchall():
        r = dict(r)
        md, sh = r.pop("on_date"), r.pop("on_shift")
        if (r["id"], md, sh) in seen:
            continue
        seen.add((r["id"], md, sh))
        n = span_of(r)                                  # 2026-12-14: a ● note: the training days of its process
        st = status_of(r)
        r["v4m"] = four_m_values(r, md, sh)
        r["cin"] = {"id": r["id"], "no": _no(r["id"]), "status": st, "status_text": STATUS_TEXT.get(st, st),
                    "who": _who_text(r), "missing_a": missing_a(r.get("fields") or {}),
                    "day": r.pop("day_no") or 1, "days": n}
        out.setdefault((md, sh), []).append(r)
    return out


def linked(cur, line_id: int, d: date, shift: str) -> list:
    """Note numbers keeping this MAN circle red (own day or span day)."""
    ensure(cur)
    cur.execute(f"""SELECT c.id FROM mes_cb_cin c
                     WHERE c.line_id=%s AND c.source='AUTO' AND c.active AND {_COVERS}
                     ORDER BY c.id""", (line_id, d, shift, d, shift))
    return [r["id"] for r in cur.fetchall()]


def ops_map(cur, line_id: int, y: int, m: int) -> dict:
    """Operator sheet: {"o<operator>.d<day>": note} for the month's notes."""
    ensure(cur)
    cur.execute("""SELECT * FROM mes_cb_cin WHERE line_id=%s AND source='AUTO' AND active
                      AND mark_date BETWEEN %s AND %s""",
                (line_id, date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])))
    out = {}
    for r in cur.fetchall():
        s = summary(dict(r))
        out[f"o{r['operator_id']}.d{r['mark_date'].day}"] = {
            "id": s["id"], "no": s["no"], "status": s["status"], "text": s["status_text"],
            "why": s["reason_text"], "pending": s["pending"]}
    return out


def for_cell(cur, line_id: int, op: int, d: date) -> Optional[dict]:
    cur.execute("""SELECT * FROM mes_cb_cin WHERE line_id=%s AND operator_id=%s AND mark_date=%s
                      AND source='AUTO' AND active""", (line_id, op, d))
    r = cur.fetchone()
    if not r:
        return None
    s = summary(dict(r))
    return {"id": s["id"], "no": s["no"], "status": s["status"], "pending": s["pending"], "why": s["reason_text"]}


def pending_cin(cur, line_id: int, d: date, shift: str) -> list:
    """Shift Compile close gate: notes of this line / date / shift still missing Part A."""
    base = (shift or "").upper()
    if base.endswith("_OT"):
        base = base[:-3]
    if base not in SHIFTS:
        return []
    try:
        from routers.control_board_4m import _settings
        if not _settings(cur).get("cin_close_block", True):
            return []
        ensure(cur)
        cur.execute("""SELECT * FROM mes_cb_cin WHERE line_id=%s AND mark_date=%s AND shift_name=%s
                          AND source='AUTO' AND active ORDER BY id""", (line_id, d, base))
        out = []
        for r in cur.fetchall():
            miss = missing_a(r.get("fields") or {})
            if miss:
                out.append({"label": _label(d, base), "param": "CIN", "sheet": "change-info-note", "id": r["id"],
                            "missing": [f"Change Information Note {_no(r['id'])} ({_who_text(r)}): " + ", ".join(miss)]})
        return out
    except Exception as e:                                   # never break Shift Compile
        print(f"[CIN] pending check failed: {str(e)[:120]}", flush=True)
        return []


# ── alerts (background, every minute) ──────────────────────────────────────
def _send_user(uid, title, body, url, tag) -> None:
    from routers.push import send_to_user
    send_to_user(uid, title, body, url=url, tag=tag)


def _send_line(lid, title, body, url, tag) -> None:
    from routers.push import send_to_line
    send_to_line(lid, title, body, url=url, tag=tag)


def alerts(cur, now: Optional[datetime] = None) -> int:
    """Quality: urgent alert for a new note, again once Part A is filled.  Line
    team: alarm while Part A is open, then hourly, for 24 h.  A note must have
    stood for a minute first (a mark clicked through ● □ ○ alerts no one)."""
    from routers.control_board_4m import _settings, _shift_ends, _end_dt
    now = now or _now()
    cfg = _settings(cur)
    cur.execute("""SELECT c.*, l.line_name FROM mes_cb_cin c JOIN mes_lines l ON l.id = c.line_id
                    WHERE c.mark_date >= %s AND (c.active OR c.source <> 'AUTO') ORDER BY c.id""",
                (now.date() - timedelta(days=SWEEP_DAYS + 1),))
    rows = [dict(r) for r in cur.fetchall()]
    sent, qids = 0, None
    for r in rows:
        st = status_of(r)
        created = _naive(r["created_at"])
        settled = created <= now - timedelta(seconds=ALERT_DELAY_S)
        fresh = created >= now - timedelta(hours=ALERT_FOR_H)
        s = summary(r)
        where = f"{r['line_name']} · {s['label']}"
        url = f"/change-info-note?id={r['id']}"
        if cfg.get("cin_quality_alert", True):
            if (r["source"] == "AUTO" and r["active"] and not r.get("q_alert_at") and settled and fresh
                    and st in ("A_PENDING", "QA_PENDING")):          # Quality has not answered it yet
                qids = quality_users(cur) if qids is None else qids
                body = (f"URGENT · {where}: {s['who']} — {s['reason_text']}. Change Information Note "
                        f"{s['no']} raised; Quality confirmation needed.")
                for uid in qids:
                    try:
                        _send_user(uid, f"Change Information Note · {r['line_name']}", body, url, f"cin-q:{r['id']}")
                    except Exception as e:
                        print(f"[CIN] quality alert failed: {str(e)[:120]}", flush=True)
                cur.execute("UPDATE mes_cb_cin SET q_alert_at=%s WHERE id=%s", (now, r["id"]))
                _log(cur, r["id"], "MES", "quality alert", None, {"to": qids})
                sent += 1
                print(f"[CIN] quality alert {s['no']} -> {len(qids)} user(s)", flush=True)
            pa = _naive(r.get("part_a_at"))
            if pa and not r.get("q_filled_at") and st == "QA_PENDING" and pa >= now - timedelta(hours=ALERT_FOR_H):
                qids = quality_users(cur) if qids is None else qids
                body = (f"{where}: {s['no']}" + (f" ({s['who']})" if s["who"] else "")
                        + f" Part A submitted by {r.get('part_a_by') or 'production'}. Fill Part B (Quality feedback).")
                for uid in qids:
                    try:
                        _send_user(uid, f"CIN filled · {r['line_name']}", body, url, f"cin-qa:{r['id']}")
                    except Exception as e:
                        print(f"[CIN] quality alert failed: {str(e)[:120]}", flush=True)
                cur.execute("UPDATE mes_cb_cin SET q_filled_at=%s WHERE id=%s", (now, r["id"]))
                _log(cur, r["id"], "MES", "quality alert (Part A filled)", None, {"to": qids})
                sent += 1
        if cfg.get("cin_alarm", True) and r["source"] == "AUTO" and r["active"] and st == "A_PENDING" and settled:
            end = _end_dt(_shift_ends(cur, r["line_id"]), r["mark_date"], r["shift_name"]) if r.get("shift_name") else None
            if now > max(end or created, created) + timedelta(hours=ALERT_FOR_H):
                continue
            cur.execute("SELECT last_at, sent FROM mes_cb_cin_alarm WHERE cin_id=%s", (r["id"],))
            a = cur.fetchone()
            if a and _naive(a["last_at"]) > now - timedelta(minutes=ALARM_EVERY_MIN):
                continue
            todo = (f"Fill the Change Information Note {s['no']} (Part A: {', '.join(s['missing_a'])})"
                    if s["missing_a"] else f"Part A of {s['no']} is filled: press Submit to Quality")
            body = (f"{where}: {s['who']} — {s['reason_text']}. {todo}."
                    + (" The shift cannot be closed until then." if cfg.get("cin_close_block", True) else ""))
            try:
                _send_line(r["line_id"], "Change Information Note pending", body, url, f"cin:{r['id']}")
            except Exception as e:
                print(f"[CIN] line alarm failed: {str(e)[:120]}", flush=True)
                continue
            cur.execute("""INSERT INTO mes_cb_cin_alarm (cin_id, first_at, last_at) VALUES (%s,%s,%s)
                           ON CONFLICT (cin_id) DO UPDATE SET last_at=EXCLUDED.last_at, sent=mes_cb_cin_alarm.sent+1""",
                        (r["id"], now, now))
            sent += 1
            print(f"[CIN] line alarm {s['no']} {where} (#{(a['sent'] + 1) if a else 1})", flush=True)
    return sent


_training_done = False


def add_training_line(cur) -> int:
    """2026-11-26 (operator): the training line after MES's own details text, also on
    the notes raised before it — only those not sent to Quality whose details are still
    exactly MES's text (anything typed is left as it is).  Once per process."""
    cur.execute("""SELECT id, auto_text, fields FROM mes_cb_cin
                    WHERE source = 'AUTO' AND active AND part_a_at IS NULL AND coalesce(auto_text, '') <> ''
                      AND position(%s in auto_text) = 0""", (TRAINING_LINE,))
    n = 0
    for x in cur.fetchall():
        f = dict(x.get("fields") or {})
        old = str(x["auto_text"]).strip()
        if _txt(f, "details").upper() != old.upper():
            continue
        new = (old[:560] + "\n" + TRAINING_LINE)[:600]
        f["details"] = new
        cur.execute("UPDATE mes_cb_cin SET auto_text = %s, fields = %s WHERE id = %s", (new, Json(f), x["id"]))
        _log(cur, x["id"], "MES", "training line", {"details": old}, {"details": new})
        n += 1
    return n


# ── 2026-12-13: OK qty by MES, reminders ───────────────────────────────────
_HOUR_OK = re.compile(r"^hour_.+_ok$")
_TBL = re.compile(r"^[a-z0-9_]+$")


def line_shift_ok(cur, line_id: int, d: date, shift: str, tables: Optional[dict] = None) -> Optional[int]:
    """The line's OK parts of a shift: its dashboard row's hourly OK columns added up (= the Hourly Sheet's
    actual, OT hours included); None when the line has no such row / columns."""
    tables = {} if tables is None else tables
    if line_id not in tables:
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        t = str((cur.fetchone() or {}).get("db_table_name") or "").strip()
        tables[line_id] = t if _TBL.match(t) else ""
    t = tables[line_id]
    if not t:
        return None
    cur.execute(f"SELECT * FROM {t} WHERE record_date = %s AND shift_name = %s ORDER BY id DESC LIMIT 1", (d, shift))
    r = cur.fetchone()
    if not r:
        return None
    cols = [k for k in r.keys() if _HOUR_OK.match(k)]
    if not cols:
        return None
    return int(sum(int(r[k] or 0) for k in cols))


def fill_ok(cur, now: Optional[datetime] = None) -> int:
    """Each date-wise row of an open automatic note: OK QTY = the line's OK parts of that day / shift, 15 min
    after the shift ends; MES's value is kept up to date for OK_REFRESH_H hours (OT parts) while the row still
    holds it.  A value someone typed or changed is never touched.  Returns the rows written."""
    from routers.control_board_4m import _shift_ends, _end_dt
    now = now or _now()
    ensure(cur)
    if not okfill_ready(cur):
        return 0
    cur.execute("""SELECT * FROM mes_cb_cin WHERE source = 'AUTO' AND active AND end_at IS NULL AND mark_date >= %s
                      AND COALESCE(fields->>'termination_date', '') = '' ORDER BY id""", (CIN_START,))
    notes = [dict(r) for r in cur.fetchall()]
    if not notes:
        return 0
    cur.execute("SELECT * FROM mes_cb_cin_okfill WHERE cin_id = ANY(%s)", ([c["id"] for c in notes],))
    mes = {(r["cin_id"], r["row_i"]): r for r in cur.fetchall()}
    ends, tables, qty, wrote = {}, {}, {}, 0
    for c in notes:
        L = c["line_id"]
        todo = {}
        for o in mes_rows(cur, c):
            sh = o.get("shift")
            if sh not in SHIFTS:
                continue
            if L not in ends:
                ends[L] = _shift_ends(cur, L)
            end = _end_dt(ends[L], o["date"], sh)
            if not end or now < end + timedelta(minutes=OK_FILL_AFTER_MIN):
                continue
            have = (o.get("ok") or "").strip()
            if have:                                    # only MES's own value, same day, while it may still grow
                m = mes.get((c["id"], o["i"]))
                if (not m or str(m["qty"]) != have or (m["mark_date"], m["shift_name"]) != (o["date"], sh)
                        or now > end + timedelta(hours=OK_REFRESH_H)):
                    continue
            k = (L, o["date"], sh)
            if k not in qty:
                qty[k] = line_shift_ok(cur, L, o["date"], sh, tables)
            if qty[k] is None or str(qty[k]) == have:
                continue
            todo[o["i"]] = (o["date"], sh, qty[k], have)
        if not todo:
            continue
        cur.execute("SELECT fields, active, end_at FROM mes_cb_cin WHERE id = %s FOR UPDATE SKIP LOCKED", (c["id"],))
        x = cur.fetchone()                              # a save holding the note: next minute
        if not x or not x["active"] or x["end_at"]:
            continue
        f = dict(x.get("fields") or {})
        if _txt(f, "termination_date"):
            continue
        before, after = {}, {}
        for i, (d, sh, q, was) in sorted(todo.items()):
            key = f"q{i}.ok"
            if _txt(f, key) != was:                     # changed in between
                continue
            if i > 1 and (_txt(f, f"q{i}.date"), _txt(f, f"q{i}.shift").upper()) != (d.strftime("%d-%m-%Y"), sh):
                continue
            before[key], after[key] = was, str(q)
            f[key] = str(q)
            cur.execute("""INSERT INTO mes_cb_cin_okfill (cin_id, row_i, mark_date, shift_name, qty, filled_at)
                           VALUES (%s, %s, %s, %s, %s, %s)
                           ON CONFLICT (cin_id, row_i) DO UPDATE SET mark_date = EXCLUDED.mark_date,
                               shift_name = EXCLUDED.shift_name, qty = EXCLUDED.qty, filled_at = EXCLUDED.filled_at""",
                        (c["id"], i, d, sh, int(q), now))
        if not after:
            continue
        cur.execute("UPDATE mes_cb_cin SET fields = %s WHERE id = %s", (Json(f), c["id"]))
        _log(cur, c["id"], "MES", "OK qty (the line's OK parts of the shift)", before, after)
        wrote += len(after)
        try:
            from routers.cb_history import touch
            touch(c["line_id"], str(c["mark_date"])[:7], {"4m", "ops"})
        except Exception:
            pass
    return wrote


def _remind_rows(rows: list, today: date) -> list:
    """Rows of an earlier production day without OK / NG (the reminder starts the day after)."""
    return [o for o in rows if o["date"] < today and not (o["ok"] and o["ng"])]


def _reminders_compute(cur) -> dict:
    """{line_id: [reminder]} — the ● / □ notes (monitoring days) of the line and, from 14-Dec, the notes of
    an operator from another line / zone (one row: the note's own shift)."""
    cur.execute("""SELECT c.*, l.line_name FROM mes_cb_cin c JOIN mes_lines l ON l.id = c.line_id
                    WHERE c.source = 'AUTO' AND c.active AND c.end_at IS NULL AND c.mark_date >= %s
                      AND COALESCE(c.fields->>'termination_date', '') = '' ORDER BY c.mark_date, c.id""",
                (min(CIN_START, SPAN_FROM),))
    out, days = {}, {}
    for r in (dict(x) for x in cur.fetchall()):
        n = span_of(r)
        if marked(r) and r["mark_date"] < SPAN_FROM:
            continue                                    # ● / □ before the monitoring go-live: as before
        st = status_of(r)
        if st in ("CLOSED", "CANCELLED", "NOT_REQUIRED", "END_PENDING"):
            continue
        L = r["line_id"]
        if L not in days:
            days[L] = _prod_today(cur, L)
        rows = mes_rows(cur, r)
        due = _remind_rows(rows, days[L])
        base = {"id": r["id"], "no": _no(r["id"]), "line_id": L, "line_name": r.get("line_name"),
                "date": str(r["mark_date"]), "label": _label(r["mark_date"], r.get("shift_name")),
                "who": _who_text(r), "process": r.get("process") or "", "status": st, "span_of": n,
                "span_days": int(r.get("span_days") or 1)}
        # 2026-12-14: a note of an operator from another line / zone (no monitoring days)
        # 2026-12-14: by its reason (a ● note can have 1 training day too)
        frm = ("Operator from " + (r.get("from_line") or "another line / zone") + ". ") if not marked(r) else ""
        if not marked(r):
            base["from_line"] = r.get("from_line") or ""
        if due:
            no_ok = any(not o["ok"] for o in due)
            out.setdefault(L, []).append({**base, "kind": "fill", "rows": [
                {"date": o["date"].strftime("%d-%m-%Y"), "shift": o.get("shift") or "", "day": o.get("day") or 1,
                 "ok": o["ok"], "ng": o["ng"]} for o in due],
                "text": frm + ("Fill the OK / NG qty for " if no_ok else "Fill the NG qty for ")
                        + ", ".join(f"{o['date']:%d-%m}" + (f" ({o['shift']})" if o.get("shift") else "")
                                    + (f" · day {o.get('day') or 1}" if n > 1 else "") for o in due)
                        + (f" of {n}" if n > 1 else "") + ("" if n > 1 else ".")})
        elif st == "OPEN" and span_ready(r) and rows and all(o["ok"] and o["ng"] for o in rows):
            miss = missing_end(cur, r, rows)
            kd = int(r.get("span_days") or n)
            why = {"MOVED": "the operator moved to another process", "MARK": "a new ● / ○ on the Operator sheet",
                   "MAX": "30 days passed"}.get(r.get("span_end") or "", "")
            head = (frm + "OK / NG qty filled. " if n <= 1
                    else f"Monitoring finished ({n} of {n} days). " if kd >= n
                    else f"Monitoring ended on day {kd} of {n}" + (f" ({why}). " if why else ". "))
            out.setdefault(L, []).append({**base, "kind": "send", "rows": [], "missing": miss,
                "text": head + (f"Fill {', '.join(miss)}, then press Send to Quality." if miss
                                else "Press Send to Quality at the top of the note.")})
    return out


_rem_lock = threading.Lock()
_rem_cache = {"at": 0.0, "data": None}


def reminders_all(fresh: bool = False) -> dict:
    import time as _t
    with _rem_lock:
        if not fresh and _rem_cache["data"] is not None and _t.time() - _rem_cache["at"] < REMIND_CACHE_S:
            return _rem_cache["data"]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '20s'")
        ensure(cur)
        data = _reminders_compute(cur)
        conn.rollback()
    with _rem_lock:
        _rem_cache.update(at=_t.time(), data=data)
    return data


def sweep() -> None:
    """Background (with the 4M watcher): sync the last days, then alerts."""
    global _training_done
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        if not _training_done:
            n = add_training_line(cur)
            conn.commit()
            _training_done = True
            print(f"[CIN] training line added to {n} unsent note(s)", flush=True)
        if _now().date() >= CIN_START:
            sync(cur)
            conn.commit()
        today = _now().date()
        fill_leaders(cur, today - timedelta(days=SWEEP_DAYS + 1), today)
        conn.commit()
        # 2026-12-14 (operator): PART NAME by zone in open notes left empty
        try:
            cur.execute("SET LOCAL lock_timeout = '3s'")
            n = fill_part_names(cur)
            conn.commit()
            if n:
                print(f"[CIN] part name by zone: {n} note(s)", flush=True)
        except Exception as e:
            conn.rollback()
            print(f"[CIN] part name fill failed: {str(e)[:160]}", flush=True)
        # 2026-12-13 (operator): OK qty of the date-wise rows by MES at shift end
        try:
            cur.execute("SET LOCAL lock_timeout = '3s'")
            n = fill_ok(cur)
            conn.commit()
            if n:
                print(f"[CIN] OK qty by MES: {n} row(s)", flush=True)
        except Exception as e:
            conn.rollback()
            print(f"[CIN] OK qty fill failed: {str(e)[:160]}", flush=True)
        # 2026-11-26 (operator): the zone OJT of the process (Standard Data → OJT) attached to the note
        try:
            from routers.ojt_records import attach_cin_ojts
            attach_cin_ojts(cur)
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"[CIN] OJT attach failed: {str(e)[:160]}", flush=True)
        alerts(cur)
        conn.commit()


# ── endpoints ───────────────────────────────────────────────────────────────
def _locks(cur, r: dict, user, ld: Optional[dict] = None, rows: Optional[list] = None) -> dict:
    """{key: why} — boxes this login cannot change now."""
    adm, qb = is_admin(user), can_b(cur, user)
    f = r.get("fields") or {}
    auto = r.get("source") == "AUTO"
    st = status_of(r)
    a_old = (not missing_a(f)) and r["mark_date"] < _prod_today(cur, r["line_id"])
    # 2026-11-24: DATE + SHIFT of the monitoring days are MES's; the closing part
    # locks once it is sent; Quality closes only after it is sent
    autoq = {f"q{o['i']}.{x}" for o in (mes_rows(cur, r) if rows is None else rows) for x in ("date", "shift")}
    end_sent = bool(r.get("end_at"))
    out = {}
    for k in FORM_KEYS:
        why = None
        if k == "originator" and ld:
            why = "The line leader saved in Shift Allocation for this shift"
        elif k in CALC_KEYS:                             # 2026-11-26: worked out, for everyone
            why = ("Worked out by MES: the date of the last monitoring day" if k == "end_batch"
                   else "Worked out by MES: the OK qty of the rows added up" if k == "qty_produced"
                   else "Worked out by MES: the NG qty of the rows added up")
        elif auto and (k in AUTO_KEYS or k in autoq):
            why = "Filled by MES (Operator Visualization Sheet / Shift Allocation)"
        elif adm:
            why = None
        elif auto and not r.get("active"):
            why = "Not required any more: the operator's mark was changed"
        elif st == "CLOSED":
            why = "Closed: the termination date is filled"
        elif qb and k not in QUALITY_KEYS:
            # 2026-11-27 (operator): "jo bhi sheets quality ke pas approval ke liye ja rahi hai
            # usko wo edit na kar paye production wale part ko" — Quality gives the feedback
            # (Part B), the comments and closes; production's boxes are production's.
            why = "Production fills this part: Quality gives the feedback only"
        elif k == "termination_date":
            why = "Filled from the end batch code when Quality presses Approve & Close"
        elif end_sent and (k in END_KEYS or _QROW.match(k)):
            why = "Sent to Quality for closing: it can no longer be changed"
        elif k in QUALITY_KEYS and not qb:
            why = "Quality fills this part"
        elif k in KEYS_B and r.get("part_b_at"):
            why = "Approved by Quality: it can no longer be changed"
        elif k == "comments" and not end_sent:
            why = "Quality writes the comments when the note is sent for closing"
        elif k in PART_A_KEYS and r.get("part_a_at"):
            why = "Sent to Quality: Part A can no longer be changed"
        elif k in PART_A_KEYS and a_old:
            why = "Part A was filled on an earlier day: it cannot be changed"
        if why:
            out[k] = why
    return out


def _signs(cur, r: dict, ld: Optional[dict] = None) -> dict:
    """Originator sign = the Shift Allocation line leader's signature once Part A
    is filled (as on the other sheets: never a signature without the entries);
    no leader saved: the originator's name.  QA sign = who gave the feedback."""
    out = {}
    f = r.get("fields") or {}
    if r.get("part_a_at"):                       # 2026-11-19: signed by "Submit to Quality"
        out["originator"] = ({"name": ld["name"], "signature": ld["signature"]} if ld
                             else {"name": _txt(f, "originator"), "signature": None})
    end_by = None
    if _txt(f, "termination_date") and r.get("id"):
        cur.execute("""SELECT by_user FROM mes_cb_cin_log WHERE cin_id = %s AND new_values ? 'termination_date'
                         AND by_user <> 'MES' ORDER BY at DESC LIMIT 1""", (r["id"],))
        end_by = (cur.fetchone() or {}).get("by_user") or r.get("part_b_by")
    for side, who in (("qa", r.get("part_b_by")), ("qa_end", end_by)):
        if not who:
            continue
        cur.execute("""SELECT a.username, lm.signature_image FROM mes_admin a
                         LEFT JOIN mes_leader_meta lm ON lm.admin_id = a.id WHERE a.username = %s LIMIT 1""", (who,))
        x = cur.fetchone() or {}
        sig = x.get("signature_image")
        out[side] = {"name": sheet_name(who), "signature": sig if sig and str(sig).startswith("data:image/") else None}
    return out


def _can_submit(cur, r: dict, user, ld: Optional[dict] = None) -> bool:
    """2026-11-19: the "Submit to Quality" button applies — Part A not sent yet and
    the note still needed (whether every compulsory box is filled is shown apart)."""
    if r.get("part_a_at"):
        return False
    if r.get("source") == "AUTO" and not r.get("active"):
        return False
    return status_of(r) == "A_PENDING"


def _can_end(r: dict) -> bool:
    """2026-11-24: the closing part's "Send to Quality" applies — Part A sent,
    the closing part not sent yet, the note still needed and not closed."""
    if not r.get("part_a_at") or r.get("end_at"):
        return False
    if r.get("source") == "AUTO" and not r.get("active"):
        return False
    return status_of(r) == "OPEN"                    # 2026-11-26: after Quality's approval


def _shift_started(cur, line_id: int, d: date, shift: Optional[str]) -> bool:
    """Has this shift of the line begun (its OK / NG qty is then due)?"""
    if shift not in SHIFTS:
        return d <= _now().date()
    cur.execute("SELECT start_time FROM mes_shift_configs WHERE line_id = %s AND shift_name = %s", (line_id, shift))
    st = (cur.fetchone() or {}).get("start_time")
    return _now() >= datetime.combine(d, st) if st else d <= _now().date()


def _view(cur, cid: int, user) -> dict:
    cur.execute("""SELECT c.*, l.line_name, z.zone_name FROM mes_cb_cin c
                     JOIN mes_lines l ON l.id = c.line_id LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE c.id = %s""", (cid,))
    r = cur.fetchone()
    if not r:
        raise HTTPException(404, "Change Information Note not found")
    r = dict(r)
    ld = leader_of(cur, r["line_id"], r["mark_date"], _shift_of(r))
    f = dict(r.get("fields") or {})
    if ld:
        f["originator"] = ld["name"]             # (stored by the background pass / the next save)
    r["fields"] = f
    rows = mes_rows(cur, r)
    st, qb = status_of(r), can_b(cur, user)
    # 2026-11-26: what the boxes show (not saved by showing): the worked-out closing part,
    # the retroactive check's default, the termination date to come, and for Quality
    # the Part B defaults (saved by "Approve")
    calc = end_calc(r, rows)
    fd = dict(f)
    for k in CALC_KEYS:
        if calc[k] or not r.get("end_at"):
            if calc[k]:
                fd[k] = calc[k]
            else:
                fd.pop(k, None)
    if not _txt(f, "retro") and calc["retro"] and not r.get("end_at"):
        fd["retro"] = calc["retro"]
    if st == "END_PENDING" and not _txt(f, "termination_date"):
        fd["termination_date"] = _txt(fd, "end_batch")
    if st == "QA_PENDING" and qb and r.get("part_a_at"):
        for k, v in B_DEFAULTS.items():
            if not _txt(f, k):
                fd[k] = v
    ojt = None                                   # 2026-11-26: the OJT attached to the note
    cur.execute("""SELECT 1 AS ok FROM information_schema.columns
                    WHERE table_name = 'mes_ojt_records' AND column_name = 'cin_id'""")
    if cur.fetchone():
        cur.execute("""SELECT o.id, o.training_subjects FROM mes_ojt_records o WHERE o.cin_id = %s""", (cid,))
        x = cur.fetchone()
        if x:
            ojt = {"id": x["id"], "subjects": x.get("training_subjects") or ""}
    return {**summary(r), "fields": fd, "locks": _locks(cur, r, user, ld, rows), "ojt": ojt,
            "can_approve": st == "QA_PENDING" and qb and bool(r.get("part_a_at"))
                           and not (r.get("source") == "AUTO" and not r.get("active")),
            "can_close": st == "END_PENDING" and qb,
            # 2026-11-28: Quality's ✕ Reject (with a reason) beside Approve / Approve & Close
            "can_reject": (st == "QA_PENDING" and qb and bool(r.get("part_a_at"))
                           and not (r.get("source") == "AUTO" and not r.get("active"))) or (st == "END_PENDING" and qb),
            # 2026-11-24: the closing part ("Send to Quality") — boxes it needs, what is missing
            "can_end": _can_end(r), "span_ready": span_ready(r),
            "missing_end": missing_end(cur, r, rows),
            "required_end": [f"q{o['i']}.{x}" for o in rows for x in ("ok", "ng")] + list(END_KEYS),
            "due_q": [f"q{o['i']}.{x}" for o in rows if _shift_started(cur, r["line_id"], o["date"], o.get("shift"))
                      for x in ("ok", "ng")],
            "auto_keys": sorted(AUTO_KEYS) if r.get("source") == "AUTO" else [],
            "required_a": [k for k, _ in REQ_A], "required_b": [k for k, _ in REQ_B],
            "required_supplier": [k for k, _ in REQ_SUPPLIER],
            "can_submit": _can_submit(cur, r, user, ld),
            "details_prefix": line_prefix(r.get("line_name")), "leader": ld["name"] if ld else None,
            "can_b": qb, "admin": is_admin(user), "signs": _signs(cur, r, ld),
            # 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the last sign (admin only)
            "can_unsign": _last_cin_sign(r) if is_admin(user) else None,
            "now": _now().isoformat(timespec="seconds")}


@router.get("/cin/reminders")
def cin_reminders(line_id: Optional[int] = Query(None), fresh: bool = Query(False), user=Depends(get_current_user)):
    """2026-12-13 (operator): the CIN pop-up's reminders for this login — the ● / □ notes of its lines whose
    OK / NG qty of an earlier day is missing, or whose monitoring is over (Send to Quality); from 14-Dec also
    the notes of an operator from another line / zone (its one row, then Send to Quality).  Production
    logins only (operator / leader / in-charges / production); others get none."""
    if (user or {}).get("role") not in REMIND_ROLES:
        return {"items": [], "role": (user or {}).get("role")}
    from routers.lines import list_lines
    ids = {int(l["id"]) for l in (list_lines(plant_id=None, user=user) or []) if l.get("is_active") is not False}
    if line_id is not None:
        ids &= {int(line_id)}
    data = reminders_all(fresh)
    items = [it for L in sorted(ids) for it in data.get(L, [])]
    items.sort(key=lambda x: (0 if x["kind"] == "fill" else 1, x["date"], x["id"]))
    return {"items": items, "generated_at": _now().isoformat(timespec="seconds")}


@router.get("/cin")
def list_cin(line_id: Optional[int] = Query(None), status: str = Query("open", pattern="^(open|pending|all)$"),
             days: int = Query(45, ge=1, le=400), user=Depends(get_current_user)):
    # 2026-12-16 (operator: "sub assy ka rec zone ke shift incharge ki id pe show kyon kar rha hai rejected wala jabki
    # related zone login id par hi aana chahiye"): a login sees only the notes of its own lines (Assign Lines, as
    # every other MES list: routers/lines.list_lines); Quality (Part B) and admin see every line.
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        qb = can_b(cur, user)
        scope = None
        if not qb and not is_admin(user):
            from routers.lines import list_lines
            scope = sorted({int(x["id"]) for x in (list_lines(plant_id=None, user=user) or [])})
        cur.execute("""SELECT c.*, l.line_name, z.zone_name FROM mes_cb_cin c
                         JOIN mes_lines l ON l.id = c.line_id LEFT JOIN mes_zones z ON z.id = l.zone_id
                        WHERE c.mark_date >= %s AND (%s::int IS NULL OR c.line_id = %s)
                          AND (%s::int[] IS NULL OR c.line_id = ANY(%s::int[]))
                        ORDER BY c.mark_date DESC, c.id DESC LIMIT 500""",
                    (_now().date() - timedelta(days=days), line_id, line_id, scope, scope))
        items = [summary(dict(r)) for r in cur.fetchall()]
    if status == "pending":
        items = [x for x in items if x["status"] in ("A_PENDING", "QA_PENDING", "END_PENDING") and x["active"]]
    elif status == "open":
        items = [x for x in items if x["status"] not in ("CLOSED", "CANCELLED", "NOT_REQUIRED")]
    return {"items": items, "can_b": qb, "admin": is_admin(user), "start": str(CIN_START)}


@router.get("/cin/{cid}")
def get_cin(cid: int, user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        return _view(cur, cid, user)


def _clean_val(k: str, v) -> str:
    s = "" if v is None else str(v)
    if k in CP_KEYS:
        return "1" if s.strip() in ("1", "true", "True", "on", "✓", "YES") else ""
    if k in YESNO_KEYS:
        s = s.strip().upper()
        if s not in ("", "YES", "NO"):
            raise HTTPException(400, "Use YES or NO")
        return s
    if k in NUM_KEYS:
        s = s.strip()
        if s and (not s.isdigit() or int(s) > 999999):
            raise HTTPException(400, "Quantities must be whole numbers")
        return s
    if k in LONG_KEYS:                                   # 2026-11-19 (operator): always CAPITALS
        s = re.sub(r"[ \t]+", " ", s.replace("\r", "")).strip()
        return s.upper()[:600]
    return re.sub(r"\s+", " ", s).strip().upper()[:80]


class CinBody(BaseModel):
    changes: dict


@router.put("/cin/{cid}")
@refresh_after(lambda kw, out: _cin_place(kw["cid"]))
def put_cin(cid: int, body: CinBody, user=Depends(get_current_user)):
    ch = body.changes or {}
    if not ch or len(ch) > 150:
        raise HTTPException(400, "nothing to save")
    clean = {}
    for k, v in ch.items():
        if k not in FORM_KEY_SET:
            raise HTTPException(400, f"unknown field {k}")
        clean[k] = _clean_val(k, v)
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Change Information Note not found")
        r = dict(r)
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (r["line_id"],))
        lname = (cur.fetchone() or {}).get("line_name")
        if "details" in clean:                          # always "AT <line> - …"
            clean["details"] = with_prefix(clean["details"], lname).upper()
        f0 = dict(r.get("fields") or {})
        changed = {k: v for k, v in clean.items() if str(f0.get(k) or "") != v}
        ld = leader_of(cur, r["line_id"], r["mark_date"], _shift_of({**r, "fields": {**f0, **clean}}))
        if ld and str(changed.get("originator", ld["name"])).upper() == ld["name"].upper():
            changed.pop("originator", None)             # the leader's name sent back unchanged
        if changed or (ld and f0.get("originator") != ld["name"]):
            locks = _locks(cur, r, user, ld)
            bad = [k for k in changed if k in locks]
            if bad:
                raise HTTPException(409, locks[bad[0]])
            f = dict(f0)
            for k, v in changed.items():
                if v == "":
                    f.pop(k, None)
                else:
                    f[k] = v
            if ld:
                f["originator"] = ld["name"]
            if any(_txt(f0, k) for k in CP_KEYS) and not any(_txt(f, k) for k in CP_KEYS):
                raise HTTPException(409, "At least one changing point must stay ticked.")
            if any(_QROW.match(k) for k in changed):     # 2026-11-26: sums / end batch follow the rows
                r2 = {**r, "fields": f}
                calc = end_calc(r2, mes_rows(cur, r2))
                for k in CALC_KEYS:
                    if calc[k]:
                        f[k] = calc[k]
                    else:
                        f.pop(k, None)
            # 2026-11-26: Part B is approved only by Quality's "Approve" (stage=b), not by saving
            sets = {"fields": Json(f), "updated_at": now, "updated_by": who}
            cols = list(sets)
            cur.execute(f"UPDATE mes_cb_cin SET {', '.join(c + '=%s' for c in cols)} WHERE id=%s",
                        tuple(sets[c] for c in cols) + (cid,))
            _log(cur, cid, who, "edit", {k: f0.get(k, "") for k in changed}, changed or {"originator": f.get("originator")})
            conn.commit()
        return {**_view(cur, cid, user), "saved": sorted(changed), "saved_at": now.isoformat(timespec="seconds")}


def _alert_submitted(cid: int) -> None:
    """Quality's alert right at "Submit to Quality" (the sweep would send it within a
    minute anyway; q_filled_at keeps it to one).  Only with the Quality-alert switch on."""
    from routers.control_board_4m import _settings
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _settings(cur).get("cin_quality_alert", True):
            return
        cur.execute("""SELECT c.*, l.line_name FROM mes_cb_cin c JOIN mes_lines l ON l.id = c.line_id
                        WHERE c.id = %s AND c.q_filled_at IS NULL AND c.part_a_at IS NOT NULL FOR UPDATE""", (cid,))
        r = cur.fetchone()
        if not r:
            return
        r = dict(r)
        s = summary(r)
        qids = quality_users(cur)
        body = (f"{r['line_name']} · {s['label']}: {s['no']}" + (f" ({s['who']})" if s["who"] else "")
                + f" submitted to Quality by {r.get('part_a_by') or 'production'}. Approval (Part B) needed.")
        for uid in qids:
            try:
                _send_user(uid, f"CIN for approval · {r['line_name']}", body, f"/change-info-note?id={cid}", f"cin-qa:{cid}")
            except Exception as e:
                print(f"[CIN] quality alert failed: {str(e)[:120]}", flush=True)
        cur.execute("UPDATE mes_cb_cin SET q_filled_at = %s WHERE id = %s", (_now(), cid))
        _log(cur, cid, "MES", "quality alert (submitted)", None, {"to": qids})
        conn.commit()


class SubmitBody(BaseModel):
    values: dict = {}


@router.post("/cin/{cid}/submit")
@refresh_after(lambda kw, out: _cin_place(kw["cid"]))
def submit_cin(cid: int, stage: str = Query("a", pattern="^(a|end|b|close)$"), body: Optional[SubmitBody] = None,
               user=Depends(get_current_user)):
    """2026-11-19 (operator): "Submit to Quality" — Part A goes to Quality for
    approval, only with every compulsory box filled; Part A is then frozen and the
    originator sign (the Shift Allocation line leader's signature) appears.
    2026-11-24 (operator): stage=end — "Send to Quality" with the closing part:
    the 7 / 3 monitoring days' OK / NG qty, end batch code, qty produced, NG qty
    and the retroactive check status; they then lock and Quality closes the note
    with the termination date."""
    if stage == "end":
        return _submit_end(cid, user)
    if stage in ("b", "close"):
        return _quality_step(cid, user, stage, (body.values if body else None) or {})
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Change Information Note not found")
        r = dict(r)
        if r.get("part_a_at"):
            raise HTTPException(409, "Already sent to Quality")
        if r.get("source") == "AUTO" and not r.get("active"):
            raise HTTPException(409, "Not required any more: the operator's mark was changed")
        f = dict(r.get("fields") or {})
        ld = leader_of(cur, r["line_id"], r["mark_date"], _shift_of(r))
        if ld:
            f["originator"] = ld["name"]
        miss = missing_a(f)
        if miss:
            raise HTTPException(400, "Fill first: " + ", ".join(miss))
        cur.execute("""UPDATE mes_cb_cin SET fields = %s, part_a_at = %s, part_a_by = %s, updated_at = %s,
                              updated_by = %s WHERE id = %s""", (Json(f), now, who, now, who, cid))
        _log(cur, cid, who, "submitted to Quality", None, {"part_a_by": who})
        conn.commit()
        out = _view(cur, cid, user)
    try:
        _alert_submitted(cid)
    except Exception as e:
        print(f"[CIN] submit alert failed: {str(e)[:120]}", flush=True)
    return {**out, "submitted_at": now.isoformat(timespec="seconds")}


class CinRejectBody(BaseModel):
    reason: str = ""


@router.post("/cin/{cid}/reject")
@refresh_after(lambda kw, out: _cin_place(kw["cid"]))
def reject_cin(cid: int, body: CinRejectBody, user=Depends(get_current_user)):
    """2026-11-28 (operator): Quality rejects with a reason — the note goes back to the production
    login that sent it (Part A, or the closing part, opens again) until it is sent again."""
    why = " ".join(str(body.reason or "").split())[:300]
    if len(why) < 3:
        raise HTTPException(400, "Write why it is rejected")
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        if not can_b(cur, user):
            raise HTTPException(403, "Only Quality can reject")
        if not _reject_cols(cur):
            raise HTTPException(503, "Not ready yet: try again in a minute")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Change Information Note not found")
        r = dict(r)
        if r.get("source") == "AUTO" and not r.get("active"):
            raise HTTPException(409, "Not required any more: the operator's mark was changed")
        st = status_of(r)
        if st == "QA_PENDING" and r.get("part_a_at"):
            stage, sender, col = "a", r.get("part_a_by"), "part_a_at"
        elif st == "END_PENDING":
            stage, sender, col = "end", r.get("end_by"), "end_at"
        else:
            raise HTTPException(409, "Only a note waiting for Quality's approval can be rejected")
        cur.execute(f"""UPDATE mes_cb_cin SET {col} = NULL, reject_reason = %s, reject_by = %s, reject_at = %s,
                               reject_stage = %s, updated_at = %s, updated_by = %s WHERE id = %s""",
                    (why, who, now, stage, now, who, cid))
        _log(cur, cid, who, "rejected by Quality" + (" (closing part)" if stage == "end" else " (Part A)"),
             {col: str(r.get(col))}, {"reason": why})
        to = set()
        if sender:
            cur.execute("SELECT id FROM mes_admin WHERE lower(username) = lower(%s)", (str(sender),))
            to.update(int(x["id"]) for x in cur.fetchall())
        try:
            ld = leader_of(cur, r["line_id"], r["mark_date"], _shift_of(r))
            if ld and ld.get("id"):
                to.add(int(ld["id"]))
        except Exception:
            pass
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (r["line_id"],))
        lname = str((cur.fetchone() or {}).get("line_name") or "")
        conn.commit()
        out = _view(cur, cid, user)
    print(f"[CIN] {_no(cid)} rejected by Quality ({who}, stage {stage}) -> {sorted(to) or 'nobody'}", flush=True)
    if to:
        def go():
            try:
                from routers.push import send_to_user
                for u in sorted(to):
                    send_to_user(u, "Change Information Note rejected",
                                 f"{_no(cid)} · {lname} rejected by {who}: {why}"[:200],
                                 url=f"/change-info-note?id={cid}", tag="cin-reject")
            except Exception as e:
                print(f"[CIN] reject notify failed: {str(e)[:120]}", flush=True)
        threading.Thread(target=go, name="cin-reject-notify", daemon=True).start()
    return out


def _submit_end(cid: int, user) -> dict:
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        if not _cols_ok:
            raise HTTPException(503, "Not ready yet: try again in a minute")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Change Information Note not found")
        r = dict(r)
        if r.get("end_at"):
            raise HTTPException(409, "Already sent to Quality for closing")
        if not r.get("part_a_at"):
            raise HTTPException(409, "Submit Part A to Quality first")
        if r.get("source") == "AUTO" and not r.get("active"):
            raise HTTPException(409, "Not required any more: the operator's mark was changed")
        if status_of(r) == "CLOSED":
            raise HTTPException(409, "Closed: the termination date is filled")
        if status_of(r) != "OPEN":
            raise HTTPException(409, "Quality has not approved Part B yet")
        rows = mes_rows(cur, r)
        miss = missing_end(cur, r, rows)
        if miss:
            raise HTTPException(400, "Fill first: " + ", ".join(miss))
        # 2026-11-26: the worked-out closing part (and the retroactive check's default) is stored now
        f0 = dict(r.get("fields") or {})
        f = dict(f0)
        calc = end_calc(r, rows)
        for k in CALC_KEYS:
            f[k] = calc[k]
        if not _txt(f, "retro"):
            f["retro"] = calc["retro"]
        put = {k: f[k] for k in (*CALC_KEYS, "retro") if f.get(k) != f0.get(k)}
        cur.execute("""UPDATE mes_cb_cin SET fields = %s, end_at = %s, end_by = %s, updated_at = %s, updated_by = %s
                        WHERE id = %s""", (Json(f), now, who, now, who, cid))
        _log(cur, cid, who, "sent to Quality for closing", {k: f0.get(k, "") for k in put}, {"end_by": who, **put})
        conn.commit()
        out = _view(cur, cid, user)
    print(f"[CIN] {_no(cid)} sent to Quality for closing by {who}", flush=True)
    try:
        _alert_end(cid)
    except Exception as e:
        print(f"[CIN] closing alert failed: {str(e)[:120]}", flush=True)
    return {**out, "submitted_at": now.isoformat(timespec="seconds")}


def _quality_step(cid: int, user, stage: str, values: dict) -> dict:
    """2026-11-26 (operator): Quality's two buttons.  stage "b" = "Approve": Part B
    (change acceptance, customer intimation, QA remarks — as shown, defaults
    included) is saved only now, with the QA sign, and the note goes back to
    production for the date-wise OK / NG qty.  stage "close" = "Approve & Close":
    the comments are saved, the termination date = the end batch code, and the
    closing QA sign is who pressed it."""
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        if not can_b(cur, user):
            raise HTTPException(403, "Only Quality can approve")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Change Information Note not found")
        r = dict(r)
        if r.get("source") == "AUTO" and not r.get("active"):
            raise HTTPException(409, "Not required any more: the operator's mark was changed")
        st = status_of(r)
        f0 = dict(r.get("fields") or {})
        f = dict(f0)
        if stage == "b":
            if st != "QA_PENDING" or not r.get("part_a_at"):
                raise HTTPException(409, "Already approved" if r.get("part_b_at") else "Part A is not sent to Quality yet")
            for k in KEYS_B:
                v = values.get(k) if k in values else (f0.get(k) or B_DEFAULTS[k])
                v = _clean_val(k, v)
                if v:
                    f[k] = v
                else:
                    f.pop(k, None)
            miss = missing_b(f)
            if miss:
                raise HTTPException(400, "Fill first: " + ", ".join(miss))
            put = {k: f.get(k, "") for k in KEYS_B}
            cur.execute("""UPDATE mes_cb_cin SET fields = %s, part_b_at = %s, part_b_by = %s, updated_at = %s,
                                  updated_by = %s WHERE id = %s""", (Json(f), now, who, now, who, cid))
            _log(cur, cid, who, "approved by Quality (Part B)", {k: f0.get(k, "") for k in KEYS_B}, put)
            what = "approved (Part B)"
        else:
            if st != "END_PENDING":
                raise HTTPException(409, "Closed already" if st == "CLOSED" else "Not sent to Quality for closing yet")
            com = _clean_val("comments", values.get("comments"))
            if not com:
                raise HTTPException(400, "Write the comments first")
            term = _txt(f0, "end_batch") or end_calc(r, mes_rows(cur, r))["end_batch"]
            if not term:
                raise HTTPException(400, "The end batch code is not known yet")
            f["comments"], f["termination_date"] = com, term
            put = {"comments": com, "termination_date": term}
            cur.execute("UPDATE mes_cb_cin SET fields = %s, updated_at = %s, updated_by = %s WHERE id = %s",
                        (Json(f), now, who, cid))
            _log(cur, cid, who, "approved & closed by Quality", {k: f0.get(k, "") for k in put}, put)
            what = "approved & closed"
        conn.commit()
        out = _view(cur, cid, user)
    print(f"[CIN] {_no(cid)} {what} by {who}", flush=True)
    return {**out, "submitted_at": now.isoformat(timespec="seconds")}


def _alert_end(cid: int) -> None:
    """Quality's alert when the closing part is sent (only with the Quality-alert switch on)."""
    from routers.control_board_4m import _settings
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _settings(cur).get("cin_quality_alert", True):
            return
        cur.execute("""SELECT c.*, l.line_name FROM mes_cb_cin c JOIN mes_lines l ON l.id = c.line_id
                        WHERE c.id = %s""", (cid,))
        r = cur.fetchone()
        if not r:
            return
        r = dict(r)
        s = summary(r)
        qids = quality_users(cur)
        body = (f"{r['line_name']} · {s['label']}: {s['no']}" + (f" ({s['who']})" if s["who"] else "")
                + f" sent for closing by {r.get('end_by') or 'production'}. Write the comments, then Approve & Close.")
        for uid in qids:
            try:
                _send_user(uid, f"CIN for closing · {r['line_name']}", body, f"/change-info-note?id={cid}", f"cin-end:{cid}")
            except Exception as e:
                print(f"[CIN] closing alert failed: {str(e)[:120]}", flush=True)
        _log(cur, cid, "MES", "quality alert (closing)", None, {"to": qids})
        conn.commit()


class NewCinBody(BaseModel):
    line_id: int
    date: Optional[str] = None
    shift: Optional[str] = None


@router.post("/cin")
@refresh_after(lambda kw, out: _cin_place((out or {}).get("id")) if isinstance(out, dict) and (out or {}).get("id") else [])
def new_cin(body: NewCinBody, user=Depends(get_current_user)):
    """A note raised by hand (any change: man, machine, material, method, tool,
    others) — saved and shown to Quality like the others, but no 4M link."""
    sh = (body.shift or "").upper() or None
    if sh is not None and sh not in SHIFTS:
        raise HTTPException(400, "shift must be A or B")
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        cur.execute("SELECT id FROM mes_lines WHERE id = %s", (body.line_id,))
        if not cur.fetchone():
            raise HTTPException(404, "Line not found")
        try:
            d = date.fromisoformat(body.date) if body.date else _prod_today(cur, body.line_id)
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")
        if d > _prod_today(cur, body.line_id):
            raise HTTPException(409, "Future dates cannot be filled.")
        if not sh:                                      # the shift running now on that line
            from routers.control_board_4m import _current_shift
            cs = _current_shift(cur, body.line_id)
            if cs and cs[0] == d:
                sh = cs[1]
        f = {"issue_date": d.strftime("%d-%m-%Y"), "start_batch": d.strftime("%d-%m-%Y")}
        pn = part_default(cur, body.line_id)            # 2026-12-14 (operator): part name by zone
        if pn:
            f["part_name"] = pn
        if sh:
            f["shift"] = sh
        ld = leader_of(cur, body.line_id, d, sh)
        if ld:
            f["originator"] = ld["name"]
        cur.execute("""INSERT INTO mes_cb_cin (line_id, mark_date, shift_name, source, active, fields,
                                               created_at, created_by, updated_at, updated_by)
                       VALUES (%s,%s,%s,'MANUAL',TRUE,%s,%s,%s,%s,%s) RETURNING id""",
                    (body.line_id, d, sh, Json(f), now, who, now, who))
        cid = cur.fetchone()["id"]
        _log(cur, cid, who, "raised by hand", None, f)
        conn.commit()
        return _view(cur, cid, user)


# ── 2026-12-18: the admin deletes a sign ─────────────────────────────────
# Operator: "Admin ko sign delete karne ka right dede".  The admin login only; HTTP DELETE = the delete password is
# asked (delete_guard).  Only the LAST sign of the note comes off, and the note goes back one step:
#   closing QA SIGN (termination date)  CLOSED      -> END_PENDING (Quality approves & closes again; comments kept)
#   QA SIGN (Part B approved)           OPEN / ...  -> QA_PENDING  (Quality approves Part B again)
#   ORIGINATOR SIGN (Part A submitted)  QA_PENDING  -> A_PENDING   (production submits it again; Quality alerted again)
# The note as it was is kept in mes_deleted_items; the change is in mes_cb_cin_log.
CIN_SIGN_LABELS = {"originator": "ORIGINATOR SIGN", "qa": "QA SIGN", "qa_end": "closing QA SIGN"}


def _last_cin_sign(r: dict) -> Optional[str]:
    if r.get("source") == "AUTO" and not r.get("active"):
        return None
    if _txt(r.get("fields") or {}, "termination_date"):
        return "qa_end"
    if r.get("part_b_at"):
        return "qa"
    if r.get("part_a_at"):
        return "originator"
    return None


@router.delete("/cin/{cid}/sign")
@refresh_after(lambda kw, out: _cin_place(kw["cid"]))
def delete_cin_sign(cid: int, which: str = Query(..., pattern="^(originator|qa|qa_end)$"), user=Depends(get_current_user)):
    if not is_admin(user):
        raise HTTPException(403, "Only the admin can delete a sign")
    from routers import delete_guard as dg
    now = _now()
    who = str((user or {}).get("username") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Change Information Note not found")
        r = dict(r)
        last = _last_cin_sign(r)
        if last != which:
            raise HTTPException(409, f"Only the last sign can be deleted: {CIN_SIGN_LABELS[last]}" if last
                                else "There is no sign on this note")
        dg.trash(cur, "cin-sign", {"id": cid, "which": which}, r, who, False)
        if which == "qa_end":
            f = dict(r.get("fields") or {})
            old = {"termination_date": f.pop("termination_date", "")}
            cur.execute("UPDATE mes_cb_cin SET fields = %s, updated_at = %s, updated_by = %s WHERE id = %s",
                        (Json(f), now, who, cid))
        elif which == "qa":
            old = {"part_b_at": str(r.get("part_b_at")), "part_b_by": r.get("part_b_by")}
            cur.execute("""UPDATE mes_cb_cin SET part_b_at = NULL, part_b_by = NULL, updated_at = %s, updated_by = %s
                            WHERE id = %s""", (now, who, cid))
        else:
            old = {"part_a_at": str(r.get("part_a_at")), "part_a_by": r.get("part_a_by")}
            cur.execute("""UPDATE mes_cb_cin SET part_a_at = NULL, part_a_by = NULL, q_filled_at = NULL, updated_at = %s,
                                  updated_by = %s WHERE id = %s""", (now, who, cid))
        _log(cur, cid, who, f"{CIN_SIGN_LABELS[which]} deleted by the admin", old, None)
        conn.commit()
        out = _view(cur, cid, user)
    print(f"[CIN] {_no(cid)} {CIN_SIGN_LABELS[which]} DELETED by {who}", flush=True)
    return out

"""
routers/cb_approval.py — the WEEKLY manager sign of the Control Board sheets,
through Awaiting Approval.  2026-11-26.

Operator (26-Nov): "Control board ki jitni bhi sheets hai jinme weekly sign
required hai unko section incharge ki id pe send kar de Awaiting Approval wale
page me".  Chosen the same day: sent AUTOMATICALLY when the week ends; only a
line's sheet that has entries in that week; the November weeks already over
are sent as well.

The sheets with a weekly manager sign, and their own week boxes:
  track-record  Track Record Sheet           Manager Sign 1/Week (A + B)     1-7, 8-14, 15-21, 22-28, 29-end
  operator      Operator Visualization Sheet Manager sign weekly (sheet 1+2) 1-6, 7-12, 13-18, 19-24, 25-end
  4m            4M Change Control Sheet      Manager weekly check & sign     1-7 ... 29-end
  defect-std    Defect Recording Sheet       1/WEEK (signature by manager)   1-7 ... 29-end
  defect-rec    Defect Recording - Recliner  1/WEEK (signature by manager)   1-7 ... 29-end
  5s-daily      5S Daily Check Sheet         Verified by production manager  1-7 ... 29-end
  swct-monitor  SWCT Monitoring Check Sheet  Verified by production manager  1-7 ... 29-end

One row per sheet / line / month / week (mes_cb_week_approval):
  NONE      the week ended with no entries on that line's sheet: nothing to sign, not sent
  SENT      on Awaiting Approval of the line's SECTION in-charges (Admin → Users →
            Assign Lines), with ONE app notification per in-charge per batch
  APPROVED  a section in-charge approved: their sign (their name until a
            signature is uploaded) shows in that week's box on the sheet
A week is decided the day after its last day at 08:40 (the production day ends
at 08:30).  "Entries" in a week:
  track-record  the line ran (OK parts / Shift Allocation leader / a closed shift), or typed cells
  operator      operator-sheet marks of those days (not the weekly sign boxes)
  4m            4M circles, detail rows or breakdown slips of those days
  defect-*      Red Bin rejections of those days (line by the saved copy's portal
                line), or typed cells; Recliner lines use the Recliner format
  5s / swct     cells typed in those production days (entries are today-only)

2026-11-28 (operator): every sheet with an Approve gets a Reject with a reason; the sheet goes back
to where it came from, is corrected and sent again.  Chosen: a weekly sheet goes back to the LINE
LEADERS who worked the line that week (Shift Allocation; else the leader logins of the line); only
that week's day boxes open again (control_board_cells / control_board_4m ask reopened()) until it
is sent again; Awaiting Approval → "Rejected · to correct".
  SENT → REJECTED   a section in-charge taps ✕ Reject with a reason (app notification to the leaders)
  REJECTED → SENT   a leader / production login of the line (or admin) taps "Send again for approval"

GET  /api/cb-approval/signs?doc&line_id&month   the weeks of one sheet (the sheet shows the signs)
GET  /api/cb-approval/pending?days=7             Awaiting Approval (the login's lines)
POST /api/cb-approval/approve {doc, line_id, month, week}
POST /api/cb-approval/reject  {doc, line_id, month, week, reason}
POST /api/cb-approval/resend  {doc, line_id, month, week}
GET  /api/cb-approval/rejected                   Awaiting Approval → Rejected

2026-12-02 (operator): "weekly sign inputs, Name /Sign of Manager column aur Deptt Head me OJT sheet jaise
sign ka input laga de — direct sign kar sake; agar user direct sheet par sign kar deta hai toh weekly
approval ke liye nahi jayegi, nahi hue hai toh chali jayegi".  Chosen: any login may sign, only the
drawing shows (no name); a week already sent leaves Awaiting Approval when it is signed on the sheet;
on the 4M sheet the 'Deptt Head - Production' Sign box becomes one box holding only a sign.
  mes_cb_direct_sign (doc, line_id, month, slot): slot w1..w5 = that week's box, 4m 'dept' = the Deptt
  Head box (covers every week of the month), 4m 'm:<date>|<shift>|<param>[|<slip>]' = a 4M row's
  Name /Sign of Manager cell (no effect on approval).
  SIGNED   a week signed on the sheet (directly, or the 4M Deptt Head box): never sent / taken off
           Awaiting Approval; Approve / Reject refuse it.
PUT  /api/cb-approval/direct {doc, line_id, month, slot, image}   any login with the line
"""
from __future__ import annotations

import json
import re
import threading
import time as _time
from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code

router = APIRouter(prefix="/api/cb-approval", tags=["cb-approval"])

STD_WEEKS = ((1, 7), (8, 14), (15, 21), (22, 28), (29, 31))
OPS_WEEKS = ((1, 6), (7, 12), (13, 18), (19, 24), (25, 31))      # control_board_4m.OPS_WEEKS
DOCS = {
    "track-record": {"label": "Track Record Sheet", "weeks": STD_WEEKS},
    # 2026-12-23 (operator; chose own weekly signs): the INR sheet of a two-model line (routers/track_record.SPLIT_LINES)
    "track-record-inr": {"label": "Track Record Sheet (INR)", "weeks": STD_WEEKS},
    "operator":     {"label": "Operator Visualization Sheet", "weeks": OPS_WEEKS},
    "4m":           {"label": "4M Change Control Sheet", "weeks": STD_WEEKS},
    "defect-std":   {"label": "Defect Recording Sheet", "weeks": STD_WEEKS},
    "defect-rec":   {"label": "Defect Recording Sheet - Recliner", "weeks": STD_WEEKS},
    "5s-daily":     {"label": "5S Daily Check Sheet", "weeks": STD_WEEKS},
    "swct-monitor": {"label": "SWCT Monitoring Check Sheet", "weeks": STD_WEEKS},
}
CELL_DOCS = ("track-record", "track-record-inr", "defect-std", "defect-rec", "5s-daily", "swct-monitor")
INR_DOC = "track-record-inr"
START = date(2026, 11, 1)            # operator: the November weeks already over go too
DAY_END = time(8, 30)                # production day 08:30 -> 08:30
SEND_AT = time(8, 40)
ROLES = ("section_incharge",)        # operator: "section incharge ki id pe"
# 2026-12-11 (operator): "section incharge ki id pe approval ke liye only 4M sheet, Operator Visualization aur Track
# Record sheet; shift incharge approval me 1 week se jyada pending ho to section incharge ke forward ho jaye".
# Asked which go to the shift in-charge: Hourly Sheet, Defect Recording sign, Retro check (5S / SWCT not picked).
SECTION_DOCS = ("track-record", "track-record-inr", "operator", "4m")       # the section in-charges, as before
SHIFT_DOCS = ("defect-std", "defect-rec")               # the shift in-charges; + section after FORWARD_DAYS
OFF_DOCS = ("5s-daily", "swct-monitor")                 # no longer sent for approval (rows kept as they are)
APPROVER_ROLES = ("shift_incharge", "section_incharge")
# 28-Nov: correct + send a rejected week again — logins linked to the line: the zone panel logins
# (role operator, where the sheets are filled), a leader whose login has the line, production
FIX_ROLES = ("operator", "leader", "production", "production_incharge")
REASON_MIN, REASON_MAX = 3, 300
# 2026-12-02: direct signs on the sheet (see the module docstring)
SLOT_RE = re.compile(r"^(?:w[1-5]B?|dept|m:\d{4}-\d{2}-\d{2}\|[AB]\|[A-Z_]{2,20}(?:\|[MTC]\d{1,9})?)$")
# 2026-12-08 (operator: "jis signature box me sign karu only usi me sign hona chahiye"): sheets with an A-shift
# AND a B-shift box per week keep one sign per box — "w<n>" = the A box (the slot the signs had before),
# "w<n>B" = the B box.  The week's approval stays one per week; either box signed = signed on the sheet.
TWO_BOX = {"track-record", "track-record-inr", "defect-std", "defect-rec"}
SIGN_MAX = 150_000                   # data URL characters (SignPad: <= 480 x 160 PNG), as the OJT sign
# 2026-12-12 (operator: "prepared, checked and approved me signature box … sign me signature box … sheet every 3 month me
# revise hoti hai") — Skill Matrix signs (sheet period = financial year).  Not a weekly-approval sheet: never sent anywhere.
#   slot "sign" + month YYYY-MM          = the SIGN. box under that month (APR..MAR)
#   slot "prep" / "chk" / "appr" + month = PREPARED / CHECKED / APPROVED BY of the 3-month revision starting that month
#                                          (04, 07, 10, 01): empty again at every revision, the old ones stay in its copy
#   slot "year" + the year's April        = 2026-12-14 (operator: "ek column blank hai usme bhi sign ka option de de"): the
#                                          box left of APR in the SIGN. row, one sign for the whole financial year
# 2026-12-14 (operator: "historical data se delete hone ke baad approval aur pending task se bhi hat jana chahiye"): a
# Historical copy (cb_history sheet) deleted -> the weeks of its docs not finished (SENT / REJECTED) are closed: DELETED
DELETED = "DELETED"
DELETED_MSG = "Its saved copy was deleted on Historical Data: this week is out of the approval"
COPY_DOCS = {"4m": ("4m",), "ops": ("operator",), "track": ("track-record", "track-record-inr"),
             "defect": ("defect-std", "defect-rec")}
SM_DOC = "skill-matrix"
# 2026-12-23: Sheet 2 (the other crew) of a two-crew line — control_board_cells.SM_TWO_ZONES
SM_DOC2 = "skill-matrix-2"
SM_DOCS = (SM_DOC, SM_DOC2)
SM_SLOTS = ("sign", "prep", "chk", "appr", "year")
SM_Q_MONTHS = (1, 4, 7, 10)
SEE_ALL = ("admin", "plant_head")    # every line, view only
LOOP_S = 600
MONTH_RE = r"^\d{4}-(0[1-9]|1[0-2])$"
_ready = False
_lock = threading.Lock()
_run_lock = threading.Lock()


def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        cur.execute("SELECT to_regclass('mes_cb_week_approval') IS NOT NULL AS a, "
                    "to_regclass('mes_cb_week_approval_log') IS NOT NULL AS b")
        r = cur.fetchone() or {}
        if not (r.get("a") and r.get("b")):
            with get_conn() as c2:                      # own transaction
                k = c2.cursor()
                k.execute("SET LOCAL lock_timeout = '3s'")
                k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_week_approval (
                        doc          TEXT NOT NULL,
                        line_id      INTEGER NOT NULL,
                        month        CHAR(7) NOT NULL,
                        week         SMALLINT NOT NULL,
                        from_date    DATE NOT NULL,
                        to_date      DATE NOT NULL,
                        status       TEXT NOT NULL,
                        sent_at      TIMESTAMPTZ,
                        notified_at  TIMESTAMPTZ,
                        approved_id  INTEGER,
                        approved_at  TIMESTAMPTZ,
                        updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                        PRIMARY KEY (doc, line_id, month, week))""")
                k.execute("CREATE INDEX IF NOT EXISTS ix_cb_week_appr_status ON mes_cb_week_approval (status, line_id)")
                k.execute("""ALTER TABLE mes_cb_week_approval ADD COLUMN IF NOT EXISTS reject_reason TEXT,
                                 ADD COLUMN IF NOT EXISTS rejected_id INTEGER, ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMPTZ""")
                k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_week_approval_log (
                        id       SERIAL PRIMARY KEY,
                        doc      TEXT NOT NULL,
                        line_id  INTEGER NOT NULL,
                        month    CHAR(7) NOT NULL,
                        week     SMALLINT NOT NULL,
                        action   TEXT NOT NULL,
                        detail   JSONB,
                        by_user  TEXT,
                        at       TIMESTAMPTZ NOT NULL DEFAULT now())""")
                c2.commit()
        # 2026-11-28: reject with a reason (cold table; ALTER only when a column is missing)
        cur.execute("""SELECT count(*) AS n FROM information_schema.columns WHERE table_name = 'mes_cb_week_approval'
                          AND column_name IN ('reject_reason', 'rejected_id', 'rejected_at')""")
        if int((cur.fetchone() or {}).get("n") or 0) < 3:
            with get_conn() as c2:
                k = c2.cursor()
                k.execute("SET LOCAL lock_timeout = '3s'")
                k.execute("""ALTER TABLE mes_cb_week_approval ADD COLUMN IF NOT EXISTS reject_reason TEXT,
                                 ADD COLUMN IF NOT EXISTS rejected_id INTEGER, ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMPTZ""")
                c2.commit()
        # 2026-12-02: direct signs on the sheet (own table, created once)
        cur.execute("SELECT to_regclass('mes_cb_direct_sign') IS NOT NULL AS c")
        if not (cur.fetchone() or {}).get("c"):
            with get_conn() as c2:
                k = c2.cursor()
                k.execute("SET LOCAL lock_timeout = '3s'")
                k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_direct_sign (
                        doc        TEXT NOT NULL,
                        line_id    INTEGER NOT NULL,
                        month      CHAR(7) NOT NULL,
                        slot       TEXT NOT NULL,
                        image      TEXT NOT NULL,
                        signed_id  INTEGER,
                        signed_by  TEXT,
                        signed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                        PRIMARY KEY (doc, line_id, month, slot))""")
                c2.commit()
        _ready = True


# ── 2026-11-28: a rejected week opens again for correction ──────────────
def reopen_ranges(cur, doc: str, line_id, month: str) -> list:
    """[(from, to)] of this sheet's REJECTED weeks in a month: their day boxes may be filled
    again (non-admin) until the week is sent again.  Never fails the caller."""
    if not doc or doc not in DOCS or not line_id or not month:
        return []
    cur.execute("SAVEPOINT cbw_reopen")
    try:
        cur.execute("SELECT to_regclass('mes_cb_week_approval') IS NOT NULL AS t")
        if not (cur.fetchone() or {}).get("t"):
            cur.execute("RELEASE SAVEPOINT cbw_reopen")
            return []
        cur.execute("""SELECT from_date, to_date FROM mes_cb_week_approval
                        WHERE doc = %s AND line_id = %s AND month = %s AND status = 'REJECTED'
                        ORDER BY week""", (doc, int(line_id), str(month)[:7]))
        out = [(r["from_date"], r["to_date"]) for r in cur.fetchall()]
        cur.execute("RELEASE SAVEPOINT cbw_reopen")
        return out
    except Exception as e:                       # noqa: BLE001
        cur.execute("ROLLBACK TO SAVEPOINT cbw_reopen")
        print(f"[CB-WEEK] reopen lookup failed: {str(e)[:120]}", flush=True)
        return []


def reopened(cur, doc: str, line_id, d) -> bool:
    """Is day d (date or 'YYYY-MM-DD') inside a REJECTED week of this sheet / line?"""
    try:
        d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
    except ValueError:
        return False
    return any(a <= d <= b for a, b in reopen_ranges(cur, doc, line_id, f"{d.year:04d}-{d.month:02d}"))


# ── weeks ────────────────────────────────────────────────────────────────
def _month_days(y: int, m: int) -> int:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return (nxt - timedelta(days=1)).day


def weeks_of(doc: str, month: str) -> list:
    """[(week no, first day, last day)] of a sheet's month (the last box runs to the month end)."""
    y, m = int(month[:4]), int(month[5:7])
    dim = _month_days(y, m)
    out = []
    for n, (a, b) in enumerate(DOCS[doc]["weeks"], start=1):
        if a > dim:
            continue
        out.append((n, date(y, m, a), date(y, m, dim if n == len(DOCS[doc]["weeks"]) else min(b, dim))))
    return out


def _due(to_date: date, now: datetime) -> bool:
    return now >= datetime.combine(to_date + timedelta(days=1), SEND_AT)


def _months(now: datetime) -> list:
    out, d = [], START.replace(day=1)
    while d <= now.date():
        out.append(f"{d.year:04d}-{d.month:02d}")
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


# ── which lines had entries in a week ───────────────────────────────────
def _with_entries(cur, doc: str, month: str, a: date, b: date) -> set:
    t0 = datetime.combine(a, DAY_END)
    t1 = datetime.combine(b + timedelta(days=1), DAY_END)
    found: set = set()

    def q(sql: str, args: tuple) -> None:
        cur.execute("SAVEPOINT cbw")
        try:
            cur.execute(sql, args)
            found.update(int(r["line_id"]) for r in cur.fetchall() if r.get("line_id") is not None)
            cur.execute("RELEASE SAVEPOINT cbw")
        except Exception as e:                           # a source table missing: that source counts as empty
            cur.execute("ROLLBACK TO SAVEPOINT cbw")
            print(f"[CB-WEEK] {doc} {a}..{b}: source skipped ({str(e)[:100]})", flush=True)

    if doc in CELL_DOCS:
        q("""SELECT DISTINCT line_id FROM mes_cb_doc_cell
              WHERE doc = %s AND period = %s AND updated_at >= %s AND updated_at < %s
                AND COALESCE(value, '') <> ''""", (doc, month, t0, t1))
    if doc == "track-record":
        q("SELECT DISTINCT line_id FROM machine_wise_ok_count WHERE record_date BETWEEN %s AND %s", (a, b))
        q("SELECT DISTINCT line_id FROM mes_leader_shift_alloc WHERE shift_date BETWEEN %s AND %s", (a, b))
        q("SELECT DISTINCT line_id FROM mes_shift_compile WHERE record_date BETWEEN %s AND %s", (a, b))
    elif doc == INR_DOC:
        # 2026-12-23: the INR sheet — the line made INR parts that week (PLC model log), or typed cells (above)
        try:
            cur.execute("SAVEPOINT cbw")
            from routers.track_record import inr_lines_between
            found.update(inr_lines_between(cur, a, b))
            cur.execute("RELEASE SAVEPOINT cbw")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT cbw")
            print(f"[CB-WEEK] {doc} {a}..{b}: INR parts skipped ({str(e)[:100]})", flush=True)
    elif doc == "operator":
        q("""SELECT DISTINCT line_id FROM mes_cb_ops_cell
              WHERE month = %s AND COALESCE(value, '') <> '' AND cell_key !~ '^mgr\\.'
                AND (set_date BETWEEN %s AND %s
                     OR (set_date IS NULL AND updated_at >= %s AND updated_at < %s))""", (month, a, b, t0, t1))
    elif doc == "4m":
        # 2026-12-07: circles turned green automatically at the shift end (control_board_4m.AUTO_GREEN_BY)
        # are not entries of their own — a week with nothing else is not sent for approval, as before.
        q("""SELECT DISTINCT line_id FROM mes_cb_4m_mark WHERE mark_date BETWEEN %s AND %s AND state <> 'blank'
               AND COALESCE(updated_by, '') <> 'AUTO: NO CHANGE'""", (a, b))
        q("SELECT DISTINCT line_id FROM mes_cb_4m_detail WHERE mark_date BETWEEN %s AND %s", (a, b))
        q("SELECT DISTINCT line_id FROM mes_cb_4m_slip WHERE mark_date BETWEEN %s AND %s", (a, b))
    elif doc in ("defect-std", "defect-rec"):
        # Red Bin rejection days, matched to MES lines by the portal line of the saved copy
        q("""SELECT DISTINCT h.line_id FROM mes_cb_history h
               JOIN mes_cb_rejection_day r
                 ON r.line_name = h.data->'rej'->>'rb_line' AND r.zone_name = h.data->'rej'->>'rb_zone'
              WHERE h.sheet = 'defect' AND h.month = %s AND r.rec_date BETWEEN %s AND %s""", (month, a, b))
    return found


def _lines(cur) -> dict:
    """{line_id: (line_name, zone_name)} of the active lines (feature zone, as the Control Board)."""
    cur.execute("""SELECT l.id, l.line_name, COALESCE(z.zone_name, 'OTHER') AS zone_name
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = COALESCE(l.feature_zone_id, l.zone_id)
                    WHERE l.is_active IS NOT FALSE""")
    return {int(r["id"]): (str(r["line_name"]), str(r["zone_name"])) for r in cur.fetchall()}


def _is_recliner(zone_name: str) -> bool:
    return "recliner" in str(zone_name or "").lower()


def run_due(now: Optional[datetime] = None) -> dict:
    """Decide every week that has ended: SENT (entries) or NONE.  A week is
    checked once per line; only weeks with undecided lines run any query."""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    try:
        now = now or datetime.now()
        sent = none = 0
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("SET LOCAL statement_timeout = '60s'")
            lines = _lines(cur)
            try:                                       # 2026-12-23: lines with an INR sheet (two-model lines)
                cur.execute("SAVEPOINT cbsplit")
                from routers.track_record import split_line_ids, SPLIT_FROM
                inr_ids = split_line_ids(cur)
                cur.execute("RELEASE SAVEPOINT cbsplit")
            except Exception as e:
                cur.execute("ROLLBACK TO SAVEPOINT cbsplit")
                inr_ids, SPLIT_FROM = set(), "9999-99"
                print(f"[CB-WEEK] two-model lines not read: {str(e)[:100]}", flush=True)
            cur.execute("SELECT doc, line_id, month, week FROM mes_cb_week_approval WHERE month >= %s",
                        (f"{START.year:04d}-{START.month:02d}",))
            done = {(r["doc"], int(r["line_id"]), r["month"], int(r["week"])) for r in cur.fetchall()}
            # 2026-12-02: a week signed on the sheet is not sent (SIGNED)
            cur.execute("SELECT doc, line_id, month, slot FROM mes_cb_direct_sign WHERE month >= %s AND slot !~ '^m:'",
                        (f"{START.year:04d}-{START.month:02d}",))
            direct: dict = {}
            for r in cur.fetchall():
                direct.setdefault((r["doc"], int(r["line_id"]), r["month"]), set()).add(r["slot"])
            for month in _months(now):
                for doc in DOCS:
                    if doc in OFF_DOCS:                    # 11-Dec: 5S / SWCT are not sent any more
                        continue
                    for n, a, b in weeks_of(doc, month):
                        if b < START or not _due(b, now):
                            continue
                        todo = [lid for lid in lines if (doc, lid, month, n) not in done
                                and (doc != INR_DOC or (lid in inr_ids and month >= SPLIT_FROM))]
                        if not todo:
                            continue
                        have = _with_entries(cur, doc, month, a, b)
                        for lid in todo:
                            ok = lid in have
                            if doc in ("defect-std", "defect-rec") and ok:
                                # Red Bin days count for the line's own format only (typed cells name their doc).
                                # 2026-12-22 (operator): one common Defect sheet for every line, the Recliner lines
                                # too - Red Bin days count for defect-std only; defect-rec only if typed on it.
                                ok = doc == "defect-std" or _typed(cur, doc, lid, month, a, b)
                            if _covers(direct.get((doc, lid, month)), doc, n):
                                cur.execute("""INSERT INTO mes_cb_week_approval
                                                 (doc, line_id, month, week, from_date, to_date, status)
                                               VALUES (%s, %s, %s, %s, %s, %s, 'SIGNED')
                                               ON CONFLICT (doc, line_id, month, week) DO NOTHING""",
                                            (doc, lid, month, n, a, b))
                                none += 1
                                continue
                            cur.execute("""INSERT INTO mes_cb_week_approval
                                             (doc, line_id, month, week, from_date, to_date, status, sent_at)
                                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                                           ON CONFLICT (doc, line_id, month, week) DO NOTHING""",
                                        (doc, lid, month, n, a, b, "SENT" if ok else "NONE", now if ok else None))
                            if ok:
                                sent += 1
                                _log(cur, doc, lid, month, n, "sent", {"from": a.isoformat(), "to": b.isoformat()}, "system")
                            else:
                                none += 1
            conn.commit()
        out = {"sent": sent, "none": none}
        if sent or none:
            print(f"[CB-WEEK] weeks decided: {out}", flush=True)
        notify_new()
        notify_forward(now)
        return out
    finally:
        _run_lock.release()


def _typed(cur, doc: str, line_id: int, month: str, a: date, b: date) -> bool:
    t0, t1 = datetime.combine(a, DAY_END), datetime.combine(b + timedelta(days=1), DAY_END)
    cur.execute("""SELECT 1 FROM mes_cb_doc_cell WHERE doc = %s AND line_id = %s AND period = %s
                     AND updated_at >= %s AND updated_at < %s AND COALESCE(value, '') <> '' LIMIT 1""",
                (doc, line_id, month, t0, t1))
    return cur.fetchone() is not None


# ── people ───────────────────────────────────────────────────────────────
def _covers(slots, doc: str, week: int) -> bool:
    """Is this week signed on the sheet: its own box, or the 4M Deptt Head box (whole month)?"""
    return bool(slots) and (f"w{week}" in slots or f"w{week}B" in slots or (doc == "4m" and "dept" in slots))


def _direct_of(cur, doc: str, line_id: int, month: str) -> dict:
    cur.execute("""SELECT slot, image, signed_at FROM mes_cb_direct_sign
                    WHERE doc = %s AND line_id = %s AND month = %s""", (doc, line_id, month))
    return {r["slot"]: {"image": r["image"], "at": _iso(r["signed_at"])} for r in cur.fetchall()}


def _prod_today(now: Optional[datetime] = None) -> date:
    now = now or datetime.now()
    return (now - timedelta(hours=DAY_END.hour, minutes=DAY_END.minute)).date()


def _section(cur, line_id: int) -> list:
    """The SECTION in-charges linked to the line (Admin → Users → Assign Lines).
    1-Dec: a zone with fixed approvers (routers/approval_route.py) gets only those."""
    from routers import approval_route
    f = approval_route.fixed(cur, line_id, roles=ROLES)      # the zone's section in-charges only
    if f is not None:
        return f
    cur.execute("""SELECT a.id, a.username FROM mes_operator_lines ol
                     JOIN mes_admin a ON a.id = ol.admin_id
                    WHERE ol.line_id = %s AND a.role = ANY(%s)
                    ORDER BY lower(a.username)""", (line_id, list(ROLES)))
    return [{"id": int(r["id"]), "name": str(r["username"])} for r in cur.fetchall()]


def _incharges(cur, line_id: int, doc: Optional[str] = None, since=None, now=None) -> list:
    """Who approves this sheet's week (11-Dec): Track Record / Operator Visualization / 4M -> the section
    in-charges; Defect Recording -> the shift in-charges, + the section in-charges once it has waited
    FORWARD_DAYS since it was sent (`since`), or at once on a line with no shift in-charge; 5S / SWCT -> nobody
    (no longer sent).  doc=None: the section in-charges (as before)."""
    if doc in OFF_DOCS:
        return []
    if doc in SHIFT_DOCS:
        from routers import peff_approval as pa
        return pa.pick((pa.pools(cur, line_id)[0], _section(cur, line_id)), since, now)
    return _section(cur, line_id)


def _user_lines(cur, uid: int) -> set:
    cur.execute("SELECT line_id FROM mes_operator_lines WHERE admin_id = %s", (uid,))
    return {int(r["line_id"]) for r in cur.fetchall()}


def _who(user) -> str:
    return str((user or {}).get("username") or (user or {}).get("id") or "?")


def _log(cur, doc, line_id, month, week, action, detail, by) -> None:
    cur.execute("""INSERT INTO mes_cb_week_approval_log (doc, line_id, month, week, action, detail, by_user)
                   VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)""",
                (doc, line_id, month, week, action, json.dumps(detail or {}), by))


def _iso(t) -> Optional[str]:
    return t.isoformat(timespec="seconds") if t else None


def close_for_deleted_copy(cur, sheet: str, line_id: int, month: str, by: str) -> int:
    """2026-12-14 (operator): a Historical copy (cb_history sheet 4m / ops / track / defect) of a line and month was
    deleted.  Its docs' weeks not finished (SENT / REJECTED) are closed: status DELETED (rows kept, the old status in
    mes_cb_week_approval_log).  They leave Awaiting Approval, Pending Tasks (Rejected), the reminders and the
    forwarding; run_due does not send them again (the row exists); approve / reject refuse them.  APPROVED / SIGNED /
    NONE stay.  Returns how many weeks were closed.  In the caller's transaction."""
    docs = COPY_DOCS.get(sheet)
    if not docs:
        return 0
    _ensure(cur)
    cur.execute("""SELECT doc, week, status FROM mes_cb_week_approval
                    WHERE doc = ANY(%s) AND line_id = %s AND month = %s AND status IN ('SENT', 'REJECTED')
                    ORDER BY doc, week FOR UPDATE""", (list(docs), line_id, month))
    rows = cur.fetchall()
    now = datetime.now()
    for r in rows:
        cur.execute("""UPDATE mes_cb_week_approval SET status = 'DELETED', updated_at = %s
                        WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                    (now, r["doc"], line_id, month, r["week"]))
        _log(cur, r["doc"], line_id, month, r["week"], "deleted",
             {"was": r["status"], "why": "saved copy deleted on Historical Data"}, by)
    return len(rows)


def _may_approve(user, incs: list) -> bool:
    return (user or {}).get("role") in APPROVER_ROLES and int((user or {}).get("id") or 0) in {i["id"] for i in incs}


def _box_approvers(cur, line_id: int, doc: str) -> list:
    """2026-12-16: who may press Approve on a sign box of this sheet in the browser — its approver(s): Track Record /
    Operator / 4M (week boxes, Deptt Head, a row's Manager) / 5S / SWCT -> the section in-charges; Defect Recording and
    Skill Matrix -> the shift and the section in-charges."""
    if doc in SHIFT_DOCS or doc in SM_DOCS:
        from routers import peff_approval as pa
        sh, se = pa.pools(cur, line_id)
        return list(sh) + list(se) + [x for x in _section(cur, line_id) if x["id"] not in {i["id"] for i in se}]
    return _section(cur, line_id)


def _can_approve_box(cur, user, line_id: int, doc: str) -> bool:
    from routers.control_board_cells import is_admin
    return bool(user) and (is_admin(user) or _may_approve(user, _box_approvers(cur, line_id, doc)))


def notify_new() -> int:
    """ONE app notification per section in-charge for the weeks sent since the
    last batch (the November batch is one notification, not hundreds)."""
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("""SELECT doc, line_id, sent_at FROM mes_cb_week_approval
                            WHERE status = 'SENT' AND notified_at IS NULL FOR UPDATE""")
            rows = cur.fetchall()
            if not rows:
                conn.rollback()
                return 0
            per: dict = {}
            for r in rows:
                for i in _incharges(cur, int(r["line_id"]), r["doc"], r["sent_at"]):    # 11-Dec: per sheet
                    per.setdefault(i["id"], []).append(r["doc"])
            cur.execute("UPDATE mes_cb_week_approval SET notified_at = now() WHERE status = 'SENT' AND notified_at IS NULL")
            conn.commit()
        from routers.push import send_to_user
        for uid, docs in per.items():
            cnt: dict = {}
            for d in docs:
                cnt[d] = cnt.get(d, 0) + 1
            what = ", ".join(f"{DOCS[d]['label']} ×{c}" for d, c in sorted(cnt.items(), key=lambda x: -x[1]))
            n = len(docs)
            send_to_user(uid, "Weekly sign - Control Board",
                         f"{n} Control Board sheet{'s' if n > 1 else ''} waiting for your weekly sign: {what}"[:200],
                         url="/awaiting-approval", tag="cb-week-approval")
        if per:
            print(f"[CB-WEEK] notified {len(per)} in-charge(s) about {len(rows)} sheet week(s)", flush=True)
        return len(per)
    except Exception as e:
        print(f"[CB-WEEK] notify failed: {str(e)[:140]}", flush=True)
        return 0


def notify_forward(now: Optional[datetime] = None) -> int:
    """11-Dec: Defect Recording weeks that have waited FORWARD_DAYS with the shift in-charges now reach the
    section in-charges too — ONE app notification per section in-charge per batch, each week once (log
    'forwarded')."""
    from routers import peff_approval as pa
    now = now or datetime.now()
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("""SELECT w.doc, w.line_id, w.month, w.week, w.sent_at FROM mes_cb_week_approval w
                            WHERE w.status = 'SENT' AND w.doc = ANY(%s) AND w.sent_at <= %s
                              AND NOT EXISTS (SELECT 1 FROM mes_cb_week_approval_log g
                                               WHERE g.doc = w.doc AND g.line_id = w.line_id AND g.month = w.month
                                                 AND g.week = w.week AND g.action = 'forwarded' AND g.at >= w.sent_at)""",
                        (list(SHIFT_DOCS), now - timedelta(days=pa.FORWARD_DAYS)))
            rows = cur.fetchall()
            if not rows:
                conn.rollback()
                return 0
            per, pl = {}, {}
            for r in rows:
                lid = int(r["line_id"])
                if lid not in pl:
                    pl[lid] = (pa.pools(cur, lid)[0], _section(cur, lid))
                sh, se = pl[lid]
                to = se if sh else []                  # no shift in-charge: the section in-charges had it already
                for i in to:
                    per.setdefault(i["id"], []).append(r["doc"])
                _log(cur, r["doc"], lid, r["month"], int(r["week"]), "forwarded",
                     {"to": [i["id"] for i in to], "days": pa.FORWARD_DAYS}, "system")
            conn.commit()
        if per:
            from routers.push import send_to_user
            for uid, docs in per.items():
                k = len(docs)
                send_to_user(uid, "Weekly sign - Control Board",
                             f"{k} Defect Recording week{'s' if k > 1 else ''} pending with the shift in-charge for over "
                             f"{pa.FORWARD_DAYS} days, now with you"[:200], url="/awaiting-approval", tag="cb-week-fwd")
            print(f"[CB-WEEK] forwarded {len(rows)} week(s) to {len(per)} section in-charge(s)", flush=True)
        return len(per)
    except Exception as e:
        print(f"[CB-WEEK] forward failed: {str(e)[:140]}", flush=True)
        return 0


def start_cb_week_approval() -> None:
    """Background loop: first run 6 minutes after the start, then every 10 minutes."""
    def _loop():
        _time.sleep(360)
        while True:
            try:
                run_due()
            except Exception as e:
                print(f"[CB-WEEK] run error: {str(e)[:160]}", flush=True)
            _time.sleep(LOOP_S)
    threading.Thread(target=_loop, name="cb-week-approval", daemon=True).start()
    print("[CB-WEEK] weekly sign sender started", flush=True)


# ── API ──────────────────────────────────────────────────────────────────
def _doc(doc: str) -> str:
    if doc not in DOCS:
        raise HTTPException(400, "unknown sheet")
    return doc


def _check_line(user, line_id: int) -> None:
    from routers.cb_history import _check_line as chk
    chk(user, line_id)


def _sign_of(cur, uid: int) -> dict:
    cur.execute("""SELECT a.username, m.signature_image FROM mes_admin a
                     LEFT JOIN mes_leader_meta m ON m.admin_id = a.id WHERE a.id = %s""", (uid,))
    r = cur.fetchone() or {}
    img = r.get("signature_image") or None
    return {"id": uid, "name": sheet_name(r.get("username")) or f"user {uid}",
            "image": img if img and str(img).startswith("data:image/") else None}


@router.get("/signs")
def signs(doc: str = Query(...), line_id: int = Query(...), month: str = Query(..., pattern=MONTH_RE),
          user=Depends(get_current_user)):
    """Every week box of one sheet: status, and the approver's sign once approved."""
    _doc(doc)
    _check_line(user, line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT * FROM mes_cb_week_approval
                        WHERE doc = %s AND line_id = %s AND month = %s""", (doc, line_id, month))
        rows = {int(r["week"]): r for r in cur.fetchall()}
        direct = _direct_of(cur, doc, line_id, month)
        can_ap = _can_approve_box(cur, user, line_id, doc)      # 2026-12-16 (browser Approve)
        ptoday = _prod_today()
        out, people = [], {}
        for n, a, b in weeks_of(doc, month):
            r = rows.get(n) or {}
            item = {"week": n, "from": a.isoformat(), "to": b.isoformat(), "status": r.get("status") or "OPEN"}
            if item["status"] == DELETED:                  # 2026-12-14: a plain box, as a week not sent
                item["status"] = "NONE"
            if doc in OFF_DOCS and item["status"] == "SENT":       # 11-Dec: not with anybody any more
                item["status"] = "OPEN"
            # 2026-12-08: each box its own sign — boxes {"A": sign|None, "B": ...}; box_signable per box
            open_ok = item["status"] != "APPROVED" and a <= ptoday
            if doc in TWO_BOX:
                bx = {"A": direct.get(f"w{n}"), "B": direct.get(f"w{n}B")}
                item["boxes"] = bx
                item["box_signable"] = {k: open_ok and not v for k, v in bx.items()}
            # 2026-12-02: signed on the sheet — the drawing only, no name
            ds = direct.get(f"w{n}") or direct.get(f"w{n}B") or (direct.get("dept") if doc == "4m" else None)
            if ds and item["status"] != "APPROVED":
                item.update(status="SIGNED", image=ds["image"], at=ds["at"])
                out.append(item)
                continue
            item["signable"] = open_ok
            if item["status"] == "REJECTED":
                item.update(reason=r.get("reject_reason") or "", at=_iso(r.get("rejected_at")),
                            by=_sign_of(cur, int(r["rejected_id"]))["name"] if r.get("rejected_id") else None,
                            can_resend=_may_fix(cur, user, line_id, a, b))
            if item["status"] == "APPROVED" and r.get("approved_id"):
                uid = int(r["approved_id"])
                if uid not in people:
                    people[uid] = _sign_of(cur, uid)
                item.update(name=people[uid]["name"], image=people[uid]["image"], at=_iso(r.get("approved_at")))
            out.append(item)
        # 2026-12-02 (operator): Standard Data → 4M Sheet → Production Head, in the Deptt Head Name box
        head = ""
        if doc == "4m":
            sp = False
            try:
                from routers.standard_data import head_at, month_end
                cur.execute("SAVEPOINT _head")
                sp = True
                head = head_at(cur, month_end(month))
                cur.execute("RELEASE SAVEPOINT _head")
            except Exception as e:                      # never break the week boxes
                if sp:
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT _head")
                    except Exception:
                        pass
                print(f"[CB-WEEK] production head not read: {str(e)[:100]}", flush=True)
        conn.rollback()
    y, m = int(month[:4]), int(month[5:7])
    return {"doc": doc, "line_id": line_id, "month": month, "signs": out,
            # 2026-12-16: this login may press Approve on the sheet's sign boxes (browser)
            "can_approve": can_ap,
            # 2026-12-02: the other direct signs of this sheet (4M rows, 4M Deptt Head box)
            "direct": {k: v for k, v in direct.items() if not k.startswith("w")},
            "dept_signable": doc == "4m" and "dept" not in direct and date(y, m, 1) <= ptoday,
            "today": ptoday.isoformat(), "head_name": head}


@router.get("/pending")
def pending(days: int = Query(7, ge=1, le=62), user=Depends(get_current_user)):
    """Awaiting Approval: the sheet weeks SENT for the lines linked to this login,
    plus those approved in the last `days` days.  admin / plant_head see every
    line, view only; a section in-charge of the line approves."""
    uid = int((user or {}).get("id") or 0)
    role = (user or {}).get("role")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        lines = None if role in SEE_ALL else _user_lines(cur, uid)
        if lines is not None and not lines:
            conn.rollback()
            return {"waiting": [], "approved": [], "can_approve": False, "scope": "none"}
        cur.execute("""SELECT w.*, l.line_name, COALESCE(z.zone_name, 'OTHER') AS zone_name
                         FROM mes_cb_week_approval w
                         JOIN mes_lines l ON l.id = w.line_id
                         LEFT JOIN mes_zones z ON z.id = COALESCE(l.feature_zone_id, l.zone_id)
                        WHERE (w.status = 'SENT' OR (w.status = 'APPROVED' AND w.approved_at >= now() - %s * INTERVAL '1 day'))
                          AND (%s::int[] IS NULL OR w.line_id = ANY(%s::int[]))
                        ORDER BY zone_name, l.line_name, w.month DESC, w.week DESC""",
                    (days, None if lines is None else sorted(lines), None if lines is None else sorted(lines)))
        rows = cur.fetchall()
        names: dict = {}
        waiting, approved = [], []
        from routers import approval_route
        approver = role in APPROVER_ROLES
        from routers import peff_approval as pa
        _sh: dict = {}

        def shift_of(lid):                                       # the line has shift in-charges
            if lid not in _sh:
                _sh[lid] = bool(pa.pools(cur, lid)[0])
            return _sh[lid]
        for r in rows:
            lid = int(r["line_id"])
            if approval_route.hidden_from(cur, user, lid):      # 1-Dec: zone with fixed approvers
                continue
            if r["status"] == "SENT" and r["doc"] in OFF_DOCS:  # 11-Dec: 5S / SWCT not sent any more
                continue
            # 11-Dec: who approves this sheet (section / shift in-charges, forward after FORWARD_DAYS)
            incs = _incharges(cur, lid, r["doc"], r["sent_at"], None if r["status"] == "SENT" else r["approved_at"])
            if approver and uid not in {i["id"] for i in incs} and int(r["approved_id"] or 0) != uid:
                continue                                         # an in-charge sees only the sheets it approves
            item = {"doc": r["doc"], "label": DOCS.get(r["doc"], {}).get("label", r["doc"]),
                    "line_id": lid, "line_name": r["line_name"], "zone": r["zone_name"],
                    "month": r["month"], "week": int(r["week"]),
                    "from": r["from_date"].isoformat(), "to": r["to_date"].isoformat(),
                    "sent_at": _iso(r["sent_at"]), "incharges": [i["name"] for i in incs],
                    "forwarded": bool(r["doc"] in SHIFT_DOCS and r["status"] == "SENT" and pa.forwarded(r["sent_at"])
                                      and shift_of(lid))}
            if r["status"] == "SENT":
                item["can_approve"] = _may_approve(user, incs)
                waiting.append(item)
            else:
                aid = int(r["approved_id"] or 0)
                if aid and aid not in names:
                    names[aid] = _sign_of(cur, aid)["name"]
                item.update(approved_by=names.get(aid), approved_at=_iso(r["approved_at"]))
                approved.append(item)
        conn.rollback()
    approved.sort(key=lambda x: x.get("approved_at") or "", reverse=True)
    return {"waiting": waiting, "approved": approved, "days": days,
            "can_approve": role in APPROVER_ROLES, "scope": "all" if lines is None else "lines"}


class ApproveBody(BaseModel):
    doc: str
    line_id: int
    month: str
    week: int


@router.post("/approve")
def approve(body: ApproveBody, user=Depends(get_current_user)):
    """A section in-charge linked to the line, once sent; the first to approve signs."""
    doc = _doc(body.doc)
    if not re.match(MONTH_RE, body.month or ""):
        raise HTTPException(400, "month must be YYYY-MM")
    uid = int((user or {}).get("id") or 0)
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT status, approved_id, sent_at FROM mes_cb_week_approval
                        WHERE doc = %s AND line_id = %s AND month = %s AND week = %s FOR UPDATE""",
                    (doc, body.line_id, body.month, body.week))
        r = cur.fetchone()
        if r and r["status"] == DELETED:
            raise HTTPException(409, DELETED_MSG)
        if not r or r["status"] == "NONE":
            raise HTTPException(409, "This week has not been sent for approval (it goes when the week ends, if the sheet has entries)")
        if r["status"] == "APPROVED":
            raise HTTPException(409, f"Already approved by {_sign_of(cur, int(r['approved_id'] or 0))['name']}")
        if r["status"] == "REJECTED":
            raise HTTPException(409, "Rejected: it comes back when the line leader sends it again")
        if r["status"] == "SIGNED":
            raise HTTPException(409, "Already signed on the sheet")
        if not _may_approve(user, _incharges(cur, body.line_id, doc, r["sent_at"])):
            raise HTTPException(403, "Only this sheet's approver can sign its weekly box (Track Record / Operator / 4M: "
                                     "section in-charge; Defect: shift in-charge, section in-charge after 7 days)")
        now = datetime.now()
        cur.execute("""UPDATE mes_cb_week_approval SET status = 'APPROVED', approved_id = %s, approved_at = %s, updated_at = %s
                        WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                    (uid, now, now, doc, body.line_id, body.month, body.week))
        _log(cur, doc, body.line_id, body.month, body.week, "approved", {"approved_id": uid}, by)
        conn.commit()
    print(f"[CB-WEEK] {doc} line {body.line_id} {body.month} week {body.week}: approved by {by}", flush=True)
    return {"ok": True, "doc": doc, "line_id": body.line_id, "month": body.month, "week": body.week,
            "approved_by": by, "approved_at": _iso(now)}


# ── 2026-11-28: reject with a reason / send again ───────────────────────
class RejectBody(ApproveBody):
    reason: str = ""


def _line_leaders(cur, line_id: int) -> list:
    cur.execute("""SELECT a.id FROM mes_operator_lines ol JOIN mes_admin a ON a.id = ol.admin_id
                    WHERE ol.line_id = %s AND a.role = 'leader'""", (line_id,))
    return [int(r["id"]) for r in cur.fetchall()]


def _back_to(cur, line_id: int, a: date, b: date) -> list:
    """Who gets the app notification: the line leaders who worked the line that week (Shift Allocation;
    else the leader logins of the line) and the line's zone panel login(s) (role operator)."""
    cur.execute("""SELECT DISTINCT leader_id FROM mes_leader_shift_alloc
                    WHERE line_id = %s AND shift_date BETWEEN %s AND %s AND leader_id IS NOT NULL""", (line_id, a, b))
    ids = sorted({int(r["leader_id"]) for r in cur.fetchall()}) or _line_leaders(cur, line_id)
    cur.execute("""SELECT a.id FROM mes_operator_lines ol JOIN mes_admin a ON a.id = ol.admin_id
                    WHERE ol.line_id = %s AND a.role = 'operator'""", (line_id,))
    return sorted(set(ids) | {int(r["id"]) for r in cur.fetchall()})


def _may_fix(cur, user, line_id: int, a: date, b: date) -> bool:
    """A panel / leader / production login linked to the line (it can open the line's sheets), admin."""
    role = (user or {}).get("role")
    uid = int((user or {}).get("id") or 0)
    if role in SEE_ALL:
        return True
    return role in FIX_ROLES and line_id in _user_lines(cur, uid)


def _reason(txt) -> str:
    t = " ".join(str(txt or "").split())
    if len(t) < REASON_MIN:
        raise HTTPException(400, "Write why it is rejected")
    return t[:REASON_MAX]


# the weekly doc → its Control Board sheet (?sheet=): the notification opens the sheet on that week
CB_SHEET = {"track-record": "track-sheet", "track-record-inr": "track-sheet", "operator": "operator-visual", "4m": "4m-change",
            "defect-std": "defect-recording", "defect-rec": "defect-recording", "5s-daily": "5s-daily",
            "swct-monitor": "std-work-monitor"}


def _notify(uids: list, title: str, body: str, url: str) -> None:
    if not uids:
        return
    def go():
        try:
            from routers.push import send_to_user
            for u in uids:
                send_to_user(u, title, body, url=url, tag="cb-week-reject")
        except Exception as e:
            print(f"[CB-WEEK] reject notify failed: {str(e)[:140]}", flush=True)
    threading.Thread(target=go, name="cb-week-reject-notify", daemon=True).start()


@router.post("/reject")
def reject(body: RejectBody, user=Depends(get_current_user)):
    """A section in-charge of the line sends a SENT week back with a reason: it goes to the
    line leaders, and that week's boxes open again until it is sent again."""
    doc = _doc(body.doc)
    if not re.match(MONTH_RE, body.month or ""):
        raise HTTPException(400, "month must be YYYY-MM")
    why = _reason(body.reason)
    uid = int((user or {}).get("id") or 0)
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT w.status, w.approved_id, w.rejected_id, w.from_date, w.to_date, w.sent_at, l.line_name
                         FROM mes_cb_week_approval w JOIN mes_lines l ON l.id = w.line_id
                        WHERE w.doc = %s AND w.line_id = %s AND w.month = %s AND w.week = %s FOR UPDATE OF w""",
                    (doc, body.line_id, body.month, body.week))
        r = cur.fetchone()
        if r and r["status"] == DELETED:
            raise HTTPException(409, DELETED_MSG)
        if not r or r["status"] == "NONE":
            raise HTTPException(409, "This week has not been sent for approval")
        if r["status"] == "APPROVED":
            raise HTTPException(409, f"Already approved by {_sign_of(cur, int(r['approved_id'] or 0))['name']}")
        if r["status"] == "REJECTED":
            raise HTTPException(409, f"Already rejected by {_sign_of(cur, int(r['rejected_id'] or 0))['name']}")
        if r["status"] == "SIGNED":
            raise HTTPException(409, "Already signed on the sheet")
        if not _may_approve(user, _incharges(cur, body.line_id, doc, r["sent_at"])):
            raise HTTPException(403, "Only this sheet's approver can reject its week (Track Record / Operator / 4M: "
                                     "section in-charge; Defect: shift in-charge, section in-charge after 7 days)")
        now = datetime.now()
        cur.execute("""UPDATE mes_cb_week_approval SET status = 'REJECTED', reject_reason = %s, rejected_id = %s,
                              rejected_at = %s, updated_at = %s
                        WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                    (why, uid, now, now, doc, body.line_id, body.month, body.week))
        to = _back_to(cur, body.line_id, r["from_date"], r["to_date"])
        _log(cur, doc, body.line_id, body.month, body.week, "rejected", {"reason": why, "rejected_id": uid, "back_to": to}, by)
        conn.commit()
        lname = r["line_name"]
        a, b = r["from_date"], r["to_date"]
    print(f"[CB-WEEK] {doc} line {body.line_id} {body.month} week {body.week}: rejected by {by} -> {to or 'nobody'}", flush=True)
    _notify(to, "Weekly sheet rejected",
            f"{DOCS[doc]['label']} · {lname} · week {body.week} ({a:%d-%m}–{b:%d-%m}) rejected by {by}: {why}"[:200],
            f"/control-board?sheet={CB_SHEET.get(doc, '')}&line={body.line_id}&date={a.isoformat()}"
            + ("&part=INR" if doc == INR_DOC else ""))
    return {"ok": True, "doc": doc, "line_id": body.line_id, "month": body.month, "week": body.week,
            "status": "REJECTED", "rejected_by": by, "rejected_at": _iso(now), "reason": why, "back_to": len(to)}


@router.post("/resend")
def resend(body: ApproveBody, user=Depends(get_current_user)):
    """The corrected week goes to the line's section in-charges again (REJECTED → SENT)."""
    doc = _doc(body.doc)
    if not re.match(MONTH_RE, body.month or ""):
        raise HTTPException(400, "month must be YYYY-MM")
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT status, from_date, to_date, reject_reason, rejected_id FROM mes_cb_week_approval
                        WHERE doc = %s AND line_id = %s AND month = %s AND week = %s FOR UPDATE""",
                    (doc, body.line_id, body.month, body.week))
        r = cur.fetchone()
        if not r or r["status"] != "REJECTED":
            raise HTTPException(409, "Only a rejected week is sent again")
        if not _may_fix(cur, user, body.line_id, r["from_date"], r["to_date"]):
            raise HTTPException(403, "Only a line leader (or production of this line) sends it again")
        now = datetime.now()
        cur.execute("""UPDATE mes_cb_week_approval SET status = 'SENT', sent_at = %s, notified_at = NULL, updated_at = %s
                        WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                    (now, now, doc, body.line_id, body.month, body.week))
        _log(cur, doc, body.line_id, body.month, body.week, "resent",
             {"was_rejected_by": r.get("rejected_id"), "reason": r.get("reject_reason")}, by)
        conn.commit()
    print(f"[CB-WEEK] {doc} line {body.line_id} {body.month} week {body.week}: sent again by {by}", flush=True)
    threading.Thread(target=notify_new, name="cb-week-notify", daemon=True).start()
    return {"ok": True, "doc": doc, "line_id": body.line_id, "month": body.month, "week": body.week,
            "status": "SENT", "sent_at": _iso(now)}


@router.get("/rejected")
def rejected(user=Depends(get_current_user)):
    """Awaiting Approval → Rejected: the rejected weeks of this login's lines (or that went back to
    this leader); admin / plant_head all.  can_resend = this login may send it again."""
    uid = int((user or {}).get("id") or 0)
    role = (user or {}).get("role")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        lines = None if role in SEE_ALL else _user_lines(cur, uid)
        cur.execute("""SELECT w.*, l.line_name, COALESCE(z.zone_name, 'OTHER') AS zone_name
                         FROM mes_cb_week_approval w
                         JOIN mes_lines l ON l.id = w.line_id
                         LEFT JOIN mes_zones z ON z.id = COALESCE(l.feature_zone_id, l.zone_id)
                        WHERE w.status = 'REJECTED'
                          AND (%s::int[] IS NULL OR w.line_id = ANY(%s::int[])
                               OR EXISTS (SELECT 1 FROM mes_leader_shift_alloc s WHERE s.line_id = w.line_id
                                            AND s.shift_date BETWEEN w.from_date AND w.to_date AND s.leader_id = %s))
                        ORDER BY w.rejected_at DESC NULLS LAST""",
                    (None if lines is None else sorted(lines), None if lines is None else sorted(lines), uid))
        names: dict = {}
        out = []
        from routers import approval_route
        for r in cur.fetchall():
            lid = int(r["line_id"])
            if approval_route.hidden_from(cur, user, lid):      # 1-Dec: zone with fixed approvers
                continue
            rid = int(r["rejected_id"] or 0)
            if rid and rid not in names:
                names[rid] = _sign_of(cur, rid)["name"]
            out.append({"doc": r["doc"], "label": DOCS.get(r["doc"], {}).get("label", r["doc"]),
                        "line_id": lid, "line_name": r["line_name"], "zone": r["zone_name"],
                        "month": r["month"], "week": int(r["week"]),
                        "from": r["from_date"].isoformat(), "to": r["to_date"].isoformat(),
                        "reason": r.get("reject_reason") or "", "rejected_by": names.get(rid),
                        "rejected_at": _iso(r.get("rejected_at")),
                        "can_open": lines is None or lid in lines,
                        "can_resend": _may_fix(cur, user, lid, r["from_date"], r["to_date"])})
        conn.rollback()
    return {"rejected": out}


# ── 2026-12-02: sign directly on the sheet ──────────────────────────────
class DirectBody(BaseModel):
    doc: str
    line_id: int
    month: str
    slot: str
    image: str


def _img_valid(img: str, img_ok: bool) -> bool:
    """A drawn sign (PNG, SIGN_MAX), or — for Approve (img_ok) — the login's saved signature / its name picture."""
    if img_ok:
        from routers.sign_image import IMG_MAX
        return img.startswith("data:image/") and 60 <= len(img) <= IMG_MAX
    return img.startswith("data:image/png;base64,") and 60 <= len(img) <= SIGN_MAX


class DirectApproveBody(BaseModel):
    doc: str
    line_id: int
    month: str
    slot: str


@router.post("/direct-approve")
def direct_approve(body: DirectApproveBody, user=Depends(get_current_user)):
    """2026-12-16 (operator: "browser me jis bhi sheet par signature box hai uski jagah approve button ana chahiye,
    signature box only lan app and android apk me rahe"): Approve on a sheet's sign box (browser) — the sheet's
    approver only (_box_approvers; admin too); the box gets the login's saved signature, else a picture of its name
    (routers/sign_image).  Otherwise exactly a sign on the sheet (put_direct: once, week started, SIGNED)."""
    doc = body.doc if body.doc in SM_DOCS else _doc(body.doc)
    _check_line(user, body.line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        if not _can_approve_box(cur, user, body.line_id, doc):
            conn.rollback()
            raise HTTPException(403, "Only this sheet's approver can approve here (shift / section in-charge of the line)")
        from routers.sign_image import approve_image
        img = approve_image(cur, user)
        conn.rollback()
    out = _direct(DirectBody(doc=body.doc, line_id=body.line_id, month=body.month, slot=body.slot, image=img), user, True)
    print(f"[CB-WEEK] {body.doc} line {body.line_id} {body.month} {body.slot}: approved in the browser by {_who(user)}", flush=True)
    return {**out, "approved": True}


@router.put("/direct")
def put_direct(body: DirectBody, user=Depends(get_current_user)):
    return _direct(body, user)


def _direct(body: DirectBody, user, img_ok: bool = False):
    """Sign a box on the sheet (any login with the line).  Only the drawing is shown; a week box
    (or the 4M Deptt Head box, for every week of the month) is then not sent for approval, and
    taken off Awaiting Approval if it was already sent.  A box is signed once."""
    if body.doc in SM_DOCS:
        return _put_sm(body, user, img_ok)
    doc = _doc(body.doc)
    month = str(body.month or "")
    if not re.match(MONTH_RE, month):
        raise HTTPException(400, "month must be YYYY-MM")
    slot = str(body.slot or "").strip()
    if not SLOT_RE.match(slot) or (slot != "dept" and slot[:1] == "d") or (slot[:1] != "w" and doc != "4m") \
            or (slot.endswith("B") and slot[:1] == "w" and doc not in TWO_BOX):
        raise HTTPException(400, "unknown sign box")
    img = str(body.image or "")
    if not _img_valid(img, img_ok):
        raise HTTPException(400, "The sign must be a drawn picture (PNG)")
    _check_line(user, body.line_id)
    uid = int((user or {}).get("id") or 0)
    by = _who(user)
    ptoday = _prod_today()
    y, m = int(month[:4]), int(month[5:7])
    weeks: list = []
    if slot[:1] == "w":
        n = int(slot[1:2])                      # "w3" or "w3B" (B-shift box, 2026-12-08)
        wk = [w for w in weeks_of(doc, month) if w[0] == n]
        if not wk:
            raise HTTPException(400, "This sheet has no such week box")
        if wk[0][1] > ptoday:
            raise HTTPException(409, f"Week {n} has not started yet")
        weeks = [n]
    elif slot == "dept":
        if date(y, m, 1) > ptoday:
            raise HTTPException(409, "This month has not started yet")
        weeks = [w[0] for w in weeks_of(doc, month)]
    else:
        parts = slot[2:].split("|")
        try:
            d = date.fromisoformat(parts[0])
        except ValueError:
            raise HTTPException(400, "bad date")
        if d.strftime("%Y-%m") != month or d > ptoday:
            raise HTTPException(409, "This 4M row cannot be signed")
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        if slot.startswith("m:"):
            cur.execute("""SELECT 1 FROM mes_cb_4m_mark WHERE line_id = %s AND mark_date = %s AND shift_name = %s
                              AND param = %s AND state = 'red'""", (body.line_id, d, parts[1], parts[2]))
            if not cur.fetchone():
                raise HTTPException(409, "No 4M change (red circle) for this row")
        appr = {}
        if weeks:
            cur.execute("""SELECT week, status, approved_id FROM mes_cb_week_approval
                            WHERE doc = %s AND line_id = %s AND month = %s AND week = ANY(%s) FOR UPDATE""",
                        (doc, body.line_id, month, weeks))
            appr = {int(r["week"]): r for r in cur.fetchall()}
            if slot[:1] == "w" and (appr.get(weeks[0]) or {}).get("status") == "APPROVED":
                raise HTTPException(409, "Already approved by "
                                    + _sign_of(cur, int(appr[weeks[0]]["approved_id"] or 0))["name"])
        cur.execute("""INSERT INTO mes_cb_direct_sign (doc, line_id, month, slot, image, signed_id, signed_by, signed_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (doc, line_id, month, slot) DO NOTHING""",
                    (doc, body.line_id, month, slot, img, uid or None, by, now))
        if cur.rowcount != 1:
            raise HTTPException(409, "Already signed")
        took = []
        for n in weeks:
            st = (appr.get(n) or {}).get("status")
            if st in ("SENT", "REJECTED", "NONE"):
                cur.execute("""UPDATE mes_cb_week_approval SET status = 'SIGNED', updated_at = %s
                                WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                            (now, doc, body.line_id, month, n))
                took.append(n)
            if st != "APPROVED":
                _log(cur, doc, body.line_id, month, n, "signed-on-sheet", {"slot": slot, "was": st}, by)
        conn.commit()
    print(f"[CB-WEEK] {doc} line {body.line_id} {month} {slot}: signed on the sheet by {by}"
          + (f" (weeks {took} taken off approval)" if took else ""), flush=True)
    return {"ok": True, "doc": doc, "line_id": body.line_id, "month": month, "slot": slot,
            "at": _iso(now), "weeks_signed": took}


# ── 2026-12-12: Skill Matrix signs ──────────────────────────────────────
def sm_quarter(d: date) -> str:
    """The 3-month revision a day falls in, as its first month: Apr-Jun -> YYYY-04, Jul-Sep -> 07, Oct-Dec -> 10, Jan-Mar -> 01."""
    return f"{d.year}-{(d.month - 1) // 3 * 3 + 1:02d}"


def _fy_months(fy: str) -> list:
    y = int(fy[:4])
    return [f"{y + (1 if m < 4 else 0)}-{m:02d}" for m in (4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2, 3)]


def sm_signs_of(cur, line_id: int, fy: str, today: Optional[date] = None, sdoc: str = SM_DOC) -> dict:
    """All Skill Matrix signs of one line and financial year ("2026-27"), and the revision the sheet shows now
    (the current one in the current year; the last one of an earlier year; none for a year not started)."""
    _ensure(cur)
    ms = _fy_months(fy)
    cur.execute("""SELECT month, slot, image, signed_at FROM mes_cb_direct_sign
                    WHERE doc = %s AND line_id = %s AND month = ANY(%s)""", (sdoc, line_id, ms))
    months, quarters, year = {}, {}, None
    for r in cur.fetchall():
        x = {"image": r["image"], "at": _iso(r["signed_at"])}
        if r["slot"] == "sign":
            months[r["month"]] = x
        elif r["slot"] == "year":
            if r["month"] == ms[0]:
                year = x
        elif r["slot"] in SM_SLOTS:
            quarters.setdefault(r["month"], {})[r["slot"]] = x
    today = today or _prod_today()
    tm = today.strftime("%Y-%m")
    if tm < ms[0]:
        q_now = None
    elif tm > ms[-1]:
        q_now = ms[9]                          # Jan-Mar of that year
    else:
        q_now = sm_quarter(today)
    return {"fy": fy, "months": months, "quarters": quarters, "year": year, "q_now": q_now, "today": today.isoformat()}


@router.get("/sm-signs")
def sm_signs(line_id: int = Query(...), fy: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
             sheet: int = Query(1, ge=1, le=2), user=Depends(get_current_user)):
    _check_line(user, line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        from routers.control_board_cells import sm_home       # 2026-12-16: Loop Pipe = one Skill Matrix
        out = sm_signs_of(cur, sm_home(cur, line_id), fy, sdoc=SM_DOC2 if sheet == 2 else SM_DOC)   # 23-Dec: Sheet 2
        out["can_approve"] = _can_approve_box(cur, user, line_id, SM_DOC)     # 2026-12-16 (browser Approve)
        conn.rollback()
    return {"line_id": line_id, **out}


def _put_sm(body: "DirectBody", user, img_ok: bool = False) -> dict:
    sdoc = body.doc if body.doc in SM_DOCS else SM_DOC          # 2026-12-23: Sheet 2 signs = "skill-matrix-2"
    copy = "skill2" if sdoc == SM_DOC2 else "skill"
    month = str(body.month or "")
    if not re.match(MONTH_RE, month):
        raise HTTPException(400, "month must be YYYY-MM")
    slot = str(body.slot or "").strip()
    if slot not in SM_SLOTS:
        raise HTTPException(400, "unknown sign box")
    if slot == "year" and int(month[5:7]) != 4:
        raise HTTPException(400, "The sign for the year is kept on the year's April")
    if slot != "sign" and int(month[5:7]) not in SM_Q_MONTHS:
        raise HTTPException(400, "A revision starts in April, July, October or January")
    img = str(body.image or "")
    if not _img_valid(img, img_ok):
        raise HTTPException(400, "The sign must be a drawn picture (PNG)")
    _check_line(user, body.line_id)
    ptoday = _prod_today()
    if month > ptoday.strftime("%Y-%m"):
        raise HTTPException(409, "This month has not started yet" if slot == "sign" else
                            "This year has not started yet" if slot == "year" else "This revision has not started yet")
    uid = int((user or {}).get("id") or 0)
    by = _who(user)
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        from routers.control_board_cells import sm_home, sm_two   # 2026-12-16: Loop Pipe = one Skill Matrix
        lid = sm_home(cur, body.line_id)
        if sdoc == SM_DOC2 and not sm_two(cur, lid):
            raise HTTPException(400, "This line has one Skill Matrix")
        cur.execute("""INSERT INTO mes_cb_direct_sign (doc, line_id, month, slot, image, signed_id, signed_by, signed_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (doc, line_id, month, slot) DO NOTHING""",
                    (sdoc, lid, month, slot, img, uid or None, by, now))
        if cur.rowcount != 1:
            raise HTTPException(409, "Already signed")
        conn.commit()
    print(f"[CB-SM] {sdoc} line {lid}" + (f" (from line {body.line_id})" if lid != body.line_id else "")
          + f" {month} {slot}: signed by {by}", flush=True)
    try:                                         # the 3-month copy on Historical Data shows it
        from routers.cb_history import touch
        y, m = int(month[:4]), int(month[5:7])
        touch(lid, sm_quarter(date(y, m, 1)), {copy})
        if slot == "year" and ptoday.strftime("%Y-%m") in _fy_months(f"{y}-{(y + 1) % 100:02d}"):
            touch(lid, sm_quarter(ptoday), {copy})      # the copy of the revision running now shows it too
    except Exception as e:
        print(f"[CB-SM] copy refresh mark failed: {str(e)[:100]}", flush=True)
    return {"ok": True, "doc": sdoc, "line_id": body.line_id, "month": month, "slot": slot, "at": _iso(now)}


# ── 2026-12-18: the admin deletes a sign ─────────────────────────────────
# Operator: "Admin ko sign delete karne ka right dede" — the admin login only (role admin), every sign kind on the sheets:
# a week box (signed on the sheet / ✓ Approve in the browser, or approved on Awaiting Approval), the 4M Deptt Head box,
# a 4M row's Name /Sign of Manager cell, the Skill Matrix boxes.  HTTP DELETE: the delete password is asked
# (delete_guard.DeleteGuard); the sign and the week row are kept in mes_deleted_items first.  The box is then as it was
# before it was signed: a week signed on the sheet goes back to its status before the sign (SENT = Awaiting Approval
# again, REJECTED, NONE); a week the sheet's sign decided at its end is decided again (run_due); an approved week is
# SENT again (on Awaiting Approval, no new notification).
def _admin_only(user) -> str:
    if (user or {}).get("role") != "admin":
        raise HTTPException(403, "Only the admin can delete a sign")
    return _who(user)


def _was_before_sign(cur, doc: str, line_id: int, month: str, week: int):
    """The week's status before it was signed on the sheet (the last sign that made it SIGNED), or None (not known /
    no row then: run_due decided it SIGNED at the week's end)."""
    cur.execute("""SELECT detail->>'was' AS was FROM mes_cb_week_approval_log
                    WHERE doc = %s AND line_id = %s AND month = %s AND week = %s AND action = 'signed-on-sheet'
                      AND COALESCE(detail->>'was', '') <> 'SIGNED'
                    ORDER BY at DESC, id DESC LIMIT 1""", (doc, line_id, month, week))
    r = cur.fetchone()
    return r["was"] if r and r["was"] in ("SENT", "REJECTED", "NONE") else None


@router.delete("/sign")
def delete_sign(doc: str = Query(...), line_id: int = Query(...), month: str = Query(..., pattern=MONTH_RE),
                slot: str = Query(..., max_length=80), user=Depends(get_current_user)):
    by = _admin_only(user)
    from routers import delete_guard as dg
    slot = str(slot or "").strip()
    if doc in SM_DOCS:
        return _delete_sm(line_id, month, slot, by, doc)
    doc = _doc(doc)
    if not SLOT_RE.match(slot) or (slot != "dept" and slot[:1] == "d") or (slot[:1] != "w" and doc != "4m") \
            or (slot.endswith("B") and slot[:1] == "w" and doc not in TWO_BOX):
        raise HTTPException(400, "unknown sign box")
    weeks = [int(slot[1:2])] if slot[:1] == "w" else [w[0] for w in weeks_of(doc, month)] if slot == "dept" else []
    now = datetime.now()
    ref = {"doc": doc, "line_id": line_id, "month": month, "slot": slot}
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT * FROM mes_cb_direct_sign WHERE doc = %s AND line_id = %s AND month = %s AND slot = %s
                        FOR UPDATE""", (doc, line_id, month, slot))
        ds = cur.fetchone()
        rows = {}
        if weeks:
            cur.execute("""SELECT * FROM mes_cb_week_approval WHERE doc = %s AND line_id = %s AND month = %s
                              AND week = ANY(%s) FOR UPDATE""", (doc, line_id, month, weeks))
            rows = {int(r["week"]): r for r in cur.fetchall()}
        out = {"ok": True, "doc": doc, "line_id": line_id, "month": month, "slot": slot, "weeks": []}
        if ds:
            dg.trash(cur, "cb-sign", ref, {"sign": dict(ds), "weeks": [dict(r) for r in rows.values()]}, by, False)
            cur.execute("DELETE FROM mes_cb_direct_sign WHERE doc = %s AND line_id = %s AND month = %s AND slot = %s",
                        (doc, line_id, month, slot))
            cur.execute("""SELECT slot FROM mes_cb_direct_sign WHERE doc = %s AND line_id = %s AND month = %s""",
                        (doc, line_id, month))
            left = {r["slot"] for r in cur.fetchall()}
            for n in weeks:
                r = rows.get(n)
                if _covers(left, doc, n) or not r or r["status"] != "SIGNED":
                    continue                       # still signed by another box / approved / not decided yet
                was = _was_before_sign(cur, doc, line_id, month, n)
                if was:
                    cur.execute("""UPDATE mes_cb_week_approval SET status = %s, updated_at = %s
                                    WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                                (was, now, doc, line_id, month, n))
                else:                              # decided SIGNED at the week's end: decided again by run_due
                    cur.execute("""DELETE FROM mes_cb_week_approval
                                    WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                                (doc, line_id, month, n))
                out["weeks"].append({"week": n, "back_to": was or "decided again"})
            detail = {"slot": slot, "signed_by": ds.get("signed_by"), "signed_at": _iso(ds.get("signed_at")),
                      "weeks": out["weeks"]}
            for n in (weeks if slot[:1] == "w" else [0]):
                _log(cur, doc, line_id, month, n, "sign-deleted", detail, by)
            what = "sign"
        elif slot[:1] == "w" and (rows.get(weeks[0]) or {}).get("status") == "APPROVED":
            r = rows[weeks[0]]
            dg.trash(cur, "cb-week-approval", {**ref, "week": weeks[0]}, dict(r), by, False)
            cur.execute("""UPDATE mes_cb_week_approval SET status = 'SENT', approved_id = NULL, approved_at = NULL,
                                  updated_at = %s
                            WHERE doc = %s AND line_id = %s AND month = %s AND week = %s""",
                        (now, doc, line_id, month, weeks[0]))
            _log(cur, doc, line_id, month, weeks[0], "approval-deleted",
                 {"slot": slot, "approved_id": r.get("approved_id"), "approved_at": _iso(r.get("approved_at"))}, by)
            out["weeks"].append({"week": weeks[0], "back_to": "SENT"})
            what = "approval"
        else:
            raise HTTPException(404, "There is no sign in this box")
        conn.commit()
    print(f"[CB-WEEK] {doc} line {line_id} {month} {slot}: {what} DELETED by {by} {out['weeks']}", flush=True)
    return out


def _delete_sm(line_id: int, month: str, slot: str, by: str, sdoc: str = SM_DOC) -> dict:
    copy = "skill2" if sdoc == SM_DOC2 else "skill"           # 2026-12-23: Sheet 2 signs
    if slot not in SM_SLOTS:
        raise HTTPException(400, "unknown sign box")
    from routers import delete_guard as dg
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        from routers.control_board_cells import sm_home
        lid = sm_home(cur, line_id)
        cur.execute("""DELETE FROM mes_cb_direct_sign WHERE doc = %s AND line_id = %s AND month = %s AND slot = %s
                        RETURNING *""", (sdoc, lid, month, slot))
        ds = cur.fetchone()
        if not ds:
            conn.rollback()
            raise HTTPException(404, "There is no sign in this box")
        dg.trash(cur, "cb-sign", {"doc": sdoc, "line_id": lid, "month": month, "slot": slot}, {"sign": dict(ds)}, by, False)
        _log(cur, sdoc, lid, month, 0, "sign-deleted",
             {"slot": slot, "signed_by": ds.get("signed_by"), "signed_at": _iso(ds.get("signed_at"))}, by)
        conn.commit()
    print(f"[CB-SM] {sdoc} line {lid} {month} {slot}: sign DELETED by {by}", flush=True)
    try:                                         # the 3-month copies on Historical Data, as _put_sm
        from routers.cb_history import touch
        y, m = int(month[:4]), int(month[5:7])
        touch(lid, sm_quarter(date(y, m, 1)), {copy})
        ptoday = _prod_today()
        if slot == "year" and ptoday.strftime("%Y-%m") in _fy_months(f"{y}-{(y + 1) % 100:02d}"):
            touch(lid, sm_quarter(ptoday), {copy})
    except Exception as e:
        print(f"[CB-SM] copy refresh mark failed: {str(e)[:100]}", flush=True)
    return {"ok": True, "doc": sdoc, "line_id": line_id, "month": month, "slot": slot}

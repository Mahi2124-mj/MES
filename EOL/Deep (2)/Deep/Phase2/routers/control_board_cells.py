"""
routers/control_board_cells.py — auto-save of what users type / click in the
Control Board sheets that had no saving yet.  2026-11-12.

Operator: "control board wale document me sab me yeh kar de ki user agar koi
detail manually input kare wo auto save ho jaaye".

The 4M Change Control Sheet and the Operator Visualization Sheet keep their
own saving (control_board_4m.py).  These sheets use this store:
  track-record   Track Record Sheet            line + month (the sheet's own picks)
  defect-std     Defect Recording Sheet        line + month
  defect-rec     Defect Recording - Recliner   line + month
  annual-safety  Annual Safety Chart           line + year
  q-chart        Q Chart                       line + financial year (2026-27)
  5s-daily       5S Daily Check Sheet          line + month
  swct-monitor   Standard Work Monitoring      line + month (Sheet 13, 2026-11-19)
  swct-daily     Standard Work Daily (SWCT)    line + month, each process keyed apart
A cell is whatever the sheet keys it as (an input's id, or its position among
the sheet's inputs / editable text / click marks); the value is a string.
Values filled by MES (Red Bin, formulas, signatures) are never sent.

Every change also goes to mes_cb_doc_cell_log (old -> new, who, when), so a
cleared sheet can always be recovered.

GET /api/control-board/cells?doc=&line_id=&period=
PUT /api/control-board/cells {doc, line_id, period, changes:{key: value}, dates:{key: day}}

2026-11-13 (operator): "control board document me kisi bhi sheet me agar koi
bhi data automatic aa raha hai usko freeze kar de ... manual input hai toh wo
today ke liye hi editable ho, back date me wo bhi editable nahi hona chahiye".
"Today" is the PRODUCTION day of the line: from its first shift start (08:30)
to the next one, so the night shift still fills its own date after midnight.
  * the period (month / year / FY) must contain today;
  * a day cell (dates[key] = YYYY-MM-DD) only for today, a weekly box
    (W:<from>:<to>) only in its week, other fields (period level) any day;
  * a value saved on an earlier day can no longer be changed (all keys);
  * no Clear: it would wipe earlier days.
The sheet sends the day of each key (keys are positional, so only the sheet
knows it); the "saved on an earlier day" rule stands on the server alone.

2026-12-01 (operator: "Safety chart night shift end par hi fill hona chahiye, day shift me nahi;
agar OT chalta hai toh OT end pe 5 min pahle open ho jaye fill karne ke liye"): the Annual Safety
Chart's box of the production day opens only 5 min before the night (last) shift ends - or, when OT
is assigned for that shift (mes_lines.ot_active_shift), at 06:15 (operator, same day: "OT me 6:15 pe
open kar de") - and stays open until the production day ends (08:30).  Admin is not held (as before).
GET returns opens_at / opens_in / opens_text for the sheet's lock; PUT refuses earlier (409).

2026-12-09 (operator: "track record sheet me jis date pe target se above aata hai us dot par click karoon
to comment box open ho jaye jisme loss reason likh sakoon ... wo comment us dot ke upar visible rahe";
edit window "That day + next day"): the Track Record Sheet's loss reason of a day is stored here as
key "#<A|B>-RSN-<day>" (the sheet keys it so; the period is the sheet's month).  It may be written or
changed on that production day and the next one, admin on any day up to today; a rejected week is open
again as for the other boxes.  Not bound by the period-contains-today rule, so the reason of the 30th /
31st can still be written on the 1st.  Every change is logged like any cell.
2026-12-18 (operator: "comment box par close time limit nahi chahiye, wo always open rahe, user kabhi bhi
comment add kar sakta hai poore month me"): the loss reason of ANY day of the running month (up to today) can be
written or changed at any time; the day before today stays open too, so the last day of a month can still be
written on the 1st.  Earlier months stay closed (admin and a rejected week as before).
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code

# 2026-11-20: refresh the Historical copy right after a save (routers/cb_history.py)
from routers.cb_history import refresh_after
_HIST_SHEET = {"track-record": "track", "track-record-inr": "track", "defect-std": "defect", "defect-rec": "defect",
               "oits": "oits"}     # 2026-12-23: OITS - the copy is kept only once every issue of the month is closed

router = APIRouter(prefix="/api/control-board", tags=["control-board"])

DOCS = {
    "track-record": r"^\d{4}-(0[1-9]|1[0-2])$",
    # 2026-12-23: the INR sheet of a two-model line (routers/track_record.SPLIT_LINES, YWD_SS)
    "track-record-inr": r"^\d{4}-(0[1-9]|1[0-2])$",
    "defect-std": r"^\d{4}-(0[1-9]|1[0-2])$",
    "defect-rec": r"^\d{4}-(0[1-9]|1[0-2])$",
    "annual-safety": r"^\d{4}$",
    "q-chart": r"^\d{4}-\d{2}$",
    "5s-daily": r"^\d{4}-(0[1-9]|1[0-2])$",
    # 2026-11-19 (operator): Sheet 13 — the two SWCT formats
    "swct-monitor": r"^\d{4}-(0[1-9]|1[0-2])$",
    "swct-daily": r"^\d{4}-(0[1-9]|1[0-2])$",
    # 2026-12-11 (operator): Skill Matrix — one sheet per line per financial year ("2026-27")
    # 2026-12-23: + Sheet 2 of a two-crew line ("2026-27-2", SM_TWO_ZONES)
    "skill-matrix": r"^\d{4}-\d{2}(-2)?$",
    # 2026-12-23 (operator): OITS - Open Issues Tracking Sheet, one per line per month
    "oits": r"^\d{4}-(0[1-9]|1[0-2])$",
}
# 2026-12-11 (operator: skill levels are upgraded during the year) — the line leader may change any box of these
# sheets while their period is open; the "entered on an earlier day" lock does not apply.  Every change is logged.
FREE_EDIT_DOCS = {"skill-matrix", "oits"}      # 2026-12-23: + OITS (action / countermeasure / status filled later)
SM_DOC = "skill-matrix"
# 2026-12-16 (operator: "loop Pipe zone me skill matrix teeno lines ki common hai toh line name me teeno line ka name aana
# chahiye"; chose one sheet for all three): the lines of these zones share ONE Skill Matrix, kept on the zone's first
# line by line code (LOOP_PIPE_1, where it was already filled).  Every line of the zone reads, saves, signs and copies
# that one (sm_home here, in cb_approval and cb_history); the sheet's DEPT/ LINE box shows all the names (install_sheets).
SM_SHARED_ZONES = ("LOOP_PIPE",)
# 2026-12-23 (operator: "2 shift hai toh 2 skill matrix banegi ek line ki … jab skill matrix button pe click kare toh current
# shift ki open ho and us button pe tap kare to dusri wali shift ki open ho jaye"; chose "by crew" — the crews swap A / B
# every week — and Seat Slider, Recliner, Sub Assembly only): a line of these zones has TWO Skill Matrices per financial
# year, one per crew: Sheet 1 = period "2026-27" (the sheet as it was), Sheet 2 = "2026-27-2".  Which crew is on which
# shift this week comes from Shift Allocation (sm_sheets_info); nothing is stored about it.  Signs of Sheet 2 are doc
# "skill-matrix-2" (cb_approval), its 3-month copies sheet "skill2" (cb_history).
SM_TWO_ZONES = ("SEAT_SLIDER", "RECLINER", "SUB_ASSEMBLY")
# 2026-12-23 (operator: "dept/line me slider and recliner zone me baki sabhi line ka name bhi show hona chahiye yra ko
# chhodkar uski alag hi rahegi … sabse pahle usi line ka name rahe jis line ki wo skill matrix hai"): the DEPT/ LINE box
# of these zones' sheets names the line first, then the zone's other lines; a YRA line names only itself.
SM_NAMES_ZONES = ("SEAT_SLIDER", "RECLINER")
SM_OWN_ONLY = ("YRA",)
# a longer value for these sheets: the Skill Matrix operator photo (112 x 128 px JPEG as data, ~6-15 KB)
MAX_VALUE_DOC = {"skill-matrix": 16000}
KEY_RE = re.compile(r"^[#A-Za-z0-9_.:-]{1,80}$")
MAX_KEYS = 600
MAX_VALUE = 2000
TRACK_DOC = "track-record"
TRACK_DOCS = (TRACK_DOC, "track-record-inr")     # 2026-12-23: + the INR sheet (loss reasons the same)
RSN_RE = re.compile(r"^#([AB])-RSN-(\d{1,2})$")     # 2026-12-09: Track Record loss reason of a shift / day
RSN_MAX = 200
_ready = False


def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    cur.execute("""SELECT count(*) AS n FROM pg_class
                    WHERE relname IN ('mes_cb_doc_cell', 'mes_cb_doc_cell_log') AND relkind = 'r'""")
    if int((cur.fetchone() or {}).get("n") or 0) < 2:
        with get_conn() as c2:                      # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_doc_cell (
                    doc        VARCHAR(20) NOT NULL,
                    line_id    INTEGER     NOT NULL,
                    period     VARCHAR(10) NOT NULL,
                    cell_key   VARCHAR(80) NOT NULL,
                    value      TEXT        NOT NULL DEFAULT '',
                    updated_by VARCHAR(100),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (doc, line_id, period, cell_key))""")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_doc_cell_log (
                    id         BIGSERIAL PRIMARY KEY,
                    doc        VARCHAR(20) NOT NULL,
                    line_id    INTEGER     NOT NULL,
                    period     VARCHAR(10) NOT NULL,
                    cell_key   VARCHAR(80) NOT NULL,
                    old_value  TEXT,
                    new_value  TEXT,
                    changed_by VARCHAR(100),
                    changed_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
            k.execute("CREATE INDEX IF NOT EXISTS ix_cb_doc_cell_log_scope ON mes_cb_doc_cell_log (doc, line_id, period, changed_at)")
    _ready = True


def _check(doc: str, period: str) -> None:
    if doc not in DOCS:
        raise HTTPException(400, "unknown sheet")
    if not re.match(DOCS[doc], period or ""):
        raise HTTPException(400, "bad period for this sheet")


def _check_line(user, line_id: int) -> None:
    if (user or {}).get("role") == "admin":
        return
    from routers.lines import list_lines
    ok = {int(l["id"]) for l in (list_lines(plant_id=None, user=user) or [])}
    if line_id not in ok:
        raise HTTPException(403, "This line is not assigned to your login")


def is_admin(user) -> bool:
    """2026-11-13 (operator: "control board ke jitne bhi documents hai unko edit
    karne ki permission admin ko toh de"): the admin login may edit any day.
    2026-11-14 (operator: "future date ka data bhi fill ho raha hai"): any day up
    to today — a future day is locked for every login, admin included."""
    return (user or {}).get("role") == "admin"


# 2026-12-05 (operator: "q chart ko quality incharge ki id pe show kar … yeh user q chart ko daily fill karega
# aur production side pe reflect hogi; production users fill nahi kar sakte"): the Q Chart is filled by the
# Quality in-charge only; production and everyone else see it read-only.  Admin may still correct it.
QCHART_DOC = "q-chart"
QCHART_FILL_ROLES = {"quality_incharge"}
QCHART_RO = "Q Chart: filled by the Quality in-charge (view only)"


def fill_day(doc: str, today: date) -> date:
    """The day whose boxes are open.  2026-12-05 (operator: "q chart me previous date ki filling hoti hai,
    aaj ki date ki kal fill hogi"): the Q Chart is filled for the PREVIOUS production day; every other
    sheet for today."""
    return today - timedelta(days=1) if doc == QCHART_DOC else today


def can_fill(user, doc: str) -> bool:
    if doc != QCHART_DOC:
        return True
    return is_admin(user) or (user or {}).get("role") in QCHART_FILL_ROLES


def _who(user) -> str:
    return str((user or {}).get("username") or (user or {}).get("id") or "user")[:100]


def _now() -> datetime:
    return datetime.now()


def prod_day_fn(cur, line_id: int):
    """ts -> production date of the line: the day of its most recent A / B / C
    shift start (08:30 here), so 02:00 belongs to the day before."""
    cur.execute("""SELECT start_time FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name IN ('A', 'B', 'C') AND start_time IS NOT NULL""",
                (line_id,))
    starts = [r["start_time"] for r in cur.fetchall()]
    first = min(starts) if starts else None

    def f(ts) -> date:
        if ts is None:
            ts = _now()
        if getattr(ts, "tzinfo", None) is not None:
            ts = ts.astimezone().replace(tzinfo=None)
        if first is not None and ts.time() < first:
            return ts.date() - timedelta(days=1)
        return ts.date()
    f.first = first
    return f


# ── 2026-12-01: the Safety Chart opens at the end of the night shift ──────────
SAFETY_DOC = "annual-safety"
SAFETY_LEAD_MIN = 5          # opens this many minutes before the night shift ends
SAFETY_OT_OPEN = time(6, 15)  # with OT assigned for the night shift: opens at 06:15 (operator)


def _mins(t) -> int:
    return t.hour * 60 + t.minute


# 2026-12-04 (operator: "Safety chart me red/green input ko night shift end ke baad morning 9:00 am tak
# open rakhna hai ... aaj ki date ka input mai kal morning 9:00 am tak fill kar sakoon") — a Safety Chart
# day box stays open until 09:00 the next morning, not until the production day ends (08:30).  Only the
# Safety Chart: its "today", the earlier-day check and the day an entry counts for use a day that runs
# to SAFETY_CLOSE; every other sheet keeps 08:30.
SAFETY_CLOSE = time(9, 0)


def doc_day_fn(cur, line_id: int, doc: str):
    """ts -> the day a cell entry belongs to on this sheet: the production day (prod_day_fn), except the
    Safety Chart, whose day ends at SAFETY_CLOSE (the minutes between the first shift start and 09:00
    still count for the day before)."""
    f = prod_day_fn(cur, line_id)
    first = getattr(f, "first", None)
    if doc != SAFETY_DOC or first is None:
        return f
    grace = timedelta(minutes=max(0, _mins(SAFETY_CLOSE) - _mins(first)))

    def g(ts) -> date:
        return f((_now() if ts is None else ts) - grace)
    return g


def _ot_armed(cur, line_id: int) -> str:
    cur.execute("SELECT ot_active_shift FROM mes_lines WHERE id = %s", (line_id,))
    r = cur.fetchone() or {}
    return str(r.get("ot_active_shift") or "").strip().upper()


def safety_opens(cur, line_id: int, day: date):
    """(opens_at, text) for the Safety Chart box of production day `day`: SAFETY_LEAD_MIN before the
    last shift of the day ends (the night shift), or at SAFETY_OT_OPEN when OT is assigned for it.
    (None, "") when the line has no shift timings (no hold, as before)."""
    cur.execute("""SELECT shift_name, start_time, end_time FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name IN ('A', 'B', 'C')
                      AND start_time IS NOT NULL AND end_time IS NOT NULL""", (line_id,))
    rows = cur.fetchall()
    if not rows:
        return None, ""
    first = min(r["start_time"] for r in rows)

    def at(d, t):                       # a clock time inside production day d (after midnight = next date)
        x = datetime.combine(d, t)
        return x + timedelta(days=1) if t < first else x
    spans = []
    for r in rows:
        st = at(day, r["start_time"])
        dur = (_mins(r["end_time"]) - _mins(r["start_time"])) % 1440 or 1440
        spans.append((st + timedelta(minutes=dur), r))
    end, last = max(spans, key=lambda x: x[0])
    name = "night shift" if last["shift_name"] == "B" else f"shift {last['shift_name']}"
    if _ot_armed(cur, line_id) == last["shift_name"]:
        opens = max(at(day, SAFETY_OT_OPEN), end - timedelta(minutes=SAFETY_LEAD_MIN))
        return opens, f"Opens at {opens:%H:%M}: {name} OT assigned"
    opens = end - timedelta(minutes=SAFETY_LEAD_MIN)
    return opens, f"Opens at {opens:%H:%M}: {SAFETY_LEAD_MIN} min before the {name} ends ({end:%H:%M})"


def sm_home(cur, line_id: int) -> int:
    """The line whose Skill Matrix line_id uses: itself, or the first line (by line code) of a shared zone."""
    cur.execute("""SELECT l2.id FROM mes_lines l JOIN mes_zones z ON z.id = l.zone_id
                     JOIN mes_lines l2 ON l2.zone_id = l.zone_id
                    WHERE l.id = %s AND upper(z.zone_name) = ANY(%s)
                    ORDER BY l2.line_code NULLS LAST, l2.id LIMIT 1""", (line_id, list(SM_SHARED_ZONES)))
    r = cur.fetchone()
    return int(r["id"]) if r else line_id


def sm_fy(period: str) -> str:
    """2026-12-23: the financial year of a Skill Matrix period ("2026-27" / Sheet 2 "2026-27-2")."""
    return str(period or "")[:7]


def sm_sheet_no(period: str) -> int:
    return 2 if str(period or "").endswith("-2") else 1


def _sm_zone(cur, line_id: int) -> dict:
    cur.execute("""SELECT l.id, l.line_name, l.zone_id, l.plant_id, upper(COALESCE(z.zone_name, '')) AS zone
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id WHERE l.id = %s""", (line_id,))
    return cur.fetchone() or {}


def sm_two(cur, line_id: int) -> bool:
    """2026-12-23: does this line have two Skill Matrices (one per crew)?"""
    return _sm_zone(cur, line_id).get("zone") in SM_TWO_ZONES


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(s or "").upper())]


def sm_line_names(cur, line_id: int) -> list:
    """2026-12-23: the names of the Skill Matrix's DEPT/ LINE box — the line first, then (Seat Slider / Recliner) the
    zone's other active lines of the same plant, YRA lines left out; a YRA line has only its own name."""
    me = _sm_zone(cur, line_id)
    own = str(me.get("line_name") or "")
    if me.get("zone") not in SM_NAMES_ZONES or own.upper().startswith(SM_OWN_ONLY):
        return [own] if own else []
    cur.execute("""SELECT line_name FROM mes_lines
                    WHERE zone_id = %s AND id <> %s AND COALESCE(is_active, TRUE)
                      AND plant_id IS NOT DISTINCT FROM %s""", (me.get("zone_id"), line_id, me.get("plant_id")))
    others = sorted({str(r["line_name"]) for r in cur.fetchall()
                     if r["line_name"] and not str(r["line_name"]).upper().startswith(SM_OWN_ONLY)}, key=_natural)
    return [own] + others


def _sm_on_sheet(vals: list, name: str, codes: list) -> bool:
    """Is this operator on the sheet?  The same match as the new-operator alert: the name, "NAME (", or "(code)"."""
    return any(v == name or v.startswith(name + " (") or any(f"({c})" in v for c in codes) for v in vals)


def _sm_vals(cur, line_id: int, period: str) -> list:
    return [_up(v) for v in read_cells(cur, SM_DOC, line_id, period).values()
            if v and len(v) < 300 and not str(v).startswith(("{", "data:"))]


def _shift_now(cur, line_id: int, now: datetime):
    """(production day, "A" / "B") of the shift running now; between shifts the one that ended last; (day, None) when the
    line has no A / B timing."""
    cur.execute("""SELECT shift_name, start_time, end_time, crosses_midnight FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name IN ('A', 'B')""", (line_id,))
    last = None
    for r in cur.fetchall():
        if r["start_time"] is None or r["end_time"] is None:
            continue
        for d in (now.date(), now.date() - timedelta(days=1)):
            st = datetime.combine(d, r["start_time"])
            en = datetime.combine(d, r["end_time"]) + timedelta(days=1 if r["crosses_midnight"] else 0)
            if st <= now < en:
                return d, r["shift_name"]
            if en <= now and (last is None or en > last[0]):
                last = (en, d, r["shift_name"])
    if last:
        return last[1], last[2]
    return prod_day_fn(cur, line_id)(now), None


def sm_sheets_info(cur, line_id: int, now: Optional[datetime] = None) -> dict:
    """2026-12-23: the line's Skill Matrix sheets and which one belongs to the crew on shift now.
    The crews swap A / B every week, so each sheet's shift is worked out afresh: this week's Shift Allocation of the line
    (a shift with nothing allocated yet this week = the other shift's crew of last week); the sheet whose operators are
    more of a crew is that crew's.  Nothing matched (new / empty sheets) = Sheet 1 is the crew on shift now."""
    now = now or _now()
    home = sm_home(cur, line_id)
    pday, shift = _shift_now(cur, line_id, now)
    out = {"line_id": line_id, "two": sm_two(cur, home), "names": sm_line_names(cur, line_id), "fy": _fy(pday),
           "today": pday.isoformat(), "shift_now": shift, "sheet_now": 1, "sheets": {}}
    if not out["two"]:
        return out
    wk0 = pday - timedelta(days=pday.weekday())
    cur.execute("""SELECT trim(a.shift_name) AS s, a.shift_date AS d, a.operator_id AS id,
                          o.full_name, o.employee_id, o.badge_code
                     FROM mes_manpower_allocations a JOIN mes_operators o ON o.id = a.operator_id
                    WHERE a.line_id = %s AND a.removed_at IS NULL AND a.shift_date BETWEEN %s AND %s""",
                (home, wk0 - timedelta(days=7), pday))
    this, prev = {"A": {}, "B": {}}, {"A": {}, "B": {}}
    for r in cur.fetchall():
        if r["s"] not in ("A", "B"):
            continue
        codes = [_up(c) for c in (r.get("employee_id"), r.get("badge_code")) if _up(c)]
        (this if r["d"] >= wk0 else prev)[r["s"]][int(r["id"])] = (_up(r["full_name"]), codes)
    crew = {s: this[s] or prev["B" if s == "A" else "A"] for s in ("A", "B")}
    v1, v2 = _sm_vals(cur, home, out["fy"]), _sm_vals(cur, home, out["fy"] + "-2")
    sc = {(n, s): sum(1 for nm, cs in crew[s].values() if _sm_on_sheet(vals, nm, cs))
          for n, vals in ((1, v1), (2, v2)) for s in ("A", "B")}
    x, y = sc[(1, "A")] + sc[(2, "B")], sc[(1, "B")] + sc[(2, "A")]
    s1 = "A" if x > y else "B" if y > x else (shift or "A")
    s2 = "B" if s1 == "A" else "A"
    out["sheets"] = {"1": {"shift": s1, "on_crew": sc[(1, s1)]}, "2": {"shift": s2, "on_crew": sc[(2, s2)]}}
    out["sheet_now"] = 2 if shift == s2 else 1
    return out


def _fy(d: date) -> str:
    y0 = d.year if d.month >= 4 else d.year - 1
    return f"{y0}-{(y0 + 1) % 100:02d}"


def period_has(doc: str, period: str, d: date) -> bool:
    """Does the sheet's period (month / year / financial year) contain day d?"""
    if doc == "annual-safety":
        return period == str(d.year)
    if doc in ("q-chart", "skill-matrix"):
        return str(period or "")[:7] == _fy(d)       # 2026-12-23: Skill Matrix Sheet 2 = "2026-27-2"
    return period == d.strftime("%Y-%m")


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEK_RE = re.compile(r"^W:(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})$")


def _dmy(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def entered(v: Optional[str]) -> bool:
    """Does the saved value hold an entry?  Empty, or a click mark put back to
    blank (Safety Chart day box: state "blank"), is no entry (2026-11-14: a box
    clicked and cleared on an earlier day must not lock its own day)."""
    s = (v or "").strip()
    if not s:
        return False
    if s.startswith("{"):
        try:
            o = json.loads(s)
        except ValueError:
            return True
        if isinstance(o, dict) and o.get("s") == "blank":
            return False
    return True


def read_cells(cur, doc: str, line_id: int, period: str) -> Dict[str, str]:
    _ensure(cur)
    cur.execute("""SELECT cell_key, value FROM mes_cb_doc_cell
                    WHERE doc = %s AND line_id = %s AND period = %s""", (doc, line_id, period))
    return {r["cell_key"]: r["value"] for r in cur.fetchall()}


def _reopen(cur, doc: str, line_id: int, period: str) -> list:
    """2026-11-28 (operator: a rejected sheet goes back for correction): the REJECTED weeks of this
    sheet / line / month (cb_approval) — their day boxes may be filled again until it is sent again."""
    if not re.match(r"^\d{4}-\d{2}$", str(period or "")):
        return []
    try:
        from routers.cb_approval import reopen_ranges, CELL_DOCS
    except Exception:
        return []
    if doc not in CELL_DOCS:
        return []
    return [(a.isoformat(), b.isoformat()) for a, b in reopen_ranges(cur, doc, line_id, period)]


# ── 2026-12-07 (operator): 5S Daily Check Sheet header + daily sign ──────────────────────────────────
# "zone me zone ka name by default fill kar de … sub zone ki jagah line … sub zone leader me line leader
# ka name, 2 leader hote hai 1 line par toh dono ke name '/' ke sath … checked by me leader ke sign aayenge".
#   zone_name / line_name : the line's zone and name;
#   leaders               : the line's regular leaders — the two with the most shifts in Shift Allocation over
#                           the 30 days to the month end (or today), at least 3 shifts each (a relief leader
#                           with one or two shifts is left out); joined with " / " by the sheet;
#   days                  : {day: leader id} for every day with a tick / cross saved — the leader allocated
#                           to the shift in which that day's first mark was saved (A from the A start to the
#                           B start, else B), or the day's other allocated leader when that shift has none;
#   signs                 : {leader id: {name, image}} (Employee Master signature, data URL only).
FIVES_DOC = "5s-daily"


def _fives_mark(v: Optional[str]) -> bool:
    s = (v or "").strip()
    if not s.startswith("{"):
        return False
    try:
        o = json.loads(s)
    except ValueError:
        return False
    return isinstance(o, dict) and (o.get("t") or "").strip() in ("\u2713", "\u2715")


def fives_info(cur, line_id: int, period: str, rows: list, pday) -> dict:
    out = {"zone_name": "", "line_name": "", "leaders": [], "days": {}, "signs": {}}
    try:
        cur.execute("""SELECT l.line_name, z.zone_name FROM mes_lines l
                         LEFT JOIN mes_zones z ON z.id = l.zone_id WHERE l.id = %s""", (line_id,))
        r = cur.fetchone() or {}
        out["line_name"] = r.get("line_name") or ""
        out["zone_name"] = (r.get("zone_name") or "").replace("_", " ").upper()
        y, m = int(period[:4]), int(period[5:7])
        d0 = date(y, m, 1)
        d1 = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
        ref = min(d1, pday(None))
        w0 = min(d0, ref - timedelta(days=30))
        cur.execute("""SELECT sa.shift_date, sa.shift_name, sa.leader_id, a.username
                         FROM mes_leader_shift_alloc sa JOIN mes_admin a ON a.id = sa.leader_id
                        WHERE sa.line_id = %s AND sa.shift_date BETWEEN %s AND %s""", (line_id, w0, d1))
        allw = cur.fetchall()
        alloc = [a for a in allw if d0 <= a["shift_date"] <= d1]
        count, last, names = {}, {}, {}
        for a in allw:
            if not (ref - timedelta(days=30) <= a["shift_date"] <= ref):
                continue
            k = str(a["leader_id"])
            count[k] = count.get(k, 0) + 1
            last[k] = max(last.get(k, a["shift_date"]), a["shift_date"])
            names[k] = sheet_name(a["username"]).upper()
        order = sorted(count, key=lambda k: (-count[k], -last[k].toordinal()))
        regular = [k for k in order if count[k] >= 3][:2] or order[:1]
        out["leaders"] = [names[k] for k in regular if names[k]]
        # the day of each saved mark and when that day's first mark was saved
        first = {}
        for r in rows:
            if not str(r["cell_key"]).startswith("k") or not _fives_mark(r.get("value")):
                continue
            ts = r["updated_at"]
            d = pday(ts)
            if d0 <= d <= d1 and (d not in first or ts < first[d]):
                first[d] = ts
        if not first:
            return out
        cur.execute("""SELECT shift_name, start_time FROM mes_shift_configs
                        WHERE line_id = %s AND shift_name IN ('A', 'B') AND start_time IS NOT NULL""", (line_id,))
        st = {x["shift_name"]: x["start_time"] for x in cur.fetchall()}
        by_day = {}
        for a in alloc:
            by_day.setdefault(a["shift_date"], {})[a["shift_name"]] = str(a["leader_id"])
        want = set()
        for d, ts in first.items():
            t = ts.astimezone().replace(tzinfo=None).time() if getattr(ts, "tzinfo", None) else ts.time()
            sh = "A" if st.get("A") and st.get("B") and st["A"] <= t < st["B"] else "B"
            day = by_day.get(d, {})
            lid = day.get(sh) or day.get("A") or day.get("B")
            if lid:
                out["days"][str(d.day)] = lid
                want.add(lid)
        if want:
            cur.execute("""SELECT a.id, a.username, lm.signature_image FROM mes_admin a
                             LEFT JOIN mes_leader_meta lm ON lm.admin_id = a.id
                            WHERE a.id = ANY(%s)""", ([int(x) for x in want],))
            for x in cur.fetchall():
                img = x.get("signature_image") or ""
                out["signs"][str(x["id"])] = {"name": sheet_name(x["username"]).upper(),
                                              "image": img if str(img).startswith("data:image/") else None}
    except Exception as e:                      # the sheet works without it
        print(f"[CB-CELLS] 5S info skipped: {str(e)[:120]}", flush=True)
    return out


# ── 2026-12-25 (operator): SWCT Daily Check Sheet - operator name + leader sign by MES ───────────────────────────
# "Jo process hai unko master se pick kar jisse operator name auto add ho jaye and verified by pe leader ke sign bhi
# auto and round rec mag welding ko single hi rakhna st#1, st#2 alg alg mat karna" (chose: the SWCT's own processes,
# each linked to its master processes in Standard Data -> SWCT; the shift that checked it).  For every SWCT process
# with master links (routers/swct_std.py, data.processes[i].masters; entry key = the SWCT's daily prefix + its number):
#   labels  the names of its masters on this line ("Projection Welding + Round Rec MAG Welding": ST#1 + ST#2 = one)
#   days    per day of the month: the shift in which that process's first tick of the day was saved (A from the A
#           start to the B start, else B; today without a tick yet = the running shift) -> the operators allocated to
#           those masters in that shift (Shift Allocation; the other shift's when that shift has no allocation at all
#           that day) and that shift's line leader (Leader Allocation, else the other shift's, as on the 5S sheet).
#   signs   the leaders' uploaded signature (else the name).
# Display only: nothing is written; a day without a name stays as the leader typed it.
SWCT_DAY_DOC = "swct-daily"
_SW_TICK = re.compile(r"^#([^-]{1,40})-r\d{1,3}-d(\d{1,2})$")


def _sw_mark(v: Optional[str]) -> bool:
    s = (v or "").strip()
    if s.startswith("{"):
        try:
            o = json.loads(s)
        except ValueError:
            return False
        s = (o.get("t") or "").strip() if isinstance(o, dict) else ""
    return s in ("\u2713", "\u2717", "\u2715")


def swct_daily_info(cur, line_id: int, period: str, rows: list, pday) -> Optional[dict]:
    try:
        from routers.swct_std import master_key, master_name
        cur.execute("SAVEPOINT _swinfo")
        cur.execute("SELECT to_regclass('mes_swct') AS t")
        if not (cur.fetchone() or {}).get("t"):
            cur.execute("RELEASE SAVEPOINT _swinfo")
            return None
        cur.execute("SELECT id, daily_prefix, data FROM mes_swct WHERE COALESCE(daily_prefix, '') <> ''")
        sws = cur.fetchall()
        # the line's SWCT now + the ones it had (log) + any whose entries are in this month (an old sheet in Historical)
        cur.execute("""SELECT g.swct_id FROM mes_swct_line l JOIN mes_swct_group g ON g.id = l.group_id AND g.deleted_at IS NULL
                        WHERE l.line_id = %s
                       UNION SELECT swct_id FROM mes_swct_line_log WHERE line_id = %s""", (line_id, line_id))
        mine = {r["swct_id"] for r in cur.fetchall()}
        used = {m.group(1) for m in (_SW_TICK.match(str(r["cell_key"])) for r in rows) if m}
        links = {}
        for r in sws:
            pre = r["daily_prefix"]
            if r["id"] not in mine and not any(k.startswith(pre) and k[len(pre):].isdigit() for k in used):
                continue
            data = r["data"] if isinstance(r["data"], dict) else json.loads(r["data"] or "{}")
            for n, p in enumerate(data.get("processes") or [], 1):
                ms = [m for m in (p.get("masters") or []) if isinstance(m, str) and m] if isinstance(p, dict) else []
                if ms:
                    links[f"{r['daily_prefix']}{n}"] = ms
        if not links:
            cur.execute("RELEASE SAVEPOINT _swinfo")
            return None
        cur.execute("""SELECT id, process_name, is_active FROM mes_processes WHERE line_id = %s
                        ORDER BY display_order NULLS LAST, id""", (line_id,))
        pids, label = {}, {}                        # master key -> process ids (hidden ones too: old allocations)
        for r in cur.fetchall():
            k = master_key(r["process_name"])
            pids.setdefault(k, []).append(r["id"])
            if r["is_active"] and k not in label:     # a master the line has now (its first active column's name)
                label[k] = master_name(r["process_name"])
        out = {"labels": {}, "days": {}, "signs": {}}
        procs = {}
        for pk, ms in links.items():
            have = [m for m in ms if m in label]
            if not have:
                continue
            out["labels"][pk] = " + ".join(label[m] for m in have)
            procs[pk] = [i for m in have for i in pids[m]]
        if not procs:
            cur.execute("RELEASE SAVEPOINT _swinfo")
            return out
        y, mo = int(period[:4]), int(period[5:7])
        d0 = date(y, mo, 1)
        d1 = date(y + (mo == 12), mo % 12 + 1, 1) - timedelta(days=1)
        cur.execute("""SELECT shift_name, start_time FROM mes_shift_configs
                        WHERE line_id = %s AND shift_name IN ('A', 'B') AND start_time IS NOT NULL""", (line_id,))
        st = {x["shift_name"]: x["start_time"] for x in cur.fetchall()}

        def shift_of(ts) -> str:
            if getattr(ts, "tzinfo", None) is not None:
                ts = ts.astimezone().replace(tzinfo=None)
            t = ts.time()
            return "A" if st.get("A") and st.get("B") and st["A"] <= t < st["B"] else "B"
        first = {}                                  # (process key, day) -> first tick
        for r in rows:
            m = _SW_TICK.match(str(r["cell_key"]))
            if not m or m.group(1) not in procs or not _sw_mark(r.get("value")):
                continue
            k = (m.group(1), int(m.group(2)))
            if k not in first or r["updated_at"] < first[k]:
                first[k] = r["updated_at"]
        want = {k: shift_of(ts) for k, ts in first.items()}
        today = pday(None)
        if d0 <= today <= d1:
            now_sh = shift_of(_now())
            for pk in procs:
                want.setdefault((pk, today.day), now_sh)
        want = {k: v for k, v in want.items() if 1 <= k[1] <= d1.day}
        if not want:
            cur.execute("RELEASE SAVEPOINT _swinfo")
            return out
        cur.execute("""SELECT a.shift_date, a.shift_name, a.process_id, o.full_name
                         FROM mes_manpower_allocations a JOIN mes_operators o ON o.id = a.operator_id
                        WHERE a.line_id = %s AND a.shift_date BETWEEN %s AND %s AND a.removed_at IS NULL
                        ORDER BY a.allocated_at, a.id""", (line_id, d0, d1))
        alloc, staffed = {}, set()
        for r in cur.fetchall():
            nm = re.sub(r"\s+", " ", str(r["full_name"] or "")).strip().upper()
            staffed.add((r["shift_date"], r["shift_name"]))
            if nm:
                alloc.setdefault((r["shift_date"], r["shift_name"], r["process_id"]), []).append(nm)
        cur.execute("""SELECT shift_date, shift_name, leader_id FROM mes_leader_shift_alloc
                        WHERE line_id = %s AND shift_date BETWEEN %s AND %s""", (line_id, d0, d1))
        lead = {(r["shift_date"], r["shift_name"]): str(r["leader_id"]) for r in cur.fetchall()}
        need = set()
        for (pk, dn), sh in want.items():
            dd = date(y, mo, dn)
            other = "B" if sh == "A" else "A"
            osh = sh if (dd, sh) in staffed or (dd, other) not in staffed else other
            names = []
            for pid in procs[pk]:
                for nm in alloc.get((dd, osh, pid), []):
                    if nm not in names:
                        names.append(nm)
            lid = lead.get((dd, sh)) or lead.get((dd, other))
            e = {"sh": sh}
            if names:
                e["op"] = " / ".join(names)
            if lid:
                e["lid"] = lid
                need.add(lid)
            if len(e) > 1:
                out["days"].setdefault(pk, {})[str(dn)] = e
        if need:
            cur.execute("""SELECT a.id, a.username, lm.signature_image FROM mes_admin a
                             LEFT JOIN mes_leader_meta lm ON lm.admin_id = a.id
                            WHERE a.id = ANY(%s)""", ([int(x) for x in need],))
            for x in cur.fetchall():
                img = x.get("signature_image") or ""
                out["signs"][str(x["id"])] = {"name": sheet_name(x["username"]).upper(),
                                              "image": img if str(img).startswith("data:image/") else None}
        cur.execute("RELEASE SAVEPOINT _swinfo")
        return out
    except Exception as e:                      # the sheet works without it (names typed as before)
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _swinfo")
        except Exception:
            pass
        print(f"[CB-CELLS] SWCT daily info skipped: {str(e)[:160]}", flush=True)
        return None


# ── 2026-12-07 (operator): Q Chart green by default ─────────────────────────────────────────────────
# "q chart me by default green input rehna chahiye … kisi day ko change karna hoga toh user change kar lega …
# working calendar ko follow kar, holiday ke din blank … 1 dec se".  The sheet shows every day from
# Q_DEFAULT_FROM to the day being filled (the previous production day) green unless something is saved for
# it; days the working calendar marks off (holiday, shutdown, Sunday unless a Sunday working) stay blank.
# Nothing is written: a saved value (any colour, or blank) always wins.
Q_DEFAULT_FROM = date(2026, 12, 1)


def q_default_info(cur, period: str, fill: date) -> dict:
    out = {"q_from": None, "q_to": None, "q_off": []}
    try:
        y0 = int(str(period)[:4])
        a = max(date(y0, 4, 1), Q_DEFAULT_FROM)
        b = min(date(y0 + 1, 3, 31), fill)
        if a > b:
            return out
        from routers.working_calendar import day_status
        off, d = [], a
        cur.execute("SAVEPOINT _qdef")
        while d <= b:
            if not day_status(cur, d)["working"]:
                off.append(d.isoformat())
            d += timedelta(days=1)
        cur.execute("RELEASE SAVEPOINT _qdef")
        out.update(q_from=a.isoformat(), q_to=b.isoformat(), q_off=off)
    except Exception as e:                      # no default rather than a broken sheet
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _qdef")
        except Exception:
            pass
        print(f"[CB-CELLS] Q Chart default skipped: {str(e)[:120]}", flush=True)
        out = {"q_from": None, "q_to": None, "q_off": []}
    return out


# ── 2026-12-08 (operator): Safety Chart green by default ─────────────────────────────────────────────
# "Safety chart ko bhi auto fill kar de green, user change kar lega apne according, working calender se link kar
# de".  Like the Q Chart: every working day from S_DEFAULT_FROM shows green unless something is saved for it; off
# days by the working calendar stay blank.  The last day is the Safety day whose box is open: today's (the day
# that runs to 09:00) only once its night shift has ended (safety_opens), else yesterday.  Nothing is written.
S_DEFAULT_FROM = date(2026, 12, 1)


def safety_default_info(cur, line_id: int, period: str, pday) -> dict:
    out = {"s_from": None, "s_to": None, "s_off": []}
    try:
        y = int(str(period)[:4])
        cur_day = pday(None)
        opens, _t = safety_opens(cur, line_id, cur_day)
        last = cur_day if (opens is None or _now() >= opens) else cur_day - timedelta(days=1)
        a, b = max(date(y, 1, 1), S_DEFAULT_FROM), min(date(y, 12, 31), last)
        if a > b:
            return out
        from routers.working_calendar import day_status
        off, d = [], a
        cur.execute("SAVEPOINT _sdef")
        while d <= b:
            if not day_status(cur, d)["working"]:
                off.append(d.isoformat())
            d += timedelta(days=1)
        cur.execute("RELEASE SAVEPOINT _sdef")
        out.update(s_from=a.isoformat(), s_to=b.isoformat(), s_off=off)
    except Exception as e:                      # no default rather than a broken sheet
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _sdef")
        except Exception:
            pass
        print(f"[CB-CELLS] Safety default skipped: {str(e)[:120]}", flush=True)
        out = {"s_from": None, "s_to": None, "s_off": []}
    return out


@router.get("/cells")
def get_cells(doc: str = Query(...), line_id: int = Query(...), period: str = Query(...),
              user=Depends(get_current_user)):
    _check(doc, period)
    _check_line(user, line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        pday = doc_day_fn(cur, line_id, doc)       # 4-Dec: Safety Chart day runs to 09:00
        lid = sm_home(cur, line_id) if doc == SM_DOC else line_id      # 16-Dec: Loop Pipe = one Skill Matrix
        if doc == SM_DOC and sm_sheet_no(period) == 2 and not sm_two(cur, lid):
            raise HTTPException(400, "This line has one Skill Matrix")     # 23-Dec: Sheet 2 = two-crew zones only
        cur.execute("""SELECT cell_key, value, updated_at FROM mes_cb_doc_cell
                        WHERE doc = %s AND line_id = %s AND period = %s""", (doc, lid, period))
        rows = cur.fetchall()
        reopen = _reopen(cur, doc, lid, period)
        opens, opens_text = safety_opens(cur, line_id, pday(None)) if doc == SAFETY_DOC else (None, "")
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
        line_name = (cur.fetchone() or {}).get("line_name") or ""
        info = fives_info(cur, line_id, period, rows, pday) if doc == FIVES_DOC else None   # 7-Dec: 5S header + signs
        if doc == SWCT_DAY_DOC:                    # 25-Dec: SWCT Daily - master process names, operator + leader sign
            sw = swct_daily_info(cur, line_id, period, rows, pday)
            info = {"swct": sw} if sw else None
        if doc == QCHART_DOC:                      # 7-Dec: Q Chart green by default (working days from 01-12)
            info = q_default_info(cur, period, fill_day(doc, pday(None)))
        if doc == SAFETY_DOC:                      # 8-Dec: Safety Chart green by default (working days from 01-12)
            info = safety_default_info(cur, line_id, period, pday)
        oits_on = None
        if doc == OITS_DOC:                        # 23-Dec: OITS - an earlier month stays open while an issue is open
            cells0 = {r["cell_key"]: r["value"] for r in rows}
            oits_on = oits_open_of(cells0, period, pday(None))
            info = oits_info(cur, line_id, period, pday(None), cells0)
    cells = {r["cell_key"]: r["value"] for r in rows}
    fill = can_fill(user, doc)                 # 2026-12-05: Q Chart = Quality in-charge only
    # the production day each non-empty value was entered: earlier days are locked
    set_on = {r["cell_key"]: pday(r["updated_at"]).isoformat() for r in rows if entered(r["value"])} \
        if doc not in FREE_EDIT_DOCS else {}       # 11-Dec: Skill Matrix boxes stay open all year
    at = max((r["updated_at"] for r in rows), default=None)
    today = fill_day(doc, pday(None))            # 2026-12-05: Q Chart = the previous day
    return {"doc": doc, "line_id": line_id, "period": period, "cells": cells, "set": set_on,
            "today": today.isoformat(), "open": period_has(doc, period, today) if oits_on is None else oits_on,
            "admin": is_admin(user),
            "reopen": [list(x) for x in reopen],       # 28-Nov: rejected weeks, open again
            "can_edit": fill, "line_name": line_name, **({} if fill else {"ro_why": QCHART_RO}),
            # 2026-12-01: Safety Chart - today's box opens at the end of the night shift / its OT
            **({"opens_at": opens.isoformat(timespec="minutes"),
                "opens_in": max(0, int((opens - _now()).total_seconds())), "opens_text": opens_text}
               if opens is not None else {}),
            **({"info": info} if info is not None else {}),
            "updated_at": at.isoformat(timespec="seconds") if at else None}


class CellsBody(BaseModel):
    doc: str
    line_id: int
    period: str
    changes: Dict[str, Optional[str]] = {}
    dates: Dict[str, str] = {}   # key -> "YYYY-MM-DD" (day cell) / "W:from:to" (weekly box) / "" (period level)
    clear: bool = False          # no longer allowed (2026-11-13): it would wipe earlier days


def _sm_copy_month(fy: str) -> Optional[str]:
    """2026-12-12: the Skill Matrix 3-month copy a save on that financial year's sheet belongs to: the current revision
    (Apr / Jul / Oct / Jan) in the current year, the last one (Jan-Mar) of an earlier year, none for a later year."""
    t = date.today()
    cur_fy = _fy(t)
    if fy == cur_fy:
        return f"{t.year}-{(t.month - 1) // 3 * 3 + 1:02d}"
    return f"{int(fy[:4]) + 1}-01" if fy < cur_fy else None


def _hist_marks(kw, out) -> list:
    b = kw["body"]
    if b.doc in _HIST_SHEET:
        return [(b.line_id, b.period, {_HIST_SHEET[b.doc]})]
    if b.doc == SM_DOC:
        qm = _sm_copy_month(sm_fy(b.period))
        return [(b.line_id, qm, {"skill2" if sm_sheet_no(b.period) == 2 else "skill"})] if qm else []
    return []


@router.put("/cells")
@refresh_after(_hist_marks)
def put_cells(body: CellsBody, user=Depends(get_current_user)):
    _check(body.doc, body.period)
    _check_line(user, body.line_id)
    if not can_fill(user, body.doc):
        raise HTTPException(403, QCHART_RO)
    if len(body.changes) > MAX_KEYS:
        raise HTTPException(400, "too many cells in one save")
    for k, v in body.changes.items():
        if not KEY_RE.match(k):
            raise HTTPException(400, f"bad cell key {k[:40]!r}")
        if v is not None and len(v) > MAX_VALUE_DOC.get(body.doc, MAX_VALUE):
            raise HTTPException(400, "value too long")
    if body.clear:
        raise HTTPException(409, "Clear is not allowed: entries of earlier days are locked.")
    who = _who(user)
    scope = (body.doc, body.line_id, body.period)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        if body.doc == SM_DOC:                  # 16-Dec: Loop Pipe = one Skill Matrix (the copy refresh follows body)
            body.line_id = sm_home(cur, body.line_id)
            scope = (body.doc, body.line_id, body.period)
            if sm_sheet_no(body.period) == 2 and not sm_two(cur, body.line_id):
                raise HTTPException(400, "This line has one Skill Matrix")     # 23-Dec
        pday = doc_day_fn(cur, body.line_id, body.doc)   # 4-Dec: Safety Chart day runs to 09:00
        today = pday(None)
        fday = fill_day(body.doc, today)        # 2026-12-05: the open day (Q Chart: the previous day)
        admin = is_admin(user)                  # any day, any period
        in_period = period_has(body.doc, body.period, fday)
        # 2026-11-28: a rejected week (cb_approval) is open again for correction
        reopen = [] if admin else _reopen(cur, body.doc, body.line_id, body.period)

        def back(dk: str) -> bool:
            return bool(_DAY_RE.match(dk)) and any(a <= dk <= b for a, b in reopen)
        safety = None                           # 2026-12-01: (opens_at, text), read once when needed
        if body.doc == "track-record-inr":      # 2026-12-23: two-model lines only, from their split month
            from routers.track_record import split_parts
            cur.execute("SELECT line_code FROM mes_lines WHERE id = %s", (body.line_id,))
            if not split_parts((cur.fetchone() or {}).get("line_code"), body.period):
                raise HTTPException(400, "This line has one Track Record Sheet")
        if body.doc == OITS_DOC:                # 2026-12-23: OITS keys / values / dates, and its open months
            in_period = oits_check(cur, body, today, admin)
        rsn_only = body.doc in TRACK_DOCS and all(RSN_RE.match(k) for k in body.changes)
        if not admin and not in_period and not reopen and not rsn_only:
            raise HTTPException(409, (f"Only {_dmy(fday)}'s entries can be made: " if body.doc == QCHART_DOC else f"Only today's entries ({_dmy(today)}) can be made: ")
                                     + 
                                     "this sheet is for another period.")
        n = 0
        for k, v in body.changes.items():
            v = "" if v is None else str(v)
            m_rsn = RSN_RE.match(k) if body.doc in TRACK_DOCS else None
            if m_rsn:
                # 2026-12-09: a loss reason - any day of the running month since 18-12 (admin: any day to today)
                try:
                    rday = date(int(body.period[:4]), int(body.period[5:7]), int(m_rsn.group(2)))
                except ValueError:
                    raise HTTPException(400, "No such day in this month.")
                v = re.sub(r"\s+", " ", v).strip()
                if len(v) > RSN_MAX:
                    raise HTTPException(400, f"A loss reason can have up to {RSN_MAX} characters.")
                if rday > today:
                    raise HTTPException(409, "Future dates cannot be filled.")
                # 2026-12-18: any day of the running month (was: its day and the next one), + the day before today
                if not admin and not ((rday.year, rday.month) == (fday.year, fday.month)
                                      or rday == fday - timedelta(days=1)) and not back(rday.isoformat()):
                    raise HTTPException(409, f"The loss reason of {_dmy(rday)} can no longer be written: "
                                             "reasons can be written during their own month only.")
                cur.execute("""SELECT value FROM mes_cb_doc_cell
                                WHERE doc = %s AND line_id = %s AND period = %s AND cell_key = %s FOR UPDATE""",
                            (*scope, k))
                old = cur.fetchone()
                if (old["value"] if old else "") == v:
                    continue
                cur.execute("""INSERT INTO mes_cb_doc_cell (doc, line_id, period, cell_key, value, updated_by, updated_at)
                               VALUES (%s,%s,%s,%s,%s,%s,now())
                               ON CONFLICT (doc, line_id, period, cell_key)
                               DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                            (*scope, k, v, who))
                cur.execute("""INSERT INTO mes_cb_doc_cell_log (doc, line_id, period, cell_key, old_value, new_value, changed_by)
                               VALUES (%s,%s,%s,%s,%s,%s,%s)""", (*scope, k, old["value"] if old else None, v, who))
                n += 1
                continue
            dk = str(body.dates.get(k) or "")
            # 2026-11-14 (operator): a future day is never filled, admin included
            if (_DAY_RE.match(dk) and dk > today.isoformat()) or \
                    (_WEEK_RE.match(dk) and _WEEK_RE.match(dk).group(1) > today.isoformat()):
                raise HTTPException(409, "Future dates cannot be filled.")
            if admin:
                dk = ""                         # admin: any earlier day
            reopened = back(dk)
            if not admin and not in_period and not reopened:
                raise HTTPException(409, (f"Only {_dmy(fday)}'s entries can be made: " if body.doc == QCHART_DOC else f"Only today's entries ({_dmy(today)}) can be made: ")
                                     + 
                                         "this sheet is for another period.")
            if _DAY_RE.match(dk):
                if dk != fday.isoformat() and not reopened:
                    raise HTTPException(409, f"Only the previous day ({_dmy(fday)}) can be filled on the Q Chart."
                                        if body.doc == QCHART_DOC else f"Only today's column ({_dmy(today)}) can be changed.")
                if body.doc == SAFETY_DOC and not admin and not reopened:
                    if safety is None:
                        safety = safety_opens(cur, body.line_id, today)
                    if safety[0] is not None and _now() < safety[0]:
                        raise HTTPException(409, f"Safety Chart not open yet. {safety[1]}.")
            elif _WEEK_RE.match(dk):
                a, b = _WEEK_RE.match(dk).groups()
                if not (a <= today.isoformat() <= b):
                    raise HTTPException(409, "Only the current week's box can be signed.")
            elif dk:
                raise HTTPException(409, "This box cannot be changed.")
            cur.execute("""SELECT value, updated_at FROM mes_cb_doc_cell
                            WHERE doc = %s AND line_id = %s AND period = %s AND cell_key = %s FOR UPDATE""", (*scope, k))
            old = cur.fetchone()
            if old and old["value"] == v:
                continue
            if not admin and not reopened and body.doc not in FREE_EDIT_DOCS and old and entered(old["value"]) \
                    and pday(old["updated_at"]) < today:
                raise HTTPException(409, f"Entered on {_dmy(pday(old['updated_at']))}: "
                                         "entries of earlier days cannot be changed.")
            cur.execute("""INSERT INTO mes_cb_doc_cell (doc, line_id, period, cell_key, value, updated_by, updated_at)
                           VALUES (%s,%s,%s,%s,%s,%s,now())
                           ON CONFLICT (doc, line_id, period, cell_key)
                           DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                        (*scope, k, v, who))
            cur.execute("""INSERT INTO mes_cb_doc_cell_log (doc, line_id, period, cell_key, old_value, new_value, changed_by)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""", (*scope, k, old["value"] if old else None, v, who))
            n += 1
        cur.execute("SELECT now() AS t")
        t = cur.fetchone()["t"]
    return {"ok": True, "changed": n, "saved_at": t.isoformat(timespec="seconds")}


# ── 2026-12-12: Skill Matrix — new operators to add (Management dashboard) ──────────────────────────────────
# Operator: "3 month ke andar koi naya operator add hota hai line par toh uske liye bhi update karne ka alert dena hai";
# asked who is new: "first time on the line and work on the line for minimum 7 days, after 7 days it requires to update
# skill Matrix sheet".  An operator is listed when
#  - his first Shift Allocation on this line came after the line's own first week of Shift Allocation (whoever was
#    allocated in that week already worked there), on or after SM_FROM and within the last SM_WINDOW_D days.  SM_FROM:
#    Shift Allocation was taken into use line by line from Sep-2026, so an earlier first day does not mean new (with
#    no floor 129 regular operators would show; from 01-12-2026: 16 on 12-Dec);
#  - he was allocated on this line on at least SM_NEW_DAYS different days (removed allocations not counted);
#  - he is still on the line: allocated on it in the last SM_RECENT_D days;
#  - no box of the line's Skill Matrix (current financial year) holds his name or "(his code)".
SM_NEW_DAYS = 7
SM_WINDOW_D = 120
SM_RECENT_D = 30
SM_BASE_D = 7
SM_FROM = date(2026, 12, 1)


def _up(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().upper()


def sm_new_ops(cur, line_id: int, today: date) -> list:
    cur.execute("SELECT to_regclass('mes_manpower_allocations') IS NOT NULL AS ok")
    if not (cur.fetchone() or {}).get("ok"):
        return []
    cur.execute("""WITH a AS (SELECT operator_id, shift_date FROM mes_manpower_allocations
                               WHERE line_id = %(l)s AND removed_at IS NULL AND shift_date <= %(t)s),
                        b AS (SELECT min(shift_date) AS d0 FROM a)
                   SELECT a.operator_id, min(a.shift_date) AS first_day, max(a.shift_date) AS last_day,
                          count(DISTINCT a.shift_date) AS days, o.full_name, o.employee_id, o.badge_code
                     FROM a JOIN mes_operators o ON o.id = a.operator_id CROSS JOIN b
                    GROUP BY a.operator_id, o.full_name, o.employee_id, o.badge_code, b.d0
                   HAVING min(a.shift_date) >= b.d0 + %(base)s
                      AND min(a.shift_date) >= %(win)s AND min(a.shift_date) >= %(from)s
                      AND max(a.shift_date) >= %(rec)s
                      AND count(DISTINCT a.shift_date) >= %(n)s
                    ORDER BY min(a.shift_date), o.full_name""",
                {"l": line_id, "t": today, "base": SM_BASE_D, "from": SM_FROM, "win": today - timedelta(days=SM_WINDOW_D),
                 "rec": today - timedelta(days=SM_RECENT_D), "n": SM_NEW_DAYS})
    rows = cur.fetchall()
    if not rows:
        return []
    home = sm_home(cur, line_id)
    vals = _sm_vals(cur, home, _fy(today)) + _sm_vals(cur, home, _fy(today) + "-2")   # 23-Dec: either crew's sheet
    out = []
    for r in rows:
        name = _up(r["full_name"])
        codes = [_up(c) for c in (r.get("employee_id"), r.get("badge_code")) if _up(c)]
        if any(v == name or v.startswith(name + " (") or any(f"({c})" in v for c in codes) for v in vals):
            continue
        code = next((c for c in codes if not re.match(r"^OJT-\d+$", c)), "")
        out.append({"id": int(r["operator_id"]), "name": name, "code": code, "days": int(r["days"]),
                    "first": r["first_day"].isoformat(), "last": r["last_day"].isoformat()})
    return out


@router.get("/skill-matrix/sheets")
def skill_matrix_sheets(line_id: int = Query(...), user=Depends(get_current_user)):
    """2026-12-23: the line's Skill Matrix sheets (two = one per crew), the crew sheet on shift now, the DEPT/ LINE names."""
    _check_line(user, line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = sm_sheets_info(cur, line_id)
        conn.rollback()
    return out


@router.get("/skill-matrix/new-ops")
def skill_matrix_new_ops(line_id: int = Query(...), user=Depends(get_current_user)):
    _check_line(user, line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        today = prod_day_fn(cur, line_id)(None)
        ops = sm_new_ops(cur, line_id, today)
        conn.rollback()
    return {"line_id": line_id, "fy": _fy(today), "today": today.isoformat(), "need_days": SM_NEW_DAYS, "ops": ops}


# ── 2026-12-23 (operator): OITS - Open Issues Tracking Sheet ────────────────────────────────────────────────────
# Operator: "control board page par oits farmat pe assign kar de and required dropdown bhi laga dena jahan manual typing
# hai wahaan all capital font honge"; chose a NEW sheet each month ("historical data me kuchh bhi edit nahi hona chahiye
# agar koi issue open hai toh historical data me sheet tabhi save ho jab sheet me sabhi issues close ho jaye and reminder
# ata rahe control board and supervisor page pe jaise cin ka aata hai") and MES logins for the names.
#  - one sheet per line per month (doc "oits", period YYYY-MM); row r's boxes are "#o<r>-<field>" (install_sheets.py
#    OITS_ROWS): ln LINE, pr PROCESS, is ISSUE, ac Action Taken, rb Raised / Observed By, do Date Opened, cm Countermeasure,
#    st Status (RED / YELLOW / GREEN), dc Date Closed, pc Person in charge, dd Due Date.  Dates DD-MM-YYYY.
#  - an ISSUE row is open until its Status is GREEN and its Date Closed is filled.
#  - the running month is open; an earlier month stays open (its open issues can be updated, no new issues) until every
#    issue on it is closed; then it is closed (read-only, admin excepted) and its Historical copy is saved (cb_history).
#  - every text in CAPITALS (the sheet types them so; the server makes sure).  Boxes stay editable on later days.
OITS_DOC = "oits"
OITS_ROWS_MAX = 40
OITS_KEY_RE = re.compile(r"^#o(\d{1,2})-(ln|pr|is|ac|rb|do|cm|st|dc|pc|dd)$")
OITS_DATES = ("do", "dc", "dd")
OITS_STATUS = ("", "RED", "YELLOW", "GREEN")
OITS_DATE_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})$")
# the names of the Raised / Observed By and Person in charge lists (operator: "MES logins")
OITS_PEOPLE_ROLES = ("leader", "shift_incharge", "section_incharge", "production_incharge", "quality_incharge")
OITS_ROLE_TEXT = {"leader": "Leader", "shift_incharge": "Shift in-charge", "section_incharge": "Section in-charge",
                  "production_incharge": "Production in-charge", "quality_incharge": "Quality in-charge"}
_MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def oits_rows(cells: dict) -> dict:
    """{row: {field: value}} of an OITS sheet's saved boxes."""
    out: dict = {}
    for k, v in (cells or {}).items():
        m = OITS_KEY_RE.match(str(k))
        if m:
            out.setdefault(int(m.group(1)), {})[m.group(2)] = str(v or "")
    return out


def oits_issue(row: dict) -> bool:
    return bool(str(row.get("is") or "").strip())


def oits_closed(row: dict) -> bool:
    return str(row.get("st") or "").strip().upper() == "GREEN" and bool(str(row.get("dc") or "").strip())


def oits_count(cells: dict):
    """(issues, open issues) of a sheet."""
    rows = [r for r in oits_rows(cells).values() if oits_issue(r)]
    return len(rows), sum(1 for r in rows if not oits_closed(r))


def oits_open_of(cells: dict, period: str, today: date) -> bool:
    """Can the sheet be filled?  The running month yes; a later one no; an earlier one while it has an open issue."""
    m = today.strftime("%Y-%m")
    if period == m:
        return True
    if period > m:
        return False
    return oits_count(cells)[1] > 0


def oits_mon(period: str) -> str:
    try:
        return f"{_MON[int(period[5:7]) - 1]} {period[:4]}"
    except (ValueError, IndexError):
        return period


def _oits_proc(name: str) -> str:
    """A process as the sheets name it: the (…) part of a machine name, '_' as space, capitals."""
    s = str(name or "").strip()
    m = re.search(r"\(([^()]+)\)\s*$", s)
    if m:
        s = m.group(1)
    return re.sub(r"\s+", " ", s.replace("_", " ")).strip().upper()


def oits_info(cur, line_id: int, period: str, today: date, cells: dict) -> dict:
    """What the OITS sheet needs besides its boxes: the zone's lines (LINE list), their processes (PROCESS list), the MES
    logins (Raised / Observed By, Person in charge), and the sheet's state.  Read-only."""
    cur.execute("SELECT line_name, zone_id, plant_id FROM mes_lines WHERE id = %s", (line_id,))
    me = cur.fetchone() or {}
    if me.get("zone_id") is not None:
        cur.execute("""SELECT id, line_name FROM mes_lines
                        WHERE zone_id = %s AND coalesce(is_active, true) AND (plant_id IS NOT DISTINCT FROM %s)
                        ORDER BY (id = %s) DESC, line_name""", (me["zone_id"], me.get("plant_id"), line_id))
        lines = [dict(r) for r in cur.fetchall()]
    else:
        lines = [{"id": line_id, "line_name": me.get("line_name") or ""}]
    ids = [int(l["id"]) for l in lines] or [line_id]
    cur.execute("""SELECT line_id, process_name FROM mes_processes
                    WHERE line_id = ANY(%s) AND coalesce(is_active, true)
                    ORDER BY line_id, display_order NULLS LAST, id""", (ids,))
    names = {int(l["id"]): str(l["line_name"] or "").upper() for l in lines}
    procs: dict = {}
    for r in cur.fetchall():
        ln, p = names.get(int(r["line_id"])), _oits_proc(r["process_name"])
        if ln and p and p not in procs.setdefault(ln, []):
            procs[ln].append(p)
    cur.execute("""SELECT a.username, a.role,
                          EXISTS (SELECT 1 FROM mes_operator_lines ol WHERE ol.admin_id = a.id AND ol.line_id = ANY(%s)) AS here
                     FROM mes_admin a
                    WHERE a.role = ANY(%s) AND (a.plant_id IS NULL OR %s IS NULL OR a.plant_id = %s)
                    ORDER BY here DESC, a.username""", (ids, list(OITS_PEOPLE_ROLES), me.get("plant_id"), me.get("plant_id")))
    people, seen = [], set()
    for r in cur.fetchall():
        n = re.sub(r"\s+", " ", sheet_name(r["username"])).strip().upper()
        if n and n not in seen:
            seen.add(n)
            people.append({"n": n, "r": OITS_ROLE_TEXT.get(r["role"], r["role"]), "z": bool(r["here"])})
    n_iss, n_open = oits_count(cells)
    m = today.strftime("%Y-%m")
    return {"oits": True, "line_name": str(me.get("line_name") or "").upper(),
            "lines": [names[i] for i in ids if i in names], "procs": procs, "people": people,
            "now": date.today().isoformat(), "month": m, "month_text": oits_mon(m),
            "past": period < m, "future": period > m, "issues": n_iss, "open_issues": n_open,
            "closed": period < m and n_iss > 0 and n_open == 0, "rows_max": OITS_ROWS_MAX}


def _oits_date(v: str) -> Optional[date]:
    m = OITS_DATE_RE.match(v)
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def oits_check(cur, body, today: date, admin: bool) -> bool:
    """Checks one OITS save and puts its text in capitals (body.changes is changed in place).  Returns whether the
    sheet's month is open.  Every box: "#o<row>-<field>" of rows 1-OITS_ROWS_MAX; dates DD-MM-YYYY, Date Opened /
    Date Closed not after today, Date Closed / Due Date not before Date Opened; Status RED / YELLOW / GREEN.  An earlier
    month: only its saved issues can be updated (a new issue goes on the running month's sheet) and an issue's text
    cannot be removed (admin may)."""
    old = read_cells(cur, OITS_DOC, body.line_id, body.period)
    rows = oits_rows(old)
    open_ = oits_open_of(old, body.period, today)
    past = body.period < today.strftime("%Y-%m")
    now = date.today()                        # the dates on the sheet are calendar days
    for k in list(body.changes):
        m = OITS_KEY_RE.match(k)
        if not m or not (1 <= int(m.group(1)) <= OITS_ROWS_MAX):
            raise HTTPException(400, f"bad OITS box {k[:40]!r}")
        r, f = int(m.group(1)), m.group(2)
        v = "" if body.changes[k] is None else str(body.changes[k])
        v = v.upper()
        body.changes[k] = v
        new = {**rows.get(r, {}), **{OITS_KEY_RE.match(x).group(2): str(body.changes[x] or "").upper()
                                     for x in body.changes if OITS_KEY_RE.match(x) and int(OITS_KEY_RE.match(x).group(1)) == r}}
        if f in OITS_DATES and v.strip():
            d = _oits_date(v.strip())
            if d is None:
                raise HTTPException(400, "Dates are written DD-MM-YYYY.")
            if f in ("do", "dc") and d > now:
                raise HTTPException(409, "Future dates cannot be filled.")
            dop = _oits_date(str(new.get("do") or "").strip())
            if f in ("dc", "dd") and dop and d < dop:
                raise HTTPException(409, ("Date Closed" if f == "dc" else "Due Date") + " cannot be before Date Opened.")
        if f == "st" and v.strip() not in OITS_STATUS:
            raise HTTPException(400, "Status is RED, YELLOW or GREEN.")
        if past and not admin:
            if not oits_issue(rows.get(r, {})):
                raise HTTPException(409, f"New issues go on this month's OITS ({oits_mon(today.strftime('%Y-%m'))}).")
            if f == "is" and not v.strip():
                raise HTTPException(409, "The issue of an earlier month cannot be removed.")
    if not open_ and not admin:
        raise HTTPException(409, "Every issue on this OITS is closed: it is saved in Historical Data (view only)."
                            if past else "This month's OITS opens on its first day.")
    return open_


@router.get("/oits/reminders")
def oits_reminders(line_id: int = Query(0), user=Depends(get_current_user)):
    """2026-12-23 (operator: "reminder ata rahe control board and supervisor page pe jaise cin ka aata hai"): the open
    issues (Status not GREEN or no Date Closed) of every OITS sheet of the line (0 = every line of the login), running
    month and earlier, from the day after Date Opened, overdue first.  Read-only."""
    from routers.lines import list_lines
    if line_id:
        _check_line(user, line_id)
        ids = [int(line_id)]
    else:
        ids = [int(l["id"]) for l in (list_lines(plant_id=None, user=user) or [])]
    if not ids:
        return {"items": []}
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        today = prod_day_fn(cur, ids[0])(None)
        m = today.strftime("%Y-%m")
        cur.execute("""SELECT c.line_id, l.line_name, c.period, c.cell_key, c.value
                         FROM mes_cb_doc_cell c JOIN mes_lines l ON l.id = c.line_id
                        WHERE c.doc = %s AND c.line_id = ANY(%s) AND c.period <= %s""", (OITS_DOC, ids, m))
        got = cur.fetchall()
    sheets: dict = {}
    for r in got:
        sheets.setdefault((int(r["line_id"]), r["period"], r["line_name"]), {})[r["cell_key"]] = r["value"]
    now, items = date.today(), []
    for (lid, per, lname), cells in sheets.items():
        for no, row in sorted(oits_rows(cells).items()):
            if not oits_issue(row) or oits_closed(row):
                continue
            due = _oits_date(str(row.get("dd") or "").strip())
            dop = _oits_date(str(row.get("do") or "").strip())
            if dop and dop >= now and not (due and due < now):
                continue                        # opened today: reminded from the next day (like the CIN reminder)
            st = str(row.get("st") or "").strip().upper()
            why = "Status GREEN, Date Closed empty" if st == "GREEN" else ("Status " + st if st else "No status")
            items.append({"id": f"{lid}:{per}:{no}", "line_id": lid, "line_name": lname, "month": per,
                          "month_text": oits_mon(per), "row": no, "issue": str(row.get("is") or "").strip(),
                          "process": str(row.get("pr") or "").strip(), "pic": str(row.get("pc") or "").strip(),
                          "opened": str(row.get("do") or "").strip(), "due": str(row.get("dd") or "").strip(),
                          "overdue": bool(due and due < now), "status": st, "why": why})
    items.sort(key=lambda x: (not x["overdue"], x["month"], x["line_name"] or "", x["row"]))
    return {"items": items, "today": now.isoformat()}

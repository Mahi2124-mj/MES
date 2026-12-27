"""
routers/peff.py — data feed for the PEFF hourly-production check-sheet.

The PEFF sheet (public/peff-sheet.html, hosted at /peff-sheet) is a static
form.  This single endpoint returns everything it needs to auto-fill for a
chosen line + shift + date, pulled live from the same tables the dashboards
use — so the sheet reads "same to same" as the MES:

  • machines  — station no (SS-01..) + name, in machine_no order
  • operators — per machine, from the Shift-Allocation page (mes_manpower_allocations)
  • hours     — per fixed clock-hour: plan / OK / NG / cumulative
  • totals    — shift OK / NG / total / plan
  • model     — dominant part-code family for the shift
  • losses    — per hourly slot: breakdown / speed / material / others minutes,
                operator loss remarks and the loss time windows (2026-09-22)

Read-only.  Adds no tables, touches no counting.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, time as dt_time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from database import get_conn, dict_cursor
from auth import get_current_user, require_admin
from ddl_once import once

router = APIRouter(prefix="/api/peff", tags=["peff"])

# Work-center base codes (shift letter A/B is appended per shift).  Shown as
# the dropdown choices in the WC-alignment panel.
WC_CHOICES = [
    "Q31S01", "Q31S02", "Q31S03", "Q31S04", "Q31S05", "Q31S06", "Q31S07",
    "Q31S08", "Q31S09",                       # Seat Slider (YRA/YJC/YSD/YHB/YCA/YNC/YFG/YWD/Y17)
    "Q31R01", "Q31R02", "Q31R03", "Q31R04", "Q31R05", "Q31RS1",   # Recliner
    "Q31L01",                                 # Loop Pipe
    "Q31G01",                                 # Gear Lifter
    "Q31SS1", "Q31SS2", "Q31SS3",             # Sub-assembly
    "Q31T01",                                 # Thin recliner
    "Q31P01",                                 # Press shop
]


# 2026-10-09 — SEAT SLIDER: fixed operator columns on the sheet (operator ask).
#   SS-01 Upper Rail Greasing   SS-02 Lock Bar          SS-03 Lower Rail Greasing
#   SS-04 Rail Assy #1          SS-05 Rail Assy #2      SS-06 Semi Auto
#   SS-07 Manual Movement       SS-08 Final Inspection
#   SS-09 E-Ring / Lighter Protector / Advance Bending (whichever the line has)
# YNC-SS has Ball Guide Insert 1/2 where the others have Rail Assy #1/#2.
SS_COLUMNS = [f"SS-{i:02d}" for i in range(1, 10)]

# 16-Nov-2026 — machine names follow the maintenance master and carry the
# machine no.: "BALL_GUIDE_INSERT (YNC_SS_04)".  The master's station numbers
# ARE the sheet's columns (SS_01..SS_09, YRA-SS 06..19, RC_01..RC_06, *_RC_PWM_*),
# so the number decides the column; the name patterns below stay for older
# names (hidden legacy columns, lines not renamed yet).
_MNO_RE = re.compile(r"\(([A-Za-z0-9]+(?:_[A-Za-z0-9]+)*)\)")


def _station_no(name: str):
    """("SS"|"RC"|"PWM"|None, station number) from the machine no. in a name —
    "YNC_SS_04 (BALL_GUIDE_INSERT)" (number first, since 16-Nov) or the older
    "BALL_GUIDE_INSERT (YNC_SS_04)": whichever word is a machine no."""
    for tok in re.findall(r"[A-Za-z0-9_]+", name or ""):
        no = tok.upper()
        if re.search(r"_RC_PWM_\d+$", no):
            return "PWM", None
        st = re.search(r"_(SS|RC)_(\d+)$", no)
        if st:
            return st.group(1), int(st.group(2))
    return None, None



def _ss_column(name: str) -> Optional[str]:
    kind, num = _station_no(name)
    if kind == "SS":
        c = f"SS-{num:02d}"
        return c if c in SS_COLUMNS else None
    n = (name or "").lower()
    if re.search(r"final[\s_]*inspection", n):
        return "SS-08"
    if re.search(r"manual[\s_]*movement", n):
        return "SS-07"
    if re.search(r"\be[\s_-]*ring\b|lighter[\s_]*protector|advance[\s_]*bending", n):
        return "SS-09"
    if re.search(r"semi[\s_-]*auto", n):
        return "SS-06"
    if re.search(r"rail[\s_]*assy|ball[\s_]*guide|guide\b.*insert", n):
        nums = re.findall(r"\d+", n)
        return {1: "SS-04", 2: "SS-05"}.get(int(nums[-1]) if nums else 0)
    if re.search(r"(?<![a-z])lock", n):
        return "SS-02"
    if "greas" in n and re.search(r"(?<![a-z])(upper|upr)[\s_]*rail", n):
        return "SS-01"
    if "greas" in n and re.search(r"(?<![a-z])(lower|lwr)[\s_]*rail", n):
        return "SS-03"
    return None


# 2026-10-09 — RECLINER: fixed operator columns (operator ask).
#   PWM Projection Welding   RC-01 MAG Welding of Arm (ST #1 + ST #2)
#   RC-02 MAG Welding of Lwr Hook   RC-03 Press-in REC with Pin
#   RC-04 Mag Welding Release   RC-05 SP Insert   RC-06 Final Inspection
#   Oiling
RC_COLUMNS = ["PWM", "RC-01", "RC-02", "RC-03", "RC-04", "RC-05", "RC-06", "Oiling"]


def _rc_column(name: str) -> Optional[str]:
    kind, num = _station_no(name)
    if kind == "PWM":
        return "PWM"
    if kind == "RC":
        c = f"RC-{num:02d}"
        return c if c in RC_COLUMNS else None
    n = (name or "").lower()
    if re.search(r"projection[\s_]*weld", n):
        return "PWM"
    if re.search(r"\b(lwr|lower)\s*hook", n):
        return "RC-02"
    if re.search(r"press\s*in", n):
        return "RC-03"
    if re.search(r"rele?a?se", n):
        return "RC-04"
    if re.search(r"\bsp\s*insert", n):
        return "RC-05"
    if re.search(r"final[\s_]*inspection", n):
        return "RC-06"
    if re.search(r"oiling", n):
        return "Oiling"
    if re.search(r"welding\s*of\s*arm", n):
        return "RC-01"
    return None


def _seat_slider_columns(cur, line_id: int):
    """[(column no, [process rows])] for a seat-slider or recliner line whose
    stations all fit that zone's fixed columns; None otherwise (the caller
    keeps the line's own order, so a line with other machines — YRA-SS,
    YWD-SS, YWD/2UA Recliner — never loses a station)."""
    cur.execute("""SELECT z.zone_name, l.line_name FROM mes_lines l
                     LEFT JOIN mes_zones z ON z.id = l.zone_id WHERE l.id = %s""", (line_id,))
    r = cur.fetchone() or {}
    zn, ln = r.get("zone_name") or "", r.get("line_name") or ""
    if re.search(r"reclin", zn, re.I) or re.search(r"reclin", ln, re.I):
        columns, col_of = RC_COLUMNS, _rc_column
    elif re.search(r"seat[\s_]*slider", zn, re.I) or re.search(r"[-_ ]SS$", ln, re.I):
        columns, col_of = SS_COLUMNS, _ss_column
    else:
        return None
    cur.execute("""
        SELECT id, process_name,
               (plc_config_id IS NOT NULL OR machine_id IS NOT NULL) AS has_machine
          FROM mes_processes
         WHERE line_id = %s AND is_active
         ORDER BY display_order, id
    """, (line_id,))
    cols = {c: [] for c in columns}
    for p in cur.fetchall():
        c = col_of(p["process_name"])
        if c:
            cols[c].append(p)
        elif p["has_machine"]:
            return None          # a real station that has no column here
    if sum(1 for v in cols.values() if v) < 5:
        return None
    return [(c, cols[c]) for c in columns]


# 2026-10-17 — YRA-SS has its own station numbers (operator): SS-06 Upper Rail
# Greasing, SS-07 Handle Support, SS-08 Lock Mechanism, SS-09/10 Guide S/Ab
# #1/#2, SS-11 Lwr Rail Greasing, SS-12/14 Stopper Bending Rr/Fr, SS-15 Slide
# Force Inspection, SS-16 Fr Lighter Protector, SS-17 Manual Movement, SS-19
# Final Inspection.  The sheet shows them as 8 columns, paired stations sharing
# one column (names + operators joined).
YRA_SS_COLUMNS = ["SS-06,07", "SS-08", "SS-09,10", "SS-11", "SS-12,14",
                  "SS-15,16", "SS-17", "SS-19"]


def _yra_ss_column(name: str) -> Optional[str]:
    kind, num = _station_no(name)
    if kind == "SS":
        for col in YRA_SS_COLUMNS:
            if num in [int(x) for x in re.findall(r"\d+", col)]:
                return col
        return None
    n = (name or "").lower()
    if re.search(r"final[\s_]*inspection", n):
        return "SS-19"
    if re.search(r"manual[\s_]*movement", n):
        return "SS-17"
    if re.search(r"slide\s*force", n) or re.search(r"\bfr\.?\s*lighter\s*protector", n):
        return "SS-15,16"
    if re.search(r"stopper\s*bending", n):
        return "SS-12,14"
    if "greas" in n and re.search(r"\b(lwr|lower)\s*rail", n):
        return "SS-11"
    if re.search(r"guide\s*s\s*/?\s*ab", n):
        return "SS-09,10"
    if re.search(r"lock\s*mecha", n):
        return "SS-08"
    if ("greas" in n and re.search(r"\b(upr|upper)\s*rail", n)) or re.search(r"handle\s*su?p", n):
        return "SS-06,07"
    return None


def _yra_ss_columns(cur, line_id: int):
    """YRA-SS: [(column no, [process rows])] in YRA_SS_COLUMNS order; None for
    any other line.  Inactive processes are kept when they are one of the named
    stations (SS-07 Handle Support is switched off in MES but is still a
    station on the sheet)."""
    cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
    ln = (cur.fetchone() or {}).get("line_name") or ""
    if re.sub(r"[^A-Z0-9]", "", ln.upper()) != "YRASS":
        return None
    cur.execute("""SELECT id, process_name, is_active FROM mes_processes
                    WHERE line_id = %s ORDER BY display_order, id""", (line_id,))
    cols = {c: [] for c in YRA_SS_COLUMNS}
    for p in cur.fetchall():
        c = _yra_ss_column(p["process_name"])
        if c:
            cols[c].append(p)
    return [(c, cols[c]) for c in YRA_SS_COLUMNS]


@once
def _ensure_wc_col():
    """Add mes_lines.peff_wc (base WC code) once; safe to call repeatedly.
    16-Nov-2026 — lock-free catalog check first: ADD COLUMN IF NOT EXISTS takes
    ACCESS EXCLUSIVE on mes_lines even when the column exists, and the first
    call after an API restart hit a lock timeout (500 on /peff/workcenters)."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT 1 FROM pg_attribute WHERE attrelid = 'mes_lines'::regclass
                          AND attname = 'peff_wc' AND NOT attisdropped""")
        if cur.fetchone():
            return
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("ALTER TABLE mes_lines ADD COLUMN IF NOT EXISTS peff_wc VARCHAR(16)")
        conn.commit()

_TBL_RE = re.compile(r"^[a-z0-9_]+$")

# How many CONSECUTIVE un-scanned cycles make the "Not scanned" row a real
# production block (and so a model number in that hour's Model S. N.) rather
# than ordinary scanner misses.
UNSCANNED_BLOCK = 10


_PNO_COL = False


def _product_nos(cur, line_id: int) -> tuple:
    """({model_value: product_no}, {MODEL_NAME: product_no}) from Model Master (1-Dec-2026).
    Never breaks the sheet: no column yet (checked once per process until it exists) = none."""
    global _PNO_COL
    if not _PNO_COL:
        cur.execute("""SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'mes_model_master' AND column_name = 'product_no' LIMIT 1""")
        if not cur.fetchone():
            return {}, {}
        _PNO_COL = True
    cur.execute("""SELECT model_value, model_name, product_no FROM mes_model_master
                    WHERE line_id = %s AND is_active AND COALESCE(product_no, '') <> ''
                    ORDER BY model_value, id""", (line_id,))
    by_no, by_name = {}, {}
    for r in cur.fetchall():
        if r["model_value"] is not None:
            by_no.setdefault(int(r["model_value"]), r["product_no"])
        by_name.setdefault((r["model_name"] or "").strip().upper(), r["product_no"])
    return by_no, by_name


# ── 2026-12-13 (operator: "YWD SS ki hourly sheet me every hour ka jo plan hai wo running model ke according
#    change hona chahiye jaise management dashboard par hota hai"): a line with a per-model hourly plan
#    (mes_model_slot_plan; YWD-SS) plans each hour the way its dashboard does —
#      • a finished hour = the model-weighted plan the collector wrote on the dashboard row (hour_*_plan);
#      • the running hour = that plan so far + the rest of the hour's working time at the running model's plan;
#      • a later hour = the running model's plan for the hour's working minutes (the 60-min plan scaled when the
#        table has no row for that length, as the collector does).
#    The OT hours keep their own plan.  From 1-Dec (operator); earlier sheets keep the slot master plan.  Saved copies
#    (mes_peff_history) keep what they stored until they are saved again.
_MODEL_PLAN_FROM = datetime(2026, 12, 1).date()
_STARTUP_MIN = 5            # = collector STARTUP_DELAY_MIN: no plan in a shift's first 5 minutes


def _model_hour_plans(cur, line_id, tbl, d, shift, slots, now=None):
    """{index in `slots`: plan} for the regular hours of a line with a per-model hourly plan; {} for any other
    line or an earlier date.  Read-only; a DB error is raised (the caller keeps the slot master plan)."""
    if d < _MODEL_PLAN_FROM or not slots or not tbl or not _TBL_RE.match(tbl):
        return {}
    cur.execute("SELECT to_regclass('public.mes_model_slot_plan') AS t")
    if cur.fetchone()["t"] is None:
        return {}
    cur.execute("SELECT model_number, working_minutes, plan FROM mes_model_slot_plan WHERE line_id = %s",
                (line_id,))
    table = {(int(r["model_number"]), int(r["working_minutes"])): float(r["plan"])
             for r in cur.fetchall() if r["plan"] is not None}
    if not table:
        return {}

    def model_plan(m, wm):
        if m is None or not wm:
            return None
        p = table.get((m, wm))
        if p is None:
            p60 = table.get((m, 60))
            p = p60 * wm / 60.0 if p60 is not None else None
        return p

    cur.execute("""SELECT slot_order, working_minutes, db_column_prefix FROM mes_hourly_slots
                    WHERE line_id = %s AND shift_name = %s""", (line_id, shift))
    meta = {int(r["slot_order"]): r for r in cur.fetchall()}
    now = now or datetime.now()
    bounds = _slot_datetimes(d, slots)
    s_start, s_end = bounds[0][0], max(b for _, b in bounds)
    # the model the plan follows: the one running now (at the shift end for a finished shift), else the last known
    cur.execute("""SELECT model_number FROM mes_line_model_log
                    WHERE line_id = %s AND started_at <= %s AND model_number = ANY(%s)
                    ORDER BY started_at DESC LIMIT 1""",
                (line_id, min(now, s_end), sorted({m for m, _ in table})))
    r = cur.fetchone()
    run_model = int(r["model_number"]) if r else None
    cur.execute(f"SELECT * FROM {tbl} WHERE record_date = %s AND shift_name = %s ORDER BY id DESC LIMIT 1",
                (d, shift))
    row = cur.fetchone() or {}
    brk = None
    out = {}
    for i, s in enumerate(slots):
        mt = meta.get(int(s["slot_order"])) or {}
        wm = int(mt.get("working_minutes") or 0)
        pre = mt.get("db_column_prefix") or ""
        a, b = bounds[i]
        done = row.get(f"{pre}_plan") if pre else None
        if b <= now:                                    # finished: what the dashboard shows
            if done is not None:
                out[i] = int(round(float(done)))
            continue
        p = model_plan(run_model, wm)
        if p is None:
            continue
        if a >= now or done is None:                    # later hour (or no dashboard row yet)
            out[i] = int(round(p))
            continue
        # the running hour: planned so far + the rest of its working time at the running model's plan
        if brk is None:
            from routers.shift_runs import break_ivs
            brk = break_ivs(cur, line_id, shift, d)
        x = max(now, a, s_start + timedelta(minutes=_STARTUP_MIN))
        rest = max(0.0, (b - x).total_seconds())
        for p0, p1 in brk:
            o = (min(b, p1) - max(x, p0)).total_seconds()
            if o > 0:
                rest -= o
        rest = max(0.0, min(rest, wm * 60.0))
        out[i] = int(round(float(done) + p * rest / (wm * 60.0)))
    return out



# 2026-12-13 (operator, photo "Hourly YWD Supervisory"): row 11 Supervisory (SUB TOTAL) of the YWD-zone lines shares one
# supervisor's 7.75 h: Gear Lifter 1.54, YWD Recliner 0.77, YWD-SS 5.44 — of which 2UA Recliner (TWO_UA_REC) takes 0.77
# when it produced more than 3 h in the shift, 0.35 when it produced 3 h or less (YWD-SS then 4.67 / 5.09); 2UA Recliner
# 0 when it did not run.  Production time = 2UA Recliner's first to last part in the shift, scheduled breaks out; a part
# counts only inside a run (5 parts within 15 min), so a stray test part does not stretch it.  From 1-Dec; earlier sheets
# keep the sheet's default.  Saved copies keep what they stored until they are saved again.
_YWD_SUP_FROM = datetime(2026, 12, 1).date()
_UA2_LINE = "TWO_UA_REC"
_YWD_SUP_FIXED = {"TWO_UA_GEAR_LIFT": 1.54, "YWD_RC": 0.77}
_UA2_SPLIT_MIN = 180                       # more than 3 h -> 0.77, else 0.35
_RUN_PARTS, _RUN_WIN = 5, timedelta(minutes=15)


def _ua2_run(cur, d, shift):
    """(minutes, first, last) 2UA Recliner produced in the shift; (0, None, None) when it did not run."""
    from routers.shift_runs import shift_window, break_ivs, _naive
    cur.execute("SELECT id, db_table_name FROM mes_lines WHERE line_name = %s", (_UA2_LINE,))
    r = cur.fetchone()
    tbl = ((r or {}).get("db_table_name") or "").strip()
    if not r or not _TBL_RE.match(tbl):
        raise ValueError("2UA Recliner line not found")
    ct = tbl + "_ct_log"
    cur.execute("SELECT to_regclass(%s) AS t", ("public." + ct,))
    if cur.fetchone()["t"] is None:
        raise ValueError(f"{ct} missing")
    win = shift_window(cur, r["id"], d, shift)
    if not win:
        raise ValueError(f"no {shift} shift for 2UA Recliner")
    s0, s1 = win
    cur.execute(f"SELECT ts FROM {ct} WHERE record_date = %s AND shift_name = %s AND ts >= %s AND ts < %s ORDER BY ts",
                (d, shift, s0, s1))
    ts = [_naive(x["ts"]) for x in cur.fetchall() if x.get("ts")]
    n = _RUN_PARTS - 1
    run = [i for i in range(len(ts)) if any(0 <= j and j + n < len(ts) and ts[j + n] - ts[j] <= _RUN_WIN
                                            for j in range(i - n, i + 1))]
    if not run:
        return 0, None, None
    a, b = ts[run[0]], ts[run[-1]]
    sec = (b - a).total_seconds()
    for p0, p1 in break_ivs(cur, r["id"], shift, d):
        o = (min(b, p1) - max(a, p0)).total_seconds()
        if o > 0:
            sec -= o
    return int(round(max(0.0, sec) / 60.0)), a, b


def _ywd_supervisory(cur, line_name, d, shift):
    """{"hrs", "note"} for row 11 Supervisory of a YWD-zone line from 1-Dec; None for any other line or date.
    Read-only; a DB error is raised (the caller keeps the sheet's default)."""
    if d < _YWD_SUP_FROM:
        return None
    if line_name in _YWD_SUP_FIXED:
        return {"hrs": _YWD_SUP_FIXED[line_name], "note": ""}
    if line_name not in ("YWD_SS", _UA2_LINE):
        return None
    m, a, b = _ua2_run(cur, d, shift)
    if m <= 0:
        ua2, ss, note = 0.0, 5.44, "2UA Recliner did not run"
    else:
        ua2 = 0.77 if m > _UA2_SPLIT_MIN else 0.35
        ss = round(5.44 - ua2, 2)
        note = f"2UA Recliner ran {m // 60} h {m % 60:02d} min, {a:%H:%M}-{b:%H:%M}"
    return {"hrs": ss if line_name == "YWD_SS" else ua2, "note": note}


@router.get("/data")
def peff_data(line_id: int = Query(...),
              date: str = Query(...),
              shift: str = Query(...),
              user=Depends(get_current_user)):
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")

    with get_conn() as conn:
        cur = dict_cursor(conn)

        # ── line ──────────────────────────────────────────────────────
        try:
            cur.execute("SELECT id, line_name, db_table_name, peff_wc FROM mes_lines WHERE id=%s",
                        (line_id,))
        except Exception:
            conn.rollback()
            _ensure_wc_col()
            cur.execute("SELECT id, line_name, db_table_name, peff_wc FROM mes_lines WHERE id=%s",
                        (line_id,))
        line = cur.fetchone()
        if not line:
            raise HTTPException(404, "line not found")
        tbl = (line["db_table_name"] or "").strip()
        wc_base = (line.get("peff_wc") or "").strip()
        wc = (wc_base + shift.upper()) if wc_base else ""

        # ── machines: the line's real (machine-backed) processes, in
        #    physical station order.  We deliberately do NOT join
        #    mes_machines: its ids drift from mes_processes.machine_id on
        #    some lines (stale seed), whereas mes_processes keeps the
        #    correct names and is what the Shift-Allocation page uses.
        #    Rows were first created in machine_no order, so ORDER BY id
        #    reproduces the physical SS-01.. sequence; the manual (NULL-
        #    machine) "Manual Movement" step is excluded here.
        # 2026-10-08 — columns now follow the MES machine editor (plc_config_id);
        # E-Ring has no PLC and became a manual column but is still a station,
        # so it stays on the sheet.  Order = the Shift Allocation order.
        # 2026-12-01 (operator): the manual Tape-1 / Tape-2 / Tape-3 stations of YWD-SS
        # (Shift Allocation) are on the sheet too, labelled by their own name.
        cur.execute("""
            SELECT id, process_name FROM mes_processes
             WHERE line_id=%s AND is_active
               AND (plc_config_id IS NOT NULL OR machine_id IS NOT NULL
                    OR process_name ~* 'e[ _-]*ring'
                    OR process_name ~* '^\\s*tape[ _-]*[0-9]+\\s*$')
             ORDER BY display_order, id
        """, (line_id,))
        mrows = cur.fetchall()
        # 2026-12-21 (operator): SA_6W_YNC's manual MAG_WELDING_02 (optional in Shift Allocation)
        # gets its own column, LAST, so the other columns (and sheets saved before) keep their places
        xman = _EXTRA_MANUAL_COLS.get(int(line_id))
        xrows = []
        if xman:
            cur.execute("""SELECT id, process_name FROM mes_processes
                             WHERE line_id=%s AND is_active AND plc_config_id IS NULL AND machine_id IS NULL
                               AND process_name ~* %s
                             ORDER BY display_order, id""", (line_id, xman[0]))
            xrows = cur.fetchall()

        # ── operators keyed by process_id (robust — the allocation references
        #    the process, not the drifting machine).  2026-11-10 (operator): names
        #    only from THIS day + shift's SAVED allocation — the same-week
        #    carry-forward was removed ("jab tak shift allocation save na ho,
        #    operator name show na ho").
        def _fetch_ops(qdate):
            cur.execute("""
                SELECT a.process_id, o.full_name
                  FROM mes_manpower_allocations a
                  JOIN mes_operators o ON o.id = a.operator_id
                 WHERE a.line_id=%s AND a.shift_date=%s AND a.shift_name=%s
                   AND a.removed_at IS NULL
            """, (line_id, qdate, shift))
            m = {}
            for r in cur.fetchall():
                m.setdefault(int(r["process_id"]), []).append(r["full_name"])
            return m

        op_by_pid = _fetch_ops(d)

        machines = []
        ss_cols = _yra_ss_columns(cur, line_id) or _seat_slider_columns(cur, line_id)
        if ss_cols is not None:
            # seat slider: fixed SS-01..SS-09 columns (see SS_COLUMNS); an
            # empty column stays in place so every name lands under its SS no.
            for no, procs in ss_cols:
                ops = []
                for p in procs:
                    for n in op_by_pid.get(int(p["id"]), []):
                        if n not in ops:
                            ops.append(n)
                machines.append({
                    "no": no,
                    "name": " / ".join(p["process_name"] or "" for p in procs),
                    "process_id": int(procs[0]["id"]) if procs else None,
                    "operator": ", ".join(ops),
                })
        else:
            # 2026-10-16 — LOOP PIPE: LP-01..LP-05 (operator ask).  The Karakuri
            # middle shelf is not a manned machine (Shift Allocation puts the
            # neighbouring machines' operator on it), so it gets no column.
            loop_pipe = "LOOPPIPE" in re.sub(r"[^A-Z0-9]", "", (line["line_name"] or "").upper())
            if loop_pipe:
                mrows = [r for r in mrows if not re.search(r"karakuri", r["process_name"] or "", re.I)]
            no_prefix = "LP" if loop_pipe else "SS"
            n_mc = 0
            for r in mrows:
                pid = int(r["id"])
                if _TAPE_RE.match(r["process_name"] or ""):      # 1-Dec: "TAPE-1" (manual station)
                    no = re.sub(r"[\s_]+", "-", (r["process_name"] or "").strip()).upper()
                else:
                    n_mc += 1
                    no = f"{no_prefix}-{n_mc:02d}"
                machines.append({
                    "no": no,
                    "name": r["process_name"] or "",
                    "process_id": pid,
                    "operator": ", ".join(op_by_pid.get(pid, [])) or "",
                })
            for r in xrows:                                      # 21-Dec: "MAG_02" (manual station)
                pid = int(r["id"])
                machines.append({
                    "no": xman[1],
                    "name": r["process_name"] or "",
                    "process_id": pid,
                    "operator": ", ".join(op_by_pid.get(pid, [])) or "",
                })

        # ── hourly slots: the REAL break-adjusted MES slots (same as the
        #    dashboard and the paper sheet — e.g. 11:30-13:05 — not fixed
        #    clock-hours) ───────────────────────────────────────────────
        cur.execute("""
            SELECT slot_order, slot_label, start_time, end_time, plan_pieces
              FROM mes_hourly_slots
             WHERE line_id=%s AND shift_name=%s
             ORDER BY slot_order
        """, (line_id, shift))
        all_slots = cur.fetchall()
        slots = [r for r in all_slots if r["slot_order"] < 900]
        # 2026-12-22 (operator: an old date's sheet shows the plan of that date) — each hour's plan as it was when
        # the hour ended; a slot plan changed later does not rewrite old sheets (routers/slot_plan_log.py)
        try:
            from routers.slot_plan_log import plans_in_force
            _pin = plans_in_force(cur, line_id, shift, slots, [b for _a, b in _slot_datetimes(d, slots)])
            slots = [s if s.get("plan_pieces") == p else {**s, "plan_pieces": p} for s, p in zip(slots, _pin)]
        except Exception as _e:
            conn.rollback()
            print(f"[peff] dated slot plans skipped: {_e}")
        # 2026-11-22 (operator) — the work-centre code in force when this shift
        # ended: a later change on Standard Data never rewrites a past shift
        try:
            from routers.standard_data import wc_at, as_ist, day_end
            _sd = _slot_datetimes(d, slots)
            _t_end = as_ist(_sd[-1][1]) if _sd else day_end(d)
            wc_base = wc_at(cur, line_id, _t_end, wc_base)
            wc = (wc_base + shift.upper()) if wc_base else ""
        except Exception as _e:
            conn.rollback()
            print(f"[PEFF] work centre history not read ({str(_e)[:80]}): current code used", flush=True)
        # 2026-09-22 — the OT bucket (slot_order >= 900, e.g. "03:30-06:20 OT")
        # becomes an extra hour column when OT actually ran (below).
        ot_slots = [r for r in all_slots if r["slot_order"] >= 900]
        # 2026-12-13: per-model hourly plan (YWD-SS), the dashboard's — see _model_hour_plans
        try:
            for _i, _p in _model_hour_plans(cur, line_id, tbl, d, shift, slots).items():
                slots[_i] = {**slots[_i], "plan_pieces": _p}
        except Exception as _mpe:
            conn.rollback()
            print(f"[PEFF] model hour plan skipped for line {line_id}: {(str(_mpe).splitlines() or [''])[0][:120]}", flush=True)
        ot_plan = 0
        try:
            cur.execute("SELECT ot_plan FROM mes_shift_configs WHERE line_id=%s AND shift_name=%s",
                        (line_id, shift))
            _otr = cur.fetchone()
            ot_plan = int((_otr or {}).get("ot_plan") or 0)
        except Exception:
            conn.rollback()
            ot_plan = 0

        # ── raw cycles for the shift + per-model actuals ──────────────
        cycles, model_rows = [], []
        _ao = None                                   # 2026-12-04: automatic OT (routers/auto_ot)
        sa_line = _is_sa_line(cur, line_id)          # 2026-11-20: SA model from timeline + Model Master
        mno_expr = _mno_expr(line_id, sa_line)
        if tbl and _TBL_RE.match(tbl):
            ct = f"{tbl}_ct_log"
            cur.execute("SELECT to_regclass(%s) t", (f"public.{ct}",))
            if cur.fetchone()["t"] is not None:
                # 2026-12-22 (operator, YHB Recliner photo: "model define kiye hai bit ke sath management dashboard
                # par toh model auto pick ho rahe hai lekin hourly me nahi ... baki line par bhi") — a line that
                # scans no part codes takes its model from the PLC model bits (the dashboard's model timeline)
                # whatever its zone, once the PLC gives a model in this shift (see _plc_model_line)
                if not sa_line and _plc_model_line(cur, tbl, ct, d, shift):
                    sa_line = True
                    mno_expr = _mno_expr(line_id, True)
                # 2026-09-17 — key on record_date, NOT ts::date.  B shift runs
                # 18:30 -> 03:15, and a cycle at 00:30 carries the PREVIOUS
                # day's record_date while its ts::date is the next day.  With
                # ts::date the whole after-midnight half of the shift vanished:
                # the sheet showed 0 for every slot past midnight and a shift
                # total that did not match its own rows.
                # mno = the same model-number rule as the product rows below
                # (3rd-4th part-code chars), NULL for unscanned / junk codes.
                cur.execute(
                    f"SELECT ts::time AS t, is_ng, {mno_expr} AS mno "
                    f"  FROM {ct} WHERE record_date=%s AND shift_name=%s", (d, shift))
                cycles = cur.fetchall()
                # 2026-11-30 (operator: "OT me parts tabhi count karne hai jab user OT
                # assign kare") — from this date GAP cycles no longer become an OT
                # column; the first parts after the shift end that routers/shift_tail
                # added to this shift count in its last hour.  Earlier sheets keep
                # the old rule so past nights read as before.
                if d >= _OT_ASSIGNED_ONLY_FROM:
                    cycles = cycles + _tail_cycles(cur, ct, line_id, d, shift, slots, mno_expr)
                    # 2026-12-04 (operator): OT that ran in the fixed OT window (A 17:20-18:20,
                    # B 03:20-06:20) without being assigned — its cycles and OT hours
                    try:
                        from routers.auto_ot import for_sheet as _ao_for
                        _ao = _ao_for(cur, line_id, d, shift)
                        if _ao:
                            cur.execute(f"SELECT ts::time AS t, is_ng, {mno_expr} AS mno FROM {_ao[1]} "
                                        f"WHERE id = ANY(%s)", (_ao[2],))
                            cycles = cycles + cur.fetchall()
                    except Exception as _aox:
                        _ao = None
                        print(f"[PEFF] auto OT skipped: {_aox}")
                else:
                    ot_slots, gap_cycles = _gap_ot(cur, ct, d, slots, ot_slots, cycles, mno_expr)
                    cycles = cycles + gap_cycles
                # Per model: the part-code's 3rd-4th chars are the model number
                # (e.g. 00_09_6D6 -> 9, 00_15_6D6 -> 15). Require 4 leading
                # digits so the slice is safe and bad scans (blanks/'ERROR') and
                # 1-off junk are dropped by the HAVING count.
                # 2026-09-22 — counted from the cycles above (same rule: model
                # number, >= 5 cycles) so GAP-labelled OT cycles are included.
                _agg = {}
                for c in cycles:
                    if c.get("mno") is None:
                        continue
                    a = _agg.setdefault(int(c["mno"]), {"mno": int(c["mno"]), "ok": 0, "ng": 0})
                    a["ng" if c["is_ng"] else "ok"] += 1
                model_rows = sorted((a for a in _agg.values() if a["ok"] + a["ng"] >= 5),
                                    key=lambda a: -a["ok"])

        # model_number → readable name for this line (deduped)
        cur.execute("""SELECT DISTINCT ON (model_number) model_number, model_name
                         FROM mes_model_mappings WHERE line_id=%s
                        ORDER BY model_number, id""", (line_id,))
        name_by_no = {int(r["model_number"]): (r["model_name"] or "").strip()
                      for r in cur.fetchall()}
        # 1-Dec-2026 (operator): Model Master's Product No. (part code) -> the sheet's PRODUCT NO.
        pno_by_no, pno_by_name = _product_nos(cur, line_id)
        # 2026-12-01 (operator): a line that ran only part of the shift — its stopped periods
        # (routers/shift_runs) have no plan; None = ran the whole shift (as before)
        from routers.shift_runs import context_safe as _sr_context
        run_ctx = _sr_context(cur, line_id, d, shift)
        if sa_line:
            # SA: the name comes straight from the Model Master page (it wins over
            # the synced copy in mes_model_mappings and over old timeline names)
            cur.execute("""SELECT model_value, model_name FROM mes_model_master
                            WHERE line_id = %s AND is_active AND model_value IS NOT NULL
                            ORDER BY model_value, id""", (line_id,))
            for r in cur.fetchall():
                nm = (r["model_name"] or "").strip()
                if nm:
                    name_by_no[int(r["model_value"])] = nm
            # values that Model Master gives the SAME name (e.g. SA_4W_Y17 2 and 4 =
            # 4_WAY_OTR) are one model on the sheet: count them under the lowest value
            first_no = {}
            for no in sorted(name_by_no):
                first_no.setdefault(name_by_no[no].upper(), no)
            canon = {no: first_no[name_by_no[no].upper()] for no in name_by_no}
            if any(k != v for k, v in canon.items()) and cycles:
                for c in cycles:
                    if c.get("mno") is not None:
                        c["mno"] = canon.get(int(c["mno"]), int(c["mno"]))
                _agg = {}
                for c in cycles:
                    if c.get("mno") is None:
                        continue
                    a = _agg.setdefault(int(c["mno"]), {"mno": int(c["mno"]), "ok": 0, "ng": 0})
                    a["ng" if c["is_ng"] else "ok"] += 1
                model_rows = sorted((a for a in _agg.values() if a["ok"] + a["ng"] >= 5),
                                    key=lambda a: -a["ok"])

    # ── per-slot hourly rows (bucket each cycle by the slot's own window) ──
    # 2026-09-17 — a plain `start <= t < end` cannot express a slot that
    # crosses midnight: "23:05 <= t < 00:05" is never true, so that slot
    # matched ZERO cycles while 559 of them fell inside it.  Compare in
    # minutes-since-shift-start instead, which also makes "has this slot
    # happened yet" correct on a shift that runs past midnight.
    shift_start = slots[0]["start_time"] if slots else None

    def _mins(t):
        """Minutes from the shift's first slot start, wrapping once at midnight."""
        if t is None or shift_start is None:
            return None
        m = t.hour * 60 + t.minute + t.second / 60.0
        base = shift_start.hour * 60 + shift_start.minute + shift_start.second / 60.0
        return m - base if m >= base else m - base + 1440

    def _in_slot(t, ss, se):
        a, b, x = _mins(ss), _mins(se), _mins(t)
        if None in (a, b, x):
            return False
        if b <= a:                       # the slot itself wraps past midnight
            b += 1440
        return a <= x < b

    # OT: the shift's own cycles (same record_date + shift_name) that fall in
    # the OT bucket, or a manual OT target, make it a real hour column — same
    # plan / actual / cumm / model / loss / man-hour treatment as any hour.
    # Cycles the collector labelled GAP (OT never activated) are not the
    # shift's, exactly as the dashboard and the totals treat them.
    # 2026-12-10 (operator: "slot master me galat slot sahi kar de"): from 1-Dec an assigned (manual) OT shows
    # the same fixed OT hours as automatic OT (03:20-04:20 / 04:20-05:20 / 05:20-06:20, day 17:20-18:20) with
    # the 9-Dec hour rule, not the slot master's OT rows: overlapping old rows (03:15-04:15, 03:30-06:20,
    # 03:30-08:30 ...) counted the same OT parts 2-3 times (Y17_SS 2-Dec B: hours 3439, total 2619)
    _fixed = None
    if not _ao and d >= _FIXED_OT_FROM and slots and cycles:
        _fixed = _fixed_ot_hours(cur, line_id, line["line_name"], d, shift, slots, cycles, ot_plan, _mins)
    for s in (ot_slots if not _ao and _fixed is None else []):   # 2026-12-04: auto OT has its own hours (below)
        ran = any(_in_slot(c["t"], s["start_time"], s["end_time"]) for c in cycles)
        if ran or ot_plan:
            s = dict(s)
            s["_ot"] = True
            if ot_plan:
                s["plan_pieces"] = ot_plan
            slots.append(s)

    if _fixed:                                    # 2026-12-10: assigned OT, fixed hours (see above)
        slots.extend(_fixed)

    # 2026-12-04: the automatic OT hours (plan = the shift's full-hour plan, the tea hour cut)
    if _ao:
        for _k, _h in enumerate(_ao[0]):
            slots.append({"slot_order": 950 + _k, "slot_label": _h["label"],
                          "start_time": dt_time(*map(int, _h["start"].split(":"))),
                          "end_time": dt_time(*map(int, _h["end"].split(":"))),
                          "plan_pieces": int(_h.get("plan") or 0), "working_minutes": int(_h.get("work_min") or 60),
                          "_ot": True, "_auto_ot": True})

    # product models (the rows the sheet prints) and when each first ran
    prod_mnos = {int(m["mno"]) for m in model_rows}
    first_min = {}
    for c in cycles:
        mno = c.get("mno")
        if mno is None or int(mno) not in prod_mnos:
            continue
        x = _mins(c["t"])
        if x is not None and (int(mno) not in first_min or x < first_min[int(mno)]):
            first_min[int(mno)] = x
    order = sorted(prod_mnos, key=lambda n: (first_min.get(n, 1e9), n))
    sno_by_mno = {n: i + 1 for i, n in enumerate(order)}

    latest = max((_mins(c["t"]) for c in cycles), default=None)
    hours, cum, tot_plan, slot_models = [], 0, 0, []
    _run_bounds = _slot_datetimes(d, slots) if run_ctx is not None else None
    _run_now = datetime.now()
    for _si, s in enumerate(slots):
        ss, se = s["start_time"], s["end_time"]
        ok = ng = 0
        seen = set()
        noscan = 0
        noscan_run = noscan_best = 0
        for c in cycles:
            if _in_slot(c["t"], ss, se):
                if c["is_ng"]:
                    ng += 1
                else:
                    ok += 1
                if c.get("mno") is not None and int(c["mno"]) in sno_by_mno:
                    seen.add(sno_by_mno[int(c["mno"])])
                    noscan_run = 0
                else:
                    # 2026-09-24 — cycles with no part code are counted apart.
                    # They were added to Model S. N. as their own S.No on 23-Sep,
                    # but measured on 24-Sep they are SCAN FAILURES scattered
                    # through the shift (YFG-SS 144 of 1506 = 10 %, longest
                    # unbroken run 5; YHB-SS 164 of 1497 = 11 %, same), not a model
                    # running unscanned.  Because a few land in every hour, the row
                    # read "(1)+(4)" all day and hid the real model sequence the
                    # operator reads it for ("pehle 1st model, complete hone ke baad
                    # 2nd, phir 3rd").  So: Model S. N. lists the models that were
                    # actually scanned in that hour, and the unscanned bucket only
                    # stands in when the hour has NO scanned cycle at all — then the
                    # cell names it instead of being blank.
                    noscan += 1
                    noscan_run += 1
                    noscan_best = max(noscan_best, noscan_run)
        plan = int(s["plan_pieces"] or 0)
        if _run_bounds is not None and plan:            # 2026-12-01: stopped share of the hour
            plan = int(round(plan * run_ctx.frac(_run_bounds[_si][0], _run_bounds[_si][1], _run_now)))
        elapsed = latest is not None and _mins(ss) <= latest   # slot already started
        if s.get("_auto_ot"):
            elapsed = True          # 2026-12-09: judged after the window; an hour kept for an andon call shows 0
        if elapsed:
            cum += ok               # 2026-10-19 — the sheet counts OK parts only
        h = {
            "label": s["slot_label"],
            "plan": plan or None,
            "ok": ok if elapsed else None,
            "ng": ng if elapsed else None,
            "cum": cum if elapsed else None,
        }
        if s.get("_ot"):
            h["ot"] = True
        hours.append(h)
        # 2026-09-24 — the "Not scanned" row earns its S.No in an hour only when
        # the misses form a BLOCK (parts that really ran unidentified), not when
        # they are the scanner dropping one part here and there.  Measured today
        # on the Seat Slider lines: YMC 1.7 % and YRA 0.3 % missed (a healthy
        # scanner), while YHB 10.8 %, YFG 9.8 %, YCA 8.4 % miss one part in ten
        # ALL DAY with a longest unbroken run of only 3-5 — scattered failures,
        # which is why printing it every hour hid the real model sequence.  YJC
        # has a true run of 89 consecutive un-scanned parts, and that hour SHOULD
        # read "(1)+(2)".  An hour with no scanned cycle at all also names it.
        if noscan and (noscan_best >= UNSCANNED_BLOCK or not seen):
            seen.add(len(order) + 1)
        slot_models.append(sorted(seen))
        tot_plan += plan

    # grand totals from ALL cycles (so break-gap cycles still count)
    grand_ok = sum(1 for c in cycles if not c["is_ng"])
    grand_ng = sum(1 for c in cycles if c["is_ng"])
    grand_total = grand_ok          # 2026-10-19 — OK parts only (operator)

    # ── product rows, one per model. Per-model PLAN/Balance is a production
    #    target MES doesn't store, so it auto-fills only on a single-model
    #    shift; split-model days get actuals filled, plan/balance left manual.
    products = []
    for m in model_rows:
        mno = int(m["mno"])
        total = int(m["ok"])        # 2026-10-19 — OK parts only (operator)
        fm = first_min.get(mno)
        first_seen = None
        if fm is not None and shift_start is not None:
            _t = (shift_start.hour * 60 + shift_start.minute + int(fm)) % 1440
            first_seen = f"{_t // 60:02d}:{_t % 60:02d}"
        _nm = name_by_no.get(mno) or f"Model {mno}"
        products.append({"model": _nm,
                         "model_no": mno, "plan": None, "total": total,
                         # 1-Dec-2026: Model Master Product No. (part code); by value, else by name
                         "product_no": pno_by_no.get(mno) or pno_by_name.get(_nm.upper()) or "",
                         "ok": int(m["ok"]), "ng": int(m["ng"]), "balance": None,
                         # 2026-09-22 — S.No = order the models first ran in
                         "sno": sno_by_mno.get(mno), "first_seen": first_seen})
    if len(products) == 1:
        products[0]["plan"] = int(tot_plan)
        products[0]["balance"] = products[0]["total"] - int(tot_plan)

    # ── per-slot losses (never raises; zeros when the data is missing) ──
    # 2026-12-13: row 11 Supervisory of the YWD-zone lines (see _ywd_supervisory); never fails the sheet
    sup = None
    try:
        with get_conn() as _sc:
            sup = _ywd_supervisory(dict_cursor(_sc), line["line_name"], d, shift)
            _sc.rollback()
    except Exception as _spe:
        print(f"[PEFF] supervisory skipped for line {line_id}: {(str(_spe).splitlines() or [''])[0][:120]}", flush=True)
    losses = _peff_losses(line_id, line["line_name"], d, shift, slots)
    # 2026-12-22: Final vs station count check (routers/count_check.py); never fails the sheet
    cc = None
    try:
        from routers.count_check import compute as _cc_compute
        with get_conn() as _cconn:
            cc = _cc_compute(dict_cursor(_cconn), line_id, line["db_table_name"], d, shift)
            _cconn.rollback()
    except Exception as _cce:
        print(f"[PEFF] count check skipped for line {line_id}: {(str(_cce).splitlines() or [''])[0][:120]}", flush=True)
    # 2026-12-04: an automatic OT hour's speed loss = its parts short of plan, less its other losses
    for _i, _s in enumerate(slots):
        if _s.get("_auto_ot") and _i < len(losses) and _i < len(hours):
            _p, _ok = int(_s.get("plan_pieces") or 0), int(hours[_i].get("ok") or 0)
            if _p > 0:
                _oth = sum(float(losses[_i].get(f"{_k}_min") or 0) for _k in _LOSS_KEYS if _k != "speed")
                losses[_i]["speed_min"] = round(max(0.0, max(0, _p - _ok) * float(_s.get("working_minutes") or 60) / _p - _oth), 3)

    return {
        "line_id": line_id,
        "line_name": line["line_name"],
        "shift": shift,
        "date": date,
        "wc": wc,
        "model": products[0]["model"] if products else "",
        "machines": machines,
        "hours": hours,
        "products": products,
        # 2026-12-01: stopped periods of the shift (Shift Compile close while running, until it
        # ran again) and the run time; absent when the line ran the whole shift
        **({"run": run_ctx.summary()} if run_ctx is not None else {}),
        # 2026-12-13: row 11 Supervisory hours (YWD zone, from 1-Dec); absent = the sheet's default
        **({"supervisory": sup} if sup else {}),
        # 2026-12-22: Final vs highest station OK count; the sheet warns (red) when flagged
        **({"count_check": cc} if cc else {}),
        "totals": {"ok": grand_ok, "ng": grand_ng, "total": grand_total,
                   "plan": int(tot_plan), "balance": grand_total - int(tot_plan)},
        "losses": losses,
        # 2026-11-26: losses carry the andon Material / Quality / Model Setup / Other Loss
        # calls; the sheet then also shows quality + setup (P).  Older saved copies lack it.
        "loss_andon_types": True,
        # 2026-12-12 (operator): the andon Model Setup calls are change over (change_over_min), which the sheet shows
        # under O as "Change over"; the plant power cut (power_min) is shown as breakdown: E and row 24.  Older saved
        # copies lack the flag and read as before.
        "loss_co_pc": True,
        # per hour column (aligned with `hours`): S.No of each model that ran in it
        "slot_models": slot_models,
        # 2026-11-20: where the model came from (the sheet labels the unattributed
        # row by it): "timeline" = SA model register + Model Master names
        "model_source": "timeline" if sa_line else "part_code",
    }


# ════════════════════════════════════════════════════════════════════
#  OT the collector did not see (2026-09-22)
# ════════════════════════════════════════════════════════════════════
# When a line keeps running after the shift end but OT was never switched on,
# the collector files those cycles under shift_name 'GAP' (YNC-SS A 21-Sep:
# 188 cycles 17:15-18:00).  For the PEFF sheet only, such a run counts as the
# shift's OT: it must START within OT_RUN_GAP_MIN of the OT window's start
# (the configured OT bucket, else the shift end), CONTINUE with no pause longer
# than OT_RUN_GAP_MIN, and hold at least OT_RUN_MIN_CYCLES cycles — a handful
# of stray cycles is ignored.  Collectors and the dashboard are untouched.
OT_RUN_GAP_MIN = 15
OT_RUN_MIN_CYCLES = 20
OT_MAX_MIN = 240          # a window synthesised when no OT bucket is configured


# 2026-11-20 (operator): the Hourly Sheet's model name for SUB_ASSEMBLY lines comes
# from the Maintenance Panel's Model Master.  SA cycles carry no part code, so the
# model of a cycle = the model running at its time on the line's model timeline
# (mes_line_model_log, written from the PLC model register - the same rule as the
# CT charts, routers/model_timeline.py), and its NAME is the Model Master's name
# for that model value.  Every other zone keeps the part-code rule (for now).
# 2026-11-30 (operator: "ywd ka bhi sub assy jaise hi kar de, plc se pick kar model") — the YWD zone too:
# its lines (YWD_SS, YWD_RC, TWO_UA_REC, TWO_UA_GEAR_LIFT) scan no part codes, so the part-code rule
# left their PRODUCT NAME blank.
_PART_MNO = ("CASE WHEN part_code ~ '^[0-9]{4}' "
             "THEN substring(part_code from 3 for 2)::int END")


def _mno_expr(line_id, sa):
    if not sa:
        return _PART_MNO
    return ("(SELECT m.model_number FROM mes_line_model_log m "
            f"WHERE m.line_id = {int(line_id)} AND m.started_at <= ts "
            "ORDER BY m.started_at DESC LIMIT 1)")


def _plc_model_line(cur, tbl, ct, d, shift) -> bool:
    """2026-12-22: True when the line scans NO part codes (none in the 7 production days up to d) AND its
    dashboard row of this shift carries a PLC model (current_model_number), i.e. the dashboard shows a model.
    The second test keeps a line whose model register reads nothing (dashboard "Unknown") on the old rule, so
    an old model-log entry is never shown as today's model.  Never raises, never aborts the caller's
    transaction: on an error it answers False (the part-code rule, as before)."""
    try:
        cur.execute("SAVEPOINT _plc_mdl")
        cur.execute(f"SELECT EXISTS (SELECT 1 FROM {ct} WHERE record_date BETWEEN %s AND %s "
                    f"AND part_code ~ '^[0-9]{{4}}') AS x", (d - timedelta(days=7), d))
        ok = not cur.fetchone()["x"]
        if ok:
            cur.execute(f"SELECT EXISTS (SELECT 1 FROM {tbl} WHERE record_date = %s AND shift_name = %s "
                        f"AND COALESCE(current_model_number, 0) <> 0) AS x", (d, shift))
            ok = bool(cur.fetchone()["x"])
        cur.execute("RELEASE SAVEPOINT _plc_mdl")
        return ok
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _plc_mdl")
            cur.execute("RELEASE SAVEPOINT _plc_mdl")
        except Exception:
            pass
        return False


def _is_sa_line(cur, line_id) -> bool:
    """Never raises and never aborts the caller's transaction (savepoint)."""
    try:
        cur.execute("SAVEPOINT _sa_zone")
        cur.execute("""SELECT z.zone_name FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                        WHERE l.id = %s""", (line_id,))
        r = cur.fetchone() or {}
        cur.execute("RELEASE SAVEPOINT _sa_zone")
        z = (r.get("zone_name") or "").strip().upper().replace(" ", "_")
        # 2026-11-30: + YWD zone; + LOOP_PIPE zone (operator: "loop pipe ke bhi") - no part codes there either
        return z.startswith("SUB_ASS") or z in ("YWD", "LOOP_PIPE")
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _sa_zone")
            cur.execute("RELEASE SAVEPOINT _sa_zone")
        except Exception:
            pass
        return False


_OT_ASSIGNED_ONLY_FROM = datetime(2026, 11, 30).date()
# 2026-12-01 — manual stations shown on the sheet under their own name (YWD-SS Tape-1/2/3)
_TAPE_RE = re.compile(r"^\s*tape[\s_-]*\d+\s*$", re.I)
# 2026-12-21 — other manual stations on the sheet, per line: (process name regex, column label)
_EXTRA_MANUAL_COLS = {38: (r"^\s*mag[ _-]*welding[ _-]*0?2\s*$", "MAG_02")}   # SA_6W_YNC MAG_WELDING_02


_FIXED_OT_FROM = datetime(2026, 12, 1).date()    # = routers/auto_ot.AUTO_FROM


def _fixed_ot_hours(cur, line_id, line_name, d, shift, slots, cycles, ot_plan, _mins):
    """2026-12-10 — the OT hour slots of an assigned (manual) OT: the fixed hours of routers/auto_ot.HOURS
    that count by the 9-Dec rule (a part in it, or an andon call / breakdown slip open in it).  The shift's
    own cycles between its end and the first OT hour count in its last hour (the 5 tail minutes are the
    shift's); those after the last OT hour (an old longer window, up to 60 min) count in the last OT hour —
    `cycles` entries are moved in place.  None when no own part fell in the OT window.  Never raises."""
    try:
        from routers import auto_ot
        hrs = auto_ot.HOURS.get(shift) or []
        if not hrs or not slots:
            return None
        end_m = _mins(slots[-1]["end_time"])
        a_m, b_m = _mins(hrs[0][1]), _mins(hrs[-1][2])
        if None in (end_m, a_m, b_m) or not (end_m <= a_m < b_m):
            return None
        inside = lambda x, t0, t1: x is not None and _mins(t0) <= x < _mins(t1)
        if not any(inside(_mins(c["t"]), hrs[0][1], hrs[-1][2]) for c in cycles):
            return None
        stops = None
        if any(not any(inside(_mins(c["t"]), t0, t1) for c in cycles) for _l, t0, t1, _w in hrs):
            a, b = auto_ot._hour_dt(d, shift, hrs[0][1]), auto_ot._hour_dt(d, shift, hrs[-1][2])
            stops = auto_ot.stop_ivs(line_name, a, b)
        keep = [h for h in hrs if any(inside(_mins(c["t"]), h[1], h[2]) for c in cycles)
                or any(p < auto_ot._hour_dt(d, shift, h[2]) and q > auto_ot._hour_dt(d, shift, h[1]) for p, q in (stops or []))]
        if not keep:
            return None
        last_reg = (datetime.combine(datetime(2000, 1, 2).date(), slots[-1]["end_time"]) - timedelta(seconds=1)).time()
        last_ot = (datetime.combine(datetime(2000, 1, 2).date(), keep[-1][2]) - timedelta(seconds=1)).time()
        for c in cycles:
            x = _mins(c["t"])
            if x is None:
                continue
            if end_m <= x < a_m:
                c["t"] = last_reg
            elif b_m <= x < b_m + 60:
                c["t"] = last_ot
        hp = auto_ot._hourly_plan(cur, line_id, shift)
        tot_wm = sum(h[3] for h in hrs) or 1
        out = []
        for k, (lab, t0, t1, wm) in enumerate(keep):
            plan = int(round(ot_plan * wm / tot_wm)) if ot_plan else int(round(hp * wm / 60.0))
            out.append({"slot_order": 950 + k, "slot_label": lab, "start_time": t0, "end_time": t1,
                        "plan_pieces": plan, "working_minutes": wm, "_ot": True, "_auto_ot": True})
        return out
    except Exception as exc:
        print(f"[PEFF] fixed OT hours skipped ({line_id} {d} {shift}): {str(exc)[:120]}")
        try:
            cur.connection.rollback()
        except Exception:
            pass
        return None


def _tail_cycles(cur, ct, line_id, d, shift, slots, mno_expr=_PART_MNO):
    """2026-11-30 — the cycles routers/shift_tail added to this shift (the first
    parts after its end, no OT).  They carry the last hour's time so they land in
    its column and never open an OT column.  Never raises."""
    try:
        if not slots:
            return []
        from routers.shift_tail import tail_ct_ids
        ids = tail_ct_ids(cur, line_id, d, shift)
        if not ids:
            return []
        cur.execute("SAVEPOINT _peff_tail")
        cur.execute(f"SELECT is_ng, {mno_expr} AS mno FROM {ct} WHERE id = ANY(%s)", (ids,))
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT _peff_tail")
        t = (datetime.combine(datetime(2000, 1, 2).date(), slots[-1]["end_time"])
             - timedelta(seconds=1)).time()
        return [{"t": t, "is_ng": r["is_ng"], "mno": r["mno"]} for r in rows]
    except Exception as exc:
        print(f"[PEFF] shift tail skipped: {exc}")
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _peff_tail")
            cur.execute("RELEASE SAVEPOINT _peff_tail")
        except Exception:
            pass
        return []


def _gap_ot(cur, ct, d, slots, ot_slots, cycles, mno_expr=_PART_MNO):
    """-> (ot_slots, gap_cycles).  Never raises.
    Shifts before 2026-11-30 only; from then OT counts only when assigned."""
    try:
        if not slots:
            return ot_slots, []
        sec = lambda t: t.hour * 3600 + t.minute * 60 + t.second
        base_t = slots[0]["start_time"]
        start0 = datetime.combine(d, base_t)
        at = lambda t: start0 + timedelta(seconds=(sec(t) - sec(base_t)) % 86400)
        last = slots[-1]
        shift_end = at(last["start_time"]) + timedelta(seconds=(sec(last["end_time"]) - sec(last["start_time"])) % 86400)
        wins = []
        for s in ot_slots:
            a = at(s["start_time"])
            wins.append((s, a, a + timedelta(seconds=(sec(s["end_time"]) - sec(s["start_time"])) % 86400)))
        if not wins:
            wins.append((None, shift_end, shift_end + timedelta(minutes=OT_MAX_MIN)))
        own_ts = [at(c["t"]) for c in cycles]
        out_slots, gap_all = list(ot_slots), []
        for s, a, b in wins:
            cur.execute(f"SELECT ts, ts::time AS t, is_ng, {mno_expr} AS mno "
                        f"  FROM {ct} WHERE ts >= %s AND ts < %s AND shift_name = 'GAP' ORDER BY ts",
                        (a, b))
            gap = cur.fetchall()
            if not gap:
                continue
            pts = sorted([(r["ts"], r) for r in gap] + [(t, None) for t in own_ts if a <= t < b],
                         key=lambda x: x[0])
            if (pts[0][0] - a).total_seconds() > OT_RUN_GAP_MIN * 60:
                continue
            run = [pts[0]]
            for p in pts[1:]:
                if (p[0] - run[-1][0]).total_seconds() > OT_RUN_GAP_MIN * 60:
                    break
                run.append(p)
            if len(run) < OT_RUN_MIN_CYCLES:
                continue
            gap_run = [r for _, r in run if r is not None]
            gap_all.extend({"t": r["t"], "is_ng": r["is_ng"], "mno": r["mno"]} for r in gap_run)
            if s is None:                     # no OT bucket configured: shift end -> run end
                end = run[-1][0]
                end = end + timedelta(minutes=(5 - end.minute % 5) % 5 or 5, seconds=-end.second)
                out_slots.append({"slot_order": 999, "start_time": shift_end.time(), "end_time": end.time().replace(microsecond=0),
                                  "slot_label": f"{shift_end:%H:%M}-{end:%H:%M} OT", "plan_pieces": 0})
        return out_slots, gap_all
    except Exception as exc:
        print(f"[PEFF] GAP OT check skipped: {exc}")
        try:
            cur.connection.rollback()
        except Exception:
            pass
        return ot_slots, []


# ════════════════════════════════════════════════════════════════════
#  PER-SLOT LOSSES  (2026-09-22) — feeds the sheet's CORE JOB MAN HOUR rows
#  23 / 24, SEMI CORE JOB row 33, the hourly loss summary and the
#  "Summary Line Stop" box.
# ════════════════════════════════════════════════════════════════════
# breakdown / speed : the Hourly Report engine (routers.reports._slot_losses —
#                     andon-aware breakdown, SUM(ct - ideal) speed), so the
#                     sheet reads the same as that report.
# material / others : mes_status_log (one row per PLC status transition),
#                     each status held until the next row, mapped to a loss
#                     type through mes_status_mappings — the same mapping the
#                     collector's _update_status uses (status_map[old]["loss"]).
#
# Midnight: a B-shift slot after 00:00 happens on the NEXT calendar day while
# the shift keeps the previous record_date.  Slot times are therefore laid out
# in minutes since the shift start.  _slot_losses builds its windows as
# record_date + slot clock time, so it is called with the next day for the
# after-midnight slots (with the shift's own date those windows would land on
# the morning BEFORE the shift and read the previous night's losses).
# mes_status_log.record_date is the calendar date of each row (ts.date()), so
# it is read by ts window, not by record_date.
_LOSS_KEYS = ("breakdown", "speed", "material", "others",
              "setup", "change_over", "quality",
              "power")                 # 2026-12-03: plant power cut (routers/power_cut)
_MAX_WINDOWS = 10          # per slot, longest kept (a flapping status can log hundreds)


def _slot_datetimes(d, slots):
    """[(start_dt, end_dt)] for each slot, laid out from the shift's first slot."""
    if not slots:
        return []
    sec = lambda t: t.hour * 3600 + t.minute * 60 + t.second
    base = sec(slots[0]["start_time"])
    start0 = datetime.combine(d, slots[0]["start_time"])
    out = []
    for s in slots:
        a_off = (sec(s["start_time"]) - base) % 86400
        dur = (sec(s["end_time"]) - sec(s["start_time"])) % 86400
        a = start0 + timedelta(seconds=a_off)
        out.append((a, a + timedelta(seconds=dur)))
    return out


def _bd_slips(line_id, bounds):
    """2026-12-08 (operator: "breakdown hai uski detail show ho jaye … machine number and problem only from breakdown
    slip se and less 5 min wale ke liye user fill karega"): per slot, the line's Maintenance / Tool Room breakdown
    slips whose breakdown [B/D START, + down minutes) overlaps the slot — [{time, machine, problem, src}], in time
    order.  Slips are raised for breakdowns of 5 min and more; shorter calls keep the remark the user types.
    Read-only on maintenance_db; any failure just means no slip lines."""
    import psycopg2.extras
    from routers import prod_breakdown_slips as pbs
    res = [[] for _ in bounds]
    valid = [(a, b) for a, b in bounds if b > a]
    if not valid:
        return res
    lo, hi = min(a for a, _ in valid), max(b for _, b in valid)
    with get_conn() as conn:
        aliases = pbs._line_aliases(dict_cursor(conn))
        conn.rollback()
    mine = {k for k, v in aliases.items() if v == line_id}
    if not mine:
        return res
    with pbs._maint_conn() as mconn:
        mcur = mconn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        for src, tbl in pbs.SRC_TABLES.items():
            # a day either side: a slip dated the shift's first day can belong to the after-midnight hours
            mcur.execute(f"""SELECT id, line, machine_no, machine_name, bd_start_date, bd_start_time, mc_down_time_minutes,
                                    problem_reported_by_production, problem_observed_by_maintenance
                               FROM {tbl}
                              WHERE bd_start_date BETWEEN %s AND %s""",
                         (lo.date() - timedelta(days=1), hi.date()))
            for r in mcur.fetchall():
                if pbs._norm(r.get("line")) not in mine:
                    continue
                t0 = pbs._slip_anchor(r)
                if t0 is None or not r.get("bd_start_time"):
                    continue
                try:
                    down = max(1.0, float(r.get("mc_down_time_minutes") or 0))
                except (TypeError, ValueError):
                    down = 1.0
                t1 = t0 + timedelta(minutes=down)
                prob = " ".join(str(r.get("problem_reported_by_production") or "").split()) \
                    or " ".join(str(r.get("problem_observed_by_maintenance") or "").split())
                item = {"time": f"{t0:%H:%M}", "machine": " ".join(str(r.get("machine_no") or "").split()),
                        "problem": prob[:80], "src": src, "id": r["id"], "_t": t0}
                for i, (a, b) in enumerate(bounds):
                    if b > a and t0 < b and t1 > a:          # the breakdown runs in this hour
                        res[i].append(dict(item))
        mconn.rollback()
    for lst in res:
        lst.sort(key=lambda x: (x["_t"], x["machine"]))
        for x in lst:
            del x["_t"]
    return res


def _peff_losses(line_id, line_name, d, shift, slots):
    """One entry per slot: {label, breakdown_min, speed_min, material_min,
    others_min, setup_min, change_over_min, quality_min, remarks,
    windows:[{start, end, category, min}]}.  Read-only; never raises."""
    out = [{"label": s["slot_label"], **{f"{k}_min": 0.0 for k in _LOSS_KEYS},
            "remarks": "", "windows": []} for s in slots]
    if not slots:
        return out
    try:
        bounds = _slot_datetimes(d, slots)
    except Exception as exc:
        print(f"[PEFF] loss slots skipped: {exc}")
        return out
    wins = [[] for _ in slots]
    # 2026-12-01: a stopped period of the shift (routers/shift_runs) is no loss
    run_ctx = None
    try:
        from routers.shift_runs import context_safe as _sr_context, cut as _sr_cut
        with get_conn() as _rc_conn:
            run_ctx = _sr_context(dict_cursor(_rc_conn), line_id, d, shift)
            _rc_conn.rollback()
    except Exception as exc:
        print(f"[PEFF] run windows skipped: {exc}")

    def _clip(i, a, b, cat):
        """Add [a, b) clipped to slot i as a window; returns the seconds added."""
        sa, sb = bounds[i]
        x, y = max(a, sa), min(b, sb)
        if y <= x:
            return 0.0
        pieces = [(x, y, cat)] if run_ctx is None else _sr_cut([(x, y, cat)], run_ctx.stopped)
        tot = 0.0
        for p, q, c in pieces:
            wins[i].append((p, q, c))
            tot += (q - p).total_seconds()
        return tot

    # ── breakdown + speed (+ remarks): the Hourly Report engine ──────────
    try:
        from routers.reports import _slot_losses, _shift_remarks, _norm_slot
        groups = {}
        for i, (a, b) in enumerate(bounds):
            if b > a:          # a zero-length slot would read as 24 h in _slot_bounds
                groups.setdefault(a.date(), []).append(i)
        for day, idxs in groups.items():
            rs = [{"label": f"{bounds[i][0]:%H:%M}-{bounds[i][1]:%H:%M}"} for i in idxs]
            _slot_losses(line_id, day, shift, rs, run_date=d)
            for i, r in zip(idxs, rs):
                out[i]["breakdown_min"] = float(r.get("breakdown_loss") or 0.0) / 60.0
                out[i]["speed_min"] = float(r.get("speed_loss") or 0.0) / 60.0
        # _slot_losses matches shift_name = shift / NULL only, but the remark
        # screen saves shift_name '' — _shift_remarks (the Excel export's
        # reader) takes all three, keyed by the shift's own record_date.
        rem = {_norm_slot(k): v for k, v in (_shift_remarks(line_id, d, shift) or {}).items()}
        for i, s in enumerate(slots):
            out[i]["remarks"] = (rem.get(_norm_slot(s["slot_label"])) or "")[:300]
    except Exception as exc:
        print(f"[PEFF] breakdown/speed skipped: {exc}")
    # 2026-12-08: the breakdown slips of each hour (machine number + problem) for the Losses Detail
    try:
        for i, lst in enumerate(_bd_slips(line_id, bounds)):
            out[i]["bd_slips"] = lst
    except Exception as exc:
        print(f"[PEFF] breakdown slips skipped: {str(exc)[:160]}")

    start_dt = bounds[0][0]
    end_dt = max(b for _, b in bounds)
    stop = min(end_dt, datetime.now())

    # ── 2026-12-03 (operator): plant power cuts are their own loss "Power cut" — taken out of
    #    every other loss below and booked as power_min (speed comes from the Hourly Report
    #    engine, which already leaves them out) ────────────────────────────────────────────
    pw, _pc_cut = [], (lambda pieces, ivs: list(pieces))
    try:
        from routers.power_cut import power_ivs as _pc_ivs, cut_pieces as _pc_cut
        with get_conn() as _pc_conn:
            pw = _pc_ivs(dict_cursor(_pc_conn), line_id, start_dt, end_dt)
            _pc_conn.rollback()
    except Exception as exc:
        pw = []
        print(f"[PEFF] power-cut windows skipped: {exc}")

    # ── breakdown windows (same source _slot_losses reads) ───────────────
    try:
        ivs = []
        andon = False
        try:
            from routers.andon import andon_line_set, andon_breakdown_intervals, _norm
            andon = bool(line_name) and _norm(line_name) in andon_line_set()
        except Exception:
            andon = False
        if andon:
            ivs = andon_breakdown_intervals(line_name, start_dt, end_dt) or []
        else:
            with get_conn() as conn:
                cur = dict_cursor(conn)
                cur.execute("""
                    SELECT GREATEST(started_at, %s) AS a,
                           LEAST(COALESCE(ended_at, LOCALTIMESTAMP), %s) AS b
                      FROM mes_breakdowns
                     WHERE line_id=%s AND started_at < %s
                       AND COALESCE(ended_at, LOCALTIMESTAMP) > %s
                     ORDER BY 1""", (start_dt, end_dt, line_id, end_dt, start_dt))
                ivs = [(r["a"], r["b"]) for r in cur.fetchall() if r["a"] and r["b"]]
        merged = []
        for a, b in sorted(ivs):
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            elif b > a:
                merged.append((a, b))
        for a, b, _c in _pc_cut([(a, b, "breakdown") for a, b in merged], pw):
            for i in range(len(slots)):
                _clip(i, a, b, "breakdown")
    except Exception as exc:
        print(f"[PEFF] breakdown windows skipped: {exc}")

    # ── material / others (+ setup / change-over / quality) from the PLC
    #    status log ───────────────────────────────────────────────────────
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT status_name, loss_type FROM mes_status_mappings WHERE line_id=%s",
                        (line_id,))
            lmap = {(r["status_name"] or "").strip().upper(): r["loss_type"]
                    for r in cur.fetchall() if r["loss_type"]}
            rows = []
            if lmap and stop > start_dt:
                cur.execute("""
                    SELECT status, ts::timestamp AS t FROM mes_status_log
                     WHERE line_id=%s AND record_date BETWEEN %s AND %s
                       AND ts >= %s AND ts < %s
                     ORDER BY ts""",
                            (line_id, start_dt.date(), stop.date(), start_dt, stop))
                rows = cur.fetchall()
        for k, r in enumerate(rows):
            cat = lmap.get((r["status"] or "").strip().upper())
            if cat not in _LOSS_KEYS or cat in ("breakdown", "speed"):
                continue       # breakdown comes from the andon / breakdown log above
            a = r["t"]
            b = rows[k + 1]["t"] if k + 1 < len(rows) else stop
            if b <= a:
                continue
            for a2, b2, _c in _pc_cut([(a, b, cat)], pw):          # 3-Dec: not inside a power cut
                for i in range(len(slots)):
                    out[i][f"{cat}_min"] += _clip(i, a2, b2, cat) / 60.0
    except Exception as exc:
        print(f"[PEFF] status-log losses skipped: {exc}")

    # ── 2026-11-26 (operator: "isme andon se material, quality, model setup and others wala
    #    bhi loss fetch karwa de") — the andon Material / Quality / Model Setup / Other Loss
    #    calls, counted the way the dashboard's hourly loss breakup counts them
    #    (routers.lines._hourly_loss_core 4a): only the time the line was not producing,
    #    breaks taken out, the collector's own shift-start setup minutes not counted twice;
    #    added to the PLC status-log minutes above.  Breakdown (Maintenance / Toolroom)
    #    already comes from the andon (_slot_losses + the windows above).
    try:
        from routers.andon import (andon_line_set, andon_lost_intervals, _carve_setup, ANDON_NONBD,
                                   SHIFT_START_SETUP_S, _norm as _anorm)
        if line_name and _anorm(line_name) in andon_line_set():
            lost, _slow = andon_lost_intervals(line_name, start_dt, end_dt)
            lost = _carve_setup(lost or [], start_dt + timedelta(seconds=SHIFT_START_SETUP_S))
            lost = _pc_cut(lost, pw)                                # 3-Dec: not inside a power cut
            for a, b, cat in lost:
                if cat not in ANDON_NONBD or b <= a:       # 2026-12-12: + change over (Model Setup)
                    continue
                for i in range(len(slots)):
                    out[i][f"{cat}_min"] += _clip(i, a, b, cat) / 60.0
            # 2026-12-19 (operator): the part of each hour's Others that is a plant event (an Other Loss call whose
            # Remarks is Open House Meeting / Health Checkup / Blood Donation Camp): still counted under Others above;
            # the sheet adds its man-hours to row 32 and the Track Record takes it out of the working time.
            # event_min / events / ot_hour are only written for an hour that has one.
            try:
                from routers.andon import others_event_calls, event_pieces
                for a, b, name in event_pieces(lost, others_event_calls(line_id, line_name, start_dt, end_dt)):
                    for i in range(len(slots)):
                        sa, sb = bounds[i]
                        x, y = max(a, sa), min(b, sb)
                        if y <= x:
                            continue
                        pieces = [(x, y, "e")] if run_ctx is None else _sr_cut([(x, y, "e")], run_ctx.stopped)
                        m = sum((q - p).total_seconds() for p, q, _c in pieces) / 60.0
                        if m <= 0:
                            continue
                        o = out[i]
                        o["event_min"] = o.get("event_min", 0.0) + m
                        ev = o.setdefault("events", {})
                        ev[name] = ev.get(name, 0.0) + m
            except Exception as exc:
                print(f"[PEFF] others events skipped: {str(exc)[:160]}")
    except Exception as exc:
        print(f"[PEFF] andon losses skipped: {exc}")

    # ── 2026-12-03: the power cut itself ──
    for a, b in pw:
        for i in range(len(slots)):
            out[i]["power_min"] += _clip(i, a, b, "power") / 60.0

    # ── tidy: rounding + windows (merge touching pieces, keep the longest) ──
    for i, o in enumerate(out):
        for k in _LOSS_KEYS:
            # 3 decimals so the sheet's 1-decimal minutes are not rounded twice;
            # a negative speed "loss" (cycles faster than ideal) is no loss.
            o[f"{k}_min"] = round(max(0.0, o[f"{k}_min"]), 3)
        if "event_min" in o:                       # 2026-12-19: plant events inside Others (never above it)
            o["event_min"] = round(min(o["event_min"], o["others_min"]), 3)
            o["events"] = [{"name": n, "min": round(v, 2)} for n, v in sorted(o["events"].items(), key=lambda t: -t[1])]
            if int(slots[i].get("slot_order") or 0) >= 900:
                o["ot_hour"] = True                # an OT hour: the Track Record takes it out of OT time
            if o["event_min"] <= 0:
                for k in ("event_min", "events", "ot_hour"):
                    o.pop(k, None)
        ws = []
        for x, y, cat in sorted(wins[i]):
            if ws and ws[-1][2] == cat and (x - ws[-1][1]).total_seconds() <= 1:
                ws[-1] = (ws[-1][0], max(y, ws[-1][1]), cat)
            else:
                ws.append((x, y, cat))
        ws = sorted(ws, key=lambda w: (w[1] - w[0]), reverse=True)[:_MAX_WINDOWS]
        o["windows"] = [{"start": f"{x:%H:%M}", "end": f"{y:%H:%M}", "category": cat,
                         "min": round((y - x).total_seconds() / 60.0, 2)}
                        for x, y, cat in sorted(ws)]
    return out


# ════════════════════════════════════════════════════════════════════
#  Work-Center alignment panel  (line ↔ WC base code)
# ════════════════════════════════════════════════════════════════════
@router.get("/workcenters")
def list_workcenters(user=Depends(get_current_user)):
    """Every line with its saved PEFF work-center base code, plus the list
    of choices for the dropdown."""
    _ensure_wc_col()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT id, line_name, COALESCE(line_code,'') line_code,
                              COALESCE(peff_wc,'') peff_wc
                         FROM mes_lines
                        WHERE COALESCE(is_active, TRUE)
                        ORDER BY line_name""")
        lines = [{"line_id": r["id"], "line_name": r["line_name"],
                  "line_code": r["line_code"], "wc": r["peff_wc"]}
                 for r in cur.fetchall()]
    # 19-Nov: codes added on Standard Data → Work Centre show here too
    from routers.standard_data import wc_choices
    return {"choices": wc_choices(l["wc"] for l in lines), "lines": lines}


class WCSave(BaseModel):
    line_id: int
    wc: str = ""


@router.post("/workcenter")
def save_workcenter(body: WCSave, admin=Depends(require_admin)):
    """Set (or clear) a line's PEFF work-center base code."""
    _ensure_wc_col()
    from routers.standard_data import WC_RE, wc_log
    wc = (body.wc or "").strip().upper()
    if wc and wc not in WC_CHOICES and not WC_RE.match(wc):     # 19-Nov: own codes allowed (Standard Data)
        raise HTTPException(400, f"unknown work-center: {wc}")
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT NULLIF(TRIM(peff_wc), '') FROM mes_lines WHERE id=%s", (body.line_id,))
        old = (cur.fetchone() or [None])[0]
        cur.execute("UPDATE mes_lines SET peff_wc=%s WHERE id=%s",
                    (wc or None, body.line_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "line not found")
        if old != (wc or None):
            wc_log(cur, body.line_id, old, wc or None, (admin or {}).get("username"))
        conn.commit()
    return {"ok": True, "line_id": body.line_id, "wc": wc}

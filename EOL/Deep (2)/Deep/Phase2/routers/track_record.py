"""
routers/track_record.py — MES data for the Control Board's Track Record Sheet.
2026-11-06.

GET /api/standard-data/track-record/sheet?line_id=<id>&month=YYYY-MM

For every day of the month and shift A / B (operator's definitions, 6-Nov):
  A  regular man-hour (min) = regular working minutes × operators
       regular working minutes = shift span − scheduled breaks (470 on SS / Rec)
       operators = distinct operators in Shift Allocation (line leader not
       counted); an unsaved shift borrows the latest saved same-shift crew of
       the same Monday–Sunday week, as the Hourly Sheet does
  B  OT man-hour (min) = OT minutes actually run × operators
       OT = the continuous run of cycles right after the shift end (first
       cycle within 15 min, no gap over 15 min, at least 20 cycles — the PEFF
       rule), up to the next production shift, minus breaks; cycles made
       before OT was switched on (logged GAP) count too
  C  A + B          D  regular OK parts          E  OT OK parts
  F  D + E          G  C / F × 60, one decimal
  M1 machine inspection = the collector's shift-start setup (loss_setup_seconds)
  M2 change over = andon "Model Setup"    M4 quality  = andon "Quality"
  M5 no parts    = andon "Material"       M6 others   = andon "Other Loss" (+ unknown types)
       andon = button time, cut to the shift window
  M3 stop time M/C = maintenance slips (auto + manual, overlaps merged)
                     + tool-room slips, cut to the shift window
  S1 line leader of the shift (signature image from Employee Master)
Only finished shifts with at least 50 OK parts are filled (stray / test cycles
on a holiday gave G = 9400; a running shift paired a full day's man-hours with
half a day's parts).
2026-12-01 (operator): a line that ran only part of the shift — the shift's STOPPED periods
(routers/shift_runs: closed on Shift Compile while running, until it ran again) are left out
of A (regular minutes) and of M2-M6 (losses are counted in the run time only).
2026-12-02 (operator): the parts made up to 5 min after the shift end that routers/shift_tail
added to the shift (no OT assigned: 17:15-17:20 / 03:15-03:20) count in D as well, the same
cycles the shift total and the Hourly Sheet count; they are taken out of the OT run.
2026-12-03 (operator: "jo loss hourly sheet me ho wahi track sheet me ho"): M1-M6 are the Hourly
Sheet's losses for the shift (its saved copy, mes_peff_history; every hour column, OT included):
  M1 machine inspection = the shift-start setup part of Hourly "Model Setup" (up to the
                          collector's loss_setup_seconds)
  M2 change over        = the rest of Hourly "Model Setup" (M1 + M2 = Hourly Model Setup)
  M3 stop time M/C = Hourly Breakdown     M4 quality = Hourly Quality
  M5 no parts      = Hourly Material      M6 others  = Hourly Others + Hourly Speed (+ Power cut, 3-Dec)
A shift whose copy is not saved yet (10 min after the end) reads the live Hourly Sheet; a shift
whose sheet does not show every loss type (copies before 26-Nov) keeps the andon / slip rule above.
2026-12-04 (operator: YNC_SS 3-Dec B showed OT here, none on the Hourly Sheet, none run): from 1-Dec
B / E follow the auto-OT decision (routers/auto_ot, the one the Hourly Sheet shows):
  ot          E = its OK parts, OT minutes = shift end -> its last part, minus breaks
  trial/none  no OT (E = 0, B = 0)
  assigned    manual OT: the run rule above
A finished shift not judged yet is judged here (read-only); older shifts without a decision keep
the run rule.
2026-12-23 (operator: "ywd ss ke liye 2 track record sheet banegi OTR and INR … shift end me inr model ki total
production se time calculate karna hai … working time = total production / (60 / cycle time in sec) … outer ke liye
470 - inr time … decimal me aata hai toh whole number"; chose: OT the same way, losses by the model running, own weekly
signs / comments, the MANAGEMENT tile opens OTR): a line running two models (SPLIT_LINES, from SPLIT_FROM) has one
sheet per model, ?part=OTR (default) | INR.  The model of every cycle = the PLC model log (mes_line_model_log).
  operators = SPLIT_OPS (YWD_SS: 4 on OTR, 3 on INR; operator 23-Dec), not the Shift Allocation count
  INR  A = round(INR OK parts x INR cycle time / 60) x operators     (Standard Data cycle time 2 = INR, in force then)
       B = round(INR OT parts x INR cycle time / 60) x operators
  OTR  A = (the regular minutes A used before - INR minutes) x operators, B = (OT minutes - INR OT minutes) x operators
  D / E = that model's parts; M1-M6 = the Hourly Sheet's minutes while that model ran (a loss window: the model at its
  middle; the rest of an hour, e.g. speed: the model that made most of that hour's parts); M1 (shift-start inspection)
  = the model of the shift's first part.  A model with no part in a shift: that day stays empty on its sheet and its
  losses go on the other sheet.  INR typed boxes / loss reasons = control_board_cells doc INR_DOC, admin day changes
  shift_name "A-I" / "B-I".  No INR cycle time in Standard Data -> A, B, C, G stay empty on both sheets.
Read-only: MES DB + maintenance_db, nothing is written.
"""
from __future__ import annotations

import calendar
import re
from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code
from routers.andon import _maint_conn, _merge, _loss_of, andon_keys, _NORM_SQL
import maint_compat              # 25-Nov-2026: maintenance_db schema change -> old column names via maint_compat.src()

router = APIRouter(prefix="/api/standard-data", tags=["standard-data"])

SHIFTS = ("A", "B")
OT_START_GAP = timedelta(minutes=15)     # first OT cycle within 15 min of the shift end
OT_MAX_GAP = timedelta(minutes=15)       # the run ends at the first gap over 15 min
OT_MIN_CYCLES = 20
OT_TAIL = timedelta(minutes=5)           # 2026-12-05: OT starts 5 min after the shift end (03:20 / 17:20)
BURST_PER_MIN = 10                       # restart backfill writes ~500 rows in 1-2 min
MIN_PARTS = 50                           # fewer = stray / test cycles, not a worked shift
HS_KEYS = ("breakdown", "speed", "material", "quality", "setup", "others",
           "power", "change_over")       # what the Hourly Sheet shows (3-Dec: + power cut; 12-Dec: + change over)
HS_LIVE_MAX = 2                          # shifts per request read from the live Hourly Sheet (no copy yet)
HS_LIVE_AGE = timedelta(hours=36)        # ... only shifts that ended this recently
AOT_LIVE_AGE = timedelta(hours=36)       # a shift not auto-OT-judged yet is judged here only this recently
# 2026-12-23: two-model lines (see the module docstring)
SPLIT_LINES = {"YWD-SS": ("OTR", "INR")}  # mes_lines.line_code -> its sheets (Standard Data pair 1, pair 2)
SPLIT_FROM = "2026-12"                    # from December 2026; earlier months keep one sheet
# 2026-12-23 (operator: "inr me 3 manpower and otr me 4 manpower"): a two-model
# line's man-minutes use this fixed manpower per model (not the Shift Allocation count), every split month
SPLIT_OPS = {"YWD-SS": {"OTR": 4, "INR": 3}}
INR = "INR"
INR_SHIFT = "-I"                          # mes_track_record_admin.shift_name of an INR day: "A-I" / "B-I"
INR_DOC = "track-record-inr"              # INR typed boxes (control_board_cells), weekly signs (cb_approval)


def split_parts(line_code, month: Optional[str] = None):
    """("OTR", "INR") for a two-model line in that month (None = this month), else None."""
    p = SPLIT_LINES.get(str(line_code or "").strip().upper())
    if not p:
        return None
    return p if (month or date.today().strftime("%Y-%m")) >= SPLIT_FROM else None


def split_line_ids(cur) -> set:
    cur.execute("SELECT id FROM mes_lines WHERE upper(line_code) = ANY(%s)", (list(SPLIT_LINES),))
    return {int(r["id"] if isinstance(r, dict) else r[0]) for r in cur.fetchall()}


def inr_lines_between(cur, a: date, b: date) -> set:
    """The two-model lines that made INR parts on production days a..b (cb_approval: the INR sheet's week has
    entries).  Read-only; stops at the first INR part."""
    cur.execute("SELECT id, line_code, db_table_name FROM mes_lines WHERE upper(line_code) = ANY(%s)", (list(SPLIT_LINES),))
    out = set()
    for r in cur.fetchall():
        if not (split_parts(r["line_code"], a.strftime("%Y-%m")) or split_parts(r["line_code"], b.strftime("%Y-%m"))):
            continue
        ct = f"{r['db_table_name'] or ''}_ct_log"
        if not _table_exists(cur, ct):
            continue
        cur.execute(f"""SELECT 1 FROM {ct} k
                         CROSS JOIN LATERAL (SELECT upper(m.model_name) AS mn FROM mes_line_model_log m
                                              WHERE m.line_id = %s AND m.started_at <= k.ts
                                              ORDER BY m.started_at DESC LIMIT 1) z
                         WHERE k.record_date BETWEEN %s AND %s AND NOT COALESCE(k.is_ng, FALSE)
                           AND z.mn ~ '(INR|INNER)' AND z.mn !~ '(OTR|OUTER)'
                         LIMIT 1""", (r["id"], a, b))
        if cur.fetchone():
            out.add(int(r["id"]))
    return out


def _half_up(x: float) -> int:
    """200.5 -> 201 (whole minutes, operator: "200.16 aaya toh 200")."""
    return int(x + 0.5)


def _tag(model_name) -> str:
    """OTR / INR of a PLC model name (as routers.lines._model_tag); unknown = OTR."""
    m = str(model_name or "").upper()
    if "OTR" in m or "OUTER" in m:
        return "OTR"
    return INR if ("INR" in m or "INNER" in m) else "OTR"


class _Models:
    """The model running at any time, from the PLC model log."""
    def __init__(self, changes):
        self.t = [c[0] for c in changes]
        self.g = [c[1] for c in changes]

    def at(self, ts) -> str:
        i = bisect_right(self.t, ts) - 1
        return self.g[i] if i >= 0 else "OTR"

    def cut(self, ivs, want: str) -> list:
        """The pieces of intervals during which `want` ran."""
        out = []
        for a, b in ivs:
            pts = [a] + [t for t in self.t if a < t < b] + [b]
            out += [(x, y) for x, y in zip(pts, pts[1:]) if y > x and self.at(x) == want]
        return out


def _model_changes(cur, line_id: int, w0: datetime, w1: datetime) -> _Models:
    cur.execute("""(SELECT model_name, started_at FROM mes_line_model_log
                     WHERE line_id = %s AND started_at < %s ORDER BY started_at DESC LIMIT 1)
                   UNION ALL
                   (SELECT model_name, started_at FROM mes_line_model_log
                     WHERE line_id = %s AND started_at >= %s AND started_at < %s ORDER BY started_at)""",
                (line_id, w0, line_id, w0, w1))
    rows = sorted((r["started_at"].replace(tzinfo=None), _tag(r["model_name"])) for r in cur.fetchall() if r["started_at"])
    return _Models(rows)


class _Cycles:
    """One shift's OK cycles with their model: which model made most parts in an hour."""
    def __init__(self, items):
        items = sorted(items)
        self.t = [x[0] for x in items]
        self.g = [x[1] for x in items]

    def top(self, a, b):
        i, j = bisect_left(self.t, a), bisect_left(self.t, b)
        if j <= i:
            return None
        n = sum(1 for g in self.g[i:j] if g == INR)
        return INR if n * 2 > (j - i) else "OTR"


_HOUR_RE = re.compile(r"(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})")


def _split_hourly(rows, co_pc, s0: datetime, models: _Models, cyc: _Cycles) -> dict:
    """One shift's Hourly Sheet minutes per model, {"OTR": hl, "INR": hl} (hl as _hourly_saved gives one).
    A loss window -> the model running at its middle; the rest of an hour's minutes of a type (speed has no
    window; a copy keeps 10 windows an hour) -> the model that made most of that hour's parts (none: mid-hour)."""
    out = {g: {**{k: 0.0 for k in HS_KEYS}, "ev_reg": 0.0, "ev_ot": 0.0, "co_pc": bool(co_pc)} for g in ("OTR", INR)}

    def clock(hhmm):
        try:
            t = datetime.strptime(str(hhmm or "").strip()[:5], "%H:%M").time()
        except ValueError:
            return None
        x = datetime.combine(s0.date(), t)
        return x + timedelta(days=1) if x < s0 - timedelta(minutes=30) else x

    for x in rows or []:
        if not isinstance(x, dict):
            continue
        mh = _HOUR_RE.search(str(x.get("label") or ""))
        h0, h1 = (clock(mh.group(1)), clock(mh.group(2))) if mh else (None, None)
        if h0 and h1 and h1 <= h0:
            h1 += timedelta(days=1)
        htag = (cyc.top(h0, h1) or models.at(h0 + (h1 - h0) / 2)) if (h0 and h1) else "OTR"
        win = {g: {k: 0.0 for k in HS_KEYS} for g in out}
        for w in x.get("windows") or []:
            k = w.get("category") if isinstance(w, dict) else None
            if k not in HS_KEYS:
                continue
            a, b = clock(w.get("start")), clock(w.get("end"))
            if a is None:
                continue
            if b is None or b < a:
                b = a
            win[models.at(a + (b + timedelta(minutes=1) - a) / 2)][k] += max(0.0, float(w.get("min") or 0))
        for k in HS_KEYS:
            tot = max(0.0, float(x.get(f"{k}_min") or 0))
            ws = win["OTR"][k] + win[INR][k]
            f = tot / ws if ws > tot else 1.0
            for g in out:
                out[g][k] += win[g][k] * f
            out[htag][k] += max(0.0, tot - ws)
        out[htag]["ev_ot" if x.get("ot_hour") else "ev_reg"] += max(0.0, float(x.get("event_min") or 0))
    return out


def _hourly_rows(cur, line_id: int, m0: date, m1: date) -> dict:
    """{(date, shift): (hour rows, co_pc)} of the saved Hourly Sheet copies (copies as _hourly_saved reads)."""
    if not _table_exists(cur, "mes_peff_history"):
        return {}
    cur.execute("""
        SELECT h.prod_date, h.shift, e.value -> 'losses' AS losses, (e.value ->> 'loss_co_pc') = 'true' AS co_pc
          FROM mes_peff_history h
          CROSS JOIN LATERAL jsonb_each(h.data) e
         WHERE h.line_id = %s AND h.prod_date BETWEEN %s AND %s AND h.shift IN ('A', 'B')
           AND e.key LIKE '/api/peff/data%%' AND jsonb_typeof(e.value) = 'object'
           AND jsonb_typeof(e.value -> 'losses') = 'array'
           AND (e.value ->> 'loss_andon_types') = 'true'""", (line_id, m0, m1))
    out: dict = {}
    for r in cur.fetchall():
        k = (r["prod_date"], r["shift"])
        rows, co = out.get(k, ([], False))
        out[k] = (rows + list(r["losses"] or []), co or bool(r["co_pc"]))
    return out


def _t(v) -> time:
    """time / timetz → naive time."""
    return v.replace(tzinfo=None) if isinstance(v, time) else v


def _window(d: date, cfg: dict):
    s0 = datetime.combine(d, _t(cfg["start_time"]))
    s1 = datetime.combine(d, _t(cfg["end_time"]))
    if cfg.get("crosses_midnight") or s1 <= s0:
        s1 += timedelta(days=1)
    return s0, s1


def _break_windows(breaks: list, shift: str | None, around: date):
    """Break intervals near `around` (day before .. day after); shift=None = all."""
    out = []
    for b in breaks:
        app = re.sub(r"\s", "", b.get("applies_to_shifts") or "")
        if shift and app and shift not in app.split(","):
            continue
        for k in (-1, 0, 1):
            dd = around + timedelta(days=k)
            x = datetime.combine(dd, _t(b["start_time"]))
            y = datetime.combine(dd, _t(b["end_time"]))
            if b.get("crosses_midnight") or y <= x:
                y += timedelta(days=1)
            out.append((x, y))
    return _merge(out)


def _overlap_s(a: datetime, b: datetime, ivs) -> float:
    return sum(max(0.0, (min(b, y) - max(a, x)).total_seconds()) for x, y in ivs)


def _clip_minutes(ivs, a: datetime, b: datetime) -> float:
    return sum(max(0.0, (min(b, y) - max(a, x)).total_seconds()) for x, y in ivs) / 60.0


def _table_exists(cur, name: str) -> bool:
    if not name or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        return False
    cur.execute("SELECT to_regclass(%s) AS t", (name,))
    return bool((cur.fetchone() or {}).get("t"))


def _ot_run(post: list, s1: datetime, n_start: datetime):
    """OT run after the shift end from (ts, is_ng) cycles → (end_ts, ok_count) or None."""
    pts = [p for p in post if s1 <= p[0] < n_start]
    if not pts:
        return None
    per_min: dict = {}
    for ts, _ in pts:
        k = ts.replace(second=0, microsecond=0)
        per_min[k] = per_min.get(k, 0) + 1
    pts = [p for p in pts if per_min[p[0].replace(second=0, microsecond=0)] <= BURST_PER_MIN]
    if not pts or pts[0][0] - s1 > OT_START_GAP:
        return None
    run = [pts[0]]
    for p in pts[1:]:
        if p[0] - run[-1][0] > OT_MAX_GAP:
            break
        run.append(p)
    if len(run) < OT_MIN_CYCLES:
        return None
    return run[-1][0], sum(1 for _, ng in run if not ng)


def _auto_ot(cur, line: dict, cfgs: dict, m0: date, m1: date) -> dict:
    """2026-12-04: {(date, shift): (status, ok, last_ts)} — the auto-OT decisions (mes_auto_ot) from
    1-Dec; a finished shift not judged yet is judged here, read-only.  {} when unavailable."""
    try:
        from routers import auto_ot
    except Exception:
        return {}
    d0 = max(m0, auto_ot.AUTO_FROM)
    if m1 < d0:
        return {}
    out: dict = {}
    try:
        cur.execute("SAVEPOINT _tr_aot")
        rows: dict = {}
        if _table_exists(cur, "mes_auto_ot"):
            cur.execute("""SELECT record_date, shift_name, status, ok, ct_table, ct_ids, win_start FROM mes_auto_ot
                            WHERE line_id = %s AND record_date BETWEEN %s AND %s""", (line["id"], d0, m1))
            rows = {(r["record_date"], r["shift_name"]): dict(r) for r in cur.fetchall()}
        now = datetime.now()
        if _table_exists(cur, f"{line.get('db_table_name') or ''}_ct_log"):
            d = d0
            while d <= min(m1, now.date()):
                for sh in SHIFTS:
                    if sh in cfgs and (d, sh) not in rows:
                        s1 = _window(d, cfgs[sh])[1]
                        if s1 <= now and now - s1 < AOT_LIVE_AGE:
                            rows[(d, sh)] = auto_ot.judge(cur, dict(line), d, sh)
                d += timedelta(days=1)
        for k, r in rows.items():
            last = None
            if r["status"] == "ot" and r.get("ct_ids") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", r.get("ct_table") or ""):
                cur.execute(f"SELECT MAX(ts) AS t FROM {r['ct_table']} WHERE id = ANY(%s)",
                            ([int(i) for i in r["ct_ids"]],))
                last = (cur.fetchone() or {}).get("t")
            ws = r.get("win_start")
            out[k] = (r["status"], int(r.get("ok") or 0), last.replace(tzinfo=None) if last else None,
                      ws.replace(tzinfo=None) if ws else None)
        cur.execute("RELEASE SAVEPOINT _tr_aot")
    except Exception as e:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _tr_aot")
            cur.execute("RELEASE SAVEPOINT _tr_aot")
        except Exception:
            pass
        print(f"[TRACK] auto-OT decisions not read for line {line.get('id')}: {str(e)[:120]}", flush=True)
        return {}
    return out


def _ot_fix(cur, line_id: int, m0: date, m1: date) -> dict:
    """2026-12-05 (operator): {(date, shift): (reg_add, ot_ok, ot_end)} from mes_track_ot_fix — parts the
    PLC counted while the server could not reach it (5-Dec 03:10-08:31 network outage, 4-Dec B OT): no
    cycles in the ct_log, so no auto-OT decision.  reg_add goes into D, ot_ok into E with OT minutes up to
    ot_end.  Track Record only; {} when the table is absent."""
    try:
        cur.execute("SAVEPOINT _tr_fix")
        out: dict = {}
        if _table_exists(cur, "mes_track_ot_fix"):
            cur.execute("""SELECT record_date, shift_name, reg_add, ot_ok, ot_end FROM mes_track_ot_fix
                            WHERE line_id = %s AND record_date BETWEEN %s AND %s""", (line_id, m0, m1))
            out = {(r["record_date"], r["shift_name"]): (int(r["reg_add"] or 0), int(r["ot_ok"] or 0),
                                                         r["ot_end"]) for r in cur.fetchall()}
        cur.execute("RELEASE SAVEPOINT _tr_fix")
        return out
    except Exception as e:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _tr_fix")
            cur.execute("RELEASE SAVEPOINT _tr_fix")
        except Exception:
            pass
        print(f"[TRACK] OT fixes not read for line {line_id}: {str(e)[:120]}", flush=True)
        return {}


def _ot_window_end(sh: str, s1: datetime):
    """2026-12-05 (operator: "OT working hour 170 min ke according", all zones): the end of the shift's OT
    window (routers/auto_ot.HOURS: night 03:20-06:20, day 17:20-18:20) after the shift end s1, or None."""
    try:
        from routers.auto_ot import HOURS
        hs = HOURS.get(sh) or []
        if not hs:
            return None
        d = datetime.combine(s1.date(), hs[-1][2])
        return d + timedelta(days=1) if d <= s1 else d
    except Exception:
        return None


def _hourly_saved(cur, line_id: int, m0: date, m1: date) -> dict:
    """{(date, shift): {breakdown, speed, material, quality, setup, others}} — the minutes each saved
    Hourly Sheet shows, summed over its hour columns.  Copies without loss_andon_types are skipped."""
    if not _table_exists(cur, "mes_peff_history"):
        return {}
    sums = ", ".join(f"SUM(COALESCE((x->>'{k}_min')::float, 0)) AS {k}" for k in HS_KEYS)
    # 2026-12-19: plant-event minutes inside Others (Open House Meeting …), regular hours / OT hours
    sums += (", SUM(CASE WHEN (x->>'ot_hour') = 'true' THEN 0 ELSE COALESCE((x->>'event_min')::float, 0) END) AS ev_reg"
             ", SUM(CASE WHEN (x->>'ot_hour') = 'true' THEN COALESCE((x->>'event_min')::float, 0) ELSE 0 END) AS ev_ot")
    cur.execute(f"""
        SELECT h.prod_date, h.shift, {sums}, bool_or((e.value ->> 'loss_co_pc') = 'true') AS co_pc
          FROM mes_peff_history h
          CROSS JOIN LATERAL jsonb_each(h.data) e
          CROSS JOIN LATERAL jsonb_array_elements(e.value -> 'losses') x
         WHERE h.line_id = %s AND h.prod_date BETWEEN %s AND %s AND h.shift IN ('A', 'B')
           AND e.key LIKE '/api/peff/data%%' AND jsonb_typeof(e.value) = 'object'
           AND jsonb_typeof(e.value -> 'losses') = 'array'
           AND (e.value ->> 'loss_andon_types') = 'true'
         GROUP BY 1, 2""", (line_id, m0, m1))
    return {(r["prod_date"], r["shift"]): {**{k: max(0.0, float(r[k] or 0)) for k in HS_KEYS}, "co_pc": bool(r["co_pc"]),
                                           "ev_reg": max(0.0, float(r["ev_reg"] or 0)),
                                           "ev_ot": max(0.0, float(r["ev_ot"] or 0))}
            for r in cur.fetchall()}


def _hourly_live(line_id: int, d: date, sh: str, raw: bool = False):
    """The same minutes from the live Hourly Sheet (routers.peff.peff_data); None when unavailable.
    raw (2026-12-23, two-model lines): (hour rows, co_pc) instead."""
    try:
        from routers.peff import peff_data
        from routers.peff_history import _SVC_USER
        data = peff_data(line_id=line_id, date=d.isoformat(), shift=sh, user=dict(_SVC_USER))
        if not data.get("loss_andon_types"):
            return None
        if raw:
            return list(data.get("losses") or []), bool(data.get("loss_co_pc"))
        out = {k: 0.0 for k in HS_KEYS}
        out["ev_reg"] = out["ev_ot"] = 0.0
        for x in data.get("losses") or []:
            for k in HS_KEYS:
                out[k] += max(0.0, float(x.get(f"{k}_min") or 0))
            out["ev_ot" if x.get("ot_hour") else "ev_reg"] += max(0.0, float(x.get("event_min") or 0))   # 2026-12-19
        out["co_pc"] = bool(data.get("loss_co_pc"))
        return out
    except Exception as e:
        print(f"[TRACK] live Hourly Sheet losses not read for line {line_id} {d} {sh}: {str(e)[:120]}", flush=True)
        return None


def _hourly_m(hl: dict, setup_s: float) -> dict:
    """Hourly Sheet minutes -> M1-M6 (operator's mapping, 3-Dec); M1 + M2 = Hourly Model Setup."""
    su = hl["setup"]
    m1 = round(min(setup_s / 60.0, su))
    if hl.get("co_pc"):
        # 2026-12-12 (operator; "jo loss hourly sheet me ho wahi track sheet me ho"): the Hourly Sheet shows the andon
        # Model Setup calls as Change over (O) and the power cut as breakdown (E): M2 = the rest of Model Setup + Change
        # over, M3 = Breakdown + Power cut, M6 = Others + Speed.
        return {"M1": m1, "M2": max(0, round(su) - m1) + round(hl.get("change_over", 0.0)),
                "M3": round(hl["breakdown"] + hl.get("power", 0.0)),
                "M4": round(hl["quality"]), "M5": round(hl["material"]),
                "M6": round(hl["others"] + hl["speed"])}
    return {"M1": m1, "M2": max(0, round(su) - m1), "M3": round(hl["breakdown"]),
            "M4": round(hl["quality"]), "M5": round(hl["material"]),
            "M6": round(hl["others"] + hl["speed"] + hl.get("power", 0.0))}    # 3-Dec: power cut under Others


def _slip_ivs(rows) -> list:
    out = []
    for r in rows:
        try:
            a = datetime.combine(r["bd_start_date"], datetime.strptime(str(r["bd_start_time"]).strip()[:5], "%H:%M").time())
        except Exception:
            continue
        b = None
        if r.get("bd_ok_time"):
            try:
                b = datetime.combine(r.get("bd_end_date") or r["bd_start_date"],
                                     datetime.strptime(str(r["bd_ok_time"]).strip()[:5], "%H:%M").time())
            except Exception:
                b = None
        if b is None and r.get("mc_down_time_minutes"):
            b = a + timedelta(minutes=float(r["mc_down_time_minutes"]))
        if b is not None and b < a:
            b += timedelta(days=1)
        if b is not None and b > a:
            out.append((a, b))
    return out


@router.get("/track-record/sheet")
def track_record_sheet(line_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
                       part: Optional[str] = Query(None, pattern=r"^(OTR|INR)$"),
                       user=Depends(get_current_user)):
    part = part.upper() if isinstance(part, str) and part else None      # a direct call: no part = OTR / one sheet
    y, m = int(month[:4]), int(month[5:7])
    if not (1 <= m <= 12):
        raise HTTPException(400, "month must be YYYY-MM")
    ndays = calendar.monthrange(y, m)[1]
    m0, m1 = date(y, m, 1), date(y, m, ndays)
    today = date.today()

    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, line_name, line_code, db_table_name, zone_id FROM mes_lines WHERE id = %s", (line_id,))
        line = cur.fetchone()
        if not line:
            raise HTTPException(404, "Line not found")
        # 2026-12-23: a two-model line has one sheet per model (SPLIT_LINES)
        parts = split_parts(line.get("line_code"), month)
        if part == INR and not parts:
            raise HTTPException(400, "This line has one Track Record Sheet")
        want = (part or parts[0]) if parts else None
        fixed_ops = (SPLIT_OPS.get(str(line.get("line_code") or "").strip().upper()) or {}).get(want) if parts else None
        cur.execute("""SELECT shift_name, start_time, end_time, crosses_midnight, is_production
                         FROM mes_shift_configs WHERE line_id = %s""", (line_id,))
        cfgs = {r["shift_name"]: r for r in cur.fetchall()}
        prod_cfgs = [c for k, c in cfgs.items()
                     if not k.upper().startswith("GAP") and c.get("is_production") is not False]
        # breaks; a line without its own (YNC / YSD Recliner) borrows its zone's
        cur.execute("SELECT * FROM mes_break_configs WHERE line_id = %s", (line_id,))
        breaks = cur.fetchall()
        if not breaks and line.get("zone_id"):
            cur.execute("""SELECT b.* FROM mes_break_configs b
                             JOIN mes_lines l ON l.id = b.line_id
                            WHERE l.zone_id = %s
                              AND b.line_id = (SELECT b2.line_id FROM mes_break_configs b2
                                                 JOIN mes_lines l2 ON l2.id = b2.line_id
                                                WHERE l2.zone_id = %s ORDER BY b2.line_id LIMIT 1)""",
                        (line["zone_id"], line["zone_id"]))
            breaks = cur.fetchall()

        tbl = line.get("db_table_name") or ""
        ct = f"{tbl}_ct_log"
        reg_cnt: dict = {}
        reg_ts: dict = {}                 # 2026-12-23 two-model line: {(date, shift): [OK cycle times]}
        post: list = []
        if _table_exists(cur, ct):
            # regular OK parts: shift-tagged cycles inside the shift window
            for sh in SHIFTS:
                c = cfgs.get(sh)
                if not c:
                    continue
                prm = {"st": _t(c["start_time"]), "en": _t(c["end_time"]), "sh": sh, "m0": m0, "m1": m1,
                       "add": "1 day" if (c.get("crosses_midnight") or _t(c["end_time"]) <= _t(c["start_time"])) else "0"}
                cur.execute(f"""
                    SELECT l.record_date AS d,
                           COUNT(*) FILTER (WHERE NOT COALESCE(l.is_ng, FALSE)
                                              AND l.ts >= l.record_date + %(st)s::time
                                              AND l.ts <  l.record_date + %(en)s::time + %(add)s::interval) AS reg
                      FROM {ct} l
                     WHERE l.shift_name = %(sh)s AND l.record_date BETWEEN %(m0)s AND %(m1)s
                     GROUP BY 1""", prm)
                for r in cur.fetchall():
                    reg_cnt[(r["d"], sh)] = int(r["reg"] or 0)
                if parts:                 # 2026-12-23: the same cycles, with their times (model of each)
                    cur.execute(f"""
                        SELECT l.record_date AS d, l.ts FROM {ct} l
                         WHERE l.shift_name = %(sh)s AND l.record_date BETWEEN %(m0)s AND %(m1)s
                           AND NOT COALESCE(l.is_ng, FALSE)
                           AND l.ts >= l.record_date + %(st)s::time
                           AND l.ts <  l.record_date + %(en)s::time + %(add)s::interval""", prm)
                    for r in cur.fetchall():
                        reg_ts.setdefault((r["d"], sh), []).append(r["ts"].replace(tzinfo=None))
            # cycles after a shift end: shift-tagged outside the window + GAP
            cur.execute(f"""
                SELECT l.id, l.ts, COALESCE(l.is_ng, FALSE) AS ng FROM {ct} l
                 WHERE l.record_date BETWEEN %(m0)s AND %(m2)s
                   AND (l.shift_name LIKE 'GAP%%'
                        OR (l.shift_name = 'A' AND %(a)s
                            AND NOT (l.ts >= l.record_date + %(ast)s::time AND l.ts < l.record_date + %(aen)s::time + %(aadd)s::interval))
                        OR (l.shift_name = 'B' AND %(b)s
                            AND NOT (l.ts >= l.record_date + %(bst)s::time AND l.ts < l.record_date + %(ben)s::time + %(badd)s::interval)))
                 ORDER BY l.ts""",
                {"m0": m0, "m2": m1 + timedelta(days=1),
                 "a": "A" in cfgs, "b": "B" in cfgs,
                 "ast": _t(cfgs["A"]["start_time"]) if "A" in cfgs else time(0),
                 "aen": _t(cfgs["A"]["end_time"]) if "A" in cfgs else time(0),
                 "aadd": "1 day" if "A" in cfgs and (cfgs["A"].get("crosses_midnight") or _t(cfgs["A"]["end_time"]) <= _t(cfgs["A"]["start_time"])) else "0",
                 "bst": _t(cfgs["B"]["start_time"]) if "B" in cfgs else time(0),
                 "ben": _t(cfgs["B"]["end_time"]) if "B" in cfgs else time(0),
                 "badd": "1 day" if "B" in cfgs and (cfgs["B"].get("crosses_midnight") or _t(cfgs["B"]["end_time"]) <= _t(cfgs["B"]["start_time"])) else "0"})
            post_rows = cur.fetchall()
            # 2026-12-02 — tail cycles routers/shift_tail added to a shift (17:15-17:20 / 03:15-03:20
            # when no OT): OK ones count in that shift's D; all of them stay out of the OT run.
            tail_ids: set = set()
            if _table_exists(cur, "mes_shift_tail_fold"):
                cur.execute("""SELECT record_date, shift_name, ct_ids FROM mes_shift_tail_fold
                                WHERE line_id = %s AND record_date BETWEEN %s AND %s AND mode = 'tail'
                                  AND COALESCE(array_length(ct_ids, 1), 0) > 0""", (line_id, m0, m1))
                folds = cur.fetchall()
                for f in folds:
                    tail_ids.update(int(i) for i in f["ct_ids"])
                if tail_ids:
                    cur.execute(f"SELECT id, ts FROM {ct} WHERE id = ANY(%s) AND NOT COALESCE(is_ng, FALSE)",
                                (list(tail_ids),))
                    ok_ts = {int(r["id"]): r["ts"] for r in cur.fetchall()}
                    ok_ids = set(ok_ts)
                    for f in folds:
                        if f["shift_name"] in SHIFTS:
                            k = (f["record_date"], f["shift_name"])
                            reg_cnt[k] = reg_cnt.get(k, 0) + sum(1 for i in f["ct_ids"] if int(i) in ok_ids)
                            if parts:
                                reg_ts.setdefault(k, []).extend(ok_ts[int(i)].replace(tzinfo=None) for i in f["ct_ids"]
                                                                if int(i) in ok_ts and ok_ts[int(i)])
            post = [(r["ts"].replace(tzinfo=None), r["ng"]) for r in post_rows if int(r["id"]) not in tail_ids]

        # shift-start setup (machine inspection), last row of each shift
        setup: dict = {}
        if _table_exists(cur, tbl):
            cur.execute("""SELECT 1 FROM information_schema.columns
                            WHERE table_name = %s AND column_name = 'loss_setup_seconds'""", (tbl,))
            if cur.fetchone():
                cur.execute(f"""SELECT DISTINCT ON (record_date, shift_name) record_date, shift_name, loss_setup_seconds
                                  FROM {tbl} WHERE record_date BETWEEN %s AND %s AND shift_name IN ('A','B')
                                 ORDER BY record_date, shift_name, id DESC""", (m0, m1))
                for r in cur.fetchall():
                    setup[(r["record_date"], r["shift_name"])] = float(r["loss_setup_seconds"] or 0)

        # 2026-12-03: the Hourly Sheet's losses per shift (saved copies)
        try:
            cur.execute("SAVEPOINT _tr_hs")
            hourly = _hourly_saved(cur, line_id, m0, m1)
            hourly_rows = _hourly_rows(cur, line_id, m0, m1) if parts else {}
            cur.execute("RELEASE SAVEPOINT _tr_hs")
        except Exception as _hx:
            cur.execute("ROLLBACK TO SAVEPOINT _tr_hs")
            hourly, hourly_rows = {}, {}
            print(f"[TRACK] Hourly Sheet losses not read: {str(_hx)[:120]}", flush=True)

        # operators (distinct, removed rows excluded); a week back for carry-forward
        cur.execute("""SELECT shift_date, shift_name, COUNT(DISTINCT operator_id) AS n
                         FROM mes_manpower_allocations
                        WHERE line_id = %s AND removed_at IS NULL AND shift_date BETWEEN %s AND %s
                        GROUP BY 1, 2""", (line_id, m0 - timedelta(days=7), m1))
        alloc = {(r["shift_date"], r["shift_name"]): int(r["n"]) for r in cur.fetchall()}

        # 2026-12-21: an admin's edit / delete of a shift's day (Control Board), applied over MES below
        try:
            cur.execute("SAVEPOINT _tr_adm")
            cur.execute("SELECT to_regclass('mes_track_record_admin') IS NOT NULL AS ok")
            adm_rows = []
            if cur.fetchone()["ok"]:
                cur.execute("""SELECT rec_date, shift_name, vals FROM mes_track_record_admin
                                WHERE line_id = %s AND rec_date BETWEEN %s AND %s""", (line_id, m0, m1))
                adm_rows = cur.fetchall()
            cur.execute("RELEASE SAVEPOINT _tr_adm")
        except Exception as _ax:
            cur.execute("ROLLBACK TO SAVEPOINT _tr_adm")
            adm_rows = []
            print(f"[TRACK] admin day changes not read: {str(_ax)[:120]}", flush=True)

        # 2026-12-01: stopped periods per (date, shift); {} = every shift ran in full
        from routers.shift_runs import stops_many as _sr_stops, run_ivs as _sr_run
        try:
            cur.execute("SAVEPOINT _tr_runs")
            run_stops = _sr_stops(cur, line_id, m0, m1)
            cur.execute("RELEASE SAVEPOINT _tr_runs")
        except Exception as _rx:
            cur.execute("ROLLBACK TO SAVEPOINT _tr_runs")
            run_stops = {}
            print(f"[TRACK] run windows skipped: {_rx}", flush=True)

        # 2026-12-23: two-model line — the model log and the INR cycle time (Standard Data pair 2, dated)
        models, ct2_hist, ct2_now = _Models([]), [], None
        if parts:
            try:
                cur.execute("SAVEPOINT _tr_split")
                models = _model_changes(cur, line_id, datetime.combine(m0, time(0)) - timedelta(days=1),
                                        datetime.combine(m1, time(0)) + timedelta(days=2))
                from routers.standard_data import _hist_rows
                ct2_hist = _hist_rows(cur, [line_id]).get(line_id) or []
                if _table_exists(cur, "mes_std_track_record"):
                    cur.execute("SELECT cycle_time2 FROM mes_std_track_record WHERE line_id = %s", (line_id,))
                    ct2_now = (cur.fetchone() or {}).get("cycle_time2")
                cur.execute("RELEASE SAVEPOINT _tr_split")
            except Exception as _sx:
                cur.execute("ROLLBACK TO SAVEPOINT _tr_split")
                print(f"[TRACK] model split data not read for line {line_id}: {str(_sx)[:120]}", flush=True)

        # 2026-12-04: OT from the auto-OT decision (from 1-Dec), as the Hourly Sheet
        aot = _auto_ot(cur, line, cfgs, m0, m1)
        # 2026-12-05: parts counted while the PLCs could not be reached (mes_track_ot_fix)
        otfix = _ot_fix(cur, line_id, m0, m1)

        # line leader per shift + signatures of those leaders
        cur.execute("""SELECT sa.shift_date, sa.shift_name, sa.leader_id, ad.username
                         FROM mes_leader_shift_alloc sa LEFT JOIN mes_admin ad ON ad.id = sa.leader_id
                        WHERE sa.line_id = %s AND sa.shift_date BETWEEN %s AND %s""", (line_id, m0, m1))
        lead = {(r["shift_date"], r["shift_name"]): (r["leader_id"], sheet_name(r["username"]) or None) for r in cur.fetchall()}
        leaders: dict = {}
        ids = sorted({v[0] for v in lead.values() if v[0]})
        if ids:
            cur.execute("""SELECT ad.id, ad.username, m.signature_image FROM mes_admin ad
                             LEFT JOIN mes_leader_meta m ON m.admin_id = ad.id WHERE ad.id = ANY(%s)""", (ids,))
            for r in cur.fetchall():
                sig = r.get("signature_image") or None
                leaders[str(r["id"])] = {"name": sheet_name(r["username"]),
                                         "signature": sig if sig and str(sig).startswith("data:image/") else None}

    # andon calls + breakdown slips (maintenance_db, read-only)
    keys = andon_keys(line["line_name"])
    calls, maint_iv, tool_iv = [], [], []
    w0 = datetime.combine(m0, time(0)) - timedelta(days=1)
    w1 = datetime.combine(m1, time(0)) + timedelta(days=2)
    if keys:
        try:
            with _maint_conn() as mc:
                mcur = dict_cursor(mc)
                mcur.execute("SET TRANSACTION READ ONLY")
                mcur.execute(f"""SELECT display_name, started_at, ended_at FROM {maint_compat.src(mc, "andon_history")}
                                  WHERE {_NORM_SQL} = ANY(%s) AND started_at < %s AND ended_at > %s""", (keys, w1, w0))
                calls = [(r["display_name"], r["started_at"], r["ended_at"]) for r in mcur.fetchall()]
                mcur.execute(f"""SELECT display_name, started_at FROM andon_system
                                  WHERE state = 'OPEN' AND {_NORM_SQL} = ANY(%s) AND started_at < %s""", (keys, w1))
                now = datetime.now()
                calls += [(r["display_name"], r["started_at"], now) for r in mcur.fetchall()]
                d0, d1 = m0 - timedelta(days=1), m1 + timedelta(days=1)
                for tname, bucket in (("maintenance_auto_breakdown_slip", maint_iv),
                                      ("maintenance_breakdown_data", maint_iv),
                                      ("toolroom_auto_breakdown_slip", tool_iv)):
                    try:
                        mcur.execute(f"""SELECT bd_start_date, bd_start_time, bd_end_date, bd_ok_time, mc_down_time_minutes
                                           FROM {maint_compat.src(mc, tname)} WHERE {_NORM_SQL} = ANY(%s)
                                            AND bd_start_date BETWEEN %s AND %s""", (keys, d0, d1))
                        bucket.extend(_slip_ivs(mcur.fetchall()))
                    except Exception:
                        mc.rollback()
                mc.rollback()
        except HTTPException:
            pass                          # maintenance_db down: andon / breakdown rows stay empty
    calls = [(n, a.replace(tzinfo=None) if a else a, b.replace(tzinfo=None) if b else b)
             for n, a, b in calls if a and b and b > a]
    by_bucket = {"setup": [], "change_over": [], "quality": [], "material": [], "others": []}   # 12-Dec: Model Setup = change_over
    for n, a, b in calls:
        k = _loss_of(n)
        if k in by_bucket:
            by_bucket[k].append((a, b))
    maint_iv, tool_iv = _merge(maint_iv), _merge(tool_iv)

    # 2026-12-05 v4 (operator): an andon call (any button) or a breakdown / toolroom slip open between a and b
    def stop_called(a: datetime, b: datetime) -> bool:
        return (any(x < b and y > a for _n, x, y in calls)
                or any(x < b and y > a for x, y in maint_iv) or any(x < b and y > a for x, y in tool_iv))
    stop_list = [(x, y) for _n, x, y in calls] + list(maint_iv) + list(tool_iv)   # 2026-12-09: OT hours rule

    # next production shift start after a shift end
    def next_start(s1: datetime) -> datetime:
        best = s1 + timedelta(hours=12)
        for c in prod_cfgs:
            t = datetime.combine(s1.date(), _t(c["start_time"]))
            if t <= s1:
                t += timedelta(days=1)
            best = min(best, t)
        return best

    def operators(d: date, sh: str):
        if (d, sh) in alloc:
            return alloc[(d, sh)], None
        wk0 = d - timedelta(days=d.weekday())
        for k in range(1, 7):
            dd = d - timedelta(days=k)
            if dd < wk0:
                break
            if (dd, sh) in alloc:
                return alloc[(dd, sh)], dd.isoformat()
        return None, None

    def _split_day(d, sh, s0, s1, D, E, reg_min, ot_min, runs, run_last, fx, ops):
        """One shift's values on the `want` model's sheet; None = that model made no part in the shift."""
        mine = reg_ts.get((d, sh), [])
        okpost = [t for t, ng in post if not ng and s1 <= t < s1 + timedelta(hours=4)]
        cyc = _Cycles([(t, models.at(t)) for t in mine] + [(t, models.at(t)) for t in okpost])
        D_i = sum(1 for t in mine if models.at(t) == INR)
        if fx and fx[0] and models.at(s1 - timedelta(seconds=1)) == INR:
            D_i += fx[0]                       # parts counted while the PLC was unreachable: the model at the end
        D_i = min(D_i, D)
        E_i = 0
        if E:
            hi = run_last or s1
            E_i = sum(1 for t in okpost if t <= hi and models.at(t) == INR)
            if fx and fx[1] and models.at(fx[2] or s1) == INR:
                E_i += fx[1]
            E_i = min(E_i, E)
        Dm, Em = (D_i, E_i) if want == INR else (D - D_i, E - E_i)
        if Dm + Em <= 0:
            return None
        other_ran = (D + E) - (Dm + Em) > 0
        live = False
        raw = hourly_rows.get((d, sh))
        if raw is None and live_left > 0 and now - s1 < HS_LIVE_AGE:
            raw, live = _hourly_live(line_id, d, sh, raw=True), True
        hlm = _split_hourly(raw[0], raw[1], s0, models, cyc) if raw is not None else None
        other = "OTR" if want == INR else INR
        if hlm is not None and not other_ran:          # the other model made nothing: all losses here
            for k, v in hlm[other].items():
                if k != "co_pc":
                    hlm[want][k] += v
        ev_reg = min(reg_min, sum(h["ev_reg"] for h in hlm.values())) if hlm else 0.0
        ev_ot = min(ot_min, sum(h["ev_ot"] for h in hlm.values())) if hlm else 0.0
        work, otw = max(0.0, reg_min - ev_reg), max(0.0, ot_min - ev_ot)
        ct2 = ct2_at(s1)
        if ct2:
            i_min, i_ot = min(work, _half_up(D_i * ct2 / 60.0)), min(otw, _half_up(E_i * ct2 / 60.0))
            m_min, m_ot = (i_min, i_ot) if want == INR else (work - i_min, otw - i_ot)
        else:
            m_min = m_ot = None                         # INR cycle time not in Standard Data
        A = round(m_min * ops) if (ops and m_min is not None) else None
        B = round(m_ot * ops) if (ops and m_ot) else (0 if (ops and m_min is not None) else None)
        C = (A or 0) + (B or 0) if (ops and m_min is not None) else None
        F = Dm + Em
        G = round(C / F * 60, 1) if (C and F) else None
        # M1 (shift-start inspection) = the model running during it (as its Hourly Sheet window above)
        setup_all = float(setup.get((d, sh), 0) or 0)
        first = models.at(s0 + timedelta(seconds=max(30.0, setup_all / 2.0)))
        setup_s = setup_all if first == want else 0
        if hlm is not None:
            losses = _hourly_m(hlm[want], setup_s)
        else:                                            # no Hourly Sheet: the andon / slip rule, while it ran
            cut = lambda ivs: models.cut(ivs, want) if other_ran else ivs
            losses = {
                "M1": round(setup_s / 60.0),
                "M2": round(sum(_clip_minutes(cut(by_bucket["setup"] + by_bucket["change_over"]), a, b) for a, b in runs)),
                "M3": round(sum(_clip_minutes(cut(maint_iv), a, b) + _clip_minutes(cut(tool_iv), a, b) for a, b in runs)),
                "M4": round(sum(_clip_minutes(cut(by_bucket["quality"]), a, b) for a, b in runs)),
                "M5": round(sum(_clip_minutes(cut(by_bucket["material"]), a, b) for a, b in runs)),
                "M6": round(sum(_clip_minutes(cut(by_bucket["others"]), a, b) for a, b in runs)),
            }
        out = {"A": A, "B": B, "C": C, "D": Dm, "E": Em, "F": F, "G": G, **losses,
               "loss_from": "hourly" if hlm is not None else "andon", "part": want,
               "ot_min": round(m_ot) if m_ot is not None else round(ot_min),
               "model_min": round(m_min) if m_min is not None else None, "_live": live}
        if want != INR and (ev_reg + ev_ot) >= 0.5:
            out["event_min"] = round(ev_reg + ev_ot)
        if want != INR and runs != [(s0, s1)]:
            out["run_min"] = round(reg_min)
        if not ct2:
            out["no_ct"] = 1
        return out

    def ct2_at(t: datetime):
        """The INR cycle time (sec.) in force at t, None when not set."""
        if ct2_hist:
            from routers.standard_data import _pick, as_ist
            v = _pick(ct2_hist, as_ist(t), "cycle_time2")
        else:
            v = ct2_now
        try:
            return float(v) if v is not None and float(v) > 0 else None
        except (TypeError, ValueError):
            return None

    now = datetime.now()
    shifts_out: dict = {sh: {} for sh in SHIFTS}
    reg_minutes: dict = {}
    live_left = HS_LIVE_MAX
    for sh in SHIFTS:
        c = cfgs.get(sh)
        if not c:
            continue
        for day in range(1, ndays + 1):
            d = date(y, m, day)
            if d > today:
                break
            s0, s1 = _window(d, c)
            if s1 > now:
                break                      # shift not finished yet
            reg_min = ((s1 - s0).total_seconds() - _overlap_s(s0, s1, _break_windows(breaks, sh, d))) / 60.0
            reg_minutes[sh] = round(reg_min)
            runs = _sr_run(s0, s1, run_stops[(d, sh)]) if run_stops.get((d, sh)) else [(s0, s1)]
            if len(runs) != 1 or runs[0] != (s0, s1):        # stopped part of the shift: run time only
                _bw = _break_windows(breaks, sh, d)
                reg_min = sum((b - a).total_seconds() - _overlap_s(a, b, _bw) for a, b in runs) / 60.0
            D = reg_cnt.get((d, sh), 0)
            run = _ot_run(post, s1, next_start(s1)) if post else None
            dec = aot.get((d, sh))
            if dec and dec[0] != "assigned":         # 2026-12-04: auto-OT decided (manual OT keeps the run rule)
                run = (dec[2], dec[1]) if (dec[0] == "ot" and dec[2]) else None
            fx = otfix.get((d, sh))
            if fx:                                   # 2026-12-05: blind-window parts (see _ot_fix)
                D += fx[0]
                if fx[1] and fx[2]:
                    run = (max(run[0], fx[2]), run[1] + fx[1]) if run else (fx[2], fx[1])
            # 2026-12-05 (operator: "night shift ka OT 3:20 se start hota hai"): auto-OT minutes run from its
            # window start (03:20 / 17:20, the 5 tail minutes are the shift's), not from the shift end
            ot_from = s1
            if dec and dec[0] == "ot":
                ot_from = max(s1, dec[3]) if (len(dec) > 3 and dec[3]) else s1 + OT_TAIL
            if fx and fx[1] and fx[2]:
                ot_from = max(ot_from, s1 + OT_TAIL)
            E, ot_min = 0, 0.0
            run_last = run[0] if run else None       # 2026-12-23: the last OT part (its model split)
            if run:
                end, E = run
                # 2026-12-05 (operator, all zones): a shift that worked OT counts the FULL OT window —
                # night 03:20-06:20 less the tea break = 170 min, day 17:20-18:20 = 60 min — not the time
                # to its last OT part
                wend = _ot_window_end(sh, s1)
                hrs = None
                if wend:
                    ot_from = max(ot_from, s1 + OT_TAIL)
                    # 2026-12-05 v4 (operator): the line stopped before the window end (06:20 / 18:20), no part
                    # after that and NO andon call / breakdown slip in between -> OT ends at its last part,
                    # even under 170 min; ran to the end, or a stop was called -> the full window
                    last = min(end, wend)
                    # an ot-fix row ending at the window end = full OT confirmed (operator / PLCs unreachable)
                    confirmed = bool(fx and fx[2] and fx[2] >= wend)
                    end = last if (last < wend and not confirmed and not stop_called(last, wend)) else wend
                    # 2026-12-09 (operator) replaces v4, except for ot-fix (PLCs unreachable) shifts: OT minutes =
                    # the OT hours that count (routers/auto_ot.hours_run, the Hourly Sheet's OT hours): an hour
                    # with a part counts in full (a stop at 05:45 with no call = up to 06:20), a whole hour with
                    # no part and no andon call / breakdown slip is left out (03:20-04:20 idle = 2 hours)
                    # (from 1-Dec, when auto OT started; November keeps v4)
                    if not (fx and fx[1] and fx[2]):
                        try:
                            from routers.auto_ot import hours_run, _hour_dt, AUTO_FROM
                            if d >= AUTO_FROM:
                                hrs = [(_hour_dt(d, sh, t0), _hour_dt(d, sh, t1)) for _l, t0, t1, _w in
                                       hours_run(d, sh, [t for t, _ng in post if ot_from <= t < wend], stop_list)]
                        except Exception as e:
                            hrs = None
                            print(f"[TRACK] OT hours rule skipped ({line_id} {d} {sh}): {str(e)[:120]}", flush=True)
                _bw = _break_windows(breaks, None, s1.date())
                if hrs:
                    ot_min = sum(max(0.0, (y - x).total_seconds() - _overlap_s(x, y, _bw)) for x, y in hrs) / 60.0
                else:
                    ot_min = max(0.0, ((end - ot_from).total_seconds() - _overlap_s(ot_from, end, _bw)) / 60.0)
            if D + E < MIN_PARTS:
                continue                   # shift did not run
            ops, ops_from = operators(d, sh)
            if fixed_ops:                  # 2026-12-23: a two-model line's fixed manpower per model (SPLIT_OPS)
                ops, ops_from = fixed_ops, None
            if parts:                      # 2026-12-23: the sheet of one model (module docstring)
                e = _split_day(d, sh, s0, s1, D, E, reg_min, ot_min, runs, run_last, fx, ops)
                if e is None:
                    continue
                if e.pop("_live", False):
                    live_left -= 1
                e.update({"ops": ops, "ops_from": ops_from})
                lid, lname = lead.get((d, sh), (None, None))
                e.update({"S1": str(lid) if lid else None, "S1_name": lname})
                shifts_out[sh][str(day)] = e
                continue
            # 2026-12-03: the losses the Hourly Sheet shows for this shift
            hl = hourly.get((d, sh))
            if hl is None and live_left > 0 and now - s1 < HS_LIVE_AGE:
                live_left -= 1
                hl = _hourly_live(line_id, d, sh)
            # 2026-12-19 (operator: "jitni minute ka yeh loss hoga wo track record sheet me calculation se minus ho
            # jayega … manual type loss ke liye nahi"): the minutes of the Hourly Sheet's plant events (an Other Loss
            # call with Remarks Open House Meeting / Health Checkup / Blood Donation Camp) are not working time:
            # out of the regular minutes (A), or of the OT minutes (B) for an OT hour.  M6 still shows them.
            ev_reg = min(reg_min, float((hl or {}).get("ev_reg") or 0.0))
            ev_ot = min(ot_min, float((hl or {}).get("ev_ot") or 0.0))
            A = round((reg_min - ev_reg) * ops) if ops else None
            B = round((ot_min - ev_ot) * ops) if (ops and ot_min) else (0 if ops else None)
            C = (A or 0) + (B or 0) if ops else None
            F = D + E
            G = round(C / F * 60, 1) if (C and F) else None
            lid, lname = lead.get((d, sh), (None, None))
            if hl is not None:
                losses = _hourly_m(hl, setup.get((d, sh), 0))
            else:                          # before 26-Nov: the andon / slip rule
                losses = {
                    "M1": round(setup.get((d, sh), 0) / 60.0),
                    "M2": round(sum(_clip_minutes(by_bucket["setup"] + by_bucket["change_over"], a, b) for a, b in runs)),
                    "M3": round(sum(_clip_minutes(maint_iv, a, b) + _clip_minutes(tool_iv, a, b) for a, b in runs)),
                    "M4": round(sum(_clip_minutes(by_bucket["quality"], a, b) for a, b in runs)),
                    "M5": round(sum(_clip_minutes(by_bucket["material"], a, b) for a, b in runs)),
                    "M6": round(sum(_clip_minutes(by_bucket["others"], a, b) for a, b in runs)),
                }
            shifts_out[sh][str(day)] = {
                "A": A, "B": B, "C": C, "D": D, "E": E, "F": F, "G": G,
                **losses,
                "loss_from": "hourly" if hl is not None else "andon",
                "S1": str(lid) if lid else None,
                "S1_name": lname,
                "ops": ops, "ops_from": ops_from, "ot_min": round(ot_min),
                **({"event_min": round(ev_reg + ev_ot)} if (ev_reg + ev_ot) >= 0.5 else {}),   # 2026-12-19
                **({"run_min": round(reg_min)} if runs != [(s0, s1)] else {}),
            }
    # 2026-12-21 (operator: admin edits / deletes any data; no approval, no stamp): what the admin saved for a
    # shift's day replaces the 13 values MES gives it (a deleted day = all blank); "adm" tells the sheet only
    for r in adm_rows:
        d0, sh0 = r["rec_date"], str(r["shift_name"] or "").upper()
        if want == INR:                    # 2026-12-23: the INR sheet's own days ("A-I"); "A" = the OTR sheet's
            if not sh0.endswith(INR_SHIFT):
                continue
            sh0 = sh0[:-len(INR_SHIFT)]
        if sh0 not in shifts_out or d0.year != y or d0.month != m:
            continue
        vals = r["vals"] if isinstance(r["vals"], dict) else {}
        e = dict(shifts_out[sh0].get(str(d0.day)) or {})
        for c in TR_CODES:
            e[c] = vals.get(c)
        e["adm"] = 1
        shifts_out[sh0][str(d0.day)] = e
    # 2026-11-12: the leader of EVERY allocated shift (also days MES has no
    # values for) — the sheets show a signature only on a day whose column
    # has values, typed ones included, never on an empty day
    leads = {sh: {} for sh in ("A", "B")}
    for (d, sh), (lid, _n) in lead.items():
        if lid and sh in leads and d.year == y and d.month == m:
            leads[sh][str(d.day)] = str(lid)
    # 2026-12-23: the INR sheet answers as line "<id>:INR" (its key in the sheet's LINE NAME dropdown)
    return {"line_id": f"{line_id}:{INR}" if want == INR else line_id,
            "line_name": f"{line['line_name']} ({want})" if parts else line["line_name"], "month": month, "days": ndays,
            "regular_minutes": reg_minutes, "shifts": shifts_out, "leaders": leaders, "leads": leads,
            **({"part": want, "parts": list(parts), "line_no": line_id} if parts else {})}


# ── 2026-12-21: admin edit / delete of a shift's day on the Track Record sheet ──────────────
# Operator: "admin ko every data edit aur delete karne ka right de de bhale hi wo automatic fill hota ho okay
# lekin delete password compulsory required ho"; Track Record delete = one day of a shift; "kahin bhi approval ke
# liye nahi jana chahiye ... koi stamp bhi nahi chahiye".  The admin login only (control_board_cells.is_admin, the
# same login that may edit every Control Board day).  The DELETE asks the delete password (DeleteGuard) and keeps
# a backup in mes_deleted_items (kind "track-day"); the approval rows are not touched.
TR_CODES = ("A", "B", "C", "D", "E", "F", "G", "M1", "M2", "M3", "M4", "M5", "M6")


def _ensure_tr_admin() -> None:
    """Own transaction; checked every call (never a module flag: a rolled-back create would leave it wrong)."""
    with get_conn() as c:
        k = dict_cursor(c)
        k.execute("""SELECT COUNT(*) AS n FROM pg_class WHERE relkind = 'r'
                        AND relname IN ('mes_track_record_admin', 'mes_track_record_admin_log')""")
        if int(k.fetchone()["n"] or 0) == 2:
            c.rollback()
            return
        k.execute("SET LOCAL lock_timeout = '3s'")
        k.execute("""CREATE TABLE IF NOT EXISTS mes_track_record_admin (
                       line_id    INTEGER     NOT NULL,
                       rec_date   DATE        NOT NULL,
                       shift_name VARCHAR(4)  NOT NULL,
                       vals       JSONB       NOT NULL,
                       deleted    BOOLEAN     NOT NULL DEFAULT FALSE,
                       by_name    TEXT,
                       at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                       PRIMARY KEY (line_id, rec_date, shift_name))""")
        k.execute("""CREATE TABLE IF NOT EXISTS mes_track_record_admin_log (
                       id         BIGSERIAL PRIMARY KEY,
                       line_id    INTEGER,
                       rec_date   DATE,
                       shift_name VARCHAR(4),
                       action     TEXT        NOT NULL,
                       old_vals   JSONB,
                       new_vals   JSONB,
                       by_name    TEXT,
                       at         TIMESTAMPTZ NOT NULL DEFAULT now())""")
        c.commit()


def _tr_admin_only(user) -> str:
    from routers.control_board_cells import is_admin
    if not is_admin(user):
        raise HTTPException(403, "Only the admin login may change or delete what MES filled")
    return str((user or {}).get("username") or "admin")[:100]


def _tr_day(date_s: str, shift: str):
    try:
        d = datetime.strptime(str(date_s or ""), "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    sh = str(shift or "").strip().upper()
    if sh not in ("A", "B"):
        raise HTTPException(400, "shift must be A or B")
    if d > date.today():
        raise HTTPException(400, "A future day cannot be changed")
    return d, sh


def _tr_val(v):
    if v is None:
        return None
    t = str(v).strip().replace(",", "").replace(" ", "")       # 2,820 = 2820
    if t in ("", "-"):
        return None
    try:
        f = float(t)
    except ValueError:
        raise HTTPException(400, f"Numbers only: {t[:20]}")
    if not (-10_000_000 < f < 10_000_000):
        raise HTTPException(400, "Value out of range")
    return int(f) if f.is_integer() else round(f, 2)


class TrAdminDay(BaseModel):
    line_id: int
    date: str
    shift: str
    values: dict
    part: Optional[str] = None        # 2026-12-23: "INR" = the INR sheet of a two-model line


def _tr_part(cur, line_id: int, part, d: date) -> str:
    """The shift_name suffix of a sheet: "" (one sheet / OTR) or "-I" (INR)."""
    p = str(part or "").strip().upper()
    if p in ("", "OTR"):
        return ""
    if p != INR:
        raise HTTPException(400, "part must be OTR or INR")
    cur.execute("SELECT line_code FROM mes_lines WHERE id = %s", (line_id,))
    if not split_parts((cur.fetchone() or {}).get("line_code"), d.strftime("%Y-%m")):
        raise HTTPException(400, "This line has one Track Record Sheet")
    return INR_SHIFT


def _tr_line(cur, line_id: int) -> None:
    cur.execute("SELECT 1 FROM mes_lines WHERE id = %s", (line_id,))
    if not cur.fetchone():
        raise HTTPException(404, "Line not found")


@router.put("/track-record/admin-day")
def track_record_admin_save(body: TrAdminDay, user=Depends(get_current_user)):
    """The 13 values of one shift's day as the admin sees them (blank = empty); MES no longer fills them."""
    who = _tr_admin_only(user)
    d, sh = _tr_day(body.date, body.shift)
    bad = [k for k in (body.values or {}) if k not in TR_CODES]
    if bad:
        raise HTTPException(400, f"Unknown box: {', '.join(str(b) for b in bad[:5])}")
    new = {c: _tr_val((body.values or {}).get(c)) for c in TR_CODES}
    _ensure_tr_admin()
    import json as _json
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _tr_line(cur, body.line_id)
        sh = sh + _tr_part(cur, body.line_id, body.part, d)        # 2026-12-23: INR day = "A-I"
        cur.execute("""SELECT vals FROM mes_track_record_admin
                        WHERE line_id = %s AND rec_date = %s AND shift_name = %s FOR UPDATE""", (body.line_id, d, sh))
        old = cur.fetchone()
        cur.execute("""INSERT INTO mes_track_record_admin (line_id, rec_date, shift_name, vals, deleted, by_name, at)
                       VALUES (%s, %s, %s, %s::jsonb, FALSE, %s, now())
                       ON CONFLICT (line_id, rec_date, shift_name)
                       DO UPDATE SET vals = EXCLUDED.vals, deleted = FALSE, by_name = EXCLUDED.by_name, at = now()""",
                    (body.line_id, d, sh, _json.dumps(new), who))
        cur.execute("""INSERT INTO mes_track_record_admin_log (line_id, rec_date, shift_name, action, old_vals, new_vals, by_name)
                       VALUES (%s, %s, %s, 'edit', %s::jsonb, %s::jsonb, %s)""",
                    (body.line_id, d, sh, _json.dumps(old["vals"]) if old else None, _json.dumps(new), who))
        conn.commit()
    return {"ok": True, "values": new}


@router.delete("/track-record/admin-day")
def track_record_admin_delete(line_id: int = Query(...), date_s: str = Query(..., alias="date"),
                              shift: str = Query(...), part: Optional[str] = Query(None, pattern=r"^(OTR|INR)$"),
                              user=Depends(get_current_user)):
    """Delete one shift's day: its 13 values (MES does not fill it again), the boxes typed into it and its
    loss-reason note.  Backup in mes_deleted_items."""
    who = _tr_admin_only(user)
    d, sh = _tr_day(date_s, shift)
    period = d.strftime("%Y-%m")
    part = part.upper() if isinstance(part, str) and part else None
    with get_conn() as conn:                 # 2026-12-23: the INR sheet's day = shift "A-I", boxes in INR_DOC
        suf = _tr_part(dict_cursor(conn), line_id, part, d)
        conn.rollback()
    cdoc = INR_DOC if suf else "track-record"
    shown = ((track_record_sheet(line_id=line_id, month=period, part=(INR if suf else None), user=user)
              .get("shifts") or {}).get(sh) or {}).get(str(d.day))
    keys = [f"#{sh}-{c}-{d.day}" for c in TR_CODES] + [f"#{sh}-RSN-{d.day}"]
    sk = sh + suf
    _ensure_tr_admin()
    import json as _json
    from routers.delete_guard import trash
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _tr_line(cur, line_id)
        cur.execute("""SELECT vals, deleted FROM mes_track_record_admin
                        WHERE line_id = %s AND rec_date = %s AND shift_name = %s FOR UPDATE""", (line_id, d, sk))
        old = cur.fetchone()
        typed = []
        cur.execute("SELECT to_regclass('mes_cb_doc_cell') IS NOT NULL AS ok")
        if cur.fetchone()["ok"]:
            cur.execute("""SELECT cell_key, value FROM mes_cb_doc_cell
                            WHERE doc = %s AND line_id = %s AND period = %s AND cell_key = ANY(%s)""",
                        (cdoc, line_id, period, keys))
            typed = [dict(r) for r in cur.fetchall()]
        tid = trash(cur, "track-day", {"line_id": line_id, "date": d.isoformat(), "shift": sh,
                                       **({"part": INR} if suf else {})},
                    {"shown": shown, "admin_before": (old or {}).get("vals"), "typed_cells": typed}, who,
                    skip_autosave=False)
        blank = {c: None for c in TR_CODES}
        cur.execute("""INSERT INTO mes_track_record_admin (line_id, rec_date, shift_name, vals, deleted, by_name, at)
                       VALUES (%s, %s, %s, %s::jsonb, TRUE, %s, now())
                       ON CONFLICT (line_id, rec_date, shift_name)
                       DO UPDATE SET vals = EXCLUDED.vals, deleted = TRUE, by_name = EXCLUDED.by_name, at = now()""",
                    (line_id, d, sk, _json.dumps(blank), who))
        if typed:
            cur.execute("""DELETE FROM mes_cb_doc_cell
                            WHERE doc = %s AND line_id = %s AND period = %s AND cell_key = ANY(%s)""",
                        (cdoc, line_id, period, [t["cell_key"] for t in typed]))
            for t in typed:
                cur.execute("""INSERT INTO mes_cb_doc_cell_log (doc, line_id, period, cell_key, old_value, new_value, changed_by)
                               VALUES (%s, %s, %s, %s, %s, '', %s)""",
                            (cdoc, line_id, period, t["cell_key"], t["value"], who))
        cur.execute("""INSERT INTO mes_track_record_admin_log (line_id, rec_date, shift_name, action, old_vals, new_vals, by_name)
                       VALUES (%s, %s, %s, 'delete', %s::jsonb, %s::jsonb, %s)""",
                    (line_id, d, sk, _json.dumps({"shown": shown, "typed": typed}, default=str), _json.dumps(blank), who))
        conn.commit()
    return {"ok": True, "trash_id": tid}

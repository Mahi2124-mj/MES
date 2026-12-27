"""
routers/cb_history.py — Historical Data: saved copies of the Control Board
sheets (monthly) and of the Line Rejection records (daily).  2026-11-12.

Operator (12-Nov): "historical data page me control board page ke 4M change,
operator visual, track record sheet, defect record sheet ke tab bana de jinme
inka monthly data auto save hota rahe aur pdf download ka button bhi dena and
line rejection daily basis pe save honi chahiye; filter sab tab me (zone, line)".

Saved automatically by a background thread (one API process, @bg_startup):
  * every hour at about :15 (clear of the :00-:07 / :30-:37 pg_dump runs):
      - every active line's CURRENT month of the four sheets;
      - on days 1-3 of a month also the PREVIOUS month (late entries), after
        that a month is no longer touched (frozen);
      - the Red Bin rejection records of the last 3 days (status changes
        on recent records are picked up), older days frozen;
  * first run after a start: any line whose previous month has no copy yet
    gets one, and every Red Bin day since the portal started is saved once.

Each copy is exactly what the live sheet is fed (same functions), with the
"running shift" removed so the saved sheet opens read-only:
  4m      routers.control_board_4m.get_4m
  ops     routers.control_board_4m.get_ops (sheet 1 and 2)
  track   routers.track_record.track_record_sheet + the line's Standard Data
  defect  routers.line_rejection.sheet + the line leader signatures
Typed entries that the live Track Record / Defect sheets do not save are not
in the copies either.

Tables (own, created once): mes_cb_history, mes_cb_rejection_day.
Read-only for every other table; counting / OEE untouched.

GET  /api/cb-history/months?sheet=&line_id=        saved months of a line
GET  /api/cb-history/sheet?sheet=&line_id=&month=  one saved copy
GET  /api/cb-history/rejections?date_from=&date_to=&zone=&line=
GET  /api/cb-history/rejection-filters
POST /api/cb-history/save?month=YYYY-MM&line_id=   (admin) save now
"""
from __future__ import annotations

import json
import re
import threading
import time as _time
from datetime import date, datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from sheet_names import plain_tree   # 18-Dec: a person's name on a sheet, not the login's code

router = APIRouter(prefix="/api/cb-history", tags=["cb-history"])

SHEETS = ("4m", "ops", "track", "defect")
# 2026-12-12 (operator: "skill matrix … sheet every 3 month me revise hoti hai toh every 3 month pe historical data me save ho
# jaye, starting apr") — one copy per line per 3-month revision, keyed by its first month (YYYY-04 / 07 / 10 / 01): the
# sheet's entries of that financial year + its signs, refreshed after every save during the revision, then left as it was.
SKILL = "skill"
# 2026-12-23: Sheet 2 (the other crew) of a two-crew line (control_board_cells.SM_TWO_ZONES) has its own copies
SKILL2 = "skill2"
SKILLS = (SKILL, SKILL2)
# 2026-12-23 (operator: "historical data me kuchh bhi edit nahi hona chahiye agar koi issue open hai toh historical data me
# sheet tabhi save ho jab sheet me sabhi issues close ho jaye"): the OITS copy of a line and month is saved only once the
# month is over and every issue on it is closed (control_board_cells.oits_count); view only on Historical Data.
OITS = "oits"
COPY_SHEETS = SHEETS + SKILLS + (OITS,)
Q_MONTH_RE = re.compile(r"^\d{4}-(01|04|07|10)$")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
REJ_REFRESH_DAYS = 3          # Red Bin days re-saved every run (status changes)
PREV_MONTH_UNTIL_DAY = 3      # previous month re-saved on days 1..3
_ready = False
_lock = threading.Lock()      # one save run at a time (thread + admin button)


# ── schema ───────────────────────────────────────────────────────────────
def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    cur.execute("""SELECT count(*) AS n FROM pg_class
                    WHERE relname IN ('mes_cb_history', 'mes_cb_rejection_day') AND relkind = 'r'""")
    if int((cur.fetchone() or {}).get("n") or 0) < 2:
        with get_conn() as c2:                      # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_history (
                    sheet     VARCHAR(10) NOT NULL,
                    line_id   INTEGER     NOT NULL,
                    month     CHAR(7)     NOT NULL,
                    data      JSONB       NOT NULL,
                    saved_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (sheet, line_id, month))""")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_cb_rejection_day (
                    rec_date   DATE        NOT NULL,
                    record_id  TEXT        NOT NULL,
                    zone_name  TEXT,
                    line_name  TEXT,
                    data       JSONB       NOT NULL,
                    saved_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (rec_date, record_id))""")
            k.execute("CREATE INDEX IF NOT EXISTS ix_cb_rej_day_line ON mes_cb_rejection_day (line_name, rec_date)")
    _ready = True


def _jsonable(o):
    """Round-trip through JSON (dates, Decimals → strings / floats)."""
    return json.loads(json.dumps(o, default=lambda x: float(x) if hasattr(x, "as_integer_ratio") else str(x)))


# ── building one saved copy ──────────────────────────────────────────────
def _readonly_4m(d: dict) -> dict:
    d = dict(d)
    d["current"] = None
    d["rows"] = [{**r, "editable": False, "qty_open": False} for r in (d.get("rows") or [])]
    return d


def _readonly_ops(d: dict) -> dict:
    d = dict(d)
    d["current"] = None
    d["open_days"] = []
    return d


def _std(cur, line_id: int, month: str) -> dict:
    """The line's Track Record cycle time / target in force for that month
    (2026-11-22: a later change on Standard Data never rewrites a past month)."""
    from routers.standard_data import track_record_at, month_end
    return track_record_at(cur, line_id, month_end(month))


def _sign_of(track: dict) -> dict:
    """The Defect Recording Sheet's signature data (same as ControlBoard.jsx)."""
    shifts = {}
    for sh, days in ((track or {}).get("shifts") or {}).items():
        shifts[sh] = {d: {"S1": x.get("S1"), "S1_name": x.get("S1_name")}
                      for d, x in (days or {}).items() if x and (x.get("S1") or x.get("S1_name"))}
    return {"line_id": (track or {}).get("line_id"), "month": (track or {}).get("month"),
            "shifts": shifts, "leaders": (track or {}).get("leaders") or {}}


def _cells(doc: str, line_id: int, month: str) -> dict:
    """Entries typed into the live sheet (control_board_cells.py), so the copy shows them."""
    try:
        from routers.control_board_cells import read_cells
        with get_conn() as conn:
            return read_cells(dict_cursor(conn), doc, line_id, month)
    except Exception as e:
        print(f"[CB-HIST] typed entries of {doc} line {line_id} {month} not read: {str(e)[:100]}", flush=True)
        return {}


def _fy_of_q(qmonth: str) -> str:
    y, m = int(qmonth[:4]), int(qmonth[5:7])
    a = y if m >= 4 else y - 1
    return f"{a}-{(a + 1) % 100:02d}"


def _sm_home(line_id: int) -> int:
    """2026-12-16: the line that holds line_id's Skill Matrix (control_board_cells.sm_home: Loop Pipe = one sheet)."""
    from routers.control_board_cells import sm_home
    with get_conn() as conn:
        lid = sm_home(dict_cursor(conn), int(line_id))
        conn.rollback()
    return lid


def build_skill(line_id: int, qmonth: str, sheet_no: int = 1) -> Optional[dict]:
    """The Skill Matrix copy of one 3-month revision: the financial year's entries + signs as they are now.
    None = nothing entered on that line's sheet for that year (no empty copies).
    2026-12-23: sheet_no 2 = Sheet 2 (the other crew) of a two-crew line: period "<fy>-2", signs "skill-matrix-2"."""
    if not Q_MONTH_RE.match(qmonth):
        return None
    fy = _fy_of_q(qmonth)
    if _sm_home(line_id) != line_id:
        return None                  # 2026-12-16: a Loop Pipe line's Skill Matrix is LOOP_PIPE_1's (one copy, kept there)
    if sheet_no == 2:
        from routers.control_board_cells import sm_two
        with get_conn() as conn:
            two = sm_two(dict_cursor(conn), int(line_id))
            conn.rollback()
        if not two:
            return None
    cells = _cells("skill-matrix", line_id, fy + ("-2" if sheet_no == 2 else ""))
    if not any(str(v or "").strip() for v in cells.values()):
        return None
    from routers.cb_approval import sm_signs_of, SM_DOC, SM_DOC2
    y, m = int(qmonth[:4]), int(qmonth[5:7])
    with get_conn() as conn:
        signs = sm_signs_of(dict_cursor(conn), line_id, fy, today=date(y, m, 1), sdoc=SM_DOC2 if sheet_no == 2 else SM_DOC)
        conn.rollback()
    signs["q_now"] = qmonth
    signs.pop("today", None)
    return {"fy": fy, "quarter": qmonth, "sheet": sheet_no, "cells": cells, "signs": signs}


def _prod_month() -> str:
    """The running production month (the production day runs 08:30 -> 08:30)."""
    return (datetime.now() - timedelta(hours=8, minutes=30)).strftime("%Y-%m")


def build_oits(line_id: int, month: str) -> Optional[dict]:
    """2026-12-23: the OITS copy - only for a month that is over, with at least one issue, every issue closed.  None =
    no copy (yet)."""
    if month >= _prod_month():
        return None
    from routers.control_board_cells import read_cells, oits_count, OITS_DOC
    with get_conn() as conn:
        cells = read_cells(dict_cursor(conn), OITS_DOC, line_id, month)
    n, n_open = oits_count(cells)
    if not n or n_open:
        return None
    return {"cells": cells, "issues": n}


def save_oits_closed() -> int:
    """The hourly safety net: every earlier month's OITS sheet without a copy whose issues are all closed now."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT DISTINCT c.line_id, c.period FROM mes_cb_doc_cell c
                        WHERE c.doc = 'oits' AND c.period < %s
                          AND NOT EXISTS (SELECT 1 FROM mes_cb_history h
                                           WHERE h.sheet = %s AND h.line_id = c.line_id AND h.month = c.period)""",
                    (_prod_month(), OITS))
        todo = [(int(r["line_id"]), r["period"]) for r in cur.fetchall()]
    n = 0
    for lid, mon in todo:
        try:
            n += save_line_month(lid, mon, {OITS})
        except Exception as e:
            print(f"[CB-HIST] line {lid} oits {mon} save failed: {str(e)[:160]}", flush=True)
    return n


def build_line_month(line_id: int, month: str, sheets: Optional[set] = None) -> dict:
    """{sheet: data} for one line and month; a sheet that fails is left out.
    sheets: only these copies (2026-11-20, the refresh after a save); None = all."""
    from routers.control_board_4m import get_4m, get_ops
    from routers.track_record import track_record_sheet
    from routers.line_rejection import sheet as rej_sheet
    want = (lambda k: k in SHEETS) if not sheets else (lambda k: k in sheets)
    out, errs = {}, {}
    for sk_name, sk_no in ((SKILL, 1), (SKILL2, 2)):       # 2026-12-23: + Sheet 2 of a two-crew line
        if want(sk_name):
            try:
                sk = build_skill(line_id, month, sk_no)
                if sk is not None:
                    out[sk_name] = sk
            except Exception as e:
                errs[sk_name] = str(e)[:120]
    if want(OITS):                                          # 2026-12-23
        try:
            oc = build_oits(line_id, month)
            if oc is not None:
                out[OITS] = oc
        except Exception as e:
            errs[OITS] = str(e)[:120]
    if sheets and not (set(sheets) - set(SKILLS) - {OITS}):
        if errs:
            print(f"[CB-HIST] line {line_id} {month}: not saved {errs}", flush=True)
        return out
    if want("4m"):
        try:
            out["4m"] = _readonly_4m(get_4m(line_id=line_id, month=month, user=None))
        except Exception as e:
            errs["4m"] = str(e)[:120]
    if want("ops"):
        try:
            out["ops"] = {"sheets": {str(n): _readonly_ops(get_ops(line_id=line_id, month=month, sheet=n, user=None))
                                     for n in (1, 2)}}
        except Exception as e:
            errs["ops"] = str(e)[:120]
    track = None
    if want("track") or want("defect"):          # the defect copy carries the track sheet's signatures
        try:
            track = track_record_sheet(line_id=line_id, month=month, user=None)
            if want("track"):
                with get_conn() as conn:
                    std = _std(dict_cursor(conn), line_id, month)
                out["track"] = {"sheet": track, "std": std, "cells": _cells("track-record", line_id, month)}
                # 2026-12-23: a two-model line (YWD_SS) — its INR sheet goes in the same copy
                if track.get("parts"):
                    out["track"]["inr"] = {"sheet": track_record_sheet(line_id=line_id, month=month, part="INR", user=None),
                                           "cells": _cells("track-record-inr", line_id, month)}
        except Exception as e:
            errs["track"] = str(e)[:120]
    if not want("defect"):
        if errs:
            print(f"[CB-HIST] line {line_id} {month}: not saved {errs}", flush=True)
        return out
    try:
        out["defect"] = {"rej": rej_sheet(line_id=line_id, month=month, include_test=0, user=None),
                         "sign": _sign_of(track) if track else None,
                         "cells": {"defect-std": _cells("defect-std", line_id, month),
                                   "defect-rec": _cells("defect-rec", line_id, month)}}
    except Exception as e:
        errs["defect"] = str(e)[:120]
    if errs:
        print(f"[CB-HIST] line {line_id} {month}: not saved {errs}", flush=True)
    return out


def save_line_month(line_id: int, month: str, sheets: Optional[set] = None, auto: bool = True) -> int:
    """auto (the hourly run, the admin "save now"): a copy an admin deleted on
    Historical Data is not saved again.  auto=False (the refresh right after a
    real save on the sheet, 2026-11-20): saves it, and it is no longer skipped."""
    want = set(sheets) if sheets else set(SHEETS)
    try:
        from routers import delete_guard as dg
        with get_conn() as conn:
            cur = dict_cursor(conn)
            if auto:
                skip = dg.skipped(cur, "cb-copy")
                want = {s for s in want
                        if dg.ref_key({"sheet": s, "line_id": int(line_id), "month": month}) not in skip}
            else:
                for s in want:
                    dg.allow_autosave(cur, "cb-copy", {"sheet": s, "line_id": int(line_id), "month": month})
            conn.commit()
    except Exception as e:
        print(f"[CB-HIST] deleted-copy check failed for line {line_id} {month}: {str(e)[:120]}", flush=True)
    if not want:
        return 0
    data = build_line_month(line_id, month, want)
    if not data:
        return 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        for sheet, d in data.items():
            cur.execute("""INSERT INTO mes_cb_history (sheet, line_id, month, data, saved_at)
                           VALUES (%s, %s, %s, %s::jsonb, now())
                           ON CONFLICT (sheet, line_id, month)
                           DO UPDATE SET data = EXCLUDED.data, saved_at = now()""",
                        (sheet, line_id, month, json.dumps(_jsonable(d))))
    return len(data)


# ── 2026-11-20 (operator): "save ke turant baad update ho" ────────────────────
# A save on a live sheet marks (line, month, sheet) as changed; a worker thread in
# the same API process rebuilds only that copy once the saving pauses (QUIET_S of
# no further saves, at most MAX_WAIT_S after the first one), so a leader tapping
# cell after cell costs one rebuild, and the save itself is not slowed at all.
# Any month - an earlier, frozen month too (admin corrections).  The hourly job
# stays as the safety net (auto data such as MES counts, a restart mid-wait).
QUIET_S, MAX_WAIT_S = 3.0, 20.0
_DIRTY: dict = {}                    # (line_id, month) -> [sheets, first_ts, last_ts]
_DLOCK = threading.Lock()
_WORKER: Optional[threading.Thread] = None
_SHEETS = {"4m", "ops", "track", "defect", SKILL, SKILL2, OITS}


def touch(line_id, month, sheets) -> None:
    """Mark a copy for refresh.  Never raises."""
    global _WORKER
    try:
        lid, mon = int(line_id), str(month or "")[:7]
        want = set(sheets or ()) & _SHEETS
        if not want or not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", mon):
            return
        now = _time.time()
        with _DLOCK:
            e = _DIRTY.get((lid, mon))
            if e:
                e[0] |= want
                e[2] = now
            else:
                _DIRTY[(lid, mon)] = [want, now, now]
            if _WORKER is None or not _WORKER.is_alive():
                _WORKER = threading.Thread(target=_refresh_loop, name="cb-hist-now", daemon=True)
                _WORKER.start()
    except Exception as e:
        print(f"[CB-HIST] touch failed: {str(e)[:120]}", flush=True)


def _refresh_loop() -> None:
    while True:
        _time.sleep(1.0)
        now, due = _time.time(), []
        with _DLOCK:
            for k, (sh, first, last) in list(_DIRTY.items()):
                if now - last >= QUIET_S or now - first >= MAX_WAIT_S:
                    due.append((k, sh))
                    del _DIRTY[k]
        for (lid, mon), sh in due:
            t0 = _time.time()
            try:
                n = save_line_month(lid, mon, sh, auto=False)
                print(f"[CB-HIST] after save: line {lid} {mon} {sorted(sh)} -> {n} copy(ies) in "
                      f"{_time.time() - t0:.1f}s", flush=True)
            except Exception as e:
                print(f"[CB-HIST] after save: line {lid} {mon} failed: {str(e)[:140]}", flush=True)


def _cin_place(cid) -> list:
    """(line_id, month) of a Change Information Note, for the refresh after its save."""
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT line_id, mark_date FROM mes_cb_cin WHERE id = %s", (int(cid),))
            r = cur.fetchone()
        if r and r.get("mark_date"):
            return [(r["line_id"], str(r["mark_date"])[:7], {"4m", "ops"})]
    except Exception as e:
        print(f"[CB-HIST] CIN {cid} place not read: {str(e)[:100]}", flush=True)
    return []


def refresh_after(extract):
    """Decorator for a save endpoint (put it UNDER the @router line): run the save
    unchanged; only when it succeeds, touch() what extract(kwargs, result) names -
    a list of (line_id, month, {sheets}).  The resolved signature is handed to
    FastAPI, because these modules use `from __future__ import annotations`."""
    import functools
    import inspect
    import typing

    def deco(fn):
        hints = typing.get_type_hints(fn)
        sig = inspect.signature(fn)
        params = [p.replace(annotation=hints.get(p.name, p.annotation)) for p in sig.parameters.values()]

        @functools.wraps(fn)
        def inner(*a, **kw):
            out = fn(*a, **kw)
            try:
                for lid, mon, sh in (extract(kw, out) or []):
                    touch(lid, mon, sh)
            except Exception as e:
                print(f"[CB-HIST] refresh mark after {fn.__name__} failed: {str(e)[:120]}", flush=True)
            return out

        inner.__signature__ = sig.replace(parameters=params,
                                          return_annotation=hints.get("return", sig.return_annotation))
        return inner
    return deco


def _active_lines() -> list:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id FROM mes_lines WHERE is_active ORDER BY id")
        return [int(r["id"]) for r in cur.fetchall()]


def _prev_month(d: date) -> str:
    p = d.replace(day=1) - timedelta(days=1)
    return p.strftime("%Y-%m")


# ── Red Bin rejections, per day ──────────────────────────────────────────
def save_rejections(date_from: date, date_to: date) -> int:
    """Upsert every (non-test) Red Bin record booked date_from..date_to (IST)."""
    from routers.line_rejection import records as rej_records, _section, _due
    res = rej_records(date_from=str(date_from), date_to=str(date_to), zone_id=None, line_id=None,
                      shift=None, status=None, include_test=0, q=None, limit=3000, user=None)
    rows = res.get("rows") or []
    if res.get("more"):
        print(f"[CB-HIST] Red Bin {date_from}..{date_to}: more than 3000 records, saved the first 3000", flush=True)
    from routers import delete_guard as dg
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        gone = dg.skipped(cur, "cb-rej")              # 2026-12-14: records an admin deleted are not saved again
        for r in rows:
            r = _jsonable(r)
            r["section"] = _section(r.get("machine"))
            r["due"] = _due(r.get("reason"))
            day = str(r.get("at") or "")[:10]
            if not day:
                continue
            if gone and dg.ref_key({"rec_date": day, "record_id": str(r["id"])}) in gone:
                continue
            cur.execute("""INSERT INTO mes_cb_rejection_day (rec_date, record_id, zone_name, line_name, data, saved_at)
                           VALUES (%s, %s, %s, %s, %s::jsonb, now())
                           ON CONFLICT (rec_date, record_id)
                           DO UPDATE SET zone_name = EXCLUDED.zone_name, line_name = EXCLUDED.line_name,
                                         data = EXCLUDED.data, saved_at = now()""",
                        (day, str(r["id"]), r.get("zone_name"), r.get("line_name"), json.dumps(r)))
    return len(rows)


# ── the run ──────────────────────────────────────────────────────────────
def run_save(first: bool = False, months: Optional[list] = None, line_ids: Optional[list] = None) -> dict:
    """One save run.  `months` / `line_ids` given = only those (admin button)."""
    if not _lock.acquire(blocking=False):
        return {"skipped": "a save run is already going"}
    t0 = _time.time()
    try:
        today = date.today()
        lines = line_ids or _active_lines()
        if months:
            plan = {m: lines for m in months}
        else:
            cur_m, prev_m = today.strftime("%Y-%m"), _prev_month(today)
            plan = {cur_m: lines}
            if today.day <= PREV_MONTH_UNTIL_DAY:
                plan[prev_m] = lines
            elif first:                                   # previous month never saved yet
                with get_conn() as conn:
                    cur = dict_cursor(conn)
                    _ensure(cur)
                    cur.execute("SELECT DISTINCT line_id FROM mes_cb_history WHERE month = %s", (prev_m,))
                    have = {int(r["line_id"]) for r in cur.fetchall()}
                missing = [l for l in lines if l not in have]
                if missing:
                    plan[prev_m] = missing
        n = 0
        for month, ls in plan.items():
            for lid in ls:
                try:
                    n += save_line_month(lid, month)
                except Exception as e:
                    print(f"[CB-HIST] line {lid} {month} save failed: {str(e)[:160]}", flush=True)
        if not months:                                    # 2026-12-12: Skill Matrix, the current 3-month revision
            qm = f"{today.year}-{(today.month - 1) // 3 * 3 + 1:02d}"
            for lid in lines:
                try:
                    n += save_line_month(lid, qm, set(SKILLS))
                except Exception as e:
                    print(f"[CB-HIST] line {lid} skill {qm} save failed: {str(e)[:160]}", flush=True)
        if not months:                                    # 2026-12-23: OITS months closed since the last run
            try:
                n += save_oits_closed()
            except Exception as e:
                print(f"[CB-HIST] OITS save failed: {str(e)[:160]}", flush=True)
        rej = 0
        if not months:
            try:
                d_from = today - timedelta(days=REJ_REFRESH_DAYS - 1)
                if first:
                    with get_conn() as conn:
                        cur = dict_cursor(conn)
                        _ensure(cur)
                        cur.execute("SELECT count(*) AS n FROM mes_cb_rejection_day")
                        if int((cur.fetchone() or {}).get("n") or 0) == 0:
                            d_from = date(2026, 4, 1)     # Red Bin portal's first record: 2-Apr-2026
                rej = save_rejections(d_from, today)
            except Exception as e:
                print(f"[CB-HIST] Red Bin save failed: {str(e)[:160]}", flush=True)
        out = {"sheets_saved": n, "months": {m: len(ls) for m, ls in plan.items()},
               "rejections_saved": rej, "seconds": round(_time.time() - t0, 1)}
        print(f"[CB-HIST] saved {out}", flush=True)
        return out
    finally:
        _lock.release()


def start_cb_history(minute: int = 15) -> None:
    """Hourly saver; first run 3 minutes after the start."""
    def _loop():
        _time.sleep(180)
        first = True
        while True:
            try:
                run_save(first=first)
            except Exception as e:
                print(f"[CB-HIST] run error: {str(e)[:160]}", flush=True)
            first = False
            now = datetime.now()
            nxt = now.replace(minute=minute, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(hours=1)
            _time.sleep(max(60, (nxt - now).total_seconds()))
    threading.Thread(target=_loop, name="cb-history", daemon=True).start()
    print("[CB-HIST] hourly saver started", flush=True)


# ── API ──────────────────────────────────────────────────────────────────
def _allowed_lines(user) -> Optional[set]:
    """None = every line; else the line ids this login may see (as /api/lines/)."""
    if not user or user.get("role") == "admin":
        return None
    from routers.lines import list_lines
    return {int(l["id"]) for l in (list_lines(plant_id=None, user=user) or [])}


def _check_line(user, line_id: int) -> None:
    ok = _allowed_lines(user)
    if ok is not None and line_id not in ok:
        raise HTTPException(403, "This line is not assigned to your login")


@router.get("/months")
def months(sheet: str = Query(...), line_id: int = Query(...), user=Depends(get_current_user)):
    if sheet not in COPY_SHEETS:
        raise HTTPException(400, "unknown sheet")
    _check_line(user, line_id)
    if sheet in SKILLS:
        line_id = _sm_home(line_id)              # 2026-12-16: Loop Pipe = one Skill Matrix
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT month, saved_at FROM mes_cb_history
                        WHERE sheet = %s AND line_id = %s ORDER BY month DESC""", (sheet, line_id))
        return [{"month": r["month"], "saved_at": r["saved_at"].isoformat(timespec="seconds")}
                for r in cur.fetchall()]


@router.get("/sheet")
def saved_sheet(sheet: str = Query(...), line_id: int = Query(...),
                month: str = Query(..., pattern=r"^\d{4}-\d{2}$"), user=Depends(get_current_user)):
    if sheet not in COPY_SHEETS:
        raise HTTPException(400, "unknown sheet")
    _check_line(user, line_id)
    hl = _sm_home(line_id) if sheet in SKILLS else line_id     # 2026-12-16: Loop Pipe = one Skill Matrix
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT data, saved_at FROM mes_cb_history
                        WHERE sheet = %s AND line_id = %s AND month = %s""", (sheet, hl, month))
        r = cur.fetchone()
        data = plain_tree(cur, r["data"]) if r else None        # 18-Dec: names saved with a login code
    if not r:
        return {"sheet": sheet, "line_id": line_id, "month": month, "saved_at": None, "data": None}
    return {"sheet": sheet, "line_id": line_id, "month": month,
            "saved_at": r["saved_at"].isoformat(timespec="seconds"), "data": data}


@router.get("/rejection-filters")
def rejection_filters(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT DISTINCT zone_name, line_name FROM mes_cb_rejection_day
                        ORDER BY zone_name, line_name""")
        rows = cur.fetchall()
        cur.execute("SELECT min(rec_date) AS d0, max(rec_date) AS d1, max(saved_at) AS at FROM mes_cb_rejection_day")
        m = cur.fetchone() or {}
    return {"pairs": [{"zone": r["zone_name"], "line": r["line_name"]} for r in rows],
            "first_day": str(m["d0"]) if m.get("d0") else None,
            "last_day": str(m["d1"]) if m.get("d1") else None,
            "saved_at": m["at"].isoformat(timespec="seconds") if m.get("at") else None}


@router.get("/rejections")
def rejections(date_from: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
               date_to: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
               zone: Optional[str] = None, line: Optional[str] = None,
               user=Depends(get_current_user)):
    d0, d1 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    if d1 < d0:
        raise HTTPException(400, "date_to is before date_from")
    if (d1 - d0).days > 366:
        raise HTTPException(400, "choose at most one year")
    sql = ["SELECT rec_date, data, saved_at FROM mes_cb_rejection_day WHERE rec_date BETWEEN %s AND %s"]
    p: list = [d0, d1]
    if zone:
        sql.append("AND zone_name = %s"); p.append(zone)
    if line:
        sql.append("AND line_name = %s"); p.append(line)
    sql.append("ORDER BY rec_date, data->>'at'")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute(" ".join(sql), p)
        rows = cur.fetchall()
    days: dict = {}
    for r in rows:
        k = str(r["rec_date"])
        days.setdefault(k, {"date": k, "records": [], "qty": 0, "saved_at": None})
        days[k]["records"].append(r["data"])
        days[k]["qty"] += int((r["data"] or {}).get("qty") or 0)
        at = r["saved_at"].isoformat(timespec="seconds")
        days[k]["saved_at"] = max(days[k]["saved_at"] or at, at)
    return {"days": sorted(days.values(), key=lambda x: x["date"], reverse=True)}


@router.post("/save")
def save_now(month: Optional[str] = None, line_id: Optional[int] = None, admin=Depends(require_admin)):
    """Admin: save now (a given month, else the normal run)."""
    if month and not MONTH_RE.match(month):
        raise HTTPException(400, "month must be YYYY-MM")
    return run_save(months=[month] if month else None, line_ids=[line_id] if line_id else None)



# ── 2026-11-20 (operator): Delete on Historical Data (admin, delete password) ──
# "Saved copy only": the live Control Board data is not touched.  Everything
# removed goes to mes_deleted_items first (routers/delete_guard.py, restorable).
TYPED_DOCS = {"annual-safety", "q-chart", "5s-daily", "swct-monitor", "swct-daily"}


@router.delete("/copy")
def delete_copy(sheet: str = Query(...), line_id: int = Query(...),
                month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"), admin=Depends(require_admin)):
    """One saved monthly copy (4m / ops / track / defect; 12-Dec: a Skill Matrix 3-month copy).  The hourly save
    does not bring it back; a real save on that sheet and month does."""
    if sheet not in COPY_SHEETS:
        raise HTTPException(400, "unknown sheet")
    if sheet in SKILLS:
        line_id = _sm_home(line_id)              # 2026-12-16: Loop Pipe = one Skill Matrix
    from routers import delete_guard as dg
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT data, saved_at FROM mes_cb_history
                        WHERE sheet = %s AND line_id = %s AND month = %s FOR UPDATE""", (sheet, line_id, month))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "No saved copy of this sheet for this line and month")
        bid = dg.trash(cur, "cb-copy", {"sheet": sheet, "line_id": line_id, "month": month},
                       {"data": r["data"], "saved_at": r["saved_at"].isoformat()}, admin.get("username"))
        cur.execute("DELETE FROM mes_cb_history WHERE sheet = %s AND line_id = %s AND month = %s",
                    (sheet, line_id, month))
        # 2026-12-14 (operator: "historical data se delete hone ke baad approval aur pending task se bhi hat jana chahiye")
        from routers.cb_approval import close_for_deleted_copy
        closed = close_for_deleted_copy(cur, sheet, line_id, month, admin.get("username"))
        conn.commit()
    print(f"[CB-HIST] {admin.get('username')} deleted the saved {sheet} copy of line {line_id} {month} (backup {bid})"
          + (f"; {closed} week approval(s) closed" if closed else ""), flush=True)
    return {"ok": True, "backup_id": bid, "approvals_closed": closed}


@router.delete("/rejections")
def delete_rejections(date_from: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
                      date_to: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
                      zone: Optional[str] = None, line: Optional[str] = None, admin=Depends(require_admin)):
    """2026-12-14 (operator: Delete all): every saved Red Bin record the Line Rejection tab shows for these
    filters (same as GET /rejections).  Each record is kept in mes_deleted_items (restorable) and is not saved
    again by the hourly save; the Red Bin portal's own records are not touched."""
    from routers import delete_guard as dg
    d0, d1 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    if d1 < d0:
        raise HTTPException(400, "date_to is before date_from")
    if (d1 - d0).days > 366:
        raise HTTPException(400, "choose at most one year")
    sql = ["SELECT rec_date, record_id, zone_name, line_name, data, saved_at FROM mes_cb_rejection_day "
           "WHERE rec_date BETWEEN %s AND %s"]
    p: list = [d0, d1]
    if zone:
        sql.append("AND zone_name = %s"); p.append(zone)
    if line:
        sql.append("AND line_name = %s"); p.append(line)
    sql.append("FOR UPDATE")
    who = admin.get("username")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute(" ".join(sql), p)
        rows = cur.fetchall()
        if not rows:
            raise HTTPException(404, "No saved Line Rejection record for these filters")
        for r in rows:
            dg.trash(cur, "cb-rej", {"rec_date": str(r["rec_date"]), "record_id": r["record_id"]},
                     {"zone_name": r["zone_name"], "line_name": r["line_name"], "data": r["data"],
                      "saved_at": r["saved_at"].isoformat() if r.get("saved_at") else None}, who)
        cur.execute("""DELETE FROM mes_cb_rejection_day t USING (SELECT unnest(%s::date[]) AS d, unnest(%s::text[]) AS k) x
                        WHERE t.rec_date = x.d AND t.record_id = x.k""",
                    ([r["rec_date"] for r in rows], [r["record_id"] for r in rows]))
        n = cur.rowcount
        conn.commit()
    print(f"[CB-HIST] {who} deleted {n} saved Red Bin records {d0}..{d1} zone={zone or 'all'} line={line or 'all'}", flush=True)
    return {"ok": True, "deleted": n}


@router.delete("/rejection")
def delete_rejection(date_: str = Query(..., alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
                     record_id: str = Query(..., min_length=1, max_length=64), admin=Depends(require_admin)):
    """2026-12-14 (operator: "historical data page par sabhi tabs me delete ka button"): one saved Red Bin
    record of a day (Line Rejection tab).  Only MES's saved copy: the Red Bin portal's own record is not touched
    (MES only reads it).  Kept in mes_deleted_items (restorable); the hourly save does not bring it back."""
    from routers import delete_guard as dg
    d = date.fromisoformat(date_)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT rec_date, record_id, zone_name, line_name, data, saved_at FROM mes_cb_rejection_day
                        WHERE rec_date = %s AND record_id = %s FOR UPDATE""", (d, record_id))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "This record is not in the saved Line Rejection data")
        bid = dg.trash(cur, "cb-rej", {"rec_date": str(d), "record_id": record_id},
                       {"zone_name": r["zone_name"], "line_name": r["line_name"], "data": r["data"],
                        "saved_at": r["saved_at"].isoformat() if r.get("saved_at") else None}, admin.get("username"))
        cur.execute("DELETE FROM mes_cb_rejection_day WHERE rec_date = %s AND record_id = %s", (d, record_id))
        conn.commit()
    print(f"[CB-HIST] {admin.get('username')} deleted the saved Red Bin record {record_id} of {d} "
          f"({r['line_name']}) (backup {bid})", flush=True)
    return {"ok": True, "backup_id": bid}


@router.delete("/cells")
def delete_cells(doc: List[str] = Query(...), line_id: int = Query(...), period: str = Query(...),
                 admin=Depends(require_admin)):
    """Annual Safety / Q Chart / 5S / SWCT have no separate copy: their stored
    entries ARE the record, so Delete clears that line's entries of the period."""
    from routers import delete_guard as dg
    from routers.control_board_cells import DOCS as CELL_DOCS
    docs = [d for d in dict.fromkeys(doc)]
    for d in docs:
        if d not in TYPED_DOCS:
            raise HTTPException(400, f"{d}: not a typed-only sheet")
        rx = CELL_DOCS.get(d)
        if rx and not re.match(rx, period):
            raise HTTPException(400, f"{d}: bad period {period}")
    n = 0
    bids = []
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        for d in docs:
            cur.execute("""SELECT cell_key, value, updated_by, updated_at FROM mes_cb_doc_cell
                            WHERE doc = %s AND line_id = %s AND period = %s FOR UPDATE""", (d, line_id, period))
            rows = cur.fetchall()
            if not rows:
                continue
            bids.append(dg.trash(cur, "cb-cells", {"doc": d, "line_id": line_id, "period": period},
                                 [dict(x, updated_at=x["updated_at"].isoformat() if x.get("updated_at") else None)
                                  for x in rows], admin.get("username"), skip_autosave=False))
            cur.execute("DELETE FROM mes_cb_doc_cell WHERE doc = %s AND line_id = %s AND period = %s",
                        (d, line_id, period))
            n += cur.rowcount
        conn.commit()
    if not n:
        raise HTTPException(404, "Nothing is entered on this sheet for this line and period")
    print(f"[CB-HIST] {admin.get('username')} cleared {n} entries of {docs} line {line_id} {period} (backup {bids})", flush=True)
    return {"ok": True, "cleared": n, "backup_ids": bids}


def _del_cin(cur, r: dict, who: str) -> int:
    """Remove one note with its change log and alarms, kept in mes_deleted_items first (same transaction)."""
    from routers import delete_guard as dg
    cid = r["id"]
    logs = {}
    for t in ("mes_cb_cin_log", "mes_cb_cin_alarm"):
        cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (t,))
        if (cur.fetchone() or {}).get("ok"):
            cur.execute(f"SELECT * FROM {t} WHERE cin_id = %s", (cid,))
            logs[t] = cur.fetchall()
    bid = dg.trash(cur, "cin", {"id": cid, "line_id": r["line_id"], "date": str(r["mark_date"])},
                   {"note": r, "related": logs}, who, skip_autosave=False)
    for t, rows in logs.items():
        if rows:
            cur.execute(f"DELETE FROM {t} WHERE cin_id = %s", (cid,))
    cur.execute("DELETE FROM mes_cb_cin WHERE id = %s", (cid,))
    return bid


@router.delete("/cin")
def delete_cin_month(line_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
                     admin=Depends(require_admin)):
    """2026-12-14 (operator: "jo upar aa raha hai usko delete all ka button kar de"): every note of the line in
    the month (Historical → CIN, Delete all).  A note MES still needs (delete_block) is kept and named."""
    from routers.control_board_cin import delete_block, _no
    d0 = date(int(month[:4]), int(month[5:7]), 1)
    d1 = (d0 + timedelta(days=32)).replace(day=1)
    done, kept = [], []
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT * FROM mes_cb_cin WHERE line_id = %s AND mark_date >= %s AND mark_date < %s
                        ORDER BY id FOR UPDATE""", (line_id, d0, d1))
        rows = [dict(x) for x in cur.fetchall()]
        if not rows:
            raise HTTPException(404, "No Change Information Note of this line in this month")
        for r in rows:
            why = delete_block(r)
            if why:
                kept.append({"id": r["id"], "no": _no(r["id"]), "why": why})
                continue
            _del_cin(cur, r, admin.get("username"))
            done.append(_no(r["id"]))
        conn.commit()
    print(f"[CB-HIST] {admin.get('username')} deleted all CIN of line {line_id} {month}: {len(done)} deleted "
          f"{done}, {len(kept)} kept (still required)", flush=True)
    return {"ok": True, "deleted": done, "kept": kept}


@router.delete("/cin/{cid}")
def delete_cin(cid: int, admin=Depends(require_admin)):
    """A Change Information Note.  A note MES raised from an Operator sheet mark
    (● / □) or the Shift Allocation that still needs it would be raised again at
    once while MES re-checks its day, so it is refused then, naming the reason
    (control_board_cin.delete_block); 2026-12-02 (operator): once the day is no
    longer re-checked, an admin may delete it."""
    from routers import delete_guard as dg
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_cb_cin WHERE id = %s FOR UPDATE", (cid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Note not found")
        from routers.control_board_cin import delete_block   # lazy: that module imports this one
        why = delete_block(r)
        if why:
            raise HTTPException(409, why)
        bid = _del_cin(cur, r, admin.get("username"))
        conn.commit()
    print(f"[CB-HIST] {admin.get('username')} deleted CIN {cid} of line {r['line_id']} {r['mark_date']} (backup {bid})"
          + (" - automatic note still marked required; its day is no longer re-checked"
             if r.get("source") == "AUTO" and r.get("active") else ""), flush=True)
    return {"ok": True, "backup_id": bid}

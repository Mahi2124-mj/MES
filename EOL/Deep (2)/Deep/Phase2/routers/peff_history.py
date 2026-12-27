"""
routers/peff_history.py - Historical Data: the Hourly Sheet (PEFF check-sheet)
of every line and shift, saved at shift end.  2026-11-20.

Operator (20-Nov): "jo hourly sheet hai usko bhi historical data me auto save
karwa de, shift end pe complete hourly sheet save ho jaye".

The Hourly Sheet (/peff-sheet, public/peff-sheet.html) builds itself in the
browser from a handful of GET calls.  A saved copy is exactly those answers for
one line / production date / shift, produced by the same functions:
  /api/peff/data?line_id=&date=&shift=           routers.peff.peff_data
  /api/config/shifts/{line} , /breaks/{line}      routers.config
  /api/manpower/allocations?line_id=&date=&shift= routers.manpower (Monday..date,
                                                   the sheet's "present manpower" rule)
  /api/working-calendar/day?date=                 routers.working_calendar
  /api/leaders/for-line?line_id=&date=&shift=     routers.leaders
  /api/lines/                                     this line only
stored under the very URL the sheet asks for.  peff-sheet.html?hist=1 answers
its own requests from the copy, so the saved sheet opens in the same format,
read-only, with Save PDF as usual.  Entries typed into the live sheet are not
stored anywhere, so they are not in the copy either.

When (background thread, one API process, every 5 minutes):
  * 10 min after the shift ends (A 17:25, B 03:25 with today's shift master);
  * once more 10 min after the next shift starts (A 18:40, B 08:40), so
    overtime worked in the gap after the shift is in the copy ("final").
A shift with no parts and no allocation (line not running) is not saved.
First run after a start: every shift since FIRST_DAY that has no copy yet.

Table (own, created once): mes_peff_history.  Read-only for every other table.

GET  /api/peff-history/list?line_id=&month=YYYY-MM      saved shifts of a line
GET  /api/peff-history/snapshot?line_id=&date=&shift=    one saved copy
POST /api/peff-history/save?line_id=&date=&shift=        (admin) save now
"""
from __future__ import annotations

import json
import threading
import time as _time
from datetime import date, datetime, time, timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from sheet_names import plain_tree   # 18-Dec: a person's name on a sheet, not the login's code

router = APIRouter(prefix="/api/peff-history", tags=["peff-history"])

SHIFTS = ("A", "B")                 # the sheet offers A and B only
FIRST_DELAY = timedelta(minutes=10)  # after the shift end / next shift start
FIRST_DAY = date(2026, 11, 1)        # first run fills shifts from here (no copy yet)
LOOP_S = 300
_SVC_USER = {"id": 0, "username": "hourly-sheet-history", "role": "admin"}
_ready = False
_lock = threading.Lock()


# ── schema ───────────────────────────────────────────────────────────────
def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    cur.execute("""SELECT count(*) AS n FROM pg_class WHERE relkind = 'r'
                      AND relname IN ('mes_peff_history', 'mes_peff_manual', 'mes_peff_manual_log')""")
    if int((cur.fetchone() or {}).get("n") or 0) < 3:
        with get_conn() as c2:                       # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_peff_history (
                    line_id    INTEGER     NOT NULL,
                    prod_date  DATE        NOT NULL,
                    shift      VARCHAR(4)  NOT NULL,
                    data       JSONB       NOT NULL,
                    final      BOOLEAN     NOT NULL DEFAULT FALSE,
                    saved_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (line_id, prod_date, shift))""")
            # 2026-11-20 — what people type into the Hourly Sheet (auto-saved 5 s
            # after typing) + every change, old and new.
            k.execute("""CREATE TABLE IF NOT EXISTS mes_peff_manual (
                    line_id    INTEGER     NOT NULL,
                    prod_date  DATE        NOT NULL,
                    shift      VARCHAR(4)  NOT NULL,
                    data       JSONB       NOT NULL,
                    updated_by TEXT,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (line_id, prod_date, shift))""")
            k.execute("""CREATE TABLE IF NOT EXISTS mes_peff_manual_log (
                    id         SERIAL PRIMARY KEY,
                    line_id    INTEGER     NOT NULL,
                    prod_date  DATE        NOT NULL,
                    shift      VARCHAR(4)  NOT NULL,
                    changes    JSONB       NOT NULL,
                    changed_by TEXT,
                    changed_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
            c2.commit()
    _ready = True


# ── building one saved copy ──────────────────────────────────────────────
def _enc(v):
    return jsonable_encoder(v)


def _q(**kw) -> str:
    """Query string in the sheet's own order and encoding (encodeURIComponent)."""
    return "&".join(f"{k}={quote(str(v), safe='')}" for k, v in kw.items())


def build_snapshot(line_id: int, d: date, shift: str) -> dict:
    """{url: answer} for every request the sheet makes for this line / date / shift.
    An answer that fails is stored as None (the sheet then behaves as on a failed
    request)."""
    from routers import peff, config, manpower, working_calendar, leaders, lines
    u = dict(_SVC_USER)
    ds = d.isoformat()
    out: dict = {}

    def put(url, fn):
        try:
            out[url] = _enc(fn())
        except Exception as e:
            out[url] = None
            print(f"[PEFF-HIST] line {line_id} {ds} {shift}: {url.split('?')[0]} failed: {str(e)[:120]}", flush=True)

    put(f"/api/peff/data?{_q(line_id=line_id, date=ds, shift=shift)}",
        lambda: peff.peff_data(line_id=line_id, date=ds, shift=shift, user=u))
    put(f"/api/config/shifts/{line_id}", lambda: config.get_shifts(line_id=line_id, user=u))
    put(f"/api/config/breaks/{line_id}", lambda: config.get_breaks(line_id=line_id, user=u))
    back = d.weekday()                               # days since Monday (the sheet's rule)
    for i in range(back + 1):
        di = (d - timedelta(days=i)).isoformat()
        put(f"/api/manpower/allocations?{_q(line_id=line_id, date=di, shift=shift)}",
            lambda di=di: manpower.list_allocations(line_id=line_id, date=di, shift=shift,
                                                    include_history=False, user=u))
    put(f"/api/working-calendar/day?{_q(date=ds)}", lambda: working_calendar.get_day(date_=ds, user=u))
    put(f"/api/leaders/for-line?{_q(line_id=line_id, date=ds, shift=shift)}",
        lambda: leaders.leaders_for_line(line_id=line_id, date=ds, shift=shift, user=u))
    put("/api/lines/", lambda: [l for l in (lines.list_lines(plant_id=None, user=u) or [])
                                if int(l.get("id") or 0) == int(line_id)])
    put(f"/api/peff-history/manual?{_q(line_id=line_id, date=ds, shift=shift)}",
        lambda: _read_manual(line_id, d, shift))
    # 2026-11-23 — Prepared by / Checked by (routers/peff_approval.py)
    ap = _approval_url(line_id, d, shift)
    put(ap, lambda: _approval_copy(line_id, d, shift))
    if out.get(ap) is None:
        out.pop(ap, None)
    return out


def _approval_url(line_id: int, d: date, shift: str) -> str:
    return f"/api/peff-approval?{_q(line_id=line_id, date=d.isoformat(), shift=shift)}"


def _approval_copy(line_id: int, d: date, shift: str):
    from routers import peff_approval
    return peff_approval.copy_view(line_id, d, shift)


def _ran(snap: dict, line_id: int, d: date, shift: str) -> bool:
    """Did the line run this shift?  Parts made, or people allocated."""
    pd = snap.get(f"/api/peff/data?{_q(line_id=line_id, date=d.isoformat(), shift=shift)}") or {}
    t = (pd.get("totals") or {}) if isinstance(pd, dict) else {}
    if int(t.get("total") or 0) > 0 or int(t.get("ok") or 0) > 0:
        return True
    al = snap.get(f"/api/manpower/allocations?{_q(line_id=line_id, date=d.isoformat(), shift=shift)}")
    return bool(al)


def save_shift(line_id: int, d: date, shift: str, final: bool, force: bool = False) -> bool:
    """Build and store one copy.  False = the line did not run (nothing stored)."""
    snap = build_snapshot(line_id, d, shift)
    if not force and not _ran(snap, line_id, d, shift):
        return False
    # 2026-11-23 — the shift has ended: the leader's sign is put and the sheet
    # goes to the line's shift in-charges (routers/peff_approval.py);
    # the copy then shows that state.  Never stops the copy being saved.
    try:
        from routers import peff_approval
        if peff_approval.at_shift_end(line_id, d, shift):
            snap[_approval_url(line_id, d, shift)] = _enc(peff_approval.copy_view(line_id, d, shift))
    except Exception as e:
        print(f"[PEFF-HIST] approval step failed ({line_id} {d} {shift}): {str(e)[:140]}", flush=True)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""INSERT INTO mes_peff_history (line_id, prod_date, shift, data, final, saved_at)
                       VALUES (%s, %s, %s, %s::jsonb, %s, now())
                       ON CONFLICT (line_id, prod_date, shift)
                       DO UPDATE SET data = EXCLUDED.data, final = EXCLUDED.final, saved_at = now()""",
                    (line_id, d, shift, json.dumps(snap), final))
        conn.commit()
    return True


# ── when is a shift due ──────────────────────────────────────────────────
def _shift_times(cur) -> dict:
    """line_id -> {shift: (start, end)} from the shift master (A / B rows)."""
    cur.execute("""SELECT c.line_id, c.shift_name, c.start_time, c.end_time
                     FROM mes_shift_configs c JOIN mes_lines l ON l.id = c.line_id
                    WHERE l.is_active AND c.shift_name IN ('A', 'B')""")
    out: dict = {}
    for r in cur.fetchall():
        if r["start_time"] is not None and r["end_time"] is not None:
            out.setdefault(int(r["line_id"]), {})[r["shift_name"]] = (r["start_time"], r["end_time"])
    return out


def _active_shifts(cur) -> dict:
    cur.execute("SELECT id, active_shifts FROM mes_lines WHERE is_active")
    out = {}
    for r in cur.fetchall():
        sh = {x.strip().upper() for x in str(r["active_shifts"] or "A,B").split(",")}
        out[int(r["id"])] = [s for s in SHIFTS if s in sh]
    return out


def _due(d: date, shift: str, cfg: dict) -> tuple:
    """(first_due, final_due) datetimes of the copy of production date d."""
    st, en = cfg[shift]
    start = datetime.combine(d, st)
    end = datetime.combine(d, en)
    if end <= start:                                 # crosses midnight (B)
        end += timedelta(days=1)
    other = "B" if shift == "A" else "A"
    if other in cfg:
        nxt = datetime.combine(end.date(), cfg[other][0])
        if nxt < end:
            nxt += timedelta(days=1)
    else:
        nxt = start + timedelta(days=1)
    return end + FIRST_DELAY, max(nxt, end) + FIRST_DELAY


def run_due(first: bool = False, now: Optional[datetime] = None, save=None) -> dict:
    """Save every shift that is due and not saved yet (or saved before its final time)."""
    if not _lock.acquire(blocking=False):
        return {"skipped": "a run is already going"}
    t0 = _time.time()
    saved = skipped = 0
    try:
        now = now or datetime.now()
        save = save or save_shift
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            times = _shift_times(cur)
            active = _active_shifts(cur)
            since = FIRST_DAY if first else (now.date() - timedelta(days=2))
            cur.execute("""SELECT line_id, prod_date, shift, final FROM mes_peff_history
                            WHERE prod_date >= %s""", (since,))
            have = {(int(r["line_id"]), r["prod_date"], r["shift"]): bool(r["final"]) for r in cur.fetchall()}
            try:                                     # copies an admin deleted: not saved again
                from routers import delete_guard as dg
                for k in dg.skipped(cur, "peff-copy"):
                    j = json.loads(k)
                    have[(int(j["line_id"]), date.fromisoformat(j["date"]), j["shift"])] = True
            except Exception as e:
                print(f"[PEFF-HIST] deleted-copy check failed: {str(e)[:120]}", flush=True)
            conn.rollback()
        work = []
        d = since
        while d <= now.date():
            for lid, shs in active.items():
                cfg = times.get(lid) or {}
                for sh in shs:
                    if sh not in cfg:
                        continue
                    first_due, final_due = _due(d, sh, cfg)
                    if now < first_due:
                        continue
                    k = (lid, d, sh)
                    if k in have and (have[k] or now < final_due):
                        continue
                    work.append((lid, d, sh, now >= final_due))
            d += timedelta(days=1)
        for lid, d, sh, final in work:
            try:
                if save(lid, d, sh, final):
                    saved += 1
                else:
                    skipped += 1
            except Exception as e:
                print(f"[PEFF-HIST] line {lid} {d} {sh} save failed: {str(e)[:160]}", flush=True)
            if first:
                _time.sleep(1.0)                         # back-fill: one shift a second, out of the way
        # 2026-11-23 — Hourly Sheet approval: copies saved without the shift-end
        # step get it now (quietly), then ONE notification per shift in-charge
        # for the sheets newly waiting on Awaiting Approval
        try:
            from routers import peff_approval
            peff_approval.catch_up()
            peff_approval.notify_new()
        except Exception as e:
            print(f"[PEFF-HIST] approval batch failed: {str(e)[:140]}", flush=True)
        out = {"saved": saved, "not_running": skipped, "checked": len(work),
               "seconds": round(_time.time() - t0, 1)}
        if work:
            print(f"[PEFF-HIST] {out}", flush=True)
        return out
    finally:
        _lock.release()


def start_peff_history() -> None:
    """Saver loop; first run 4 minutes after the start (after cb-history's)."""
    def _loop():
        _time.sleep(240)
        first = True
        while True:
            try:
                run_due(first=first)
            except Exception as e:
                print(f"[PEFF-HIST] run error: {str(e)[:160]}", flush=True)
            first = False
            _time.sleep(LOOP_S)
    threading.Thread(target=_loop, name="peff-history", daemon=True).start()
    print("[PEFF-HIST] shift-end saver started", flush=True)


# ── API ──────────────────────────────────────────────────────────────────
def _check_line(user, line_id: int) -> None:
    from routers.cb_history import _check_line as chk
    chk(user, line_id)


def _parse(ds: str) -> date:
    try:
        return datetime.strptime(ds, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")


@router.get("/list")
def list_saved(line_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
               user=Depends(get_current_user)):
    _check_line(user, line_id)
    y, m = int(month[:4]), int(month[5:7])
    d0 = date(y, m, 1)
    d1 = date(y + (m == 12), (m % 12) + 1, 1)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT prod_date, shift, final, saved_at
                         FROM mes_peff_history
                        WHERE line_id = %s AND prod_date >= %s AND prod_date < %s
                        ORDER BY prod_date DESC, shift""", (line_id, d0, d1))
        rows = cur.fetchall()
        # parts of each copy (from the saved /api/peff/data answer)
        cur.execute("""SELECT prod_date, shift, v -> 'totals' AS totals
                         FROM mes_peff_history h, jsonb_each(h.data) AS e(k, v)
                        WHERE h.line_id = %s AND h.prod_date >= %s AND h.prod_date < %s
                          AND e.k LIKE '/api/peff/data?%%'""", (line_id, d0, d1))
        tot = {(r["prod_date"], r["shift"]): r["totals"] for r in cur.fetchall()}
    return [{"date": r["prod_date"].isoformat(), "shift": r["shift"], "final": bool(r["final"]),
             "saved_at": r["saved_at"].isoformat(timespec="seconds"),
             "totals": tot.get((r["prod_date"], r["shift"]))} for r in rows]


@router.get("/snapshot")
def snapshot(line_id: int = Query(...), date_: str = Query(..., alias="date"),
             shift: str = Query(..., pattern=r"^[AB]$"), user=Depends(get_current_user)):
    _check_line(user, line_id)
    d = _parse(date_)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT data, final, saved_at FROM mes_peff_history
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""", (line_id, d, shift))
        r = cur.fetchone()
        data = plain_tree(cur, r["data"]) if r else None        # 18-Dec: names saved with a login code
    if not r:
        raise HTTPException(404, "No saved Hourly Sheet for this line, date and shift")
    return {"line_id": line_id, "date": d.isoformat(), "shift": shift, "final": bool(r["final"]),
            "saved_at": r["saved_at"].isoformat(timespec="seconds"), "data": data}


@router.post("/save")
def save_now(line_id: int = Query(...), date_: str = Query(..., alias="date"),
             shift: str = Query(..., pattern=r"^[AB]$"), admin=Depends(require_admin)):
    d = _parse(date_)
    if d > date.today():
        raise HTTPException(409, "That production date has not happened yet")
    ok = save_shift(line_id, d, shift, final=True, force=True)
    return {"ok": ok, "line_id": line_id, "date": d.isoformat(), "shift": shift}



# ── 2026-11-20 (operator): "hourly sheet me manual type data ko bhi save kar de,
# likhne ke 5 second baad" ─────────────────────────────────────────────────────
# peff-sheet.html sends every field typed into (key = the field's place on the
# sheet) 5 s after the last keystroke; it reads them back on every load and puts
# them over the MES values.  A saved shift copy that exists is rebuilt a few
# seconds after the change, so Historical Data shows the typed entries too.
# Who: any login that may see the line, for the running production day and the
# one before (B shift / next-morning entries); admin for any day up to today.
import re as _re
from pydantic import BaseModel
from typing import Dict

_KEY = _re.compile(r"^[a-z]{1,3}\d{1,4}$")
MAX_FIELDS, MAX_LEN = 800, 500
REFRESH_QUIET_S = 5.0
_MDIRTY: dict = {}
_MLOCK = threading.Lock()
_MWORKER: Optional[threading.Thread] = None


def _prod_today() -> date:
    now = datetime.now()                             # 08:30 -> 08:30 production day
    return now.date() if now.time() >= time(8, 30) else now.date() - timedelta(days=1)


def _read_manual(line_id: int, d: date, shift: str) -> dict:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("""SELECT data, updated_by, updated_at FROM mes_peff_manual
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""", (line_id, d, shift))
        r = cur.fetchone()
    if not r:
        return {"values": {}, "updated_by": None, "updated_at": None}
    return {"values": r["data"] or {}, "updated_by": r["updated_by"],
            "updated_at": r["updated_at"].isoformat(timespec="seconds")}


def _refresh_later(line_id: int, d: date, shift: str) -> None:
    global _MWORKER
    with _MLOCK:
        _MDIRTY[(line_id, d, shift)] = _time.time()
        if _MWORKER is None or not _MWORKER.is_alive():
            _MWORKER = threading.Thread(target=_refresh_loop, name="peff-hist-now", daemon=True)
            _MWORKER.start()


def _refresh_loop() -> None:
    while True:
        _time.sleep(1.0)
        now, due = _time.time(), []
        with _MLOCK:
            for k, t in list(_MDIRTY.items()):
                if now - t >= REFRESH_QUIET_S:
                    due.append(k)
                    del _MDIRTY[k]
        for lid, d, sh in due:
            try:
                with get_conn() as conn:
                    cur = dict_cursor(conn)
                    cur.execute("""SELECT final FROM mes_peff_history
                                    WHERE line_id = %s AND prod_date = %s AND shift = %s""", (lid, d, sh))
                    r = cur.fetchone()
                    conn.rollback()
                if r:                                # only a copy that exists is rebuilt
                    save_shift(lid, d, sh, final=bool(r["final"]), force=True)
                    print(f"[PEFF-HIST] copy of line {lid} {d} {sh} rebuilt after typed entries", flush=True)
            except Exception as e:
                print(f"[PEFF-HIST] rebuild after typed entries failed ({lid} {d} {sh}): {str(e)[:140]}", flush=True)


class ManualBody(BaseModel):
    line_id: int
    date: str
    shift: str
    values: Dict[str, str]


@router.get("/manual")
def get_manual(line_id: int = Query(...), date_: str = Query(..., alias="date"),
               shift: str = Query(..., pattern=r"^[AB]$"), user=Depends(get_current_user)):
    _check_line(user, line_id)
    return _read_manual(line_id, _parse(date_), shift)


@router.put("/manual")
def put_manual(body: ManualBody, user=Depends(get_current_user)):
    if body.shift not in SHIFTS:
        raise HTTPException(400, "shift must be A or B")
    _check_line(user, body.line_id)
    d = _parse(body.date)
    admin = (user or {}).get("role") in ("admin", "plant_head")
    pt = _prod_today()
    if d > date.today():
        raise HTTPException(409, "That production date has not happened yet")
    if not admin and d < pt - timedelta(days=1):
        # 2026-11-28 (operator): a REJECTED sheet goes back to the leader for correction — its
        # typed entries open again (any day) until it is sent for approval again
        try:
            from routers import peff_approval
            with get_conn() as conn:
                back = peff_approval.is_rejected(dict_cursor(conn), body.line_id, d, body.shift)
                conn.rollback()
        except Exception:
            back = False
        if not back:
            raise HTTPException(423, "Only today's and yesterday's Hourly Sheet can be changed (admin: any day)")
    # 2026-11-23 — an approved sheet is final for everyone but admin
    if not admin:
        try:
            from routers import peff_approval
            with get_conn() as conn:
                by = peff_approval.is_approved(dict_cursor(conn), body.line_id, d, body.shift)
                conn.rollback()
        except Exception:
            by = None
        # 2026-12-05 (operator): the sheet can be signed 30 min before the shift end — the leader may
        # still type until the shift has ended; after that a signed / approved sheet is final
        if by:
            try:
                with get_conn() as conn:
                    end = peff_approval.shift_end(dict_cursor(conn), body.line_id, d, body.shift)
                    conn.rollback()
            except Exception:
                end = None
            if end is None or datetime.now() >= end:
                raise HTTPException(423, f"Approved by {by}: this Hourly Sheet can no longer be changed (admin only)")
    vals = {}
    for k, v in (body.values or {}).items():
        if not _KEY.match(k):
            raise HTTPException(400, f"bad field key {k}")
        vals[k] = str(v)[:MAX_LEN]
    if len(vals) > MAX_FIELDS:
        raise HTTPException(400, "too many fields")
    who = str((user or {}).get("username") or (user or {}).get("id") or "user")[:100]
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT data FROM mes_peff_manual WHERE line_id = %s AND prod_date = %s AND shift = %s
                        FOR UPDATE""", (body.line_id, d, body.shift))
        old = ((cur.fetchone() or {}).get("data")) or {}
        changes = {k: [old.get(k), vals.get(k)] for k in set(old) | set(vals) if old.get(k) != vals.get(k)}
        if not changes:
            return {"ok": True, "changed": 0}
        cur.execute("""INSERT INTO mes_peff_manual (line_id, prod_date, shift, data, updated_by, updated_at)
                       VALUES (%s, %s, %s, %s::jsonb, %s, now())
                       ON CONFLICT (line_id, prod_date, shift)
                       DO UPDATE SET data = EXCLUDED.data, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                    (body.line_id, d, body.shift, json.dumps(vals), who))
        cur.execute("""INSERT INTO mes_peff_manual_log (line_id, prod_date, shift, changes, changed_by)
                       VALUES (%s, %s, %s, %s::jsonb, %s)""",
                    (body.line_id, d, body.shift, json.dumps(changes), who))
        conn.commit()
    _refresh_later(body.line_id, d, body.shift)
    return {"ok": True, "changed": len(changes)}


@router.delete("/copies")
def delete_copies(line_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
                  admin=Depends(require_admin)):
    """2026-12-14 (operator: Delete all): every saved Hourly Sheet of the line in the month.  The typed entries
    stay; each copy is kept in mes_deleted_items and the shift-end saver does not save it again."""
    from routers import delete_guard as dg
    d0 = date(int(month[:4]), int(month[5:7]), 1)
    d1 = (d0 + timedelta(days=32)).replace(day=1)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT prod_date, shift, data, final, saved_at FROM mes_peff_history
                        WHERE line_id = %s AND prod_date >= %s AND prod_date < %s ORDER BY prod_date, shift FOR UPDATE""",
                    (line_id, d0, d1))
        rows = cur.fetchall()
        if not rows:
            raise HTTPException(404, "No saved Hourly Sheet of this line in this month")
        from routers.peff_approval import close_for_deleted_copy
        closed = 0
        for r in rows:
            dg.trash(cur, "peff-copy", {"line_id": line_id, "date": r["prod_date"].isoformat(), "shift": r["shift"]},
                     {"data": r["data"], "final": bool(r["final"]), "saved_at": r["saved_at"].isoformat()},
                     admin.get("username"))
            cur.execute("DELETE FROM mes_peff_history WHERE line_id = %s AND prod_date = %s AND shift = %s",
                        (line_id, r["prod_date"], r["shift"]))
            # 2026-12-14 (operator): out of Awaiting Approval / Pending Tasks too
            closed += close_for_deleted_copy(cur, line_id, r["prod_date"], r["shift"], admin.get("username")) is not None
        conn.commit()
    print(f"[PEFF-HIST] {admin.get('username')} deleted all {len(rows)} saved Hourly Sheets of line {line_id} {month}"
          f" ({closed} approval(s) closed)", flush=True)
    return {"ok": True, "deleted": len(rows), "approvals_closed": closed}


@router.delete("/copy")
def delete_copy(line_id: int = Query(...), date_: str = Query(..., alias="date"),
                shift: str = Query(..., pattern=r"^[AB]$"), admin=Depends(require_admin)):
    """One saved shift copy (Historical Data, admin, delete password).  The typed
    entries stay; the shift-end saver does not save this copy again."""
    from routers import delete_guard as dg
    d = _parse(date_)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""SELECT data, final, saved_at FROM mes_peff_history
                        WHERE line_id = %s AND prod_date = %s AND shift = %s FOR UPDATE""", (line_id, d, shift))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "No saved Hourly Sheet for this line, date and shift")
        bid = dg.trash(cur, "peff-copy", {"line_id": line_id, "date": d.isoformat(), "shift": shift},
                       {"data": r["data"], "final": bool(r["final"]), "saved_at": r["saved_at"].isoformat()},
                       admin.get("username"))
        cur.execute("DELETE FROM mes_peff_history WHERE line_id = %s AND prod_date = %s AND shift = %s",
                    (line_id, d, shift))
        from routers.peff_approval import close_for_deleted_copy      # 2026-12-14: out of the approval too
        was = close_for_deleted_copy(cur, line_id, d, shift, admin.get("username"))
        conn.commit()
    print(f"[PEFF-HIST] {admin.get('username')} deleted the saved Hourly Sheet of line {line_id} {d} {shift} (backup {bid})"
          + (f"; approval closed (was {was})" if was else ""), flush=True)
    return {"ok": True, "backup_id": bid, "approval_closed": was}

"""
routers/shift_runs.py — the time a line really ran in a shift.  2026-12-01.

Operator: "kabhi kabhi koi line poori shift nahi chalti, kuchh hours hi chalti hai, fir band kar
dete hai, aur kabhi band karne ke baad dobara bhi chal jati hai — us line ki calculation (jahan
time based calculation hai, e.g. Track Record) accordingly karni hai."  Rule agreed the same day:

  1. A shift counts from its scheduled start (a late start stays a loss, as before).
  2. STOP: the leader closes the shift on Shift Compile while it is still running — inside its
     scheduled window and at least EARLY_CLOSE_MIN before its end.  From that minute the line is
     stopped: no plan, no loss, no man-hours.
  3. RESTART: RESTART_PARTS or more parts after the stop, before the scheduled end.  The run time
     resumes from the first of those parts; MES reopens the shift on Shift Compile by itself and
     tells the line team; the leader closes again when the line stops (or at the end).
  4. A stop that is never followed by a restart lasts to the scheduled end.
  5. Run time = the scheduled window − stopped periods (− breaks, where the caller counts them).
     OT is unchanged (counted from the parts actually made after the shift end).
  6. Only shifts from RUN_RULE_FROM on; earlier shifts keep their numbers (no stop rows).

Table mes_shift_stops (created by the deploy): one row per stop; restart_at NULL = still stopped;
void_at set = the close was undone by admin (Shift Compile → Reopen), the stop never counts.

Every consumer asks stops(...) and changes NOTHING when the list is empty — a shift without an
early close is calculated exactly as before.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Optional

from database import get_conn, dict_cursor

RUN_RULE_FROM = date(2026, 12, 2)
EARLY_CLOSE_MIN = 15
RESTART_PARTS = 5
PROD_SHIFTS = ("A", "B", "C")
_TABLE_RE = re.compile(r"^[a-z0-9_]+$")
_table_ok = False


def _naive(ts):
    """TIMESTAMPTZ from the DB (session time zone = plant time) -> naive local."""
    return ts.replace(tzinfo=None) if ts is not None and getattr(ts, "tzinfo", None) else ts


def _t(v):
    if isinstance(v, str):
        return datetime.strptime(v[:8], "%H:%M:%S").time()
    return v.replace(tzinfo=None) if isinstance(v, time) else v


def table_ok(cur) -> bool:
    """mes_shift_stops exists (read paths never run DDL; checked until it does)."""
    global _table_ok
    if _table_ok:
        return True
    cur.execute("SELECT to_regclass('mes_shift_stops') IS NOT NULL AS ok")
    r = cur.fetchone()
    _table_ok = bool(r["ok"] if isinstance(r, dict) else r[0])
    return _table_ok


def window(d: date, start, end, crosses=False):
    """(start, end) datetimes of a shift on production date d."""
    s0 = datetime.combine(d, _t(start))
    s1 = datetime.combine(d, _t(end))
    if crosses or s1 <= s0:
        s1 += timedelta(days=1)
    return s0, s1


def shift_window(cur, line_id: int, d: date, shift: str):
    cur.execute("""SELECT start_time, end_time, COALESCE(crosses_midnight, FALSE) AS xm
                     FROM mes_shift_configs WHERE line_id = %s AND shift_name = %s""", (line_id, shift))
    r = cur.fetchone()
    if not r or not r["start_time"] or not r["end_time"]:
        return None
    return window(d, r["start_time"], r["end_time"], r["xm"])


def stops(cur, line_id: int, d, shift: str) -> list:
    """[(stop_at, restart_at | None)] of one shift, oldest first ([] = ran the whole shift)."""
    try:
        d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
    except ValueError:
        return []
    if d < RUN_RULE_FROM or str(shift or "").upper() not in PROD_SHIFTS or not table_ok(cur):
        return []
    cur.execute("""SELECT stop_at, restart_at FROM mes_shift_stops
                    WHERE line_id = %s AND record_date = %s AND shift_name = %s AND void_at IS NULL
                    ORDER BY stop_at""", (line_id, d, str(shift).upper()))
    return [(_naive(r["stop_at"]), _naive(r["restart_at"])) for r in cur.fetchall()]


def stops_many(cur, line_id: int, d0: date, d1: date) -> dict:
    """{(date, shift): [(stop_at, restart_at | None)]} for a date range."""
    if d1 < RUN_RULE_FROM or not table_ok(cur):
        return {}
    cur.execute("""SELECT record_date, shift_name, stop_at, restart_at FROM mes_shift_stops
                    WHERE line_id = %s AND record_date BETWEEN %s AND %s AND void_at IS NULL
                      AND record_date >= %s
                    ORDER BY stop_at""", (line_id, d0, d1, RUN_RULE_FROM))
    out: dict = {}
    for r in cur.fetchall():
        out.setdefault((r["record_date"], r["shift_name"]), []).append((_naive(r["stop_at"]), _naive(r["restart_at"])))
    return out


def stopped_ivs(s0: datetime, s1: datetime, st: list) -> list:
    """The stopped intervals inside [s0, s1] (a stop with no restart lasts to s1), merged."""
    out = []
    for a, b in st or []:
        a, b = max(a, s0), min(b or s1, s1)
        if b > a:
            out.append((a, b))
    out.sort()
    merged = []
    for a, b in out:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def run_ivs(s0: datetime, s1: datetime, st: list) -> list:
    """The run intervals: [s0, s1] without the stopped ones."""
    out, cur_a = [], s0
    for a, b in stopped_ivs(s0, s1, st):
        if a > cur_a:
            out.append((cur_a, a))
        cur_a = max(cur_a, b)
    if s1 > cur_a:
        out.append((cur_a, s1))
    return out


def overlap_s(a: datetime, b: datetime, ivs) -> float:
    """Seconds of [a, b] inside the intervals (naive or aware, matched to a)."""
    tot = 0.0
    for x, y in ivs or []:
        if a.tzinfo is not None and x.tzinfo is None:
            x, y = x.replace(tzinfo=a.tzinfo), y.replace(tzinfo=a.tzinfo)
        lo, hi = max(a, x), min(b, y)
        if hi > lo:
            tot += (hi - lo).total_seconds()
    return tot


def cut(segs, minus) -> list:
    """(a, b, tag) segments with the `minus` intervals taken out."""
    if not minus:
        return list(segs)
    out = []
    for seg in segs:
        a, b, rest = seg[0], seg[1], seg[2:]
        pieces = [(a, b)]
        for x, y in minus:
            if a.tzinfo is not None and x.tzinfo is None:
                x, y = x.replace(tzinfo=a.tzinfo), y.replace(tzinfo=a.tzinfo)
            nxt = []
            for p, q in pieces:
                if y <= p or x >= q:
                    nxt.append((p, q))
                    continue
                if x > p:
                    nxt.append((p, x))
                if y < q:
                    nxt.append((y, q))
            pieces = nxt
        out.extend((p, q, *rest) for p, q in pieces if q > p)
    return out


def break_ivs(cur, line_id: int, shift: Optional[str], around: date) -> list:
    """Scheduled break intervals near `around` (the line's, else its zone's first line's),
    as track_record does; shift=None = every break."""
    cur.execute("SELECT * FROM mes_break_configs WHERE line_id = %s", (line_id,))
    rows = cur.fetchall()
    if not rows:
        cur.execute("""SELECT b.* FROM mes_break_configs b JOIN mes_lines l ON l.id = b.line_id
                        WHERE l.zone_id = (SELECT zone_id FROM mes_lines WHERE id = %s)
                          AND b.line_id = (SELECT b2.line_id FROM mes_break_configs b2
                                             JOIN mes_lines l2 ON l2.id = b2.line_id
                                            WHERE l2.zone_id = (SELECT zone_id FROM mes_lines WHERE id = %s)
                                            ORDER BY b2.line_id LIMIT 1)""", (line_id, line_id))
        rows = cur.fetchall()
    out = []
    for b in rows:
        app = re.sub(r"\s", "", b.get("applies_to_shifts") or "")
        if shift and app and shift not in app.split(","):
            continue
        if not b.get("start_time") or not b.get("end_time"):
            continue
        for k in (-1, 0, 1):
            x, y = window(around + timedelta(days=k), b["start_time"], b["end_time"], b.get("crosses_midnight"))
            out.append((x, y))
    return stopped_ivs(datetime.min, datetime.max, out)


def summary(cur, line_id: int, d, shift: str) -> Optional[dict]:
    """What the pages show: the stops and the run time (None = no stop)."""
    st = stops(cur, line_id, d, shift)
    if not st:
        return None
    d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
    w = shift_window(cur, line_id, d, shift)
    if not w:
        return None
    return summary_of(w[0], w[1], st, break_ivs(cur, line_id, shift, d))


def summary_of(s0, s1, st, brk) -> dict:
    stopped = stopped_ivs(s0, s1, st)
    run = run_ivs(s0, s1, st)
    run_min = sum((b - a).total_seconds() - overlap_s(a, b, brk) for a, b in run) / 60.0
    stop_min = sum((b - a).total_seconds() - overlap_s(a, b, brk) for a, b in stopped) / 60.0
    return {"stops": [{"from": a.strftime("%H:%M"), "to": (b.strftime("%H:%M") if b else None),
                       "from_at": a.isoformat(timespec="minutes"),
                       "to_at": b.isoformat(timespec="minutes") if b else None} for a, b in st],
            "stopped": [[int((a - s0).total_seconds() // 60), int((b - s0).total_seconds() // 60)] for a, b in stopped],
            "run_minutes": round(run_min), "stopped_minutes": round(stop_min),
            "shift_start": s0.isoformat(timespec="minutes"), "shift_end": s1.isoformat(timespec="minutes")}


class Ctx:
    """One stopped shift: its window, stopped intervals and breaks (for per-slot fractions)."""

    def __init__(self, s0, s1, st, brk):
        self.s0, self.s1, self.st, self.brk = s0, s1, st, brk
        self.stopped = stopped_ivs(s0, s1, st)

    def stopped_working_s(self, a: datetime, b: datetime) -> float:
        """Stopped seconds inside [a, b], breaks not counted."""
        tot = 0.0
        for x, y in self.stopped:
            lo, hi = max(a, x), min(b, y)
            if hi > lo:
                tot += (hi - lo).total_seconds() - overlap_s(lo, hi, self.brk)
        return max(0.0, tot)

    def frac(self, a: datetime, b: datetime, upto: Optional[datetime] = None) -> float:
        """Share of the working time of [a, b] (up to `upto`) the line was NOT stopped."""
        if a.tzinfo is not None:
            a, b = a.replace(tzinfo=None), b.replace(tzinfo=None)
        b2 = min(b, upto) if upto else b
        if b2 <= a:
            return 1.0
        work = (b2 - a).total_seconds() - overlap_s(a, b2, self.brk)
        if work <= 0:
            return 1.0
        return max(0.0, min(1.0, (work - self.stopped_working_s(a, b2)) / work))

    def summary(self) -> dict:
        return summary_of(self.s0, self.s1, self.st, self.brk)

    def label_window(self, label: str):
        """'HH:MM-HH:MM' (or 'OT HH:MM-HH:MM') of this shift -> (start, end) datetimes."""
        core = label[3:] if str(label).upper().startswith("OT ") else str(label)
        try:
            x, y = core.split("-")
            st = datetime.combine(self.s0.date(), time(int(x[:2]), int(x[3:5])))
            en = datetime.combine(self.s0.date(), time(int(y[:2]), int(y[3:5])))
        except (ValueError, IndexError):
            return None, None
        if st < self.s0 - timedelta(minutes=1):      # a slot after midnight of a night shift
            st += timedelta(days=1)
            en += timedelta(days=1)
        if en <= st:
            en += timedelta(days=1)
        return st, en


def context(cur, line_id: int, d, shift: str) -> Optional[Ctx]:
    """Ctx of a shift with a stop, else None (nothing to change)."""
    st = stops(cur, line_id, d, shift)
    if not st:
        return None
    d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
    w = shift_window(cur, line_id, d, str(shift).upper())
    if not w:
        return None
    return Ctx(w[0], w[1], st, break_ivs(cur, line_id, str(shift).upper(), d))


def context_safe(cur, line_id: int, d, shift: str) -> Optional[Ctx]:
    """context() that never breaks the caller's transaction: a savepoint when one is open,
    None on any error (= calculate as before)."""
    sp = False
    try:
        cur.execute("SAVEPOINT _sr_ctx")
        sp = True
    except Exception:
        sp = False
    try:
        ctx = context(cur, line_id, d, shift)
        if sp:
            cur.execute("RELEASE SAVEPOINT _sr_ctx")
        return ctx
    except Exception as exc:
        if sp:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT _sr_ctx")
            except Exception:
                pass
        print(f"[SHIFT-RUN] run windows skipped (line {line_id} {d} {shift}): {str(exc)[:120]}", flush=True)
        return None


_SIG = {"at": 0.0, "idx": {}}
SIG_TTL_S = 30


def stops_sig_cached(line_id: int, d, shift: str) -> tuple:
    """stops_sig from an index of every stop, read at most once per SIG_TTL_S (own connection);
    for cache keys of callers without a cursor.  Never raises."""
    import time as _time
    now = _time.monotonic()
    if now - _SIG["at"] > SIG_TTL_S:
        idx = {}
        try:
            with get_conn() as conn:
                cur = dict_cursor(conn)
                if table_ok(cur):
                    cur.execute("""SELECT line_id, record_date, shift_name, stop_at, restart_at FROM mes_shift_stops
                                    WHERE void_at IS NULL AND record_date >= %s ORDER BY stop_at""", (RUN_RULE_FROM,))
                    for r in cur.fetchall():
                        idx.setdefault((r["line_id"], str(r["record_date"]), r["shift_name"]), []).append(
                            (str(_naive(r["stop_at"])), str(_naive(r["restart_at"]))))
                conn.rollback()
            _SIG.update(at=now, idx=idx)
        except Exception:
            _SIG["at"] = now                      # try again later; keep the last index
    return tuple(_SIG["idx"].get((int(line_id), str(d)[:10], str(shift or "").upper()), ()))


def stops_sig(cur, line_id: int, d, shift: str) -> tuple:
    """The shift's stops as a cache-key part (() = none); never raises, never breaks the caller."""
    sp = False
    try:
        cur.execute("SAVEPOINT _sr_sig")
        sp = True
    except Exception:
        sp = False
    try:
        out = tuple((str(a), str(b)) for a, b in stops(cur, line_id, d, shift))
        if sp:
            cur.execute("RELEASE SAVEPOINT _sr_sig")
        return out
    except Exception:
        if sp:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT _sr_sig")
            except Exception:
                pass
        return ()


# ── writes ──────────────────────────────────────────────────────────────────
def record_stop(cur, line_id: int, rec_date: date, shift: str, closed_at, who: str) -> bool:
    """Called by Shift Compile's close (same transaction).  True when the close is a STOP: inside
    the scheduled window, EARLY_CLOSE_MIN or more before its end, from RUN_RULE_FROM on."""
    sh = str(shift or "").upper()
    if sh not in PROD_SHIFTS or rec_date < RUN_RULE_FROM or not table_ok(cur):
        return False
    w = shift_window(cur, line_id, rec_date, sh)
    if not w:
        return False
    s0, s1 = w
    at = _naive(closed_at) or datetime.now()
    if not (s0 <= at <= s1 - timedelta(minutes=EARLY_CLOSE_MIN)):
        return False
    cur.execute("""SELECT 1 FROM mes_shift_stops WHERE line_id = %s AND record_date = %s AND shift_name = %s
                      AND void_at IS NULL AND restart_at IS NULL""", (line_id, rec_date, sh))
    if cur.fetchone():
        return False
    cur.execute("""INSERT INTO mes_shift_stops (line_id, record_date, shift_name, stop_at, stopped_by)
                   VALUES (%s, %s, %s, %s, %s)""", (line_id, rec_date, sh, at, who))
    print(f"[SHIFT-RUN] line {line_id} {rec_date} {sh}: stopped at {at:%H:%M} (closed by {who})", flush=True)
    return True


def void_open(cur, line_id: int, rec_date: date, shift: str, who: str) -> int:
    """Admin reopened the shift (undo of the close): its open stop never counts."""
    if not table_ok(cur):
        return 0
    cur.execute("""UPDATE mes_shift_stops SET void_at = now(), void_by = %s
                    WHERE line_id = %s AND record_date = %s AND shift_name = %s
                      AND void_at IS NULL AND restart_at IS NULL""",
                (who, line_id, rec_date, str(shift or "").upper()))
    return cur.rowcount


def restart_tick(now: Optional[datetime] = None) -> int:
    """Background (with the shift-tail worker): an open stop whose line made RESTART_PARTS parts
    after it, before the scheduled end, ends at the first of them; the Shift Compile close is
    undone and the line team is told.  Returns the number of restarts."""
    now = now or datetime.now()
    n = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not table_ok(cur):
            return 0
        cur.execute("""SELECT s.id, s.line_id, s.record_date, s.shift_name, s.stop_at, l.line_name, l.db_table_name
                         FROM mes_shift_stops s JOIN mes_lines l ON l.id = s.line_id
                        WHERE s.restart_at IS NULL AND s.void_at IS NULL
                          AND s.record_date >= %s AND s.record_date >= %s::date - 2""", (RUN_RULE_FROM, now.date()))
        rows = cur.fetchall()
        conn.commit()
        for r in rows:
            tbl = (r["db_table_name"] or "").strip()
            if not _TABLE_RE.match(tbl):
                continue
            try:
                w = shift_window(cur, r["line_id"], r["record_date"], r["shift_name"])
                if not w:
                    conn.commit()
                    continue
                s0, s1 = w
                stop_at = _naive(r["stop_at"])
                ct = f"{tbl}_ct_log"
                cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (ct,))
                if not cur.fetchone()["ok"]:
                    conn.commit()
                    continue
                cur.execute(f"""SELECT ts FROM {ct}
                                 WHERE record_date = %s AND shift_name = %s AND ts > %s AND ts < %s
                                 ORDER BY ts LIMIT %s""",
                            (r["record_date"], r["shift_name"], stop_at, s1, RESTART_PARTS))
                tss = [_naive(x["ts"]) for x in cur.fetchall()]
                if len(tss) < RESTART_PARTS:
                    conn.commit()
                    continue
                first = tss[0]
                cur.execute("""UPDATE mes_shift_stops SET restart_at = %s, restart_note = %s
                                WHERE id = %s AND restart_at IS NULL""",
                            (first, f"{RESTART_PARTS} parts from {first:%H:%M}", r["id"]))
                if cur.rowcount != 1:
                    conn.commit()
                    continue
                # the shift runs again: its Shift Compile close is undone (it was the stop)
                cur.execute("""DELETE FROM mes_shift_compile
                                WHERE line_id = %s AND record_date = %s AND shift_name = %s AND closed_at <= %s""",
                            (r["line_id"], r["record_date"], r["shift_name"], first))
                reopened = cur.rowcount
                conn.commit()
                n += 1
                print(f"[SHIFT-RUN] {r['line_name']} {r['record_date']} {r['shift_name']}: running again from "
                      f"{first:%H:%M} (stopped {stop_at:%H:%M}); Shift Compile close undone: {reopened}", flush=True)
                try:
                    from routers.push import send_to_line
                    send_to_line(r["line_id"], f"{r['line_name']} running again",
                                 f"Shift {r['shift_name']} was closed at {stop_at:%H:%M}; parts again from {first:%H:%M}. "
                                 "Close it on Shift Compile when the line stops.",
                                 url="/shift-compile", tag=f"shift-run:{r['line_id']}:{r['record_date']}:{r['shift_name']}")
                except Exception as exc:
                    print(f"[SHIFT-RUN] notify failed: {str(exc)[:120]}", flush=True)
            except Exception as exc:
                conn.rollback()
                print(f"[SHIFT-RUN] stop {r['id']} skipped: {str(exc)[:160]}", flush=True)
    return n


DDL = """
CREATE TABLE IF NOT EXISTS mes_shift_stops (
    id           BIGSERIAL PRIMARY KEY,
    line_id      INTEGER NOT NULL,
    record_date  DATE NOT NULL,
    shift_name   TEXT NOT NULL,
    stop_at      TIMESTAMPTZ NOT NULL,
    stopped_by   TEXT,
    restart_at   TIMESTAMPTZ,
    restart_note TEXT,
    void_at      TIMESTAMPTZ,
    void_by      TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_mes_shift_stops_shift ON mes_shift_stops (line_id, record_date, shift_name);
"""

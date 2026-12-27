"""Final vs station count check (22-12-2026).

Operator, after YHB_RC booked 143 parts that were never made on 18-12 A and 21-12 A ("future me aise galti na ho"):
the Final PLC counter read a wrong value (143), the collector took it as a mid-shift counter reset and added 143
catch-up parts at the ideal CT.  The stations before the Final (YHB_RC_01..05, PWM_25) counted the real ~1,800.

Rule: a shift's Final OK count (its part log, <db_table>_ct_log) is compared with the HIGHEST OK count of the
line's stations (mes_submachine_ct_log).  Final more than GAP_MIN parts AND more than GAP_PCT % above that
station = flagged: false parts on the Final, or a station that stopped counting.  Normal gaps (8 days,
24 lines): -2,500 .. +75 (WIP buffers on Loop Pipe / Y17); the false bursts were +143.

  * Hourly Sheet: /api/peff/data returns "count_check"; the sheet shows a red warning in its toolbar
    (never in the PDF).
  * Shift end: the BG leader's 60 s cb-4m loop calls sweep().  A shift is checked once, after its OT window
    (A at 18:40, B at 06:40 next morning), up to 12 h later: one row per line in mes_count_check, and one
    app notification to admin / plant_head for a flagged line.
Read-only on the production tables; nothing is ever changed or removed automatically.
"""
from __future__ import annotations

import threading
from datetime import date as _date, datetime, time as _time, timedelta

from database import get_conn, dict_cursor

GAP_MIN = 50          # parts
GAP_PCT = 3.0         # % of the Final count
MIN_FINAL = 50        # a shift with fewer Final parts is not judged
DUE = {"A": (0, _time(18, 40)), "B": (1, _time(6, 40))}    # (days after the production date, time)
WINDOW_H = 12

_done: set = set()
_lock = threading.Lock()
_ensured = False


def _ensure(cur) -> None:
    global _ensured
    if _ensured:
        return
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_count_check (
            id           bigserial PRIMARY KEY,
            line_id      integer NOT NULL,
            record_date  date    NOT NULL,
            shift_name   text    NOT NULL,
            final_ok     integer,
            station      text,
            station_ok   integer,
            gap          integer,
            flagged      boolean NOT NULL DEFAULT false,
            notified     integer NOT NULL DEFAULT 0,
            checked_at   timestamptz NOT NULL DEFAULT now(),
            UNIQUE (line_id, record_date, shift_name))""")
    _ensured = True


def compute(cur, line_id: int, tbl: str, d, shift: str):
    """{final, station, station_ok, gap, flagged} for one line / production date / shift; None when the
    line has no station counts that shift.  `cur` must be a dict cursor."""
    tbl = (tbl or "").strip()
    if not tbl or not tbl.replace("_", "").isalnum():
        return None
    cur.execute("""SELECT sub_plc_id, MAX(machine_no) AS mno,
                          COUNT(*) FILTER (WHERE NOT COALESCE(is_ng, false)) AS ok
                     FROM mes_submachine_ct_log
                    WHERE line_id = %s AND record_date = %s AND shift_name = %s
                    GROUP BY sub_plc_id""", (line_id, d, shift))
    st = [r for r in cur.fetchall() if int(r["ok"] or 0) > 0]
    if not st:
        return None
    cur.execute(f"""SELECT COUNT(*) FILTER (WHERE NOT COALESCE(is_ng, false)) AS ok
                      FROM {tbl}_ct_log WHERE record_date = %s AND shift_name = %s""", (d, shift))
    final = int((cur.fetchone() or {}).get("ok") or 0)
    top = max(st, key=lambda r: int(r["ok"]))
    gap = final - int(top["ok"])
    flagged = final >= MIN_FINAL and gap >= GAP_MIN and gap * 100.0 >= GAP_PCT * final
    return {"final": final, "station": top["mno"] or "", "station_ok": int(top["ok"]),
            "gap": gap, "flagged": bool(flagged)}


def _due_shifts(now: datetime):
    out = []
    for back in (0, 1, 2):
        d = (now - timedelta(days=back)).date()
        for sh, (plus, t) in DUE.items():
            due = datetime.combine(d + timedelta(days=plus), t)
            if due <= now <= due + timedelta(hours=WINDOW_H):
                out.append((d, sh))
    return out


def _recipients(cur):
    cur.execute("SELECT id FROM mes_admin WHERE role IN ('admin', 'plant_head')")
    return [r["id"] for r in cur.fetchall()]


def _fmt(n) -> str:
    return f"{int(n):,}"


def sweep(now: datetime | None = None) -> int:
    """Check every line for the shifts now due; returns how many lines were flagged."""
    now = now or datetime.now()
    todo = [k for k in _due_shifts(now) if k not in _done]
    if not todo or not _lock.acquire(blocking=False):
        return 0
    flagged = []
    try:
        for d, sh in todo:
            with get_conn() as conn:
                cur = dict_cursor(conn)
                _ensure(cur)
                cur.execute("SELECT line_id FROM mes_count_check WHERE record_date = %s AND shift_name = %s", (d, sh))
                seen = {r["line_id"] for r in cur.fetchall()}
                cur.execute("SELECT id, line_name, db_table_name FROM mes_lines WHERE is_active IS NOT FALSE ORDER BY id")
                for ln in cur.fetchall():
                    if ln["id"] in seen:
                        continue
                    try:
                        cur.execute("SAVEPOINT cc")
                        cc = compute(cur, ln["id"], ln["db_table_name"], d, sh)
                        if cc is None:
                            cur.execute("RELEASE SAVEPOINT cc")
                            continue
                        cur.execute("""INSERT INTO mes_count_check (line_id, record_date, shift_name, final_ok, station,
                                                                    station_ok, gap, flagged)
                                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                                       ON CONFLICT (line_id, record_date, shift_name) DO NOTHING RETURNING id""",
                                    (ln["id"], d, sh, cc["final"], cc["station"], cc["station_ok"], cc["gap"], cc["flagged"]))
                        row = cur.fetchone()
                        cur.execute("RELEASE SAVEPOINT cc")
                        if row and cc["flagged"]:
                            flagged.append((row["id"], ln, d, sh, cc))
                    except Exception as e:
                        cur.execute("ROLLBACK TO SAVEPOINT cc")
                        print(f"[COUNT-CHECK] line {ln['id']} {d} {sh}: {str(e)[:120]}", flush=True)
                ids = _recipients(cur) if flagged else []
            _done.add((d, sh))
        if flagged:
            from routers.push import send_to_user
            for rid, ln, d, sh, cc in flagged:
                body = (f"{d:%d-%m-%Y} {sh}: Final {_fmt(cc['final'])} = {_fmt(cc['gap'])} more than station "
                        f"{cc['station']} ({_fmt(cc['station_ok'])}). Possible false parts - check the count.")
                n = 0
                for uid in ids:
                    try:
                        send_to_user(uid, f"Count check · {ln['line_name']}", body,
                                     url=f"/peff-sheet?line_id={ln['id']}&date={d:%Y-%m-%d}&shift={sh}", tag=f"cc-{rid}")
                        n += 1
                    except Exception:
                        pass
                with get_conn() as conn:
                    conn.cursor().execute("UPDATE mes_count_check SET notified = %s WHERE id = %s", (n, rid))
                print(f"[COUNT-CHECK] {ln['line_name']} {d} {sh}: Final {cc['final']} vs {cc['station']} "
                      f"{cc['station_ok']} (+{cc['gap']}) -> {n} notified", flush=True)
    finally:
        _lock.release()
    return len(flagged)

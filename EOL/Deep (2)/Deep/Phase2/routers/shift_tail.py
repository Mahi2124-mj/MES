"""
routers/shift_tail.py

Parts made just after a shift ends count in that shift (2026-11-30).

Operator: "agar shift end time ke baad 10 parts tak bante hai toh unko OT me show
mat kar, unko shift me hi consider kar le.  OT me parts tabhi count karne hai jab
user OT assign kare warna nahi karna hai."  Decided 30-Nov:
  * no OT assigned  -> every part made up to TAIL_WINDOW_MIN after the shift end
                       counts in the shift's last hour (2-Dec: 5 min, no part
                       limit; was the first 10 parts within 15 min);
  * OT assigned     -> unchanged: every part after the end is OT.

The collector files parts made after the shift end under shift 'GAP' in the
ct_log and leaves them out of the shift row.  This worker (background leader
only, every TICK_S) takes, for each production shift that ended within the last
LOOKBACK_H hours without OT, the 'GAP' cycles logged within TAIL_WINDOW_MIN of
the end, and adds them to that shift's row: ok_count / ng_count and the last
hour's _ok / _ng / _actual / _variance.

2026-12-02 (operator, after comparing the Seat Slider sheet with the line count):
"A shift me 17:20 tak jo bhi production hogi usko shift me count kar le, aise hi
B shift me 3:20 tak".  Window 15 -> 5 min and no 10-part limit: EVERY part made
up to 5 min after the end counts in the shift.  The fold had added nothing since
30-Nov: the collector keeps GAP cycles in its ct_log buffer and writes them only
when the next shift starts (_write_dashboard returns early in a GAP before
_flush_ct_log), so the rows arrived after the 25-min FINAL_AFTER_MIN.  The set
now stays open FINAL_AFTER_MIN = 6 h (A 17:15 -> rows at 18:30; B 03:15 -> rows
at 08:30).

The ct_log rows themselves are not changed (their cycle_seq belongs to the GAP
numbering, and comments / clips key on it).  mes_shift_tail_fold records exactly
which cycles were added, so the Hourly Sheet counts the same set and the change
can be undone.

OT detection: a shift kept open by OT is written by its collector past its end
time, so its row's `timestamp` is later than the end (29-Nov 17:15-17:20 OT
rows end 17:19:59-17:20:00; normal rows 17:14:58-17:15:02).  Such a shift, and
any shift whose row is still open, is left alone.  `timestamp` is never written
here, so the signal stays intact.
"""
import re
import threading
import time as _time
from datetime import datetime, timedelta

from database import get_conn, dict_cursor

TAIL_MAX_PARTS  = 200     # safety cap only (5 min at the fastest CT is < 120 parts)
TAIL_WINDOW_MIN = 5       # every part made within this many minutes of the end (17:15-17:20, 03:15-03:20)
FINAL_AFTER_MIN = 360     # the set is fixed this long after the end (GAP rows reach ct_log at the next shift start)
OT_SLACK_S      = 30      # row written this long past the end -> OT ran
LOOKBACK_H      = 8       # catch-up after an API restart; older shifts untouched
TICK_S          = 30

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PREFIX_RE = re.compile(r"^hour_\d{4}_\d{4}$")


def ensure_table(cur) -> None:
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_shift_tail_fold (
            id           SERIAL PRIMARY KEY,
            line_id      INTEGER     NOT NULL,
            record_date  DATE        NOT NULL,
            shift_name   VARCHAR(10) NOT NULL,
            shift_end    TIMESTAMP   NOT NULL,
            mode         VARCHAR(10) NOT NULL,          -- 'tail' | 'ot'
            final        BOOLEAN     NOT NULL DEFAULT FALSE,
            ct_table     TEXT,
            ct_ids       INTEGER[]   NOT NULL DEFAULT '{}',
            ok           INTEGER     NOT NULL DEFAULT 0,
            ng           INTEGER     NOT NULL DEFAULT 0,
            row_id       INTEGER,
            slot_prefix  TEXT,
            first_ts     TIMESTAMP,
            last_ts      TIMESTAMP,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (line_id, record_date, shift_name)
        )
    """)


def tail_ct_ids(cur, line_id, record_date, shift_name) -> list:
    """ct_log ids added to this shift as its tail (empty when none).  Never
    raises, never aborts the caller's transaction."""
    try:
        cur.execute("SAVEPOINT _tail_ids")
        cur.execute("""SELECT ct_ids FROM mes_shift_tail_fold
                        WHERE line_id = %s AND record_date = %s AND shift_name = %s
                          AND mode = 'tail'""",
                    (int(line_id), record_date, str(shift_name)))
        r = cur.fetchone()
        cur.execute("RELEASE SAVEPOINT _tail_ids")
        if not r:
            return []
        ids = r["ct_ids"] if isinstance(r, dict) else r[0]
        return [int(i) for i in (ids or [])]
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _tail_ids")
            cur.execute("RELEASE SAVEPOINT _tail_ids")
        except Exception:
            pass
        return []


def _recent_ends(cfgs, now):
    """[(shift_name, record_date, end_dt)] for production shifts that ended in
    (now - LOOKBACK_H, now].  record_date is the day the shift started."""
    out = []
    for c in cfgs:
        s, e = c["start_time"], c["end_time"]
        xm = bool(c.get("crosses_midnight")) or e <= s
        for back in (0, 1, 2):
            d = now.date() - timedelta(days=back)
            end = datetime.combine(d + timedelta(days=1) if xm else d, e)
            if now - timedelta(hours=LOOKBACK_H) < end <= now:
                out.append((c["shift_name"], d, end))
    return out


def _last_slot_prefix(cur, line_id, shift_name, row):
    cur.execute("""SELECT db_column_prefix FROM mes_hourly_slots
                    WHERE line_id = %s AND shift_name = %s
                      AND COALESCE(slot_order, 0) < 900
                      AND slot_label NOT LIKE '%% OT'
                      AND db_column_prefix IS NOT NULL
                    ORDER BY slot_order DESC LIMIT 1""", (line_id, shift_name))
    r = cur.fetchone()
    p = (r or {}).get("db_column_prefix") or ""
    if _PREFIX_RE.match(p) and f"{p}_actual" in row and f"{p}_ok" in row:
        return p
    return None


def _save_state(cur, st, **kw):
    cur.execute("""
        INSERT INTO mes_shift_tail_fold
            (line_id, record_date, shift_name, shift_end, mode, final, ct_table,
             ct_ids, ok, ng, row_id, slot_prefix, first_ts, last_ts)
        VALUES (%(line_id)s, %(record_date)s, %(shift_name)s, %(shift_end)s, %(mode)s,
                %(final)s, %(ct_table)s, %(ct_ids)s, %(ok)s, %(ng)s, %(row_id)s,
                %(slot_prefix)s, %(first_ts)s, %(last_ts)s)
        ON CONFLICT (line_id, record_date, shift_name) DO UPDATE SET
            mode = EXCLUDED.mode, final = EXCLUDED.final, ct_ids = EXCLUDED.ct_ids,
            ok = EXCLUDED.ok, ng = EXCLUDED.ng, row_id = EXCLUDED.row_id,
            slot_prefix = EXCLUDED.slot_prefix, first_ts = EXCLUDED.first_ts,
            last_ts = EXCLUDED.last_ts, updated_at = now()
    """, {**st, **kw})


def _fold_shift(cur, line_id, tbl, ct, shift_name, rec, end, now) -> int:
    cur.execute("""SELECT * FROM mes_shift_tail_fold
                    WHERE line_id = %s AND record_date = %s AND shift_name = %s""",
                (line_id, rec, shift_name))
    prev = cur.fetchone()
    if prev and prev["final"]:
        return 0
    st = {"line_id": line_id, "record_date": rec, "shift_name": shift_name,
          "shift_end": end, "mode": "tail", "final": False, "ct_table": ct,
          "ct_ids": list((prev or {}).get("ct_ids") or []),
          "ok": int((prev or {}).get("ok") or 0), "ng": int((prev or {}).get("ng") or 0),
          "row_id": (prev or {}).get("row_id"), "slot_prefix": (prev or {}).get("slot_prefix"),
          "first_ts": (prev or {}).get("first_ts"), "last_ts": (prev or {}).get("last_ts")}
    final = now >= end + timedelta(minutes=FINAL_AFTER_MIN)

    cur.execute(f"""SELECT * FROM {tbl} WHERE record_date = %s AND shift_name = %s
                     ORDER BY id DESC LIMIT 1""", (rec, shift_name))
    row = cur.fetchone()
    if not row:
        if final:
            _save_state(cur, st, final=True)
        return 0
    if not row.get("is_shift_completed"):
        return 0                       # still open (OT running / not rotated yet)
    ts = row.get("timestamp")
    if st["ok"] + st["ng"] == 0 and ts and ts > end + timedelta(seconds=OT_SLACK_S):
        _save_state(cur, st, mode="ot", final=True, row_id=row["id"])
        return 0

    cur.execute(f"""SELECT id, ts, is_ng FROM {ct}
                     WHERE record_date = ANY(%s) AND shift_name ILIKE 'GAP%%'
                       AND ts >= %s AND ts < %s
                     ORDER BY ts, id LIMIT %s""",
                ([end.date(), rec], end, end + timedelta(minutes=TAIL_WINDOW_MIN),
                 TAIL_MAX_PARTS))
    have = set(st["ct_ids"])
    new = [c for c in cur.fetchall() if int(c["id"]) not in have]
    new = new[:max(0, TAIL_MAX_PARTS - len(have))]
    if not new:
        if final or not prev:
            _save_state(cur, st, final=final, row_id=row["id"])
        return 0

    n_ng = sum(1 for c in new if c["is_ng"])
    n_ok = len(new) - n_ng
    prefix = st["slot_prefix"] or _last_slot_prefix(cur, line_id, shift_name, row)
    sets = ["ok_count = COALESCE(ok_count, 0) + %(ok)s",
            "ng_count = COALESCE(ng_count, 0) + %(ng)s"]
    if prefix:
        sets += [f"{prefix}_ok = COALESCE({prefix}_ok, 0) + %(ok)s",
                 f"{prefix}_ng = COALESCE({prefix}_ng, 0) + %(ng)s",
                 f"{prefix}_actual = COALESCE({prefix}_actual, 0) + %(n)s",
                 f"{prefix}_variance = COALESCE({prefix}_variance, 0) + %(n)s"]
    cur.execute(f"""UPDATE {tbl} SET {', '.join(sets)}, updated_at = NOW()
                     WHERE id = %(id)s AND is_shift_completed""",
                {"ok": n_ok, "ng": n_ng, "n": len(new), "id": row["id"]})
    if cur.rowcount != 1:
        return 0
    tss = [c["ts"] for c in new] + [t for t in (st["first_ts"], st["last_ts"]) if t]
    _save_state(cur, st, final=final, row_id=row["id"], slot_prefix=prefix,
                ct_ids=st["ct_ids"] + [int(c["id"]) for c in new],
                ok=st["ok"] + n_ok, ng=st["ng"] + n_ng,
                first_ts=min(tss), last_ts=max(tss))
    print(f"[SHIFT-TAIL] line {line_id} {rec} {shift_name}: +{n_ok} OK +{n_ng} NG made "
          f"after {end:%H:%M} -> {prefix or 'totals only'} "
          f"(now {st['ok'] + n_ok + st['ng'] + n_ng} in total)", flush=True)
    return len(new)


def _tick(now=None) -> int:
    now = now or datetime.now()
    added = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT id, db_table_name FROM mes_lines
                        WHERE COALESCE(is_active, TRUE)
                          AND COALESCE(db_table_name, '') <> '' ORDER BY id""")
        lines = cur.fetchall() or []
        cur.execute("""SELECT line_id, shift_name, start_time, end_time, crosses_midnight
                         FROM mes_shift_configs
                        WHERE COALESCE(is_production, TRUE)
                          AND shift_name NOT ILIKE 'GAP%%'
                          AND start_time IS NOT NULL AND end_time IS NOT NULL""")
        cfg_by_line = {}
        for c in cur.fetchall() or []:
            cfg_by_line.setdefault(c["line_id"], []).append(c)
        conn.commit()
        for ln in lines:
            lid, tbl = ln["id"], ln["db_table_name"]
            ends = _recent_ends(cfg_by_line.get(lid) or [], now)
            if not ends or not _TABLE_RE.match(tbl or ""):
                continue
            ct = f"{tbl}_ct_log"
            try:
                cur.execute("SELECT to_regclass(%s) AS d, to_regclass(%s) AS c", (tbl, ct))
                t = cur.fetchone() or {}
                if not t.get("d") or not t.get("c"):
                    conn.commit()
                    continue
                for sn, rec, end in ends:
                    added += _fold_shift(cur, lid, tbl, ct, sn, rec, end, now)
                conn.commit()
            except Exception as exc:
                conn.rollback()
                print(f"[SHIFT-TAIL] line {lid} skipped: {exc}", flush=True)
    return added


def start_shift_tail():
    """Background worker (called once, from the background leader)."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '5s'")
        ensure_table(cur)

    def _loop():
        print(f"[SHIFT-TAIL] worker started - every {TICK_S}s: every part made up to "
              f"{TAIL_WINDOW_MIN} min after a shift end (no OT) counts in "
              f"its last hour", flush=True)
        while True:
            try:
                _tick()
            except Exception as exc:
                print(f"[SHIFT-TAIL] tick error: {exc}", flush=True)
            # 2026-12-01: a line closed while running (routers/shift_runs) that makes parts
            # again is running again — its stop ends, the Shift Compile close is undone
            try:
                from routers.shift_runs import restart_tick
                restart_tick()
            except Exception as exc:
                print(f"[SHIFT-RUN] restart check error: {exc}", flush=True)
            # 2026-12-04: automatic OT — a finished shift's OT window, once its GAP parts arrived
            try:
                from routers.auto_ot import tick as _auto_ot_tick
                _auto_ot_tick()
            except Exception as exc:
                print(f"[AUTO-OT] tick error: {exc}", flush=True)
            _time.sleep(TICK_S)
    threading.Thread(target=_loop, name="shift-tail", daemon=True).start()

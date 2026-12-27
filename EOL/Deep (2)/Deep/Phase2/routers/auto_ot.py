"""
routers/auto_ot.py — automatic OT, counted after the OT window.  2026-12-04.

Operator (4-Dec): "OT ko auto consider kar — night shift me 3:20 se 6:20 tak chalta hai, plan pieces
wahi jo shift ka har ghante ka, tea break 4:00-4:10; day shift me 5:20 se 6:20 tak.  Jo time bataye
hai usme parts sabhi process par ban rahe hai toh OT chal rha hai; agar kisi ek process par 2-4 part
bane hai toh shayad trial ke parts.  1 Dec se OT chala hai toh consider kar de."
Choices: hours A 17:20-18:20 (1 column), B 03:20-04:20 (tea 04:00-04:10) / 04:20-05:20 / 05:20-06:20;
the tea hour's plan cut to 50/60; counted AFTER the window (no collector change); OT when the Final
made >= MIN_FINAL parts and at least PROC_FRAC of the line's processes made >= MIN_PROC parts each
(a line with no processes: the Final alone).

How: the collector files parts made outside a shift as 'GAP' in its ct_log (written when the next
shift starts).  Once the next production shift has started (+DUE_MIN), each finished shift's OT window
is judged once:
  none      no part in the window
  assigned  supervisors assigned OT (shift-labelled cycles in the window): the manual OT stands
  trial     too few parts / processes: not OT
  ot        the window's GAP cycles are added to the shift row (ok_count / ng_count) and recorded
            here with the OT hours (label, plan, ok, ng) the Hourly Sheet shows
The ct_log rows are not relabelled (cycle_seq / comments / clips key on them).  `applied_ok/ng` = what
was added to the row (undo = subtract).  Track Record already counts the cycles after a shift end as
its OT parts (E).

2026-12-09 (operator) — which OT hours count (hours_run; Track Record OT minutes use the same rule):
  an hour with a part counts in full: idle minutes inside it too (20-25 min with no andon call; parts
  up to 05:45 / 06:00 = OT up to 06:20);
  a whole hour with no part AND no andon call / breakdown slip in it is not OT, wherever it is:
  03:20-04:20 idle (its 50 min) then 2 hours run = 2 hours; 1 hour run then 2 idle = 1 hour.
  An hour with no part but a call open in it still counts (the line stood in OT, the loss shows).
"""
from __future__ import annotations

import re
import threading
import time as _time
from datetime import date, datetime, time, timedelta

from database import get_conn, dict_cursor

AUTO_FROM = date(2026, 12, 1)
MIN_FINAL, MIN_PROC, PROC_FRAC = 20, 5, 0.6
DUE_MIN = 10                     # minutes after the next shift start (the GAP rows arrive then)
LOOKBACK_D = 3                   # the worker re-checks this many days back
TICK_S = 120
# OT hours: (label, start, end, working minutes); B hours are on the day after the shift date
HOURS = {"A": [("17:20-18:20 OT", time(17, 20), time(18, 20), 60)],
         "B": [("03:20-04:20 OT", time(3, 20), time(4, 20), 50),       # tea 04:00-04:10
               ("04:20-05:20 OT", time(4, 20), time(5, 20), 60),
               ("05:20-06:20 OT", time(5, 20), time(6, 20), 60)]}
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_last_tick = [0.0]


def ensure(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_auto_ot (
                       id SERIAL PRIMARY KEY, line_id INTEGER NOT NULL, record_date DATE NOT NULL,
                       shift_name VARCHAR(10) NOT NULL, status VARCHAR(10) NOT NULL,
                       win_start TIMESTAMP, win_end TIMESTAMP, n_final INTEGER, procs INTEGER, procs_ok INTEGER,
                       ct_table TEXT, ct_ids INTEGER[] NOT NULL DEFAULT '{}', ok INTEGER DEFAULT 0, ng INTEGER DEFAULT 0,
                       hours JSONB, row_id INTEGER, applied_ok INTEGER DEFAULT 0, applied_ng INTEGER DEFAULT 0,
                       note TEXT, created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now(),
                       UNIQUE (line_id, record_date, shift_name))""")


def _hour_dt(d: date, shift: str, t: time) -> datetime:
    return datetime.combine(d + timedelta(days=1) if shift == "B" else d, t)


def window(d: date, shift: str):
    hs = HOURS[shift]
    return _hour_dt(d, shift, hs[0][1]), _hour_dt(d, shift, hs[-1][2])


def stop_ivs(line_name: str, a: datetime, b: datetime):
    """2026-12-09: [(start, end)] of the line's andon calls (any button) and breakdown / toolroom slips
    open between a and b — Track Record's "stop called" rule.  None when maintenance_db cannot be read."""
    try:
        import maint_compat
        from routers.andon import _maint_conn, andon_keys, _NORM_SQL
        from routers.track_record import _slip_ivs
        keys = andon_keys(line_name or "")
        if not keys:
            return []
        out = []
        with _maint_conn() as mc:
            m = dict_cursor(mc)
            m.execute("SET TRANSACTION READ ONLY")
            m.execute(f"""SELECT started_at, ended_at FROM {maint_compat.src(mc, "andon_history")}
                           WHERE {_NORM_SQL} = ANY(%s) AND started_at < %s AND ended_at > %s""", (keys, b, a))
            out += [(r["started_at"], r["ended_at"]) for r in m.fetchall()]
            m.execute(f"""SELECT started_at FROM andon_system
                           WHERE state = 'OPEN' AND {_NORM_SQL} = ANY(%s) AND started_at < %s""", (keys, b))
            out += [(r["started_at"], datetime.now()) for r in m.fetchall()]
            for tname in ("maintenance_auto_breakdown_slip", "maintenance_breakdown_data",
                          "toolroom_auto_breakdown_slip"):
                try:
                    m.execute(f"""SELECT bd_start_date, bd_start_time, bd_end_date, bd_ok_time, mc_down_time_minutes
                                    FROM {maint_compat.src(mc, tname)} WHERE {_NORM_SQL} = ANY(%s)
                                     AND bd_start_date BETWEEN %s AND %s""",
                              (keys, a.date() - timedelta(days=1), b.date()))
                    out += _slip_ivs(m.fetchall())
                except Exception:
                    mc.rollback()
            mc.rollback()
        out = [(x.replace(tzinfo=None), y.replace(tzinfo=None)) for x, y in out if x and y]
        return [(x, y) for x, y in out if y > x and x < b and y > a]
    except Exception as e:
        print(f"[AUTO-OT] andon calls not read for {line_name}: {str(e)[:120]}", flush=True)
        return None


def hours_run(d: date, shift: str, part_ts, stops) -> list:
    """2026-12-09 (operator): the OT hours that count, [(label, start, end, work_min)] — an hour with a
    part, or with an andon call / breakdown slip open in it.  `stops` None = unknown (no call)."""
    out = []
    for lab, t0, t1, wm in HOURS.get(shift, []):
        x, y = _hour_dt(d, shift, t0), _hour_dt(d, shift, t1)
        if any(x <= t < y for t in part_ts) or any(p < y and q > x for p, q in (stops or [])):
            out.append((lab, t0, t1, wm))
    return out


def _hourly_plan(cur, line_id: int, shift: str) -> int:
    """The shift's plan for a full working hour (Hourly slot master)."""
    cur.execute("""SELECT plan_pieces, working_minutes FROM mes_hourly_slots
                    WHERE line_id = %s AND shift_name = %s AND COALESCE(slot_order, 0) < 900""", (line_id, shift))
    rows = [r for r in cur.fetchall() if r["plan_pieces"] and r["working_minutes"]]
    full = [int(r["plan_pieces"]) for r in rows if int(r["working_minutes"]) == 60]
    if full:
        return max(set(full), key=full.count)
    return int(round(max((r["plan_pieces"] * 60.0 / r["working_minutes"] for r in rows), default=0)))


def judge(cur, line: dict, d: date, shift: str, strict: bool = False) -> dict:
    """The decision for one finished shift (read-only).  strict (the worker, which stores it): raise when
    an idle OT hour needs the andon calls and maintenance_db cannot be read (judged again next tick)."""
    tbl = line["db_table_name"]
    ct = f"{tbl}_ct_log"
    a, b = window(d, shift)
    out = {"line_id": line["id"], "record_date": d, "shift_name": shift, "win_start": a, "win_end": b,
           "ct_table": ct, "status": "none", "n_final": 0, "procs": 0, "procs_ok": 0,
           "ct_ids": [], "ok": 0, "ng": 0, "hours": None}
    cur.execute(f"SELECT id, ts, COALESCE(is_ng, FALSE) AS ng, shift_name FROM {ct} WHERE ts >= %s AND ts < %s ORDER BY ts, id",
                (a, b))
    cy = cur.fetchall()
    out["n_final"] = len(cy)
    if not cy:
        return out
    if any(not str(c["shift_name"] or "").upper().startswith("GAP") for c in cy):
        out["status"] = "assigned"
        return out
    cur.execute("""SELECT p.id, COUNT(s.id) AS n FROM mes_plc_configs p
                     LEFT JOIN mes_submachine_ct_log s ON s.sub_plc_id = p.id AND s.ts_end >= %s AND s.ts_end < %s
                    WHERE p.line_id = %s AND p.parent_plc_id IS NOT NULL GROUP BY p.id""", (a, b, line["id"]))
    procs = [int(r["n"]) for r in cur.fetchall()]
    out["procs"], out["procs_ok"] = len(procs), sum(1 for n in procs if n >= MIN_PROC)
    if len(cy) < MIN_FINAL or (procs and out["procs_ok"] < PROC_FRAC * len(procs)):
        out["status"] = "trial"
        return out
    hp = _hourly_plan(cur, line["id"], shift)
    ts = [c["ts"] for c in cy]
    stops = []
    if len(hours_run(d, shift, ts, None)) < len(HOURS[shift]):     # an hour without a part: was a call open?
        stops = stop_ivs(line.get("line_name"), a, b)
        if stops is None and strict:
            raise RuntimeError("maintenance_db not readable (andon calls of an idle OT hour)")
    hours = []
    for lab, t0, t1, wm in hours_run(d, shift, ts, stops):   # 2026-12-09: idle hours with no call dropped
        x, y = _hour_dt(d, shift, t0), _hour_dt(d, shift, t1)
        inn = [c for c in cy if x <= c["ts"] < y]
        hours.append({"label": lab, "start": t0.strftime("%H:%M"), "end": t1.strftime("%H:%M"), "work_min": wm,
                      "plan": int(round(hp * wm / 60.0)), "ok": sum(1 for c in inn if not c["ng"]),
                      "ng": sum(1 for c in inn if c["ng"])})
    out.update(status="ot", ct_ids=[int(c["id"]) for c in cy], ok=sum(1 for c in cy if not c["ng"]),
               ng=sum(1 for c in cy if c["ng"]), hours=hours)
    return out


def apply(cur, line: dict, j: dict) -> dict:
    """Save the decision; for 'ot' add the parts to the (closed) shift row once."""
    import json
    cur.execute("SELECT * FROM mes_auto_ot WHERE line_id = %s AND record_date = %s AND shift_name = %s",
                (j["line_id"], j["record_date"], j["shift_name"]))
    if cur.fetchone():
        return {"skipped": "already judged"}
    row_id, aok, ang, note = None, 0, 0, None
    if j["status"] == "ot":
        cur.execute(f"""SELECT id, is_shift_completed FROM {line['db_table_name']}
                         WHERE record_date = %s AND shift_name = %s ORDER BY id DESC LIMIT 1""",
                    (j["record_date"], j["shift_name"]))
        row = cur.fetchone()
        if not row:
            note = "no shift row"
        elif not row["is_shift_completed"]:
            return {"skipped": "shift row still open"}
        else:
            cur.execute(f"""UPDATE {line['db_table_name']} SET ok_count = COALESCE(ok_count, 0) + %s,
                                   ng_count = COALESCE(ng_count, 0) + %s, updated_at = NOW()
                             WHERE id = %s AND is_shift_completed""", (j["ok"], j["ng"], row["id"]))
            if cur.rowcount == 1:
                row_id, aok, ang = row["id"], j["ok"], j["ng"]
    cur.execute("""INSERT INTO mes_auto_ot (line_id, record_date, shift_name, status, win_start, win_end, n_final,
                                            procs, procs_ok, ct_table, ct_ids, ok, ng, hours, row_id,
                                            applied_ok, applied_ng, note)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (j["line_id"], j["record_date"], j["shift_name"], j["status"], j["win_start"], j["win_end"],
                 j["n_final"], j["procs"], j["procs_ok"], j["ct_table"], j["ct_ids"], j["ok"], j["ng"],
                 json.dumps(j["hours"]) if j["hours"] else None, row_id, aok, ang, note))
    return {"status": j["status"], "added_ok": aok, "added_ng": ang}


def _due(cur, line_id: int, d: date, shift: str):
    """The next production shift start after this shift's OT window, + DUE_MIN."""
    cur.execute("""SELECT shift_name, start_time FROM mes_shift_configs
                    WHERE line_id = %s AND COALESCE(is_production, TRUE) AND shift_name NOT ILIKE 'GAP%%'
                      AND start_time IS NOT NULL""", (line_id,))
    starts = [r["start_time"] for r in cur.fetchall()]
    _a, b = window(d, shift)
    cands = []
    for st in starts:
        for k in (0, 1):
            t = datetime.combine(b.date() + timedelta(days=k), st)
            if t >= b:
                cands.append(t)
    return (min(cands) if cands else b + timedelta(hours=3)) + timedelta(minutes=DUE_MIN)


def run(now=None, days=None, lines=None) -> list:
    """Judge + apply every due, not yet judged shift since max(AUTO_FROM, now - LOOKBACK_D)."""
    now = now or datetime.now()
    done = []
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '5s'")
        ensure(cur)
        conn.commit()
        cur.execute("""SELECT l.id, l.line_name, l.db_table_name FROM mes_lines l
                        WHERE COALESCE(l.is_active, TRUE) AND COALESCE(l.db_table_name, '') <> '' ORDER BY l.id""")
        all_lines = [dict(r) for r in cur.fetchall() if _TABLE_RE.match(r["db_table_name"] or "")]
        cur.execute("""SELECT line_id, shift_name FROM mes_shift_configs
                        WHERE COALESCE(is_production, TRUE) AND shift_name IN ('A', 'B')""")
        prod = {(r["line_id"], r["shift_name"]) for r in cur.fetchall()}
        cur.execute("SELECT line_id, record_date, shift_name FROM mes_auto_ot WHERE record_date >= %s",
                    (AUTO_FROM,))
        have = {(r["line_id"], r["record_date"], r["shift_name"]) for r in cur.fetchall()}
        conn.commit()
        d0 = max(AUTO_FROM, (now - timedelta(days=LOOKBACK_D)).date()) if days is None else days[0]
        d1 = now.date() if days is None else days[1]
        for line in all_lines:
            if lines and line["id"] not in lines:
                continue
            cur.execute("SELECT to_regclass(%s) AS c", (line["db_table_name"] + "_ct_log",))
            if not (cur.fetchone() or {}).get("c"):
                continue
            d = d0
            while d <= d1:
                for sh in ("A", "B"):
                    if (line["id"], sh) not in prod or (line["id"], d, sh) in have:
                        continue
                    try:
                        if now < _due(cur, line["id"], d, sh):
                            continue
                        j = judge(cur, line, d, sh, strict=True)
                        r = apply(cur, line, j)
                        conn.commit()
                        if r.get("status"):
                            done.append((line["line_name"], d, sh, r["status"], r.get("added_ok", 0)))
                            if r["status"] == "ot":
                                print(f"[AUTO-OT] {line['line_name']} {d} {sh}: OT {j['win_start']:%H:%M}-"
                                      f"{j['win_end']:%H:%M} +{r['added_ok']} OK +{r['added_ng']} NG "
                                      f"(Final {j['n_final']}, processes {j['procs_ok']}/{j['procs']})", flush=True)
                                try:                       # the saved Hourly Sheet shows the OT hours too
                                    from routers.peff_history import save_shift
                                    save_shift(line["id"], d, sh, True)
                                except Exception as e:
                                    print(f"[AUTO-OT] Hourly Sheet copy not re-saved: {str(e)[:120]}", flush=True)
                    except Exception as e:
                        conn.rollback()
                        print(f"[AUTO-OT] {line['line_name']} {d} {sh} skipped: {str(e)[:120]}", flush=True)
                d += timedelta(days=1)
    return done


def tick() -> None:
    """Called from the shift-tail worker loop (background leader); runs every TICK_S."""
    if _time.time() - _last_tick[0] < TICK_S:
        return
    _last_tick[0] = _time.time()
    try:
        run()
    except Exception as e:
        print(f"[AUTO-OT] run error: {str(e)[:160]}", flush=True)


def for_sheet(cur, line_id: int, d: date, shift: str):
    """(hours, cycles) of an 'ot' decision for the Hourly Sheet, else None.  Read-only, never raises."""
    try:
        cur.execute("SAVEPOINT _aot")
        cur.execute("SELECT to_regclass('mes_auto_ot') IS NOT NULL AS t")
        if not (cur.fetchone() or {}).get("t"):
            cur.execute("RELEASE SAVEPOINT _aot")
            return None
        cur.execute("""SELECT hours, ct_table, ct_ids FROM mes_auto_ot
                        WHERE line_id = %s AND record_date = %s AND shift_name = %s AND status = 'ot'""",
                    (line_id, d, shift))
        r = cur.fetchone()
        cur.execute("RELEASE SAVEPOINT _aot")
        if not r or not r["hours"] or not _TABLE_RE.match(r["ct_table"] or ""):
            return None
        return r["hours"], r["ct_table"], [int(i) for i in (r["ct_ids"] or [])]
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _aot")
            cur.execute("RELEASE SAVEPOINT _aot")
        except Exception:
            pass
        return None

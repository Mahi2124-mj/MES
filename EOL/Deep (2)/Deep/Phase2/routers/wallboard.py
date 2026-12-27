"""
routers/wallboard.py
====================
65" portrait wallboard endpoints — one per LEFT and RIGHT dashboard
that sits on the shop-floor TV wall (per ASSY LINE-2 reference image).

Two physical screens per line:
  LEFT   — multi-machine cycle-time graphs stacked, with hover-panel
           showing per-machine hourly slot counts.
  RIGHT  — line summary (target/actual/KPIs from final machine) +
           hourly slots + daily/weekly/monthly Plan vs Actual +
           realtime cycle-time histogram (0.1s buckets, monthly) +
           per-model monthly production count.

Endpoints (all GET, all auth-optional so the wallboard TV can poll
anonymously after first boot):
  /api/lines/{id}/wallboard-cycles    — full-shift CT data per sub-machine
  /api/lines/{id}/wallboard-summary   — KPI tiles + per-machine hourly slots
  /api/lines/{id}/wallboard-history   — daily / weekly / monthly Plan vs Actual
  /api/lines/{id}/ct-histogram        — month-long CT density (0.1s buckets)
  /api/lines/{id}/model-counts        — per-model production count, monthly
"""

import json
import os
import tempfile
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user_optional
from database import get_conn, dict_cursor
from routers.model_timeline import has_timeline, ideal_expr, over_sql   # over_sql: 2026-12-18 + 0.1 s tolerance


router = APIRouter(prefix="/api/lines", tags=["wallboard"])


# ══════════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════════
def _resolve_line(line_id: int, conn):
    """Return (db_table_name, current_shift_row_id, ideal_ct) or raise 404."""
    cur = dict_cursor(conn)
    cur.execute(
        "SELECT id, db_table_name, current_shift_row_id, ideal_cycle_time "
        "FROM mes_lines WHERE id = %s",
        (line_id,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Line not found")
    return row


def _model_ideal(cur, line_id: int, fallback: float) -> float:
    """2026-10-09 — model-aware lines (YWD-SS): the main line's ideal is the
    RUNNING model's cycle time, same rule as /realtime and the collector."""
    try:
        from routers.lines import _running_model_ct
        return _running_model_ct(cur, line_id) or fallback
    except Exception:
        return fallback


# ── 2026-11-12 — PLAN vs ACTUAL loss per machine (OVER TARGET popup) ──────
# Operator: "plan vs actual hone par bhi loss show karta hai … speed loss ko
# maine sahi karaya tha na waise kar de — plan ke according part ban gaye toh
# loss show naa ho aur jyada ban jaaye toh green".  The popup used
# SUM(ct − ideal) over the running cycles, so a machine at or above plan still
# showed minutes of loss.  Now every machine is judged on PARTS against the
# line's plan so far (plan and part time from routers/lines._hourly_loss_core,
# the parts-based speed rule of 19-Oct), over the shift so far:
#   short = plan so far − machine parts × N
#   loss  = max(0, short × seconds per part − the shift's stoppage losses)
# N = how many machines share the work: a machine whose ideal CT is about N×
# the line's is one of N in parallel (Rail Assy #01/#02, Guide S/A Insert
# #1/#2, YLM Bending: ideal 30 s on a 15 s line, each makes half the parts —
# checked on 12 lines, 11-Nov A).  More parts than plan = a GAIN, returned
# negative (green); exactly on plan = 0.  The board's speed-loss card stays
# hour by hour, so Final Inspection here can differ from it when one hour was
# behind and another ahead.  Kept beside the old `loss_seconds`.
_PVA_CACHE = {}
_PVA_TTL_S = 30


def _pva_core(cur, line_id, day, shift):
    import time as _time
    key = (line_id, str(day), str(shift))
    now = _time.time()
    hit = _PVA_CACHE.get(key)
    if hit and now - hit[0] < _PVA_TTL_S:
        return hit[1]
    from routers.lines import _hourly_loss_core
    core = _hourly_loss_core(cur, line_id, str(day), shift)
    _PVA_CACHE[key] = (now, core)
    if len(_PVA_CACHE) > 400:
        for k, (t, _c) in list(_PVA_CACHE.items()):
            if now - t > _PVA_TTL_S:
                _PVA_CACHE.pop(k, None)
    return core


def _parallel_n(machine_ideal, line_ideal) -> int:
    try:
        k = float(machine_ideal or 0) / float(line_ideal or 0)
    except (TypeError, ValueError, ZeroDivisionError):
        return 1
    return max(1, int(round(k))) if k >= 1.75 else 1


def _local_naive(ts):
    if not ts:
        return None
    try:
        t = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


def _apply_plan_vs_actual(cur, line_id, day, shift, line_ideal, main_row, machines):
    """Adds plan_loss_seconds (signed: + loss, − gain), plan_parts, made_parts
    and plan_n to main_row and every machine.  Leaves them out when the line
    has no parts-based speed this shift or the machine recorded (almost) no
    parts — the wallboard then keeps the old figure."""
    core = _pva_core(cur, line_id, day, shift)
    if (core or {}).get("speed_mode") != "parts":
        return
    slots = []
    for s in core.get("slots") or []:
        p = s.get("parts") or {}
        a, b = _local_naive(p.get("from")), _local_naive(p.get("to"))
        if a is None or b is None:
            continue
        avail = sum(float(v or 0) for k, v in s.items()
                    if k.startswith("loss_") and k != "loss_speed")
        slots.append((a, b, int(p.get("plan") or 0), int(p.get("ok") or 0),
                      float(p.get("sec_per_part") or 0), avail))
    if not slots:
        return
    plan_so_far = sum(sl[2] for sl in slots)
    if plan_so_far <= 0:
        return
    plan_s = float(core.get("plan_seconds") or 0) or sum(sl[2] * sl[4] for sl in slots)
    spp = plan_s / plan_so_far                       # seconds per part, shift so far
    stopped = sum(sl[5] for sl in slots)             # breakdown / setup / material … time

    def score(made_by_slot, n):
        # The SHIFT so far, not hour by hour: an hour ahead makes up for an hour
        # behind, so a machine that has made its plan never shows a loss (hourly,
        # YLM Bending-01 at 358 of 358 still read 1:48).
        eq = sum(made_by_slot) * n
        if eq < plan_so_far:
            return max(0, int(round((plan_so_far - eq) * spp - stopped)))
        return -int(round((eq - plan_so_far) * spp))

    def put(d, made_by_slot, n):
        made = sum(made_by_slot)
        if made * n < max(5, 0.02 * plan_so_far):
            return                                  # PLC not counting / not run
        d["plan_loss_seconds"] = score(made_by_slot, n)
        d["plan_parts"] = int(round(plan_so_far / n))
        d["made_parts"] = int(made)
        d["plan_n"] = n

    put(main_row, [sl[3] for sl in slots], 1)
    for d in machines:
        ideal = float(d.get("ideal_ct") or 0)
        n = 1 if d.get("combined_of") else _parallel_n(ideal, line_ideal)
        made = [0] * len(slots)
        for cy in d.get("cycles") or []:
            if cy.get("is_ng"):
                continue
            ct = float(cy.get("ct") or 0)
            if ideal > 0 and ct < ideal * 0.5:      # same phantom rule as the tiles
                continue
            t = _local_naive(cy.get("ts"))
            if t is None:
                continue
            for i, (a, b, *_rest) in enumerate(slots):
                if a <= t < b:
                    made[i] += 1
                    break
        put(d, made, n)


# 2026-08-12 — how long the boards stay dark before a shift starts.
SHIFT_BLANK_MIN = int(os.environ.get("SHIFT_BLANK_MINUTES", "5") or 5)


def _in_preshift_blank(line_id: int, conn) -> bool:
    """True inside the short quiet window immediately BEFORE a shift starts.

    The only moment the boards should be empty.  Anywhere else — including the
    hours after a shift has ended — they keep showing the shift that just
    finished, because a blank 65" panel tells the floor nothing.
    """
    try:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT start_time FROM mes_shift_configs
            WHERE line_id = %s AND COALESCE(is_production, TRUE)
        """, (line_id,))
        now = datetime.now()
        for r in cur.fetchall():
            st = r["start_time"]
            if not st:
                continue
            start = now.replace(hour=st.hour, minute=st.minute,
                                second=0, microsecond=0)
            # Also test tomorrow's occurrence so a window that straddles
            # midnight still matches.
            for cand in (start, start + timedelta(days=1)):
                delta = (cand - now).total_seconds()
                if 0 <= delta <= SHIFT_BLANK_MIN * 60:
                    return True
    except Exception as exc:
        print(f"[WALLBOARD] pre-shift check failed: {exc}")
    return False


def _non_production_shifts(line_id: int, conn) -> set:
    """Shift names on this line that are gaps/breaks, not production.

    A line's day is not shift-to-shift: YNC runs A 08:30-17:15, then a GAP_AB
    row opens at 17:15 and stays open until B starts at 18:30.  That gap row is
    a real, live, is_shift_completed=false row with zero counts — so anything
    that simply asks for "the open shift" gets zeros for over an hour.
    """
    try:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT shift_name FROM mes_shift_configs
            WHERE line_id = %s AND COALESCE(is_production, TRUE) = FALSE
        """, (line_id,))
        return {(r["shift_name"] or "").strip().upper()
                for r in cur.fetchall() if r["shift_name"]}
    except Exception as exc:
        # No config table / no is_production column — treat every shift as
        # production, which is exactly the old behaviour.
        print(f"[WALLBOARD] gap-shift lookup failed: {exc}")
        return set()


def _hold_last_production_shift(table: str, data, line_id: Optional[int], conn):
    """Swap a gap/break shift row for the production shift that just ended.

    2026-08-12 — the boards were still going blank after a shift ended, even
    with the last-completed fallback in place, because that fallback only ran
    when there was NO open row.  During a gap there IS one: measured on YNC at
    17:30, shift A had 1508 OK / 22 NG and the dashboard was showing GAP_AB's
    zeros.  A gap row carries no production by definition, so it must never win
    over the shift it follows.

    The blank window before the next shift still applies — that is the one time
    the floor should see nothing, so nobody reads a finished shift as the live
    one.
    """
    if line_id is None:
        return data
    try:
        gaps = _non_production_shifts(line_id, conn)
        if not gaps:
            return data
        name = ((data or {}).get("shift_name") or "").strip().upper()
        if data is not None and name not in gaps:
            return data                      # a real production shift — keep it
        if _in_preshift_blank(line_id, conn):
            return None
        cur = dict_cursor(conn)
        cur.execute(f"""
            SELECT * FROM {table}
            WHERE upper(COALESCE(shift_name, '')) <> ALL(%s)
            ORDER BY record_date DESC, id DESC LIMIT 1
        """, (sorted(gaps),))
        return cur.fetchone() or data
    except Exception as exc:
        print(f"[WALLBOARD] gap hold failed: {exc}")
        return data


def _current_shift_row(table: str, row_id: Optional[int], conn,
                       line_id: Optional[int] = None):
    """The shift row the boards should display.

    Live shift first.  2026-08-12 — when there is no live shift this used to
    return None and every board went blank the moment a shift ended, which is
    exactly when supervisors are still reviewing it.  Now it falls back to the
    most recent completed shift, so the numbers, the shift name and the cycle
    videos all stay up.  The ONLY blank period is the few minutes before the
    next shift starts, so nobody mistakes yesterday's figures for today's.
    """
    cur = dict_cursor(conn)
    if row_id:
        cur.execute(
            f"SELECT * FROM {table} WHERE id = %s AND is_shift_completed = false",
            (row_id,),
        )
        live = cur.fetchone()
        if live:
            # A gap/break row is "live" too, and holds nothing — hand it back
            # through the gap check rather than displaying its zeros.
            return _hold_last_production_shift(table, live, line_id, conn)

    if line_id is not None and _in_preshift_blank(line_id, conn):
        return None

    cur.execute(
        f"SELECT * FROM {table} ORDER BY record_date DESC, id DESC LIMIT 1")
    return _hold_last_production_shift(table, cur.fetchone(), line_id, conn)


# ══════════════════════════════════════════════════════════════════
# 1. LEFT dashboard — multi-machine CT (full shift)
# ══════════════════════════════════════════════════════════════════
@router.get("/resolve-ref/{ref}")
def resolve_line_ref(ref: str, user=Depends(get_current_user_optional)):
    """Map a human line reference ("YHB-SS", "yhb-recliner", "YHB-L3") to its id.

    2026-08-10 — added so the wallboard URL can read /wallboard/left/YHB-SS
    instead of /wallboard/left/11.  Deliberately a SEPARATE endpoint rather than
    relaxing `line_id: int` on the wallboard routes: the front-end passes lineId
    into half a dozen endpoints across three routers, and every wall-display and
    TV in the plant is pointed at the numeric URLs.  Resolving once here keeps
    all of that untouched — a numeric URL never even calls this.

    Anonymous like the rest of this router, because the wall displays never log
    in.  Read-only, single indexed lookup.
    """
    key = (ref or "").strip()
    if not key:
        raise HTTPException(404, "Line not found")
    if key.isdigit():
        return {"line_id": int(key)}
    # 2026-08-11 — the URL carries a role suffix so the tab and the address bar
    # both say what the screen is: "YHB-SS.SUPERVISOR", "YHB-SS.MANAGEMENT".
    # Strip it before matching; it identifies the VIEW, not the line.
    for _sfx in (".supervisor", ".management"):
        if key.lower().endswith(_sfx):
            key = key[: -len(_sfx)]
            break
    # Normalise so "YHB Recliner", "yhb-recliner" and "YHB_RECLINER" all match.
    norm = key.strip().lower().replace("_", "-").replace(" ", "-")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT id, line_name, line_code
            FROM mes_lines
            WHERE lower(replace(replace(line_name,' ','-'),'_','-')) = %s
               OR lower(replace(replace(line_code,' ','-'),'_','-')) = %s
            ORDER BY is_active DESC, id
            LIMIT 1
        """, (norm, norm))
        row = cur.fetchone()
        if not row:
            # 16-Nov-2026: lines were renamed to the maintenance-master names;
            # TVs and bookmarks still carry the old ones (YRA-Recliner,
            # Loop-Pipe-Line-1 …) — the rename log maps an old name to its line.
            cur.execute("SELECT to_regclass('mes_master_rename_log') AS t")
            if (cur.fetchone() or {}).get("t"):
                cur.execute("""
                    SELECT l.id, l.line_name, l.line_code
                      FROM mes_master_rename_log g JOIN mes_lines l ON l.id = g.row_id
                     WHERE g.tbl = 'mes_lines' AND g.col = 'line_name' AND g.undone_at IS NULL
                       AND lower(replace(replace(g.old_value,' ','-'),'_','-')) = %s
                     ORDER BY g.id DESC LIMIT 1""", (norm,))
                row = cur.fetchone()
    if not row:
        raise HTTPException(404, f"No line matches '{key}'")
    return {"line_id": row["id"], "line_name": row["line_name"],
            "line_code": row["line_code"]}


@router.get("/{line_id}/wallboard-cycles")
def wallboard_cycles(
    line_id: int,
    user=Depends(get_current_user_optional),
):
    """For each sub-machine on this line, return EVERY cycle of the
    currently-running shift.  Frontend stacks these into N small line
    charts (1 per machine).

    Shape:
    [
        {
          "sub_id":         12,
          "machine_name":   "Semi-Auto",
          "machine_seq":    3,
          "ideal_ct":       15.0,
          "cycles": [
              {"cycle_seq": 1, "ts": "2026-05-18T08:31:12+05:30",
               "ct": 14.32, "is_ng": false},
              ...
          ]
        },
        ...
    ]
    """
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        cur = dict_cursor(conn)

        # 2026-09-18 — /wallboard-summary got this guard in June; this route was
        # missed.  An ACTIVE line whose dashboard table was never created
        # (YRA-SA-6WAY, LOCATION PIN STACKING - LPS-5) made the next query raise
        # UndefinedTable, which returned 500 AND poisoned the connection's
        # transaction — the [HOURLY-SYNC] worker then died with "current
        # transaction is aborted" having had nothing to do with the request.
        # 577 of these were in the log.  Probe first and return the same empty
        # list this endpoint already returns when a line has no main PLC.
        cur.execute("SELECT to_regclass(%s) AS t", (line["db_table_name"],))
        if not (cur.fetchone() or {}).get("t"):
            return []

        shift_row = _current_shift_row(
            line["db_table_name"], line["current_shift_row_id"], conn, line_id)

        # Main PLC for this line so we can find its sub-machines
        cur.execute(
            "SELECT id FROM mes_plc_configs "
            "WHERE line_id = %s AND parent_plc_id IS NULL LIMIT 1",
            (line_id,))
        main_row = cur.fetchone()
        if not main_row:
            return []
        main_plc_id = main_row["id"]

        # Pull sub-machines + each one's cycles in ONE round-trip via LATERAL.
        # Each sub-machine's cycles are scoped to the CURRENT SHIFT's business
        # date + shift so the dashboard shows ONLY the live shift.
        # 2026-07-23 — MIDNIGHT-CROSS FIX.  This used date.today(), but a night
        # shift (e.g. B 18:30→) keeps writing cycles under its START date (the
        # collector's _cur_shift_record_date "handles midnight cross").  After
        # 00:00 date.today() rolled to the next calendar day, so every
        # per-machine tile showed "no cycles this shift yet" even though 500+
        # cycles existed for the still-running shift.  wallboard_summary already
        # keys off the shift row's record_date — match it here so the tiles and
        # the summary agree.  Falls back to date.today() only if the shift row
        # has no record_date.
        today  = (shift_row.get("record_date") if shift_row else None) or date.today()
        shift  = shift_row.get("shift_name") if shift_row else None
        if not shift:
            return []          # no shift active → empty wallboard

        # 2026-05-24 — mes_submachine_ct_log NOW has is_ng (we added it
        # to write NG rows from sub-machine pollers' L109 reads).  Include
        # it in the cycles JSON so the wallboard chart can render red
        # ⚠ markers on NG dots.
        cur.execute("""
            -- 2026-09-25 — order by TIME, not cycle_seq.  cycle_seq is
            -- pinned to the machine's own D-register (collector_engine
            -- _sub_reg_count / REG-MIRROR), so it is neither monotonic nor
            -- unique inside a shift: a PLC whose register is not zeroed at
            -- shift start counts on from its lifetime total, and a register
            -- reset mid-shift drops it back to 1.  Ordering by it put the
            -- PRE-reset block at the end of the array, so the chart showed
            -- 08:43-10:00 while the live cycles sat invisible before it —
            -- YMC Recliner M-4 read 59616 and M-6 55354 at 11:43 while the
            -- PLC itself was at ~680.  ts_end is the only honest order.
            SELECT p.id                  AS sub_id,
                   p.machine_name,
                   p.machine_seq,
                   p.ideal_cycle_time    AS ideal_ct,
                   COALESCE(jsonb_agg(
                       jsonb_build_object(
                           'cycle_seq', l.cycle_seq,
                           'ts',        l.ts_end,
                           'ct',        l.ct_seconds,
                           'is_ng',     COALESCE(l.is_ng, FALSE)
                       ) ORDER BY l.ts_end, l.cycle_seq
                   ) FILTER (WHERE l.id IS NOT NULL), '[]'::jsonb) AS cycles
            FROM mes_plc_configs p
            LEFT JOIN mes_submachine_ct_log l
                   ON l.sub_plc_id  = p.id
                  AND l.record_date = %s
                  AND l.shift_name  = %s
            WHERE p.parent_plc_id = %s
            GROUP BY p.id
            ORDER BY COALESCE(p.machine_seq, 9999), p.id
        """, (today, shift, main_plc_id))

        out = []
        for r in cur.fetchall():
            d = dict(r)
            d["ideal_ct"] = float(d["ideal_ct"]) if d["ideal_ct"] is not None else None
            # jsonb_agg already gives us the cycles list as JSON; psycopg2
            # parses it to a Python list of dicts automatically.
            out.append(d)

        # 2026-10-23 — Semi-Auto alarms ("kisi kisi process me alarm count 0 hi
        # rahta hai").  A Semi-Auto's NG never reaches mes_submachine_ct_log:
        # its NG register D5202 stays 0 on every line (live-read 10 of 10), and
        # the only NG rows there were desync bursts (181/188/167 in one second).
        # The real verdict is the SA capture: mes_sa_fi_quality_log station
        # 'SEMI', result 'NG' (YHB 65, YMC 130, YFG 315 … in 30 days).  For a
        # machine that has SEMI rows, take its alarms from there (numbered 1..n,
        # ct 0 so the chart hides them like every sub NG) and drop its ct_log NG.
        try:
            _ids = [d["sub_id"] for d in out]
            if _ids:
                cur.execute("""SELECT DISTINCT plc_id FROM mes_sa_fi_quality_log
                                WHERE plc_id = ANY(%s) AND station = 'SEMI'
                                  AND record_date >= %s""", (_ids, today - timedelta(days=30)))
                _semi = {r["plc_id"] for r in cur.fetchall()}
                if _semi:
                    cur.execute("""SELECT plc_id, ts FROM mes_sa_fi_quality_log
                                    WHERE plc_id = ANY(%s) AND station = 'SEMI' AND result = 'NG'
                                      AND record_date = %s AND shift_name = %s
                                    ORDER BY ts""", (list(_semi), today, shift))
                    _ng_ts = {}
                    for r in cur.fetchall():
                        _ng_ts.setdefault(r["plc_id"], []).append(r["ts"])
                    for d in out:
                        if d["sub_id"] not in _semi:
                            continue
                        _ok = [c for c in (d.get("cycles") or []) if not c.get("is_ng")]
                        _ng = [{"cycle_seq": i, "ts": t.isoformat() if t else None,
                                "ct": 0.0, "is_ng": True}
                               for i, t in enumerate(_ng_ts.get(d["sub_id"], []), start=1)]
                        d["cycles"] = sorted(_ok + _ng, key=lambda c: str(c.get("ts") or ""))
                        d["alarm_source"] = "semi"
        except Exception as exc:
            print(f"[WALLBOARD] semi-auto alarms skipped: {exc}")
            try:
                cur.connection.rollback()     # read-only so far; keep the next queries usable
            except Exception:
                pass

        # ── TOTAL LOSS, counted only while the LINE was RUNNING ───────────
        # 2026-08-07 — operator spec: speed loss must NOT accrue while the
        # line is stopped.  A cycle that straddles a breakdown / material-wait
        # carries that standing time inside its ct_seconds, so counting it
        # would bill downtime twice (once in the status loss buckets, again
        # here).  So: keep a cycle only if its completion instant falls inside
        # a RUNNING window from mes_status_log.
        #
        # Sub-machines deliberately use the LINE's status, not their own —
        # "sub-machines ka bhi status final ke equivalent hi maana jayega".
        # mes_status_log is per-line (the Final Inspection PLC drives it), so
        # applying the same windows to every sub-machine is exactly that rule.
        #
        # '1' is accepted alongside 'RUNNING' because some collectors log the
        # raw PLC status code before the status_map name is applied.
        # Phantom filters mirror the wallboard UI (0 s NG artefacts, and
        # warm-up cycles under half the ideal) so the figure agrees with the
        # OK/NG tags and the OVER TARGET badge on the same tile.
        _RUN_CTE = """
            WITH st AS (
              SELECT status, ts, LEAD(ts) OVER (ORDER BY ts) AS ts_next
              FROM mes_status_log
              WHERE line_id = %s AND record_date = %s AND shift_name = %s
            ),
            run AS (
              SELECT ts AS a, COALESCE(ts_next, now()) AS b
              FROM st WHERE status IN ('RUNNING', '1')
            ),
            brk AS (
              SELECT ts AS a, COALESCE(ts_next, now()) AS b
              FROM st WHERE status = 'BREAK'
            )
        """
        loss_by_sub, main_loss = {}, 0.0
        try:
            cur.execute(_RUN_CTE + """
                SELECT l.sub_plc_id,
                       -- 2026-08-17 — a cycle that straddles a BREAK carries the whole
                       -- break inside its ct_seconds (the first part after tea/lunch is one
                       -- wall-clock gap over the break), so billing (ct - ideal) as speed
                       -- loss charged planned break time as loss (~35 min/break per sub).
                       -- Subtract each cycle's overlap with the BREAK windows.  No
                       -- per-cycle floor — keep the old signed sum so cycles faster than
                       -- ideal still net the total down exactly as before.
                       COALESCE(SUM(
                           (l.ct_seconds - p.ideal_cycle_time)
                           - COALESCE((
                               SELECT SUM(EXTRACT(EPOCH FROM
                                          (LEAST(l.ts_end, k.b) - GREATEST(l.ts_start, k.a))))
                               FROM brk k
                               WHERE k.a < l.ts_end AND k.b > l.ts_start), 0)
                       ), 0) AS loss_s,
                       COUNT(*) AS n_counted
                FROM mes_submachine_ct_log l
                JOIN mes_plc_configs p ON p.id = l.sub_plc_id
                WHERE l.line_id = %s AND l.record_date = %s AND l.shift_name = %s
                  AND p.ideal_cycle_time > 0
                  AND NOT (COALESCE(l.is_ng, FALSE) AND l.ct_seconds < 0.1)
                  AND l.ct_seconds >= p.ideal_cycle_time * 0.5
                  AND EXISTS (SELECT 1 FROM run r
                              WHERE l.ts_end >= r.a AND l.ts_end < r.b)
                GROUP BY l.sub_plc_id
            """, (line_id, today, shift, line_id, today, shift))
            for r in cur.fetchall() or []:
                loss_by_sub[r["sub_plc_id"]] = {
                    "loss_seconds": float(r["loss_s"] or 0.0),
                    "cycles_counted": int(r["n_counted"] or 0),
                }
        except Exception as exc:
            # Never let the loss extra break the chart payload.
            print(f"[WALLBOARD] running-loss (subs) failed: {exc}")

        for d in out:
            info = loss_by_sub.get(d["sub_id"], {})
            d["loss_seconds"]   = info.get("loss_seconds", 0.0)
            d["cycles_counted"] = info.get("cycles_counted", 0)

        # 2026-10-10 — combined machines (routers/submachines.combined_map):
        # the members' cycles merged and numbered by time, losses added up.
        try:
            from routers.submachines import combined_map, combined_cycles
            _cmap = combined_map(cur)
            for d in out:
                _mem = _cmap.get(d["sub_id"])
                if not _mem:
                    continue
                d["cycles"] = [{"cycle_seq": r["vseq"],
                                "ts":        r["ts_end"].isoformat() if r["ts_end"] else None,
                                "ct":        float(r["ct_seconds"] or 0),
                                "is_ng":     bool(r["is_ng"])}
                               for r in combined_cycles(cur, _mem, today, shift)]
                d["loss_seconds"]   = sum(loss_by_sub.get(m, {}).get("loss_seconds", 0.0) for m in _mem)
                d["cycles_counted"] = sum(loss_by_sub.get(m, {}).get("cycles_counted", 0) for m in _mem)
                d["combined_of"]    = _mem
        except Exception as exc:
            print(f"[WALLBOARD] combined machines skipped: {exc}")

        # ── MAIN-LINE CT chart ────────────────────────────────────────
        # 2026-05-18 — Operator wants the final-machine (line aggregate)
        # CT graph as the FIRST row above all sub-machines.  It comes
        # from the line's own *_ct_log table (NOT mes_submachine_ct_log)
        # because the main line counts L108 from the head PLC.
        main_table = line["db_table_name"] + "_ct_log"
        _main_ideal = _model_ideal(cur, line_id, float(line["ideal_cycle_time"] or 15.0))
        # 2026-10-12 — a line with a model timeline judges every cycle against
        # the CT of the model that made it (routers/model_timeline.py).
        _ie = (ideal_expr("c.ts", line_id, _main_ideal)
               if has_timeline(cur, line_id) else None)
        cur.execute("SELECT to_regclass(%s) AS t", (main_table,))
        if cur.fetchone()["t"]:
            cur.execute(f"""
                SELECT c.cycle_seq, c.ts, c.ct_value AS ct,
                       COALESCE(c.is_ng, FALSE) AS is_ng
                       {(", " + _ie + " AS ideal") if _ie else ""}
                FROM {main_table} c
                WHERE c.record_date = %s AND c.shift_name = %s
                ORDER BY c.ts, c.cycle_seq      -- see the note above
            """, (today, shift))
            main_cycles = []
            for r in cur.fetchall():
                _cy = {"cycle_seq": r["cycle_seq"],
                       "ts":        r["ts"].isoformat() if r["ts"] else None,
                       "ct":        float(r["ct"]) if r["ct"] is not None else 0.0,
                       "is_ng":     bool(r["is_ng"])}
                if _ie and r.get("ideal") is not None:
                    _cy["ideal"] = float(r["ideal"])
                main_cycles.append(_cy)
        else:
            main_cycles = []

        # 2026-05-18-r13 — Renamed per operator spec ("main machine
        # koi nhi h, final inspection h").  This row IS the line
        # aggregate, but its semantic name on the floor is just
        # "Final Inspection" — there's no separate machine, the final
        # inspection station IS what counts the line's output.
        # Main line's running-only loss, same rule as the sub-machines above.
        main_counted = 0
        if main_cycles:
            try:
                _ix = _ie or "%s"
                _ip = () if _ie else (_main_ideal,)
                cur.execute(_RUN_CTE + f"""
                    SELECT COALESCE(SUM(c.ct_value - {_ix}), 0) AS loss_s,
                           COUNT(*) AS n_counted
                    FROM {main_table} c
                    WHERE c.record_date = %s AND c.shift_name = %s
                      AND c.ct_value IS NOT NULL
                      AND NOT (COALESCE(c.is_ng, FALSE) AND c.ct_value < 0.1)
                      AND c.ct_value >= {_ix} * 0.5
                      AND EXISTS (SELECT 1 FROM run r
                                  WHERE c.ts >= r.a AND c.ts < r.b)
                """, (line_id, today, shift) + _ip + (today, shift) + _ip)
                _mr = cur.fetchone() or {}
                main_loss     = float(_mr.get("loss_s") or 0.0)
                main_counted  = int(_mr.get("n_counted") or 0)
            except Exception as exc:
                print(f"[WALLBOARD] running-loss (main) failed: {exc}")

        # 16-Nov-2026 — the main row carries the line's main machine as named
        # in MES ("YNC_SS_08 (FINAL_INSPECTION)", machine no. first), not the
        # fixed word "Final Inspection" (operator: machine no. must show).
        main_name = "Final Inspection"
        try:
            cur.execute("""SELECT p.machine_name FROM mes_lines l
                             JOIN mes_plc_configs p ON p.id = COALESCE(l.dashboard_plc_id,
                                  (SELECT id FROM mes_plc_configs WHERE line_id = l.id AND parent_plc_id IS NULL
                                    ORDER BY id LIMIT 1))
                            WHERE l.id = %s""", (line_id,))
            _mn = cur.fetchone()
            if _mn and (_mn.get("machine_name") or "").strip():
                main_name = _mn["machine_name"].strip()
        except Exception as exc:
            print(f"[WALLBOARD] main machine name failed: {exc}")
        main_row = {
            "sub_id":       0,                       # 0 = main line marker
            "machine_name": main_name,
            "machine_seq":  0,
            "ideal_ct":     _main_ideal,
            "cycles":       main_cycles,
            "is_main":      True,
            "loss_seconds":   main_loss,
            "cycles_counted": main_counted,
        }

        # 2026-11-12 — plan vs actual loss per machine (see _apply_plan_vs_actual)
        try:
            _apply_plan_vs_actual(cur, line_id, today, shift,
                                  float(line["ideal_cycle_time"] or 15.0), main_row, out)
        except Exception as exc:
            print(f"[WALLBOARD] plan-vs-actual loss skipped: {exc}")
            try:
                cur.connection.rollback()
            except Exception:
                pass

        _payload = {
            "shift_name":   shift,
            "record_date":  str(today),
            "main":         main_row,
            "machines":     out,
        }

        # 2026-08-10 — PRE-RENDER the newest clips for the machines on this
        # wallboard.  There is no per-cycle video file on disk: every click
        # transcodes the cycle out of the camera's rolling .ts, which is the
        # 2-4 s the operator waits.  Doing it here — while they are still
        # looking at the dots — means the click lands on a cached clip.
        # Fire-and-forget and fully best-effort; see routers/clip_prewarm.py
        # for why it is scoped to open wallboards and the newest few cycles.
        try:
            from routers.clip_prewarm import submit_wallboard
            submit_wallboard(line_id, _payload)
        except Exception as exc:
            print(f"[WALLBOARD] clip pre-warm skipped: {exc}")

        return _payload


@router.get("/{line_id}/clip-prewarm")
def clip_prewarm_hint(
    line_id: int,
    seqs:    str = Query(..., description="comma-separated cycle_seq list"),
    sub_id:  int = Query(0, description="0 = main line (Final Inspection)"),
    user=Depends(get_current_user_optional),
):
    """Front-end hint: the operator is ABOUT to open these cycles' clips.

    The wallboard calls this when the over-target list opens and on hover, i.e.
    a second or two before the click.  There is no per-cycle video on disk —
    every clip is transcoded out of the camera's rolling .ts on demand — so
    starting that render on hover is the difference between a warm file and a
    2-4 s wait.

    Returns immediately; the render happens on clip_prewarm's small bounded
    pool.  Purely advisory: if it is full, or CMS is busy, the click still works
    and just waits like it used to.

    Only the newest few cycles are warmed by the /wallboard-cycles poll itself
    (see routers/clip_prewarm.py).  A shift has 200+ over-target cycles per
    machine, far too many to render speculatively, which is exactly why the
    front-end has to tell us WHICH ones are in play.
    """
    try:
        wanted = []
        for part in (seqs or "").split(",")[:24]:
            part = part.strip()
            if part.isdigit():
                wanted.append(int(part))
        if not wanted:
            return {"queued": 0}

        if sub_id > 0:
            paths = [f"/api/submachines/{sub_id}/cycle-video?cycle_seq={q}"
                     for q in wanted]
        else:
            paths = [f"/api/lines/{line_id}/cycle-video?cycle_seq={q}"
                     for q in wanted]

        from routers.clip_prewarm import submit
        return {"queued": submit(paths, hint=True)}
    except Exception as exc:
        # Advisory endpoint — never surface a failure to the wallboard.
        print(f"[WALLBOARD] clip-prewarm hint skipped: {exc}")
        return {"queued": 0}


# ══════════════════════════════════════════════════════════════════
# 2. RIGHT dashboard — line summary + per-machine hourly slots
# ══════════════════════════════════════════════════════════════════
@router.get("/{line_id}/wallboard-summary")
def wallboard_summary(
    line_id: int,
    user=Depends(get_current_user_optional),
):
    """Return the headline KPI tiles + per-machine hourly slot counts.

    KPI tiles come from the FINAL machine of the line (the line's own
    shift row, which is the last station's output → matches the wall
    display's "ASSY LINE-2 → final inspection" semantics).

    Hourly slots: for each sub-machine, build a [slot_label, count]
    pair list that mirrors the line's slot config.
    """
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        table = line["db_table_name"]
        cur = dict_cursor(conn)

        # 2026-05-18-r14 — Pull the human-readable line name + model
        # number too so the wallboard header chip can show "YNC-SS"
        # instead of "Line 2" (operator: "meri line ka naam glt h").
        cur.execute("""SELECT line_name FROM mes_lines WHERE id = %s""",
                    (line_id,))
        _row = cur.fetchone()
        line_name = (_row and _row.get("line_name")) or "Unknown line"

        # 2026-09-17 — an unprovisioned line has no per-line table at all, and
        # _current_shift_row would raise UndefinedTable -> HTTP 500 on the
        # supervisor page (found by the live agent: LOCATION PIN STACKING -
        # LPS-5 and YRA-SA-L6).  The 404/guard treatment was given to
        # /realtime, cycle-extremes and ng-list back in June but never to this
        # route.  Check the table exists first and return the SAME empty shape
        # the no-shift-row case already returns, so the page renders "not
        # configured" instead of erroring.
        cur.execute("SELECT to_regclass(%s) AS t", (table,))
        if not (cur.fetchone() or {}).get("t"):
            return {"shift_row": None, "machines_hourly": [],
                    "kpi": {"line_name": line_name}}

        shift_row = _current_shift_row(
            table, line["current_shift_row_id"], conn, line_id)
        if not shift_row:
            return {"shift_row": None, "machines_hourly": [],
                    "kpi": {"line_name": line_name}}

        shift_name  = shift_row["shift_name"]
        record_date = shift_row["record_date"]

        # ── Pull hourly slot config (label + start time) ──────────────
        # mes_hourly_slots schema: start_time, end_time, plan_pieces
        cur.execute("""
            SELECT slot_label, start_time, end_time, plan_pieces, slot_order,
                   db_column_prefix
            FROM mes_hourly_slots
            WHERE line_id = %s AND shift_name = %s
            ORDER BY slot_order, start_time
        """, (line_id, shift_name))
        slots = [dict(r) for r in cur.fetchall()]

        # ── For each sub-machine, count cycles per slot ───────────────
        cur.execute("""
            SELECT id, machine_name, machine_seq
            FROM mes_plc_configs
            WHERE parent_plc_id = (
                SELECT id FROM mes_plc_configs
                WHERE line_id = %s AND parent_plc_id IS NULL LIMIT 1
            )
            ORDER BY COALESCE(machine_seq, 9999), id
        """, (line_id,))
        subs = [dict(r) for r in cur.fetchall()]

        # 2026-09-17 — This used to run one COUNT(*) per machine per slot
        # (up to 8 machines x 8 slots = 64 round-trips for ONE page open),
        # which is what made the supervisor wallboard slow under load.
        # Now a single grouped query counts every machine/slot pair at once:
        # the slot list is joined in as an inline VALUES table, so each
        # cycle row is bucketed by the same >= start / < end rule as before.
        # Counts are identical — verified against the old loop on all 21
        # lines that have sub-machines (984 pairs, zero differences).
        slot_counts = {}
        if subs and slots:
            slot_values = ",".join(
                cur.mogrify("(%s,%s::time,%s::time)",
                            (i, sl["start_time"], sl["end_time"])).decode()
                for i, sl in enumerate(slots)
            )
            cur.execute(f"""
                SELECT c.sub_plc_id, s.slot_idx, COUNT(*) AS cnt
                FROM mes_submachine_ct_log c
                JOIN (VALUES {slot_values}) AS s(slot_idx, start_time, end_time)
                  ON  c.ts_end::time >= s.start_time
                  AND c.ts_end::time <  s.end_time
                WHERE c.sub_plc_id  = ANY(%s)
                  AND c.record_date = %s
                  AND c.shift_name  = %s
                GROUP BY c.sub_plc_id, s.slot_idx
            """, ([s["id"] for s in subs], record_date, shift_name))
            for r in cur.fetchall():
                slot_counts[(r["sub_plc_id"], r["slot_idx"])] = r["cnt"]
            # 2026-10-10 — a combined machine's slot = its members' slots added
            try:
                from routers.submachines import combined_map
                for _vid, _mem in combined_map(cur).items():
                    for _i in range(len(slots)):
                        slot_counts[(_vid, _i)] = sum(slot_counts.get((m, _i), 0) for m in _mem)
            except Exception as exc:
                print(f"[WALLBOARD] combined slot counts skipped: {exc}")

        machines_hourly = []
        for s in subs:
            row = {"sub_id": s["id"], "machine_name": s["machine_name"],
                   "machine_seq": s["machine_seq"], "slots": []}
            for i, slot in enumerate(slots):
                row["slots"].append({
                    "label": slot["slot_label"],
                    "start": str(slot["start_time"])[:5],
                    "end":   str(slot["end_time"])[:5],
                    "plan":  slot["plan_pieces"],
                    "count": slot_counts.get((s["id"], i), 0),
                })
            machines_hourly.append(row)

        # ── KPI tiles from final machine (shift row already pulled) ──
        # Provide a clean serialisable subset — frontend can extract
        # whatever it wants from this.
        kpi = {
            "line_name":           line_name,        # r14 — added
            "shift_name":          shift_name,
            "record_date":         str(record_date),
            "operating_status":    shift_row.get("operating_status"),
            "shift_plan":          shift_row.get("shift_plan"),
            "shift_plan_completed":shift_row.get("shift_plan_completed"),
            "shift_plan_remaining":shift_row.get("shift_plan_remaining"),
            "ok_count":            shift_row.get("ok_count"),
            "ng_count":            shift_row.get("ng_count"),
            "current_model_name":  shift_row.get("current_model_name"),
            "current_model_number":shift_row.get("current_model"),
            "overall_oee":         shift_row.get("overall_oee"),
            "availability":        shift_row.get("availability"),
            "performance":         shift_row.get("performance"),
            "quality_oee":         shift_row.get("quality_oee"),
            "cycle_time_actual":   shift_row.get("cycle_time_actual"),
            "cycle_time_plan":     shift_row.get("cycle_time_plan"),
        }

        # 2026-10-19 — OEE as the Dashboard shows it (andon buckets +
        # parts-based speed loss); the stored OEE stays when it cannot be told.
        if not str(shift_name).upper().startswith(("GAP", "UNKNOWN")):
            try:
                from routers.lines import display_loss_oee
                cur.execute("SAVEPOINT _wb_d")
                _d = display_loss_oee(cur, line_id, shift_row, record_date, shift_name)
                cur.execute("RELEASE SAVEPOINT _wb_d")
                if _d.get("overall_oee") is not None:
                    for _k in ("overall_oee", "availability", "performance"):
                        kpi[_k] = _d[_k]
            except Exception as _dx:
                try: cur.execute("ROLLBACK TO SAVEPOINT _wb_d")
                except Exception: pass
                print(f"[WALLBOARD] display oee skipped: {_dx}")

        # 2026-10-07 — andon-covered lines: the Supervisor header shows the SAME
        # andon-driven status as the MANAGEMENT screen (/realtime) — the open
        # call's own status (MAINTENANCE / TOOLROOM / QUALITY_ISSUE / …), or
        # RUNNING with no call open — instead of the PLC status register.
        try:
            from routers.andon import (andon_line_set, andon_open_call,
                                       _norm as _anorm)
            if (line_name and _anorm(line_name) in andon_line_set()
                    and not str(shift_name).upper().startswith(("GAP", "UNKNOWN"))):
                _oc = andon_open_call(line_name)
                kpi["operating_status"] = (_oc.get("status") or "BREAKDOWN") if _oc else "RUNNING"
                kpi["andon_status"] = True
                if _oc:
                    kpi["andon_call"]  = _oc.get("display_name")
                    kpi["andon_calls"] = _oc.get("calls") or _oc.get("display_name")
        except Exception as _ax:
            print(f"[WALLBOARD] andon status override skipped: {_ax}")

        # 2026-11-30 — same rule as /realtime: the held (completed) shift reads
        # SHIFT CLOSED once it is closed on Shift Compile.
        try:
            if shift_row.get("is_shift_completed"):
                from routers.shift_compile import shift_closed_info, SHIFT_CLOSED_STATUS
                _cl = shift_closed_info(conn, line_id, record_date, shift_name)
                if _cl:
                    kpi["operating_status"] = SHIFT_CLOSED_STATUS
                    kpi["shift_closed"]     = True
        except Exception as _scx:
            print(f"[WALLBOARD] shift-closed status skipped: {_scx}")

        # ── MAIN LINE per-slot breakdown (from shift row columns) ────
        # The collector writes hour_HHMM_HHMM_plan / _actual / _ok / _ng
        # for each slot directly to the shift-row.  Read them by the
        # slot's db_column_prefix.
        line_hourly = []
        for slot in slots:
            p = slot.get("db_column_prefix") or ""
            plan   = shift_row.get(f"{p}_plan")   if p else None
            actual = shift_row.get(f"{p}_actual") if p else None
            ok     = shift_row.get(f"{p}_ok")     if p else None
            ng     = shift_row.get(f"{p}_ng")     if p else None
            line_hourly.append({
                "label":  slot["slot_label"],
                "start":  str(slot["start_time"])[:5],
                "end":    str(slot["end_time"])[:5],
                "plan":   int(plan or 0),
                "actual": int(actual or 0),
                "ok":     int(ok or 0),
                "ng":     int(ng or 0),
            })

        return {
            "kpi":             kpi,
            "machines_hourly": machines_hourly,
            "line_hourly":     line_hourly,
        }


# ══════════════════════════════════════════════════════════════════
# 3. Plan vs Actual — daily / weekly / monthly
# ══════════════════════════════════════════════════════════════════
@router.get("/{line_id}/wallboard-history")
def wallboard_history(
    line_id: int,
    user=Depends(get_current_user_optional),
):
    """Return three bar-chart series for the RIGHT dashboard's body:
       - daily  : last 30 days  (one bar per day)
       - weekly : last 12 weeks (one bar per ISO week)
       - monthly: last 12 months
    Each bar carries `plan`, `actual`, `date` (or week/month label).
    """
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        table = line["db_table_name"]
        cur = dict_cursor(conn)

        # Sum across BOTH shifts each day so totals match what the
        # operator sees on the dashboard's main number.
        cur.execute(f"""
            SELECT record_date,
                   COALESCE(SUM(shift_plan),          0) AS plan,
                   COALESCE(SUM(shift_plan_completed),0) AS actual
            FROM {table}
            WHERE record_date >= CURRENT_DATE - INTERVAL '30 days'
            GROUP BY record_date
            ORDER BY record_date
        """)
        daily = [{"date": str(r["record_date"]),
                  "plan": int(r["plan"] or 0),
                  "actual": int(r["actual"] or 0)} for r in cur.fetchall()]

        cur.execute(f"""
            SELECT date_trunc('week', record_date)::date AS wk,
                   COALESCE(SUM(shift_plan),          0) AS plan,
                   COALESCE(SUM(shift_plan_completed),0) AS actual
            FROM {table}
            WHERE record_date >= CURRENT_DATE - INTERVAL '12 weeks'
            GROUP BY wk
            ORDER BY wk
        """)
        weekly = [{"week": str(r["wk"]),
                   "plan": int(r["plan"] or 0),
                   "actual": int(r["actual"] or 0)} for r in cur.fetchall()]

        cur.execute(f"""
            SELECT date_trunc('month', record_date)::date AS mo,
                   COALESCE(SUM(shift_plan),          0) AS plan,
                   COALESCE(SUM(shift_plan_completed),0) AS actual
            FROM {table}
            WHERE record_date >= CURRENT_DATE - INTERVAL '12 months'
            GROUP BY mo
            ORDER BY mo
        """)
        monthly = [{"month": str(r["mo"]),
                    "plan": int(r["plan"] or 0),
                    "actual": int(r["actual"] or 0)} for r in cur.fetchall()]

        return {"daily": daily, "weekly": weekly, "monthly": monthly}


# ══════════════════════════════════════════════════════════════════
# 4. Cycle-time histogram — 0.1s buckets, current month
# ══════════════════════════════════════════════════════════════════
@router.get("/{line_id}/ct-histogram")
def ct_histogram(
    line_id: int,
    days: int = Query(30, ge=1, le=120,
                      description="Window in days (default 30 = current month)"),
    user=Depends(get_current_user_optional),
):
    """Return cycle-time density buckets for `days` days ending today.
    Bucket width = 0.1 s (e.g. 14.3, 14.4, 14.5 ...).

    Output:
    {
      "total_cycles": 13042,
      "peak_bucket":  15.0,
      "peak_count":   1842,
      "buckets":      [{"ct": 14.0, "count": 23}, ...]
    }
    """
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        table = line["db_table_name"] + "_ct_log"
        cur = dict_cursor(conn)

        # Make sure the line's ct_log table exists; otherwise return empty.
        cur.execute("SELECT to_regclass(%s) AS t", (table,))
        if not cur.fetchone()["t"]:
            return {"total_cycles": 0, "peak_bucket": None,
                    "peak_count": 0, "buckets": []}

        # Bucket via floor(ct * 10) / 10.  We clamp to a sane operating
        # range (0.5 → 60 s) so a single 600 s outlier doesn't stretch
        # the X-axis flat.
        cur.execute(f"""
            SELECT ROUND((ct_value * 10)::numeric) / 10.0 AS bucket,
                   COUNT(*) AS cnt
            FROM {table}
            WHERE record_date >= CURRENT_DATE - %s::int * INTERVAL '1 day'
              AND ct_value > 0
              AND ct_value < 60
            GROUP BY bucket
            ORDER BY bucket
        """, (days,))
        buckets = []
        peak_bucket, peak_count = None, 0
        total = 0
        for r in cur.fetchall():
            ct  = float(r["bucket"])
            cnt = int(r["cnt"])
            buckets.append({"ct": ct, "count": cnt})
            total += cnt
            if cnt > peak_count:
                peak_count  = cnt
                peak_bucket = ct
        return {
            "total_cycles": total,
            "peak_bucket":  peak_bucket,
            "peak_count":   peak_count,
            "buckets":      buckets,
            "window_days":  days,
        }


# ══════════════════════════════════════════════════════════════════
# 4a. CT KPI tile — exact figures from the raw cycles (2026-11-23)
# ══════════════════════════════════════════════════════════════════
# Operator: "bilkul exact and accurate data".  The Control Board View CT
# Distribution tile first worked from the chart's 0.1 s buckets, so e.g. a
# 15.03 s cycle counted as within a 15 s ideal.  Now every figure comes from
# the cycles themselves.  Same window and filter as ct-histogram above
# (record_date >= today - days, 0 < CT < 60 s) so "cycles" equals the chart's
# total.  Each cycle is judged against the ideal CT of the model running when
# it was made (mes_line_model_log, as over-target-history does); cycles outside
# the timeline, or with no model CT, use `ideal` (the CT the page shows).
_KPI_CACHE: dict = {}
_KPI_TTL_S = 300                # a 30-day figure: 5 min old is fine, keeps the DB quiet


def _ct_rows_cte(cur, line_id: int, table: str) -> str:
    """WITH-clause body ending in c(ct, i, pd, sh): the window's cycles
    (params %(days)s, %(lid)s, %(fb)s) with the ideal CT of the model running
    when each was made, its production date (08:30 -> 08:30, from ts) and shift."""
    win = ("record_date >= CURRENT_DATE - %(days)s::int * INTERVAL '1 day' "
           "AND ct_value > 0 AND ct_value < 60")
    # 2026-11-23: some cycles before 08:30 (mostly GAP) carry the calendar date
    # in record_date; the production day is taken from the cycle's own time
    pd = "COALESCE((ts - INTERVAL '8 hours 30 minutes')::date, record_date)"
    if has_timeline(cur, line_id):
        # a cycle takes the CT of the latest model start at or before it
        # (= ideal_expr) — done as one time-ordered pass: model starts and
        # cycles in one stream, each start opens a group, the cycles of a
        # group take its CT (no model CT / before the first start: `ideal`)
        return f"""
            ev AS (SELECT started_at AS ts, ideal_ct::float8 AS mi, NULL::float8 AS ct,
                          NULL::date AS pd, NULL::text AS sh, 0 AS k
                     FROM mes_line_model_log WHERE line_id = %(lid)s
                   UNION ALL
                   SELECT ts, NULL, ct_value::float8, {pd}, shift_name::text, 1 FROM {table} WHERE {win}),
            g AS (SELECT ct, pd, sh, k, mi, SUM(1 - k) OVER (ORDER BY ts NULLS FIRST, k
                                                         ROWS UNBOUNDED PRECEDING) AS grp FROM ev),
            h AS (SELECT ct, pd, sh, k, MAX(mi) OVER (PARTITION BY grp) AS gm FROM g),
            c AS (SELECT ct, COALESCE(gm, %(fb)s)::float8 AS i, pd, sh FROM h WHERE k = 1)"""
    return (f"c AS (SELECT ct_value::float8 AS ct, %(fb)s::float8 AS i, {pd} AS pd, "
            f"shift_name::text AS sh FROM {table} WHERE {win})")


# 2026-12-18 (operator: green up to ideal + 0.1 s, red above, counts too, from 18-12): a cycle is
# slow (over target) only above ideal + 0.1 s, by its production day pd; days before 18-12 keep the
# exact ideal.  The loss is still measured from the ideal (CT - ideal) for those slow cycles.
_SLOW = over_sql("ct", "i", "pd")
_KPI_AGG = f"""COUNT(*)                                          AS n,
              COUNT(*) FILTER (WHERE NOT {_SLOW})               AS within,
              COUNT(*) FILTER (WHERE {_SLOW})                   AS slow,
              AVG(ct)                                           AS mean,
              percentile_disc(0.95) WITHIN GROUP (ORDER BY ct)  AS p95,
              STDDEV_POP(ct)                                    AS sd,
              SUM(i)                                            AS sum_i,
              SUM(ct)                                           AS sum_ct,
              COALESCE(SUM(ct - i) FILTER (WHERE {_SLOW}), 0)       AS loss_s,
              COALESCE(SUM((ct - i) / i) FILTER (WHERE {_SLOW}), 0) AS loss_pcs,
              COUNT(*) FILTER (WHERE ct < ROUND((i / 3)::numeric, 1)) AS short_n,
              COUNT(*) FILTER (WHERE ct > ROUND((i * 2)::numeric, 1)) AS long_n,
              MIN(i) AS i_min, MAX(i) AS i_max"""


def _kpi_row(r) -> dict:
    """The tile's figures from one _KPI_AGG row — full precision: the page
    rounds once, for display (rounding here too gave 33.6 h for 33.65 h)."""
    n = int(r["n"] or 0)
    if not n:
        return {"n": 0}
    i_min, i_max = float(r["i_min"]), float(r["i_max"])
    mixed = abs(i_max - i_min) > 1e-9
    return {
        "n": n, "within": int(r["within"]),
        "within_pct": 100.0 * int(r["within"]) / n, "over_pct": 100.0 * int(r["slow"]) / n,
        "mean": float(r["mean"]), "p95": float(r["p95"]), "sd": float(r["sd"] or 0),
        "perf": int(100.0 * float(r["sum_i"]) / float(r["sum_ct"]) + 0.5) if r["sum_ct"] else None,
        "slow": int(r["slow"]), "loss_hrs": float(r["loss_s"]) / 3600.0,
        "loss_pcs": int(float(r["loss_pcs"]) + 0.5),
        "short_n": int(r["short_n"]), "long_n": int(r["long_n"]),
        "mixed": mixed, "ideal": None if mixed else i_min, "ideal_min": i_min, "ideal_max": i_max,
        "short_cut": None if mixed else round(i_min / 3, 1),
        "long_cut": None if mixed else round(i_min * 2, 1),
    }


# 2026-11-28 (operator: "CT distribution graph me jo tiles lagi hai uspe tap karne se jo pop-up
# open hota hai details ka usme time lagta hai … fast open hona chahiye").  The pop-up waited for
# its own 30-day query (0.5-0.9 s on the big lines) on almost every tap: the API runs 4 worker
# processes and each kept its own 5-min copy.  Now the tile figures and the pop-up's day-wise /
# shift-wise breakdown come from ONE query (GROUPING SETS (pd), (sh), () — about the cost of the
# breakdown query alone), kept 5 min and shared by every worker (a small JSON file in /dev/shm),
# and GET ct-kpi?breakdown=1 hands the breakdown over with the tile figures, so the page already
# has the pop-up's data when the tile is tapped.  Same figures as before: the same aggregates of
# the same cycles.  Fewer DB queries than before (one per line per 5 min, not one per worker).
_KPI_SHARED_DIR = os.environ.get("MES_CTKPI_CACHE_DIR") or (
    "/dev/shm/mes_ct_kpi" if os.path.isdir("/dev/shm") else os.path.join(tempfile.gettempdir(), "mes_ct_kpi"))


def _kpi_shared(key: str, fn):
    """fn() kept _KPI_TTL_S: in this worker, and in a file every worker of the API reads."""
    import time as _t
    now = _t.time()
    hit = _KPI_CACHE.get(key)
    if hit and now - hit[0] < _KPI_TTL_S:
        return hit[1]
    path = os.path.join(_KPI_SHARED_DIR, key + ".json")
    try:
        st = os.stat(path)
        if 0 <= now - st.st_mtime < _KPI_TTL_S:
            with open(path, "r", encoding="utf-8") as f:
                out = json.load(f)
            _KPI_CACHE[key] = (st.st_mtime, out)
            return out
    except (OSError, ValueError):
        pass                                   # none yet / old / half-written: work it out
    out = fn()
    if len(_KPI_CACHE) > 300:
        _KPI_CACHE.clear()
    _KPI_CACHE[key] = (now, out)
    try:
        os.makedirs(_KPI_SHARED_DIR, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, separators=(",", ":"))
        os.replace(tmp, path)                  # whole file or nothing for the other workers
        for e in os.scandir(_KPI_SHARED_DIR):  # a line's old ideal CT: gone after a day
            if now - e.stat().st_mtime > 86400:
                os.unlink(e.path)
    except OSError:
        pass                                   # the shared copy is a speed-up only
    return out


def _ct_kpi_full(line_id: int, days: int, ideal: Optional[float]) -> dict:
    """{"kpi": tile figures, "by_day": [...], "by_shift": [...]} for the window, from one query."""
    def run():
        with get_conn() as conn:
            line = _resolve_line(line_id, conn)
            cur = dict_cursor(conn)
            fb = float(ideal) if ideal else _model_ideal(cur, line_id, float(line["ideal_cycle_time"] or 15.0))
            table = line["db_table_name"] + "_ct_log"
            cur.execute("SELECT to_regclass(%s) AS t", (table,))
            if not cur.fetchone()["t"]:
                return {"kpi": {"n": 0, "days": days}, "by_day": [], "by_shift": []}
            # GROUPING(pd, sh): 1 = one production day, 2 = one shift, 3 = the whole window
            cur.execute(f"""WITH {_ct_rows_cte(cur, line_id, table)}
                            SELECT pd, sh, GROUPING(pd, sh) AS g, {_KPI_AGG}
                              FROM c GROUP BY GROUPING SETS ((pd), (sh), ())""",
                        {"lid": line_id, "fb": fb, "days": days})
            kpi, by_day, by_shift = {"n": 0}, [], []
            for r in cur.fetchall():
                k = _kpi_row(r)
                if r["g"] == 3:
                    kpi = k
                elif not k.get("n"):
                    continue
                elif r["g"] == 1:
                    by_day.append({"date": str(r["pd"]), **k})
                else:
                    by_shift.append({"shift": r["sh"] or "—", **k})
            by_day.sort(key=lambda x: x["date"])
            by_shift.sort(key=lambda x: (_SHIFT_ORDER.get(x["shift"], 9), x["shift"]))
            cur.execute(f"""SELECT COUNT(*) AS n FROM {table}
                             WHERE record_date >= CURRENT_DATE - %s::int * INTERVAL '1 day'
                               AND ct_value >= 60""", (days,))
            kpi["excluded_60"] = int(cur.fetchone()["n"] or 0)
            kpi["days"] = days
            return {"kpi": kpi, "by_day": by_day, "by_shift": by_shift}
    return _kpi_shared(f"ctkpi_{int(line_id)}_{int(days)}_{f'{float(ideal):.3f}' if ideal else 'model'}", run)


# 2026-11-23 (operator) — click a CT tile: the same figures per production day
# (08:30 -> 08:30, from each cycle's time) and per shift, for management.
_SHIFT_ORDER = {"A": 0, "B": 1, "C": 2}


@router.get("/{line_id}/ct-kpi")
def ct_kpi(
    line_id: int,
    days: int = Query(30, ge=1, le=120),
    ideal: Optional[float] = Query(None, gt=0, lt=600,
                                   description="ideal CT shown on the page (fallback)"),
    breakdown: bool = Query(False, description="also the pop-up's day-wise / shift-wise figures"),
    user=Depends(get_current_user_optional),
):
    full = _ct_kpi_full(line_id, days, ideal)
    out = dict(full["kpi"])
    if breakdown:
        out["breakdown"] = {"days": days, "by_day": full["by_day"], "by_shift": full["by_shift"]}
    return out


@router.get("/{line_id}/ct-kpi/breakdown")
def ct_kpi_breakdown(
    line_id: int,
    days: int = Query(30, ge=1, le=120),
    ideal: Optional[float] = Query(None, gt=0, lt=600),
    user=Depends(get_current_user_optional),
):
    full = _ct_kpi_full(line_id, days, ideal)
    return {"days": days, "by_day": full["by_day"], "by_shift": full["by_shift"]}


# ══════════════════════════════════════════════════════════════════
# 4b. OVER-TARGET history — last N days, per (date, shift), one machine
# ══════════════════════════════════════════════════════════════════
@router.get("/{line_id}/over-target-history")
def over_target_history(
    line_id: int,
    sub_id: Optional[int] = Query(None, description="sub-machine id; omit for the main/Final machine"),
    days: int = Query(30, ge=1, le=120),
    user=Depends(get_current_user_optional),
):
    """For ONE machine: count of cycles slower than its ideal CT
    (ct > ideal = 'over target') and the total, grouped by (record_date,
    shift_name) over the last `days` days.  sub_id given -> that sub-machine
    (mes_submachine_ct_log); omitted -> the line's main ct_log.  Read-only,
    auth-optional like the other wallboard endpoints (additive, touches nothing)."""
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        cur = dict_cursor(conn)
        if sub_id:
            cur.execute("SELECT ideal_cycle_time FROM mes_plc_configs WHERE id = %s", (sub_id,))
            r = cur.fetchone()
            ideal = float((r and r["ideal_cycle_time"]) or line["ideal_cycle_time"] or 15.0)
            table, ctcol = "mes_submachine_ct_log", "ct_seconds"
            where = "sub_plc_id = %(sid)s AND "
            params = {"ideal": ideal, "sid": sub_id, "days": days}
        else:
            ideal = _model_ideal(cur, line_id, float(line["ideal_cycle_time"] or 15.0))
            table, ctcol = line["db_table_name"] + "_ct_log", "ct_value"
            where = ""
            params = {"ideal": ideal, "days": days}

        cur.execute("SELECT to_regclass(%s) AS t", (table,))
        if not cur.fetchone()["t"]:
            return {"ideal_ct": ideal, "rows": []}

        # 2026-10-12 — main machine of a line with a model timeline: each cycle
        # against its own model's CT (routers/model_timeline.py).
        _thr = "%(ideal)s"
        if not sub_id and has_timeline(cur, line_id):
            _thr = ideal_expr("c.ts", line_id, ideal)
        cur.execute(f"""
            SELECT record_date::text AS d, shift_name AS s,
                   COUNT(*) FILTER (WHERE {over_sql(ctcol, _thr, 'record_date')}) AS over,
                   COUNT(*) AS total
            FROM {table} c
            WHERE {where}record_date >= CURRENT_DATE - %(days)s::int * INTERVAL '1 day'
              AND {ctcol} > 0
            GROUP BY record_date, shift_name
            ORDER BY record_date, shift_name
        """, params)
        rows = []
        for r in cur.fetchall():
            tot = int(r["total"] or 0)
            ov  = int(r["over"] or 0)
            rows.append({
                "date":  r["d"],
                "shift": r["s"],
                "over":  ov,
                "total": tot,
                "pct":   round(ov / tot * 100, 1) if tot else 0.0,
            })
        return {"ideal_ct": ideal, "rows": rows}


# ══════════════════════════════════════════════════════════════════
# 4c. HOURLY AVG CT — one machine, one shift, per hourly slot
# ══════════════════════════════════════════════════════════════════
# 2026-10-06 — operator: "AVG CT button — har hour me jitne parts bane unka
# avg cycle time", on every process (Final + each sub-machine).
#
# 2026-10-06 (3) — the average is now PLAN-BASED, not the mean of the cycle
# times (operator: "ek ghante me 3600 seconds hote hai … plan ke according jo
# data hai uske hisaab se avg cycle time").  The mean of individual cycles
# was pulled up by single long stops and did not tie to the hour's output
# (YRA-SS 11:30-13:05: 220 parts read 21.7 s).  Now:
#
#     avg CT = the slot's working seconds  ÷  parts made in the slot
#
# working seconds = mes_hourly_slots.working_minutes (the plan's own time,
# breaks and the shift-start setup already taken out) for a finished slot; for
# the slot in progress, the working time elapsed so far (breaks and the first
# 5 min of the shift taken out).  Parts = the hour's ACTUAL from the shift row
# (the Hourly Report's figure) for the Final machine, the sub-machine's cycle
# count for a sub.  So a slot at plan reads exactly the ideal CT, and every
# second the line lost in that hour shows up in the number.  min / max / over
# still describe the individual cycles (tooltip).  This replaces the 120 s cap.
# Read-only, auth-optional like the rest of the wallboard routes.
STARTUP_SETUP_S = 5 * 60      # collector_engine.STARTUP_DELAY_MIN
# 2026-10-07 — operator: the hourly AVG CT uses only parts that took up to 60 s;
# slower parts (stoppages inside the cycle) are left out of the average and
# reported per hour as "N parts over 60 s not counted".  Replaces the
# working-time ÷ parts basis.
AVG_CT_MAX_S = 60.0


@router.get("/{line_id}/hourly-avg-ct")
def hourly_avg_ct(
    line_id: int,
    sub_id: Optional[int] = Query(None, description="sub-machine id; omit for the main/Final machine"),
    date_: Optional[str] = Query(None, alias="date", description="YYYY-MM-DD; default = the shift the boards show"),
    shift: Optional[str] = Query(None, description="A / B; default = the shift the boards show"),
    user=Depends(get_current_user_optional),
):
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        cur = dict_cursor(conn)
        if sub_id:
            cur.execute("SELECT ideal_cycle_time FROM mes_plc_configs WHERE id = %s", (sub_id,))
            r = cur.fetchone()
            ideal = float((r and r["ideal_cycle_time"]) or line["ideal_cycle_time"] or 15.0)
            table, ctcol, tscol = "mes_submachine_ct_log", "ct_seconds", "ts_end"
            where, params = "sub_plc_id = %(sid)s AND ", {"sid": sub_id}
        else:
            ideal = _model_ideal(cur, line_id, float(line["ideal_cycle_time"] or 15.0))
            table, ctcol, tscol = line["db_table_name"] + "_ct_log", "ct_value", "ts"
            where, params = "", {}

        rec_date, shift_name = date_, (shift or "").strip().upper() or None
        if not rec_date or not shift_name:
            # Default = the shift the wallboard is showing right now.
            sr = None
            cur.execute("SELECT to_regclass(%s) AS t", (line["db_table_name"],))
            if (cur.fetchone() or {}).get("t"):
                sr = _current_shift_row(line["db_table_name"],
                                        line["current_shift_row_id"], conn, line_id)
            rec_date   = rec_date or (str(sr["record_date"]) if sr else str(date.today()))
            shift_name = shift_name or ((sr or {}).get("shift_name") or "A")
        try:
            rdate = datetime.strptime(str(rec_date)[:10], "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")
        rec_date = str(rdate)

        cur.execute("""
            SELECT slot_label, start_time, end_time, working_minutes, plan_pieces,
                   db_column_prefix
              FROM mes_hourly_slots
             WHERE line_id = %s AND shift_name = %s
             ORDER BY slot_order, start_time
        """, (line_id, shift_name))
        slots = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT start_time FROM mes_shift_configs WHERE line_id=%s AND shift_name=%s",
                    (line_id, shift_name))
        _sc = cur.fetchone() or {}
        sh_start_t = _sc.get("start_time") or (slots[0]["start_time"] if slots else None)
        cur.execute("SELECT start_time, end_time FROM mes_break_configs WHERE line_id=%s",
                    (line_id,))
        breaks = [(r["start_time"], r["end_time"]) for r in cur.fetchall()
                  if r.get("start_time") and r.get("end_time")]

        out = {"ideal_ct": ideal, "date": rec_date, "shift": shift_name,
               "basis": "working_time", "slots": [], "total_cycles": 0,
               "avg_ct": None, "working_seconds": 0, "unslotted": 0}

        # ── wall-clock window of each slot (night shift: slots that start
        #    before the shift's start time belong to the next calendar day)
        def _at(t):
            d = rdate
            if sh_start_t and t < sh_start_t:
                d = rdate + timedelta(days=1)
            return datetime.combine(d, t)
        win = []
        for sl in slots:
            st = _at(sl["start_time"])
            en = datetime.combine(st.date(), sl["end_time"])
            if en <= st:
                en += timedelta(days=1)
            win.append((st, en))
        sh_start = datetime.combine(rdate, sh_start_t) if sh_start_t else None

        def _worked(a, b):
            """Working seconds in [a, b]: breaks and the shift-start setup out."""
            if b <= a:
                return 0.0
            cuts = []
            d = a.date() - timedelta(days=1)
            while d <= b.date():
                for bs, be in breaks:
                    x = datetime.combine(d, bs)
                    y = datetime.combine(d, be)
                    if y <= x:
                        y += timedelta(days=1)
                    cuts.append((x, y))
                d += timedelta(days=1)
            if sh_start:
                cuts.append((sh_start, sh_start + timedelta(seconds=STARTUP_SETUP_S)))
            cuts.sort()
            tot, cur_t = 0.0, a
            for x, y in cuts:
                if y <= cur_t or x >= b:
                    continue
                if x > cur_t:
                    tot += (min(x, b) - cur_t).total_seconds()
                cur_t = max(cur_t, y)
                if cur_t >= b:
                    break
            if cur_t < b:
                tot += (b - cur_t).total_seconds()
            return tot

        # ── cycles per slot (count, min, max, over ideal) — one grouped query
        stats = {}
        cur.execute("SELECT to_regclass(%s) AS t", (table,))
        have_log = bool((cur.fetchone() or {}).get("t"))
        if have_log and slots:
            slot_values = ",".join(
                cur.mogrify("(%s,%s::time,%s::time)",
                            (i, s["start_time"], s["end_time"])).decode()
                for i, s in enumerate(slots))
            # A slot whose end is earlier than its start (23:05-00:05) wraps
            # midnight, so it takes "after start OR before end".
            cur.execute(f"""
                SELECT s.slot_idx,
                       COUNT(*)                                        AS n,
                       MIN(c.{ctcol})                                  AS min_ct,
                       MAX(c.{ctcol})                                  AS max_ct,
                       COUNT(*) FILTER (WHERE {over_sql('c.' + ctcol, '%(ideal)s', 'c.record_date')}) AS over,
                       COUNT(*) FILTER (WHERE c.{ctcol} <= %(cap)s)    AS n_in,
                       SUM(c.{ctcol}) FILTER (WHERE c.{ctcol} <= %(cap)s) AS sum_in,
                       COUNT(*) FILTER (WHERE c.{ctcol} > %(cap)s)     AS n_out
                  FROM {table} c
                  JOIN (VALUES {slot_values}) AS s(slot_idx, st, en)
                    ON (s.st < s.en AND c.{tscol}::time >= s.st AND c.{tscol}::time < s.en)
                    OR (s.st >= s.en AND (c.{tscol}::time >= s.st OR c.{tscol}::time < s.en))
                 WHERE {where}c.record_date = %(d)s AND c.shift_name = %(s)s
                   AND c.{ctcol} > 0
                 GROUP BY s.slot_idx
            """, {**params, "ideal": ideal, "cap": AVG_CT_MAX_S, "d": rec_date, "s": shift_name})
            stats = {r["slot_idx"]: r for r in cur.fetchall()}

        # ── Final machine: the hour's ACTUAL from the shift row (Hourly Report)
        hour_actual = {}
        if not sub_id:
            try:
                cur.execute("SELECT to_regclass(%s) AS t", (line["db_table_name"],))
                if (cur.fetchone() or {}).get("t"):
                    cur.execute(f"""SELECT * FROM {line["db_table_name"]}
                                     WHERE record_date=%s AND shift_name=%s
                                     ORDER BY id DESC LIMIT 1""", (rec_date, shift_name))
                    row = cur.fetchone() or {}
                    for i, sl in enumerate(slots):
                        pfx = sl.get("db_column_prefix")
                        v = row.get(f"{pfx}_actual") if pfx else None
                        if v is not None:
                            hour_actual[i] = int(v)
            except Exception:
                conn.rollback()
                hour_actual = {}

        r2 = lambda v: round(float(v), 2) if v is not None else None
        now = datetime.now()
        tot_parts, tot_secs, logged = 0, 0.0, 0
        tot_in_n, tot_in_sum, tot_out = 0, 0.0, 0
        for i, sl in enumerate(slots):
            st = stats.get(i) or {}
            n_log = int(st.get("n") or 0)
            logged += n_log
            # 2026-10-07 — pcs = the cycles the average is built from (counted
            # + over-60 s), so "N pcs" and the hover always add up.
            parts = n_log
            a, b = win[i]
            if now >= b:                                   # finished slot: plan time
                secs = float(sl.get("working_minutes") or 0) * 60.0 or _worked(a, b)
            elif now > a:                                  # in progress: time so far
                secs = min(_worked(a, now),
                           float(sl.get("working_minutes") or 0) * 60.0 or 1e12)
            else:
                secs = 0.0
            # Average of the parts that took up to AVG_CT_MAX_S; slower ones
            # are only counted (shown on hover), never averaged.
            n_in  = int(st.get("n_in") or 0)
            s_in  = float(st.get("sum_in") or 0.0)
            n_out = int(st.get("n_out") or 0)
            avg = (s_in / n_in) if n_in > 0 else None
            tot_in_n += n_in
            tot_in_sum += s_in
            tot_out += n_out
            # Shift average = all the working time ÷ all the parts.  A PLANNED
            # hour that made nothing still adds its time (that is the loss); an
            # unplanned OT slot only counts once it has produced something.
            if secs > 0 and (parts > 0 or int(sl.get("plan_pieces") or 0) > 0):
                tot_parts += parts
                tot_secs  += secs
            out["slots"].append({
                "label":           sl["slot_label"],
                "cycles":          parts,
                "working_seconds": int(round(secs)),
                "avg_ct":          r2(avg),
                "min_ct":          r2(st.get("min_ct")),
                "max_ct":          r2(st.get("max_ct")),
                "over":            int(st.get("over") or 0),
                "counted":         n_in,
                "excluded":        n_out,
            })

        if have_log:
            cur.execute(f"""
                SELECT COUNT(*) AS n FROM {table} c
                 WHERE {where}c.record_date = %(d)s AND c.shift_name = %(s)s
                   AND c.{ctcol} > 0
            """, {**params, "d": rec_date, "s": shift_name})
            out["unslotted"] = max(0, int((cur.fetchone() or {}).get("n") or 0) - logged)
        out["total_cycles"]    = sum(sl["cycles"] for sl in out["slots"])
        out["working_seconds"] = int(round(tot_secs))
        out["avg_ct"]          = r2(tot_in_sum / tot_in_n) if tot_in_n else None
        out["basis"]           = "parts_up_to_60s"
        out["avg_max_s"]       = AVG_CT_MAX_S
        out["counted"]         = tot_in_n
        out["excluded"]        = tot_out
        return out


# ══════════════════════════════════════════════════════════════════
# 5. Per-model production count — monthly
# ══════════════════════════════════════════════════════════════════
@router.get("/{line_id}/model-counts")
def model_counts(
    line_id: int,
    days: int = Query(30, ge=1, le=120,
                      description="Window in days (default 30)"),
    user=Depends(get_current_user_optional),
):
    """Return per-model production count for the last `days` days.

    The ct_log table doesn't carry model_name directly, so we infer
    via the shift row's `current_model_name` recorded at cycle time —
    fall back to counting EVERY cycle under "—" when no model info
    is available so totals still match the main dashboard count.
    """
    with get_conn() as conn:
        line = _resolve_line(line_id, conn)
        table   = line["db_table_name"]
        ct_log  = table + "_ct_log"
        cur = dict_cursor(conn)

        # Quick existence check
        cur.execute("SELECT to_regclass(%s) AS t", (ct_log,))
        if not cur.fetchone()["t"]:
            return []

        # We use the FINAL machine's per-shift row to learn what model
        # was running on a given date+shift, then attribute its cycles
        # to that model.  This is a best-effort grouping; for lines
        # that don't track model_name we collapse everything under
        # "Unknown".
        cur.execute(f"""
            WITH model_window AS (
                SELECT record_date,
                       shift_name,
                       MAX(current_model_name) AS model
                  FROM {table}
                 WHERE record_date >= CURRENT_DATE - %s::int * INTERVAL '1 day'
                 GROUP BY record_date, shift_name
            )
            SELECT COALESCE(m.model, 'Unknown') AS model_name,
                   COUNT(*)                    AS cnt
            FROM {ct_log} l
            LEFT JOIN model_window m
                   ON m.record_date = l.record_date
                  AND m.shift_name  = l.shift_name
            WHERE l.record_date >= CURRENT_DATE - %s::int * INTERVAL '1 day'
              AND l.ct_value > 0
            GROUP BY model_name
            ORDER BY cnt DESC
        """, (days, days))
        return [{"model_name": r["model_name"], "count": int(r["cnt"])}
                for r in cur.fetchall()]

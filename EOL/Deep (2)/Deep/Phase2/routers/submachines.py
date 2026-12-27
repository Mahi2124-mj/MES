"""
submachines.py — API for per-line auxiliary (sub-machine) PLCs.

A sub-machine is a mes_plc_configs row whose parent_plc_id is set to the
main PLC of the same line.  The collector tracks only its count-bit and
computes per-cycle CT, writing into mes_submachine_ct_log.  Everything
else (model, shift, status) comes from the parent line, so these endpoints
are intentionally tiny and do NOT duplicate OEE/loss/plan logic.
"""

import os
from datetime import datetime, date, timedelta, time as dt_time
from typing import Optional

import requests
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from fastapi.responses import StreamingResponse

from database import get_conn, dict_cursor
from auth import get_current_user


# 2026-08-11 — 30 s was long enough for the operator to stare at a spinner
# and still end up with a 404: a stoppage-sized window (measured 31 min) makes
# CMS grind for the full timeout and then fail.  Normal clips answer in ~0.3 s,
# and even a 120 s capped extract renders in a few seconds, so 15 s only ever
# cuts short the requests that were going to fail anyway — and the player shows
# its clean "no video for this cycle" instead of hanging.
_CLIP_PROXY_TIMEOUT = float(os.environ.get("CLIP_PROXY_TIMEOUT", "15") or 15)

# 2026-08-11 — CLAMP STOPPAGE-SIZED WINDOWS.
#
# A cycle is the wall-clock gap between two parts, so a stoppage becomes one
# huge "cycle": measured 431 rows in a day over 5 min, worst 46 min (the first
# part after a break spans the whole break).  Asking for a 31-minute clip made
# CMS grind the full proxy timeout and then 404 — the operator waited and got
# nothing.
#
# The cap is 120 s, far above every real cycle here (longest normal CT ~25 s),
# so an ordinary cycle is NEVER touched and the "video length must match cycle
# length" spec still holds.  Only stoppage-sized windows clamp.
#
# We keep the END of the window, not the start: the window is
# [previous part -> this part], so the part actually being made is at ts_end.
# Trimming from the front shows the machine standing idle; trimming to the last
# 120 s shows the production that closed the cycle, which is what the operator
# opened the clip for.
#
# Done here rather than inside CMS on purpose — the CMS process owns the live
# camera recorders, and restarting it wipes the rolling .ts buffer (measured
# 199 GB -> 4.6 GB, i.e. hours of reviewable footage gone).  Clamping in the
# proxy needs only an API restart, and because the pre-warmer calls this same
# route the CMS cache key stays identical either way.
_CLIP_MAX_SECONDS = float(os.environ.get("CLIP_MAX_SECONDS", "120") or 120)

router = APIRouter(tags=["submachines"])


# NF2 Flask base URL (per-cycle trim endpoint lives there). Configurable
# via env var so deployments can point to a different host.
CYCLE_VIDEO_BASE_URL = os.environ.get(
    "CYCLE_VIDEO_BASE_URL", "http://127.0.0.1:5555"
).rstrip("/")
# 2026-05-29 - Same standalone-mode flag as lines.py.
CMS_INTEGRATION_ENABLED = bool(CYCLE_VIDEO_BASE_URL) and CYCLE_VIDEO_BASE_URL.lower() != "disabled"


def _check_sub_belongs_to_line(sub_id: int, conn) -> dict:
    """Return the sub-machine row, or 404 if it doesn't exist / isn't a sub."""
    cur = dict_cursor(conn)
    # No hardcoded defaults — values come straight from the admin config.
    # If count_bit or ideal_ct were never configured the response will
    # surface them as NULL so the UI can tell the operator to fill them in.
    cur.execute("""
        SELECT s.id, s.plc_ip, s.plc_port,
               NULLIF(TRIM(s.ok_bit_address),  '') AS count_bit,
               s.ideal_cycle_time                 AS ideal_ct,
               s.machine_name,
               s.machine_seq,
               s.line_id,
               s.parent_plc_id,
               NULLIF(TRIM(s.nf2_camera_id), '')  AS nf2_camera_id,
               COALESCE(s.is_bottleneck, FALSE)   AS is_bottleneck,
               COALESCE(s.sa_enabled,     FALSE)  AS sa_enabled,
               l.line_name                        AS line_name,
               l.line_code                        AS line_code,
               z.zone_name                        AS zone_name
        FROM mes_plc_configs s
        LEFT JOIN mes_lines l ON l.id = s.line_id
        LEFT JOIN mes_zones z ON z.id = l.zone_id
        WHERE s.id = %s
    """, (sub_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Sub-machine not found")
    if not row.get("parent_plc_id"):
        raise HTTPException(400, "PLC is a main PLC, not a sub-machine")
    return dict(row)


# ── COMBINED (virtual) machines ───────────────────────────────────────
# 2026-10-10 — a row in mes_combined_machines turns a sub-machine config row
# into the SUM of its member sub-machines.  YRA-SA-6WAY "Final Machine" = the
# two Mag Weld robots (222 + 223).  The row has no PLC (blank count bit, so the
# collector skips it); every read swaps its id for the members' ids, and the
# merged cycles are numbered 1..n by time over the whole record_date so the CT
# chart, the clip lookup and the wallboard all agree on one sequence.
def combined_map(cur) -> dict:
    """{virtual plc_config_id: [member ids]} — empty when nothing is set up."""
    cur.execute("SELECT to_regclass('mes_combined_machines') AS t")
    r = cur.fetchone()
    if not (r["t"] if isinstance(r, dict) else r[0]):
        return {}
    cur.execute("SELECT plc_config_id, member_ids FROM mes_combined_machines")
    out = {}
    for r in cur.fetchall():
        vid, ids = (r["plc_config_id"], r["member_ids"]) if isinstance(r, dict) else (r[0], r[1])
        if ids:
            out[int(vid)] = [int(x) for x in ids]
    return out


def combined_members(cur, sub_id) -> Optional[list]:
    return combined_map(cur).get(int(sub_id))


def combined_cycles(cur, members, record_date, shift=None, limit=None) -> list:
    """The members' cycles of one record_date, oldest first.  `vseq` numbers
    them 1..n by time across the whole day (the shift filter is applied after
    numbering); `sub_plc_id` / `src_cycle_seq` point back at the real row."""
    cur.execute("""
        SELECT * FROM (
            SELECT ROW_NUMBER() OVER (ORDER BY ts_end, sub_plc_id, cycle_seq) AS vseq,
                   sub_plc_id, cycle_seq AS src_cycle_seq, ts_start, ts_end,
                   ct_seconds, shift_name, model_number, model_name, part_code,
                   COALESCE(is_ng, FALSE) AS is_ng
              FROM mes_submachine_ct_log
             WHERE sub_plc_id = ANY(%s) AND record_date = %s
        ) x
        WHERE (%s::text IS NULL OR shift_name = %s)
        ORDER BY ts_end DESC, vseq DESC
        LIMIT %s
    """, (list(members), record_date, shift, shift, limit))
    rows = [dict(r) for r in cur.fetchall()]
    rows.reverse()
    return rows


# ── PUBLIC LIST: NF2-camera-ids belonging to ANY sub-machine ─────────
# NF2 Flask polls this so it can auto-skip per-cycle MP4 extraction for
# sub-machine cameras WITHOUT requiring an extract_per_cycle flag in
# camera_config_bindings.json. Adding a new sub-machine in admin UI is
# enough — no NF2 file edit needed.
@router.get("/api/sub-cameras")
def public_sub_cameras():
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT DISTINCT NULLIF(TRIM(nf2_camera_id), '') AS camera_id
            FROM mes_plc_configs
            WHERE parent_plc_id IS NOT NULL
              AND nf2_camera_id IS NOT NULL
              AND TRIM(nf2_camera_id) <> ''
        """)
        return {"camera_ids": [r["camera_id"] for r in cur.fetchall()]}


# ── LIST sub-machines for a line ──────────────────────────────────────
@router.get("/api/lines/{line_id}/submachines")
def list_submachines(line_id: int, user=Depends(get_current_user)):
    """
    Return every sub-machine configured under this line's main PLC,
    enriched with today's cycle count and last cycle CT.
    Frontend Dashboard.jsx uses this to render tiles.
    """
    with get_conn() as conn:
        cur = dict_cursor(conn)

        # Main PLC for this line
        cur.execute("""
            SELECT id FROM mes_plc_configs
            WHERE line_id = %s AND parent_plc_id IS NULL
            ORDER BY id LIMIT 1
        """, (line_id,))
        main_row = cur.fetchone()
        if not main_row:
            return []   # line has no main PLC yet
        main_plc_id = main_row["id"]

        # Pull sub-list + today's per-sub aggregates in ONE round-trip via
        # LATERAL JOIN.  Previously this ran 2*N queries (one shift-pick
        # + one aggregate per sub), which made the LAN dashboard buffer.
        # The semantics are identical — for each sub, pick the shift of
        # its latest row today, then aggregate today's rows in that shift.
        # 2026-05-18 perf — collapses N+1 to 1 query (no logic change).
        today = date.today()
        cur.execute("""
            SELECT p.id, p.plc_ip, p.plc_port, p.machine_name,
                   NULLIF(TRIM(p.ok_bit_address), '') AS count_bit,
                   p.ideal_cycle_time                 AS ideal_ct,
                   p.machine_seq,
                   COALESCE(p.is_bottleneck, FALSE)   AS is_bottleneck,
                   COALESCE(agg.cnt, 0)               AS today_count,
                   agg.avg_ct                         AS today_avg_ct,
                   COALESCE(agg.last_seq, 0)          AS last_cycle_seq,
                   agg.last_ts                        AS last_cycle_ts
            FROM mes_plc_configs p
            LEFT JOIN LATERAL (
                -- Step 1: pick the most recent shift seen today for this sub
                WITH last_row AS (
                    SELECT shift_name
                      FROM mes_submachine_ct_log
                     WHERE sub_plc_id = p.id AND record_date = %s
                     ORDER BY ts_end DESC NULLS LAST
                     LIMIT 1
                )
                -- Step 2: aggregate today's cycles in that shift
                SELECT COUNT(*)        AS cnt,
                       AVG(ct_seconds) AS avg_ct,
                       MAX(cycle_seq)  AS last_seq,
                       MAX(ts_end)     AS last_ts
                  FROM mes_submachine_ct_log l, last_row r
                 WHERE l.sub_plc_id   = p.id
                   AND l.record_date  = %s
                   AND l.shift_name   = r.shift_name
            ) agg ON TRUE
            WHERE p.parent_plc_id = %s
            ORDER BY COALESCE(p.machine_seq, 9999), p.id
        """, (today, today, main_plc_id))

        subs = []
        for r in cur.fetchall():
            d = dict(r)
            d["today_avg_ct"] = (
                round(float(d["today_avg_ct"]), 2)
                if d.get("today_avg_ct") is not None else None
            )
            d["last_cycle_seq"] = int(d.get("last_cycle_seq") or 0)
            d["today_count"]    = int(d.get("today_count") or 0)
            d["last_cycle_ts"]  = (
                d["last_cycle_ts"].isoformat() if d.get("last_cycle_ts") else None
            )
            subs.append(d)

        # Combined machines: today's figures are the members' figures added up.
        cmap = combined_map(cur)
        if cmap:
            by_id = {d["id"]: d for d in subs}
            # members on another line (e.g. a trial mapping) are not in this
            # list — fetch their name/IP/ideal and today's figures directly
            _missing = sorted({m for d in subs for m in cmap.get(d["id"], []) if m not in by_id})
            if _missing:
                cur.execute("""
                    SELECT p.id, p.machine_name, p.plc_ip, p.ideal_cycle_time AS ideal_ct,
                           COALESCE(agg.cnt, 0) AS today_count, agg.avg_ct AS today_avg_ct,
                           agg.last_ts AS last_cycle_ts
                      FROM mes_plc_configs p
                      LEFT JOIN LATERAL (
                          WITH last_row AS (
                              SELECT shift_name FROM mes_submachine_ct_log
                               WHERE sub_plc_id = p.id AND record_date = %s
                               ORDER BY ts_end DESC NULLS LAST LIMIT 1)
                          SELECT COUNT(*) AS cnt, AVG(ct_seconds) AS avg_ct, MAX(ts_end) AS last_ts
                            FROM mes_submachine_ct_log l, last_row r
                           WHERE l.sub_plc_id = p.id AND l.record_date = %s
                             AND l.shift_name = r.shift_name) agg ON TRUE
                     WHERE p.id = ANY(%s)""", (today, today, _missing))
                for r in cur.fetchall():
                    x = dict(r)
                    x["today_count"] = int(x["today_count"] or 0)
                    x["today_avg_ct"] = round(float(x["today_avg_ct"]), 2) if x.get("today_avg_ct") is not None else None
                    x["last_cycle_ts"] = x["last_cycle_ts"].isoformat() if x.get("last_cycle_ts") else None
                    x["ideal_ct"] = float(x["ideal_ct"]) if x.get("ideal_ct") is not None else None
                    by_id[x["id"]] = x
            for d in subs:
                mem = [by_id[m] for m in cmap.get(d["id"], []) if m in by_id]
                if not mem:
                    continue
                d["combined_members"] = [{"id": m["id"], "machine_name": m["machine_name"],
                                          "plc_ip": m["plc_ip"], "ideal_ct": m["ideal_ct"]}
                                         for m in mem]
                n = sum(m["today_count"] for m in mem)
                ct_w = sum((m["today_avg_ct"] or 0) * m["today_count"] for m in mem)
                ts = [m["last_cycle_ts"] for m in mem if m["last_cycle_ts"]]
                d.update(today_count=n,
                         today_avg_ct=round(ct_w / n, 2) if n else None,
                         last_cycle_seq=n,
                         last_cycle_ts=max(ts) if ts else None,
                         combined_of=[m["id"] for m in mem])

        return subs


# ── Members of the combined machine that drives a line ────────────────
@router.get("/api/lines/{line_id}/combined-members")
def line_combined_members(line_id: int, user=Depends(get_current_user)):
    """2026-10-10 — the robots behind a line whose final is a combined machine
    (YRA-SA-6WAY FINAL = Mag Weld robot 1 + 2), in order; [] for every other
    line.  The Management dashboard draws one CT chart per member."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT to_regclass('mes_combined_machines') AS t")
        if not cur.fetchone()["t"]:
            return []
        cur.execute("""SELECT c.member_ids FROM mes_combined_machines c
                         JOIN mes_plc_configs p ON p.id = c.plc_config_id
                        WHERE p.line_id = %s AND c.drives_line LIMIT 1""", (line_id,))
        r = cur.fetchone()
        if not r or not r["member_ids"]:
            return []
        ids = [int(x) for x in r["member_ids"]]
        cur.execute("""SELECT id, machine_name, plc_ip, ideal_cycle_time AS ideal_ct
                         FROM mes_plc_configs WHERE id = ANY(%s)""", (ids,))
        rows = {x["id"]: dict(x) for x in cur.fetchall()}
    out = []
    for i in ids:
        if i in rows:
            d = rows[i]
            d["ideal_ct"] = float(d["ideal_ct"]) if d["ideal_ct"] is not None else None
            out.append(d)
    return out


# ── CT history (graph data) ───────────────────────────────────────────
@router.get("/api/submachines/{sub_id}/ct-history")
def ct_history(
    sub_id: int,
    date_str: Optional[str] = Query(None, alias="date",
                                    description="YYYY-MM-DD, defaults today"),
    shift:    Optional[str] = None,
    limit:    int = 500,
    user=Depends(get_current_user),
):
    """
    Last N cycles for this sub-machine, used by the Fullscreen CT chart.
    Returns list of { cycle_seq, ts_start, ts_end, ct_seconds,
                      model_name, part_code }.

    2026-05-16 — Outlier cap: cycles whose CT > OUTLIER_CAP_MULT × ideal_ct
    are clamped down (their `ct_seconds_raw` is preserved so analytics
    can still see the original).  This handles two cases:
      • Pre-fix rows in DB where break time wasn't subtracted (one
        cycle spans tea/lunch and shows up as 700+ s).
      • Real long idle / breakdown windows where the spike is true
        but useless for chart scale.
    Default cap = 5× ideal_ct (so a 15 s ideal → 75 s ceiling).
    """
    with get_conn() as conn:
        sub = _check_sub_belongs_to_line(sub_id, conn)
        cur = dict_cursor(conn)
        record_date = (
            datetime.strptime(date_str, "%Y-%m-%d").date()
            if date_str else date.today()
        )

        members = combined_members(cur, sub_id)
        if members:
            # combined machine: the members' cycles, numbered by time
            rows = combined_cycles(cur, members, record_date, shift, limit)
            for r in rows:
                r["cycle_seq"] = r["vseq"]
            rows.reverse()                  # newest first, like the query below
        else:
            where  = "sub_plc_id = %s AND record_date = %s"
            params = [sub_id, record_date]
            if shift:
                where += " AND shift_name = %s"
                params.append(shift)

            cur.execute(f"""
                SELECT cycle_seq, ts_start, ts_end, ct_seconds,
                       shift_name, model_number, model_name, part_code
                FROM mes_submachine_ct_log
                WHERE {where}
                -- 2026-09-25 — newest by TIME.  cycle_seq follows the machine's
                -- own D-register, so it restarts whenever that register is reset
                -- and repeats within a shift; ordering by it pinned this chart to
                -- the cycles before the last reset (YMC Recliner M-4/M-6).
                ORDER BY ts_end DESC, cycle_seq DESC
                LIMIT %s
            """, params + [limit])
            rows = cur.fetchall()

    # Resolve cap from this sub-machine's ideal_ct.  Falls back to 75 s
    # (= 5 × 15 s default) if ideal isn't configured.
    try:
        ideal_ct = float(sub["ideal_ct"]) if sub.get("ideal_ct") else 0.0
    except Exception:
        ideal_ct = 0.0
    OUTLIER_CAP_MULT = 5.0
    cap = max(ideal_ct * OUTLIER_CAP_MULT, 60.0) if ideal_ct > 0 else 300.0

    # oldest first for easy plotting
    rows.reverse()
    out = []
    for r in rows:
        raw_ct = float(r["ct_seconds"]) if r.get("ct_seconds") is not None else 0.0
        clamped = min(raw_ct, cap) if raw_ct > 0 else 0.0
        item = {
            "cycle_seq":     r["cycle_seq"],
            "ts_start":      r["ts_start"].isoformat() if r.get("ts_start") else None,
            "ts_end":        r["ts_end"].isoformat()   if r.get("ts_end")   else None,
            "ct_seconds":    clamped,
            "ct_seconds_raw": raw_ct,
            "ct_capped":     raw_ct > cap,
            "shift_name":    r["shift_name"],
            "model_number":  r["model_number"],
            "model_name":    r["model_name"],
            "part_code":     r["part_code"] or "",
        }
        if members:
            item["src_sub_id"] = r["sub_plc_id"]
            item["src_cycle_seq"] = r["src_cycle_seq"]
        out.append(item)
    return out


# ── Hourly target vs actual (aligned to MAIN line's slot boundaries) ─
@router.get("/api/submachines/{sub_id}/hourly")
def hourly_target_actual(
    sub_id: int,
    date_str: Optional[str] = Query(None, alias="date"),
    shift:    Optional[str] = None,
    user=Depends(get_current_user),
):
    """
    Bucket today's sub-machine cycles into the main line's hourly slot
    BOUNDARIES (same labels/clock windows so the dashboards stay aligned)
    but compute the slot's TARGET from THIS sub-machine's own
    `ideal_cycle_time`, not the main line's plan_pieces.

    2026-05-16 — Operator spec: "BS H MACHINE ka cycle time set kru or
    as per time auto plan ho ok".  Each sub-machine has its own
    ideal_ct in admin config; the target should reflect THAT machine's
    achievable count per slot, not the main line's plan.

    Math:
      working_min_per_slot = main_line_plan_pieces × main_ideal_ct / 60
      sub_target_per_slot  = working_min_per_slot × 60 / sub_ideal_ct
                           = main_plan × (main_ideal_ct / sub_ideal_ct)

    This preserves break-time handling (already baked into main line's
    plan_pieces) without needing a parallel break/working-min calc.
    """
    with get_conn() as conn:
        sub = _check_sub_belongs_to_line(sub_id, conn)
        cur = dict_cursor(conn)
        record_date = (
            datetime.strptime(date_str, "%Y-%m-%d").date()
            if date_str else date.today()
        )

        # Slot boundaries (labels/clock) from main line; we'll RESCALE
        # the plan column to this sub-machine's ideal_ct below.
        cur.execute("""
            SELECT shift_name, slot_label, start_time, end_time,
                   crosses_midnight, plan_pieces, slot_order
            FROM mes_hourly_slots
            WHERE line_id = %s
            ORDER BY shift_name, slot_order
        """, (sub["line_id"],))
        slots = [dict(r) for r in cur.fetchall()]

        # Main line's ideal_ct — needed to back out working-min from
        # plan_pieces so we can re-multiply by sub's ideal_ct.  Falls
        # back to 15 s if not configured (matches the column default).
        cur.execute("""
            SELECT COALESCE(ideal_cycle_time, 15.0) AS ideal_cycle_time
            FROM mes_plc_configs
            WHERE line_id = %s AND parent_plc_id IS NULL
            ORDER BY id LIMIT 1
        """, (sub["line_id"],))
        _main = cur.fetchone()
        main_ideal_ct = float(_main["ideal_cycle_time"]) if _main else 15.0

        # Main line's shift_plan (raw total, also rescaled below)
        cur.execute("""
            SELECT shift_name, total_plan
            FROM mes_shift_configs
            WHERE line_id = %s
        """, (sub["line_id"],))
        shift_plans_main = {r["shift_name"]: int(r["total_plan"] or 0)
                            for r in cur.fetchall()}

        # Combined machine: count the members' cycles; its target is the sum
        # of the members' targets (each rescaled by its own ideal CT).
        members = combined_members(cur, sub_id)
        member_rescale = None
        if members:
            cur.execute("SELECT ideal_cycle_time FROM mes_plc_configs WHERE id = ANY(%s)",
                        (members,))
            member_rescale = sum(
                (main_ideal_ct / float(r["ideal_cycle_time"]))
                if r["ideal_cycle_time"] and float(r["ideal_cycle_time"]) > 0 else 1.0
                for r in cur.fetchall())

        # Per-shift sub-machine cycles
        where  = "sub_plc_id = ANY(%s) AND record_date = %s"
        params = [members or [sub_id], record_date]
        if shift:
            where += " AND shift_name = %s"
            params.append(shift)

        cur.execute(f"""
            SELECT shift_name, ts_end, ct_seconds
            FROM mes_submachine_ct_log
            WHERE {where}
            ORDER BY ts_end
        """, params)
        cycle_rows = [dict(r) for r in cur.fetchall()]

    def _parse_t(v):
        if hasattr(v, "hour"):      # time/datetime
            return v.hour * 60 + v.minute
        if isinstance(v, str):
            h, m = v.split(":")[:2]
            return int(h) * 60 + int(m)
        return 0

    # Filter slots to active shift if specified
    active_shifts = {shift} if shift else {s["shift_name"] for s in slots}

    buckets = []
    # Sub-machine's own ideal CT — drives the per-slot target rescale.
    ideal_ct = float(sub["ideal_ct"]) if sub.get("ideal_ct") is not None else 0.0
    # Rescale factor: main_plan × (main_ideal_ct / sub_ideal_ct).
    # When sub is faster (smaller ideal_ct), factor > 1 → higher target.
    # When sub is slower (larger ideal_ct), factor < 1 → lower target.
    # Guard against zero/None sub-machine ideal_ct so we fall back to
    # main line's plan as-is (better than dividing by zero).
    rescale = (main_ideal_ct / ideal_ct) if ideal_ct > 0 else 1.0
    if member_rescale:
        rescale = member_rescale
    for s in slots:
        if s["shift_name"] not in active_shifts:
            continue
        ss = _parse_t(s["start_time"])
        se = _parse_t(s["end_time"])
        crosses = bool(s.get("crosses_midnight"))
        cnt  = 0
        ct_sum = 0.0
        for cy in cycle_rows:
            if cy["shift_name"] != s["shift_name"]:
                continue
            t = cy["ts_end"]
            t_min = t.hour * 60 + t.minute
            in_range = (
                (t_min >= ss or t_min < se) if crosses
                else (ss <= t_min < se)
            )
            if in_range:
                cnt     += 1
                ct_sum  += float(cy["ct_seconds"])
        avg_ct = round(ct_sum / cnt, 2) if cnt else 0.0
        sub_target = int(round((int(s["plan_pieces"] or 0)) * rescale))
        buckets.append({
            "slot_label":  s["slot_label"],
            "shift_name":  s["shift_name"],
            "target":      sub_target,
            "actual":      cnt,
            "avg_ct":      avg_ct,
        })

    total_target = sum(b["target"] for b in buckets)
    total_actual = sum(b["actual"] for b in buckets)

    # Rescale the shift_plan total too, otherwise the header total
    # (e.g. "shift plan 3720") still reflects main-line's count and
    # contradicts the per-slot rescaled targets below it.
    raw_shift_plan = (shift_plans_main.get(shift)
                      if shift else
                      sum(shift_plans_main.values()))
    shift_plan_rescaled = int(round(raw_shift_plan * rescale))

    return {
        "ideal_ct":     ideal_ct,
        "main_ideal_ct": main_ideal_ct,
        "buckets":      buckets,
        "total_target": total_target,
        "total_actual": total_actual,
        "shift_plan":   shift_plan_rescaled,
    }


# ── Cycle video (proxy to NF2 Flask per-cycle trim) ───────────────────
@router.get("/api/submachines/{sub_id}/cycle-video")
def cycle_video(
    sub_id:    int,
    cycle_seq: int = Query(..., description="cycle_seq from ct-history"),
    ng:        Optional[int] = Query(None,
                  description="1 = the Alarm row for this seq, 0 = the OK row. "
                              "Alarm and OK rows can share a cycle_seq, so the "
                              "caller says which dot was clicked."),
    token:     Optional[str] = Query(None,
                  description="JWT fallback for <video src=...>"),
    date_str:  Optional[str] = Query(None, alias="date",
                  description="YYYY-MM-DD record date of the cycle (2026-10-27): a past "
                              "shift's cycle_seq can repeat today's, so the OVER TARGET "
                              "popup names the shift it came from.  Omitted = latest."),
    shift:     Optional[str] = Query(None, description="shift of the cycle (with date)"),
    ts:        Optional[str] = Query(None, description="cycle end (ISO) of the exact row — needed "
                                     "when the cycle_seq repeats in the shift (2026-12-23)"),
    request:   Request = None,
):
    """
    Look up ts_start/ts_end for (sub_id, cycle_seq) in
    mes_submachine_ct_log, then ask the NF2 camera backend to trim the
    shift-long TS recording from that camera into a cycle-sized MP4.
    Range headers are forwarded so HTML5 seeking works.
    """
    # 2026-05-29 - Early return when CMS integration is disabled.
    if not CMS_INTEGRATION_ENABLED:
        raise HTTPException(404, "Video integration disabled (CMS standalone mode)")

    from auth import SECRET_KEY, ALGORITHM
    from jose import jwt as jose_jwt, JWTError as JoseJWTError

    # Accept JWT in header OR as ?token= (HTML5 video can't set headers).
    # 2026-05-18-r14 — Anonymous access allowed for wallboard kiosks
    # that never log in.  Validates iff token IS supplied, else skips.
    jwt_token = token
    if request:
        hdr = request.headers.get("authorization", "")
        if hdr.lower().startswith("bearer "):
            jwt_token = hdr[7:]
    if jwt_token:
        try:
            jose_jwt.decode(jwt_token, SECRET_KEY, algorithms=[ALGORITHM])
        except JoseJWTError:
            raise HTTPException(401, "Invalid or expired token")

    with get_conn() as conn:
        sub = _check_sub_belongs_to_line(sub_id, conn)
        cur = dict_cursor(conn)
        # Combined machine: the clicked number is the merged sequence — map it
        # back to the member's own row and serve that robot's clip.
        # 2026-10-28 — lines.get_cycle_video calls this function directly (combined
        # machine robots); arguments it leaves out arrive as FastAPI Query
        # objects, not None — treat anything that is not text as "not given".
        if not isinstance(date_str, str):
            date_str = None
        if not isinstance(shift, str):
            shift = None
        _rec = None
        if date_str:
            try:
                _rec = datetime.strptime(date_str[:10], "%Y-%m-%d").date()
            except ValueError:
                raise HTTPException(400, "date must be YYYY-MM-DD")
        _shift = (shift or "").strip() or None
        _mem = combined_members(cur, sub_id)
        if _mem:
            if _rec:
                _d = _rec
            else:
                cur.execute("""SELECT MAX(record_date) AS d FROM mes_submachine_ct_log
                                WHERE sub_plc_id = ANY(%s) AND record_date >= CURRENT_DATE - 1""",
                            (_mem,))
                _d = (cur.fetchone() or {}).get("d")
            _hit = (next((r for r in combined_cycles(cur, _mem, _d) if r["vseq"] == cycle_seq), None)
                    if _d else None)
            if not _hit:
                raise HTTPException(404, "Cycle not found")
            sub_id, cycle_seq, ng = _hit["sub_plc_id"], _hit["src_cycle_seq"], int(_hit["is_ng"])
            sub = _check_sub_belongs_to_line(sub_id, conn)
        # 2026-08-11 — an Alarm row and an OK row can carry the SAME cycle_seq
        # (the collector writes the Alarm with its own 60 s review window), and
        # this lookup only kept the later ts_end — so clicking one dot could
        # serve the other one's clip.  `ng` lets the caller name the row it
        # clicked; omitted, the old behaviour is preserved exactly.
        # 2026-12-23 — ?ts= names the exact row (a cycle_seq can repeat inside one shift)
        _ts_q = None
        if isinstance(ts, str) and ts.strip():
            try:
                _ts_q = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
                if _ts_q.tzinfo is None:
                    _ts_q = _ts_q.astimezone()
            except ValueError:
                _ts_q = None
        cur.execute("""
            SELECT ts_start, ts_end, COALESCE(is_ng, FALSE) AS is_ng, record_date, shift_name
            FROM mes_submachine_ct_log
            WHERE sub_plc_id = %s AND cycle_seq = %s
              AND (%s::int IS NULL OR COALESCE(is_ng, FALSE) = (%s::int = 1))
              AND (%s::date IS NULL OR record_date = %s::date)
              AND (%s::text IS NULL OR shift_name = %s::text)
              AND (%s::timestamptz IS NULL OR ts_end BETWEEN %s::timestamptz - interval '1 second'
                                                        AND %s::timestamptz + interval '1 second')
            ORDER BY CASE WHEN %s::timestamptz IS NULL THEN 0
                          ELSE abs(extract(epoch FROM (ts_end - %s::timestamptz))) END,
                     ts_end DESC
            LIMIT 1
        """, (sub_id, cycle_seq, ng, ng, _rec, _rec, _shift, _shift, _ts_q, _ts_q, _ts_q, _ts_q, _ts_q))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Cycle not found")
        ts_start = row["ts_start"]
        ts_end   = row["ts_end"]
        # 2026-08-11 — operator spec: an Alarm clip must show the Alarm AND the
        # cycle that follows it, as ONE continuous video ("ng + next ki clip ek
        # saath aaye").  Reviewing a reject is about what the machine did next,
        # and the Alarm's own window ends the instant the bit fired.  The next
        # row is found by TIME, not by cycle_seq — Alarm rows reuse the seq of
        # the OK cycle, so seq+1 is not reliably "the next one".
        _extended_to = None
        if row["is_ng"]:
            cur.execute("""
                SELECT ts_end FROM mes_submachine_ct_log
                WHERE sub_plc_id = %s AND record_date = %s AND ts_end > %s
                ORDER BY ts_end ASC LIMIT 1
            """, (sub_id, row["record_date"], ts_end))
            _nxt = cur.fetchone()
            if _nxt and _nxt["ts_end"] > ts_end:
                _extended_to = _nxt["ts_end"]
                ts_end = _nxt["ts_end"]
        # 2026-08-11 — ARCHIVE HIT: over-target and Alarm clips are rendered in
        # the background and kept on the video volume, so the common click is a
        # plain disk read instead of a 2.7 s transcode.  Checked before any CMS
        # work; a miss falls through to exactly the old path.
        try:
            from routers.clip_archive import find as _arch_find, serve as _arch_serve
            _hit = _arch_find("sub", sub_id, row["record_date"], cycle_seq,
                              bool(row["is_ng"]), shift=row.get("shift_name") or "",
                              ts=row.get("ts_end"), cur=cur)   # 2026-12-24: one connection per click
        except Exception:
            _hit = None
        if _hit:
            return _arch_serve(_hit, request)

        _win_s   = (ts_end - ts_start).total_seconds()
        _clipped_from = None
        if _CLIP_MAX_SECONDS > 0 and _win_s > _CLIP_MAX_SECONDS:
            _clipped_from = _win_s
            ts_start = ts_end - timedelta(seconds=_CLIP_MAX_SECONDS)
        plc_ip   = sub["plc_ip"]   # canonical link to NF2's plcs.json/bindings
        # 2026-09-24 — a machine with NO camera can never have a clip.  Without
        # nf2_camera_id the CMS falls back to plc_ip → its own plcs.json, which
        # does not list these PLCs, so every single request came back
        # "No PLC in plcs.json": 4,982 of them on 24-Sep, all from Loop Pipe-1/2
        # Squeezing Machine (192.168.36.50 / .30) and LP-2 Both Karakuri
        # (.31) — machines that simply have no camera installed.  Answer here
        # instead of hammering the CMS and burying its log in 404s.
        if not str(sub.get("nf2_camera_id") or "").strip():
            raise HTTPException(404, "No camera configured for this machine")

    # Forward Range header for seeking
    fwd_headers = {}
    if request is not None:
        rng = request.headers.get("range")
        if rng:
            fwd_headers["Range"] = rng

    # Use requests' params= so the "+" in tz offsets like "+05:30" gets
    # %-encoded properly. Hand-built f-strings were sending raw "+" which
    # Flask decoded back to a space → "Bad ISO timestamp" 400 errors.
    params = {
        "plc_ip":   plc_ip,
        "ts_start": ts_start.isoformat(),
        "ts_end":   ts_end.isoformat(),
    }
    nf2_cam = sub.get("nf2_camera_id")
    if nf2_cam:
        params["camera_id"] = nf2_cam
    upstream = f"{CYCLE_VIDEO_BASE_URL}/api/submachine/clip"
    try:
        r = requests.get(upstream, params=params,
                         headers=fwd_headers,
                         stream=True, timeout=_CLIP_PROXY_TIMEOUT)
    except Exception as exc:
        raise HTTPException(502, f"Upstream unreachable: {exc}")

    # 2026-08-10 — close the streamed upstream before raising; a stream=True
    # response abandoned mid-flight never returns its socket to the pool.
    if r.status_code >= 400:
        _detail, _code = f"Upstream: {r.text[:200]}", r.status_code
        try: r.close()
        except Exception: pass
        raise HTTPException(_code, _detail)

    resp_headers = {}
    for h in ("Content-Type", "Content-Length",
              "Content-Range", "Accept-Ranges"):
        if h in r.headers:
            resp_headers[h] = r.headers[h]
    resp_headers.setdefault("Accept-Ranges", "bytes")
    # 2026-05-18 — Force no-cache so different cycle_seq URLs never get
    # served the same blob from the browser cache.  Without this the
    # operator saw "same video for every cycle" because Chrome was
    # treating the underlying StreamingResponse as cacheable.
    resp_headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    if _extended_to:
        resp_headers["X-Clip-Includes-Next"] = "1"
    if _clipped_from:
        # Let the player say "31 min window, last 120 s" instead of silently
        # showing a shorter clip than the labelled cycle time.
        resp_headers["X-Clip-Truncated"] = f"{_clipped_from:.0f}"
        resp_headers["X-Clip-Duration"]  = f"{_CLIP_MAX_SECONDS:.0f}"
    resp_headers["Pragma"]        = "no-cache"

    # 2026-08-10 — this path DOES need stream=True (it relays the body), so
    # instead of dropping it we guarantee the upstream is closed when the
    # generator finishes OR the browser aborts mid-video (seek / modal close),
    # which is what left sockets stranded before.
    def _relay():
        try:
            for chunk in r.iter_content(chunk_size=64 * 1024):
                yield chunk
        finally:
            try: r.close()
            except Exception: pass

    return StreamingResponse(
        _relay(),
        status_code=r.status_code,
        media_type=resp_headers.get("Content-Type", "video/mp4"),
        headers=resp_headers,
    )


# ══════════════════════════════════════════════════════════════════════
# Semi-Auto data-log search (2026-05-14)
# ══════════════════════════════════════════════════════════════════════
# Every rising edge of a sub-machine's sa_fetch_bit (configured under
# Admin → Lines → Sub Machine → Semi-Auto section) writes one row into
# mes_submachine_data_log with the part_code + 1-N register values.
# This endpoint serves that history.  Filters: time range (from/to ISO)
# OR a date/shift pair OR partial part_code match.  Output: JSON list
# (default) or downloadable CSV when `format=csv`.

@router.get("/api/submachines/{sub_id}/data-log")
def submachine_data_log(
    sub_id:    int,
    from_:     Optional[str] = Query(None, alias="from",
                                description="ISO start timestamp (inclusive)"),
    to:        Optional[str] = Query(None,
                                description="ISO end timestamp (exclusive)"),
    date_str:  Optional[str] = Query(None, alias="date",
                                description="YYYY-MM-DD — alternative to from/to"),
    shift:     Optional[str] = Query(None,
                                description="A / B / C — filter by shift_name"),
    part_code: Optional[str] = Query(None,
                                description="Partial part-code match (ILIKE %code%)"),
    fmt:       str = Query("json", alias="format",
                                description="json | csv"),
    limit:     int = Query(2000, ge=1, le=20000),
    user=Depends(get_current_user),
):
    """List Semi-Auto data-capture rows for a sub-machine.

    Time filter precedence:
      1. from + to       — explicit range (any varying length the operator wants)
      2. date (+ shift)  — convenience filter for whole-shift queries
      3. neither         — last 24 h
    """
    with get_conn() as conn:
        sub = _check_sub_belongs_to_line(sub_id, conn)
        cur = dict_cursor(conn)
        # Pull the SA register names/scales so the response (and CSV
        # header) can use real human labels instead of "data_1..data_20".
        cur.execute("""
            SELECT machine_name, sa_register_names, sa_register_scales,
                   sa_data_addr, sa_data_len, sa_enabled
              FROM mes_plc_configs
             WHERE id = %s
        """, (sub_id,))
        cfg = cur.fetchone() or {}
        reg_names  = cfg.get("sa_register_names")  or []
        sa_data_len = int(cfg.get("sa_data_len") or 0)
        # Pad / trim names to length so CSV columns line up even when
        # admin only labelled some of the registers.
        names = []
        for i in range(sa_data_len):
            try:
                names.append(str(reg_names[i]) if reg_names[i] else f"data_{i+1}")
            except (IndexError, TypeError):
                names.append(f"data_{i+1}")

        where  = ["sub_plc_id = %s"]
        params = [sub_id]
        if from_ and to:
            where.append("ts_server >= %s AND ts_server < %s")
            params.extend([from_, to])
        elif from_:
            where.append("ts_server >= %s")
            params.append(from_)
        elif to:
            where.append("ts_server < %s")
            params.append(to)
        elif date_str:
            where.append("record_date = %s")
            params.append(date_str)
            if shift:
                where.append("shift_name = %s")
                params.append(shift.upper())
        else:
            # Default: last 24 hours
            where.append("ts_server >= NOW() - INTERVAL '24 hours'")
        if part_code:
            where.append("part_code ILIKE %s")
            params.append(f"%{part_code}%")

        cur.execute(f"""
            SELECT id, sub_plc_id, line_id, record_date, shift_name,
                   cycle_seq, ts_plc, ts_server, part_code,
                   model_number, model_name, data_values
              FROM mes_submachine_data_log
             WHERE {' AND '.join(where)}
             ORDER BY ts_server DESC
             LIMIT %s
        """, params + [limit])
        rows = cur.fetchall()

    # ---- CSV branch -------------------------------------------------
    if fmt.lower() == "csv":
        import csv as _csv
        from io import StringIO
        buf = StringIO()
        w = _csv.writer(buf)
        header = ["ts_server", "ts_plc", "shift", "cycle_seq",
                  "part_code", "model_number", "model_name"] + names
        w.writerow(header)
        for r in rows:
            dv = r.get("data_values") or []
            scaled_by_i = {}
            for i, item in enumerate(dv):
                try:
                    scaled_by_i[i] = item.get("scaled") if isinstance(item, dict) else None
                except Exception:
                    scaled_by_i[i] = None
            row_out = [
                r["ts_server"].isoformat() if r.get("ts_server") else "",
                r["ts_plc"].isoformat()    if r.get("ts_plc")    else "",
                r.get("shift_name") or "",
                r.get("cycle_seq") or "",
                r.get("part_code") or "",
                r.get("model_number") or "",
                r.get("model_name") or "",
            ] + [scaled_by_i.get(i, "") for i in range(sa_data_len)]
            w.writerow(row_out)
        sub_name = (cfg.get("machine_name") or f"sub{sub_id}").replace(" ", "_")
        fname = f"semi_auto_{sub_name}.csv"
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    # ---- JSON branch ------------------------------------------------
    return {
        "sub_id":      sub_id,
        "machine":     cfg.get("machine_name"),
        "register_names": names,
        "sa_data_len": sa_data_len,
        "count":       len(rows),
        "rows":        rows,
    }


"""
routers/lines.py
================
CRUD for mes_lines.
POST /api/lines/{id}/provision  → creates DB table + starts collector
POST /api/lines/{id}/stop       → stops collector process

Role-based access:
- admin: full CRUD
- department: read-only
- operator: read-only, only sees assigned lines
"""

import os
import re
import time
from datetime import datetime, date as _date, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, Response, JSONResponse
from pydantic import BaseModel
from typing import Optional, List

import requests
import psycopg2.errors
from psycopg2.extras import Json

from database import get_conn, dict_cursor

# Base URL of the "New folder 2" (NF2) camera/video backend.
# Override by setting env var CYCLE_VIDEO_BASE_URL, e.g.
#   CYCLE_VIDEO_BASE_URL=http://192.168.30.50:5555
# NF2's Flask runs on 5555 by default (see api_server.py app.run port=5555),
# so the default here MUST be 5555 — earlier this said 5000 which proxied
# to nothing and surfaced as "Upstream unreachable" / "exit status 400".
CYCLE_VIDEO_BASE_URL = os.environ.get(
    "CYCLE_VIDEO_BASE_URL", "http://127.0.0.1:5555"
).rstrip("/")
# 2026-05-29 - Allow MES to run standalone without CMS.  When
# CYCLE_VIDEO_BASE_URL is empty (or set to 'disabled' in .env),
# cycle-video endpoints return 404 immediately instead of hammering
# a dead CMS socket.  Frontend video buttons just show "not available".
CMS_INTEGRATION_ENABLED = bool(CYCLE_VIDEO_BASE_URL) and CYCLE_VIDEO_BASE_URL.lower() != "disabled"
from auth import get_current_user, get_current_user_optional, require_admin, FLOOR_SCOPED_ROLES
from provisioner import provision_line, stop_collector, set_stop_flag
from ddl_once import once
import maint_master

router = APIRouter(prefix="/api/lines", tags=["lines"])
# ── Which lines are actually PRODUCING right now ──────────────────────────
# 2026-08-03 — added for the Camera CMS.  The CMS was recording every bound
# camera 24/7: measured 31 continuous RTSP recorders while only 2 lines were
# running.  Those ~29 pointless streams competed with the ones that mattered,
# and the cameras/switch could not serve them all cleanly — so the useful
# recordings lost frames.  That is what operators saw as pixel break-up, and
# (once the recorder started stamping real arrival times) as a clip whose
# progress bar advanced while the picture sat frozen: the timeline was right,
# the frames were simply missing.
#
# The CMS polls this and records only cameras whose line has cycled recently,
# which cuts concurrent recorders to the handful that are actually needed.
# Cached briefly so a poll every minute costs nothing.
_PRODUCING_CACHE: dict = {"at": 0.0, "minutes": None, "lines": []}


@router.get("/producing")
# 2026-09-24 — cap raised 240 -> 1440 (24 h).  The CMS asks for
# VIDEO_ACTIVE_MINUTES, which was changed 45 -> 1440 on 21-Sep so breaks and
# shift gaps stop stopping cameras (the single-session cams hang when their
# recorder is killed and restarted).  240 made every one of those calls a 422,
# so the CMS never got a producing set and recorded ALL 127 cameras — which put
# every camera into each shift rotation and left ~72 of them hung on 24-Sep.
def lines_producing(minutes: int = Query(15, ge=1, le=1440),
                    user=Depends(get_current_user_optional)):
    """Lines with at least one cycle in the last `minutes`.

    Returns line_name (what the CMS camera bindings key on) plus line_code/id.
    Fail-soft by design: a line whose ct_log can't be read is treated as
    PRODUCING, so a query problem can never silently stop its recording."""
    import time as _t
    now = _t.time()
    if (_PRODUCING_CACHE["lines"] and _PRODUCING_CACHE["minutes"] == minutes
            and now - _PRODUCING_CACHE["at"] < 25):
        return {"minutes": minutes, "lines": _PRODUCING_CACHE["lines"],
                "cached": True}

    out = []
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, line_code, line_name, db_table_name FROM mes_lines "
                    "WHERE COALESCE(is_active, TRUE) AND COALESCE(db_table_name,'') <> ''")
        rows = cur.fetchall() or []
        for r in rows:
            tbl = f"{r['db_table_name']}_ct_log"
            try:
                cur.execute("SET LOCAL statement_timeout = '4s'")
                cur.execute(
                    f"SELECT 1 FROM {tbl} WHERE ts > NOW() - INTERVAL '%s minutes' LIMIT 1"
                    % int(minutes))
                producing = cur.fetchone() is not None
            except Exception:
                conn.rollback()
                producing = True          # unreadable -> keep its cameras recording
            if producing:
                out.append({"id": r["id"], "line_code": r["line_code"],
                            "line_name": r["line_name"]})
    _PRODUCING_CACHE.update({"at": now, "minutes": minutes, "lines": out})
    return {"minutes": minutes, "lines": out, "cached": False}




# ── Helper to check if a process is alive ────────────────────
def is_process_alive(pid: Optional[int]) -> bool:
    """Return True if the process with given PID exists."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)          # Signal 0 checks existence
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


# ── Schemas ────────────────────────────────────────────────────
class LineCreate(BaseModel):
    plant_id:      int
    line_code:     str
    line_name:     str
    description:   Optional[str] = None
    db_table_name: str            # e.g. "abc_dashboard"
    active_shifts: Optional[str] = "A,B"   # comma-separated shift names


class LineUpdate(BaseModel):
    line_name:     Optional[str]  = None
    description:   Optional[str]  = None
    is_active:     Optional[bool] = None
    db_table_name: Optional[str]  = None
    zone_id:       Optional[int]  = None    # ← assign to a zone
    active_shifts: Optional[str]  = None    # e.g. "A", "B", "A,B"
    # 2026-08-10 — line_code and plant_id are editable after creation.  The
    # admin panel used to lock all three of these the moment a line existed, so
    # a typo made during creation could only be fixed in SQL.  The panel now
    # unlocks them behind an explicit Edit button; these fields let that save
    # actually land.  db_table_name was already accepted here.
    line_code:     Optional[str]  = None
    plant_id:      Optional[int]  = None


class MachineCreate(BaseModel):
    machine_name:        str = ""     # ignored when machine_no is known: the name follows the number (16-Nov-2026)
    machine_no:          Optional[str] = None   # maintenance-master machine no.; None = keep the current one
    station_tag:         Optional[str] = None   # ST#1 / ST#2 when two stations share one machine no.
    plc_ip:              str
    plc_port:            int   = 5002
    protocol:            str   = "MC4E"
    ok_bit_address:      str   = "L108"
    ng_bit_address:      str   = "L109"
    status_address:      str   = "D6005"
    model_address:       str   = "D6048"
    sensor_ok_address:   Optional[str]   = None
    process_seq_address: Optional[str]   = None
    override_address:    Optional[str]   = None
    ideal_cycle_time:    float = 15.0
    max_allowed_cycle:   float = 16.0
    ok_ng_pulse_min_gap: float = 0.5
    # ── Counting mode (Main PLC only) ────────────────────────────
    # 2026-05-29 - 'bit' (default, L108/L109 rising edges) or
    # 'register' (poll D-register value, increment = +N OK/NG).
    count_mode:          Optional[str] = "register"   # 16-Nov-2026: every machine counts from registers
    ok_data_register:    Optional[str] = None
    ng_data_register:    Optional[str] = None
    # 2026-05-30 — per-machine bit address that pulses ON (~2s) at shift
    # end.  Rising edge → archive closing OK/NG, then registers reset to 0.
    # NULL = no auto-reset (machine keeps current behaviour → zero regression).
    shift_reset_bit:     Optional[str] = None
    # ── Sub-machine support (optional) ───────────────────────────
    # Set parent_plc_id to make this row a sub-machine of an existing
    # main PLC on the same line. nf2_camera_id pins which CMS camera
    # owns this sub's video — admin sets it once per sub-machine and
    # NF2 auto-detects via /api/sub-cameras (no JSON editing).
    parent_plc_id:       Optional[int] = None
    nf2_camera_id:       Optional[str] = None
    # ── Display-only sequence number (M-1, M-2 …) ────────────────
    # Admin-assigned label that drives the big "M-N" badge on the
    # Dashboard sub-machine tiles.  Pure UX — has no effect on
    # cycle counting, polling order, or DB joins.  NULL is fine.
    machine_seq:         Optional[int] = None
    # ── Semi-Auto data capture (optional, sub-machine only) ──────
    # 2026-05-14 — when sa_enabled = True on a sub-machine, the
    # collector polls `sa_fetch_bit` (e.g. M5700) in parallel with
    # the cycle bit.  Every rising edge fires three parallel reads:
    #   • Part code  (sa_part_code_addr, sa_part_code_len) — byte-
    #     reversed ASCII, same encoding as the main-line D5004 read.
    #   • Data block (sa_data_addr, sa_data_len)            — N raw
    #     integer values; each gets a label (sa_register_names[i])
    #     and a scale (sa_register_scales[i]) for display.
    #   • PLC time   (sa_time_addr, sa_time_len)            — optional,
    #     falls back to server clock when blank.
    # Result is one row in mes_submachine_data_log per cycle.  Video
    # clip extraction by CMS still fires on the cycle bit — unrelated
    # to this path.
    sa_enabled:          bool          = False
    sa_fetch_bit:        Optional[str] = None         # e.g. "M5700"
    sa_part_code_addr:   Optional[str] = None         # e.g. "D530"
    sa_part_code_len:    Optional[int] = None         # e.g. 13
    sa_data_addr:        Optional[str] = None         # e.g. "D5801"
    sa_data_len:         Optional[int] = None         # e.g. 20
    sa_time_addr:        Optional[str] = None         # e.g. "D1600"
    sa_time_len:         Optional[int] = None         # e.g. 6
    sa_register_names:   Optional[List[str]]   = None # ["Torque 1", ...]
    sa_register_scales:  Optional[List[float]] = None # [0.01, 1.0, ...]
    # ── Shift-wise capture (2026-08-06) ─────────────────────────
    # Same protocol the other machines already use: read the block off a
    # D-bit, then hand the PLC an L-bit so it clears itself before the
    # next shift.  Both optional — blank keeps the per-cycle behaviour.
    sa_shift_data_bit:   Optional[str] = None         # e.g. "D5300"
    sa_shift_reset_bit:  Optional[str] = None         # e.g. "L150"
    # ── Semi-Auto verdict → Final NG trace (2026-08-19, SEAT SLIDER) ──
    # On the Semi-Auto: which captured data register holds the station
    # verdict, and the two values that mean OK and NG.  On Final Inspection:
    # the bit to pulse when a part that was NG at Semi-Auto arrives.
    # All blank/NULL by default = feature off, so no line changes behaviour
    # until an admin fills these in.
    # 2026-08-24 — operator moved the Semi-Auto verdict from "one register
    # holding 1/2" to two plain bits: whichever is ON is the verdict.  The
    # older register fields stay in the model so existing rows keep loading.
    sa_ok_bit:           Optional[str] = None         # e.g. "M5701"
    sa_ng_bit:           Optional[str] = None         # e.g. "M5702"
    sa_ng_trigger_bit:   Optional[str] = None         # NG-side read trigger, e.g. "M5703"
    sa_result_register:  Optional[str] = None         # legacy
    sa_result_ok_value:  Optional[int] = None         # legacy
    sa_result_ng_value:  Optional[int] = None         # legacy
    fi_sa_ng_bit:        Optional[str] = None         # e.g. "M5800"
    fi_sa_ng_bit_hold_sec: Optional[float] = None     # default 2.0 s pulse
    fi_fetch_bit:        Optional[str] = None         # Final compare-fetch bit (SA-NG reject timing)
    # ── Bottleneck flag ─────────────────────────────────────────
    # Admin checkbox.  When True, Dashboard tile + SubmachineFullscreen
    # header surface a "BOTTLENECK" badge so the floor team knows this
    # is the constraining station on the line.  Pure UX — no effect on
    # collector logic, counting, or extraction.
    is_bottleneck:       bool          = False
    # ── Seat-Slider load-cell NG traceability (2026-07-16) ──────────
    # Opt-in per machine (blank = feature off).  Semi-Auto: lc_result_reg
    # holds the PLC's load-cell verdict (1=OK, 2=NG); lc_value_reg the actual
    # weight (logged with the NG barcode).  Final: qr_reg = the scanned QR
    # register; reject_bit = the bit the collector pulses ON 5s when the QR
    # matches an unresolved NG in mes_seatslider_ng.
    lc_result_reg:       Optional[str]  = None   # semi-auto: 1=OK / 2=NG
    lc_value_reg:        Optional[str]  = None   # semi-auto: weight register
    qr_reg:              Optional[str]  = None   # final: QR data register
    reject_bit:          Optional[str]  = None   # final: 5s-ON reject bit


class DashboardPlcSet(BaseModel):
    plc_id: Optional[int] = None


class PlanningUpdate(BaseModel):
    ideal_ct:        float
    planned_takt:    Optional[float] = None      # seconds (customer demand target)
    energy_per_part: Optional[float] = None      # kWh per part (admin-entered)
    recalculate:     bool = True


# ── Machine Monitoring Config schemas ─────────────────────────
class DataRegisterItem(BaseModel):
    register:      str            # e.g. "D100"
    label:         str            # human label e.g. "Torque Value"
    desired_value: Optional[float] = None   # expected/threshold value

class LoadcellItem(BaseModel):
    register:   str               # e.g. "D200"
    label:      str               # e.g. "Loadcell 1"
    min_value:  Optional[float] = None
    max_value:  Optional[float] = None

class MachineMonitorConfig(BaseModel):
    plc_id:              int
    polling_bit:         str                        # e.g. "M99"
    has_data_registers:  bool          = False
    data_registers:      list[DataRegisterItem] = []
    has_loadcell:        bool          = False
    loadcell_registers:  list[LoadcellItem]     = []


# ── Helper to check operator access ────────────────────────────
def _check_operator_access(user, line_id: int, conn) -> None:
    """Raise 403 if user is operator and not assigned to line.
    `user` may be None when the endpoint accepts anonymous (Fullscreen TV)
    callers — anonymous reads are allowed."""
    if not user:
        return
    if user["role"] == "operator":
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM mes_operator_lines WHERE admin_id = %s AND line_id = %s",
                    (user["id"], line_id))
        if not cur.fetchone():
            raise HTTPException(403, "Not authorized to access this line")


# ============================================================
# STATIC ROUTES - NO PATH PARAMETERS (MUST COME FIRST)
# ============================================================

@router.get("/part-search")
def part_search(
    code:      str = Query(..., min_length=1, description="Part code (partial match)"),
    line_id:   Optional[int] = Query(None, description="Filter to specific line"),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD start (default: 7 days ago)"),
    date_to:   Optional[str] = Query(None, description="YYYY-MM-DD end (default: today)"),
    user=Depends(get_current_user),
):
    """
    Search ct_log tables for cycles matching a part_code.
    Returns manufacturing data for each matching cycle: date, shift, zone,
    line, machine model, cycle time, ok/ng status, ideal CT, and identifiers
    needed to play the cycle video.
    """
    from datetime import timedelta as _td

    today = datetime.now().strftime("%Y-%m-%d")
    d_from = date_from or (datetime.now() - _td(days=7)).strftime("%Y-%m-%d")
    d_to   = date_to   or today

    with get_conn() as conn:
        cur = dict_cursor(conn)

        # Get lines to search (all provisioned lines, or one specific)
        if line_id:
            cur.execute(
                "SELECT l.id, l.line_name, l.db_table_name, l.zone_id, "
                "l.ideal_cycle_time, z.zone_name "
                "FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id "
                "WHERE l.id = %s",
                (line_id,),
            )
        else:
            cur.execute(
                "SELECT l.id, l.line_name, l.db_table_name, l.zone_id, "
                "l.ideal_cycle_time, z.zone_name "
                "FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id "
                "WHERE l.db_table_name IS NOT NULL AND l.db_table_name != ''"
            )
        lines_to_search = cur.fetchall()

        results = []
        search_q = f"%{code}%"
        searched_tables = set()   # avoid double-searching same table (multiple lines can share one)

        for ln in lines_to_search:
            tbl_log = ln["db_table_name"] + "_ct_log"
            if tbl_log in searched_tables:
                continue
            searched_tables.add(tbl_log)
            # Check table exists
            cur.execute("SELECT to_regclass(%s) AS exists", (tbl_log,))
            if not cur.fetchone()["exists"]:
                continue
            # Check part_code column exists
            cur.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_name = %s AND column_name = 'part_code'
            """, (tbl_log,))
            if not cur.fetchone():
                continue

            # Check is_ng column
            cur.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_name = %s AND column_name = 'is_ng'
            """, (tbl_log,))
            has_ng = cur.fetchone() is not None

            cols = "ts, record_date, shift_name, ct_value, cycle_seq, part_code"
            if has_ng:
                cols += ", is_ng"

            cur.execute(
                f"SELECT {cols} FROM {tbl_log} "
                f"WHERE part_code ILIKE %s AND record_date BETWEEN %s AND %s "
                f"ORDER BY ts DESC LIMIT 200",
                (search_q, d_from, d_to),
            )
            rows = cur.fetchall()

            ideal_ct = float(ln.get("ideal_cycle_time") or 15)
            zone_name = ln.get("zone_name") or "—"

            for r in rows:
                results.append({
                    "part_code":    r["part_code"] or "",
                    "record_date":  str(r["record_date"]),
                    "shift_name":   r["shift_name"],
                    "ts":           r["ts"].isoformat() if r["ts"] else None,
                    # Keep raw datetime for downstream sub-process window
                    # enrichment; stripped before return.
                    "_ts_dt":       r["ts"],
                    "ct_value":     float(r["ct_value"]),
                    "cycle_seq":    r["cycle_seq"],
                    "is_ng":        bool(r.get("is_ng")) if has_ng else False,
                    "line_id":      ln["id"],
                    "line_name":    ln["line_name"],
                    "zone_name":    zone_name,
                    "ideal_ct":     ideal_ct,
                })

        # 2026-05-18 — ENRICH each main-cycle result with every other
        # process that ran for THIS part.  Sub-machines don't carry a
        # part_code (only the main station scans), so we tie them to
        # the main cycle by overlapping their [ts_start, ts_end]
        # window with [main.ts_start, main.ts_end].  Same window also
        # pulls poka-yoke failure events + Semi-Auto data captures.
        #
        # Net result: one row in Historical → expandable detail showing
        # exactly which sub-machine cycles ran for this part, what
        # PYs fired during it, and what SA captures got recorded.
        #
        # To avoid N+1 queries we batch each enrichment per line:
        # collect all main cycle windows for the line, then one SELECT
        # per sub-machine / py / SA table.
        if results:
            from datetime import timedelta as _td2
            # Group results by line for batched queries
            by_line = {}
            for r in results:
                if r["_ts_dt"]:
                    by_line.setdefault(r["line_id"], []).append(r)

            for line_id_e, line_rows in by_line.items():
                # Build the window for THIS part on this line.  We
                # approximate the per-cycle window as
                #   start = prev_cycle.ts (or this.ts - ideal_ct)
                #   end   = this.ts
                # That's the actual time interval during which the
                # part was being worked on.
                # Normalise main ts to naive before any datetime math so
                # subtractions don't trip on tzinfo mismatches.
                def _naive_dt(dt):
                    if dt is None: return None
                    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt

                # 2026-05-18 — Windowing fix (v2).
                # Sub-machines are UPSTREAM stations — they run BEFORE
                # the main station scans the part.  So the right
                # window is from the PREVIOUS main cycle (regardless
                # of part_code) to THIS main cycle.  Query ct_log
                # once per main cycle to find that previous ts, then
                # use [prev_ts, this_ts] as the window.  This way
                # every sub-cycle that ran for this specific part
                # appears in its row.
                #
                # Capped to 10 min just in case the previous cycle is
                # far back (idle / breakdown gap) — we don't want to
                # pull in unrelated activity from before a long stop.
                windows = []
                for r in line_rows:
                    end_dt = _naive_dt(r["_ts_dt"])
                    if end_dt is None:
                        continue
                    # Find the previous cycle in the same ct_log table
                    tbl_log = next((l["db_table_name"] + "_ct_log"
                                    for l in lines_to_search
                                    if l["id"] == line_id_e), None)
                    prev_ts = None
                    if tbl_log:
                        try:
                            cur.execute(
                                f"SELECT ts FROM {tbl_log} "
                                f"WHERE ts < %s "
                                f"ORDER BY ts DESC LIMIT 1",
                                (r["_ts_dt"],)
                            )
                            row = cur.fetchone()
                            if row and row.get("ts"):
                                prev_ts = _naive_dt(row["ts"])
                        except Exception:
                            pass
                    # Window must be wide enough to catch the
                    # ENTIRE upstream sequence of sub-machine cycles
                    # that processed this part before it reached the
                    # main station.  Floor at 2 min so 5-7 upstream
                    # stations (each ~15-30 s) all appear; ceil at
                    # 10 min so a long idle gap doesn't pull in noise.
                    UPSTREAM_FLOOR_SEC = 120.0    # 2 min
                    span_cap = 600.0
                    if prev_ts and end_dt > prev_ts:
                        delta = (end_dt - prev_ts).total_seconds()
                    else:
                        delta = UPSTREAM_FLOOR_SEC
                    delta = min(max(delta, UPSTREAM_FLOOR_SEC), span_cap)
                    start_dt = end_dt - _td2(seconds=delta)
                    windows.append((r, start_dt, end_dt))
                if not windows:
                    continue

                overall_start = min(w[1] for w in windows)
                overall_end   = max(w[2] for w in windows)

                # (a) Sub-machine cycles for THIS line in the window
                try:
                    cur.execute("""
                        SELECT scl.sub_plc_id, scl.cycle_seq, scl.ts_start,
                               scl.ts_end, scl.ct_seconds, scl.shift_name,
                               pc.machine_name, pc.machine_seq
                        FROM mes_submachine_ct_log scl
                        LEFT JOIN mes_plc_configs pc ON pc.id = scl.sub_plc_id
                        WHERE scl.line_id = %s
                          AND scl.ts_end >= %s
                          AND scl.ts_start <= %s
                        ORDER BY scl.ts_end
                    """, (line_id_e, overall_start, overall_end))
                    sub_rows = cur.fetchall()
                except Exception:
                    sub_rows = []

                # (b) Poka-yoke events for THIS line in the window
                try:
                    cur.execute("""
                        SELECT detected_at, rule_type, alert_level,
                               plc_value, context_json
                        FROM mes_poka_yoke_events
                        WHERE line_id = %s
                          AND detected_at >= %s
                          AND detected_at <= %s
                        ORDER BY detected_at
                    """, (line_id_e, overall_start, overall_end))
                    py_rows = cur.fetchall()
                except Exception:
                    py_rows = []

                # (c) Semi-Auto data captures in the window
                try:
                    cur.execute("""
                        SELECT sd.sub_plc_id, sd.ts_plc, sd.part_code,
                               sd.values_json, sd.shift_name,
                               pc.machine_name, pc.sa_register_names,
                               pc.sa_register_scales
                        FROM mes_submachine_data_log sd
                        LEFT JOIN mes_plc_configs pc ON pc.id = sd.sub_plc_id
                        WHERE sd.line_id = %s
                          AND sd.ts_plc >= %s
                          AND sd.ts_plc <= %s
                        ORDER BY sd.ts_plc
                    """, (line_id_e, overall_start, overall_end))
                    sa_rows = cur.fetchall()
                except Exception:
                    sa_rows = []

                # Bucket each enrichment row into the cycle window it
                # falls inside (closest matching main cycle).
                #
                # Some tables store ts as TIMESTAMP (naive) and others as
                # TIMESTAMPTZ (aware) — psycopg2 surfaces these as datetime
                # objects with / without tzinfo, and Python refuses to
                # compare across the two.  We normalise EVERY datetime
                # to naive (local-wall-clock) before window checks so the
                # comparison never explodes.  Production runs in IST so
                # stripping tzinfo doesn't lose semantic meaning.
                def _naive(dt):
                    if dt is None:
                        return None
                    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt

                for r, w_start, w_end in windows:
                    r["sub_cycles"] = []
                    r["py_events"]  = []
                    r["sa_data"]    = []
                    ws = _naive(w_start)
                    we = _naive(w_end)

                    for s in sub_rows:
                        ts = _naive(s.get("ts_end") or s.get("ts_start"))
                        if not ts: continue
                        if ws <= ts <= we:
                            r["sub_cycles"].append({
                                "machine_name": s.get("machine_name") or "—",
                                "machine_seq":  s.get("machine_seq"),
                                "cycle_seq":    s.get("cycle_seq"),
                                "ts_start":     s["ts_start"].isoformat() if s.get("ts_start") else None,
                                "ts_end":       s["ts_end"].isoformat()   if s.get("ts_end")   else None,
                                "ct_seconds":   float(s["ct_seconds"]) if s.get("ct_seconds") is not None else 0.0,
                            })

                    import json as _json_pe
                    for p in py_rows:
                        ts = _naive(p.get("detected_at"))
                        if not ts: continue
                        if ws <= ts <= we:
                            ctx = {}
                            raw = p.get("context_json")
                            if raw:
                                try: ctx = _json_pe.loads(raw) if isinstance(raw, str) else raw
                                except Exception: ctx = {}
                            r["py_events"].append({
                                "detected_at": p["detected_at"].isoformat(),
                                "py_no":       ctx.get("py_no", ""),
                                "py_name":     ctx.get("py_name", "") or ctx.get("py_no", ""),
                                "actual":      ctx.get("actual", ""),
                                "expected":    ctx.get("expected", ""),
                                "alert_level": p.get("alert_level") or "WARNING",
                                "rule_type":   p.get("rule_type") or "",
                            })

                    for s in sa_rows:
                        ts = _naive(s.get("ts_plc"))
                        if not ts: continue
                        if ws <= ts <= we:
                            vals = s.get("values_json") or []
                            if isinstance(vals, str):
                                try: vals = _json_pe.loads(vals)
                                except Exception: vals = []
                            names = s.get("sa_register_names") or []
                            if isinstance(names, str):
                                try: names = _json_pe.loads(names)
                                except Exception: names = []
                            r["sa_data"].append({
                                "machine_name": s.get("machine_name") or "—",
                                "ts_plc":       s["ts_plc"].isoformat(),
                                "part_code":    (s.get("part_code") or "").strip().rstrip(":"),
                                "values":       vals,
                                "register_names": names,
                            })

        # Strip internal datetime + sort by ts DESC
        for r in results:
            r.pop("_ts_dt", None)
        results.sort(key=lambda x: x.get("ts") or "", reverse=True)

        # Audit-trail: who searched for which part-code
        try:
            conn.cursor().execute("""
                INSERT INTO mes_audit_log (action, entity_type, entity_id, details,
                                           user_id, username)
                VALUES ('PART_SEARCHED', 'part', %s, %s, %s, %s)
            """, (line_id,
                  f"code='{code}' from={d_from} to={d_to} hits={len(results)}",
                  user.get("id"), user.get("username")))
        except Exception as _se:
            print(f"[AUDIT] part-search write failed: {_se}")

        return results[:200]


# ─────────────────────────────────────────────────────────────────────
# SHIFT COUNT RECONCILIATION  (2026-06-18)
# ─────────────────────────────────────────────────────────────────────
# The hourly bucket columns (hour_*_ok / _ng / _actual) are incremented
# per-cycle by the collector and PERMANENTLY lose counts whenever a DB
# write stalls (measured ~29 cycles/shift undercount vs the PLC register;
# one shift lost 195).  The PLC OK/NG register (ok_count / ng_count) is
# self-healing — it re-reads the PLC's cumulative counter — so it is the
# authoritative production count.  ct_log (per-cycle event rows) is far
# more complete than the buckets but still drifts a little.
#
# This reconciles, AT READ TIME (no DB writes, collector untouched), the
# per-slot ok/ng for a COMPLETED shift: rebuild each slot from ct_log
# timestamps, then scale so the grand total equals the register.  Result:
# the slot table's Total == the top KPI register == the truth.
#
# Pure compute-on-read; completed shifts are immutable so the result is
# cached.  Any failure → return None and the caller keeps the raw stored
# buckets (zero regression).
_RECON_CACHE = {}            # (line_id, date_str, shift) -> {prefix: {...}} | None


def _recon_distribute(raw, target):
    """Integer-split `target` across len(raw) slots, proportional to `raw`
    (largest-remainder), guaranteeing the result sums to exactly `target`.
    Even spread fallback when `raw` is all-zero."""
    n = len(raw)
    target = int(round(target))
    if n == 0:
        return []
    if target <= 0:
        return [0] * n
    s = sum(raw)
    if s <= 0:
        base = target // n
        out = [base] * n
        for i in range(target - base * n):
            out[i] += 1
        return out
    exact = [target * x / s for x in raw]
    floor = [int(x) for x in exact]
    rem = max(0, min(target - sum(floor), n))
    order = sorted(range(n), key=lambda i: exact[i] - floor[i], reverse=True)
    for i in range(rem):
        floor[order[i]] += 1
    return floor


def _reconcile_shift_slots(conn, line_id, table, data, date, shift_name):
    """Return {db_column_prefix: {"ok","ng","actual"}} reconciled to the PLC
    register for a COMPLETED shift, or None to leave the raw buckets alone."""
    if not data.get("is_shift_completed"):
        return None                       # live shift still moving — don't touch
    reg_ok = int(data.get("ok_count") or 0)
    reg_ng = int(data.get("ng_count") or 0)
    if reg_ok + reg_ng <= 0:
        return None                       # near-empty / test shift
    ckey = (line_id, str(date), shift_name)
    if ckey in _RECON_CACHE:
        return _RECON_CACHE[ckey]

    c2 = dict_cursor(conn)
    c2.execute(
        "SELECT slot_label, db_column_prefix, start_time, end_time "
        "FROM mes_hourly_slots WHERE line_id = %s AND shift_name = %s "
        "ORDER BY slot_order",
        (line_id, shift_name))
    slots = c2.fetchall() or []
    if not slots:
        return None

    c2.execute(
        f"SELECT ts, COALESCE(is_ng, false) AS is_ng "
        f"FROM {table}_ct_log WHERE record_date = %s AND shift_name = %s",
        (date, shift_name))
    rows = c2.fetchall() or []
    ct = len(rows)
    reg_tot = reg_ok + reg_ng
    # CORRUPTION GUARD — if the ct_log row-count is wildly off the register
    # (massive dup rows or a garbage/near-empty shift), don't trust its
    # distribution; keep the raw stored buckets instead.
    if ct > reg_tot * 1.2 or ct < reg_tot * 0.5:
        _RECON_CACHE[ckey] = None
        return None

    prefixes = [s["db_column_prefix"] for s in slots]
    acc = {p: {"ok": 0, "ng": 0} for p in prefixes}

    def _slot_of(ts):
        tt = ts.time()
        for s in slots:
            st, en = s["start_time"], s["end_time"]
            if st is None or en is None:
                continue
            if st <= en:
                if st <= tt < en:
                    return s["db_column_prefix"]
            else:                          # window wraps past midnight
                if tt >= st or tt < en:
                    return s["db_column_prefix"]
        return None

    for r in rows:
        p = _slot_of(r["ts"])
        if p:
            acc[p]["ng" if r["is_ng"] else "ok"] += 1

    rok = _recon_distribute([acc[p]["ok"] for p in prefixes], reg_ok)
    rng = _recon_distribute([acc[p]["ng"] for p in prefixes], reg_ng)
    out = {}
    for i, p in enumerate(prefixes):
        out[p] = {"ok": rok[i], "ng": rng[i], "actual": rok[i] + rng[i]}
    _RECON_CACHE[ckey] = out
    return out


@router.get("/part-trace")
def part_trace(code: str = Query(..., min_length=1, description="Exact part code"),
               user=Depends(get_current_user)):
    """Full traceability dossier for ONE part code, aggregated across every
    line: a summary (runs, OK/NG counts, stations, first/last seen, whether it
    was rejected at Final), the Semi-Auto / Final OK-NG verdicts, the load /
    force values captured, and every cycle run with its video handle.  Exact
    match — the caller passes a full serial (partial browse is /part-search)."""
    code = code.strip()
    with get_conn() as conn:
        cur = dict_cursor(conn)

        # 1) Quality verdicts — Semi-Auto + Final OK/NG + reject-bit written.
        quality = []
        try:
            cur.execute("""
                SELECT station, result, bit_written, raw_value, cycle_seq,
                       line_id, line_name, machine_name, shift_name,
                       to_char(ts,'YYYY-MM-DD HH24:MI:SS') AS ts,
                       to_char(record_date,'YYYY-MM-DD') AS record_date
                  FROM mes_sa_fi_quality_log
                 WHERE part_code = %s
                 ORDER BY ts
            """, (code,))
            quality = [dict(r) for r in cur.fetchall()]
        except Exception:
            conn.rollback()

        # 2) Load / data captures (Semi-Auto data log) — the register values.
        loads = []
        try:
            cur.execute("""
                SELECT d.sub_plc_id, p.machine_name, d.model_name, d.shift_name,
                       to_char(COALESCE(d.ts_plc, d.ts_server),
                               'YYYY-MM-DD HH24:MI:SS') AS ts,
                       d.data_values
                  FROM mes_submachine_data_log d
                  LEFT JOIN mes_plc_configs p ON p.id = d.sub_plc_id
                 WHERE d.part_code = %s
                 ORDER BY COALESCE(d.ts_plc, d.ts_server)
            """, (code,))
            for r in cur.fetchall():
                d = dict(r)
                d["machine_name"] = d.get("machine_name") or f"sub {d.get('sub_plc_id')}"
                loads.append(d)
        except Exception:
            conn.rollback()

        # 3) Every cycle run — main-line ct_logs (with video handle) + sub-machine ct_log.
        runs = []
        cur.execute("SELECT id, line_name, db_table_name FROM mes_lines "
                    "WHERE db_table_name IS NOT NULL AND db_table_name <> ''")
        seen = set()
        for ln in cur.fetchall():
            tbl = ln["db_table_name"] + "_ct_log"
            if tbl in seen:
                continue
            seen.add(tbl)
            cur.execute("SELECT to_regclass(%s) AS e", (tbl,))
            if not cur.fetchone()["e"]:
                continue
            cur.execute("SELECT 1 FROM information_schema.columns "
                        "WHERE table_name=%s AND column_name='is_ng'", (tbl,))
            ngcol = "is_ng" if cur.fetchone() else "FALSE AS is_ng"
            try:
                cur.execute(f"""
                    SELECT to_char(ts,'YYYY-MM-DD HH24:MI:SS') AS ts,
                           to_char(record_date,'YYYY-MM-DD') AS record_date,
                           shift_name, ct_value, cycle_seq, {ngcol}
                      FROM {tbl}
                     WHERE part_code = %s
                     ORDER BY ts LIMIT 500
                """, (code,))
                for r in cur.fetchall():
                    d = dict(r)
                    runs.append({
                        "kind": "FINAL", "station": ln["line_name"],
                        "line_id": ln["id"], "ts": d["ts"],
                        "record_date": d["record_date"], "shift_name": d["shift_name"],
                        "ct_value": float(d["ct_value"]) if d["ct_value"] is not None else None,
                        "cycle_seq": d["cycle_seq"], "is_ng": bool(d.get("is_ng")),
                        "has_video": d["cycle_seq"] is not None,
                    })
            except Exception:
                conn.rollback()
        # sub-machine ct_log (auxiliary stations)
        try:
            cur.execute("""
                SELECT s.sub_plc_id, p.machine_name, s.line_id,
                       to_char(COALESCE(s.ts_end, s.ts_start),
                               'YYYY-MM-DD HH24:MI:SS') AS ts,
                       to_char(s.record_date,'YYYY-MM-DD') AS record_date,
                       s.shift_name, s.ct_seconds, s.cycle_seq, s.is_ng
                  FROM mes_submachine_ct_log s
                  LEFT JOIN mes_plc_configs p ON p.id = s.sub_plc_id
                 WHERE s.part_code = %s
                 ORDER BY COALESCE(s.ts_end, s.ts_start) LIMIT 500
            """, (code,))
            for r in cur.fetchall():
                d = dict(r)
                runs.append({
                    "kind": "SUB",
                    "station": d.get("machine_name") or f"sub {d['sub_plc_id']}",
                    "line_id": d["line_id"], "ts": d["ts"],
                    "record_date": d["record_date"], "shift_name": d["shift_name"],
                    "ct_value": float(d["ct_seconds"]) if d["ct_seconds"] is not None else None,
                    "cycle_seq": d["cycle_seq"], "is_ng": bool(d.get("is_ng")),
                    "has_video": False,
                })
        except Exception:
            conn.rollback()

        runs.sort(key=lambda r: r["ts"] or "")

        # 4) Remarks / NG notes for this part.
        remarks = []
        for _tbl, _txtcol in (("mes_ng_remarks", "remark"),
                              ("mes_cycle_comments", "comment")):
            try:
                cur.execute("SELECT to_regclass(%s) AS e", (_tbl,))
                if not cur.fetchone()["e"]:
                    continue
                cur.execute(f"""
                    SELECT to_char(created_at,'YYYY-MM-DD HH24:MI:SS') AS ts,
                           {_txtcol} AS text
                      FROM {_tbl} WHERE part_code = %s
                     ORDER BY created_at LIMIT 100
                """, (code,))
                for r in cur.fetchall():
                    if (r.get("text") or "").strip():
                        remarks.append({"ts": r["ts"], "text": r["text"], "src": _tbl})
            except Exception:
                conn.rollback()

        # 5) Summary rollup.
        semi_ok  = sum(1 for q in quality if q["station"] == "SEMI"  and q["result"] == "OK")
        semi_ng  = sum(1 for q in quality if q["station"] == "SEMI"  and q["result"] == "NG")
        final_ng = sum(1 for q in quality if q["station"] == "FINAL" and q["result"] == "NG")
        rejected = any(q["station"] == "FINAL" and q.get("bit_written") for q in quality)
        run_ng   = sum(1 for r in runs if r["is_ng"])
        all_ts   = [r["ts"] for r in runs if r["ts"]] + [q["ts"] for q in quality if q["ts"]]
        summary = {
            "part_code":  code,
            "total_runs": len(runs),
            "stations":   sorted({r["station"] for r in runs}),
            "semi_ok":    semi_ok,
            "semi_ng":    semi_ng,
            "final_ng":   final_ng,
            "run_ng":     run_ng,
            "rejected_at_final": rejected,
            "first_seen": min(all_ts) if all_ts else None,
            "last_seen":  max(all_ts) if all_ts else None,
            "found":      bool(quality or loads or runs),
        }
        return {"summary": summary, "quality": quality, "loads": loads,
                "runs": runs, "remarks": remarks}


@router.get("/historical")
def get_historical_data(
    line_id: int = Query(..., description="Line ID"),
    date: str = Query(..., description="Date in YYYY-MM-DD format"),
    shift_name: str = Query(..., description="Shift name (A or B)"),
    hour_slot: Optional[str] = Query(None, description="Specific hour slot"),
    user=Depends(get_current_user)
):
    """Retrieve historical shift data for a specific date and shift."""
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            
            # Permission check for operators
            _check_operator_access(user, line_id, conn)
            
            # Get the table name for this line
            cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Line not found")
            table = row["db_table_name"]
            
            print(f"[HISTORICAL] Querying table: {table} for date: {date}, shift: {shift_name}")
            
            # Get the most recent record for this date and shift
            # REPLACE:
            cur.execute(f"""
                SELECT * FROM {table}
                WHERE record_date = %s AND shift_name = %s
                ORDER BY 
                    CASE WHEN is_shift_completed = true THEN 0 ELSE 1 END,
                    ok_count DESC,
                    created_at DESC
                LIMIT 1
            """, (date, shift_name))
            data = cur.fetchone()
            
            if not data:
                print(f"[HISTORICAL] No data found for {date} {shift_name}")
                return {
                    "ok_count": 0,
                    "ng_count": 0,
                    "overall_oee": 0,
                    "availability": 0,
                    "performance": 0,
                    "quality_oee": 0,
                    "shift_plan_completed": 0,
                    "shift_plan": 0,
                    "operating_status": "NO_DATA"
                }
            
            print(f"[HISTORICAL] Found data with ok_count: {data.get('ok_count', 0)}")

            # 2026-06-18 — reconcile the lossy hourly buckets to the PLC
            # register (completed shifts only) so the report's slot Total
            # matches the top KPI cards.  Read-only; on any failure _recon
            # is None and the raw stored buckets are returned unchanged.
            try:
                _recon = _reconcile_shift_slots(conn, line_id, table, data, date, shift_name)
            except Exception as _re:
                print(f"[HISTORICAL] reconcile skipped: {_re}")
                _recon = None

            if hour_slot:
                # Get the column prefix for this slot
                cur.execute("""
                    SELECT db_column_prefix FROM mes_hourly_slots
                    WHERE line_id = %s AND slot_label = %s
                """, (line_id, hour_slot))
                slot = cur.fetchone()
                if slot:
                    prefix = slot["db_column_prefix"]
                    rv = _recon.get(prefix) if _recon else None
                    if rv:
                        plan = data.get(f"{prefix}_plan", 0) or 0
                        return {
                            "slot": hour_slot,
                            "plan": plan,
                            "actual": rv["actual"],
                            "variance": rv["actual"] - plan,
                            "ok": rv["ok"],
                            "ng": rv["ng"],
                        }
                    return {
                        "slot": hour_slot,
                        "plan": data.get(f"{prefix}_plan", 0) or 0,
                        "actual": data.get(f"{prefix}_actual", 0) or 0,
                        "variance": data.get(f"{prefix}_variance", 0) or 0,
                        "ok": data.get(f"{prefix}_ok", 0) or 0,
                        "ng": data.get(f"{prefix}_ng", 0) or 0
                    }
                else:
                    return {"error": f"Slot {hour_slot} not found for line {line_id}"}

            # Return all data for the shift
            result = {}
            for key, value in data.items():
                if isinstance(value, (int, float)):
                    result[key] = value if value is not None else 0
                else:
                    result[key] = value

            # Apply reconciled per-slot counts so the slot table + its Total
            # line up with the register KPIs (top == bottom == truth).
            if _recon:
                for prefix, rv in _recon.items():
                    plan = result.get(f"{prefix}_plan", 0) or 0
                    result[f"{prefix}_ok"] = rv["ok"]
                    result[f"{prefix}_ng"] = rv["ng"]
                    result[f"{prefix}_actual"] = rv["actual"]
                    result[f"{prefix}_variance"] = rv["actual"] - plan
                result["_reconciled"] = True

            # 2026-06-19 — OT slot manual-plan overlay.  The collector creates the
            # OT hour bucket with plan_pieces=0, so its stored _plan is always 0.
            # The production admin sets a manual OT target (mes_shift_configs.
            # ot_plan); overlay it here so the OT slot shows a real plan / variance
            # / efficiency — just like a normal shift slot.  Compute-on-read only
            # (collector never writes the OT plan).
            try:
                cur.execute(
                    "SELECT ot_plan FROM mes_shift_configs WHERE line_id = %s AND shift_name = %s",
                    (line_id, shift_name),
                )
                _otp_row = cur.fetchone()
                _ot_plan = (_otp_row or {}).get("ot_plan")
                if _ot_plan:
                    cur.execute(
                        "SELECT db_column_prefix FROM mes_hourly_slots "
                        "WHERE line_id = %s AND shift_name = %s",
                        (line_id, shift_name),
                    )
                    for _s in cur.fetchall():
                        _p = _s.get("db_column_prefix") or ""
                        if _p.endswith("_ot") and f"{_p}_actual" in result:
                            _act = result.get(f"{_p}_actual", 0) or 0
                            result[f"{_p}_plan"]     = _ot_plan
                            result[f"{_p}_variance"] = _act - _ot_plan
                    result["ot_plan"] = _ot_plan
            except Exception as _oe:
                print(f"[HISTORICAL] OT plan overlay skipped: {_oe}")

            return result
            
    except Exception as e:
        print(f"[HISTORICAL] Error: {str(e)}")
        raise HTTPException(500, f"Database error: {str(e)}")


@router.get("/historical/debug")
def debug_historical_data(
    line_id: int = Query(..., description="Line ID"),
    date: str = Query(..., description="Date in YYYY-MM-DD format"),
    shift_name: str = Query(..., description="Shift name (A or B)"),
    user=Depends(get_current_user)
):
    """Debug endpoint to see raw data"""
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            
            # Get table name
            cur.execute("SELECT db_table_name, line_code, line_name FROM mes_lines WHERE id = %s", (line_id,))
            line = cur.fetchone()
            if not line:
                return {"error": "Line not found"}
            
            table = line["db_table_name"]
            
            print(f"\n[DEBUG] Checking table: {table}")
            print(f"[DEBUG] Date: {date}, Shift: {shift_name}")
            
            # First, check if table exists
            cur.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = %s
                )
            """, (table,))
            table_exists = cur.fetchone()["exists"]
            print(f"[DEBUG] Table exists: {table_exists}")
            
            if not table_exists:
                return {"error": f"Table {table} does not exist"}
            
            # Check all records for this date and shift
            cur.execute(f"""
                SELECT id, record_date, shift_name, ok_count, ng_count, 
                       is_shift_completed, created_at
                FROM {table}
                WHERE record_date = %s AND shift_name = %s
                ORDER BY created_at DESC
            """, (date, shift_name))
            records = cur.fetchall()
            
            print(f"[DEBUG] Found {len(records)} records for {date} {shift_name}")
            
            if not records:
                # Check if there are any records at all for this line
                cur.execute(f"SELECT COUNT(*) as total FROM {table}")
                total = cur.fetchone()["total"]
                print(f"[DEBUG] Total records in table: {total}")
                
                # Check recent dates
                cur.execute(f"""
                    SELECT DISTINCT record_date, shift_name 
                    FROM {table} 
                    ORDER BY record_date DESC LIMIT 5
                """)
                recent = cur.fetchall()
                print(f"[DEBUG] Recent records: {recent}")
                
                return {
                    "error": f"No records found for {date} {shift_name}",
                    "table": table,
                    "total_records": total,
                    "recent_dates": recent,
                    "line_info": line
                }
            
            # Get the most recent record
            latest = records[0]
            
            # Get hourly slot columns
            cur.execute("""
                SELECT slot_label, db_column_prefix 
                FROM mes_hourly_slots 
                WHERE line_id = %s 
                ORDER BY slot_order
            """, (line_id,))
            slots = cur.fetchall()
            
            # Build slot data
            slot_data = {}
            for slot in slots:
                prefix = slot["db_column_prefix"]
                slot_data[slot["slot_label"]] = {
                    "plan": latest.get(f"{prefix}_plan", 0),
                    "actual": latest.get(f"{prefix}_actual", 0),
                    "variance": latest.get(f"{prefix}_variance", 0),
                    "ok": latest.get(f"{prefix}_ok", 0),
                    "ng": latest.get(f"{prefix}_ng", 0)
                }
            
            return {
                "line_info": line,
                "latest_record": {
                    "id": latest["id"],
                    "ok_count": latest["ok_count"],
                    "ng_count": latest["ng_count"],
                    "overall_oee": latest.get("overall_oee", 0),
                    "shift_plan_completed": latest.get("shift_plan_completed", 0),
                    "is_shift_completed": latest["is_shift_completed"],
                    "created_at": latest["created_at"]
                },
                "slot_data": slot_data,
                "all_records_count": len(records)
            }
    except Exception as e:
        return {"error": str(e)}


@router.post("/import/excel")
def import_excel_data(
    body: dict,
    admin=Depends(require_admin)
):
    """
    Import historical data from Excel.
    Body: { line_id, shift_name, record_date, data }

    2026-05-21 — COLLECTOR-WRITE PROTECTION.
    Single-writer guarantee for ync_dashboard_complete: only the
    collector engine may write counts (ok/ng/actual) for live or
    in-progress shifts.  With up to 25 frontends potentially on the
    LAN, an accidental Excel import on today's date would race the
    collector and silently overwrite live counts (operator on shop
    floor sees their plan/actual numbers reset to whatever the Excel
    file said).  Three-layer defense:
       1. Reject record_date >= CURRENT_DATE  (today/future = collector)
       2. Reject if the target row has is_shift_completed = FALSE
          (shift still rolling, collector still writing)
       3. Audit every accepted/blocked attempt with admin id
    Operator-only / non-admin frontends already can't reach this
    endpoint (require_admin Depends), so the practical risk is two
    admins importing different files at the same time — the date guard
    blocks that 100 %.
    """
    from datetime import date as _date, datetime as _dt
    line_id = body.get("line_id")
    shift_name = body.get("shift_name")
    record_date = body.get("record_date")
    data = body.get("data", [])

    # ── Layer 1: Date guard ───────────────────────────────────────
    try:
        rd = _date.fromisoformat(str(record_date)) if record_date else None
    except (TypeError, ValueError):
        raise HTTPException(400, f"Invalid record_date: {record_date!r}")
    if not rd:
        raise HTTPException(400, "record_date is required")
    today = _date.today()
    if rd >= today:
        # Audit the blocked attempt so we can see who tried what.
        try:
            with get_conn() as _aconn:
                _ac = _aconn.cursor()
                _ac.execute(
                    "INSERT INTO mes_audit_log (action, entity_type, entity_id, "
                    "details, user_id, username, ip_address) "
                    "VALUES ('IMPORT_BLOCKED', 'dashboard_table', %s, %s, %s, %s, %s)",
                    (line_id,
                     f"Excel import blocked for date {rd} (today={today}); "
                     f"shift={shift_name}; rows={len(data)}",
                     getattr(admin, "id", None),
                     getattr(admin, "username", None) or getattr(admin, "name", None),
                     None),
                )
                _aconn.commit()
        except Exception:
            pass    # audit is best-effort, don't break the rejection path
        raise HTTPException(
            409,
            f"Cannot import {rd}: collector owns today's & future data. "
            f"Excel import is for historical backfill only (date < {today}).",
        )

    with get_conn() as conn:
        cur = dict_cursor(conn)

        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Line not found")
        table = row["db_table_name"]

        cur.execute(f"""
            SELECT id, is_shift_completed FROM {table}
            WHERE record_date = %s AND shift_name = %s
        """, (record_date, shift_name))
        existing = cur.fetchone()

        # ── Layer 2: Shift-in-progress guard ──────────────────────
        if existing and not existing.get("is_shift_completed", True):
            try:
                ac = conn.cursor()
                ac.execute(
                    "INSERT INTO mes_audit_log (action, entity_type, entity_id, "
                    "details, user_id, username, ip_address) "
                    "VALUES ('IMPORT_BLOCKED', 'dashboard_table', %s, %s, %s, %s, %s)",
                    (line_id,
                     f"Excel import blocked: shift row id={existing['id']} "
                     f"(date={rd} shift={shift_name}) is_shift_completed=false "
                     f"— collector still writing.",
                     getattr(admin, "id", None),
                     getattr(admin, "username", None) or getattr(admin, "name", None),
                     None),
                )
                conn.commit()
            except Exception:
                pass
            raise HTTPException(
                409,
                f"Shift {shift_name} on {rd} is still in progress "
                f"(is_shift_completed=false) — collector is currently writing. "
                f"Import only after the shift is closed.",
            )

        if existing:
            shift_id = existing["id"]
            ok_count = sum(d.get("OK", 0) for d in data)
            ng_count = sum(d.get("NG", 0) for d in data)
            cur.execute(f"""
                UPDATE {table}
                SET ok_count = %s, ng_count = %s, updated_at = NOW()
                WHERE id = %s
            """, (ok_count, ng_count, shift_id))

            for item in data:
                hour = item.get("Hour", "")
                if hour:
                    hour_parts = hour.split("-")
                    prefix = f"hour_{hour_parts[0].replace(':', '_')}_{hour_parts[1].replace(':', '_')}"
                    plan = item.get("Plan", 0)
                    actual = item.get("Actual", 0)
                    ok = item.get("OK", 0)
                    ng = item.get("NG", 0)
                    cur.execute(f"""
                        UPDATE {table}
                        SET {prefix}_plan = %s,
                            {prefix}_actual = %s,
                            {prefix}_ok = %s,
                            {prefix}_ng = %s,
                            {prefix}_variance = %s - %s
                        WHERE id = %s
                    """, (plan, actual, ok, ng, actual, plan, shift_id))
        else:
            ok_count = sum(d.get("OK", 0) for d in data)
            ng_count = sum(d.get("NG", 0) for d in data)
            # Look up shift's total_plan from config
            cur.execute("""
                SELECT total_plan FROM mes_shift_configs
                WHERE line_id = %s AND shift_name = %s
            """, (line_id, shift_name))
            scfg_row = cur.fetchone()
            _shift_plan = scfg_row["total_plan"] if scfg_row else 0
            # 2026-09-16 — write the REAL line name, never "Line <id>".  This
            # column is persisted and then read back by every report, export,
            # PDF and e-mail, so the old f"Line {line_id}" permanently poisoned
            # imported shifts with a number instead of e.g. "Y17-SS".
            cur.execute("SELECT line_name, line_code FROM mes_lines WHERE id = %s", (line_id,))
            _lrow = cur.fetchone() or {}
            _line_name = (_lrow.get("line_name") or _lrow.get("line_code") or "").strip()
            if not _line_name:
                raise HTTPException(400, f"Line {line_id} has no name configured — "
                                         f"set it in Admin → Production Lines before importing")
            cur.execute(f"""
                INSERT INTO {table}
                (record_date, shift_name, line_name, ok_count, ng_count, shift_plan, shift_plan_remaining, shift_plan_completed, is_shift_completed, timestamp)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, true, NOW())
                RETURNING id
            """, (record_date, shift_name, _line_name, ok_count, ng_count, _shift_plan, _shift_plan, 0))
            shift_id = cur.fetchone()["id"]

            for item in data:
                hour = item.get("Hour", "")
                if hour:
                    hour_parts = hour.split("-")
                    prefix = f"hour_{hour_parts[0].replace(':', '_')}_{hour_parts[1].replace(':', '_')}"
                    plan = item.get("Plan", 0)
                    actual = item.get("Actual", 0)
                    ok = item.get("OK", 0)
                    ng = item.get("NG", 0)
                    cur.execute(f"""
                        UPDATE {table}
                        SET {prefix}_plan = %s,
                            {prefix}_actual = %s,
                            {prefix}_ok = %s,
                            {prefix}_ng = %s,
                            {prefix}_variance = %s - %s
                        WHERE id = %s
                    """, (plan, actual, ok, ng, actual, plan, shift_id))

        # ── Audit the successful import ────────────────────────────
        try:
            ac = conn.cursor()
            ac.execute(
                "INSERT INTO mes_audit_log (action, entity_type, entity_id, "
                "details, user_id, username, ip_address) "
                "VALUES ('IMPORT_OK', 'dashboard_table', %s, %s, %s, %s, %s)",
                (line_id,
                 f"Excel import accepted: date={rd} shift={shift_name} "
                 f"rows={len(data)} ok_count={ok_count} ng_count={ng_count} "
                 f"shift_row_id={shift_id}",
                 getattr(admin, "id", None),
                 getattr(admin, "username", None) or getattr(admin, "name", None),
                 None),
            )
        except Exception:
            pass    # don't fail the import just because audit table is missing
        conn.commit()
        return {"ok": True, "message": f"Imported {len(data)} rows"}


# ============================================================
# DYNAMIC ROUTES - WITH PATH PARAMETERS (MUST COME AFTER STATIC ROUTES)
# ============================================================

# 2026-11-25 — YWD zone move (operator: "ywd_ss aur ywd_rec, two_ua — machine
# master me zone change"): the maintenance master put YWD_SS and YWD_RC in zone
# YWD with the TWO_UA lines.  mes_lines.feature_zone_id keeps the zone whose
# machine features a line uses (YWD_SS = 1 Seat Slider, YWD_RC = 2 Recliner);
# NULL = its own zone.  Every line row gets `feature_zone` (never NULL) and
# `feature_zone_name`: the screens gate Seat Slider / Recliner features on it
# and keep grouping by zone_id.  Works before the column exists (falls back).
def _add_feature_zone(cur, rows):
    cur.execute("SELECT id, zone_name FROM mes_zones")
    names = {r["id"]: r["zone_name"] for r in cur.fetchall()}
    for r in rows:
        fz = r.get("feature_zone_id") or r.get("zone_id")
        r["feature_zone"] = fz
        r["feature_zone_name"] = names.get(fz) or r.get("zone_name")
    return rows


def _plant_filter_lines(rows, user, plant_id, all_plants, date_from, date_to):
    """21-Dec-2026 — two plants (plant_scope.py): only the lines of the plant this login sees.  With
    date_from / date_to, the lines that belonged to it on any of those production dates (a line moved to
    Bawal 2 still lists in Bawal 1 for its days before the move).  admin + ?all_plants=1 = every line."""
    import plant_scope as PS
    if PS.can_switch(user) and all_plants:
        return rows
    pid = plant_id if (PS.can_switch(user) and plant_id) else PS.user_plant(user)
    keep = PS.plant_line_ids(pid, date_from, date_to)
    return [r for r in rows if r["id"] in keep]


@router.get("/")
def list_lines(plant_id: Optional[int] = None, all_plants: bool = False,
               date_from: Optional[str] = None, date_to: Optional[str] = None,
               user=Depends(get_current_user)):
    """List all lines accessible to the user (of the plant the user sees, 21-Dec-2026)."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        # 2026-07-31 — scope by ASSIGNMENT, not by role name.  This used to
        # restrict only role='operator', so a 'production'/'department' login
        # tied to one line (e.g. the SeatSlider account) still pulled all 17
        # lines — wasted queries, wasted polling, and the dashboard opened on
        # someone else's line.  Now ANY user that has rows in
        # mes_operator_lines sees exactly those; a user with NO assignment is
        # unrestricted exactly as before (admins are never assignable), so
        # this cannot narrow an existing login by accident.
        _scoped = False
        if user["role"] != "admin":
            cur.execute("SELECT 1 FROM mes_operator_lines WHERE admin_id = %s LIMIT 1",
                        (user["id"],))
            _scoped = cur.fetchone() is not None
            # A floor role (operator/production/section_incharge/production_incharge)
            # with NO assignment sees NOTHING — it must be scoped to be useful, and
            # "unassigned = all" was leaking every line to e.g. a bare operator.
            if not _scoped and user["role"] in FLOOR_SCOPED_ROLES:
                return []
        if _scoped:
            # Assigned-line user: only their lines
            cur.execute("""
                SELECT l.*, p.plant_name, p.plant_code,
                       z.zone_name, z.zone_code
                FROM mes_lines l
                JOIN mes_plants p ON p.id = l.plant_id
                JOIN mes_operator_lines ol ON ol.line_id = l.id
                LEFT JOIN mes_zones z ON z.id = l.zone_id
                WHERE ol.admin_id = %s
                ORDER BY l.line_code
            """, (user["id"],))
        else:
            # Admin or department: all lines
            if plant_id:
                cur.execute("""
                    SELECT l.*, p.plant_name, p.plant_code,
                           z.zone_name, z.zone_code
                    FROM mes_lines l
                    JOIN mes_plants p ON p.id = l.plant_id
                    LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE l.plant_id = %s
                    ORDER BY l.line_code
                """, (plant_id,))
            else:
                cur.execute("""
                    SELECT l.*, p.plant_name, p.plant_code,
                           z.zone_name, z.zone_code
                    FROM mes_lines l
                    JOIN mes_plants p ON p.id = l.plant_id
                    LEFT JOIN mes_zones z ON z.id = l.zone_id
                    ORDER BY p.plant_name, l.line_code
                """)
        rows = cur.fetchall()
        rows = _plant_filter_lines(rows, user, plant_id, all_plants, date_from, date_to)
        _add_feature_zone(cur, rows)

        # Verify collector process liveness and correct status.
        #
        # 2026-08-10 — HEARTBEAT is the real liveness signal, not collector_pid.
        # This block used to decide purely on is_process_alive(collector_pid),
        # but that column is only ever written by provision_line() — collectors
        # launched by start_everything.sh leave it NULL.  So alive was False for
        # every normally-started line, and this loop actively rewrote the
        # collector_status that collector_engine had just set to 'running'.
        # Result: the admin panel showed all 18 lines "stopped" while 16 were
        # happily polling their PLCs, and the two writers fought on every poll.
        # mes_collector_locks.heartbeat_at is refreshed by EVERY collector
        # (measured 0-9 s fresh), so trust that, and keep the pid check as a
        # second opinion for the provision-started ones.
        _hb = {}
        try:
            cur.execute("""
                SELECT line_id,
                       EXTRACT(EPOCH FROM (now() - heartbeat_at)) AS age_s
                FROM mes_collector_locks
            """)
            _hb = {r["line_id"]: float(r["age_s"] or 1e9) for r in cur.fetchall()}
        except Exception as exc:
            # No lock table / transient error — fall back to the pid check alone.
            print(f"[LINES] collector heartbeat lookup failed: {exc}")

        # Generous: collectors beat every few seconds, so a minute of silence is
        # a real outage, not a slow poll.
        _HB_STALE_S = 60.0

        for row in rows:
            stored_status = row.get("collector_status")
            pid = row.get("collector_pid")
            alive = is_process_alive(pid) or _hb.get(row["id"], 1e9) < _HB_STALE_S

            if stored_status == "running" and not alive:
                row["collector_status"] = "stopped"
                # Update DB to match reality
                cur.execute(
                    "UPDATE mes_lines SET collector_status = 'stopped' WHERE id = %s",
                    (row["id"],)
                )
            elif stored_status == "stopped" and alive:
                row["collector_status"] = "running"
                cur.execute(
                    "UPDATE mes_lines SET collector_status = 'running' WHERE id = %s",
                    (row["id"],)
                )

        conn.commit()
        return rows


# 2026-10-09 — MODEL-AWARE TARGET (YWD-SS).  Same scope as the collector's
# MODEL_CT_LINES: on these lines every model has its own cycle time, so the
# ideal / takt the dashboards show is the RUNNING model's ideal_ct
# (mes_model_mappings), not the one fixed line CT.
_MODEL_CT_LINES = {int(x) for x in os.getenv("MODEL_CT_LINES", "6").split(",") if x.strip()}
_SA_ZONE_ID = int(os.getenv("SA_ZONE_ID", "7") or 7)   # 2026-10-10: Sub-Assembly too
_LP_ZONE_ID = int(os.getenv("LP_ZONE_ID", "6") or 6)   # 2026-10-10: Loop Pipe too


_ZONE_CACHE: dict = {}          # line_id -> (zone_id, fetched_at)


def _line_zone(cur, line_id: int) -> int:
    import time as _t
    z = _ZONE_CACHE.get(int(line_id))
    if z and _t.time() - z[1] < 300:
        return z[0]
    cur.execute("SELECT zone_id FROM mes_lines WHERE id = %s", (line_id,))
    zid = int((cur.fetchone() or {}).get("zone_id") or 0)
    _ZONE_CACHE[int(line_id)] = (zid, _t.time())
    return zid


def _running_model_ct(cur, line_id: int, model_no=None):
    """ideal_ct of the model the line runs now, or None.  Runs inside a
    SAVEPOINT: a failed lookup (e.g. an unprovisioned line with no dashboard
    table) must not abort the caller's transaction."""
    try:
        cur.execute("SAVEPOINT _model_ct")
    except Exception:
        return None
    try:
        val = None
        if int(line_id) in _MODEL_CT_LINES or _line_zone(cur, line_id) in (_SA_ZONE_ID, _LP_ZONE_ID):
            if model_no is None:
                cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
                tbl = ((cur.fetchone() or {}).get("db_table_name") or "").strip()
                if re.fullmatch(r"[a-z0-9_]+", tbl or ""):
                    cur.execute("SELECT to_regclass(%s) AS t", (tbl,))
                    if (cur.fetchone() or {}).get("t"):
                        cur.execute(f"SELECT current_model_number FROM {tbl} ORDER BY id DESC LIMIT 1")
                        model_no = (cur.fetchone() or {}).get("current_model_number")
            if model_no:
                cur.execute("SELECT ideal_ct FROM mes_model_mappings "
                            "WHERE line_id = %s AND model_number = %s AND ideal_ct > 0",
                            (line_id, int(model_no)))
                r = cur.fetchone()
                val = float(r["ideal_ct"]) if r and r.get("ideal_ct") else None
        cur.execute("RELEASE SAVEPOINT _model_ct")
        return val
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _model_ct")
            cur.execute("RELEASE SAVEPOINT _model_ct")
        except Exception:
            pass
        return None


@router.get("/{line_id}")
def get_line(line_id: int, user=Depends(get_current_user_optional)):
    """Return full line detail including all config.

    PUBLIC endpoint: Fullscreen TV displays fetch the line metadata once
    on mount.  Operator-line restriction still applies for authenticated
    operators; anonymous callers get unrestricted read."""
    with get_conn() as conn:
        cur = dict_cursor(conn)

        # Permission check for operators
        _check_operator_access(user, line_id, conn)

        cur.execute("""
            SELECT l.*, p.plant_name, p.plant_code
            FROM mes_lines l
            JOIN mes_plants p ON p.id = l.plant_id
            WHERE l.id = %s
        """, (line_id,))
        line = cur.fetchone()
        if not line:
            raise HTTPException(404, "Line not found")

        line = dict(line)
        _add_feature_zone(cur, [line])

        # Attach all related config. parent_plc_id IS NULL → main PLC only
        # (sub-machines have their own listing via /machines).
        cur.execute(
            "SELECT * FROM mes_plc_configs "
            "WHERE line_id = %s AND parent_plc_id IS NULL",
            (line_id,))
        line["plc_config"] = cur.fetchone()
        # model-aware line: ideal / max CT of the running model (CT card,
        # chart ideal line and takt fallback read these)
        _mct = _running_model_ct(cur, line_id)
        if _mct and line["plc_config"]:
            _pc = dict(line["plc_config"])
            _base = float(_pc.get("ideal_cycle_time") or 0)
            if _base > 0 and _pc.get("max_allowed_cycle"):
                _pc["max_allowed_cycle"] = round(float(_pc["max_allowed_cycle"]) * _mct / _base, 2)
            _pc["ideal_cycle_time"] = _mct
            _pc["model_ct"] = True
            line["plc_config"] = _pc
            line["ideal_cycle_time"] = _mct

        cur.execute("SELECT * FROM mes_shift_configs WHERE line_id = %s ORDER BY shift_name", (line_id,))
        line["shifts"] = cur.fetchall()

        cur.execute("SELECT * FROM mes_hourly_slots WHERE line_id = %s ORDER BY shift_name, slot_order", (line_id,))
        line["hourly_slots"] = cur.fetchall()

        cur.execute("SELECT * FROM mes_break_configs WHERE line_id = %s ORDER BY start_time", (line_id,))
        line["breaks"] = cur.fetchall()

        cur.execute("SELECT * FROM mes_model_mappings WHERE line_id = %s ORDER BY model_number", (line_id,))
        line["models"] = cur.fetchall()

        cur.execute("SELECT * FROM mes_status_mappings WHERE line_id = %s ORDER BY status_code", (line_id,))
        line["status_map"] = cur.fetchall()

        cur.execute("""
            SELECT * FROM mes_poka_yoke_rules
            WHERE line_id = %s ORDER BY poka_yoke_no
        """, (line_id,))
        line["poka_yoke_rules"] = cur.fetchall()

        return line


@router.get("/{line_id}/production_history")
def get_production_history(
    line_id: int,
    days: int = Query(90, ge=1, le=2200),
    user=Depends(get_current_user_optional)
):
    """
    Return daily production totals for the last N days.
    Used by Fullscreen for daily/weekly/monthly cumulative charts.
    """
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        line_row = cur.fetchone()
        if not line_row:
            raise HTTPException(404, "Line not found")
        tbl = line_row["db_table_name"]
        cur.execute(f"""
            SELECT
                record_date,
                SUM(COALESCE(ok_count,0) + COALESCE(ng_count,0)) AS total_actual,
                SUM(COALESCE(shift_plan, 0))                      AS total_plan
            FROM {tbl}
            WHERE record_date >= CURRENT_DATE - INTERVAL '{days} days'
              AND COALESCE(is_gap_time, false) = false
              AND shift_name NOT LIKE 'GAP%%'
            GROUP BY record_date
            ORDER BY record_date
        """)
        return cur.fetchall()


@router.get("/{line_id}/ct-history")
def get_ct_history(
    line_id: int,
    date:  Optional[str] = Query(None, description="YYYY-MM-DD, defaults to today"),
    shift: Optional[str] = Query(None, description="Shift name filter"),
    user=Depends(get_current_user_optional),
):
    """
    Return full cycle time log for a line on a given date/shift.
    Data comes from the <table>_ct_log table written by the collector.
    """
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Line not found")
        tbl_log = row["db_table_name"] + "_ct_log"

        # Check if the ct_log table exists yet (may not if collector never ran)
        cur.execute(
            "SELECT to_regclass(%s) AS exists",
            (tbl_log,),
        )
        if not cur.fetchone()["exists"]:
            return []

        record_date = date or datetime.now().strftime("%Y-%m-%d")
        params = [record_date]
        shift_clause = ""
        if shift:
            shift_clause = "AND shift_name = %s"
            params.append(shift)

        # part_code column may not exist on older installations — query it
        # conditionally so we don't error out on legacy tables.
        cur.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_name = %s AND column_name IN ('part_code', 'is_ng')
        """, (tbl_log,))
        extra_cols = {r["column_name"] for r in cur.fetchall()}
        has_part = "part_code" in extra_cols
        has_ng   = "is_ng" in extra_cols
        cols = "id, ts, record_date, shift_name, ct_value, cycle_seq"
        if has_part:
            cols += ", part_code"
        if has_ng:
            cols += ", is_ng"
        # 2026-10-12 — a line with a model timeline returns each cycle's own
        # model CT as `ideal` (routers/model_timeline.py), so the charts judge
        # an INNER cycle at 23 s and an OUTER one at 14.4 s.
        has_ideal = False
        try:
            from routers.model_timeline import has_timeline, ideal_expr
            if has_timeline(cur, line_id):
                _fb = _running_model_ct(cur, line_id)
                if not _fb:
                    cur.execute("SELECT ideal_cycle_time FROM mes_lines WHERE id = %s", (line_id,))
                    _fb = float((cur.fetchone() or {}).get("ideal_cycle_time") or 15.0)
                cols += ", " + ideal_expr(f"{tbl_log}.ts", line_id, float(_fb)) + " AS ideal"
                has_ideal = True
        except Exception:
            has_ideal = False

        # ── Stale-row guard: if the collector restarted mid-shift after a
        # bug had pushed cycle_seq up to some huge number, the table now
        # contains a few "ancient" rows from before the reset interleaved
        # with the fresh 1..N sequence.  We anchor on the LAST row whose
        # cycle_seq was reset to 1 (true start of the current contiguous
        # run) and only return rows on/after it.  No reset row found →
        # fall back to plain date+shift filter (legacy behaviour).
        if shift:
            cur.execute(
                f"SELECT MAX(id) AS reset_id FROM {tbl_log} "
                f"WHERE record_date = %s AND shift_name = %s AND cycle_seq = 1",
                (record_date, shift),
            )
        else:
            cur.execute(
                f"SELECT MAX(id) AS reset_id FROM {tbl_log} "
                f"WHERE record_date = %s AND cycle_seq = 1",
                (record_date,),
            )
        r0 = cur.fetchone()
        reset_id = (r0 or {}).get("reset_id")

        id_clause = ""
        if reset_id is not None:
            id_clause = "AND id >= %s "
            params.append(reset_id)

        cur.execute(
            f"SELECT {cols} "
            f"FROM {tbl_log} "
            f"WHERE record_date = %s {shift_clause} {id_clause}"
            f"ORDER BY ts ASC",
            params,
        )
        rows = cur.fetchall()
        return [
            {
                "id":          r["id"],
                "ts":          r["ts"].isoformat() if r["ts"] else None,
                "record_date": str(r["record_date"]),
                "shift_name":  r["shift_name"],
                "ct_value":    float(r["ct_value"]),
                "cycle_seq":   r["cycle_seq"],
                "part_code":   (r.get("part_code") if has_part else None) or "",
                "is_ng":       bool(r.get("is_ng")) if has_ng else False,
                **({"ideal": float(r["ideal"])}
                   if has_ideal and r.get("ideal") is not None else {}),
            }
            for r in rows
        ]


@router.get("/{line_id}/cycle-video")
def get_cycle_video(
    line_id: int,
    cycle_seq: int = Query(..., description="cycle_seq from _ct_log"),
    date:      Optional[str] = Query(None, description="YYYY-MM-DD (defaults to today)"),
    shift:     Optional[str] = Query(None),
    ng:        Optional[int] = Query(None,
                  description="1 = the Alarm row for this seq, 0 = the OK row. "
                              "Alarm and OK rows can share a cycle_seq."),
    token:     Optional[str] = Query(None, description="JWT fallback for <video src=...>"),
    request:   Request = None,
    ts:        Optional[str] = Query(None, description="cycle end (ISO) of the exact row — needed "
                                     "when the cycle_seq repeats in the shift (2026-12-23)"),
):
    """
    Proxy endpoint: look up the part_code for the given cycle_seq, then fetch
    the corresponding <part_code>.mp4 from the New-folder-2 camera backend.
    Range/seek headers are forwarded so HTML5 <video> seeking works.

    Auth accepts either:
      - Authorization: Bearer <jwt>   (normal API calls)
      - ?token=<jwt>                  (HTML5 <video src="..."> can't set headers)
      - (anonymous, since 2026-05-18-r14) — wallboard kiosk tabs that
        never log in still need cycle-video to work.  Cycle clips are
        not sensitive; the wallboard runs on a closed shop-floor LAN.
        Tokens are still VALIDATED if supplied, but absent tokens are
        accepted and skip the validation step entirely.
    """
    # 2026-05-29 - Early return when CMS integration is disabled.
    # MES can run completely standalone; video is the only CMS coupling.
    if not CMS_INTEGRATION_ENABLED:
        raise HTTPException(404, "Video integration disabled (set CYCLE_VIDEO_BASE_URL in .env to enable)")

    from auth import SECRET_KEY, ALGORITHM
    from jose import jwt as jose_jwt, JWTError as JoseJWTError

    # Resolve JWT from header or query param
    jwt_token = token
    if request:
        auth_hdr = request.headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            jwt_token = auth_hdr[7:]
    # 2026-05-18-r14 — Skip auth entirely when no token supplied
    # (wallboard kiosk anonymous mode).  Validate iff token present.
    if jwt_token:
        try:
            jose_jwt.decode(jwt_token, SECRET_KEY, algorithms=[ALGORITHM])
        except JoseJWTError:
            raise HTTPException(401, "Invalid or expired token")

    # Find the line table
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Line not found")
        tbl_log = row["db_table_name"] + "_ct_log"
        cur.execute("SELECT to_regclass(%s) AS exists", (tbl_log,))
        if not cur.fetchone()["exists"]:
            raise HTTPException(404, "No cycle log for this line yet")

        # Ensure part_code column exists
        cur.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_name = %s AND column_name = 'part_code'
        """, (tbl_log,))
        if cur.fetchone() is None:
            raise HTTPException(409, "part_code column missing — restart collector")

        # 2026-09-17 — MIDNIGHT ROLLOVER.  `date or today` broke every video the
        # moment the clock passed 00:00: B shift runs THROUGH midnight, so a
        # cycle produced at 00:02 still carries the shift's record_date of the
        # PREVIOUS day.  Pinning the lookup to today's date matched no row and
        # the endpoint 404'd every clip until the shift ended ("12 baje date
        # change hui, saari video band").  When the caller does not specify a
        # date we now accept the last two days and take the most recent matching
        # cycle, which resolves the running shift correctly on either side of
        # midnight.  An explicit ?date= still pins exactly as before.
        record_date = date or None
        shift_clause = ""
        if record_date:
            date_clause = "record_date = %s"
            params = [record_date, cycle_seq]
            if shift:
                shift_clause = "AND shift_name = %s"
                params.insert(1, shift)
        else:
            date_clause = "record_date >= (CURRENT_DATE - INTERVAL '1 day')"
            params = [cycle_seq]
            if shift:
                shift_clause = "AND shift_name = %s"
                params.insert(0, shift)

        # 2026-05-27 — TIME-WINDOW FIRST (operator: "ek video sab pe
        # chal rhi h").  When 30 consecutive cycles share one part_code
        # (scanner stuck / test pattern), the by-part MP4 returns the
        # SAME file for every click.  Switched to time-window-based
        # extraction as the PRIMARY path: each cycle's `ts` produces
        # a unique slice from the rolling TS file.  By-part is kept
        # as last-resort fallback (only used if ts lookup fails).
        # 2026-08-11 — an Alarm row and an OK row can share a cycle_seq, and this
        # only kept the latest ts, so one dot could serve the other's clip.  When
        # the caller passes ng=0/1 we pick the row it actually clicked; without
        # it the old behaviour is untouched.
        _ng_clause = ""
        _params2 = list(params)
        if ng is not None:
            _ng_clause = "AND COALESCE(is_ng, FALSE) = %s "
            _params2.append(bool(ng))
        # 2026-12-23 — ?ts= names the exact row (GAP / OT parts can share a cycle_seq in one shift)
        _ts_arg = ts if isinstance(ts, str) and ts.strip() else None
        _order = "ORDER BY ts DESC LIMIT 1"
        if _ts_arg:
            try:
                _ts_dt = datetime.fromisoformat(_ts_arg.strip().replace("Z", "+00:00"))
                if _ts_dt.tzinfo:
                    _ts_dt = _ts_dt.astimezone().replace(tzinfo=None)
                _ng_clause += ("AND ts BETWEEN %s::timestamp - interval '1 second' "
                               "AND %s::timestamp + interval '1 second' ")
                _params2 += [_ts_dt, _ts_dt]
                _order = "ORDER BY abs(extract(epoch FROM (ts - %s::timestamp))) LIMIT 1"
                _order_p = [_ts_dt]
            except ValueError:
                pass
        cur.execute(
            f"SELECT ts, ct_value, part_code, is_ng, record_date, shift_name FROM {tbl_log} "
            f"WHERE {date_clause} {shift_clause} AND cycle_seq = %s "
            f"{_ng_clause}"
            f"{_order}",
            _params2 + (_order_p if _order != "ORDER BY ts DESC LIMIT 1" else []),
        )
        hit = cur.fetchone()
        # 2026-10-10 — a line whose final is a combined machine (the two
        # YRA-SA-6WAY robots, mes_combined_machines.drives_line) has no camera
        # of its own: serve the clip of the robot that made this part.
        _robot = None
        if hit:
            try:
                cur.execute("SELECT to_regclass('mes_combined_machines') AS t")
                if cur.fetchone()["t"]:
                    cur.execute("""SELECT c.member_ids FROM mes_combined_machines c
                                     JOIN mes_plc_configs p ON p.id = c.plc_config_id
                                    WHERE p.line_id = %s AND c.drives_line LIMIT 1""", (line_id,))
                    _cm = cur.fetchone()
                    if _cm and _cm["member_ids"]:
                        cur.execute("""
                            SELECT sub_plc_id, cycle_seq, COALESCE(is_ng, FALSE) AS is_ng
                              FROM mes_submachine_ct_log
                             WHERE sub_plc_id = ANY(%s) AND record_date = %s
                               AND ts_end BETWEEN %s::timestamp - interval '5 seconds'
                                              AND %s::timestamp + interval '2 seconds'
                               AND COALESCE(is_ng, FALSE) = %s
                             ORDER BY abs(extract(epoch FROM (ts_end - %s::timestamp)))
                             LIMIT 1""",
                            (list(_cm["member_ids"]), hit["record_date"], hit["ts"], hit["ts"],
                             bool(hit.get("is_ng")), hit["ts"]))
                        _robot = cur.fetchone()
            except Exception:
                conn.rollback()
        if _robot:
            from routers.submachines import cycle_video as _robot_clip
            return _robot_clip(sub_id=_robot["sub_plc_id"], cycle_seq=_robot["cycle_seq"],
                               ng=int(_robot["is_ng"]), token=token, request=request,
                               date_str=str(hit["record_date"]) if hit and hit.get("record_date") else None,
                               shift=None)
        # Use the row's OWN record_date from here on (archive lookup + clip
        # naming): across midnight it is the shift's date, not today's.
        if hit and hit.get("record_date"):
            record_date = str(hit["record_date"])
        elif not record_date:
            # No row matched — keep the old default so every later query still
            # has a concrete date to bind.
            record_date = datetime.now().strftime("%Y-%m-%d")

        # 2026-08-12 — ARCHIVE HIT for the MAIN line.  The sub-machine route has
        # served pre-rendered clips off disk since yesterday, but this route did
        # not — so the Management dashboard (which shows Final Inspection, i.e.
        # the main line) still paid a full transcode on every click and was the
        # one screen that never got faster.  Checked before any CMS work; a miss
        # falls through to exactly the old path.
        if hit:
            try:
                from routers.clip_archive import find as _arch_find, serve as _arch_serve
                _hit_arch = _arch_find("line", line_id, record_date, cycle_seq,
                                       bool(hit.get("is_ng")),
                                       shift=hit.get("shift_name") or "", ts=hit.get("ts"),
                                       cur=cur)   # 2026-12-24: one connection per click
            except Exception:
                _hit_arch = None
            if _hit_arch:
                return _arch_serve(_hit_arch, request)

        part_code = ((hit.get("part_code") if hit else "") or "").strip()

        # 2026-05-28 — Compute NG offset for shared-video seek.  When
        # multiple NGs happen within one L108 cycle, they all share the
        # same by-part MP4.  Frontend uses this offset to seek the
        # <video> tag to the exact NG moment within the larger MP4.
        # Offset = NG.ts - previous_OK.ts (gives seconds into the cycle).
        # Only meaningful for by-part fallback; time-window clips are
        # already tight to the NG itself.
        ng_offset_sec = 0.0
        if hit and hit.get("ts") and hit.get("is_ng"):
            cur.execute(
                f"SELECT ts FROM {tbl_log} "
                f"WHERE record_date = %s AND is_ng = false AND ts < %s "
                f"ORDER BY ts DESC LIMIT 1",
                (record_date, hit["ts"]),
            )
            prev_ok = cur.fetchone()
            if prev_ok and prev_ok.get("ts"):
                try:
                    ng_offset_sec = (hit["ts"] - prev_ok["ts"]).total_seconds()
                    if ng_offset_sec < 0:
                        ng_offset_sec = 0.0
                except Exception:
                    ng_offset_sec = 0.0

        # Always try time-window first when ts is available.
        tr = hit  # alias
        if tr and tr.get("ts"):
            # 2026-05-29 (revised) - Cap REMOVED per operator instruction.
            # Earlier "60s cap" hid the real issue: a 310s cycle was
            # playing as a 60s clip and the operator couldn't see the
            # full L108-to-L108 window.  Operator spec: "video ki length
            # cycle ki length se match honi chaiye" — clip duration must
            # equal the cycle duration EXACTLY, no padding, no cap.
            # If the underlying TS file doesn't have that many seconds
            # available (camera was down mid-cycle), ffmpeg will simply
            # extract whatever IS there — better a partial real clip
            # than a hard-coded 60s slice.
            from datetime import timedelta as _td
            _ts_end       = tr["ts"]
            _cycle_dur_s  = float(tr.get("ct_value") or 0) or 10.0
            # 2026-08-11 — same stoppage clamp as the sub-machine route (see
            # routers/submachines.py): a cycle spanning a break can be 30+ min,
            # which CMS grinds on until the proxy timeout and then 404s.  120 s
            # is far above any real CT here, so normal cycles are untouched.
            _clip_dur     = max(3.0, _cycle_dur_s + 1.0)
            # 2026-11-13 — some Final machines pulse OK when the inspection
            # STARTS (YNC-SS: the guard door closes on L108), so their window is
            # moved later; see clip_archive.MAIN_CLIP_SHIFT.  0 for other lines.
            try:
                from routers.clip_archive import main_clip_shift as _mcs
                _shift_s = float(_mcs(line_id) or 0.0)
            except Exception:
                _shift_s = 0.0
            # 2026-08-11 — operator spec: an Alarm clip shows the Alarm AND the
            # cycle after it as ONE continuous video.  This log stores only the
            # cycle END (`ts`), so extending means pushing _ts_end out to the
            # NEXT row's ts and growing the duration by that gap.  Next row is
            # found by TIME because Alarm rows reuse the OK cycle's seq.
            _ng_ran_on = False
            if hit.get("is_ng"):
                cur.execute(
                    f"SELECT ts FROM {tbl_log} "
                    f"WHERE record_date = %s AND ts > %s "
                    f"ORDER BY ts ASC LIMIT 1",
                    (record_date, _ts_end),
                )
                _nx = cur.fetchone()
                if _nx and _nx["ts"] and _nx["ts"] > _ts_end:
                    _gap = (_nx["ts"] - _ts_end).total_seconds() + _shift_s
                    _ts_end    = _nx["ts"] + _td(seconds=_shift_s)
                    _clip_dur += _gap
                    _ng_ran_on = True       # 2026-12-10: capped below from its START (the alarm)
            elif _shift_s:
                # 2026-11-18 — door-close line (YNC-SS Final): the OK clip runs
                # from DOOR_PRE_S before this L108 to the NEXT part's L108 (the
                # next door close), so a double cycle (door shut 8-24 s) is not
                # cut off; see clip_archive.DOOR_PRE_S.  On the newest cycle the
                # next door close has not happened yet: poll for it for up to
                # _DOOR_WAIT_S after this L108, then cut what is recorded.
                try:
                    from routers.clip_archive import (DOOR_PRE_S as _dpre,
                                                      DOOR_MAX_S as _dmax)
                except Exception:
                    _dpre, _dmax = 3.0, 40.0
                _DOOR_WAIT_S = min(_dmax, 13.0)
                _t0  = tr["ts"]
                _t0n = _t0.replace(tzinfo=None) if _t0.tzinfo else _t0
                _nok = None
                while True:
                    cur.execute(
                        f"SELECT ts FROM {tbl_log} "
                        f"WHERE ts > %s AND ts <= %s AND NOT COALESCE(is_ng, FALSE) "
                        f"ORDER BY ts ASC LIMIT 1",
                        (_t0 + _td(seconds=2), _t0 + _td(seconds=_dmax)))
                    _r = cur.fetchone()
                    if _r and _r.get("ts"):
                        _nok = _r["ts"]
                        break
                    if datetime.now() >= _t0n + _td(seconds=_DOOR_WAIT_S):
                        break
                    time.sleep(1.0)
                if _nok:
                    _ts_end = min(_t0 + _td(seconds=_dmax), _nok - _td(seconds=0.3))
                else:
                    # no next part yet: everything recorded so far, at most _dmax
                    _done = (datetime.now() - _t0n).total_seconds() - 1.0
                    _ts_end = _t0 + _td(seconds=min(_dmax, max(_DOOR_WAIT_S, _done)))
                # The CMS cuts with stream copy from the keyframe 1.5-2.5 s
                # BEFORE the asked start (its input seek), so ask 2 s less
                # lead-in: the clip then starts ~3 s before L108 like the
                # archived one (frame-accurate) instead of showing the previous
                # part going into the box.
                # 18-Nov 10:50 — the clip covers the CYCLE TIME (62.81 s cycle
                # had a 13 s video): start 7 s after the previous door close
                # (the 13-Nov start), never later than _dpre before this L108.
                _lead = max(_cycle_dur_s + 1.0 - _shift_s, _dpre)
                _clip_dur = (_ts_end - _t0).total_seconds() + max(0.0, _lead - 2.0)
            _clip_cap     = float(os.environ.get("CLIP_MAX_SECONDS", "120") or 120)
            if _clip_cap > 0 and _clip_dur > _clip_cap:
                # 2026-12-10 (operator: "sirf 30 min", CLIP_MAX_SECONDS=1800) — an Alarm clip that ran on to a next
                # row long after keeps its START (the alarm and what followed); any other keeps its end.  Same
                # rule as clip_archive.main_clip_window.
                if _ng_ran_on:
                    _ts_end = _ts_end - _td(seconds=_clip_dur - _clip_cap)
                _clip_dur = _clip_cap
            _ts_start     = _ts_end - _td(seconds=_clip_dur)
            # A shifted window on the newest cycle ends a few seconds in the
            # FUTURE.  Wait for it (bounded) so the clip is complete; the CMS
            # then waits its usual ~2 s for the recorder to flush.
            if _shift_s:
                try:
                    _e = _ts_end.replace(tzinfo=None) if _ts_end.tzinfo else _ts_end
                    _wait = (_e - datetime.now()).total_seconds()
                    if _wait > 0:
                        time.sleep(min(_wait, _shift_s + 1.0))
                except Exception:
                    pass
            # 2026-07-01 — Resolve THIS line's OWN main camera instead of a
            # hardcoded default.  The old `cam_panasonic_default` made EVERY
            # line pull the .115 (YNC) feed — e.g. YCA-SS Final Inspection
            # (.96) wrongly showed .115 instead of its bound .116 camera.
            # Prefer the main PLC's nf2_camera_id (pinned via
            # mes_lines.dashboard_plc_id, else parent_plc_id IS NULL); fall
            # back to the main PLC's IP so the CMS resolves it via
            # camera_config_bindings.  Never another line's camera.
            cur.execute(
                "SELECT NULLIF(TRIM(pc.nf2_camera_id),'') AS cam, pc.plc_ip "
                "FROM mes_plc_configs pc JOIN mes_lines l ON l.id = pc.line_id "
                "WHERE pc.line_id = %s AND ("
                "  (l.dashboard_plc_id IS NOT NULL AND pc.id = l.dashboard_plc_id) "
                "  OR (l.dashboard_plc_id IS NULL AND pc.parent_plc_id IS NULL)) "
                "ORDER BY (pc.parent_plc_id IS NULL) DESC LIMIT 1",
                (line_id,),
            )
            _cr  = cur.fetchone() or {}
            _cam = (_cr.get("cam") or "").strip()
            # 2026-12-07 — door-close line: when the PREVIOUS part's inspection
            # ran long (double test), start after its door opened, so this clip
            # does not show that part too; see clip_archive.door_start.  The
            # CMS gets the usual 2 s less lead-in (keyframe), as above.
            if _shift_s and not hit.get("is_ng") and _cam:
                try:
                    from routers.clip_archive import door_start as _dst
                    _want = _ts_start - _td(seconds=2.0)
                    _new = _dst(line_id, _cam, tr["ts"], _cycle_dur_s, _want)
                    if _new > _want:
                        _ts_start = _new + _td(seconds=2.0)
                except Exception:
                    pass
            _sel = (f"camera_id={_cam}" if _cam
                    else f"plc_ip={(_cr.get('plc_ip') or '').strip()}")
            _qs = (f"{_sel}"
                   f"&ts_start={_ts_start.isoformat()}"
                   f"&ts_end={_ts_end.isoformat()}")
            upstream = f"{CYCLE_VIDEO_BASE_URL}/api/submachine/clip?{_qs}"
            fwd = {}
            try:
                rng = request.headers.get("range") if request else None
                if rng:
                    fwd["Range"] = rng
            except Exception:
                pass
            try:
                # 2026-08-10 (r2) — stream=True REMOVED.  requests.get() builds a
                # throwaway Session and closes it on return; with stream=True the body
                # is still unread at that point, so when we later touch r.content the
                # connection is handed back to an already-closed pool and the socket FD
                # is never released.  That was ~13 leaked sockets/min (clip_prefetch
                # calls this endpoint for every active line every 60 s).  Both call
                # sites here buffer r.content anyway, so streaming bought nothing.
                r = requests.get(upstream, headers=fwd, timeout=15)
            except Exception as exc:
                # Network blip — fall through to by-part if part_code exists.
                r = None
                _last_exc = exc
            # 2026-08-10 — SOCKET LEAK FIX.  `stream=True` keeps the upstream
            # connection checked out of urllib3's pool until the body is read
            # or close() is called.  The success path below reads r.content, but
            # this >=400 fall-through did neither, so every 404 from the CMS
            # leaked one socket.  clip_prefetch hits this endpoint every 60 s
            # for every active line, and ~7 of those 404 each round — that is
            # the 8,500 stranded sockets / 8.9 GB RSS the API grew to in 48 h.
            if r is not None and r.status_code >= 400:
                try: r.close()
                except Exception: pass
            if r is not None and r.status_code < 400:
                resp_headers = {}
                for h in ("Content-Type", "Content-Length",
                          "Content-Range", "Accept-Ranges"):
                    if h in r.headers:
                        resp_headers[h] = r.headers[h]
                resp_headers.setdefault("Accept-Ranges", "bytes")
                # 2026-05-28 — Source signal + zero offset (time-window
                # clips are already tight to the NG moment, no seek needed)
                resp_headers["X-Video-Source"] = "time-window"
                resp_headers["X-Video-Offset"] = "0"
                # 2026-07-31 — a cycle's clip never changes, so let the browser
                # (and a Cloudflare cache rule) reuse it instead of re-pulling it
                # across the site's single internet uplink on every replay.
                resp_headers["Cache-Control"] = "public, max-age=3600"
                resp_headers["Access-Control-Expose-Headers"] = "X-Video-Source, X-Video-Offset"
                print(f"[CYCLE-VIDEO] line={line_id} cycle_seq={cycle_seq} "
                      f"time-window clip "
                      f"{_ts_start.isoformat()} -> {_ts_end.isoformat()}",
                      flush=True)
                # 2026-07-31 — buffer the (small, 1-20MB) clip and return a
                # self-terminating Response with a real Content-Length +
                # Connection: close.  The old StreamingResponse(iter_content)
                # left the client/tunnel connection open ~30s after the last
                # byte (framing never closed), tying up a connection per click
                # through Cloudflare.  Box has 233 GB RAM; buffering is instant.
                resp_headers["Connection"] = "close"
                return Response(
                    content=r.content,
                    status_code=r.status_code,
                    media_type=resp_headers.get("Content-Type", "video/mp4"),
                    headers=resp_headers,
                )
            # Time-window failed (TS file missing, range not satisfied,
            # camera dead) — fall through to by-part MP4 as last resort.
            print(f"[CYCLE-VIDEO] line={line_id} cycle_seq={cycle_seq} "
                  f"time-window failed (status={getattr(r,'status_code','EXC')}) "
                  f"— falling back to by-part MP4", flush=True)

        if not part_code:
            raise HTTPException(404, "No ts recorded AND no part_code — cannot resolve video")

    # Sanitize to match the filename convention on the camera side
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", part_code).strip("_")
    if not safe:
        raise HTTPException(404, "part_code sanitized to empty string")

    # Forward Range header so seeking works
    fwd_headers = {}
    try:
        rng = request.headers.get("range") if request is not None else None
        if rng:
            fwd_headers["Range"] = rng
    except Exception:
        pass

    upstream = f"{CYCLE_VIDEO_BASE_URL}/api/video/by-part?code={safe}"
    try:
        r = requests.get(upstream, headers=fwd_headers, timeout=15)   # see note above
    except Exception as exc:
        raise HTTPException(502, f"Upstream unreachable: {exc}")

    # 2026-08-10 — close the streamed upstream before raising, else the socket
    # stays checked out for the life of the process (see the fix note above).
    if r.status_code >= 400:
        _detail = (f"Video not found for part_code={part_code}"
                   if r.status_code == 404 else f"Upstream error: {r.text[:200]}")
        _code = r.status_code
        try: r.close()
        except Exception: pass
        raise HTTPException(_code, _detail)

    # Pass through streaming body + range headers
    resp_headers = {}
    for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
        if h in r.headers:
            resp_headers[h] = r.headers[h]
    resp_headers.setdefault("Accept-Ranges", "bytes")
    # 2026-05-28 — by-part fallback signal.  Multiple NGs in one L108
    # cycle share this MP4 — frontend seeks to ng_offset_sec so each
    # NG opens at its own moment within the larger shared video.
    resp_headers["X-Video-Source"] = "by-part"
    resp_headers["X-Video-Offset"] = str(round(ng_offset_sec, 2))
    resp_headers["Access-Control-Expose-Headers"] = "X-Video-Source, X-Video-Offset"
    resp_headers["Cache-Control"] = "public, max-age=3600"   # immutable per cycle
    print(f"[CYCLE-VIDEO] line={line_id} cycle_seq={cycle_seq} "
          f"by-part fallback offset={ng_offset_sec:.1f}s pc={part_code}",
          flush=True)

    resp_headers["Connection"] = "close"   # buffered, self-terminating (see above)
    return Response(
        content=r.content,
        status_code=r.status_code,
        media_type=resp_headers.get("Content-Type", "video/mp4"),
        headers=resp_headers,
    )


# 2026-06-01 — ADDITIVE per-cycle ARCHIVE playback endpoint.
# Serves a PRE-SAVED clip from the local 2-day video archive
# (D:\VideoArchive), written by the standalone video_archiver.py
# daemon and located via the additive mes_video_archive index table.
# This is what lets the operator replay YESTERDAY's cycles: the live
# /cycle-video path can only cut while the rolling TS still exists (TS
# is wiped at every shift boundary), so older cycles 404 there.
#
# ZERO-REGRESSION — read-only.  Serves a LOCAL file: does NOT touch
# NF2/CMS, the collector, or the existing /cycle-video route.  Returns
# 404 when no clip exists so the frontend transparently falls back to
# the live cut — nothing breaks if the archive has nothing for a cycle.
VIDEO_ARCHIVE_ROOT = os.environ.get("VIDEO_ARCHIVE_ROOT", r"D:\VideoArchive")


def _serve_local_video(path: str, request: Request, extra_headers=None):
    """Stream a local mp4 with HTTP Range support (HTML5 <video> seek).

    Starlette 0.36.x FileResponse does not honour Range, so we emit
    206 partial-content by hand — identical seek behaviour to the live
    /cycle-video proxy (which forwards Range to NF2 and gets back 206)."""
    file_size = os.path.getsize(path)
    headers = {
        "Accept-Ranges": "bytes",
        "X-Video-Source": "archive",
        "X-Video-Offset": "0",
        "Access-Control-Expose-Headers": "X-Video-Source, X-Video-Offset",
    }
    if extra_headers:
        headers.update(extra_headers)

    range_header = None
    try:
        range_header = request.headers.get("range") if request is not None else None
    except Exception:
        range_header = None

    if range_header and range_header.strip().lower().startswith("bytes="):
        try:
            spec = range_header.split("=", 1)[1].split(",")[0]
            start_s, _, end_s = spec.partition("-")
            start = int(start_s) if start_s.strip() else 0
            end = int(end_s) if end_s.strip() else file_size - 1
            if start < 0 or start > end or start >= file_size:
                raise ValueError("unsatisfiable range")
            end = min(end, file_size - 1)
        except ValueError:
            return Response(status_code=416,
                            headers={"Content-Range": f"bytes */{file_size}",
                                     "Accept-Ranges": "bytes"})
        length = end - start + 1

        def _iter_range():
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        headers["Content-Length"] = str(length)
        return StreamingResponse(_iter_range(), status_code=206,
                                 media_type="video/mp4", headers=headers)

    def _iter_full():
        with open(path, "rb") as f:
            while True:
                chunk = f.read(64 * 1024)
                if not chunk:
                    break
                yield chunk

    headers["Content-Length"] = str(file_size)
    return StreamingResponse(_iter_full(), status_code=200,
                             media_type="video/mp4", headers=headers)


@router.get("/{line_id}/archive-video")
def get_archive_video(
    line_id: int,
    cycle_seq: int = Query(..., description="cycle_seq from _ct_log"),
    date:      Optional[str] = Query(None, description="YYYY-MM-DD (defaults to today)"),
    shift:     Optional[str] = Query(None),
    machine_seq: int = Query(0, description="0 = main line (Final Inspection); 1..6 = sub machine"),
    token:     Optional[str] = Query(None, description="JWT fallback for <video src=...>"),
    request:   Request = None,
):
    """
    Serve a PRE-SAVED per-cycle clip from the local 2-day video archive
    (D:\\VideoArchive), located via the mes_video_archive index table.

    Returns 404 when no archived clip exists for (date, shift, cycle_seq,
    machine_seq) so the frontend transparently falls back to the live
    /cycle-video cut.  Auth mirrors /cycle-video: a token is validated iff
    supplied, otherwise anonymous read is allowed (closed shop-floor LAN).
    """
    from auth import SECRET_KEY, ALGORITHM
    from jose import jwt as jose_jwt, JWTError as JoseJWTError

    jwt_token = token
    if request:
        auth_hdr = request.headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            jwt_token = auth_hdr[7:]
    if jwt_token:
        try:
            jose_jwt.decode(jwt_token, SECRET_KEY, algorithms=[ALGORITHM])
        except JoseJWTError:
            raise HTTPException(401, "Invalid or expired token")

    record_date = date or datetime.now().strftime("%Y-%m-%d")

    with get_conn() as conn:
        cur = dict_cursor(conn)
        # Index table may not exist yet (archiver never ran) → "no clip".
        cur.execute("SELECT to_regclass('public.mes_video_archive') AS t")
        if not cur.fetchone()["t"]:
            raise HTTPException(404, "No video archive yet")

        params = [line_id, record_date, cycle_seq, machine_seq]
        shift_clause = ""
        if shift:
            shift_clause = "AND shift_name = %s"
            params.append(shift)
        cur.execute(
            "SELECT clip_path FROM mes_video_archive "
            "WHERE line_id = %s AND record_date = %s AND cycle_seq = %s "
            "AND machine_seq = %s AND status = 'ok' AND clip_path IS NOT NULL "
            f"{shift_clause} "
            "ORDER BY id DESC LIMIT 1",
            params,
        )
        row = cur.fetchone()

    if not row or not row.get("clip_path"):
        raise HTTPException(404, "No archived clip for this cycle")

    # Resolve + contain within the archive root (path-traversal guard).
    full = os.path.normpath(os.path.join(VIDEO_ARCHIVE_ROOT, row["clip_path"]))
    try:
        real_full = os.path.realpath(full)
        real_root = os.path.realpath(os.path.normpath(VIDEO_ARCHIVE_ROOT))
        if os.path.commonpath([real_full, real_root]) != real_root:
            raise HTTPException(404, "Archived clip path outside archive root")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(404, "Bad archived clip path")
    if not os.path.isfile(full):
        raise HTTPException(404, "Archived clip missing on disk")

    print(f"[ARCHIVE-VIDEO] line={line_id} date={record_date} shift={shift} "
          f"cycle_seq={cycle_seq} mseq={machine_seq} -> {row['clip_path']}",
          flush=True)
    return _serve_local_video(full, request)


@router.get("/{line_id}/realtime")
def get_line_realtime(line_id: int, user=Depends(get_current_user_optional)):
    """
    Return the current (uncompleted) shift data from the line's dashboard table.
    Used by the frontend to display live OEE, plan, actual, etc.

    PUBLIC endpoint: Fullscreen TV displays poll this without logging in.
    When called by an authenticated operator, the operator-line restriction
    still applies; anonymous callers get unrestricted read.
    """
    with get_conn() as conn:
        cur = dict_cursor(conn)

        # Permission check for operators
        _check_operator_access(user, line_id, conn)

        # 1. Pull every mes_lines field this endpoint needs in ONE trip.
        # 2026-05-18 perf — was doing 3 separate SELECTs on mes_lines
        # (table/current_row, collector/ot_active, planned_takt/energy).
        # Folded into one query → /realtime now saves 2 LAN round-trips
        # per poll (~150ms each on the 192.168.30.10 DB).
        # The _ensure_*_column calls also moved to once-per-process,
        # so the takt/energy columns are guaranteed present here.
        _ensure_planned_takt_column(conn)
        _ensure_energy_per_part_column(conn)
        cur.execute(
            "SELECT db_table_name, current_shift_row_id, "
            "       collector_status, ot_active_shift, "
            "       planned_takt_time, energy_per_part, zone_id "
            "FROM mes_lines WHERE id = %s",
            (line_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Line not found")
        table              = row["db_table_name"]
        current_row_id     = row.get("current_shift_row_id")
        _line_coll_status  = row.get("collector_status") or "stopped"
        _line_ot_active    = row.get("ot_active_shift")
        _line_planned_takt = row.get("planned_takt_time")
        _line_energy_pp    = row.get("energy_per_part")
        _line_zone_id      = row.get("zone_id")

        # 2026-09-05 — Guard: some lines are configured in mes_lines but their
        # per-line dashboard table was never provisioned (no table = no
        # collection). Querying a missing table raises psycopg2 UndefinedTable →
        # HTTP 500 on EVERY dashboard poll, which floods the log with tracebacks
        # and ties up a pool connection in a failed transaction + rollback each
        # time — that pool pressure slows /realtime for ALL lines (the whole
        # dashboard feels like "no data"). Fail fast + clean with a 404 instead:
        # a cheap catalog lookup, no error, and the frontend already renders a
        # non-200 line as an empty tile. Nothing is created or modified here.
        cur.execute("SELECT to_regclass(%s) AS reg", (table,))
        if not (table and cur.fetchone()["reg"]):   # RealDictCursor → access by key
            raise HTTPException(404, f"line {line_id} not provisioned (missing table {table})")

        # 2. Fetch shift data — use the pinned row ID when available (zero ambiguity)
        data = None
        if current_row_id:
            cur.execute(
                f"SELECT * FROM {table} WHERE id = %s AND is_shift_completed = false",
                (current_row_id,),
            )
            data = cur.fetchone()

        # Self-healing fallback: if pinned row not found (NULL or stale),
        # auto-clean orphan rows and re-pin current_shift_row_id.
        # Orphan = non-completed row not updated in the last 10 seconds
        # (collector writes every 2s, so 10s means it's definitely dead).
        if not data:
            # Mark stale orphans as completed, keep only the most-recent active row
            cur.execute(f"""
                UPDATE {table}
                SET is_shift_completed = true, updated_at = NOW()
                WHERE is_shift_completed = false
                  AND (timestamp IS NULL OR timestamp < NOW() - INTERVAL '10 seconds')
                  AND id != COALESCE((
                      SELECT id FROM {table}
                      WHERE is_shift_completed = false
                      ORDER BY timestamp DESC NULLS LAST, id DESC
                      LIMIT 1
                  ), -1)
            """)
            # Find the survivor (most recently written active row)
            cur.execute(f"""
                SELECT id FROM {table}
                WHERE is_shift_completed = false
                ORDER BY timestamp DESC NULLS LAST, id DESC
                LIMIT 1
            """)
            pin_row = cur.fetchone()
            if pin_row:
                current_row_id = pin_row["id"]
                cur.execute(
                    "UPDATE mes_lines SET current_shift_row_id=%s WHERE id=%s",
                    (current_row_id, line_id),
                )
                cur.execute(
                    f"SELECT * FROM {table} WHERE id = %s AND is_shift_completed = false",
                    (current_row_id,),
                )
                data = cur.fetchone()

        # Final fallback: collector stopped — return most-recent non-completed row
        if not data:
            cur.execute(f"""
                SELECT * FROM {table}
                WHERE is_shift_completed = false
                ORDER BY timestamp DESC NULLS LAST LIMIT 1
            """)
            data = cur.fetchone()

        # 2026-08-12 — SHIFT IS OVER, BOARD STAYS UP.  Everything above only
        # looks at NON-completed rows, so the instant a shift closed this
        # returned the empty "UNKNOWN" structure and the whole dashboard went
        # blank — precisely when the shift is being reviewed.  Hold the last
        # completed shift instead; the only blank period is the few minutes
        # before the next shift starts (see routers/wallboard.py).
        if not data:
            try:
                from routers.wallboard import _in_preshift_blank
                _blank = _in_preshift_blank(line_id, conn)
            except Exception:
                _blank = False
            if not _blank:
                cur.execute(f"""
                    SELECT * FROM {table}
                    ORDER BY record_date DESC, id DESC LIMIT 1
                """)
                data = cur.fetchone()

        # 2026-08-12 — ...AND THE GAP SHIFT COUNTS AS OVER TOO.  The block above
        # only fires when nothing is open, but between two shifts a GAP_* row is
        # open and empty, so this endpoint happily served its zeros for the
        # whole gap (YNC, 17:15-18:30) and the dashboard looked blank anyway.
        # Hold the production shift that just finished instead.
        try:
            from routers.wallboard import _hold_last_production_shift
            data = _hold_last_production_shift(table, data, line_id, conn)
        except Exception as exc:
            print(f"[LINES] gap hold skipped: {exc}")
        if not data:
            # Fallback: return empty structure (avoid None)
            return {
                "ok_count": 0,
                "ng_count": 0,
                "overall_oee": 0,
                "shift_plan_completed": 0,
                "operating_status": "IDLE",
                "shift_name": "UNKNOWN",
                "availability": 0,
                "performance": 0,
                "quality_oee": 0,
                "oee_grade": "N/A",
            }
        # Reuse the collector_status / ot_active_shift we already fetched
        # in the first mes_lines SELECT above — avoids a redundant query
        # on this 3-second-polled endpoint.
        data = dict(data)
        data["collector_status"] = _line_coll_status
        data["ot_active_shift"]  = _line_ot_active

        # 2026-09-05 — OEE quality fallback. On register-mode / non-per-cycle
        # lines the collector's OEE uses a per-cycle OK counter that stays 0, so
        # it writes quality_oee = 0 → overall_oee = 0 even though the line has
        # real OK/NG plus valid availability & performance. The OEE tile then
        # shows "—". When OEE is 0 but the line actually produced parts,
        # recompute quality + overall from the SAME OK/NG already displayed
        # (ok/(ok+ng) — exactly the collector's cycle-mode formula). This only
        # fills a missing metric; no part count is read or changed, and lines
        # that already have a real OEE are left untouched.
        try:
            if not float(data.get("overall_oee") or 0) and float(data.get("ok_count") or 0) > 0:
                _ok = float(data.get("ok_count") or 0)
                _ng = float(data.get("ng_count") or 0)
                _av = float(data.get("availability") or 0)
                _pf = float(data.get("performance") or 0)
                _q  = (_ok / (_ok + _ng) * 100) if (_ok + _ng) > 0 else 100.0
                data["quality_oee"] = round(_q, 2)
                data["overall_oee"] = round(_av * _pf * _q / 10000, 2)
        except Exception:
            pass

        # Live-source current_model_name from Model Master first (always
        # reflects latest type+series), then mes_model_mappings as fallback.
        # This way the dashboard stays fresh even if the collector's
        # cfg["models"] cache is stale.
        # 2026-05-29 — Garbage-model guard.  D6048 reads occasionally
        # get polluted by ASCII bleed-through on the shared TCP socket
        # (e.g. part_code "00..." bleeds in as 0x3030 = 12336, or other
        # values like 173).  When current_model_number doesn't match
        # any known mapping for THIS line, fall back to the most-recent
        # VALID model from the per-line audit table.  Operator sees a
        # real model name on the wallboard even when the latest PLC
        # read was a one-off junk byte.  Collector is untouched —
        # the DB still records the raw value for forensic traceability.
        mnum = data.get("current_model_number")
        if mnum:
            # 2026-05-29 — strict per-line validity: a model is "real" for
            # this line ONLY if it exists in mes_model_mappings for THIS
            # line_id.  Other lines' bits in mes_py_model_master (e.g.
            # bit=20=YY8 which belongs to another line) must NOT pass
            # the gate — operator on YNC-SS would otherwise see a YY8
            # name when D6048 returns 20 as bleed-through.
            cur.execute(
                "SELECT 1 FROM mes_model_mappings "
                "WHERE line_id=%s AND model_number=%s",
                (line_id, mnum),
            )
            _valid = cur.fetchone() is not None
            # Legacy fallback: only if this line has NO mappings at all
            # (uncommon), accept any active py_model_master entry.
            if not _valid:
                cur.execute(
                    "SELECT 1 FROM mes_model_mappings WHERE line_id=%s LIMIT 1",
                    (line_id,),
                )
                _line_has_mappings = cur.fetchone() is not None
                if not _line_has_mappings:
                    cur.execute(
                        "SELECT 1 FROM mes_py_model_master "
                        "WHERE bit_number=%s AND is_active=true LIMIT 1",
                        (mnum,),
                    )
                    _valid = cur.fetchone() is not None
            if not _valid:
                # mnum is garbage.  Resolve table from mes_lines.
                try:
                    cur.execute(
                        "SELECT db_table_name FROM mes_lines WHERE id=%s",
                        (line_id,),
                    )
                    _r = cur.fetchone()
                    _audit_tbl = None
                    if _r and _r["db_table_name"]:
                        # Per-line per-machine audit table follows pattern
                        # mes_{line_code}_final_inspection.  Map common
                        # cases; fall back to mes_l6_final_inspection.
                        if line_id == 2:
                            _audit_tbl = "mes_l6_final_inspection"
                    if _audit_tbl:
                        cur.execute(
                            f"SELECT model_no, model_name FROM {_audit_tbl} "
                            f"WHERE shift_name=%s AND record_date=CURRENT_DATE "
                            f"  AND model_no IN (SELECT model_number "
                            f"                    FROM mes_model_mappings "
                            f"                    WHERE line_id=%s) "
                            f"ORDER BY ts DESC LIMIT 1",
                            (data.get("shift_name") or "A", line_id),
                        )
                        _last_good = cur.fetchone()
                        if _last_good and _last_good["model_no"]:
                            print(
                                f"[MODEL-FILTER] line={line_id} substituting "
                                f"garbage model {mnum} -> last valid "
                                f"{_last_good['model_no']} "
                                f"({_last_good['model_name']!r})",
                                flush=True,
                            )
                            mnum = _last_good["model_no"]
                            data["current_model_number"] = mnum
                            if _last_good["model_name"]:
                                data["current_model_name"] = _last_good["model_name"]
                except Exception as _e:
                    # Never let the filter break the response.
                    pass
            # 2026-09-23 — NAME RESOLUTION IS PER LINE, THEN PER ZONE.
            # Every zone numbers its models from 0 up, so a bit exists in two
            # or three zones (bit 1 = Seat Slider "TRACK ASSY FRONT SEAT 6 WAY
            # OTR RH", Loop Pipe "YCA TOWEL BAR", Recliner "YTB/YY8 DSR OL/RH").
            # This used to read the master by bit_number alone with ORDER BY id
            # DESC, so the rows added last (Recliner) won plant-wide and the
            # Loop Pipe dashboard showed a Recliner model name.  Now: the line's
            # own mapping first, then the master restricted to the line's zone;
            # if neither knows the bit, keep whatever the collector stored
            # rather than showing another zone's model.
            fresh_name = None
            cur.execute(
                "SELECT model_name FROM mes_model_mappings "
                "WHERE line_id=%s AND model_number=%s",
                (line_id, mnum),
            )
            r = cur.fetchone()
            if r and r["model_name"]:
                fresh_name = r["model_name"]
            if not fresh_name and _line_zone_id is not None:
                cur.execute(
                    "SELECT model_name FROM mes_py_model_master "
                    "WHERE bit_number=%s AND is_active=true "
                    "  AND zone_id = %s "
                    "ORDER BY id DESC LIMIT 1",
                    (mnum, _line_zone_id),
                )
                r = cur.fetchone()
                if r and r["model_name"]:
                    fresh_name = r["model_name"]
            if fresh_name:
                # Strip the legacy "TYPE-SERIES:" prefix if any row still has it.
                import re as _re
                data["current_model_name"] = _re.sub(
                    r"^TYPE-SERIES:\s*", "", fresh_name, flags=_re.IGNORECASE
                )

        # Attach OT window config + takt time for current shift.
        # Takt = customer rhythm — working_minutes × 60 / total_plan.
        # Frontend's Fullscreen CT graph overlays this as a dashed line
        # so operator sees the demand-driven target alongside the
        # machine's ideal CT.
        if data.get("shift_name"):
            cur.execute(
                """SELECT ot_start_time, ot_end_time, ot_plan,
                          working_minutes, total_plan
                     FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name = %s""",
                (line_id, data["shift_name"]),
            )
            ot_row = cur.fetchone()
            if ot_row:
                data["ot_start_time"] = str(ot_row["ot_start_time"])[:5] if ot_row["ot_start_time"] else None
                data["ot_end_time"]   = str(ot_row["ot_end_time"])[:5]   if ot_row["ot_end_time"]   else None
                data["ot_plan"]       = ot_row.get("ot_plan")   # manual OT target (pcs); None if unset
                wm = ot_row.get("working_minutes") or 0
                tp = ot_row.get("total_plan") or 0
                data["takt_seconds"] = round((wm * 60.0) / tp, 2) if tp > 0 else None
                data["working_minutes"] = wm
            # model-aware line: takt = the running model's cycle time
            _mct = _running_model_ct(cur, line_id, data.get("current_model_number"))
            if _mct:
                data["takt_seconds"] = _mct
                data["model_ct"] = _mct

        # 2026-05-14 — surface admin-configured planned takt time as its
        # own field.  The Fullscreen TAKT TIME card uses this as the "Plan"
        # row (with avg-CT-so-far as the "Actual" row).  Distinct from
        # `takt_seconds` (which is auto-derived from total_plan ÷ working_min);
        # the operator wanted an *explicit* knob that doesn't move when the
        # plan recalculates.
        # 2026-05-18 perf — values pulled in the single mes_lines SELECT
        # at the top of this function (no extra round-trip needed).
        try:
            data["planned_takt_seconds"] = (
                float(_line_planned_takt) if _line_planned_takt is not None else None
            )
            data["energy_per_part"] = (
                float(_line_energy_pp) if _line_energy_pp is not None else None
            )
        except Exception:
            data["planned_takt_seconds"] = None
            data["energy_per_part"]      = None

        # ── ANDON-based breakdown + OEE (DISPLAY-ONLY, andon-covered lines) ──
        # Operator (2026-08-30): on lines that have physical andon hardware the
        # "breakdown" loss = the andon Maintenance+Toolroom call durations, and
        # OEE is recomputed from it.  Collector/counting is NOT touched — this
        # only rewrites the numbers we SHOW, and only for andon-covered lines.
        # Fully guarded: any failure leaves the collector's values as-is.
        try:
            from routers.andon import (andon_line_set, recompute_oee_with_andon,
                                       andon_open_call, _norm as _anorm)
            _sn = data.get("shift_name")
            _rd = data.get("record_date")
            if _sn and _rd and not str(_sn).upper().startswith(("GAP", "UNKNOWN")):
                cur.execute("SELECT line_name FROM mes_lines WHERE id=%s", (line_id,))
                _lname = (cur.fetchone() or {}).get("line_name")
                if _lname and _anorm(_lname) in andon_line_set():
                    # LIVE STATUS from andon (maintenance side): an open andon
                    # call → the status of ITS button (Maintenance/Toolroom →
                    # BREAKDOWN, Material → MATERIAL_WAIT, Other Loss →
                    # OTHER_LOSS, Quality → QUALITY_ISSUE, Model Setup →
                    # MODEL_SETUP); none open → RUNNING.  2026-10-06 — this used
                    # to paint EVERY open call BREAKDOWN, whichever button was
                    # pressed.  Replaces the PLC status_address view for these lines.
                    _oc = andon_open_call(_lname)
                    # 2026-10-07 — Maintenance / Toolroom show their own name
                    # (MAINTENANCE / TOOLROOM) instead of the generic BREAKDOWN.
                    data["operating_status"] = (_oc.get("status") or "BREAKDOWN") if _oc else "RUNNING"
                    data["andon_status"] = True
                    if _oc and _oc.get("display_name"):
                        data["andon_call"] = _oc["display_name"]
                        data["andon_calls"] = _oc.get("calls") or _oc["display_name"]
                    cur.execute("""SELECT start_time, end_time,
                                          COALESCE(crosses_midnight,false) AS xm
                                     FROM mes_shift_configs
                                    WHERE line_id=%s AND shift_name=%s""",
                                (line_id, _sn))
                    _sc = cur.fetchone()
                    if _sc and _sc.get("start_time") and _sc.get("end_time"):
                        from datetime import datetime as _dt, timedelta as _td
                        _rdate = _rd if hasattr(_rd, "year") else _dt.fromisoformat(str(_rd)).date()
                        _start = _dt.combine(_rdate, _sc["start_time"])
                        _end   = _dt.combine(_rdate, _sc["end_time"])
                        if _sc["xm"] or _end <= _start:
                            _end += _td(days=1)
                        _res = recompute_oee_with_andon(_lname, data, _start, _end)
                        if _res:
                            data["loss_breakdown_seconds"] = _res["breakdown_seconds"]
                            # 2026-10-06 — every andon button lands in its own
                            # bucket (Material → material, Other Loss → others…).
                            for _lk, _lv in (_res.get("losses") or {}).items():
                                data[f"loss_{_lk}_seconds"] = _lv
                            # stop time the collector had filed as speed and the
                            # andon now names moves out of speed (not counted twice)
                            if _res.get("speed_seconds") is not None:
                                data["loss_speed_seconds"] = _res["speed_seconds"]
                            data["andon_breakdown"] = True
                            if _res["availability"] is not None:
                                data["availability"] = _res["availability"]
                                data["performance"]  = _res["performance"]
                                data["overall_oee"]  = _res["overall_oee"]
                                data["oee_grade"]    = _res["oee_grade"]
        except Exception as _abx:
            print(f"[LINES] andon breakdown override skipped: {_abx}")

        # 2026-09-15 — SUB-ASSEMBLY plan fix. On sub-assembly lines the collector
        # does NOT maintain shift_plan_completed (the running "plan so far"), so
        # the top Plan + hourly TOTAL showed 0 while the per-hour plans were
        # correct. Compute it here from the current shift's hour_*_plan windows
        # (past slots full + current slot pro-rated), exactly how normal lines
        # ramp. Scoped to the Sub-Assembly zone and only when the collector value
        # is 0/behind, so no other line is affected. Display-only, no DB write.
        try:
            if (data.get("shift_plan_completed") or 0) <= 0 and data.get("shift_name") \
               and not str(data.get("shift_name")).upper().startswith(("GAP", "UNKNOWN")):
                cur.execute("SELECT z.zone_name FROM mes_lines l "
                            "LEFT JOIN mes_zones z ON z.id = l.zone_id WHERE l.id=%s",
                            (line_id,))
                _zr = cur.fetchone()
                # Sub-Assembly AND Loop Pipe are register-mode lines whose
                # collector doesn't maintain shift_plan_completed (both showed
                # top Plan / hourly TOTAL = 0). Same hour_*_plan compute for both.
                if _zr and re.sub(r"[^a-z]", "", (_zr.get("zone_name") or "").lower()) in ("subassembly", "looppipe"):  # SUB_ASSEMBLY / LOOP_PIPE (16-Nov) or old spelling
                    cur.execute("""SELECT start_time, end_time,
                                          COALESCE(crosses_midnight,false) AS xm
                                     FROM mes_shift_configs
                                    WHERE line_id=%s AND shift_name=%s""",
                                (line_id, data["shift_name"]))
                    _sc2 = cur.fetchone()
                    if _sc2 and _sc2.get("start_time") and _sc2.get("end_time"):
                        import re as _re2
                        from datetime import datetime as _dt2
                        _st = _sc2["start_time"]; _et = _sc2["end_time"]
                        s_start = _st.hour * 60 + _st.minute
                        s_end   = _et.hour * 60 + _et.minute
                        window  = (s_end - s_start) % 1440
                        if _sc2["xm"] or window == 0:
                            window = window or 1440
                        _now = _dt2.now()
                        now_rel = ((_now.hour * 60 + _now.minute) - s_start) % 1440
                        total = 0.0
                        for _k, _v in list(data.items()):
                            _m = _re2.match(r"^hour_(\d{2})(\d{2})_(\d{2})(\d{2})_plan$", _k)
                            if not _m or not _v:
                                continue
                            _sh, _sm, _eh, _em = (int(g) for g in _m.groups())
                            _s0 = _sh * 60 + _sm
                            _e0 = _eh * 60 + _em
                            _dur = (_e0 - _s0) % 1440 or 60
                            _srel = (_s0 - s_start) % 1440
                            if _srel >= window:        # belongs to the OTHER shift
                                continue
                            if now_rel >= _srel + _dur:
                                _frac = 1.0
                            elif now_rel <= _srel:
                                _frac = 0.0
                            else:
                                _frac = (now_rel - _srel) / _dur
                            total += float(_v) * _frac
                        if total > 0:
                            data["shift_plan_completed"] = int(round(total))
        except Exception as _spx:
            print(f"[LINES] sub-assembly plan compute skipped: {_spx}")

        # ── 2026-10-19 — PARTS-BASED speed + OEE, every zone ─────────────
        # (Replaces the 3/6-Oct Loop Pipe + Sub-Assembly shift-level rule and the
        # 19-Oct Seat Slider block.)  Speed = Σ of the hourly breakup's
        # parts-based slot speeds (_hourly_loss_core 4c: parts short × part time
        # − the slot's other losses, 0 when the slot made its plan), so the Loss
        # Distribution card and the hourly table always agree; OEE is recomputed
        # from these losses with the collector's identity (_oee_from), plan_s read
        # back from this row BEFORE the speed is replaced.  Lines with no part
        # recorded keep the collector's values.  Cached per line/shift for
        # _SS_SPEED_TTL s (polled every few seconds).  DISPLAY ONLY — nothing is
        # written back.
        try:
            if (data.get("shift_name") and data.get("record_date")
                    and not str(data["shift_name"]).upper().startswith(("GAP", "UNKNOWN"))):
                _rd = str(data["record_date"])[:10]
                _ck = (line_id, _rd, data["shift_name"])
                _hit = _SS_SPEED_CACHE.get(_ck)
                if _hit and time.time() - _hit[0] < _SS_SPEED_TTL:
                    _mode, _spd, _pls, _stp, _pwr = _hit[1]
                else:
                    _core = _hourly_loss_core(cur, line_id, _rd, data["shift_name"])
                    _mode = _core.get("speed_mode")
                    _spd = int((_core.get("totals") or {}).get("loss_speed") or 0)
                    _pls = _core.get("plan_seconds") or 0
                    # 2026-12-01: stopped periods (shift_runs) -> (totals, plan so far), else None
                    _stp = ((_core.get("totals") or {}), int(_core.get("plan_parts") or 0)) \
                        if _core.get("stopped") else None
                    _pwr = int((_core.get("totals") or {}).get("loss_power") or 0)   # 3-Dec: power cut
                    _SS_SPEED_CACHE[_ck] = (time.time(), (_mode, _spd, _pls, _stp, _pwr))
                data["loss_power_seconds"] = _pwr
                if _mode == "parts":
                    _plan_s = _derive_plan_s(data)
                    if not _plan_s and _pls:
                        _plan_s = float(_pls) + _num(data, "loss_setup_seconds")
                    if _stp is not None and _pls:
                        # the stopped time is no plan and no loss: the breakup's own numbers
                        for _k in _AVAIL_KEYS:
                            data[f"loss_{_k}_seconds"] = int(_stp[0].get(f"loss_{_k}") or 0)
                        _plan_s = float(_pls) + _num(data, "loss_setup_seconds")
                        data["shift_plan_completed"] = _stp[1]
                        data["run_stopped"] = True
                    data["loss_speed_seconds"] = _spd
                    data["loss_from_parts"] = True
                    _o = _oee_from(_plan_s, sum(_num(data, f"loss_{k}_seconds") for k in _AVAIL_KEYS),
                                   _spd, _num(data, "quality_oee"))
                    if _o:
                        data.update(_o)
                        data["oee_from_parts"] = True
        except Exception as _ssx:
            print(f"[LINES] parts speed / oee skipped: {_ssx}")

        # 2026-11-30 — one entry per OT hour when OT is assigned for this shift
        # or ran for it (operator: "jitne hour OT chalti hai utne hour ke column").
        try:
            _oh = _ot_hours(conn, line_id, table, data, _line_ot_active)
            if _oh is not None:
                data["ot_hours"] = _oh
        except Exception as _ohx:
            print(f"[LINES] ot hours skipped: {_ohx}")

        # 2026-11-30 — between shifts this row is the shift that just ended
        # (completed).  Closed on Shift Compile -> SHIFT CLOSED; not closed ->
        # the status stays as it was (operator).
        try:
            if data.get("is_shift_completed"):
                from routers.shift_compile import shift_closed_info, SHIFT_CLOSED_STATUS
                _cl = shift_closed_info(conn, line_id, data.get("record_date"),
                                        data.get("shift_name"))
                if _cl:
                    data["operating_status"] = SHIFT_CLOSED_STATUS
                    data["shift_closed"]     = True
                    data["shift_closed_by"]  = _cl.get("closed_by")
                    data["shift_closed_at"]  = _cl.get("closed_at")
        except Exception as _scx:
            print(f"[LINES] shift-closed status skipped: {_scx}")

        return data


_SS_SPEED_CACHE: dict = {}
_SS_SPEED_TTL = 30.0

_OT_HOURS_CACHE: dict = {}
_OT_HOURS_TTL = 10.0
_OT_RAN_SLACK_S = 30
_CT_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _ot_hours(conn, line_id, table, data, ot_active_shift):
    """2026-11-30 — [{start, end, ok, ng, plan}] per OT hour of this shift, else None.

    OT counts for a shift when it is assigned now (mes_lines.ot_active_shift) or
    when it ran: the collector kept the shift open past its end, so the row's
    `timestamp` is later than the end (as in routers/shift_tail.py).  The window
    is the collector's (_get_ot_window): ot_start..ot_end when both are set, else
    shift end + 60 min, never before the shift end and never past the next
    production shift's start; it stretches to the last OT cycle when the line ran
    longer.  Counts are the shift's own ct_log cycles per hour; ot_plan is spread
    over the hours by minutes.  Never aborts the caller's transaction."""
    sn = str(data.get("shift_name") or "").strip()
    rd = data.get("record_date")
    if (not sn or sn.upper().startswith(("GAP", "UNKNOWN")) or not rd
            or not table or not _CT_TABLE_RE.match(table)):
        return None
    active = str(ot_active_shift or "").strip().upper() == sn.upper()
    ts = data.get("timestamp")
    key = (int(line_id), str(rd)[:10], sn, active, bool(data.get("is_shift_completed")))
    hit = _OT_HOURS_CACHE.get(key)
    if hit and time.time() - hit[0] < _OT_HOURS_TTL:
        return hit[1]
    out = None
    cur = dict_cursor(conn)
    try:
        cur.execute("SAVEPOINT _ot_hours")
        cur.execute("""SELECT shift_name, start_time, end_time, crosses_midnight, is_production,
                              ot_start_time, ot_end_time, ot_plan
                         FROM mes_shift_configs WHERE line_id = %s""", (line_id,))
        cfgs = cur.fetchall() or []
        c = next((r for r in cfgs if r["shift_name"] == sn), None)
        if c and c.get("start_time") and c.get("end_time"):
            rdate = rd if isinstance(rd, _date) else datetime.strptime(str(rd)[:10], "%Y-%m-%d").date()
            xm = bool(c.get("crosses_midnight")) or c["end_time"] <= c["start_time"]
            end_dt = datetime.combine(rdate + timedelta(days=1) if xm else rdate, c["end_time"])
            ran = (isinstance(ts, datetime)
                   and ts.replace(tzinfo=None) > end_dt + timedelta(seconds=_OT_RAN_SLACK_S))
            if active or ran:
                if c.get("ot_start_time") and c.get("ot_end_time"):
                    ws = datetime.combine(end_dt.date(), c["ot_start_time"])
                    if ws < end_dt - timedelta(hours=1):
                        ws += timedelta(days=1)
                    ws = max(ws, end_dt)
                    we = datetime.combine(ws.date(), c["ot_end_time"])
                    if we <= ws:
                        we += timedelta(days=1)
                else:
                    ws = end_dt
                    we = ws + timedelta(minutes=60)
                for o in cfgs:
                    if o["shift_name"] == sn or not o.get("is_production") or not o.get("start_time"):
                        continue
                    st = datetime.combine(ws.date(), o["start_time"])
                    if st <= ws:
                        st += timedelta(days=1)
                    we = min(we, st)
                cur.execute(f"""SELECT ts, is_ng FROM {table}_ct_log
                                 WHERE record_date = %s AND shift_name = %s AND ts >= %s
                                 ORDER BY ts""", (rdate, sn, ws))
                rows = cur.fetchall() or []
                stop = we
                if rows and rows[-1]["ts"] >= stop:
                    stop = rows[-1]["ts"] + timedelta(seconds=1)
                hrs, a = [], ws
                while a < stop and len(hrs) < 24:
                    b = min(a + timedelta(hours=1), stop)
                    hrs.append({"a": a, "b": b, "ok": 0, "ng": 0})
                    a = b
                for r in rows:
                    i = int((r["ts"] - ws).total_seconds() // 3600)
                    if 0 <= i < len(hrs):
                        hrs[i]["ng" if r["is_ng"] else "ok"] += 1
                plan = max(0, int(c.get("ot_plan") or 0))
                mins = [(h["b"] - h["a"]).total_seconds() for h in hrs]
                tot = sum(mins) or 1
                raw = [plan * m / tot for m in mins]
                share = [int(x) for x in raw]
                for i in sorted(range(len(raw)), key=lambda i: raw[i] - share[i],
                                reverse=True)[:plan - sum(share)]:
                    share[i] += 1
                out = [{"start": h["a"].strftime("%H:%M"), "end": h["b"].strftime("%H:%M"),
                        "ok": h["ok"], "ng": h["ng"], "plan": share[i]}
                       for i, h in enumerate(hrs)]
        cur.execute("RELEASE SAVEPOINT _ot_hours")
    except Exception as exc:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _ot_hours")
            cur.execute("RELEASE SAVEPOINT _ot_hours")
        except Exception:
            pass
        print(f"[LINES] ot hours failed for line {line_id}: {exc}")
        return None
    if len(_OT_HOURS_CACHE) > 500:
        _OT_HOURS_CACHE.clear()
    _OT_HOURS_CACHE[key] = (time.time(), out)
    return out


@router.get("/{line_id}/status")
def collector_status(line_id: int, user=Depends(get_current_user)):
    """Return live collector status + PID. Access controlled."""
    with get_conn() as conn:
        cur = dict_cursor(conn)

        _check_operator_access(user, line_id, conn)

        cur.execute("""
            SELECT line_code, line_name, collector_pid, collector_status, updated_at
            FROM mes_lines WHERE id = %s
        """, (line_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Line not found")

        # Check if process is actually still alive
        pid = row["collector_pid"]
        alive = is_process_alive(pid)

        result = dict(row)
        result["process_alive"] = alive
        return result


@router.get("/{line_id}/debug")
def debug_line(line_id: int, user=Depends(get_current_user)):
    """Inspect the latest row in the line's dashboard table. Access controlled."""
    with get_conn() as conn:
        cur = dict_cursor(conn)

        _check_operator_access(user, line_id, conn)

        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        row = cur.fetchone()
        if not row:
            return {"error": "line not found"}
        table = row["db_table_name"]
        cur.execute(f"SELECT * FROM {table} ORDER BY created_at DESC LIMIT 1")
        data = cur.fetchone()
        return {"table": table, "data": data}


@router.post("/", status_code=201)
def create_line(body: LineCreate, admin=Depends(require_admin)):
    """
    Create a new line record.
    Does NOT provision yet — call /provision after adding PLC config.
    16-Nov-2026: the name is picked from the maintenance machine master.
    """
    body.line_name = maint_master.check_line(body.line_name)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            INSERT INTO mes_lines
                (plant_id, line_code, line_name, description, db_table_name, active_shifts, collector_status)
            VALUES (%s, %s, %s, %s, %s, %s, 'stopped')
            RETURNING *
        """, (body.plant_id, body.line_code, body.line_name,
              body.description, body.db_table_name, body.active_shifts or "A,B"))
        line = cur.fetchone()

        conn.cursor().execute("""
            INSERT INTO mes_audit_log (action, entity_type, entity_id, details,
                                       user_id, username)
            VALUES ('LINE_CREATED', 'line', %s, %s, %s, %s)
        """, (line["id"],
              f"code={body.line_code} table={body.db_table_name}",
              admin.get("id"), admin.get("username")))

    return line


@router.put("/{line_id}")
def update_line(line_id: int, body: LineUpdate, admin=Depends(require_admin)):
    """Update line details. Admin only."""
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "Nothing to update")
    # 16-Nov-2026: line and zone come from the maintenance master — the line
    # must be a master line, and sit in its own master zone.  A line that is
    # not in the master at all (NUT LIFTING) keeps its name and may be moved.
    if "line_name" in updates or "zone_id" in updates:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT line_name, zone_id FROM mes_lines WHERE id = %s", (line_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Line not found")
            zid = updates.get("zone_id", row["zone_id"])
            zone_name = None
            if zid:
                cur.execute("SELECT zone_name FROM mes_zones WHERE id = %s", (zid,))
                zr = cur.fetchone()
                zone_name = zr["zone_name"] if zr else None
        if "line_name" in updates:
            updates["line_name"] = maint_master.check_line(updates["line_name"], zone_name)
        elif zone_name and any(r["line_name"] == row["line_name"] for r in maint_master.active()):
            maint_master.check_line(row["line_name"], zone_name)

    sets   = ", ".join(f"{k} = %s" for k in updates)
    values = list(updates.values()) + [line_id]

    with get_conn() as conn:
        try:
            conn.cursor().execute(
                f"UPDATE mes_lines SET {sets}, updated_at = NOW() WHERE id = %s",
                values
            )
        except psycopg2.errors.UniqueViolation:
            # (plant_id, line_code) is UNIQUE.  Say which field clashed instead
            # of letting the panel show a bare 500.
            raise HTTPException(
                409, f"Line code '{updates.get('line_code')}' already exists in "
                     f"this plant — pick a different code.")
        # 2026-07-16 — keep is_production in sync with active_shifts so the
        # PLAN (which sums is_production shifts) automatically reflects which
        # shifts the line actually runs.  Un-ticking a shift in Active Shifts
        # now drops it from the plan; re-ticking restores it.  GAP shifts are
        # never touched (they stay non-production).
        if "active_shifts" in updates:
            active = [s.strip() for s in (updates["active_shifts"] or "").split(",") if s.strip()]
            conn.cursor().execute("""
                UPDATE mes_shift_configs
                   SET is_production = (shift_name = ANY(%s))
                 WHERE line_id = %s AND shift_name NOT LIKE 'GAP%%'
            """, (active, line_id))
        conn.cursor().execute("""
            INSERT INTO mes_audit_log (action, entity_type, entity_id, details,
                                       user_id, username)
            VALUES ('LINE_UPDATED', 'line', %s, %s, %s, %s)
        """, (line_id, str(updates), admin.get("id"), admin.get("username")))

    return {"ok": True, "message": "Line updated"}


@router.get("/{line_id}/model-ct")
def get_model_ct(line_id: int, user=Depends(get_current_user_optional)):
    """Per-model ideal cycle time for a line — drives the model-aware
    Fullscreen (plan/estimation follow the operator-selected model).
    Read-only; empty list when no per-model CT is configured."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT model_number, model_name, ideal_ct
            FROM mes_model_mappings
            WHERE line_id = %s AND ideal_ct IS NOT NULL
            ORDER BY model_number
        """, (line_id,))
        return [{"model_number": r["model_number"], "model_name": r["model_name"],
                 "ideal_ct": float(r["ideal_ct"])} for r in cur.fetchall()]


class ModelCTItem(BaseModel):
    model_number: int
    ideal_ct:     Optional[float] = None
    model_name:   Optional[str]   = None


@router.put("/{line_id}/model-ct")
def put_model_ct(line_id: int, body: List[ModelCTItem], admin=Depends(require_admin)):
    """Set per-model ideal cycle time (admin — Models tab, YWD-SS model-aware
    plan).  Upserts mes_model_mappings.ideal_ct per model_number.  ideal_ct
    None clears it (model falls back to the line CT)."""
    with get_conn() as conn:
        cur = conn.cursor()
        # 16-Nov-2026 — Model Master lines: only the CT of models already in the
        # list is set; the list itself (numbers + names) comes from Model Master.
        from routers.model_master import is_managed as _mm_managed
        _managed = _mm_managed(cur, line_id)
        for it in body:
            ct = it.ideal_ct if (it.ideal_ct and it.ideal_ct > 0) else None
            if _managed:
                # 16-Nov-2026 — the CT lives in Model Master; write it there
                cur.execute("""UPDATE mes_model_master SET ideal_ct = %s, updated_at = now()
                               WHERE line_id = %s AND model_value = %s AND is_active
                                 AND ideal_ct IS DISTINCT FROM %s""",
                            (ct, line_id, it.model_number, ct))
            cur.execute("""UPDATE mes_model_mappings SET ideal_ct = %s
                           WHERE line_id = %s AND model_number = %s""",
                        (ct, line_id, it.model_number))
            if cur.rowcount == 0 and it.model_name and not _managed:
                cur.execute("""INSERT INTO mes_model_mappings (line_id, model_number, model_name, ideal_ct)
                               VALUES (%s, %s, %s, %s)""",
                            (line_id, it.model_number, it.model_name, ct))
    return {"ok": True, "count": len(body)}


def _model_group(name: str) -> str:
    """Collapse concrete model names into a CT-band group.  INR RH / INR LH
    share one cycle time (25.7s) so they count as one plan-rate; OTR is the
    other (14.42s).  Used only for the model-aware plan view (YWD-SS)."""
    n = (name or "").upper()
    if n.startswith("INR"): return "INR"
    if n.startswith("OTR"): return "OTR"
    return (name or "—").strip()


@router.get("/{line_id}/model-plan")
def get_model_plan(line_id: int,
                   date: Optional[str] = Query(None),
                   shift: Optional[str] = Query(None),
                   user=Depends(get_current_user_optional)):
    """Model-aware plan for a line, derived READ-ONLY from the per-cycle CT
    log (nothing on the collector changes).

    Each cycle in <db_table_name>_ct_log is labelled to the nearest configured
    per-model ideal CT (mes_model_mappings.ideal_ct) — INR ~25.7s vs OTR
    ~14.42s cluster ~2x apart, so classification is robust.  A light
    majority-window smoother removes single-cycle flips.  From the resulting
    model segments we compute: changeover events, a model-aware hourly plan
    (each slot's working-time split by which model actually ran, ÷ that
    model's CT), and the changeover's impact on the shift plan.

    Fully reload-proof (reads persisted ct_log), scoped to whichever line the
    caller asks for — the dedicated FullscreenYWD screen uses it for YWD-SS."""
    rec_date = date or _date.today().isoformat()

    with get_conn() as conn:
        cur = dict_cursor(conn)
        _check_operator_access(user, line_id, conn)

        # line + ct_log table
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        lr = cur.fetchone()
        if not lr:
            raise HTTPException(404, "Line not found")
        ct_tbl = f"{lr['db_table_name']}_ct_log"
        cur.execute("SELECT to_regclass(%s) AS reg", (f"public.{ct_tbl}",))
        if not cur.fetchone()["reg"]:
            return {"enabled": False, "reason": "no ct_log", "segments": [],
                    "changeovers": [], "hourly": [], "totals": None}

        # configured per-model CT → distinct bands {ct, group}
        cur.execute("""SELECT model_name, ideal_ct FROM mes_model_mappings
                       WHERE line_id = %s AND ideal_ct IS NOT NULL""", (line_id,))
        band_by_ct = {}
        for r in cur.fetchall():
            ct = round(float(r["ideal_ct"]), 2)
            band_by_ct.setdefault(ct, _model_group(r["model_name"]))
        bands = [{"ct": ct, "group": g} for ct, g in band_by_ct.items()]
        if len(bands) < 2:
            return {"enabled": False, "reason": "need >=2 per-model CT", "segments": [],
                    "changeovers": [], "hourly": [], "totals": None}
        ct_of_group = {}
        for b in bands:
            ct_of_group.setdefault(b["group"], b["ct"])

        # resolve shift (default = shift with most cycles today)
        if not shift:
            cur.execute(f"""SELECT shift_name, count(*) c FROM {ct_tbl}
                            WHERE record_date = %s GROUP BY shift_name
                            ORDER BY c DESC LIMIT 1""", (rec_date,))
            sr = cur.fetchone()
            shift = sr["shift_name"] if sr else "A"

        # hourly slots for this shift (working_minutes excludes breaks)
        cur.execute("""SELECT slot_label, start_time, end_time, crosses_midnight,
                              working_minutes, plan_pieces, db_column_prefix, slot_order
                       FROM mes_hourly_slots
                       WHERE line_id = %s AND shift_name = %s
                       ORDER BY slot_order""", (line_id, shift))
        slots = cur.fetchall()

        # per-cycle CT stream for the day+shift
        cur.execute(f"""SELECT ts, ct_value, is_ng FROM {ct_tbl}
                        WHERE record_date = %s AND shift_name = %s
                          AND ct_value IS NOT NULL AND ct_value > 0
                        ORDER BY ts""", (rec_date, shift))
        rows = cur.fetchall()

    # ── absolute slot bounds ──
    base = datetime.fromisoformat(rec_date)
    def _slot_bounds(s):
        st, en = s["start_time"], s["end_time"]
        ds = base.replace(hour=st.hour, minute=st.minute, second=0, microsecond=0)
        de = base.replace(hour=en.hour, minute=en.minute, second=0, microsecond=0)
        if de <= ds:
            de += timedelta(days=1)
        return ds, de

    now = datetime.now()
    shift_end = max((_slot_bounds(s)[1] for s in slots), default=now)
    shift_start = min((_slot_bounds(s)[0] for s in slots), default=now)

    # ── classify each cycle to nearest band, then majority-window smooth ──
    def _nearest(v):
        return min(bands, key=lambda b: abs(v - b["ct"]))["group"]
    raw = [(r["ts"], _nearest(float(r["ct_value"])), bool(r["is_ng"])) for r in rows]
    W = 2  # +/-2 cycle window
    smoothed = []
    for i in range(len(raw)):
        window = [raw[j][1] for j in range(max(0, i-W), min(len(raw), i+W+1))]
        # majority vote
        g = max(set(window), key=window.count)
        smoothed.append((raw[i][0], g))

    # ── run-length encode into segments ──
    segments = []
    for ts, g in smoothed:
        if segments and segments[-1]["group"] == g:
            segments[-1]["end_ts"] = ts
            segments[-1]["cycles"] += 1
        else:
            segments.append({"group": g, "ct": ct_of_group.get(g),
                             "start_ts": ts, "end_ts": ts, "cycles": 1})

    # ── drop spurious short runs ──
    # End-of-shift model-test cycles and MC frame-desync blips create tiny
    # 1-5 cycle flips that would otherwise be reported as real changeovers.
    # Absorb any run below MIN_SEG cycles into the run before it (relabel to
    # that model), then re-merge adjacent same-model runs.  A genuine model
    # change lasts far longer than this, so only noise is removed.
    MIN_SEG = 15
    _clean = []
    for seg in segments:
        if _clean and (seg["cycles"] < MIN_SEG or _clean[-1]["group"] == seg["group"]):
            _clean[-1]["end_ts"] = seg["end_ts"]
            _clean[-1]["cycles"] += seg["cycles"]
        else:
            _clean.append(dict(seg))
    # a short FIRST run gets folded into the next real run
    if len(_clean) >= 2 and _clean[0]["cycles"] < MIN_SEG:
        _clean[1]["start_ts"] = _clean[0]["start_ts"]
        _clean[1]["cycles"] += _clean[0]["cycles"]
        _clean.pop(0)
    segments = _clean

    # first segment is assumed to have run from shift start
    if segments:
        segments[0]["start_ts"] = min(segments[0]["start_ts"], shift_start)

    cur_group = segments[-1]["group"] if segments else None

    # ── effective full-shift timeline (past segments + projected current model) ──
    eff = [dict(g=s["group"], ct=s["ct"],
                a=s["start_ts"], b=segments[i+1]["start_ts"] if i+1 < len(segments) else min(now, shift_end))
           for i, s in enumerate(segments)]
    if cur_group and now < shift_end:
        eff.append(dict(g=cur_group, ct=ct_of_group.get(cur_group), a=now, b=shift_end))

    def _overlap(a1, b1, a2, b2):
        lo, hi = max(a1, a2), min(b1, b2)
        return max(0.0, (hi - lo).total_seconds())

    # ── changeovers (group flips) ──
    changeovers = []
    for i in range(1, len(segments)):
        if segments[i]["group"] != segments[i-1]["group"]:
            changeovers.append({"from": segments[i-1]["group"], "to": segments[i]["group"],
                                "at": segments[i]["start_ts"].strftime("%H:%M"),
                                "ct": segments[i]["ct"]})

    # ── model-aware hourly ──
    hourly = []
    plan_full = 0.0
    by_group_work = {}   # group -> working_seconds
    for s in slots:
        ds, de = _slot_bounds(s)
        wall = (de - ds).total_seconds() or 1.0
        wm_sec = (float(s["working_minutes"] or 0)) * 60.0
        slot_plan = 0.0
        grp_overlap = {}
        for e in eff:
            ov = _overlap(ds, de, e["a"], e["b"])
            if ov <= 0 or not e["ct"]:
                continue
            frac = ov / wall
            wsec = wm_sec * frac
            slot_plan += wsec / e["ct"]
            grp_overlap[e["g"]] = grp_overlap.get(e["g"], 0.0) + ov
            by_group_work[e["g"]] = by_group_work.get(e["g"], 0.0) + wsec
        # actual OK cycles that fall in this slot
        act = sum(1 for r in rows if ds <= r["ts"] < de and not r["is_ng"])
        dom = max(grp_overlap, key=grp_overlap.get) if grp_overlap else None
        # if no model data at all for this slot, fall back to the flat plan
        if slot_plan <= 0 and (s["plan_pieces"] or 0):
            slot_plan = float(s["plan_pieces"])
        plan_full += slot_plan
        hourly.append({
            "slot_label": s["slot_label"],
            "start": s["start_time"].strftime("%H:%M"),
            "end":   s["end_time"].strftime("%H:%M"),
            "working_minutes": s["working_minutes"],
            "group": dom,
            "plan_flat": s["plan_pieces"],
            "plan": round(slot_plan),
            "actual": act,
            "started": ds <= now,
        })

    # ── totals + changeover impact ──
    total_work_sec = sum((float(s["working_minutes"] or 0)) * 60.0 for s in slots)
    # plan up to now = sum of each slot's past-portion (segments ∩ [slot_start, now])
    plan_now = 0.0
    for s in slots:
        ds, de = _slot_bounds(s)
        if ds > now:
            continue
        wall = (de - ds).total_seconds() or 1.0
        wm_sec = (float(s["working_minutes"] or 0)) * 60.0
        cap = min(de, now)
        for e in eff:
            ov = _overlap(ds, cap, e["a"], e["b"])
            if ov > 0 and e["ct"]:
                plan_now += (wm_sec * ov / wall) / e["ct"]

    actual_ok = sum(1 for r in rows if not r["is_ng"])
    first_group = segments[0]["group"] if segments else cur_group
    baseline_ct = ct_of_group.get(first_group)
    baseline = (total_work_sec / baseline_ct) if baseline_ct else 0
    if_all = {g: round(total_work_sec / c) for g, c in ct_of_group.items()}
    by_group = [{"group": g, "ct": ct_of_group.get(g),
                 "working_min": round(sec/60), "plan": round(sec/ct_of_group[g]) if ct_of_group.get(g) else 0}
                for g, sec in by_group_work.items()]

    return {
        "enabled": True,
        "date": rec_date,
        "shift": shift,
        "bands": bands,
        "current_group": cur_group,
        "current_ct": ct_of_group.get(cur_group) if cur_group else None,
        "segments": [{"group": s["group"], "ct": s["ct"],
                      "start": s["start_ts"].strftime("%H:%M"),
                      "end": (segments[i+1]["start_ts"] if i+1 < len(segments) else min(now, shift_end)).strftime("%H:%M"),
                      "cycles": s["cycles"]} for i, s in enumerate(segments)],
        "changeovers": changeovers,
        "hourly": hourly,
        "totals": {
            "actual": actual_ok,
            "plan_now": round(plan_now),
            "plan_full": round(plan_full),
            "variance": actual_ok - round(plan_now),
            "baseline_single": {"group": first_group, "plan": round(baseline)},
            "if_all": if_all,
            "by_group": by_group,
            "impact": round(plan_full - baseline),
        },
    }


@router.post("/{line_id}/provision")
def provision(line_id: int, admin=Depends(require_admin)):
    # Same lock guard as restart: a line that was just stopped still holds a
    # warm lock for ~30 s and the new collector would refuse to start.
    _wait_for_lock_release(line_id)
    try:
        result = provision_line(line_id)
        with get_conn() as conn:
            conn.cursor().execute(
                "UPDATE mes_lines SET collector_status = 'running' WHERE id = %s",
                (line_id,)
            )
        return result
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"Provisioning failed: {e}")


@router.post("/{line_id}/stop")
def stop(line_id: int, admin=Depends(require_admin)):
    result = stop_collector(line_id)
    with get_conn() as conn:
        conn.cursor().execute(
            "UPDATE mes_lines SET collector_status = 'stopped' WHERE id = %s",
            (line_id,)
        )
    return result


def _wait_for_lock_release(line_id: int, timeout_s: float = 50.0) -> None:
    """Block until this line's collector lock is gone or stale.

    collector_engine refuses to start while another collector holds a lock with
    a heartbeat newer than _HEARTBEAT_STALE_AFTER_SEC (30 s) — a guard against
    two collectors fighting over one PLC.  A restart therefore cannot simply
    stop-then-start: the old process dies instantly but its lock row stays warm
    for another half minute, and the new one exits with "Another collector is
    already running".  Wait it out instead of failing the button.
    """
    import time as _t
    deadline = _t.time() + timeout_s
    while _t.time() < deadline:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute(
                "SELECT EXTRACT(EPOCH FROM (now() - heartbeat_at)) AS age "
                "FROM mes_collector_locks WHERE line_id = %s", (line_id,))
            row = cur.fetchone()
        if not row or float(row["age"] or 0) > 31:
            return
        _t.sleep(2)


@router.post("/{line_id}/restart")
def restart(line_id: int, admin=Depends(require_admin)):
    stop_collector(line_id)
    # 2026-10-09 — stop_collector now leaves a stop flag so a plain Stop
    # sticks; a restart must not, so lift it at once and let the
    # never-die loop (or provision below) bring the collector back.
    set_stop_flag(line_id, False)
    with get_conn() as conn:
        conn.cursor().execute(
            "UPDATE mes_lines SET collector_status = 'stopped' WHERE id = %s",
            (line_id,)
        )
    _wait_for_lock_release(line_id)
    try:
        result = provision_line(line_id)
        with get_conn() as conn:
            conn.cursor().execute(
                "UPDATE mes_lines SET collector_status = 'running' WHERE id = %s",
                (line_id,)
            )
        return result
    except Exception as e:
        raise HTTPException(500, f"Restart failed: {e}")


# ── per-line CMS (camera) restart ───────────────────────────────────────────
# 2026-09-17 — operator: "jaise har line ka collector restart option hai,
# vaise hi CMS me bhi de do har line ka."
#
# CMS is ONE process serving every camera, so there is no per-line CMS to
# restart — restarting it would interrupt all 20 lines to fix one.  What a
# line actually needs is ITS cameras' recorders restarted, and CMS already
# has the mechanism: POST /api/internal/video-line with enabled=false kills
# that line's recorders (plc_monitor._kill_cam), and enabled=true lets the
# watchdog respawn them on its next tick.  This drives that pair, so the
# button behaves like the collector one without touching CMS code.
CMS_BASE = os.environ.get("CMS_BASE", "http://127.0.0.1:5555")


def _cms_video_line(line_name: str, enabled: bool) -> dict:
    import requests
    r = requests.post(f"{CMS_BASE}/api/internal/video-line",
                      json={"line": line_name, "enabled": enabled}, timeout=30)
    r.raise_for_status()
    return r.json()


@router.post("/{line_id}/cms-restart")
def cms_restart(line_id: int, admin=Depends(require_admin)):
    """Restart just this line's camera recorders."""
    import time as _t
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
        row = cur.fetchone()
    if not row or not row.get("line_name"):
        raise HTTPException(404, "Line not found")
    name = row["line_name"]

    try:
        off = _cms_video_line(name, False)
    except Exception as e:
        raise HTTPException(502, f"CMS did not accept the stop: {e}")

    stopped = (off.get("data") or off).get("stopped_recorders", 0)
    # Let the camera drop its RTSP session before reconnecting.  Single-session
    # cameras refuse a second login while the first is still open, which is how
    # a "restart" ends up leaving a line with no recording at all.
    _t.sleep(8)
    try:
        _cms_video_line(name, True)
    except Exception as e:
        # Re-enable is the half that must not be skipped — a line left disabled
        # records nothing until somebody notices.
        raise HTTPException(
            502, f"Recorders stopped but re-enable failed for {name}: {e} — "
                 f"re-enable it from Admin or run the CMS restart")
    return {"ok": True, "line": name, "stopped_recorders": stopped,
            "note": "Recorders restarted — they reconnect within ~30 s"}


# ============================================================
# MACHINE (PLC) CRUD — multiple machines per line
# ============================================================

@router.get("/{line_id}/machines")
def list_machines(line_id: int, user=Depends(get_current_user)):
    """List all PLC machines assigned to this line.
    Auto-migrates the Semi-Auto columns on first call so admin can open
    the machine list on a fresh DB without hitting a 500."""
    with get_conn() as conn:
        _ensure_semi_auto_schema(conn)
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT * FROM mes_plc_configs WHERE line_id = %s ORDER BY id",
            (line_id,)
        )
        return cur.fetchall()


@router.post("/{line_id}/machines", status_code=201)
def add_machine(line_id: int, body: MachineCreate, admin=Depends(require_admin)):
    """Add a PLC machine to the line."""
    with get_conn() as conn:
        _ensure_semi_auto_schema(conn)
        _ensure_register_count_schema(conn)
        cur = dict_cursor(conn)
        cur.execute("SELECT id FROM mes_lines WHERE id = %s", (line_id,))
        if not cur.fetchone():
            raise HTTPException(404, "Line not found")
        # 16-Nov-2026 — picked from the maintenance master; the name follows the number.
        m_no, m_tag, m_name = maint_master.machine_identity(cur, line_id, body.machine_no, body.station_tag)
        # 2026-05-29 — guard against a second main-PLC row for the same line.
        # Background: the admin form was inadvertently POSTing to this endpoint
        # (instead of PUT'ing the existing row), creating a duplicate main
        # row that silently overrode register-mode config with the form's
        # bit-mode defaults.  Reject the request loudly — caller should
        # UPDATE the existing row, not insert another.  Sub-machines (rows
        # with parent_plc_id NOT NULL) are unaffected and may add freely.
        if body.parent_plc_id is None:
            cur.execute("""
                SELECT id FROM mes_plc_configs
                WHERE line_id = %s AND parent_plc_id IS NULL
                LIMIT 1
            """, (line_id,))
            existing_main = cur.fetchone()
            if existing_main:
                raise HTTPException(
                    409,
                    f"Line already has a main PLC (id={existing_main['id']}). "
                    f"Edit it via PUT /lines/{line_id}/machines/{existing_main['id']} "
                    f"instead of POSTing a new one."
                )
        # Semi-Auto JSONB payloads — store NULL when caller didn't send anything,
        # otherwise the list as-is.  psycopg2's Json adapter handles encoding.
        sa_names_param  = Json(body.sa_register_names)  if body.sa_register_names  is not None else None
        sa_scales_param = Json(body.sa_register_scales) if body.sa_register_scales is not None else None
        cur.execute("""
            INSERT INTO mes_plc_configs
                (line_id, machine_name, machine_no, station_tag, plc_ip, plc_port, protocol,
                 ok_bit_address, ng_bit_address, status_address, model_address,
                 sensor_ok_address, process_seq_address, override_address,
                 ideal_cycle_time, max_allowed_cycle, ok_ng_pulse_min_gap,
                 count_mode, ok_data_register, ng_data_register, shift_reset_bit,
                 parent_plc_id, nf2_camera_id, machine_seq,
                 sa_enabled, sa_fetch_bit,
                 sa_part_code_addr, sa_part_code_len,
                 sa_data_addr, sa_data_len,
                 sa_time_addr, sa_time_len,
                 sa_register_names, sa_register_scales,
                 sa_shift_data_bit, sa_shift_reset_bit,
                 is_bottleneck,
                 lc_result_reg, lc_value_reg, qr_reg, reject_bit,
                 sa_result_register, sa_result_ok_value, sa_result_ng_value,
                 fi_sa_ng_bit, fi_sa_ng_bit_hold_sec, fi_fetch_bit,
                 sa_ok_bit, sa_ng_bit, sa_ng_trigger_bit)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                    %s,%s,%s,%s,
                    %s,%s,%s,
                    %s,%s, %s,%s, %s,%s, %s,%s, %s,%s, %s,%s, %s,
                    %s,%s,%s,%s,
                    %s,%s,%s, %s,%s,%s, %s,%s,%s)
            RETURNING *
        """, (line_id, m_name, m_no, m_tag, body.plc_ip, body.plc_port, body.protocol,
              body.ok_bit_address, body.ng_bit_address, body.status_address, body.model_address,
              body.sensor_ok_address, body.process_seq_address, body.override_address,
              body.ideal_cycle_time, body.max_allowed_cycle, body.ok_ng_pulse_min_gap,
              (body.count_mode or "register"), body.ok_data_register, body.ng_data_register, body.shift_reset_bit,
              body.parent_plc_id, body.nf2_camera_id, body.machine_seq,
              bool(body.sa_enabled), body.sa_fetch_bit,
              body.sa_part_code_addr, body.sa_part_code_len,
              body.sa_data_addr, body.sa_data_len,
              body.sa_time_addr, body.sa_time_len,
              sa_names_param, sa_scales_param,
              (body.sa_shift_data_bit or None), (body.sa_shift_reset_bit or None),
              bool(body.is_bottleneck),
              (body.lc_result_reg or None), (body.lc_value_reg or None),
              (body.qr_reg or None), (body.reject_bit or None),
              (body.sa_result_register or None), body.sa_result_ok_value,
              body.sa_result_ng_value,
              (body.fi_sa_ng_bit or None), body.fi_sa_ng_bit_hold_sec,
              (body.fi_fetch_bit or None),
              (body.sa_ok_bit or None), (body.sa_ng_bit or None),
              (body.sa_ng_trigger_bit or None)))
        machine = cur.fetchone()
        # Auto-set as dashboard PLC if it's the first one — but ONLY for
        # main machines (sub-machines must never become the dashboard PLC).
        if body.parent_plc_id is None:
            conn.cursor().execute("""
                UPDATE mes_lines SET dashboard_plc_id = %s
                WHERE id = %s AND dashboard_plc_id IS NULL
            """, (machine["id"], line_id))
    return machine


@router.put("/{line_id}/machines/{plc_id}")
def update_machine(line_id: int, plc_id: int, body: MachineCreate, admin=Depends(require_admin)):
    """Update a PLC machine's config."""
    with get_conn() as conn:
        _ensure_semi_auto_schema(conn)
        _ensure_register_count_schema(conn)
        cur = dict_cursor(conn)
        cur.execute("SELECT id FROM mes_plc_configs WHERE id = %s AND line_id = %s", (plc_id, line_id))
        if not cur.fetchone():
            raise HTTPException(404, "Machine not found")
        # 16-Nov-2026 — picked from the maintenance master; the name follows the number.
        m_no, m_tag, m_name = maint_master.machine_identity(cur, line_id, body.machine_no, body.station_tag, plc_id)
        sa_names_param  = Json(body.sa_register_names)  if body.sa_register_names  is not None else None
        sa_scales_param = Json(body.sa_register_scales) if body.sa_register_scales is not None else None
        conn.cursor().execute("""
            UPDATE mes_plc_configs SET
                machine_name=%s, machine_no=%s, station_tag=%s, plc_ip=%s, plc_port=%s, protocol=%s,
                ok_bit_address=%s, ng_bit_address=%s, status_address=%s, model_address=%s,
                sensor_ok_address=%s, process_seq_address=%s, override_address=%s,
                ideal_cycle_time=%s, max_allowed_cycle=%s, ok_ng_pulse_min_gap=%s,
                count_mode=%s, ok_data_register=%s, ng_data_register=%s, shift_reset_bit=%s,
                parent_plc_id=%s, nf2_camera_id=%s, machine_seq=%s,
                sa_enabled=%s, sa_fetch_bit=%s,
                sa_part_code_addr=%s, sa_part_code_len=%s,
                sa_data_addr=%s, sa_data_len=%s,
                sa_time_addr=%s, sa_time_len=%s,
                sa_register_names=%s, sa_register_scales=%s,
                sa_shift_data_bit=%s, sa_shift_reset_bit=%s,
                is_bottleneck=%s,
                lc_result_reg=%s, lc_value_reg=%s, qr_reg=%s, reject_bit=%s,
                sa_result_register=%s, sa_result_ok_value=%s, sa_result_ng_value=%s,
                fi_sa_ng_bit=%s, fi_sa_ng_bit_hold_sec=%s, fi_fetch_bit=%s,
                sa_ok_bit=%s, sa_ng_bit=%s, sa_ng_trigger_bit=%s,
                updated_at=NOW()
            WHERE id=%s
        """, (m_name, m_no, m_tag, body.plc_ip, body.plc_port, body.protocol,
              body.ok_bit_address, body.ng_bit_address, body.status_address, body.model_address,
              body.sensor_ok_address, body.process_seq_address, body.override_address,
              body.ideal_cycle_time, body.max_allowed_cycle, body.ok_ng_pulse_min_gap,
              (body.count_mode or "register"), body.ok_data_register, body.ng_data_register, body.shift_reset_bit,
              body.parent_plc_id, body.nf2_camera_id, body.machine_seq,
              bool(body.sa_enabled), body.sa_fetch_bit,
              body.sa_part_code_addr, body.sa_part_code_len,
              body.sa_data_addr, body.sa_data_len,
              body.sa_time_addr, body.sa_time_len,
              sa_names_param, sa_scales_param,
              (body.sa_shift_data_bit or None), (body.sa_shift_reset_bit or None),
              bool(body.is_bottleneck),
              (body.lc_result_reg or None), (body.lc_value_reg or None),
              (body.qr_reg or None), (body.reject_bit or None),
              (body.sa_result_register or None), body.sa_result_ok_value,
              body.sa_result_ng_value,
              (body.fi_sa_ng_bit or None), body.fi_sa_ng_bit_hold_sec,
              (body.fi_fetch_bit or None),
              (body.sa_ok_bit or None), (body.sa_ng_bit or None),
              (body.sa_ng_trigger_bit or None),
              plc_id))
    return {"ok": True}


@router.delete("/{line_id}/machines/{plc_id}")
def delete_machine(line_id: int, plc_id: int, admin=Depends(require_admin)):
    """Remove a PLC machine. Dashboard PLC is cleared if this was the selected one."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id FROM mes_plc_configs WHERE id = %s AND line_id = %s", (plc_id, line_id))
        if not cur.fetchone():
            raise HTTPException(404, "Machine not found")
        # Clear dashboard selection if this machine was selected
        conn.cursor().execute(
            "UPDATE mes_lines SET dashboard_plc_id = NULL WHERE id = %s AND dashboard_plc_id = %s",
            (line_id, plc_id)
        )
        conn.cursor().execute("DELETE FROM mes_plc_configs WHERE id = %s", (plc_id,))
    return {"ok": True}


# ── Dashboard PLC selection ───────────────────────────────────

@router.put("/{line_id}/dashboard-plc")
def set_dashboard_plc(line_id: int, body: DashboardPlcSet, admin=Depends(require_admin)):
    """Set which machine is the dashboard/fullscreen data source."""
    with get_conn() as conn:
        if body.plc_id:
            cur = dict_cursor(conn)
            cur.execute(
                "SELECT id FROM mes_plc_configs WHERE id = %s AND line_id = %s",
                (body.plc_id, line_id)
            )
            if not cur.fetchone():
                raise HTTPException(404, "Machine not found or doesn't belong to this line")
        conn.cursor().execute(
            "UPDATE mes_lines SET dashboard_plc_id = %s, updated_at = NOW() WHERE id = %s",
            (body.plc_id, line_id)
        )
    return {"ok": True}


# ── Planning ──────────────────────────────────────────────────

# 2026-05-18 perf — these used to fire ALTER TABLE on every /realtime
# poll (every 3s).  Even as no-ops they take a DDL lock + round-trip,
# adding 100-300ms of buffering.  Cached per process now — first call
# does the migration, every subsequent call is an in-memory bool check.
_PLANNED_TAKT_COL_READY  = False
_ENERGY_PER_PART_COL_READY = False


def _cols_present(conn, table: str, cols) -> bool:
    """2026-10-09 — lock-free catalog check.  `ALTER TABLE … ADD COLUMN IF NOT
    EXISTS` takes ACCESS EXCLUSIVE even when every column exists, so on the
    hot tables (mes_plc_configs, mes_lines) it timed out over and over — 69
    times in the first hour after the 9-Oct 12:35 restart — and every request
    that hit it waited 3 s with the readers queued behind it.  Reading
    pg_attribute takes no lock on the table."""
    try:
        cur = conn.cursor()
        cur.execute("""SELECT attname FROM pg_attribute
                        WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped""",
                    (table,))
        have = {r[0] for r in cur.fetchall()}
        cur.close()
        return bool(have) and all(c in have for c in cols)
    except Exception:
        try: conn.rollback()
        except Exception: pass
        return False


@once
def _ensure_planned_takt_column(conn) -> None:
    """Idempotent — adds the planned_takt_time column on first call.
    Cached after first success so subsequent polls skip the DDL trip."""
    global _PLANNED_TAKT_COL_READY
    if _PLANNED_TAKT_COL_READY:
        return
    if _cols_present(conn, "mes_lines", ["planned_takt_time"]):
        _PLANNED_TAKT_COL_READY = True
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            ALTER TABLE mes_lines
            ADD COLUMN IF NOT EXISTS planned_takt_time NUMERIC(8,2)
        """)
        conn.commit()
        cur.close()
        _PLANNED_TAKT_COL_READY = True
    except Exception:
        # Best effort — older Postgres versions without IF NOT EXISTS
        # already errored on the column being present; harmless.
        try: conn.rollback()
        except Exception: pass


def _ensure_energy_per_part_column(conn) -> None:
    """Idempotent — adds the energy_per_part column on first call.

    2026-05-16 — Operator wants a static "kWh per part" number on the
    main-line Fullscreen.  No live energy ingestion (PLM91 meters dead
    since March, no collector restart planned right now).  Admin sets
    this field per line based on shop-floor knowledge / nameplate math;
    the dashboard surfaces it as a small KPI card so quality / costing
    teams can read it at a glance.

    Cached after first success — see _ensure_planned_takt_column note.
    """
    global _ENERGY_PER_PART_COL_READY
    if _ENERGY_PER_PART_COL_READY:
        return
    # 2026-10-07 — catalog check FIRST.  `ADD COLUMN IF NOT EXISTS` takes an
    # ACCESS EXCLUSIVE lock on mes_lines even when the column exists, and this
    # flag was only set after the ALTER succeeded.  After the 13:46 restart the
    # ALTER kept losing to the readers (lock timeout), so EVERY /realtime call
    # re-issued it and every mes_lines read queued behind it: 100+ lock
    # waiters, "connection pool exhausted", 500s on all dashboards.  The column
    # exists, so a lock-free catalog lookup ends it here.
    try:
        _c = conn.cursor()
        _c.execute("SELECT 1 FROM pg_attribute WHERE attrelid = 'mes_lines'::regclass "
                   "AND attname = 'energy_per_part' AND NOT attisdropped")
        _have = _c.fetchone() is not None
        _c.close()
        if _have:
            _ENERGY_PER_PART_COL_READY = True
            return
    except Exception:
        try: conn.rollback()
        except Exception: pass
    try:
        cur = conn.cursor()
        cur.execute("""
            ALTER TABLE mes_lines
            ADD COLUMN IF NOT EXISTS energy_per_part NUMERIC(10,4)
        """)
        conn.commit()
        cur.close()
        _ENERGY_PER_PART_COL_READY = True
    except Exception:
        try: conn.rollback()
        except Exception: pass


_SEMI_AUTO_SCHEMA_READY = False


def _ensure_semi_auto_schema(conn) -> None:
    """Idempotent migration for Semi-Auto data-capture on sub-machines.
    Adds optional columns to mes_plc_configs + creates the
    mes_submachine_data_log table with appropriate indexes.

    2026-08-17 — RUNS ONCE PER PROCESS, not on every endpoint hit.
    The old docstring claimed it was "safe to call on every endpoint hit —
    Postgres skips the work if already present".  That is true of the WORK and
    false of the LOCK: `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` still takes an
    ACCESS EXCLUSIVE lock on mes_plc_configs even when every column is already
    there.  Normally it is granted instantly and nobody notices.

    On 2026-08-17 two clip-lookup connections went idle-in-transaction while
    holding a lock on that table.  This ALTER queued behind them for an
    ACCESS EXCLUSIVE — and because the Postgres lock queue is FIFO, every
    ordinary `SELECT * FROM mes_plc_configs` that arrived afterwards queued
    behind the ALTER, even though the readers were compatible with each other.
    146 queries blocked, 194 connections, and every line's dashboard went dark.

    The table is the hottest one in the system (each dashboard reads it per
    line), so it must not be handed an exclusive lock request per request.
    The guard mirrors _ENERGY_PER_PART_COL_READY directly above.
    """
    global _SEMI_AUTO_SCHEMA_READY
    if _SEMI_AUTO_SCHEMA_READY:
        return
    if (_cols_present(conn, "mes_plc_configs",
                      ["sa_enabled", "sa_fetch_bit", "sa_part_code_addr", "sa_part_code_len",
                       "sa_data_addr", "sa_data_len", "sa_time_addr", "sa_time_len",
                       "sa_register_names", "sa_register_scales", "sa_shift_data_bit",
                       "sa_shift_reset_bit", "is_bottleneck"])
            and _cols_present(conn, "mes_submachine_data_log", ["sub_plc_id", "data_values"])):
        _SEMI_AUTO_SCHEMA_READY = True          # nothing to add: no ALTER, no lock
        return
    try:
        cur = conn.cursor()
        # Never queue for the lock.  If something else holds mes_plc_configs we
        # would rather this migration fail and retry on the next call than
        # become the head of a queue that stalls every reader behind it.
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""
            ALTER TABLE mes_plc_configs
              ADD COLUMN IF NOT EXISTS sa_enabled          BOOLEAN     NOT NULL DEFAULT FALSE,
              ADD COLUMN IF NOT EXISTS sa_fetch_bit        VARCHAR(20),
              ADD COLUMN IF NOT EXISTS sa_part_code_addr   VARCHAR(20),
              ADD COLUMN IF NOT EXISTS sa_part_code_len    INTEGER,
              ADD COLUMN IF NOT EXISTS sa_data_addr        VARCHAR(20),
              ADD COLUMN IF NOT EXISTS sa_data_len         INTEGER,
              ADD COLUMN IF NOT EXISTS sa_time_addr        VARCHAR(20),
              ADD COLUMN IF NOT EXISTS sa_time_len         INTEGER,
              ADD COLUMN IF NOT EXISTS sa_register_names   JSONB,
              ADD COLUMN IF NOT EXISTS sa_register_scales  JSONB,
              -- 2026-08-06 — SHIFT-WISE Semi-Auto capture (operator spec:
              -- "jaise baaki machines mein D-bit se data lete aur agli shift
              -- se pehle reset karte hain, waise hi semi auto mein bhi").
              -- sa_shift_data_bit : the D-bit whose rising edge means "the
              --   shift's accumulated data block is ready to be read".  Read
              --   once per shift instead of once per cycle.
              -- sa_shift_reset_bit: the L-bit the collector pulses AFTER the
              --   shift's data has been stored and BEFORE the next shift
              --   starts, so the PLC zeroes that block for the new shift.
              --   Mirrors the existing register-mode shift_reset_bit (L110)
              --   pattern, but scoped to the Semi-Auto data block.
              ADD COLUMN IF NOT EXISTS sa_shift_data_bit   VARCHAR(20),
              ADD COLUMN IF NOT EXISTS sa_shift_reset_bit  VARCHAR(20),
              ADD COLUMN IF NOT EXISTS is_bottleneck       BOOLEAN     NOT NULL DEFAULT FALSE
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_submachine_data_log (
                id            BIGSERIAL   PRIMARY KEY,
                sub_plc_id    INTEGER     NOT NULL,
                line_id       INTEGER,
                record_date   DATE,
                shift_name    VARCHAR(10),
                cycle_seq     INTEGER,
                ts_plc        TIMESTAMPTZ,
                ts_server     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                part_code     VARCHAR(80),
                model_number  INTEGER,
                model_name    VARCHAR(120),
                data_values   JSONB       NOT NULL,
                created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS ix_mes_submachine_data_log_sub_ts
                ON mes_submachine_data_log (sub_plc_id, ts_server DESC)
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS ix_mes_submachine_data_log_part
                ON mes_submachine_data_log (part_code)
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS ix_mes_submachine_data_log_date_shift
                ON mes_submachine_data_log (record_date, shift_name)
        """)
        conn.commit()
        cur.close()
        _SEMI_AUTO_SCHEMA_READY = True
    except Exception as exc:
        try: conn.rollback()
        except Exception: pass
        # Flag stays False so a genuine failure is retried — but a lock timeout
        # now costs 3 s on one request instead of stalling every reader.
        print(f"[SEMI-AUTO] schema ensure failed (will retry on next call): {exc}")


def _ensure_register_count_schema(conn) -> None:
    """Idempotent migration for register-mirror counting (2026-05-30).

    Mirrors collector_engine._ensure_register_count_schema_collector for
    the columns this router writes.  Adds count_mode / ok_data_register /
    ng_data_register / shift_reset_bit to mes_plc_configs so add/update
    machine never 500s if the collector migration hasn't run yet (admin
    may save a machine before the collector is restarted).  Purely
    additive (ADD COLUMN IF NOT EXISTS) → bit-mode machines untouched,
    zero regression.  The mes_shift_count_archive table is owned and
    created by the collector; the API never writes it."""
    if _cols_present(conn, "mes_plc_configs",
                     ["count_mode", "ok_data_register", "ng_data_register", "shift_reset_bit"]):
        return                                   # 2026-10-09 — no ALTER, no lock
    try:
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""
            ALTER TABLE mes_plc_configs
              ADD COLUMN IF NOT EXISTS count_mode        VARCHAR(20) DEFAULT 'bit',
              ADD COLUMN IF NOT EXISTS ok_data_register  VARCHAR(20),
              ADD COLUMN IF NOT EXISTS ng_data_register  VARCHAR(20),
              ADD COLUMN IF NOT EXISTS shift_reset_bit   VARCHAR(20)
        """)
        conn.commit()
        cur.close()
    except Exception as exc:
        try: conn.rollback()
        except Exception: pass
        print(f"[REG-COUNT] schema ensure failed (will retry on next call): {exc}")


@router.get("/{line_id}/planning")
def get_planning(line_id: int, user=Depends(get_current_user)):
    """Return ideal cycle time + planned takt time + energy per part
    + shift plan breakdown."""
    with get_conn() as conn:
        _ensure_planned_takt_column(conn)
        _ensure_energy_per_part_column(conn)
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT id, planned_takt_time, energy_per_part "
            "  FROM mes_lines WHERE id = %s",
            (line_id,),
        )
        ln = cur.fetchone()
        if not ln:
            raise HTTPException(404, "Line not found")
        planned_takt    = float(ln["planned_takt_time"]) if ln.get("planned_takt_time") is not None else None
        energy_per_part = float(ln["energy_per_part"])   if ln.get("energy_per_part")   is not None else None
        cur.execute("""
            SELECT COALESCE(ideal_cycle_time, 15.0) AS ideal_cycle_time
            FROM mes_plc_configs
            WHERE line_id = %s AND parent_plc_id IS NULL
            ORDER BY id LIMIT 1
        """, (line_id,))
        plc = cur.fetchone()
        ideal_ct = float(plc["ideal_cycle_time"]) if plc else 15.0
        cur.execute("""
            SELECT shift_name, start_time, end_time, working_minutes, total_plan
            FROM mes_shift_configs
            WHERE line_id = %s
            ORDER BY shift_name
        """, (line_id,))
        shifts = cur.fetchall()
        return {
            "ideal_ct":        ideal_ct,
            "planned_takt":    planned_takt,
            "energy_per_part": energy_per_part,
            "shifts":          shifts
        }


@router.put("/{line_id}/planning")
def save_planning(line_id: int, body: PlanningUpdate, admin=Depends(require_admin)):
    """Save ideal cycle time + (optionally) planned takt time.
    If recalculate=True, also updates total_plan on all production shifts."""
    if body.ideal_ct <= 0:
        raise HTTPException(400, "ideal_ct must be > 0")
    if body.planned_takt is not None and body.planned_takt <= 0:
        raise HTTPException(400, "planned_takt must be > 0 if provided")
    if body.energy_per_part is not None and body.energy_per_part < 0:
        raise HTTPException(400, "energy_per_part must be ≥ 0 if provided")
    with get_conn() as conn:
        _ensure_planned_takt_column(conn)
        _ensure_energy_per_part_column(conn)
        cur = dict_cursor(conn)
        conn.cursor().execute(
            "UPDATE mes_lines SET ideal_cycle_time = %s, updated_at = NOW() WHERE id = %s",
            (body.ideal_ct, line_id)
        )
        if body.planned_takt is not None:
            conn.cursor().execute(
                "UPDATE mes_lines SET planned_takt_time = %s, updated_at = NOW() WHERE id = %s",
                (body.planned_takt, line_id)
            )
        if body.energy_per_part is not None:
            conn.cursor().execute(
                "UPDATE mes_lines SET energy_per_part = %s, updated_at = NOW() WHERE id = %s",
                (body.energy_per_part, line_id)
            )
        if body.recalculate:
            cur.execute("""
                SELECT id, working_minutes FROM mes_shift_configs
                WHERE line_id = %s AND is_production = true
                  AND shift_name NOT LIKE 'GAP%%'
            """, (line_id,))
            for s in cur.fetchall():
                new_plan = int(s["working_minutes"] * 60 / body.ideal_ct)
                conn.cursor().execute(
                    "UPDATE mes_shift_configs SET total_plan = %s WHERE id = %s",
                    (new_plan, s["id"])
                )
        # Audit-trail: who saved which planning values
        try:
            details = (
                f"ideal_ct={body.ideal_ct}"
                + (f" takt={body.planned_takt}"      if body.planned_takt      is not None else "")
                + (f" kWh/part={body.energy_per_part}" if body.energy_per_part is not None else "")
                + (" recalculated" if body.recalculate else "")
            )
            conn.cursor().execute("""
                INSERT INTO mes_audit_log (action, entity_type, entity_id, details,
                                           user_id, username)
                VALUES ('PLANNING_SAVED', 'line', %s, %s, %s, %s)
            """, (line_id, details, admin.get("id"), admin.get("username")))
        except Exception as _e:
            print(f"[AUDIT] planning save failed: {_e}")
    return {"ok": True, "message": "Planning saved"}

# ── Status History Log ───────────────────────────────────────

class StatusLogEntry(BaseModel):
    record_date: str          # "YYYY-MM-DD"
    shift_name:  str
    status:      str
    ts:          float        # Unix ms (epoch milliseconds)
    nowminfrac:  float        # hours*60 + min + sec/60


@router.get("/{line_id}/status-log")
def get_status_log(
    line_id:     int,
    date:        str = None,  # YYYY-MM-DD; defaults to today
    shift:       str = None,
    user=Depends(get_current_user_optional),
):
    """Return all status-log entries for a line on a given date (whole day by default)."""
    from datetime import date as _date
    target = date or str(_date.today())
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _check_operator_access(user, line_id, conn)
        if shift:
            cur.execute("""
                SELECT ts, nowminfrac, status, shift_name
                FROM mes_status_log
                WHERE line_id = %s AND record_date = %s AND shift_name = %s
                ORDER BY ts ASC
            """, (line_id, target, shift))
        else:
            cur.execute("""
                SELECT ts, nowminfrac, status, shift_name
                FROM mes_status_log
                WHERE line_id = %s AND record_date = %s
                ORDER BY ts ASC
            """, (line_id, target))
        rows = cur.fetchall()
        base = [
            {
                "ts":         r["ts"].timestamp() * 1000,   # → epoch ms for JS
                "nowMinFrac": float(r["nowminfrac"]),
                "status":     r["status"],
                "shift":      r["shift_name"],
            }
            for r in rows
        ]
        # ANDON-covered lines: overlay the andon calls onto the timeline, each
        # as the status of ITS button (Maintenance/Toolroom → BREAKDOWN,
        # Material → MATERIAL_WAIT, Other Loss → OTHER_LOSS, Quality →
        # QUALITY_ISSUE, Model Setup → MODEL_SETUP), completed + in-progress,
        # so the timeline matches the andon-driven status/loss.  2026-10-06 —
        # used to overlay breakdown calls only.  Non-breakdown andon time in a
        # shift's first 5 min stays the collector's MODEL_SETUP, exactly as the
        # loss numbers count it.  Collector points strictly inside a segment
        # are dropped; a segment's end restores the collector status that
        # resumes after it.  Guarded.
        try:
            from routers.andon import (andon_line_set, andon_status_intervals,
                                       BREAKDOWN_STATUSES, SHIFT_START_SETUP_S,
                                       _norm as _anorm)
            cur.execute("SELECT line_name FROM mes_lines WHERE id=%s", (line_id,))
            _lname = (cur.fetchone() or {}).get("line_name")
            if base and _lname and _anorm(_lname) in andon_line_set():
                from datetime import datetime as _dt2, timedelta as _td2
                # (start, end, status, calls) — the call's own status
                # (MAINTENANCE / TOOLROOM / QUALITY_ISSUE …) + every open call
                _segs = andon_status_intervals(
                    _lname, _dt2.now() - _td2(hours=24), _dt2.now())
                # shift-start setup windows of the target day (and the day
                # before, for a night shift still on the 24 h window)
                _carve = []
                try:
                    cur.execute("SELECT start_time FROM mes_shift_configs WHERE line_id=%s",
                                (line_id,))
                    _d0 = _dt2.strptime(str(target)[:10], "%Y-%m-%d").date()
                    for _r in cur.fetchall():
                        if not _r.get("start_time"):
                            continue
                        for _dd in (_d0 - _td2(days=1), _d0):
                            _w0 = _dt2.combine(_dd, _r["start_time"])
                            _carve.append((_w0, _w0 + _td2(seconds=SHIFT_START_SETUP_S)))
                except Exception:
                    _carve = []
                _pieces = []
                for (sa, sb, sc, scalls) in _segs:
                    parts = [(sa, sb)]
                    if sc not in BREAKDOWN_STATUSES:
                        for (w0, w1) in _carve:
                            nxt = []
                            for (x, y) in parts:
                                if y <= w0 or x >= w1:
                                    nxt.append((x, y))
                                    continue
                                if x < w0:
                                    nxt.append((x, w0))
                                if y > w1:
                                    nxt.append((w1, y))
                            parts = nxt
                    _pieces += [(x, y, sc, scalls) for (x, y) in parts if y > x]
                _pieces.sort(key=lambda t: t[0])
                if _pieces:
                    _ivms = [(x.timestamp() * 1000, y.timestamp() * 1000, c, cl)
                             for x, y, c, cl in _pieces]

                    def _status_at(t):
                        s = "RUNNING"
                        for p in base:
                            if p["ts"] <= t:
                                s = p["status"]
                            else:
                                break
                        return s
                    _sh = base[0]["shift"]

                    # 2026-10-07 — nowMinFrac = minutes since LOCAL midnight,
                    # exactly as the collector writes it.  The dashboard places
                    # every timeline point by nowMinFrac, and these overlay
                    # points used to carry 0.0: A-shift andon segments fell
                    # outside the shift (never drawn) and B-shift ones all piled
                    # up at 00:00 — so the timeline never showed the calls.
                    def _mf(ms):
                        d = _dt2.fromtimestamp(ms / 1000.0)
                        return round(d.hour * 60 + d.minute + d.second / 60.0
                                     + d.microsecond / 60e6, 6)
                    kept = [p for p in base
                            if not any(x < p["ts"] < y for (x, y, _, _c) in _ivms)]
                    _starts = {x for (x, _, _, _c) in _ivms}
                    extra = []
                    for (x, y, st, cl) in _ivms:
                        # `andon` = every call open in this segment, for the
                        # timeline tooltip ("Quality + Maintenance").
                        extra.append({"ts": x, "nowMinFrac": _mf(x),
                                      "status": st, "shift": _sh, "andon": cl})
                        if y not in _starts:          # next segment takes over here
                            extra.append({"ts": y, "nowMinFrac": _mf(y),
                                          "status": _status_at(y), "shift": _sh})
                    base = sorted(kept + extra, key=lambda p: p["ts"])
        except Exception as _abx:
            print(f"[LINES] andon timeline overlay skipped: {_abx}")
    return base


@router.post("/{line_id}/status-log", status_code=410)
def append_status_log(line_id: int, body: StatusLogEntry, user=Depends(get_current_user)):
    """DEPRECATED — frontend writes are forbidden as of 2026-05-15.

    The collector (collector_engine.py::_update_status / _write_status_log)
    reads the PLC status bit at 30 ms cadence and is the SOLE writer of
    mes_status_log.  Any browser tab that still tries to POST here gets
    HTTP 410 Gone so a stale page can never inject phantom timeline rows
    (the original bug: 10 dashboards × 3 s poll × debounce jitter =
    timeline filled with bogus IDLE / BREAKDOWN chunks even while the
    cycle count incremented normally).

    Logged so we can spot which old client / IP is still trying to write.
    """
    print(f"[STATUS-LOG-POST-BLOCKED] line={line_id} status={body.status!r} "
          f"shift={body.shift_name!r} — stale client, refuse write", flush=True)
    raise HTTPException(
        status_code=410,
        detail=(
            "frontend writes to mes_status_log are disabled — "
            "collector is the only authoritative writer. "
            "Hard-refresh the dashboard to load the read-only client."
        ),
    )


# ── OT Config ────────────────────────────────────────────────

class OTConfigEntry(BaseModel):
    shift_name:    str
    ot_start_time: Optional[str] = None
    ot_end_time:   Optional[str] = None
    ot_plan:       Optional[int] = None   # manual OT target (pcs) for the shift's OT window

class OTActiveBody(BaseModel):
    shift: Optional[str] = None   # None / null = deactivate OT


@router.get("/{line_id}/cycle-extremes")
def get_cycle_extremes(
    line_id: int,
    date:    str = None,    # YYYY-MM-DD; defaults to today
    shift:   str = None,    # e.g. "A"; if omitted, current open shift
    user=Depends(get_current_user_optional),
):
    """Return the slowest + fastest cycles of the (date, shift) window.

    2026-05-15 — Department review asked for a side-box on Fullscreen
    showing the shift's min/max cycle time; clicking either should
    surface the part_code + timestamp + cycle video for that exact
    cycle.  This endpoint resolves min/max from the per-line ct_log
    table so the click target is a real cycle row (not just the
    aggregated min_ct/max_ct on the shift row).
    """
    from datetime import date as _date
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _check_operator_access(user, line_id, conn)
        cur.execute(
            "SELECT db_table_name FROM mes_lines WHERE id = %s",
            (line_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Line not found")
        base = row["db_table_name"]
        ct_table = f"{base}_ct_log"

        # 2026-09-14 — Guard unprovisioned lines (per-line table never created).
        # The shift-resolve query below reads {base} directly (outside the
        # try/except further down), so a missing table raised UndefinedTable →
        # HTTP 500 on every 15s poll for lines 37/39/40/41. Return empty here.
        cur.execute("SELECT to_regclass(%s) AS reg", (base,))
        if not (base and cur.fetchone()["reg"]):
            return {"min": None, "max": None, "shift": shift,
                    "date": date or str(_date.today())}

        target_date = date or str(_date.today())
        params      = [target_date]
        where       = "record_date = %s"
        if shift:
            where  += " AND shift_name = %s"
            params.append(shift)
        else:
            # No shift supplied → use the current open shift from
            # the row pinned on mes_lines.  Falls back to the most
            # recent shift in ct_log if nothing pinned.
            cur.execute(
                f"SELECT shift_name FROM {base} "
                f"WHERE id = (SELECT current_shift_row_id FROM mes_lines WHERE id=%s)",
                (line_id,),
            )
            r = cur.fetchone()
            if r and r.get("shift_name"):
                where += " AND shift_name = %s"
                params.append(r["shift_name"])

        # Fetch min + max in two cheap queries (idx on record_date helps).
        try:
            cur.execute(
                f"""SELECT ts, ct_value, part_code, is_ng, cycle_seq, shift_name
                      FROM {ct_table}
                     WHERE {where} AND ct_value IS NOT NULL AND ct_value > 0
                  ORDER BY ct_value ASC, ts DESC
                     LIMIT 1""",
                tuple(params),
            )
            min_row = cur.fetchone()
            cur.execute(
                f"""SELECT ts, ct_value, part_code, is_ng, cycle_seq, shift_name
                      FROM {ct_table}
                     WHERE {where} AND ct_value IS NOT NULL AND ct_value > 0
                  ORDER BY ct_value DESC, ts DESC
                     LIMIT 1""",
                tuple(params),
            )
            max_row = cur.fetchone()
        except Exception as e:
            # Table doesn't exist for this line yet (no data) — return nulls.
            return {"min": None, "max": None, "shift": shift, "date": target_date,
                    "error": str(e)}

        def _pack(r):
            if not r:
                return None
            return {
                "ts":         r["ts"].isoformat() if r["ts"] else None,
                "ct_value":   float(r["ct_value"]) if r["ct_value"] is not None else None,
                "part_code":  (r.get("part_code") or "").strip().rstrip(":"),
                "is_ng":      bool(r.get("is_ng")),
                "cycle_seq":  r.get("cycle_seq"),
                "shift_name": r.get("shift_name"),
            }
        return {
            "min":   _pack(min_row),
            "max":   _pack(max_row),
            "shift": shift,
            "date":  target_date,
        }


@router.get("/{line_id}/hourly-loss-breakdown")
def get_hourly_loss_breakdown(
    line_id: int,
    date:    str = None,    # YYYY-MM-DD; defaults to today
    shift:   str = None,    # e.g. "A"; required
    user=Depends(get_current_user_optional),
):
    """Return per-hourly-slot breakdown of every loss bucket
    (Breakdown / Quality / Material / Setup / Change Over / Speed / Others).

    Drives the "click on Loss Distribution → expand to hourly breakup"
    modal on the operator Fullscreen page.

    Algorithm:
      1. Pull all status-log events for the line on (date, shift).
      2. Walk consecutive pairs → each pair is a (status, duration_seconds)
         span.  The status is mapped to a loss bucket via
         mes_status_mappings.
      3. Bucket the span into hourly slots (mes_hourly_slots) — if a
         span crosses a slot boundary, we split the seconds across both.
      4. Return one row per slot with seconds for each loss category,
         plus a total row at the end.

    Output shape:
        {
          "slots": [
            { "slot_label":"08:30-09:30", "start":"08:30", "end":"09:30",
              "loss_breakdown":120, "loss_quality":0, "loss_material":0,
              "loss_setup":300, "loss_change_over":0, "loss_speed":15,
              "loss_others":0, "total_loss":435 },
            ...
          ],
          "totals": { ...same keys... }
        }
    """
    from datetime import date as _date
    if not shift:
        raise HTTPException(400, "shift is required (e.g. 'A')")
    target_date = date or str(_date.today())


    with get_conn() as conn:
        cur = dict_cursor(conn)
        _check_operator_access(user, line_id, conn)
        return _hourly_loss_core(cur, line_id, target_date, shift)


def _hourly_loss_core(cur, line_id: int, target_date: str, shift: str) -> dict:
    """Per-slot losses of one line / date / shift (the body of
    /hourly-loss-breakdown, shared with the realtime Loss Distribution card,
    the Hourly Report / Shift Compile / PEFF slot losses and Historical → Losses)."""
    from datetime import date as _date, datetime as _dt, time as _t, timedelta
    LOSS_KEYS = ["breakdown","quality","material","setup",
                 "change_over","speed","others","power"]     # 2026-12-03: + power cut


    # 1. Fetch status mappings for this line — name → loss_type
    cur.execute("""
        SELECT status_name, COALESCE(loss_type,'') AS loss_type
          FROM mes_status_mappings
         WHERE line_id = %s
    """, (line_id,))
    name_to_loss = { r["status_name"]: (r["loss_type"] or "").lower()
                     for r in cur.fetchall() }

    # 2. Fetch hourly slots for this shift (ordered)
    cur.execute("""
        SELECT slot_label, start_time, end_time, crosses_midnight,
               working_minutes, slot_order, plan_pieces, db_column_prefix
          FROM mes_hourly_slots
         WHERE line_id = %s AND shift_name = %s
         ORDER BY slot_order
    """, (line_id, shift))
    slots = [dict(r) for r in cur.fetchall()]
    # 2026-10-21 — an OT slot (slot_order >= 900) is permanent in the slot master,
    # so the Hourly Loss Breakup listed "17:15-18:20 OT" etc. on every shift.
    # Keep it only when OT is ON for this running shift or the OT slot made
    # parts — the rule the Dashboard hourly table and the Hourly Report use.
    if any(int(s.get("slot_order") or 0) >= 900 for s in slots):
        try:
            cur.execute("SELECT db_table_name, ot_active_shift FROM mes_lines WHERE id = %s", (line_id,))
            _lm = cur.fetchone() or {}
            _otrow = None
            _ott = (_lm.get("db_table_name") or "").strip()
            if re.match(r"^[a-z0-9_]+$", _ott):
                cur.execute(f"SELECT * FROM {_ott} WHERE record_date = %s AND shift_name = %s "
                            f"ORDER BY id DESC LIMIT 1", (target_date, shift))
                _otrow = cur.fetchone()
            _ot_on = (str(_lm.get("ot_active_shift") or "") == str(shift)
                      and _otrow is not None and not _otrow.get("is_shift_completed"))

            def _ot_ran(sl):
                pre = (sl.get("db_column_prefix") or "").strip()
                return bool(_otrow is not None and pre and int(_otrow.get(f"{pre}_actual") or 0) > 0)
            slots = [sl for sl in slots
                     if int(sl.get("slot_order") or 0) < 900 or _ot_on or _ot_ran(sl)]
        except Exception as _otx:
            print(f"[LINES] OT slot gate skipped: {_otx}")
    if not slots:
        return {"slots": [], "totals": { f"loss_{k}": 0 for k in LOSS_KEYS } | {"total_loss": 0}}
    # 2026-10-19 — speed loss per slot is PARTS-BASED (see 4c): Seat Slider
    # first, every zone since the same day (operator: "baaki zones me bhi").
    # A line that has recorded no part at all this shift keeps the old split.
    parts_speed = True

    # 3. Fetch status log for this line / date / shift, ordered by ts
    cur.execute("""
        SELECT ts, status, shift_name
          FROM mes_status_log
         WHERE line_id = %s AND record_date = %s AND shift_name = %s
         ORDER BY ts ASC
    """, (line_id, target_date, shift))
    events = cur.fetchall()
    if not events and not parts_speed:      # parts-based speed needs no status log
        return {"slots": [
            { "slot_label": s["slot_label"],
              "start": str(s["start_time"])[:5],
              "end":   str(s["end_time"])[:5],
              **{ f"loss_{k}": 0 for k in LOSS_KEYS },
              "total_loss": 0,
            } for s in slots
        ], "totals": { f"loss_{k}": 0 for k in LOSS_KEYS } | {"total_loss": 0}}

    # 2026-10-25 — a shift that starts in the afternoon/evening (B, 18:30-03:15)
    # runs past midnight: its slots that start before noon (00:05-03:15, and an
    # OT slot after the shift) belong to the NEXT day.  Dated on record_date
    # they looked finished at 18:30 with 0 parts, so the card showed their whole
    # plan as speed loss (3:00:00) and OEE 0 % until midnight.
    _night_shift = False
    try:
        cur.execute("SELECT start_time FROM mes_shift_configs "
                    "WHERE line_id = %s AND shift_name = %s", (line_id, shift))
        _shr = cur.fetchone()
        _sst = (_shr.get("start_time") if isinstance(_shr, dict)
                else (_shr[0] if _shr else None))
        if isinstance(_sst, str):
            _sst = _dt.strptime(_sst[:8], "%H:%M:%S").time()
        _night_shift = _sst is not None and _sst.hour >= 12
    except Exception:
        _night_shift = False

    # Helper: convert HH:MM:SS time + base date → datetime, handling
    # cross-midnight slots by adding 1 day to end if needed.
    def _slot_window(slot, base_date):
        base = _dt.combine(base_date, _t(0))
        st = slot["start_time"]; en = slot["end_time"]
        if isinstance(st, str): st = _dt.strptime(st, "%H:%M:%S").time()
        if isinstance(en, str): en = _dt.strptime(en, "%H:%M:%S").time()
        if _night_shift and st.hour < 12:
            base += timedelta(days=1)
        slot_start = base + timedelta(hours=st.hour, minutes=st.minute, seconds=st.second)
        slot_end   = base + timedelta(hours=en.hour, minutes=en.minute, seconds=en.second)
        if slot["crosses_midnight"] or slot_end <= slot_start:
            slot_end += timedelta(days=1)
        return slot_start, slot_end

    try:
        base_date = _dt.strptime(target_date, "%Y-%m-%d").date()
    except Exception:
        base_date = _date.today()

    slot_windows = [(s, *_slot_window(s, base_date)) for s in slots]

    # 2026-12-01 (operator: a line that ran only part of the shift) — the shift's STOPPED
    # periods (routers/shift_runs: closed on Shift Compile while running, until it ran again)
    # are no plan and no loss.  None = no stop: everything below is exactly as before.
    _rc = None
    from routers.shift_runs import context_safe as _sr_context, overlap_s as _sr_ov, cut as _sr_cut
    _rc = _sr_context(cur, line_id, base_date, shift)

    # 2026-12-03 (operator): plant power cuts (routers/power_cut) are their own loss "Power cut",
    # never speed: the windows are taken out of every other loss and booked as loss_power.
    _pw = []
    try:
        from routers.power_cut import power_ivs as _pc_ivs, cut_pieces as _pc_cut, overlap_s as _pc_ov
        if slot_windows:
            _pw = _pc_ivs(cur, line_id, min(w[1] for w in slot_windows), max(w[2] for w in slot_windows))
            if _pw and _rc is not None:
                _pw = [(a, b) for a, b in _pc_cut(_pw, _rc.stopped)]   # stopped: no loss
    except Exception as _pwx:
        _pw = []
        print(f"[LINES] power-cut windows skipped: {_pwx}")

    # Initialise per-slot accumulator
    slot_loss = []
    for s, _, _ in slot_windows:
        slot_loss.append({ f"loss_{k}": 0 for k in LOSS_KEYS })

    # 4. Walk events pairwise, attribute each span's seconds to slots
    # Append a sentinel "now" at the end so the last open span gets
    # counted up to the current moment.
    events = list(events)
    if events:
        events.append({"ts": _dt.now(events[0]["ts"].tzinfo), "status": events[-1]["status"]})

    for i in range(len(events) - 1):
        ev   = events[i]
        nxt  = events[i+1]
        st   = ev["ts"]
        en   = nxt["ts"]
        if en <= st: continue
        loss = name_to_loss.get(ev["status"], "")
        if not loss or loss not in LOSS_KEYS: continue
        span_key = f"loss_{loss}"

        # Distribute (st, en) seconds across each slot that overlaps
        for idx, (slot, slot_st, slot_en) in enumerate(slot_windows):
            # Tz-handling — drop tz info for naive comparison if needed
            a = max(st, slot_st.replace(tzinfo=st.tzinfo) if st.tzinfo else slot_st)
            b = min(en, slot_en.replace(tzinfo=en.tzinfo) if en.tzinfo else slot_en)
            if b > a:
                _secs = (b - a).total_seconds()
                if _rc is not None:
                    _secs -= _sr_ov(a, b, _rc.stopped)     # stopped: no loss
                if _pw:                                    # 3-Dec: power cut, booked below
                    _secs -= _pc_ov(a.replace(tzinfo=None), b.replace(tzinfo=None), _pw)
                slot_loss[idx][span_key] += int(max(0.0, _secs))

    # 4a. ANDON-covered lines: the andon calls (completed + in-progress),
    # clipped to each slot — the SAME source the Dashboard status/OEE use.
    # breakdown = andon Maintenance+Toolroom (replaces the PLC status-log
    # value); quality / setup / material / others = PLC value + that andon
    # button's time (2026-10-06 — a Material or Other Loss press used to be
    # counted nowhere).  The andon intervals are read ONCE for the whole
    # shift and clipped per slot in Python.  Runs before the speed split so
    # each slot's running time already excludes andon downtime.  Guarded.
    _andon_speed_moved = 0.0
    try:
        from routers.andon import (andon_line_set, andon_lost_intervals,
                                   andon_loss_split, SHIFT_START_SETUP_S, ANDON_NONBD,
                                   _carve_setup, _overlap, _norm as _anorm)
        cur.execute("SELECT line_name FROM mes_lines WHERE id=%s", (line_id,))
        _lname = (cur.fetchone() or {}).get("line_name")
        if _lname and _anorm(_lname) in andon_line_set() and slot_windows:
            cur.execute("""SELECT start_time FROM mes_shift_configs
                            WHERE line_id=%s AND shift_name=%s""", (line_id, shift))
            _scr = cur.fetchone()
            _setup_until = None
            if _scr and _scr.get("start_time"):
                _setup_until = (_dt.combine(base_date, _scr["start_time"])
                                + timedelta(seconds=SHIFT_START_SETUP_S))
            _w0 = min(w[1] for w in slot_windows)
            _w1 = max(w[2] for w in slot_windows)
            # what the line really lost while each call was open (its
            # producing time + breaks taken out), the same as the Dashboard
            _lost, _slow = andon_lost_intervals(_lname, _w0, _w1)
            _lost = _carve_setup(_lost, _setup_until)
            if _rc is not None:
                _lost = _sr_cut(_lost, _rc.stopped)        # stopped: no loss
            if _pw:
                _lost = _pc_cut(_lost, _pw)                # 3-Dec: power cut, booked below
            _andon_speed_moved = _overlap(_slow, _lost)
            for idx, (slot, slot_st, slot_en) in enumerate(slot_windows):
                _al = andon_loss_split(_lost, slot_st, slot_en)
                slot_loss[idx]["loss_breakdown"] = int(round(_al["breakdown"]))
                for _k in ANDON_NONBD:                     # 2026-12-12: + change over (Model Setup)
                    slot_loss[idx][f"loss_{_k}"] += int(round(_al[_k]))
    except Exception as _abx:
        print(f"[LINES] andon loss-breakdown override skipped: {_abx}")

    # 4a'. 2026-12-03 — power cut per slot (before the speed split: never speed)
    if _pw:
        for idx, (slot, slot_st, slot_en) in enumerate(slot_windows):
            slot_loss[idx]["loss_power"] = int(round(_pc_ov(slot_st, slot_en, _pw)))

    # 4b. 2026-06-09 — Speed loss per slot.  Speed loss is NOT a status
    # (the line is RUNNING, just slower than ideal), so it never shows up
    # in the status-log walk above.  The dashboard's Loss-Distribution
    # card carries the shift total (loss_speed_seconds, collector-computed);
    # we split THAT total across slots in proportion to each slot's running
    # time (elapsed − downtime) so Σ(slot speed) == the card total EXACTLY
    # and busier slots carry more.  No per-cycle math.
    speed_total = 0
    try:
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        _lr  = cur.fetchone()
        _tbl = _lr["db_table_name"] if _lr else None
        if _tbl:
            cur.execute(
                f"SELECT loss_speed_seconds FROM {_tbl} "
                f"WHERE record_date = %s AND shift_name = %s "
                f"ORDER BY id DESC LIMIT 1", (target_date, shift))
            _sr = cur.fetchone()
            if _sr and _sr.get("loss_speed_seconds") is not None:
                speed_total = int(_sr["loss_speed_seconds"])
    except Exception:
        speed_total = 0
    # andon-named stop time the collector had filed as speed (see 4a)
    speed_total = max(0, int(round(speed_total - _andon_speed_moved)))

    now_naive = _dt.now()
    running = []
    for idx, (slot, slot_st, slot_en) in enumerate(slot_windows):
        seg_end  = min(now_naive, slot_en)
        elapsed  = max(0.0, (seg_end - slot_st).total_seconds())
        if _rc is not None and seg_end > slot_st:
            elapsed -= _sr_ov(slot_st, seg_end, _rc.stopped)
        downtime = sum(slot_loss[idx].values())   # other losses (speed still 0)
        running.append(max(0.0, elapsed - downtime))
    sum_run = sum(running)
    if speed_total > 0 and sum_run > 0:
        alloc = [int(speed_total * r / sum_run) for r in running]
        rem   = speed_total - sum(alloc)
        order = sorted(range(len(running)), key=lambda i: running[i], reverse=True)
        for k in range(int(rem)):
            if order:
                alloc[order[k % len(order)]] += 1
        for idx in range(len(slot_loss)):
            slot_loss[idx]["loss_speed"] = alloc[idx]

    # 4c. 2026-10-19 — PARTS-BASED speed loss per slot, every zone (operator:
    # "26 parts ka loss hai … 3 min breakdown + 8:35 speed = 45 parts, mismatch",
    # "plan ke according parts bante hai fir bhi speed loss" must not happen, and
    # "baaki zones me bhi same laga de").  The shift speed total split by running
    # time (4b) had nothing to do with the parts a slot actually missed.  Per slot:
    #   seconds per part = working_minutes × 60 / the slot's plan — a FINISHED
    #       slot uses its own stored plan (model-wise plans: YWD-SS, Sub-Assembly),
    #       the running slot the last finished slot's value (else the slot master)
    #   short  = max(0, plan so far − OK so far)   (line row hour_<prefix>_plan /
    #            _ok, fallback _actual; the collector ramps the running slot)
    #   speed  = max(0, short × seconds per part − the slot's other losses)
    # So a slot that made its plan has no speed loss, and a slot's total loss is
    # max(other losses, parts short × part time).  Slots not started yet and an
    # OT slot that produced nothing get 0.  A line with NO part recorded this
    # shift (final PLC unreachable: YRA/YHB/YNC/YSD Recliner, Nut Lifting) keeps
    # the old split (4b) — parts-based would call the whole shift lost.
    slot_parts = [None] * len(slot_windows)
    plan_seconds = 0.0
    if parts_speed:
        try:
            cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
            _pt = ((cur.fetchone() or {}).get("db_table_name") or "").strip()
            _prow = None
            if re.match(r"^[a-z0-9_]+$", _pt):
                cur.execute(f"SELECT * FROM {_pt} WHERE record_date = %s AND shift_name = %s "
                            f"ORDER BY id DESC LIMIT 1", (target_date, shift))
                _prow = cur.fetchone()
            _now = _dt.now()
            cand, made_total, last_spp = [None] * len(slot_windows), 0, None
            # 2026-10-21 — the RUNNING slot's plan so far = the Dashboard's plan so
            # far (shift_plan_completed) minus the finished slots' plans.  The
            # slot's own ramp (hour_*_plan) ignores the shift-start setup and ran
            # ~20 parts ahead of the Dashboard, so a line above the Dashboard
            # plan still showed speed loss (operator, YNC-SS 21-Oct A).
            _spc = _prow.get("shift_plan_completed") if _prow is not None else None
            _done_plan, _run_idx = 0, None
            for idx, (slot, slot_st, slot_en) in enumerate(slot_windows):
                pre = (slot.get("db_column_prefix") or "").strip()
                full = int(slot.get("plan_pieces") or 0)
                wmin = float(slot.get("working_minutes") or 0)
                if _prow is None or not pre or wmin <= 0 or slot_st > _now:
                    continue
                if _prow.get(f"{pre}_plan") is None:
                    continue                                 # no such column on this table
                plan_now = int(_prow.get(f"{pre}_plan") or 0)
                made_all = int(_prow.get(f"{pre}_actual") or 0)
                ok_v = _prow.get(f"{pre}_ok")
                made = int(ok_v if ok_v is not None else made_all)
                made_total += made_all
                if int(slot.get("slot_order") or 0) >= 900 and made_all <= 0:
                    continue                                 # OT slot that did not run
                if _now >= slot_en:
                    _done_plan += plan_now
                elif int(slot.get("slot_order") or 0) < 900:
                    _run_idx = idx
                if _now >= slot_en and plan_now > 0:
                    spp = wmin * 60.0 / plan_now               # finished slot: its own plan
                    last_spp = spp
                elif last_spp:
                    spp = last_spp
                elif full > 0:
                    spp = wmin * 60.0 / full
                else:
                    continue
                if _rc is not None:                           # stopped part of the slot: no plan
                    plan_now = int(round(plan_now * _rc.frac(slot_st, slot_en, _now)))
                cand[idx] = (plan_now, made, spp)
            if _run_idx is not None and cand[_run_idx] is not None and _spc is not None and _rc is None:
                _p, _m, _sp = cand[_run_idx]
                cand[_run_idx] = (max(0, min(_p, int(_spc) - _done_plan)), _m, _sp)
            # a shift the line did not really run (holiday: 1 stray part on
            # 20-Oct) keeps the collector's split — parts-based would book the
            # whole shift as speed loss
            _plan_so_far = sum(c[0] for c in cand if c is not None)
            if made_total >= max(5, 0.02 * _plan_so_far):
                for idx in range(len(slot_windows)):
                    if cand[idx] is None:
                        slot_loss[idx]["loss_speed"] = 0
                        continue
                    plan_now, made, spp = cand[idx]
                    short = max(0, plan_now - made)
                    avail = sum(v for k, v in slot_loss[idx].items() if k != "loss_speed")
                    slot_loss[idx]["loss_speed"] = max(0, int(round(short * spp - avail)))
                    slot_parts[idx] = {"plan": plan_now, "ok": made, "short": short,
                                       "sec_per_part": round(spp, 2),
                                       # 2026-11-12 — slot window, so the wallboard can
                                       # count each machine's own parts per slot
                                       "from": slot_windows[idx][1].isoformat(timespec="seconds"),
                                       "to":   slot_windows[idx][2].isoformat(timespec="seconds")}
                    plan_seconds += plan_now * spp
            else:
                parts_speed = False                          # nothing recorded: keep 4b
        except Exception as _psx:
            parts_speed = False
            print(f"[LINES] parts-based slot speed skipped: {_psx}")

    # 5. Build response
    out_slots = []
    totals = { f"loss_{k}": 0 for k in LOSS_KEYS }
    for idx, (slot, slot_st, slot_en) in enumerate(slot_windows):
        row = {
            "slot_label": slot["slot_label"],
            "start": str(slot["start_time"])[:5],
            "end":   str(slot["end_time"])[:5],
            **slot_loss[idx],
        }
        row["total_loss"] = sum(slot_loss[idx][k] for k in slot_loss[idx])
        if slot_parts[idx]:
            row["parts"] = slot_parts[idx]          # basis of the parts-based speed (4c)
        for k in LOSS_KEYS:
            totals[f"loss_{k}"] += slot_loss[idx][f"loss_{k}"]
        out_slots.append(row)
    totals["total_loss"] = sum(totals[k] for k in totals)

    return {"slots": out_slots, "totals": totals, "speed_mode": "parts" if parts_speed else "share",
            "plan_seconds": int(round(plan_seconds)),
            # 2026-12-01: plan so far (parts) and whether stopped periods were taken out
            "plan_parts": sum(int((sp or {}).get("plan") or 0) for sp in slot_parts),
            "stopped": bool(_rc is not None)}



# ── 2026-10-19 — OEE from the DISPLAYED losses (operator: "oee bhi isi hisab
# se kar de").  Same identity as the collector / recompute_oee_with_andon:
#   availability = (plan_s − availability losses) / plan_s
#   performance  = (run_s − speed) / run_s,  run_s = plan_s − availability losses
#   overall      = availability × performance × quality
# plan_s is read back from a CONSISTENT set of values (stored row, or a row the
# andon recompute already rewrote) — never after the speed was replaced.
_AVAIL_KEYS = ("breakdown", "quality", "setup", "material", "others", "change_over",
               "power")                       # 2026-12-03: power cut (routers/power_cut)


def _num(d, k):
    try:
        v = d.get(k) if hasattr(d, "get") else d[k]
        return float(v or 0)
    except Exception:
        return 0.0


def _derive_plan_s(d):
    """Planned production seconds so far, from availability / performance and the
    loss buckets of one consistent row; None when it cannot be told."""
    avail = _num(d, "availability"); perf = _num(d, "performance")
    # the collector's own buckets only: its availability never held the power cut (3-Dec)
    al = sum(_num(d, f"loss_{k}_seconds") for k in _AVAIL_KEYS if k != "power")
    sp = _num(d, "loss_speed_seconds")
    if 0 < avail < 100 and al > 0:
        return al / (1 - avail / 100.0)
    if 0 < perf < 100 and sp > 0:
        return sp / (1 - perf / 100.0) + al
    return None


def _oee_from(plan_s, avail_losses, speed, quality):
    if not plan_s or plan_s <= 0:
        return None
    run = max(0.0, plan_s - avail_losses)
    a = min(100.0, max(0.0, run / plan_s * 100))
    p = min(100.0, max(0.0, (run - speed) / run * 100)) if run > 0 else 0.0
    o = a * p * float(quality or 0) / 10000.0
    return {"availability": round(a, 2), "performance": round(p, 2), "overall_oee": round(o, 2),
            "oee_grade": ("EXCELLENT" if o >= 85 else "GOOD" if o >= 75 else "AVERAGE" if o >= 65
                          else "FAIR" if o >= 55 else "POOR")}


_DISP_CACHE: dict = {}


def display_loss_oee(cur, line_id: int, row, record_date, shift_name: str) -> dict:
    """Losses + OEE of one STORED shift row as the dashboard shows them: andon
    buckets (andon-covered lines) and the parts-based speed (_hourly_loss_core).
    Returns {"losses": {bucket: s}, "availability", "performance", "overall_oee",
    "oee_grade"} — the OEE keys are missing when plan_s cannot be told.  Never raises.
    Cached: a finished shift for good (per stored row), a running one for 30 s."""
    out = {"losses": {k: int(_num(row, f"loss_{k}_seconds")) for k in _AVAIL_KEYS + ("speed",)}}
    try:
        rd = record_date if hasattr(record_date, "year") else datetime.fromisoformat(str(record_date)[:10]).date()
    except Exception:
        return out
    _ts = row.get("timestamp") if hasattr(row, "get") else None
    # 2026-12-01: + the shift's stopped periods (routers/shift_runs), so a stop / reopen is seen
    from routers.shift_runs import stops_sig_cached as _sr_sig
    _sig = _sr_sig(line_id, rd, shift_name)
    _key = (line_id, rd, shift_name, _sig, str(_ts) if _ts is not None else
            tuple(out["losses"].values()) + (_num(row, "availability"), _num(row, "performance")))
    _run_key = (line_id, rd, shift_name, _sig, "running")     # the row changes every few s
    _hit = _DISP_CACHE.get(_key) or _DISP_CACHE.get(_run_key)
    if _hit and (_hit[0] is None or time.time() - _hit[0] < 30):
        return {**_hit[1], "losses": dict(_hit[1]["losses"])}
    _shift_over = False
    try:
        cur.execute("""SELECT l.line_name, sc.start_time, sc.end_time,
                              COALESCE(sc.crosses_midnight, false) AS xm
                         FROM mes_lines l
                         LEFT JOIN mes_shift_configs sc ON sc.line_id = l.id AND sc.shift_name = %s
                        WHERE l.id = %s""", (shift_name, line_id))
        meta = cur.fetchone() or {}
        plan_s = _derive_plan_s(row)
        try:
            from routers.andon import recompute_oee_with_andon
            if meta.get("start_time") and meta.get("end_time"):
                st = datetime.combine(rd, meta["start_time"]); en = datetime.combine(rd, meta["end_time"])
                if meta.get("xm") or en <= st:
                    en += timedelta(days=1)
                _shift_over = en < datetime.now() - timedelta(minutes=10)
                res = recompute_oee_with_andon(meta.get("line_name") or "", row, st, en)
                if res:
                    out["losses"].update({k: int(v) for k, v in (res.get("losses") or {}).items()})
                    if res.get("speed_seconds") is not None:
                        out["losses"]["speed"] = int(res["speed_seconds"])
        except Exception as exc:
            print(f"[LINES] display oee andon skipped: {exc}")
        core = _hourly_loss_core(cur, line_id, rd.isoformat(), shift_name)
        out["losses"]["power"] = int((core.get("totals") or {}).get("loss_power") or 0)   # 3-Dec
        if core.get("speed_mode") == "parts":
            out["losses"]["speed"] = int((core.get("totals") or {}).get("loss_speed") or 0)
            if not plan_s and core.get("plan_seconds"):
                plan_s = float(core["plan_seconds"]) + _num(row, "loss_setup_seconds")
            # 2026-12-01: a shift with stopped periods (routers/shift_runs) — plan and every
            # loss from the stop-aware breakup (the stored row still counts the stopped time)
            if core.get("stopped") and core.get("plan_seconds"):
                _tt = core.get("totals") or {}
                for _k in _AVAIL_KEYS + ("speed",):
                    out["losses"][_k] = int(_tt.get(f"loss_{_k}") or 0)
                plan_s = float(core["plan_seconds"]) + _num(row, "loss_setup_seconds")
                out["stopped"] = True
        al = sum(out["losses"].get(k, 0) for k in _AVAIL_KEYS)
        o = _oee_from(plan_s, al, out["losses"]["speed"], _num(row, "quality_oee"))
        if o:
            out.update(o)
        if len(_DISP_CACHE) > 20000:
            _DISP_CACHE.clear()
        _DISP_CACHE[_key if _shift_over else _run_key] = (
            None if _shift_over else time.time(), {**out, "losses": dict(out["losses"])})
    except Exception as exc:
        print(f"[LINES] display_loss_oee skipped line {line_id} {record_date} {shift_name}: {exc}")
    return out

@router.get("/{line_id}/ot-config")
def get_ot_config(line_id: int, user=Depends(get_current_user)):
    """Return OT start/end times for each production shift of this line."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT shift_name,
                   ot_start_time::text AS ot_start_time,
                   ot_end_time::text   AS ot_end_time,
                   ot_plan
            FROM mes_shift_configs
            WHERE line_id = %s AND is_production = true
              AND shift_name NOT LIKE 'GAP%%'
            ORDER BY shift_name
        """, (line_id,))
        rows = cur.fetchall()
        return [
            {
                "shift_name":    r["shift_name"],
                "ot_start_time": r["ot_start_time"][:5] if r["ot_start_time"] else None,
                "ot_end_time":   r["ot_end_time"][:5]   if r["ot_end_time"]   else None,
                "ot_plan":       r["ot_plan"],
            }
            for r in rows
        ]


@router.put("/{line_id}/ot-config")
def save_ot_config(line_id: int, body: List[OTConfigEntry], user=Depends(get_current_user)):
    """Save OT start/end times per production shift for a line. Zone users and above."""
    if user.get("role") not in ("admin", "zone"):
        raise HTTPException(403, "Zone or Admin role required")
    with get_conn() as conn:
        cur = conn.cursor()
        for entry in body:
            # Coerce ot_plan to a non-negative int (or NULL).  A blank field
            # from the UI arrives as None → stored NULL (no OT target set).
            ot_plan = entry.ot_plan
            if ot_plan is not None:
                try:
                    ot_plan = max(0, int(ot_plan))
                except (TypeError, ValueError):
                    ot_plan = None
            cur.execute("""
                UPDATE mes_shift_configs
                SET ot_start_time = %s,
                    ot_end_time   = %s,
                    ot_plan       = %s
                WHERE line_id = %s AND shift_name = %s
            """, (entry.ot_start_time or None, entry.ot_end_time or None,
                  ot_plan, line_id, entry.shift_name))
        conn.commit()
        cur.close()
    return {"ok": True}


@router.put("/{line_id}/ot-active")
def set_ot_active(line_id: int, body: OTActiveBody, user=Depends(get_current_user)):
    """Activate or deactivate OT for a specific shift on a line. Zone users and above."""
    if user.get("role") not in ("admin", "zone"):
        raise HTTPException(403, "Zone or Admin role required")
    shift = (body.shift or "").strip() or None
    with get_conn() as conn:
        cur = conn.cursor()
        # Validate: when activating, the shift must be a REAL production shift
        # of THIS line (not a GAP, not an arbitrary string).  Without this the
        # collector silently ignored a bad value (it guards with `in shifts`)
        # but we'd persist garbage in mes_lines.ot_active_shift.
        if shift is not None:
            cur.execute("""
                SELECT 1 FROM mes_shift_configs
                WHERE line_id = %s AND shift_name = %s
                  AND is_production = true AND shift_name NOT LIKE 'GAP%%'
            """, (line_id, shift))
            if not cur.fetchone():
                raise HTTPException(400, f"'{shift}' is not a production shift on this line")
        cur.execute(
            "UPDATE mes_lines SET ot_active_shift = %s, updated_at = NOW() WHERE id = %s",
            (shift, line_id),
        )
        conn.commit()
        cur.close()
    return {"ok": True, "ot_active_shift": shift}


# NOTE: A second /ot-config GET/PUT pair used to live here that read/wrote
# `mes_lines.ot_start_a / ot_end_a / ot_start_b / ot_end_b` (per-line columns).
# It clashed with the canonical pair above (which uses `mes_shift_configs.
# ot_start_time / ot_end_time` per shift — the same table the collector reads
# in `_get_ot_window`).  FastAPI's last-registered-handler-wins semantics meant
# the duplicate silently shadowed the per-shift route, so the AdminPanel saved
# OT windows into a column the collector never reads → OT activation appeared
# to do nothing.  Removed entirely; the per-shift pair above is the single
# source of truth for OT windows.


# ══════════════════════════════════════════════════════════════
# MACHINE MONITORING CONFIG  (polling bit + data registers + loadcell)
# ══════════════════════════════════════════════════════════════

@router.get("/{line_id}/machines/{plc_id}/monitor-config")
def get_monitor_config(line_id: int, plc_id: int, user=Depends(get_current_user)):
    """Return the monitoring config (polling bit, data registers, loadcell) for a machine."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT id FROM mes_plc_configs WHERE id = %s AND line_id = %s",
            (plc_id, line_id)
        )
        if not cur.fetchone():
            raise HTTPException(404, "Machine not found")
        cur.execute("""
            SELECT * FROM mes_machine_monitor_configs
            WHERE plc_id = %s
            ORDER BY id DESC LIMIT 1
        """, (plc_id,))
        row = cur.fetchone()
        if not row:
            return {
                "plc_id": plc_id,
                "polling_bit": "",
                "has_data_registers": False,
                "data_registers": [],
                "has_loadcell": False,
                "loadcell_registers": [],
            }
        import json
        return {
            "plc_id":             row["plc_id"],
            "polling_bit":        row["polling_bit"] or "",
            "has_data_registers": bool(row["has_data_registers"]),
            "data_registers":     json.loads(row["data_registers"] or "[]"),
            "has_loadcell":       bool(row["has_loadcell"]),
            "loadcell_registers": json.loads(row["loadcell_registers"] or "[]"),
        }


@router.put("/{line_id}/machines/{plc_id}/monitor-config")
def save_monitor_config(
    line_id: int,
    plc_id:  int,
    body:    MachineMonitorConfig,
    admin=Depends(require_admin)
):
    """
    Upsert monitoring config for a machine.
    Creates the table if it doesn't exist (safe migration).
    """
    import json
    with get_conn() as conn:
        cur = conn.cursor()

        # Safe migration — create table if first time
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_machine_monitor_configs (
                id                  SERIAL PRIMARY KEY,
                plc_id              INTEGER NOT NULL REFERENCES mes_plc_configs(id) ON DELETE CASCADE,
                polling_bit         TEXT    NOT NULL,
                has_data_registers  BOOLEAN NOT NULL DEFAULT false,
                data_registers      JSONB   NOT NULL DEFAULT '[]',
                has_loadcell        BOOLEAN NOT NULL DEFAULT false,
                loadcell_registers  JSONB   NOT NULL DEFAULT '[]',
                updated_at          TIMESTAMPTZ DEFAULT NOW(),
                UNIQUE (plc_id)
            )
        """)
        conn.commit()

        # Verify plc belongs to line
        cur.execute(
            "SELECT id FROM mes_plc_configs WHERE id = %s AND line_id = %s",
            (plc_id, line_id)
        )
        if not cur.fetchone():
            raise HTTPException(404, "Machine not found")

        data_regs  = json.dumps([r.model_dump() for r in body.data_registers])
        load_regs  = json.dumps([r.model_dump() for r in body.loadcell_registers])

        cur.execute("""
            INSERT INTO mes_machine_monitor_configs
                (plc_id, polling_bit, has_data_registers, data_registers,
                 has_loadcell, loadcell_registers, updated_at)
            VALUES (%s, %s, %s, %s::jsonb, %s, %s::jsonb, NOW())
            ON CONFLICT (plc_id) DO UPDATE SET
                polling_bit         = EXCLUDED.polling_bit,
                has_data_registers  = EXCLUDED.has_data_registers,
                data_registers      = EXCLUDED.data_registers,
                has_loadcell        = EXCLUDED.has_loadcell,
                loadcell_registers  = EXCLUDED.loadcell_registers,
                updated_at          = NOW()
        """, (
            plc_id,
            body.polling_bit,
            body.has_data_registers,
            data_regs,
            body.has_loadcell,
            load_regs,
        ))
        conn.commit()

        cur.execute("""
            INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
            VALUES ('MONITOR_CONFIG_SAVED', 'plc', %s, %s)
        """, (plc_id, f"polling_bit={body.polling_bit} data_regs={len(body.data_registers)} loadcell={len(body.loadcell_registers)}"))
        conn.commit()

    return {"ok": True, "message": "Monitor config saved"}


@router.delete("/{line_id}/machines/{plc_id}/monitor-config")
def delete_monitor_config(line_id: int, plc_id: int, admin=Depends(require_admin)):
    """Remove monitoring config for a machine."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM mes_plc_configs WHERE id = %s AND line_id = %s",
            (plc_id, line_id)
        )
        if not cur.fetchone():
            raise HTTPException(404, "Machine not found")
        cur.execute(
            "DELETE FROM mes_machine_monitor_configs WHERE plc_id = %s",
            (plc_id,)
        )
        conn.commit()
    return {"ok": True}


# ============================================================
# CYCLE COMMENTS  (per-cycle operator/admin notes, keyed by part_code)
# ============================================================
# 2026-05-21 — Operator spec: jab Final Inspection (main PLC) ka
# cycle video floating box khule, uske neeche ek "Comments" panel ho
# jaha us specific cycle ke baare me notes likhe ja sake (reason for
# slow CT, NG cause, operator observation, supervisor remark, etc.).
# Lookup is by part_code (the unique barcode per cycle) so the same
# comments surface whether the user navigates via cycle_seq from the
# chart OR by typing the part_code into the search box.
#
# Table auto-creates on first hit so no manual migration step.
# All three endpoints scoped to a line_id; comments survive across
# shifts forever.

# Set once the table + all migration columns are confirmed present, so the
# schema DDL below runs at most ONCE per process instead of on every request.
_cycle_comments_ready = False

def _ensure_cycle_comments_table(conn):
    """Create the comments table + migrate columns, at most ONCE per process.

    2026-09-05 — Fix intermittent HTTP 500 on the comment endpoints
    (Comments History page + the dashboard video comment box). This used to run
    `ALTER TABLE mes_cycle_comments ADD COLUMN IF NOT EXISTS ...` on EVERY call
    (every comment read AND write). `ADD COLUMN` needs an ACCESS EXCLUSIVE lock
    even when the column already exists, so while operators were commenting and
    wallboards were polling, the ALTER could not get the lock and was cancelled
    with `LockNotAvailable: canceling statement due to lock timeout` → 500.

    Now: skip entirely once the schema is confirmed (process-level flag), and
    even on the first call only ALTER columns that are genuinely missing
    (checked with a cheap, lock-free catalog query). A warm production DB does
    zero table-rewriting DDL here. A transient lock hiccup is swallowed (the
    table already exists) so it never fails the request."""
    global _cycle_comments_ready
    if _cycle_comments_ready:
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mes_cycle_comments (
                id          SERIAL PRIMARY KEY,
                line_id     INTEGER NOT NULL,
                part_code   TEXT    NOT NULL,
                comment     TEXT    NOT NULL,
                author      TEXT,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)
        # Compound index on the lookup key — every read filters by both
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_cycle_comments_line_part
                ON mes_cycle_comments (line_id, part_code, created_at DESC);
        """)
        # shift + machine columns so Comments History shows the shift + machine
        # name. Only ALTER the columns that are actually missing — this avoids
        # taking an ACCESS EXCLUSIVE lock on a hot table when they already exist.
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'mes_cycle_comments'")
        have = {r[0] for r in cur.fetchall()}
        for col, typ in (("shift_name", "TEXT"), ("machine_id", "INTEGER"),
                         ("machine_name", "TEXT"), ("record_date", "DATE"),
                         ("leader_name", "TEXT")):   # 2026-09-15 — leader tagged per cycle comment
            if col not in have:
                cur.execute(f"ALTER TABLE mes_cycle_comments ADD COLUMN {col} {typ}")
        conn.commit()
        _cycle_comments_ready = True
    except Exception:
        # Never let a transient DDL/lock hiccup fail the request — the table and
        # its columns already exist in production. Clear the aborted transaction
        # so the caller's real query runs; retry the migration next request.
        try: conn.rollback()
        except Exception: pass


def _current_shift(line_id, conn):
    """(shift_name, record_date) of the line's CURRENTLY-ACTIVE shift row —
    whatever shift the collector is on right now.  Stamped onto comments /
    NG remarks at save time (operator: 'current time se fetch').  Returns
    ('UNKNOWN', None) only if the line / shift row can't be resolved."""
    try:
        c = conn.cursor()
        c.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        r = c.fetchone()
        tbl = r[0] if r else None
        if not tbl:
            return ("UNKNOWN", None)
        c.execute(
            f"SELECT shift_name, record_date FROM {tbl} "
            f"WHERE is_shift_completed = false ORDER BY id DESC LIMIT 1")
        row = c.fetchone()
        if not row:
            c.execute(
                f"SELECT shift_name, record_date FROM {tbl} "
                f"ORDER BY id DESC LIMIT 1")
            row = c.fetchone()
        if row and row[0]:
            return (row[0], row[1])
    except Exception:
        try: conn.rollback()
        except Exception: pass
    return ("UNKNOWN", None)


@router.get("/{line_id}/cycles/{part_code}/comments")
def list_cycle_comments(
    line_id: int,
    part_code: str,
    shift: str = None,
    user=Depends(get_current_user_optional),
):
    """List all comments for a cycle (newest last, chronological for
    natural read order).  Public-ish — same auth posture as
    /cycle-video so wallboard / TV displays without a logged-in
    operator can still surface notes alongside the clip.

    2026-09-16 — SHIFT SCOPING.  `part_code` is `cycle_<seq>_<date>`, which does
    NOT carry the shift, so A-shift cycle #10 and B-shift cycle #10 of the SAME
    day shared one comment thread and each showed the other's notes (operator:
    "A shift ki #10 aur B shift ki #10 same nahi hai").  A cycle number restarts
    every shift, so the caller now passes the CYCLE's own shift and we scope the
    thread to it.  Omitting `shift` keeps the old unscoped behaviour so any
    caller that has not been updated still works."""
    safe_pc = (part_code or "").strip()
    if not safe_pc:
        raise HTTPException(400, "part_code is required")
    safe_shift = (shift or "").strip() or None
    with get_conn() as conn:
        _ensure_cycle_comments_table(conn)
        cur = dict_cursor(conn)
        if safe_shift:
            # 2026-09-17 — `OR shift_name IS NULL` keeps the 239 comments written
            # before this column existed (28 May - 08 Jun) readable.  Scoping the
            # thread to a shift is what stops an A-shift note appearing on the
            # B-shift cycle that happens to carry the same number, but a plain
            # `shift_name = %s` also hides every legacy row from BOTH shifts —
            # the notes were still in the table, just unreachable from the UI.
            # Un-shifted rows cannot be attributed to one shift, so they show in
            # either; that is the only option that does not lose them.
            cur.execute(
                "SELECT id, comment, author, leader_name, created_at "
                "FROM mes_cycle_comments "
                "WHERE line_id = %s AND part_code = %s "
                "  AND (shift_name = %s OR shift_name IS NULL) "
                "ORDER BY created_at ASC, id ASC",
                (line_id, safe_pc, safe_shift),
            )
        else:
            cur.execute(
                "SELECT id, comment, author, leader_name, created_at "
                "FROM mes_cycle_comments "
                "WHERE line_id = %s AND part_code = %s "
                "ORDER BY created_at ASC, id ASC",
                (line_id, safe_pc),
            )
        rows = cur.fetchall() or []
    # Serialise timestamp for JSON
    return {
        "line_id":   line_id,
        "part_code": safe_pc,
        "count":     len(rows),
        "comments": [
            {
                "id":          r["id"],
                "comment":     (r["comment"] or "").upper(),   # 2026-10-15: CAPITALS
                "author":      r["author"] or "anonymous",
                "leader_name": r.get("leader_name"),
                "created_at":  r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ],
    }


# ── 2026-12-12 (operator: "Ywd ss pe abnormal ct ke jo comments input hote hai … outer model running hai … comment ke last
# me (OTR) by default … inner model … (INR) … comment history page pe OTR and inner model ke liye alg alg Pareto") ──────
# Lines whose cycle comments carry the model: the model of the COMMENTED CYCLE (the one running when it was made: its
# ct_log ts against mes_line_model_log; a cycle not found = the model running when the comment is saved).  Any tag
# already at the end (a re-used suggestion) is replaced, so the tag always matches the cycle.
COMMENT_MODEL_TAG_LINES = {6}                 # YWD_SS (models 4_WAY_OTR / 4_WAY_INR_RH / 4_WAY_INR_LH, register D200)
_MODEL_TAG_RE = re.compile(r"\s*\((OTR|INR)\)\s*$", re.I)
_CYCLE_PC_RE = re.compile(r"^cycle_(\d+)_(\d{4}-\d{2}-\d{2})$")


def _model_tag(model_name):
    m = str(model_name or "").upper()
    if "OTR" in m or "OUTER" in m:
        return "OTR"
    if "INR" in m or "INNER" in m:
        return "INR"
    return None


def _model_at(cur, line_id: int, at) -> Optional[str]:
    cur.execute("""SELECT model_name FROM mes_line_model_log
                    WHERE line_id = %s AND started_at <= %s ORDER BY started_at DESC LIMIT 1""", (line_id, at))
    r = cur.fetchone()
    return (r["model_name"] if isinstance(r, dict) else r[0]) if r else None


def _cycle_ts(cur, line_id: int, part_code: str, record_date, shift_name):
    """Plant-clock time of a main-line cycle (`cycle_<seq>_<date>`), or None."""
    m = _CYCLE_PC_RE.match(part_code or "")
    if not m:
        return None
    cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
    r = cur.fetchone()
    tbl = (r["db_table_name"] if isinstance(r, dict) else r[0]) if r else None
    if not tbl or not re.match(r"^[a-z0-9_]+$", tbl):
        return None
    cur.execute(f"""SELECT ts FROM {tbl}_ct_log WHERE record_date = %s AND shift_name = %s AND cycle_seq = %s
                     ORDER BY id DESC LIMIT 1""", (record_date or m.group(2), shift_name, int(m.group(1))))
    r = cur.fetchone()
    return (r["ts"] if isinstance(r, dict) else r[0]) if r else None


def _tag_comment(cur, line_id: int, text: str, part_code: str, record_date, shift_name) -> str:
    """The comment with the cycle's model tag at the end ("… (OTR)" / "… (INR)"); unchanged when the model is unknown."""
    if line_id not in COMMENT_MODEL_TAG_LINES:
        return text
    try:
        at = _cycle_ts(cur, line_id, part_code, record_date, shift_name) or datetime.now()
        tag = _model_tag(_model_at(cur, line_id, at))
    except Exception as exc:
        print(f"[COMMENTS] model tag skipped line {line_id} {part_code}: {exc}", flush=True)
        return text
    if not tag:
        return text
    base = _MODEL_TAG_RE.sub("", text).strip()
    return f"{base} ({tag})" if base else text


@router.post("/{line_id}/cycles/{part_code}/comments")
def add_cycle_comment(
    line_id: int,
    part_code: str,
    body: dict,
    user=Depends(get_current_user),
):
    """Append a new comment to a cycle.  Login required so we can
    stamp the author.  No edit/delete by design — append-only audit
    trail; if a typo needs fixing, post a follow-up correction
    comment (same pattern as breakdown closure notes)."""
    safe_pc = (part_code or "").strip()
    if not safe_pc:
        raise HTTPException(400, "part_code is required")
    # 2026-10-15 — every cycle comment is stored in CAPITALS, however it was
    # typed in the video box (operator: Comments History must be all caps).
    text = str(body.get("comment") or "").strip().upper()
    if not text:
        raise HTTPException(400, "comment text is required")
    if len(text) > 2000:
        raise HTTPException(400, "comment too long (max 2000 chars)")
    # Author = the LOGIN ID of whoever added the comment.
    # 2026-09-14 — `user` is a DICT (get_current_user returns id/username/role),
    # so the old getattr() never matched and every comment was saved as the
    # literal "operator". Use dict access so the actual username is stored.
    author = (
        (user.get("username") if isinstance(user, dict) else getattr(user, "username", None))
        or (user.get("name") if isinstance(user, dict) else getattr(user, "name", None))
        or "operator"
    )
    # 2026-06-08 — machine context (from the video modal — Final Inspection
    # for main-line cycle notes) + the line's current shift, so Comments
    # History shows machine name + "kis din ki konsi shift".
    machine_name = (str(body.get("machine_name") or "").strip() or None)
    # 2026-09-15 — the leader this cycle's remark is attributed to. Defaults on
    # the UI to the line's shift-assigned leader (mes_leader_shift_alloc); the
    # operator can override it per-comment from the dropdown next to the box.
    leader_name = (str(body.get("leader_name") or "").strip() or None)
    _mid = body.get("machine_id")
    try:
        machine_id = int(_mid) if _mid not in (None, "", 0, "0") else None
    except Exception:
        machine_id = None
    # 2026-09-16 — STAMP THE CYCLE'S SHIFT, NOT THE CLOCK'S.  This used to take
    # whatever shift was running when the comment was SAVED, so reviewing an
    # A-shift cycle during B shift stamped the note "B" — and because the comment
    # thread key (`cycle_<seq>_<date>`) carries no shift, A-shift cycle #10 and
    # B-shift cycle #10 of the same day shared one thread and showed each other's
    # notes.  A cycle number restarts every shift, so the caller now sends the
    # cycle's OWN shift (and optionally its date) and we store that.  Falls back
    # to the running shift when the caller doesn't send one (older clients).
    body_shift = (str(body.get("shift") or "").strip() or None)
    body_date  = (str(body.get("record_date") or "").strip() or None)
    with get_conn() as conn:
        _ensure_cycle_comments_table(conn)
        shift_name, record_date = _current_shift(line_id, conn)
        if body_shift:
            shift_name = body_shift
        if body_date:
            record_date = body_date
            # 16-Dec-2026 — a panel with a wrong clock / timezone sent the NEXT day (SA_4W_YRA 14-Dec B): a note
            # cannot belong to a production day that has not started yet.
            if re.match(r"^\d{4}-\d{2}-\d{2}$", body_date) and body_date > str(_prod_today()):
                record_date = str(_prod_today())
        cur = dict_cursor(conn)
        text = _tag_comment(cur, line_id, text, safe_pc, record_date, shift_name)[:2000]   # 12-Dec: YWD_SS (OTR) / (INR)
        cur.execute(
            "INSERT INTO mes_cycle_comments "
            "  (line_id, part_code, comment, author, "
            "   shift_name, machine_id, machine_name, record_date, leader_name) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id, created_at",
            (line_id, safe_pc, text, author,
             shift_name, machine_id, machine_name, record_date, leader_name),
        )
        row = cur.fetchone()
        conn.commit()
    return {
        "ok":           True,
        "id":           row["id"],
        "line_id":      line_id,
        "part_code":    safe_pc,
        "comment":      text,
        "author":       author,
        "leader_name":  leader_name,
        "shift_name":   shift_name,
        "machine_id":   machine_id,
        "machine_name": machine_name,
        "created_at":   row["created_at"].isoformat() if row["created_at"] else None,
    }


# ============================================================
# NG DETAILS  (per-NG-part reason — both auto + line-leader manual)
# ============================================================
# 2026-05-21 — Operator spec: NG cycle pe click karo, modal khule with
# 2 sections:
#   (A) "Machine ne kya NG kya" — auto, derived from the cycle's own
#       metadata + sub-machine logs around the same timestamp.
#   (B) "Line leader's exact remark" — manual entry; supervisor types
#       the actual reason after physical inspection.
#
# Table is UPSERT-style (one row per part_code) — leader can EDIT
# their remark unlike cycle_comments which is append-only.  We keep
# the previous remark + author in a JSONB audit_trail column so the
# edit history is preserved.

def _ensure_ng_remarks_table(conn):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_ng_remarks (
            id              SERIAL PRIMARY KEY,
            line_id         INTEGER NOT NULL,
            part_code       TEXT    NOT NULL,
            leader_remark   TEXT,
            entered_by      TEXT,
            audit_trail     JSONB   NOT NULL DEFAULT '[]'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (line_id, part_code)
        );
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_ng_remarks_line_part
            ON mes_ng_remarks (line_id, part_code);
    """)
    conn.commit()


def _build_machine_ng_reason(conn, line_id: int, part_code: str) -> dict:
    """Auto-derive WHY the machine flagged this part as NG.
    Looks at:
      1. The cycle's own row in the line table (CT vs ideal, status)
      2. Sub-machine logs (mes_submachine_data_log) for the same
         part_code — surfaces which station threw it.
    Returns a dict the frontend can render straight."""
    cur = dict_cursor(conn)
    reason = {
        "cycle":         None,
        "ct_deviation":  None,
        "sub_machines":  [],
        "notes":         [],
    }
    # 1) Cycle row from the line's main table
    try:
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        lr = cur.fetchone()
        if lr and lr.get("db_table_name"):
            tbl = lr["db_table_name"]
            cur.execute(
                f"SELECT cycle_seq, ct_value, is_ng, ts, record_date "
                f"FROM {tbl}_ct_log WHERE part_code = %s "
                f"ORDER BY ts DESC LIMIT 1",
                (part_code,),
            )
            cyc = cur.fetchone()
            if cyc:
                reason["cycle"] = {
                    "cycle_seq": cyc["cycle_seq"],
                    "ct_value":  float(cyc["ct_value"]) if cyc["ct_value"] is not None else None,
                    "is_ng":     bool(cyc["is_ng"]),
                    "ts":        cyc["ts"].isoformat() if cyc["ts"] else None,
                }
                # Compare CT against ideal_cycle_time
                cur.execute("SELECT ideal_cycle_time FROM mes_lines WHERE id = %s", (line_id,))
                lr2 = cur.fetchone()
                ideal = float(lr2["ideal_cycle_time"]) if lr2 and lr2.get("ideal_cycle_time") else None
                ct = reason["cycle"]["ct_value"]
                if ideal and ct:
                    reason["ct_deviation"] = {
                        "actual": ct, "ideal": ideal,
                        "diff":  round(ct - ideal, 2),
                        "pct":   round((ct - ideal) / ideal * 100, 1),
                    }
                    if ct > ideal * 1.5:
                        reason["notes"].append(
                            f"Cycle time {ct:.1f}s exceeded ideal {ideal:.1f}s "
                            f"by {((ct/ideal - 1) * 100):.0f}% — possible jam / "
                            f"slow operator / breakdown overlap."
                        )
    except Exception as exc:
        reason["notes"].append(f"Cycle lookup failed: {str(exc)[:80]}")

    # 2) Sub-machine activity around this part_code.
    # mes_submachine_data_log schema: sub_plc_id, line_id, cycle_seq,
    # ts_plc, ts_server, part_code, model_number, model_name, data_values
    # (JSONB).  Sub-machine name comes from mes_plc_configs lookup.
    try:
        cur.execute(
            "SELECT sdl.sub_plc_id, sdl.ts_plc, sdl.ts_server, "
            "       sdl.data_values, sdl.model_name, "
            "       pc.machine_name "
            "FROM mes_submachine_data_log sdl "
            "LEFT JOIN mes_plc_configs pc "
            "       ON pc.id = sdl.sub_plc_id "
            "WHERE sdl.line_id = %s AND sdl.part_code = %s "
            "ORDER BY sdl.ts_plc ASC NULLS LAST, sdl.ts_server ASC",
            (line_id, part_code),
        )
        for row in (cur.fetchall() or []):
            # data_values is JSONB — may carry status / NG flag / sensor
            # snapshot.  Surface anything that looks NG-relevant.
            dv = row.get("data_values") or {}
            status = None
            if isinstance(dv, dict):
                # Common keys: "status", "is_ng", "result", "fail_code"
                status = (dv.get("status") or dv.get("result")
                          or ("NG" if dv.get("is_ng") else None)
                          or dv.get("fail_code"))
            reason["sub_machines"].append({
                "plc_id":       row.get("sub_plc_id"),
                "machine_name": row.get("machine_name") or f"PLC-{row.get('sub_plc_id')}",
                "status":       status or "DATA",
                "model":        row.get("model_name"),
                "ts":          (row["ts_plc"] or row["ts_server"]).isoformat()
                                if (row.get("ts_plc") or row.get("ts_server")) else None,
            })
    except Exception as exc:
        reason["notes"].append(f"Sub-machine lookup partial: {str(exc)[:80]}")

    if not reason["sub_machines"] and not reason["notes"]:
        reason["notes"].append(
            "Main PLC's L109 (NG bit) fired during this cycle but no "
            "sub-machine recorded a fail — operator may have manually "
            "rejected, or quality station triggered without a sensor "
            "trail.  Line leader should investigate physically."
        )
    return reason


@router.get("/{line_id}/ng-details/{part_code}")
def get_ng_details(
    line_id: int,
    part_code: str,
    user=Depends(get_current_user_optional),
):
    """Return BOTH the auto-derived machine reason AND any existing
    line-leader remark for this NG part.  Public-ish (same posture
    as /cycle-video) so wallboard / TV displays surface it without
    a login."""
    safe_pc = (part_code or "").strip()
    if not safe_pc:
        raise HTTPException(400, "part_code is required")
    with get_conn() as conn:
        _ensure_ng_remarks_table(conn)
        # 2026-05-24 — Operator: "ye tujhe kisne btya ki ye part itne
        # ct se upr gya to ng h, khud se kuch bhi bna rha h kya tu".
        # Auto-derived "machine reason" (from CT vs ideal heuristic) is
        # MEANINGLESS guesswork — a slow cycle isn't necessarily NG.
        # Removed.  NG truth comes from the L109 bit + operator-entered
        # remarks only.  Empty machine_reason kept for API back-compat.
        machine_reason = {}

        cur = dict_cursor(conn)
        cur.execute(
            "SELECT leader_remark, entered_by, audit_trail, created_at, updated_at "
            "FROM mes_ng_remarks "
            "WHERE line_id = %s AND part_code = %s",
            (line_id, safe_pc),
        )
        rr = cur.fetchone()
        leader_section = {
            "leader_remark": rr["leader_remark"] if rr else "",
            "entered_by":    rr["entered_by"]    if rr else None,
            "audit_trail":   rr["audit_trail"]   if rr else [],
            "created_at":    rr["created_at"].isoformat() if rr and rr.get("created_at") else None,
            "updated_at":    rr["updated_at"].isoformat() if rr and rr.get("updated_at") else None,
        }
    return {
        "line_id":        line_id,
        "part_code":      safe_pc,
        "machine_reason": machine_reason,
        "leader":         leader_section,
    }


@router.post("/{line_id}/ng-details/{part_code}")
def save_ng_leader_remark(
    line_id: int,
    part_code: str,
    body: dict,
    user=Depends(get_current_user),
):
    """Line leader writes the exact NG reason after physical inspection.
    UPSERT — overwriting the previous remark keeps the row count low.
    Previous remark + author is preserved in audit_trail JSONB so the
    edit history is never lost."""
    safe_pc = (part_code or "").strip()
    if not safe_pc:
        raise HTTPException(400, "part_code is required")
    text = str(body.get("leader_remark") or "").strip()
    if not text:
        raise HTTPException(400, "leader_remark text is required")
    if len(text) > 2000:
        raise HTTPException(400, "remark too long (max 2000 chars)")
    author = (
        getattr(user, "username", None)
        or getattr(user, "name",     None)
        or getattr(user, "email",    None)
        or "supervisor"
    )
    with get_conn() as conn:
        _ensure_ng_remarks_table(conn)
        cur = dict_cursor(conn)
        # Read current state for audit trail
        cur.execute(
            "SELECT leader_remark, entered_by, audit_trail FROM mes_ng_remarks "
            "WHERE line_id = %s AND part_code = %s",
            (line_id, safe_pc),
        )
        existing = cur.fetchone()
        new_trail = list(existing["audit_trail"]) if (existing and existing.get("audit_trail")) else []
        if existing and existing.get("leader_remark"):
            # Push the previous remark onto the audit trail
            new_trail.append({
                "remark":      existing["leader_remark"],
                "entered_by":  existing.get("entered_by"),
                "replaced_at": datetime.utcnow().isoformat() + "Z",
            })

        cur.execute(
            "INSERT INTO mes_ng_remarks (line_id, part_code, leader_remark, "
            "                            entered_by, audit_trail, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, NOW()) "
            "ON CONFLICT (line_id, part_code) DO UPDATE SET "
            "  leader_remark = EXCLUDED.leader_remark, "
            "  entered_by    = EXCLUDED.entered_by, "
            "  audit_trail   = EXCLUDED.audit_trail, "
            "  updated_at    = NOW() "
            "RETURNING id, created_at, updated_at",
            (line_id, safe_pc, text, author, Json(new_trail)),
        )
        row = cur.fetchone()
        conn.commit()
    return {
        "ok":            True,
        "id":            row["id"],
        "line_id":       line_id,
        "part_code":     safe_pc,
        "leader_remark": text,
        "entered_by":    author,
        "audit_trail":   new_trail,
        "created_at":    row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at":    row["updated_at"].isoformat() if row["updated_at"] else None,
    }


# ──────────────────────────────────────────────────────────────────
# Per-process NG remarks (2026-05-24)
# Operator: video k niche remarks ka option de hr process pe.
# Each machine/station gets its own remark per NG part_code.
# Quality dashboard pulls a summary by shift + date.
# ──────────────────────────────────────────────────────────────────

@router.get("/{line_id}/ng-process-remarks/{part_code}")
def get_ng_process_remarks(
    line_id:   int,
    part_code: str,
    user=Depends(get_current_user_optional),
):
    """Return list of per-machine remarks already saved for this NG part.
    Also returns the list of machines on this line so frontend can render
    a remark input for each machine that doesn't have one yet."""
    safe_pc = (part_code or "").strip().rstrip(":")
    if not safe_pc:
        raise HTTPException(400, "part_code required")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT id, machine_id, machine_name, remark_text, "
            "       created_at, updated_at, created_by "
            "FROM mes_ng_process_remarks "
            "WHERE part_code=%s ORDER BY machine_id",
            (safe_pc,),
        )
        existing = [
            {
                "id":           r["id"],
                "machine_id":   r["machine_id"],
                "machine_name": r["machine_name"],
                "remark_text":  (r["remark_text"] or "").upper(),   # 2026-10-15: CAPITALS
                "created_at":   r["created_at"].isoformat() if r["created_at"] else None,
                "updated_at":   r["updated_at"].isoformat() if r["updated_at"] else None,
                "created_by":   r["created_by"],
            }
            for r in cur.fetchall()
        ]
        # All machines on this line (parent PLC + sub-machines), sorted by seq
        cur.execute(
            "SELECT id, machine_name, machine_seq, parent_plc_id "
            "FROM mes_plc_configs "
            "WHERE line_id=%s "
            "ORDER BY (parent_plc_id IS NOT NULL), "
            "         COALESCE(machine_seq, 9999), id",
            (line_id,),
        )
        machines = [
            {"id": r["id"], "machine_name": r["machine_name"],
             "machine_seq": r["machine_seq"],
             "is_main": r["parent_plc_id"] is None}
            for r in cur.fetchall()
        ]
    return {
        "part_code": safe_pc,
        "line_id":   line_id,
        "machines":  machines,
        "remarks":   existing,
    }


@router.post("/{line_id}/ng-process-remarks/{part_code}")
def save_ng_process_remark(
    line_id:   int,
    part_code: str,
    body:      dict,
    user=Depends(get_current_user),
):
    """UPSERT a per-machine remark for an NG part.  Body:
       { machine_id: int, machine_name: str, remark_text: str }"""
    safe_pc = (part_code or "").strip().rstrip(":")
    try:
        machine_id   = int(body.get("machine_id") or 0)
    except Exception:
        machine_id = 0
    machine_name = (body.get("machine_name") or "").strip()
    remark_text  = (body.get("remark_text")  or "").strip().upper()   # 2026-10-15: stored in CAPITALS
    if not safe_pc or not machine_id or not remark_text:
        raise HTTPException(400, "part_code, machine_id, remark_text required")

    # 2026-09-14 — store the LOGIN ID (username). The old "user_id" key does not
    # exist on the user dict (keys are id/username/role), so created_by saved NULL.
    author = (user.get("username") if isinstance(user, dict) else
              getattr(user, "username", None)) or "unknown"

    with get_conn() as conn:
        # 2026-06-08 — shift from the line's CURRENT active shift row
        # ('current time se fetch'), NOT by matching the synthetic
        # M{machine}-C{cycle} part_code against the main ct_log — that never
        # matched, so every remark used to be saved with shift "UNKNOWN".
        shift_name, record_date = _current_shift(line_id, conn)
        if not record_date:
            from datetime import date as _date
            record_date = _date.today()
        cur = conn.cursor()

        cur.execute(
            "INSERT INTO mes_ng_process_remarks "
            "  (part_code, line_id, machine_id, machine_name, "
            "   remark_text, shift_name, record_date, created_by, updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s, NOW()) "
            "ON CONFLICT (part_code, machine_id) DO UPDATE SET "
            "  remark_text  = EXCLUDED.remark_text, "
            "  machine_name = EXCLUDED.machine_name, "
            "  updated_at   = NOW() "
            "RETURNING id, created_at, updated_at",
            (safe_pc, line_id, machine_id, machine_name,
             remark_text, shift_name, record_date, author),
        )
        row = cur.fetchone()
        conn.commit()
    return {
        "ok":            True,
        "id":            row[0],
        "part_code":     safe_pc,
        "machine_id":    machine_id,
        "machine_name":  machine_name,
        "remark_text":   remark_text,
        "shift_name":    shift_name,
        "record_date":   str(record_date),
        "created_at":    row[1].isoformat() if row[1] else None,
        "updated_at":    row[2].isoformat() if row[2] else None,
    }


@router.get("/{line_id}/ng-process-remarks-summary")
def ng_process_remarks_summary(
    line_id:    int,
    date_from:  str = None,
    date_to:    str = None,
    shift_name: str = None,
    user=Depends(get_current_user_optional),
):
    """Quality dashboard summary — all NG part remarks across machines
    grouped by shift + date.  Filterable by date range and shift."""
    from datetime import date as _date, timedelta as _td
    if not date_from:
        date_from = str(_date.today() - _td(days=7))
    if not date_to:
        date_to = str(_date.today())
    where = "line_id = %s AND record_date BETWEEN %s AND %s"
    params = [line_id, date_from, date_to]
    if shift_name:
        where += " AND shift_name = %s"
        params.append(shift_name)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute(
            f"SELECT record_date, shift_name, part_code, machine_id, "
            f"       machine_name, remark_text, created_at, updated_at, "
            f"       created_by "
            f"FROM mes_ng_process_remarks "
            f"WHERE {where} "
            f"ORDER BY record_date DESC, shift_name, part_code, machine_id",
            params,
        )
        rows = [
            {
                "record_date":  str(r["record_date"]),
                "shift_name":   r["shift_name"],
                "part_code":    r["part_code"],
                "machine_id":   r["machine_id"],
                "machine_name": r["machine_name"],
                "remark_text":  (r["remark_text"] or "").upper(),   # 2026-10-15: CAPITALS
                "created_at":   r["created_at"].isoformat() if r["created_at"] else None,
                "updated_at":   r["updated_at"].isoformat() if r["updated_at"] else None,
                "created_by":   r["created_by"],
            }
            for r in cur.fetchall()
        ]
    return {
        "line_id":   line_id,
        "date_from": date_from,
        "date_to":   date_to,
        "shift":     shift_name,
        "rows":      rows,
        "total":     len(rows),
    }


# 2026-11-20 — operator: admin may edit ALL data, past days included.  Cycle
# comments and NG remarks stay append-only for everyone else; admin / plant_head
# may correct or delete one from Comments History.  The whole old row is kept in
# mes_comment_admin_edits first, so nothing is lost.
_CMT_KINDS = {"Comment":   ("mes_cycle_comments",     "comment"),
              "NG-Remark": ("mes_ng_process_remarks", "remark_text")}


def _cmt_dumps(o) -> str:
    import json as _j
    return _j.dumps(o, default=str)


def _ensure_comment_edits(cur) -> None:
    # checked every time (a catalog lookup, no lock): a cached flag could outlive
    # a rolled-back transaction that created the table
    cur.execute("SELECT to_regclass('mes_comment_admin_edits') AS t")
    if cur.fetchone()["t"] is None:
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_comment_admin_edits (
                           id         SERIAL PRIMARY KEY,
                           kind       VARCHAR(20) NOT NULL,
                           row_id     INTEGER NOT NULL,
                           action     VARCHAR(10) NOT NULL,
                           old_row    JSONB,
                           new_text   TEXT,
                           edited_by  VARCHAR(100),
                           edited_at  TIMESTAMPTZ NOT NULL DEFAULT NOW())""")


def _comment_row(cur, kind: str, row_id: int, line_id: int):
    if kind not in _CMT_KINDS:
        raise HTTPException(400, "type must be Comment or NG-Remark")
    table, _col = _CMT_KINDS[kind]
    cur.execute(f"SELECT * FROM {table} WHERE id = %s FOR UPDATE", (row_id,))
    row = cur.fetchone()
    if not row or (line_id and int(row.get("line_id") or 0) != int(line_id)):
        raise HTTPException(404, "Comment not found")
    return table, _col, row


@router.put("/{line_id}/comments-admin/{row_id}")
def admin_edit_comment(line_id: int, row_id: int, body: dict,
                       admin=Depends(require_admin)):
    """Admin correction of a cycle comment / NG remark (any day).  The author and
    times stay; the text is stored in CAPITALS like every comment."""
    kind = str(body.get("type") or "Comment")
    text = str(body.get("text") or "").strip().upper()
    if not text:
        raise HTTPException(400, "Text is required (use Delete to remove the comment)")
    if len(text) > 2000:
        raise HTTPException(400, "comment too long (max 2000 chars)")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        table, col, row = _comment_row(cur, kind, row_id, line_id)
        _ensure_comment_edits(cur)
        cur.execute("""INSERT INTO mes_comment_admin_edits (kind, row_id, action, old_row, new_text, edited_by)
                       VALUES (%s, %s, 'edit', %s, %s, %s)""",
                    (kind, row_id, Json(row, dumps=_cmt_dumps), text,
                     (admin or {}).get("username")))
        sets, params = [f"{col} = %s"], [text]
        if kind == "Comment" and "leader_name" in body:
            sets.append("leader_name = %s")
            params.append(str(body.get("leader_name") or "").strip() or None)
        params.append(row_id)
        cur.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE id = %s", params)
    return {"ok": True, "id": row_id, "type": kind, "text": text}


@router.delete("/{line_id}/comments-admin/{row_id}")
def admin_delete_comment(line_id: int, row_id: int, type: str = Query("Comment"),
                         admin=Depends(require_admin)):
    """Admin removal of a cycle comment / NG remark; the full row is kept in
    mes_comment_admin_edits."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        table, _col, row = _comment_row(cur, type, row_id, line_id)
        _ensure_comment_edits(cur)
        cur.execute("""INSERT INTO mes_comment_admin_edits (kind, row_id, action, old_row, edited_by)
                       VALUES (%s, %s, 'delete', %s, %s)""",
                    (type, row_id, Json(row, dumps=_cmt_dumps),
                     (admin or {}).get("username")))
        cur.execute(f"DELETE FROM {table} WHERE id = %s", (row_id,))
    return {"ok": True, "id": row_id, "type": type, "deleted": True}


def _comments_line_scope(cur, user, line_id, zone_id):
    """20-Nov-2026 - which lines an ALL-lines (line_id = 0) Comments History
    read covers; None = no restriction (the old behaviour).
      * zone_id given -> only that zone's lines.  The page used to fetch every
        line and drop the other zones in the browser: 82,692 rows / 31 MB for
        30 days, which froze the LAN app.
      * a non-admin login WITH line assignments -> only its assigned lines, the
        same rule as GET /api/lines/, so "All zones" means the user's own zones.
    An admin or an unassigned login keeps the old all-lines read, and a
    specific line (line_id > 0) is never narrowed here."""
    if line_id and line_id > 0:
        return None
    ids = None
    if zone_id:
        cur.execute("SELECT id FROM mes_lines WHERE zone_id = %s", (zone_id,))
        ids = {r["id"] for r in cur.fetchall()}
    if user and user.get("role") != "admin" and user.get("id"):
        cur.execute("SELECT line_id FROM mes_operator_lines WHERE admin_id = %s",
                    (user["id"],))
        mine = {r["line_id"] for r in cur.fetchall()}
        if mine:
            ids = mine if ids is None else (ids & mine)
    if ids is None:
        return None
    return sorted(ids) or [-1]


# 16-Dec-2026 (operator): a comment belongs to its PRODUCTION day, 08:30 -> 08:30 (A shift + B shift + its
# after-midnight / OT part). A note typed at 01:00 on 17-Dec about the 16-Dec B shift is a 16-Dec B-shift note:
# Comments History, its Pareto and its summary filter and show it under 16-Dec, not 17-Dec.
# Day of a comment = the earlier of its stored record_date (the cycle's date the screen sent) and the production
# day it was typed in. The stored date alone is not enough: a panel whose clock / timezone is off sent the NEXT
# day (SA_4W_YRA, 14-Dec B: 130 notes saved as 15-Dec), and a B-shift cycle after 05:30 got the calendar date.
def _cmt_day_sql(created: str, aware: bool) -> str:
    p = (f"(({created} AT TIME ZONE 'Asia/Kolkata') - interval '8 hours 30 minutes')::date" if aware
         else f"({created} - interval '8 hours 30 minutes')::date")
    return f"LEAST(COALESCE(record_date, {p}), {p})"


_CYC_DAY = _cmt_day_sql("created_at", True)     # mes_cycle_comments.created_at = timestamptz
_NG_DAY = _cmt_day_sql("created_at", False)     # mes_ng_process_remarks.created_at = plant-clock timestamp


def _cmt_day_where(day_sql: str, created: str, aware: bool) -> str:
    """`<day> BETWEEN from AND to`, plus a created_at range (a note is typed on or after its day's 08:30;
    notes up to 2 days late still count). Params: (from, to, from, to)."""
    lo = "(%s::date + interval '8 hours 30 minutes')"
    hi = "(%s::date + interval '3 days 8 hours 30 minutes')"
    if aware:
        lo, hi = f"({lo} AT TIME ZONE 'Asia/Kolkata')", f"({hi} AT TIME ZONE 'Asia/Kolkata')"
    return f"{day_sql} BETWEEN %s AND %s AND {created} >= {lo} AND {created} < {hi}"


_FOLD_FROM = "2026-12-22"    # 23-Dec-2026 (operator): OT / tail parts made from 22-12 count in their shift

# 23-Dec-2026: a commented cycle as one bigint (days since 2020-01-01, shift, cycle_seq), the same in SQL and Python,
# so the comments-summary count can test "has a comment" with a hashed ANY() in the pass it already makes
_CK_D0 = _date(2020, 1, 1)
_CK_SH = {"A": 1, "B": 2}
_CK_RE = re.compile(r"^cycle_(\d+)_(\d{4}-\d{2}-\d{2})")
_CK_SQL = ("((t.record_date - DATE '2020-01-01')::bigint * 10000000 + CASE t.shift_name WHEN 'A' THEN 1000000 "
           "WHEN 'B' THEN 2000000 ELSE 3000000 END + t.cycle_seq)")


def _folded_cycles(cur, line_id: int, tbl: str) -> list:
    """[(record_date, shift_name, [ct ids])] of the part-log rows that Auto-OT (mes_auto_ot, status 'ot') or the
    shift-end tail fold (mes_shift_tail_fold) added to a shift: they stay 'GAP' rows dated the calendar day they
    were made, but the dashboard / Hourly Sheet / Track Record count them in that shift.  Only folds of parts made
    from _FOLD_FROM.  Never raises, never aborts the caller's transaction."""
    out = []
    sp = not getattr(cur.connection, "autocommit", False)      # SAVEPOINT only inside a transaction
    for q in ("""SELECT record_date, shift_name, ct_ids FROM mes_auto_ot
                  WHERE line_id = %s AND ct_table = %s AND status = 'ot' AND win_start >= %s::date
                    AND cardinality(ct_ids) > 0""",
              """SELECT record_date, shift_name, ct_ids FROM mes_shift_tail_fold
                  WHERE line_id = %s AND ct_table = %s AND shift_end >= %s::date AND cardinality(ct_ids) > 0"""):
        try:
            if sp:
                cur.execute("SAVEPOINT _fold")
            cur.execute(q, (int(line_id), tbl, _FOLD_FROM))
            for r in cur.fetchall():
                r = r if isinstance(r, dict) else dict(zip(("record_date", "shift_name", "ct_ids"), r))
                out.append((r["record_date"], str(r["shift_name"] or "").upper(), [int(i) for i in r["ct_ids"]]))
            if sp:
                cur.execute("RELEASE SAVEPOINT _fold")
        except Exception:
            if sp:
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT _fold")
                    cur.execute("RELEASE SAVEPOINT _fold")
                except Exception:
                    pass
    return out


def _prod_today():
    """Today's production day on the server clock (before 08:30 = yesterday)."""
    return (datetime.now() - timedelta(hours=8, minutes=30)).date()


@router.get("/{line_id}/comments-history")
def get_comments_history(
    line_id:    int,
    date_from:  Optional[str] = Query(None, description="YYYY-MM-DD"),
    date_to:    Optional[str] = Query(None, description="YYYY-MM-DD"),
    shift_name: Optional[str] = Query(None),
    part_code:  Optional[str] = Query(None, description="exact or substring match"),
    machine_id: Optional[int] = Query(None),
    machine_no: Optional[str] = Query(None, description="16-Nov-2026: the machine_no filter (zone → line → machine_no)"),
    q:          Optional[str] = Query(None, description="text search in comment"),
    zone_id:    Optional[int] = Query(None, description="20-Nov-2026: with line_id = 0, only this zone's lines"),
    days:       Optional[int] = Query(None, ge=1, le=400,
                                      description="last N days ending today on the SERVER "
                                                  "clock; used when date_from / date_to are "
                                                  "not given"),
    user=Depends(get_current_user_optional),
):
    """2026-05-27 — Combined comments + NG-process-remarks history.
    Operator request: dedicated Comments History page with filters +
    CSV export.  Returns rows from BOTH `mes_cycle_comments` (per-cycle
    free-text comments from the Fullscreen video modal) AND
    `mes_ng_process_remarks` (per-machine NG remarks from Wallboard
    sub-machine modals), tagged with a `type` column so the frontend
    can render them in one table.

    line_id = 0 → return rows for ALL lines (admin / multi-line view).
    All filters are optional and combined with AND.

    Default date range: today + last 7 days (operator's typical review
    window).  Override with date_from / date_to in YYYY-MM-DD."""
    from datetime import date as _date, timedelta as _td
    # 2026-10-23 — `days` lets the line screens ask for "yesterday + today"
    # without sending dates.  They used to build date_from/date_to from the
    # PANEL's own clock, and several SA panels run days or months behind
    # (no NTP on the plant LAN), so they asked for old dates and never showed
    # today's comments.
    # 16-Dec-2026 — counted in production days (08:30 -> 08:30): at 01:00 "today" is still yesterday's B shift.
    if not date_from:
        date_from = str(_prod_today() - _td(days=(days - 1) if days else 7))
    if not date_to:
        date_to = str(_prod_today())

    rows = []
    # 2026-09-17 — validate the dates BEFORE they reach Postgres.  They were
    # passed straight through as strings, so `?date_from=notadate` came back
    # as a 500 (psycopg2 InvalidDatetimeFormat) — a client mistake reported
    # as a server crash, which sends whoever is on call hunting for a broken
    # query.  Found by pmaudit/chaos.py feeding malformed input everywhere.
    for _label, _val in (("date_from", date_from), ("date_to", date_to)):
        if _val:
            try:
                datetime.strptime(_val, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(400, f"{_label} must be YYYY-MM-DD")

    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_cycle_comments_table(conn)   # 2026-06-08 — ensure shift/machine cols exist
        _scope = _comments_line_scope(cur, user, line_id, zone_id)   # 20-Nov-2026
        # 20-Nov-2026 - the big reads below use a plain cursor and build dicts
        # with zip(): the dict cursor's per-field cost was ~2 s on 47k rows.
        tcur = conn.cursor()
        def _all(c):
            cols = [d[0] for d in c.description]
            return [dict(zip(cols, t)) for t in c.fetchall()]

        # ── 1. Per-cycle comments ───────────────────────────────────
        # 2026-06-08 — mes_cycle_comments now carries shift_name + machine_*
        # (stamped at save time), so shift/machine filters apply here too and
        # the source is no longer skipped when those filters are set.
        cyc_where = _cmt_day_where(_CYC_DAY, "created_at", True)    # 16-Dec-2026: production day
        cyc_params = [date_from, date_to, date_from, date_to]
        if line_id and line_id > 0:
            cyc_where += " AND line_id = %s"
            cyc_params.append(line_id)
        if _scope is not None:
            cyc_where += " AND line_id = ANY(%s)"
            cyc_params.append(_scope)
        if shift_name:
            cyc_where += " AND shift_name = %s"
            cyc_params.append(shift_name)
        if machine_id:
            cyc_where += " AND machine_id = %s"
            cyc_params.append(machine_id)
        if machine_no:
            cyc_where += " AND machine_no = %s"
            cyc_params.append(machine_no)
        if part_code:
            cyc_where += " AND part_code ILIKE %s"
            cyc_params.append(f"%{part_code}%")
        if q:
            cyc_where += " AND comment ILIKE %s"
            cyc_params.append(f"%{q}%")
        tcur.execute(
            f"SELECT id, line_id, part_code, comment, author, leader_name, "
            f"       shift_name, machine_id, machine_name, record_date, "
            f"       created_at AS ts, {_CYC_DAY} AS prod_day "
            f"FROM mes_cycle_comments "
            f"WHERE {cyc_where} "
            f"ORDER BY created_at DESC",
            cyc_params,
        )
        for r in _all(tcur):
            rows.append({
                "type":         "Comment",
                "id":           r["id"],
                "line_id":      r["line_id"],
                "part_code":    r["part_code"],
                "shift_name":   r.get("shift_name"),
                "machine_id":   r.get("machine_id"),
                "machine_name": r.get("machine_name"),
                "text":         (r["comment"] or "").upper(),   # 2026-10-15: shown in CAPITALS
                "author":       r["author"],
                "leader_name":  r.get("leader_name"),
                "ts":           r["ts"].isoformat() if r["ts"] else None,
                "record_date":  (str(r["record_date"]) if r.get("record_date")
                                 else (r["ts"].date().isoformat() if r["ts"] else None)),
                "prod_date":    str(r["prod_day"]) if r.get("prod_day") else None,   # 16-Dec-2026
            })

        # ── 2. NG process remarks ──────────────────────────────────
        ng_where = f"{_NG_DAY} BETWEEN %s AND %s"       # 16-Dec-2026: production day
        ng_params = [date_from, date_to]
        if line_id and line_id > 0:
            ng_where += " AND line_id = %s"
            ng_params.append(line_id)
        if _scope is not None:
            ng_where += " AND line_id = ANY(%s)"
            ng_params.append(_scope)
        if shift_name:
            ng_where += " AND shift_name = %s"
            ng_params.append(shift_name)
        if machine_id:
            ng_where += " AND machine_id = %s"
            ng_params.append(machine_id)
        if machine_no:
            ng_where += " AND machine_no = %s"
            ng_params.append(machine_no)
        if part_code:
            ng_where += " AND part_code ILIKE %s"
            ng_params.append(f"%{part_code}%")
        if q:
            ng_where += " AND remark_text ILIKE %s"
            ng_params.append(f"%{q}%")
        tcur.execute(
            f"SELECT id, line_id, part_code, machine_id, machine_name, "
            f"       remark_text, created_by, shift_name, record_date, "
            f"       COALESCE(updated_at, created_at) AS ts, {_NG_DAY} AS prod_day "
            f"FROM mes_ng_process_remarks "
            f"WHERE {ng_where} "
            f"ORDER BY COALESCE(updated_at, created_at) DESC",
            ng_params,
        )
        for r in _all(tcur):
            rows.append({
                "type":         "NG-Remark",
                "id":           r["id"],
                "line_id":      r["line_id"],
                "part_code":    r["part_code"],
                "shift_name":   r["shift_name"],
                "machine_id":   r["machine_id"],
                "machine_name": r["machine_name"],
                "text":         (r["remark_text"] or "").upper(),   # 2026-10-15: shown in CAPITALS
                "author":       r["created_by"],
                "ts":           r["ts"].isoformat() if r["ts"] else None,
                "record_date":  str(r["record_date"]) if r["record_date"] else None,
                "prod_date":    str(r["prod_day"]) if r.get("prod_day") else None,   # 16-Dec-2026
            })

        # ── 3. Cycle time per row ───────────────────────────────────
        # The comment/remark tables don't store CT, so resolve it from the cycle
        # the part_code points at: main-line "cycle_<seq>_<date>" → the line's
        # own ct_log; sub-machine "M<mid>-C<seq>-<date>" → mes_submachine_ct_log.
        # 2026-09-16 — BATCHED (was N+1).  This used to run ONE ct_log query per
        # comment row: at limit=50 that is 50+ round-trips and made this the
        # slowest call in the app (measured 1.5-2.0 s, every other page endpoint
        # is 10-70 ms).  Now every row's key is parsed first, bucketed by the
        # table it needs, and each table is read in ONE query — a couple of
        # queries total regardless of how many rows are returned.
        import re as _re
        _tbl_by_line = {}
        cur.execute("SELECT id, db_table_name FROM mes_lines "
                    "WHERE db_table_name IS NOT NULL AND db_table_name <> ''")
        for _lr in cur.fetchall():
            _tbl_by_line[_lr["id"]] = _lr["db_table_name"]
        _ct_tbl_ok = {}
        def _ct_ok(tbl):
            if tbl not in _ct_tbl_ok:
                cur.execute("SELECT to_regclass(%s) AS e", (tbl,))
                _ct_tbl_ok[tbl] = bool(cur.fetchone()["e"])
            return _ct_tbl_ok[tbl]

        # The lookup is keyed on (cycle_seq, record_date, SHIFT).  The shift is
        # essential, not cosmetic: cycle_seq restarts every shift, so one
        # (seq, date) matches up to 5 ct_log rows (A / B / GAP) whose CTs are
        # wildly different (measured 7.53 / 22.34 / 349.19 s for one key).  The
        # old `LIMIT 1` picked an ARBITRARY one, so the Cycle Time column could
        # show another shift's cycle.  Grouping by (date, shift) also lets the
        # query ride the existing (record_date, shift_name) index — there is no
        # index on cycle_seq, so filtering on it alone would seq-scan.
        _main_groups = {}        # (tbl, date, shift) -> {cycle_seq}
        _sub_groups  = {}        # sub_plc_id -> {cycle_seq}
        _row_keys    = []        # parallel to `rows`
        for _row in rows:
            pc = str(_row.get("part_code") or "")
            key = None
            m = _re.match(r"^cycle_(\d+)_(\d{4}-\d{2}-\d{2})", pc)
            if m:
                base = _tbl_by_line.get(_row.get("line_id"))
                tbl = f"{base}_ct_log" if base else None
                if tbl:
                    _seq  = int(m.group(1))
                    _dt   = m.group(2)
                    _sh   = _row.get("shift_name") or None
                    key = ("main", tbl, _dt, _sh, _seq)
                    _main_groups.setdefault((tbl, _dt, _sh), set()).add(_seq)
            else:
                # 2026-09-19 — keyed on the DATE (and shift) too.  A sub-machine's
                # cycle_seq restarts every shift, so (sub_plc_id, cycle_seq) alone
                # matched up to 451 rows across 27 dates and the CT shown for an
                # NG remark came from an arbitrary day.  The part code carries the
                # date ("M95-C4055-2026-09-16"); the row carries the shift.
                m = _re.match(r"^M(\d+)-C(\d+)-(\d{4}-\d{2}-\d{2})?", pc)
                if m:
                    _mid, _seq = int(m.group(1)), int(m.group(2))
                    _dt = m.group(3) or _row.get("record_date")
                    _sh = _row.get("shift_name") or None
                    key = ("sub", _mid, _dt, _sh, _seq)
                    _sub_groups.setdefault((_mid, _dt, _sh), set()).add(_seq)
            _row_keys.append(key)

        # One indexed query per (table, date, shift) group instead of per row.
        # Each hit is (cycle time, when the cycle ran).  The second is the
        # video's own capture time — the page used to show only the time the
        # COMMENT was typed, which can be an hour after the cycle.
        _main_ct = {}
        for (_tbl, _dt, _sh), _seqs in _main_groups.items():
            if not _seqs or not _ct_ok(_tbl):
                continue
            try:
                if _sh:
                    tcur.execute(
                        f"SELECT cycle_seq, ct_value, ts FROM {_tbl} "
                        f"WHERE record_date = %s AND shift_name = %s "
                        f"  AND cycle_seq = ANY(%s) AND ct_value IS NOT NULL",
                        (_dt, _sh, list(_seqs)))
                else:
                    tcur.execute(
                        f"SELECT cycle_seq, ct_value, ts FROM {_tbl} "
                        f"WHERE record_date = %s "
                        f"  AND cycle_seq = ANY(%s) AND ct_value IS NOT NULL",
                        (_dt, list(_seqs)))
                for d in _all(tcur):
                    _main_ct.setdefault((_tbl, _dt, _sh, int(d["cycle_seq"])),
                                        (d["ct_value"], d["ts"]))
            except Exception:
                conn.rollback()
        _sub_ct = {}
        if _sub_groups and _ct_ok("mes_submachine_ct_log"):
            # Rides idx (sub_plc_id, record_date, shift_name, cycle_seq), and the
            # date lets the planner prune to one monthly partition — the old
            # date-less query touched every partition.
            for (_mid, _dt, _sh), _seqs in _sub_groups.items():
                try:
                    _q = ("SELECT cycle_seq, ct_seconds, ts_start FROM mes_submachine_ct_log "
                          "WHERE sub_plc_id = %s AND cycle_seq = ANY(%s) "
                          "  AND ct_seconds IS NOT NULL")
                    _p = [_mid, list(_seqs)]
                    if _dt:
                        _q += " AND record_date = %s"
                        _p.append(_dt)
                    if _sh:
                        _q += " AND shift_name = %s"
                        _p.append(_sh)
                    tcur.execute(_q, _p)
                    for d in _all(tcur):
                        _sub_ct.setdefault((_mid, _dt, _sh, int(d["cycle_seq"])),
                                           (d["ct_seconds"], d["ts_start"]))
                except Exception:
                    conn.rollback()

        # Attach the resolved CT and capture time back onto each row.
        #   video_ts — when the cycle ran, i.e. when its video was captured
        #   ts_local — when the comment was typed
        # Both are plain plant-clock "YYYY-MM-DD HH:MM:SS" strings, so the page
        # and the exports split them into Date / Time without any timezone
        # arithmetic on whatever clock the viewing laptop happens to have.
        def _clock(v):
            try:
                return v.strftime("%Y-%m-%d %H:%M:%S") if v else None
            except Exception:
                return None
        for _row, key in zip(rows, _row_keys):
            ctv, vts = None, None
            try:
                hit = None
                if key and key[0] == "main":
                    hit = _main_ct.get((key[1], key[2], key[3], key[4]))
                elif key and key[0] == "sub":
                    hit = _sub_ct.get((key[1], key[2], key[3], key[4]))
                if hit is not None:
                    if hit[0] is not None:
                        ctv = round(float(hit[0]), 2)
                    vts = _clock(hit[1])
            except Exception:
                ctv, vts = None, None
            _row["cycle_time"] = ctv
            _row["video_ts"] = vts
            _t = _row.get("ts")
            _row["ts_local"] = _t[:19].replace("T", " ") if _t else None

    # Newest first, by WHEN THE CYCLE RAN — the Date / Time columns show the
    # capture time now, and ordering by comment time made them read out of
    # sequence (a comment typed at 12:01 about an 11:13 cycle sat above one
    # typed at 12:00 about 11:58).  A row whose cycle was not found falls back
    # to its comment time.  The comment time is the tie-break, and it matters:
    # WallboardLeft takes the FIRST row per part_code as that cycle's latest
    # note, so within one cycle the newest comment must still come first.
    rows.sort(key=lambda x: (x.get("video_ts") or x.get("ts_local") or "",
                             x.get("ts_local") or ""), reverse=True)

    # 20-Nov-2026 - returned as a ready JSONResponse: every value is already a
    # str / int / float / None, and FastAPI's generic encoder spent ~1.5 s
    # walking 47k rows (json.dumps takes 0.2 s).  Same JSON out.
    return JSONResponse({
        "line_id":   line_id,
        "date_from": date_from,
        "date_to":   date_to,
        "filters":   {
            "shift_name": shift_name,
            "machine_id": machine_id,
            "part_code":  part_code,
            "q":          q,
        },
        "rows":      rows,
        "total":     len(rows),
    })


@router.get("/{line_id}/comments-summary")
def get_comments_summary(
    line_id:    int,   # 0 = all lines (mirrors /{line_id}/comments-history)
    date_from:  Optional[str] = Query(None, description="YYYY-MM-DD"),
    date_to:    Optional[str] = Query(None, description="YYYY-MM-DD"),
    shift_name: Optional[str] = Query(None),
    zone_id:    Optional[int] = Query(None, description="20-Nov-2026: with line_id = 0, only this zone's lines"),
    machine_no: Optional[str] = Query(None, description="21-Dec-2026: a process (sub-machine) of the line -> its own figures"),
    user=Depends(get_current_user_optional),
):
    """

    # 2026-09-17 — validate the dates BEFORE they reach Postgres.  They were
    # passed through as raw strings, so `?date_from=notadate` came back as a
    # 500 (psycopg2 InvalidDatetimeFormat) — a client mistake reported as a
    # server crash, which sends whoever is on call hunting for a broken query.
    # Found by pmaudit/chaos.py feeding malformed input at every parameter.
    for _label, _val in (("date_from", date_from), ("date_to", date_to)):
        if _val:
            try:
                datetime.strptime(_val, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(400, f"{_label} must be YYYY-MM-DD")
2026-09-16 — Headline numbers for the window the Comments History page is
    showing: how many parts ran, how many of those were OVER TARGET (cycle time
    above the line's ideal_cycle_time), and how many carried a comment — each
    with its share.  Operator: "total duration me kitne total part the, kitne
    overtarget the, kitne comment dale, with percent".

    Parts + over-target come from each line's `*_ct_log` (counted with the
    (record_date, shift_name) index, so it stays fast over long ranges);
    comments are counted from mes_cycle_comments over the same window.
    line_id = 0 aggregates every line."""
    from datetime import date as _date, timedelta as _td
    if not date_from:
        date_from = str(_date.today() - _td(days=7))
    if not date_to:
        date_to = str(_date.today())

    total_parts = 0
    over_target = 0
    commented_over = 0     # 23-Dec-2026: over-target parts with at least one comment (each part once)
    per_line    = []
    # 2026-12-21 (operator, YCA_SS_01 UPPER_RAIL_GREASING: comments typed but "Commented 0 %"; "baki process ko
    # bhi dekh lena"): with a process picked, the figures are that process's — its cycles in
    # mes_submachine_ct_log against its own ideal CT (as the Wallboard), and its comments = the remarks typed on
    # its cycles (mes_ng_process_remarks, one per cycle).  The line / Final machine keeps the figures below.
    if line_id and line_id > 0 and (machine_no or "").strip():
        sub = _comments_sub_summary(line_id, machine_no.strip(), date_from, date_to, shift_name, user)
        if sub is not None:
            return sub
    with get_conn() as conn:
        conn.autocommit = True          # read-only; a missing ct_log must not
        try:                            # poison the loop over the other lines
            cur = dict_cursor(conn)
            _scope = _comments_line_scope(cur, user, line_id, zone_id)   # 20-Nov-2026
            if line_id and line_id > 0:
                cur.execute("SELECT id, line_name, db_table_name, ideal_cycle_time "
                            "FROM mes_lines WHERE id = %s", (line_id,))
            elif _scope is not None:
                cur.execute("SELECT id, line_name, db_table_name, ideal_cycle_time "
                            "FROM mes_lines WHERE db_table_name IS NOT NULL "
                            "AND db_table_name <> '' AND id = ANY(%s) ORDER BY id", (_scope,))
            else:
                cur.execute("SELECT id, line_name, db_table_name, ideal_cycle_time "
                            "FROM mes_lines WHERE db_table_name IS NOT NULL "
                            "AND db_table_name <> '' ORDER BY id")
            _lines = cur.fetchall() or []
            # 23-Dec-2026: the cycles that carry a comment (cycle_<seq>_<date> + the shift it was typed in), each
            # once, per line — read once for every line here; matched to the over-target parts below.
            _ckeys = {}
            try:
                _kw = _cmt_day_where(_CYC_DAY, "created_at", True)
                _kp = [date_from, date_to, date_from, date_to]
                if line_id and line_id > 0:
                    _kw += " AND line_id = %s"; _kp.append(line_id)
                if _scope is not None:
                    _kw += " AND line_id = ANY(%s)"; _kp.append(_scope)
                if shift_name:
                    _kw += " AND shift_name = %s"; _kp.append(shift_name)
                tcur = conn.cursor()            # plain rows, parsed here (regexp in SQL took 5x longer)
                tcur.execute(f"SELECT line_id, part_code, shift_name FROM mes_cycle_comments "
                             f"WHERE {_kw} AND part_code LIKE 'cycle\\_%%'", _kp)
                for _lid, _pc, _sh in tcur.fetchall():
                    _m = _CK_RE.match(_pc or "")
                    if _lid is None or not _m or int(_m.group(1)) >= 1_000_000:
                        continue
                    _seq, _d = int(_m.group(1)), _date.fromisoformat(_m.group(2))
                    e = _ckeys.setdefault(int(_lid), {"keys": set(), "pairs": set()})
                    # one bigint per (date, shift, cycle) -> a hashed ANY() lookup inside the count query below
                    e["keys"].add((_d - _CK_D0).days * 10_000_000 + _CK_SH.get(str(_sh or "").upper(), 3) * 1_000_000 + _seq)
                    e["pairs"].add((_seq, _d))
                for e in _ckeys.values():
                    e["keys"] = sorted(e["keys"])
                    e["seqs"] = [q for q, _d in e["pairs"]]
                    e["ds"] = [_d for q, _d in e["pairs"]]
            except Exception:
                _ckeys = {}
            for _l in _lines:
                base = (_l.get("db_table_name") or "").strip()
                # identifier guard — the table name is interpolated into SQL
                if not base or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", base):
                    continue
                tbl = base + "_ct_log"
                try:
                    cur.execute("SELECT to_regclass(%s) AS e", (tbl,))
                    if not (cur.fetchone() or {}).get("e"):
                        continue
                    ideal = float(_l.get("ideal_cycle_time") or 0)
                    _w = "record_date BETWEEN %s AND %s"
                    _p = [date_from, date_to]
                    if shift_name:
                        _w += " AND shift_name = %s"
                        _p.append(shift_name)
                    # 2026-12-07 — operator: "dashboard pe approx 23% over target hai jabki comment
                    # history page par approx 85% hai" (YWD_SS, same day).  The dashboard judges each
                    # cycle against the CT of the MODEL that made it (INNER 23 s / OUTER 14.4 s,
                    # routers/model_timeline.py); this count used the line's one CT, so every INNER
                    # cycle (~18 s) came out over target.  Same rule as the dashboard now (the model
                    # = the last timeline row started at or before the cycle; its CT, or the line CT
                    # when that row has none or the cycle is older than the timeline); lines without
                    # a model timeline keep the line CT.  The timeline is read once and each cycle is
                    # placed in it by width_bucket (binary search) — a per-row subquery made "all
                    # lines, 30 days" 6x slower.
                    _thr, _tp = "%s", [ideal]
                    try:
                        cur.execute("SELECT started_at, ideal_ct FROM mes_line_model_log "
                                    "WHERE line_id = %s AND started_at <= %s::date + 1 "
                                    "ORDER BY started_at, id", (int(_l["id"]), date_to))
                        _tl = cur.fetchall() or []
                        if _tl:
                            _thr = ("COALESCE((%s::numeric[])[width_bucket(t.ts, %s::timestamp[])], %s)")
                            _tp = [[(float(x["ideal_ct"]) if x.get("ideal_ct") is not None
                                     and float(x["ideal_ct"]) > 0 else None) for x in _tl],
                                   [x["started_at"] for x in _tl], ideal]
                    except Exception:
                        _thr, _tp = "%s", [ideal]
                    from routers.model_timeline import over_sql as _over_sql   # 2026-12-18: + 0.1 s from 18-12
                    _k = _ckeys.get(int(_l["id"]))
                    if _k and _k["keys"]:      # 23-Dec-2026: + the over-target cycles that carry a comment, same pass
                        cur.execute(
                            f"SELECT count(*) AS total, "
                            f"       count(*) FILTER (WHERE {_over_sql('t.ct_value', _thr, 't.record_date')}) AS over, "
                            f"       count(DISTINCT {_CK_SQL}) FILTER (WHERE {_CK_SQL} = ANY(%s::bigint[]) "
                            f"             AND {_over_sql('t.ct_value', _thr, 't.record_date')}) AS co "
                            f"FROM {tbl} t WHERE {_w} AND t.ct_value IS NOT NULL",
                            _tp + [_k["keys"]] + _tp + _p)
                    else:
                        cur.execute(
                            f"SELECT count(*) AS total, "
                            f"       count(*) FILTER (WHERE {_over_sql('t.ct_value', _thr, 't.record_date')}) AS over, "
                            f"       0 AS co "
                            f"FROM {tbl} t WHERE {_w} AND t.ct_value IS NOT NULL",
                            _tp + _p)
                    r = cur.fetchone() or {}
                    t = int(r.get("total") or 0)
                    o = int(r.get("over") or 0)
                    co = int(r.get("co") or 0)
                    # 23-Dec-2026 (operator: SA_4W_YRA 21-12 B OT, ~900 parts shown under 22-12 GAP): the parts
                    # Auto-OT / the tail fold added to a shift count in THAT shift (as the dashboard), not in the
                    # next day's GAP where the part log keeps them.  Parts made from 22-12 (_FOLD_FROM).
                    _fold = _folded_cycles(cur, int(_l["id"]), tbl)
                    if _fold:
                        _moved = sorted({i for _d, _s, ids in _fold for i in ids})
                        _own = sorted({i for _d, _s, ids in _fold
                                       if str(date_from) <= str(_d) <= str(date_to)
                                       and (not shift_name or _s == str(shift_name).strip().upper())
                                       for i in ids})
                        _cnt = (f"SELECT count(*) AS total, "
                                f"       count(*) FILTER (WHERE {_over_sql('t.ct_value', _thr, 't.record_date')}) AS over "
                                f"FROM {tbl} t WHERE t.id = ANY(%s) AND t.ct_value IS NOT NULL")
                        cur.execute(_cnt + f" AND {_w}", _tp + [_moved] + _p)
                        r = cur.fetchone() or {}
                        t -= int(r.get("total") or 0)
                        o -= int(r.get("over") or 0)
                        if _own:
                            cur.execute(_cnt, _tp + [_own])
                            r = cur.fetchone() or {}
                            t += int(r.get("total") or 0)
                            o += int(r.get("over") or 0)
                            if _k:
                                cur.execute(
                                    f"WITH cm AS (SELECT DISTINCT seq, d FROM unnest(%s::int[], %s::date[]) AS k(seq, d)) "
                                    f"SELECT count(DISTINCT (cm.d, cm.seq)) FILTER (WHERE {_over_sql('t.ct_value', _thr, 't.record_date')}) AS n "
                                    f"FROM {tbl} t JOIN cm ON t.record_date = cm.d AND t.cycle_seq = cm.seq "
                                    f"WHERE t.id = ANY(%s) AND t.ct_value IS NOT NULL",
                                    [list(_k["seqs"]), list(_k["ds"])] + _tp + [_own])
                                co += int((cur.fetchone() or {}).get("n") or 0)
                    # 23-Dec-2026 (operator: "over target part par comment 100% se jyda kaise"): Commented % = the
                    # over-target parts that carry a comment, each part once (co above).  A second comment on a part,
                    # or a comment on a part within target, no longer adds to it, so it never passes 100 %.
                    co = min(co, o)
                    total_parts += t
                    over_target += o
                    commented_over += co
                    if t:
                        per_line.append({
                            "line_id":   _l["id"],
                            "line_name": _l["line_name"],
                            "ideal_cycle_time": ideal or None,
                            "parts": t, "over_target": o,
                            "over_target_pct": round(o * 100.0 / t, 2),
                            "commented_over": co,
                        })
                except Exception:
                    continue

            # Comments over the same window (same source the table lists).
            _cw = _cmt_day_where(_CYC_DAY, "created_at", True)    # 16-Dec-2026: production day
            _cp = [date_from, date_to, date_from, date_to]
            if line_id and line_id > 0:
                _cw += " AND line_id = %s"
                _cp.append(line_id)
            if _scope is not None:
                _cw += " AND line_id = ANY(%s)"
                _cp.append(_scope)
            if shift_name:
                _cw += " AND shift_name = %s"
                _cp.append(shift_name)
            comments = 0
            try:
                cur.execute(f"SELECT count(*) AS n FROM mes_cycle_comments WHERE {_cw}", _cp)
                comments = int((cur.fetchone() or {}).get("n") or 0)
            except Exception:
                comments = 0
        finally:
            try: conn.autocommit = False
            except Exception: pass

    return {
        "line_id":   line_id,
        "date_from": date_from,
        "date_to":   date_to,
        "shift_name": shift_name,
        "total_parts":      total_parts,
        "over_target":      over_target,
        "over_target_pct":  round(over_target * 100.0 / total_parts, 2) if total_parts else 0.0,
        "comments":         comments,
        "commented_pct":    round(comments * 100.0 / total_parts, 2) if total_parts else 0.0,
        "commented_over":   commented_over,          # 23-Dec-2026: over-target parts with a comment
        "commented_over_pct": round(commented_over * 100.0 / over_target, 2) if over_target else 0.0,
        "per_line":         per_line,
    }


def _comments_sub_summary(line_id, machine_no, date_from, date_to, shift_name, user):
    """comments-summary for one process (sub-machine) of a line; None when machine_no is not one (the Final)."""
    from routers.model_timeline import over_sql as _over_sql
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _scope = _comments_line_scope(cur, user, line_id, None)
        if _scope is not None and line_id not in _scope:
            conn.rollback()
            return None
        cur.execute("""SELECT p.id, p.machine_name, p.ideal_cycle_time, l.line_name, l.ideal_cycle_time AS line_ct
                         FROM mes_plc_configs p JOIN mes_lines l ON l.id = p.line_id
                        WHERE p.line_id = %s AND (p.machine_name = %s OR split_part(p.machine_name, ' ', 1) = %s)
                        ORDER BY p.id""", (line_id, machine_no, machine_no))
        cfgs = cur.fetchall() or []
        w, prm = "record_date BETWEEN %s AND %s", [date_from, date_to]
        if shift_name:
            w += " AND shift_name = %s"; prm.append(shift_name)
        for c in cfgs:
            ideal = float(c["ideal_cycle_time"] or c["line_ct"] or 15.0)
            cur.execute(f"""SELECT COUNT(*) AS total,
                                   COUNT(*) FILTER (WHERE {_over_sql('ct_seconds', '%s', 'record_date')}) AS over
                              FROM mes_submachine_ct_log
                             WHERE sub_plc_id = %s AND {w} AND ct_seconds > 0""", [ideal, c["id"]] + prm)
            r = cur.fetchone() or {}
            t, o = int(r.get("total") or 0), int(r.get("over") or 0)
            if not t:
                continue                # not a process with its own cycles (the Final / main machine)
            nw, np_ = f"{_NG_DAY} BETWEEN %s AND %s AND btrim(remark_text) <> '' AND line_id = %s", [date_from, date_to, line_id]
            nw += " AND (machine_id = %s OR machine_no = %s)"; np_ += [c["id"], machine_no]
            if shift_name:
                nw += " AND shift_name = %s"; np_.append(shift_name)
            cur.execute(f"SELECT COUNT(DISTINCT part_code) AS n FROM mes_ng_process_remarks WHERE {nw}", np_)
            n = int((cur.fetchone() or {}).get("n") or 0)
            # 23-Dec-2026: the over-target cycles of this process with a remark (M<id>-C<seq>-<date>), each once
            co = 0
            if o:
                sw = "s.record_date BETWEEN %s AND %s" + (" AND s.shift_name = %s" if shift_name else "")
                cur.execute(f"""WITH r AS (SELECT DISTINCT (regexp_match(part_code, '^M[0-9]+-C([0-9]+)-'))[1]::int AS seq,
                                        (regexp_match(part_code, '-([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})$'))[1]::date AS d,
                                        shift_name AS sh
                                   FROM mes_ng_process_remarks
                                  WHERE {nw} AND part_code ~ '^M[0-9]+-C[0-9]+-[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$')
                    SELECT COUNT(DISTINCT (r.d, r.sh, r.seq)) FILTER (WHERE {_over_sql('s.ct_seconds', '%s', 's.record_date')}) AS n
                      FROM mes_submachine_ct_log s
                      JOIN r ON s.record_date = r.d AND s.cycle_seq = r.seq AND s.shift_name = r.sh
                     WHERE s.sub_plc_id = %s AND {sw} AND s.ct_seconds > 0""",
                            np_ + [ideal, c["id"]] + prm)
                co = min(o, int((cur.fetchone() or {}).get("n") or 0))
            conn.rollback()
            return {"line_id": line_id, "date_from": date_from, "date_to": date_to, "shift_name": shift_name,
                    "machine_no": machine_no, "machine_name": c["machine_name"], "ideal_cycle_time": ideal,
                    "total_parts": t, "over_target": o,
                    "over_target_pct": round(o * 100.0 / t, 2) if t else 0.0,
                    "comments": n, "commented_pct": round(n * 100.0 / t, 2) if t else 0.0,
                    "commented_over": co, "commented_over_pct": round(co * 100.0 / o, 2) if o else 0.0,
                    "per_line": [{"line_id": line_id, "line_name": c["line_name"], "ideal_cycle_time": ideal,
                                  "parts": t, "over_target": o, "over_target_pct": round(o * 100.0 / t, 2)}]}
        conn.rollback()
    return None


@router.get("/{line_id}/comments-pareto")
def get_comments_pareto(
    line_id:    int,   # path: 0 = all lines (mirrors /{line_id}/comments-history)
    date_from:  Optional[str] = Query(None, description="YYYY-MM-DD"),
    date_to:    Optional[str] = Query(None, description="YYYY-MM-DD"),
    shift_name: Optional[str] = Query(None),
    machine_id: Optional[int] = Query(None, description="restrict to one machine"),
    machine_no: Optional[str] = Query(None, description="restrict to one machine_no"),
    zone_id:    Optional[int] = Query(None, description="restrict to one zone"),
    user=Depends(get_current_user_optional),
):
    """COMMENT-BASED Pareto: ranks the actual comment / NG-remark TEXT by how
    often it repeats, so the MAJOR vs MINOR problems stand out. Scope it with the
    page filters — a specific machine, line or zone (line_id=0 = all lines),
    plus date + shift. Descending with cumulative %. Read-only.

    Bars = the problem text; count = how many times it was recorded."""
    from datetime import date as _date, timedelta as _td
    if not date_from:
        date_from = str(_prod_today() - _td(days=7))     # 16-Dec-2026: production days
    if not date_to:
        date_to = str(_prod_today())

    counts: dict = {}    # lower(text) -> count   (case-insensitive merge)
    labels: dict = {}    # lower(text) -> display spelling
    with get_conn() as conn:
        cur = dict_cursor(conn)
        # Zone filter → its line ids; with line_id = 0 also the user's own
        # lines (20-Nov-2026, same rule as comments-history).
        zone_lines = _comments_line_scope(cur, user, line_id, zone_id)

        def _add(rows_):
            for r in rows_:
                # 2026-12-12: a model tag ("(OTR)" / "(INR)", YWD_SS) is not part of the problem — merged here
                disp = _MODEL_TAG_RE.sub("", (r["t"] or "")).strip()
                if not disp:
                    continue
                k = disp.lower()   # "Bin change" and "Bin Change" are one problem
                counts[k] = counts.get(k, 0) + int(r["n"])
                labels.setdefault(k, disp.upper())   # 2026-10-15: comments shown in CAPITALS

        # per-cycle comments — grouped by the comment text
        w = _cmt_day_where(_CYC_DAY, "created_at", True) + " AND btrim(comment) <> ''"   # 16-Dec-2026: production day
        p = [date_from, date_to, date_from, date_to]
        if line_id:
            w += " AND line_id = %s";   p.append(line_id)
        if shift_name:
            w += " AND shift_name = %s"; p.append(shift_name)
        if machine_id:
            w += " AND machine_id = %s"; p.append(machine_id)
        if machine_no:
            w += " AND machine_no = %s"; p.append(machine_no)
        if zone_lines is not None:
            w += " AND line_id = ANY(%s)"; p.append(zone_lines)
        try:
            cur.execute(f"SELECT mode() WITHIN GROUP (ORDER BY btrim(comment)) AS t, "
                        f"       COUNT(*) AS n "
                        f"FROM mes_cycle_comments WHERE {w} "
                        f"GROUP BY LOWER(btrim(comment))", p)
            _add(cur.fetchall())
        except Exception:
            conn.rollback()

        # per-machine NG remarks — grouped by the remark text
        w2 = f"{_NG_DAY} BETWEEN %s AND %s AND btrim(remark_text) <> ''"   # 16-Dec-2026: production day
        p2 = [date_from, date_to]
        if line_id:
            w2 += " AND line_id = %s";   p2.append(line_id)
        if shift_name:
            w2 += " AND shift_name = %s"; p2.append(shift_name)
        if machine_id:
            w2 += " AND machine_id = %s"; p2.append(machine_id)
        if machine_no:
            w2 += " AND machine_no = %s"; p2.append(machine_no)
        if zone_lines is not None:
            w2 += " AND line_id = ANY(%s)"; p2.append(zone_lines)
        try:
            cur.execute(f"SELECT mode() WITHIN GROUP (ORDER BY btrim(remark_text)) AS t, "
                        f"       COUNT(*) AS n "
                        f"FROM mes_ng_process_remarks WHERE {w2} "
                        f"GROUP BY LOWER(btrim(remark_text))", p2)
            _add(cur.fetchall())
        except Exception:
            conn.rollback()

        # 2026-12-12 — a model-tagged line (YWD_SS) also gets one Pareto per model (OTR / INR): each comment by its tag,
        # an older comment without one by its cycle's model (ct_log ts against mes_line_model_log).
        models = None
        if line_id in COMMENT_MODEL_TAG_LINES and not machine_id and not machine_no:
            try:
                models = _pareto_by_model(cur, line_id, w, p)
            except Exception as exc:
                conn.rollback()
                print(f"[COMMENTS] pareto by model skipped line {line_id}: {exc}", flush=True)

    out = {"date_from": date_from, "date_to": date_to, **_pareto_items(counts, labels)}
    if models is not None:
        out["models"] = models
    return out


def _pareto_items(counts: dict, labels: dict) -> dict:
    items = sorted(({"name": labels[k], "count": v} for k, v in counts.items()),
                   key=lambda x: -x["count"])
    total = sum(x["count"] for x in items)
    run = 0
    for it in items:
        run += it["count"]
        it["pct"]     = round(it["count"] * 100.0 / total, 1) if total else 0.0
        it["cum_pct"] = round(run * 100.0 / total, 1)          if total else 0.0
    return {"total": total, "distinct": len(items), "items": items}


def _pareto_by_model(cur, line_id: int, where: str, params: list) -> list:
    """[{key, label, total, distinct, items}] for OTR then INR (+ "Not known" when some comment has no model)."""
    import bisect
    from zoneinfo import ZoneInfo
    ist = ZoneInfo("Asia/Kolkata")
    cur.execute(f"SELECT comment, part_code, record_date, shift_name, created_at FROM mes_cycle_comments WHERE {where}", params)
    rows = cur.fetchall()
    cur.execute("SELECT started_at, model_name FROM mes_line_model_log WHERE line_id = %s ORDER BY started_at", (line_id,))
    mlog = cur.fetchall()
    starts = [r["started_at"] for r in mlog]
    need = {}
    for r in rows:
        m = _CYCLE_PC_RE.match(r["part_code"] or "")
        if m and not _MODEL_TAG_RE.search(r["comment"] or ""):
            need[(r["record_date"], r["shift_name"], int(m.group(1)))] = None
    if need:
        cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (line_id,))
        tbl = (cur.fetchone() or {}).get("db_table_name")
        if tbl and re.match(r"^[a-z0-9_]+$", tbl):
            ks = list(need)
            cur.execute(f"""SELECT l.record_date, l.shift_name, l.cycle_seq, MAX(l.ts) AS ts FROM {tbl}_ct_log l
                             JOIN unnest(%s::date[], %s::text[], %s::int[]) AS k(d, s, q)
                               ON l.record_date = k.d AND l.shift_name = k.s AND l.cycle_seq = k.q
                            GROUP BY 1, 2, 3""", ([k[0] for k in ks], [k[1] for k in ks], [k[2] for k in ks]))
            for c in cur.fetchall():
                need[(c["record_date"], c["shift_name"], int(c["cycle_seq"]))] = c["ts"]

    def model_at(t):
        i = bisect.bisect_right(starts, t) - 1
        return mlog[i]["model_name"] if i >= 0 else None

    groups = {"OTR": ({}, {}), "INR": ({}, {}), "NA": ({}, {})}
    for r in rows:
        raw = (r["comment"] or "").strip()
        tm = _MODEL_TAG_RE.search(raw)
        tag = tm.group(1).upper() if tm else None
        if not tag:
            m = _CYCLE_PC_RE.match(r["part_code"] or "")
            t = need.get((r["record_date"], r["shift_name"], int(m.group(1)))) if m else None
            if t is None and r["created_at"] is not None:
                t = r["created_at"].astimezone(ist).replace(tzinfo=None)
            tag = _model_tag(model_at(t)) if t is not None else None
        disp = _MODEL_TAG_RE.sub("", raw).strip()
        if not disp:
            continue
        cnt, lab = groups[tag or "NA"]
        k = disp.lower()
        cnt[k] = cnt.get(k, 0) + 1
        lab.setdefault(k, disp.upper())
    out = []
    for key, label in (("OTR", "OTR model"), ("INR", "INR model"), ("NA", "Model not known")):
        cnt, lab = groups[key]
        if key == "NA" and not cnt:
            continue
        out.append({"key": key, "label": label, **_pareto_items(cnt, lab)})
    return out


@router.get("/{line_id}/ng-list")
def list_ng_parts_for_slot(
    line_id:    int,
    date:       str = Query(..., description="record_date, YYYY-MM-DD"),
    slot_label: str = Query(..., description='slot label like "08:30-09:30"'),
    user=Depends(get_current_user_optional),
):
    """All NG parts within a single hourly slot — feeds the popup that
    opens when the operator clicks the NG count cell in the slot table.
    Returns a table-friendly shape with one row per NG part.  Each
    row joins:
      • cycle metadata (ct_log)            → cycle_seq, ct_value, ts
      • machine reason summary (computed)  → CT deviation badge
      • leader remark (mes_ng_remarks)     → existing line-leader note
    """
    # Parse "HH:MM-HH:MM"
    try:
        start_s, end_s = slot_label.split("-", 1)
        sh, sm = int(start_s[:2]), int(start_s[3:5])
        eh, em = int(end_s[:2]),   int(end_s[3:5])
    except Exception:
        raise HTTPException(400, f"Bad slot_label: {slot_label!r} (expect HH:MM-HH:MM)")
    with get_conn() as conn:
        _ensure_ng_remarks_table(conn)
        cur = dict_cursor(conn)
        # Find this line's ct_log table
        cur.execute("SELECT db_table_name, ideal_cycle_time "
                    "FROM mes_lines WHERE id = %s", (line_id,))
        lr = cur.fetchone()
        if not lr or not lr.get("db_table_name"):
            raise HTTPException(404, f"Line {line_id} not found / no ct_log table")
        tbl   = lr["db_table_name"]
        ideal = float(lr["ideal_cycle_time"]) if lr.get("ideal_cycle_time") else None
        # 2026-09-14 — Guard lines whose per-line ct_log was never created
        # (sub-assembly lines 33-41). Querying {tbl}_ct_log raised
        # UndefinedTable → HTTP 500 every time the operator clicked an NG cell.
        # Return an empty list instead so the popup opens cleanly with no rows.
        cur.execute("SELECT to_regclass(%s) AS reg", (f"{tbl}_ct_log",))
        if not cur.fetchone()["reg"]:
            return {"line_id": line_id, "date": date, "slot_label": slot_label,
                    "count": 0, "rows": []}
        # Cross-midnight slot? if end < start, end belongs to next day.
        # For simplicity treat as "ts BETWEEN ... and ..." on same record_date —
        # cycles.csv keys each row by start_date so this matches the
        # collector's slot-rollup convention.
        cur.execute(
            f"""SELECT ct.cycle_seq, ct.part_code, ct.ct_value, ct.ts,
                       nr.leader_remark, nr.entered_by, nr.updated_at AS remark_updated
                FROM {tbl}_ct_log ct
                LEFT JOIN mes_ng_remarks nr
                       ON nr.line_id = %s AND nr.part_code = ct.part_code
                WHERE ct.record_date = %s
                  AND ct.is_ng = TRUE
                  AND EXTRACT(HOUR FROM ct.ts) * 60 + EXTRACT(MINUTE FROM ct.ts)
                      BETWEEN %s AND %s
                ORDER BY ct.ts ASC""",
            (line_id, date, sh * 60 + sm, eh * 60 + em - 1),
        )
        rows = cur.fetchall() or []

    # 2026-06-18 — register=truth NG list.  Keep every real NG — INCLUDING the
    # ones with no scanned barcode (the PLC register D102 counts those too;
    # a scan-fail still ran a full inspection) — and drop only the non-NG
    # noise the register also ignores: sub-CT warm-up phantoms (CT < 0.67×ideal)
    # and gap-time junk "cycles" (CT in the hundreds/thousands of seconds).
    # The frontend USED to require a part_code, which wrongly hid genuine NGs
    # the operator didn't barcode-scan (e.g. 5 of 6 NG one shift showed as 1).
    _idl   = float(ideal) if ideal and float(ideal) > 0 else 15.0
    _ng_lo = _idl * 0.67
    _ng_hi = max(600.0, _idl * 40.0)

    result = []
    for r in rows:
        ct = float(r["ct_value"]) if r.get("ct_value") is not None else None
        if ct is None or ct < _ng_lo or ct > _ng_hi:
            continue            # drop phantom / gap-junk; keep real NG (barcoded or not)
        # 2026-05-26 — machine_alarm intentionally left empty.
        # Operator clarified CT has NO relation to NG (slow cycle ≠ NG).
        # Future PY-style alarm-name config will populate this from
        # actual PLC alarm bits.  For now: empty placeholder so the
        # column in NgListModal renders "—".
        result.append({
            "cycle_seq":      r.get("cycle_seq"),
            "part_code":      r.get("part_code") or "",
            "ct_value":       ct,
            "ts":             r["ts"].isoformat() if r.get("ts") else None,
            "machine_alarm":  "",
            "leader_remark":  r.get("leader_remark") or "",
            "entered_by":     r.get("entered_by"),
            "remark_updated": r["remark_updated"].isoformat()
                                  if r.get("remark_updated") else None,
        })
    return {
        "line_id":    line_id,
        "date":       date,
        "slot_label": slot_label,
        "count":      len(result),
        "rows":       result,
    }


# ============================================================
# SHIFT-END NG MAIL → Quality team
# ============================================================
# 2026-06-09 — Quality NG-mail recipients, DB-backed.  Set live from the
# Quality panel UI; send-ng-mail reads these FIRST (.env only as fallback),
# so changing the recipient takes effect immediately — NO restart needed.
# ============================================================
def _ensure_quality_mail_config(conn):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_quality_mail_config (
            line_id     INTEGER PRIMARY KEY,
            to_emails   TEXT,
            cc_emails   TEXT,
            updated_by  TEXT,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
    """)
    conn.commit()


def _get_quality_mail_config(line_id):
    """(to_emails, cc_emails) from DB for this line, or (None, None)."""
    try:
        with get_conn() as conn:
            _ensure_quality_mail_config(conn)
            cur = conn.cursor()
            cur.execute(
                "SELECT to_emails, cc_emails FROM mes_quality_mail_config "
                "WHERE line_id = %s", (line_id,))
            r = cur.fetchone()
            if r:
                return (r[0], r[1])
    except Exception:
        pass
    return (None, None)


@router.get("/{line_id}/quality-mail-config")
def get_quality_mail_config(line_id: int, user=Depends(get_current_user_optional)):
    """Current NG-mail recipients for this line (DB), plus the .env values as
    the effective fallback so the UI can show what's actually in use."""
    import os as _os
    to_db, cc_db = _get_quality_mail_config(line_id)
    upd_by = None; upd_at = None
    try:
        with get_conn() as conn:
            _ensure_quality_mail_config(conn)
            cur = conn.cursor()
            cur.execute(
                "SELECT updated_by, updated_at FROM mes_quality_mail_config "
                "WHERE line_id = %s", (line_id,))
            r = cur.fetchone()
            if r:
                upd_by = r[0]
                upd_at = r[1].isoformat() if r[1] else None
    except Exception:
        pass
    return {
        "line_id":    line_id,
        "to_emails":  to_db or "",
        "cc_emails":  cc_db or "",
        "env_to":     _os.getenv("QUALITY_NG_TO", ""),
        "env_cc":     _os.getenv("QUALITY_NG_CC", ""),
        "source":     "db" if (to_db or "").strip() else "env",
        "updated_by": upd_by,
        "updated_at": upd_at,
    }


@router.post("/{line_id}/quality-mail-config")
def set_quality_mail_config(line_id: int, body: dict, user=Depends(get_current_user)):
    """Set/Update NG-mail recipients for this line.  Effective IMMEDIATELY for
    the next 'Send to Quality' — NO restart.
    Body: { to_emails: 'a@x.com,b@y.com', cc_emails?: '...' }"""
    import re as _re
    to_emails = str(body.get("to_emails") or "").strip()
    cc_emails = str(body.get("cc_emails") or "").strip()
    toks = [t.strip() for t in to_emails.split(",") if t.strip()]
    if not toks:
        raise HTTPException(400, "At least one recipient email required (comma-separated)")
    _ok = lambda t: bool(_re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", t))
    bad = [t for t in toks if not _ok(t)] + \
          [t for t in (cc_emails.split(",") if cc_emails else []) if t.strip() and not _ok(t.strip())]
    if bad:
        raise HTTPException(400, f"Invalid email(s): {', '.join(bad)}")
    author = (getattr(user, "username", None) or getattr(user, "name", None)
              or getattr(user, "email", None) or "operator")
    with get_conn() as conn:
        _ensure_quality_mail_config(conn)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO mes_quality_mail_config "
            "  (line_id, to_emails, cc_emails, updated_by, updated_at) "
            "VALUES (%s, %s, %s, %s, NOW()) "
            "ON CONFLICT (line_id) DO UPDATE SET "
            "  to_emails  = EXCLUDED.to_emails, "
            "  cc_emails  = EXCLUDED.cc_emails, "
            "  updated_by = EXCLUDED.updated_by, "
            "  updated_at = NOW()",
            (line_id, to_emails, cc_emails, author))
        conn.commit()
    return {"ok": True, "line_id": line_id, "to_emails": to_emails,
            "cc_emails": cc_emails, "updated_by": author}


# ============================================================
# 2026-06-09 — NG-mail video helpers.  Get a cycle clip (pre-archived
# {part_code}.mp4 first, else a LIVE cut from /cycle-video — the same clip
# the wallboard plays) and, when it's too big for one e-mail, COMPRESS it
# (full duration, lower resolution) so the WHOLE video still goes instead of
# being skipped.  Used only by send-ng-mail.  Collector untouched.
# ============================================================
def _ffmpeg_bin():
    import os as _o, shutil as _sh
    cand = (r"C:\Users\DX-ADMIN\AppData\Roaming\Python\Python312"
            r"\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v7.1.exe")
    if _o.path.isfile(cand):
        return cand
    return _sh.which("ffmpeg") or "ffmpeg"


def _mail_clip_bytes(line_id, r):
    """Raw mp4 bytes for an NG row: pre-archived {part_code}.mp4 first, else a
    LIVE cut from the cycle-video endpoint.  Returns bytes or None."""
    import os as _o
    pc = r.get("part_code")
    if pc:
        for base in (r"D:\MES_Videos\YNC-SS",
                     r"D:\EOL\EOL\New folder (2)\New folder (2)\backend\videos\YNC-SS"):
            cand = _o.path.join(base, f"{pc}.mp4")
            if _o.path.isfile(cand):
                try:
                    with open(cand, "rb") as fh:
                        return fh.read()
                except OSError:
                    pass
    cyc = r.get("cycle_seq")
    if cyc is not None:
        try:
            import urllib.request as _u
            url = (f"http://127.0.0.1:8080/api/lines/{line_id}"
                   f"/cycle-video?cycle_seq={int(cyc)}")
            with _u.urlopen(url, timeout=90) as resp:
                return resp.read()
        except Exception:
            pass
    return None


def _compress_to_fit(raw, target_bytes):
    """Re-encode mp4 bytes to <= target_bytes keeping FULL duration (lower
    resolution, no audio).  Returns compressed bytes, or None if it can't get
    under target at any tier."""
    import os as _o, tempfile as _tf, subprocess as _sp
    ff = _ffmpeg_bin()
    tin = None
    try:
        f = _tf.NamedTemporaryFile(suffix=".mp4", delete=False)
        f.write(raw); f.close(); tin = f.name
        for (h, crf) in ((480, 30), (360, 32), (240, 34)):
            tout = f"{tin}.{h}.mp4"
            try:
                _sp.run([ff, "-y", "-loglevel", "error", "-i", tin,
                         "-vf", f"scale=-2:{h}", "-c:v", "libx264",
                         "-preset", "veryfast", "-crf", str(crf), "-an",
                         "-movflags", "+faststart", tout],
                        timeout=180, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
                if _o.path.isfile(tout) and 0 < _o.path.getsize(tout) <= target_bytes:
                    with open(tout, "rb") as fh:
                        return fh.read()
            except Exception:
                pass
            finally:
                try: _o.unlink(tout)
                except Exception: pass
    except Exception:
        pass
    finally:
        if tin:
            try: _o.unlink(tin)
            except Exception: pass
    return None


# ============================================================
# 2026-05-21 — Operator spec: manual "Send to Quality" button that
# gathers all NG parts in the slot (or whole shift), builds an HTML
# report with machine alarms + line leader remarks, attaches the
# top 3 worst-CT NG cycle videos, and emails it to the Quality team.
# Recipient list comes from .env (QUALITY_NG_TO, comma-separated).
# Top-3 cap keeps the message under 25 MB (most SMTP relay limits);
# remaining NGs get clickable links to the CMS by-part endpoint.

@router.post("/{line_id}/send-ng-mail")
def send_ng_mail_to_quality(
    line_id:    int,
    body:       dict,
    user=Depends(get_current_user),
):
    """Body: { date: 'YYYY-MM-DD', slot_label?: '08:30-09:30',
               shift_name?: 'A', attach_videos?: true }
    If slot_label is given, mails only that slot's NGs.  Otherwise
    mails the whole shift's NGs."""
    import os as _os
    import smtplib as _smtplib
    from email.mime.multipart import MIMEMultipart as _MM
    from email.mime.text      import MIMEText      as _MT
    from email.mime.base      import MIMEBase      as _MB
    from email                import encoders      as _enc

    date_s     = (body.get("date")       or "").strip()
    slot_lbl   = (body.get("slot_label") or "").strip()
    shift_nm   = (body.get("shift_name") or "").strip()
    attach_vid = body.get("attach_videos", True)
    if not date_s:
        raise HTTPException(400, "date is required (YYYY-MM-DD)")

    smtp_user = _os.getenv("SMTP_USER", "")
    smtp_pass = _os.getenv("SMTP_PASS", "")
    smtp_host = _os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(_os.getenv("SMTP_PORT", "587") or 587)
    if not (smtp_user and smtp_pass):
        raise HTTPException(500,
            "SMTP_USER / SMTP_PASS not configured in .env — "
            "cannot send Quality mail")

    # 2026-06-09 — recipients from the DB config (set live via the Quality
    # panel, NO restart) FIRST; .env QUALITY_NG_TO/CC only as fallback.
    _db_to, _db_cc = _get_quality_mail_config(line_id)
    to_csv  = ((_db_to or "").strip() or _os.getenv("QUALITY_NG_TO", "").strip())
    cc_csv  = ((_db_cc or "").strip() or _os.getenv("QUALITY_NG_CC", "").strip())
    to_list = [x.strip() for x in to_csv.split(",") if x.strip()]
    cc_list = [x.strip() for x in cc_csv.split(",") if x.strip()]
    if not to_list:
        raise HTTPException(500,
            "No NG-mail recipient configured — set it in the Quality panel "
            "(or QUALITY_NG_TO in .env)")

    # Gather rows
    with get_conn() as conn:
        _ensure_ng_remarks_table(conn)
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT line_name, db_table_name, ideal_cycle_time "
            "FROM mes_lines WHERE id = %s", (line_id,))
        lr = cur.fetchone()
        if not lr or not lr.get("db_table_name"):
            raise HTTPException(404, f"Line {line_id} not found")
        line_name = lr.get("line_name") or "Unknown line"
        tbl       = lr["db_table_name"]
        ideal     = float(lr["ideal_cycle_time"]) if lr.get("ideal_cycle_time") else None

        # Build WHERE clause — optional slot/shift filter
        where = ["ct.record_date = %s", "ct.is_ng = TRUE"]
        params: list = [date_s]
        if slot_lbl:
            try:
                start_s, end_s = slot_lbl.split("-", 1)
                sh, sm = int(start_s[:2]), int(start_s[3:5])
                eh, em = int(end_s[:2]),   int(end_s[3:5])
                where.append(
                    "EXTRACT(HOUR FROM ct.ts) * 60 + EXTRACT(MINUTE FROM ct.ts) "
                    "BETWEEN %s AND %s"
                )
                params.extend([sh*60+sm, eh*60+em-1])
            except Exception:
                raise HTTPException(400, f"Bad slot_label: {slot_lbl!r}")
        if shift_nm:
            where.append("ct.shift_name = %s")
            params.append(shift_nm)
        sql = (
            f"SELECT ct.cycle_seq, ct.part_code, ct.ct_value, ct.ts, "
            f"       ct.shift_name, "
            f"       nr.leader_remark, nr.entered_by "
            f"FROM {tbl}_ct_log ct "
            f"LEFT JOIN mes_ng_remarks nr "
            f"       ON nr.line_id = %s AND nr.part_code = ct.part_code "
            f"WHERE {' AND '.join(where)} "
            f"ORDER BY ct.ts ASC"
        )
        cur.execute(sql, [line_id] + params)
        rows = cur.fetchall() or []

    if not rows:
        raise HTTPException(404,
            "No NG parts found for the given date/slot/shift")

    # ── Build HTML body ───────────────────────────────────────────
    title_scope = (
        f"slot {slot_lbl}" if slot_lbl
        else f"shift {shift_nm}" if shift_nm
        else "full day"
    )
    subject = f"[MES Quality Alert] {line_name} · {date_s} · {title_scope} · {len(rows)} NG part(s)"

    def _fmt_ng(r):
        ct  = float(r["ct_value"]) if r.get("ct_value") is not None else None
        if ct is not None and ideal:
            diff = round(ct - ideal, 2)
            pct  = round((ct - ideal) / ideal * 100, 1)
            alarm = (f"CT {ct:.1f}s vs ideal {ideal:.0f}s "
                     f"({'+' if diff > 0 else ''}{diff}s, {pct}%)")
        else:
            alarm = "—"
        return {
            "cycle_seq":     r.get("cycle_seq"),
            "part_code":     r.get("part_code") or "",
            "ts":            r["ts"].strftime("%H:%M:%S") if r.get("ts") else "—",
            "alarm":         alarm,
            "leader_remark": r.get("leader_remark") or "(no remark entered)",
            "entered_by":    r.get("entered_by") or "—",
            "ct":            ct,
        }
    nice = [_fmt_ng(r) for r in rows]

    rows_html = "\n".join([
        f"<tr style='border-bottom:1px solid #ddd;{'' if i % 2 == 0 else 'background:#fafafa;'}'>"
        f"<td style='padding:6px 10px;font-family:monospace;font-size:12px;color:#1d4ed8;'>{r['part_code']}</td>"
        f"<td style='padding:6px 10px;font-size:12px;color:#555;'>{r['ts']}</td>"
        f"<td style='padding:6px 10px;font-size:12px;color:#dc2626;'>{r['alarm']}</td>"
        f"<td style='padding:6px 10px;font-size:12px;'>{r['leader_remark']}<br>"
        f"<span style='color:#888;font-size:10px;'>by {r['entered_by']}</span></td>"
        f"</tr>"
        for i, r in enumerate(nice)
    ])
    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
  body {{ font-family: Arial, sans-serif; color:#111; }}
  h2   {{ color:#dc2626; margin:0 0 6px 0; }}
  .meta{{ font-size:13px; color:#555; margin-bottom:14px; }}
  table{{ border-collapse:collapse; width:100%; }}
  th   {{ background:#dc2626; color:#fff; padding:8px 10px; text-align:left;
          font-size:11px; letter-spacing:.04em; text-transform:uppercase; }}
</style></head>
<body>
  <h2>⚠ NG Quality Report — {line_name}</h2>
  <div class="meta">
    Date: <b>{date_s}</b> · Scope: <b>{title_scope}</b>
    · Total NG parts: <b style="color:#dc2626;">{len(rows)}</b>
    · Generated by: {(getattr(user, 'username', None) or getattr(user, 'name', None) or '—')}
  </div>
  <table>
    <thead>
      <tr><th>Part Code</th><th>Time</th><th>Machine Alarm</th><th>Line Leader Remark</th></tr>
    </thead>
    <tbody>
      {rows_html}
    </tbody>
  </table>
  <p style="margin-top:18px;font-size:11px;color:#888;">
    Top 3 NG videos attached (worst CT first).  Full video library on the MES wallboard
    — open any Final Inspection cycle to see machine reason + leader remarks.
  </p>
</body></html>"""

    # ── Build the message + attach top-3 videos ──────────────────
    msg = _MM("mixed")
    msg["Subject"] = subject
    msg["From"]    = smtp_user
    msg["To"]      = ", ".join(to_list)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    alt = _MM("alternative")
    alt.attach(_MT(html, "html"))
    msg.attach(alt)

    attached_paths: list = []
    skipped_paths:  list = []
    if attach_vid:
        # Worst-CT first.
        nice_sorted = sorted(
            nice,
            key=lambda r: (r["ct"] if r["ct"] is not None else 0),
            reverse=True,
        )
        # 2026-06-09 — FULL video in the mail.  Per NG part: get the clip
        # (pre-archived file → else a LIVE /cycle-video cut), and if it's too
        # big for one e-mail, COMPRESS it (full duration kept) so the WHOLE
        # video still goes instead of being silently skipped.
        MAX_TOTAL    = 22 * 1024 * 1024     # safe under Office365's ~25 MB cap
        PER_CLIP_RAW = 8  * 1024 * 1024     # attach as-is when already this small
        total_bytes  = 0
        for r in nice_sorted[:3]:
            pc = r.get("part_code")
            if not pc:
                continue
            data = _mail_clip_bytes(line_id, r)     # archived file → live cut
            if not data:
                skipped_paths.append(pc)            # genuinely no footage
                continue
            budget = MAX_TOTAL - total_bytes
            if len(data) > min(PER_CLIP_RAW, budget):
                target = max(1, min(PER_CLIP_RAW, budget))
                comp = _compress_to_fit(data, target)   # full duration, smaller
                if not comp:
                    skipped_paths.append(pc)
                    continue
                data = comp
            if total_bytes + len(data) > MAX_TOTAL:
                skipped_paths.append(pc)
                continue
            part = _MB("video", "mp4")
            part.set_payload(data)
            _enc.encode_base64(part)
            part.add_header("Content-Disposition",
                            f'attachment; filename="NG_{pc}.mp4"')
            msg.attach(part)
            attached_paths.append(pc)
            total_bytes += len(data)

    # ── Send ───────────────────────────────────────────────────────
    try:
        with _smtplib.SMTP(smtp_host, smtp_port, timeout=20) as s:
            s.ehlo(); s.starttls(); s.login(smtp_user, smtp_pass)
            s.sendmail(smtp_user, to_list + cc_list, msg.as_string())
    except Exception as exc:
        raise HTTPException(502, f"SMTP send failed: {exc}")

    return {
        "ok":              True,
        "to":              to_list,
        "cc":              cc_list,
        "ng_count":        len(rows),
        "videos_attached": attached_paths,
        "videos_skipped":  skipped_paths,
        "subject":         subject,
    }


# ============================================================
# LOSS REMARKS  (per-slot per-loss-type production team note)
# ============================================================
# 2026-05-22 — Operator spec: Hourly Loss Breakup modal me kisi bhi
# slot ke kisi bhi loss bucket (Breakdown / Quality / Material / Setup /
# Change Over / Speed Loss / Others) ke non-zero cell pe click karne pe
# Production team apna remark fill kar sake.  E.g. "08:30-09:30 me
# Breakdown 6:46 — Conveyor jam at station 3, cleared by maint at 09:08".
# UPSERT-style: one row per (line, date, shift, slot, loss_type);
# previous remark + author preserved in audit_trail JSONB.

def _ensure_loss_remarks_table(conn):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_loss_remarks (
            id              SERIAL PRIMARY KEY,
            line_id         INTEGER NOT NULL,
            record_date     DATE    NOT NULL,
            shift_name      TEXT,
            slot_label      TEXT    NOT NULL,
            loss_type       TEXT    NOT NULL,
            remark          TEXT,
            entered_by      TEXT,
            audit_trail     JSONB   NOT NULL DEFAULT '[]'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (line_id, record_date, shift_name, slot_label, loss_type)
        );
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_loss_remarks_line_date
            ON mes_loss_remarks (line_id, record_date, shift_name);
    """)
    conn.commit()


@router.get("/{line_id}/loss-remarks")
def get_loss_remark(
    line_id:    int,
    date:       str = Query(..., description="record_date YYYY-MM-DD"),
    shift_name: str = Query("",  description="shift name (e.g. 'A' or 'B')"),
    slot_label: str = Query(..., description="slot label e.g. '08:30-09:30'"),
    loss_type:  str = Query(..., description="loss bucket key e.g. 'breakdown'"),
    user=Depends(get_current_user_optional),
):
    """Return the existing remark for one (slot, loss_type) cell.
    Returns empty remark if none has been entered yet."""
    with get_conn() as conn:
        _ensure_loss_remarks_table(conn)
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT id, remark, entered_by, audit_trail, "
            "       created_at, updated_at "
            "FROM mes_loss_remarks "
            "WHERE line_id = %s AND record_date = %s "
            "  AND COALESCE(shift_name,'') = %s "
            "  AND slot_label = %s AND loss_type = %s",
            (line_id, date, shift_name or "", slot_label, loss_type),
        )
        row = cur.fetchone()
    if not row:
        return {
            "line_id":     line_id,
            "date":        date,
            "shift_name":  shift_name,
            "slot_label":  slot_label,
            "loss_type":   loss_type,
            "remark":      "",
            "entered_by":  None,
            "audit_trail": [],
            "created_at":  None,
            "updated_at":  None,
        }
    return {
        "line_id":     line_id,
        "date":        date,
        "shift_name":  shift_name,
        "slot_label":  slot_label,
        "loss_type":   loss_type,
        "remark":      row["remark"] or "",
        "entered_by":  row["entered_by"],
        "audit_trail": row["audit_trail"] or [],
        "created_at":  row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at":  row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


@router.post("/{line_id}/loss-remarks")
def save_loss_remark(
    line_id: int,
    body:    dict,
    user=Depends(get_current_user),
):
    """UPSERT a loss remark.  Previous remark + author archived to
    audit_trail before overwrite.  Body must include date, shift_name,
    slot_label, loss_type, remark."""
    date_s     = str(body.get("date")       or "").strip()
    shift_nm   = str(body.get("shift_name") or "").strip()
    slot_lbl   = str(body.get("slot_label") or "").strip()
    loss_type  = str(body.get("loss_type")  or "").strip()
    text       = str(body.get("remark")     or "").strip()
    if not (date_s and slot_lbl and loss_type):
        raise HTTPException(400, "date, slot_label, loss_type are required")
    if not text:
        raise HTTPException(400, "remark text is required")
    if len(text) > 2000:
        raise HTTPException(400, "remark too long (max 2000 chars)")
    author = (
        getattr(user, "username", None)
        or getattr(user, "name",     None)
        or getattr(user, "email",    None)
        or "production"
    )
    with get_conn() as conn:
        _ensure_loss_remarks_table(conn)
        cur = dict_cursor(conn)
        cur.execute(
            "SELECT remark, entered_by, audit_trail FROM mes_loss_remarks "
            "WHERE line_id = %s AND record_date = %s "
            "  AND COALESCE(shift_name,'') = %s "
            "  AND slot_label = %s AND loss_type = %s",
            (line_id, date_s, shift_nm, slot_lbl, loss_type),
        )
        existing = cur.fetchone()
        trail = list(existing["audit_trail"]) if (existing and existing.get("audit_trail")) else []
        if existing and existing.get("remark"):
            trail.append({
                "remark":      existing["remark"],
                "entered_by":  existing.get("entered_by"),
                "replaced_at": datetime.utcnow().isoformat() + "Z",
            })
        cur.execute(
            "INSERT INTO mes_loss_remarks "
            "  (line_id, record_date, shift_name, slot_label, loss_type, "
            "   remark, entered_by, audit_trail, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW()) "
            "ON CONFLICT (line_id, record_date, shift_name, slot_label, loss_type) "
            "DO UPDATE SET "
            "  remark      = EXCLUDED.remark, "
            "  entered_by  = EXCLUDED.entered_by, "
            "  audit_trail = EXCLUDED.audit_trail, "
            "  updated_at  = NOW() "
            "RETURNING id, created_at, updated_at",
            (line_id, date_s, shift_nm, slot_lbl, loss_type,
             text, author, Json(trail)),
        )
        row = cur.fetchone()
        conn.commit()
    return {
        "line_id":     line_id,
        "date":        date_s,
        "shift_name":  shift_nm,
        "slot_label":  slot_lbl,
        "loss_type":   loss_type,
        "remark":      text,
        "entered_by":  author,
        "audit_trail": trail,
        "created_at":  row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at":  row["updated_at"].isoformat() if row.get("updated_at") else None,
    }
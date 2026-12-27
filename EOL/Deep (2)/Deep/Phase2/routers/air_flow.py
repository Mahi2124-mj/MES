"""
routers/air_flow.py — PLC-register air-flow sensors (2026-11-21).

A second kind of air-flow sensor, separate from the analog-card ones in
weld.py: the flow meter is wired straight into a sub-machine's PLC, which
exposes a flow-rate register (e.g. D7020) and a CUMULATIVE consumption counter
(e.g. D7015, ×50 = litres).  The line's collector reads both on its own PLC
session once per cycle (collector_engine._air_capture) and logs a row to
mes_air_flow_log; config lives in mes_air_flow_sensors.

Because D7015 is cumulative, per-cycle consumption and the shift total are the
DELTAS of consume_l, computed here (robust to a shift-start reset: negative
deltas are clamped to 0).

Endpoints (prefix /api/airflow):
  GET  /sensors                              list configured sensors
  GET  /now?sensor_id=                       live flow + counter, ~1 s (mes_air_flow_live)
  GET  /live?sensor_id=                      latest flow + cumulative + shift total
  GET  /history?sensor_id=&date=&shift=      per-cycle rows + per-shift totals
  GET  /idle?sensor_id=&days=                idle air / leak: flow while the machine is stopped
  POST /idle/limit              (admin)      set the stopped-flow limit (L/min) for a sensor
  POST /sensors                 (admin)      add / edit a sensor
  DELETE /sensors/{id}          (admin)      remove a sensor
"""
import bisect
import statistics
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, HTTPException

from database import get_conn, dict_cursor
from auth import get_current_user_optional, require_admin

router = APIRouter(prefix="/api/airflow", tags=["air-flow"])

_ENSURED = False


def _ensure(conn) -> None:
    """Create the tables if a fresh deploy hasn't yet — idempotent, cheap."""
    global _ENSURED
    if _ENSURED:
        return
    cur = conn.cursor()
    # 2026-11-21 — catalog check first: ALTER TABLE … ADD COLUMN IF NOT EXISTS takes
    # an ACCESS EXCLUSIVE lock even when the column exists, so every API worker's
    # first request queued behind pg_dump / the collector's inserts (seen: lock
    # timeout → 500 during the :00 backup).  Everything in place → no DDL at all.
    cur.execute("""
        SELECT to_regclass('public.mes_air_flow_sensors') IS NOT NULL
           AND to_regclass('public.mes_air_flow_log') IS NOT NULL
           AND to_regclass('public.ix_air_log_sub_date_shift') IS NOT NULL
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_sensors'
                          AND column_name='cal_factor')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_log'
                          AND column_name='cycle_flow_int')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_sensors'
                          AND column_name='flow_max_valid')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_log'
                          AND column_name='sensor_id')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_log'
                          AND column_name='cycle_flow_peak')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_sensors'
                          AND column_name='chart_ymax')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_sensors'
                          AND column_name='gas_co2_pct')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_sensors'
                          AND column_name='kind')
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_schema='public' AND table_name='mes_air_flow_sensors'
                          AND column_name='band_lo')
           AND to_regclass('public.mes_air_flow_live_log') IS NOT NULL
           AND to_regclass('public.mes_air_flow_min') IS NOT NULL
           AND to_regclass('public.mes_air_idle_cfg') IS NOT NULL
           AND EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'air_live_log_fn'
                          AND prosrc LIKE '%mes_air_flow_min%')""")
    if cur.fetchone()[0]:
        conn.rollback()
        _ENSURED = True
        return
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_air_flow_sensors (
            id SERIAL PRIMARY KEY, line_id INTEGER NOT NULL,
            sub_plc_id INTEGER NOT NULL, machine_no TEXT, station TEXT NOT NULL,
            flow_reg TEXT NOT NULL DEFAULT 'D7020',
            consume_reg TEXT NOT NULL DEFAULT 'D7015',
            consume_scale REAL NOT NULL DEFAULT 50, flow_scale REAL NOT NULL DEFAULT 1,
            unit TEXT NOT NULL DEFAULT 'L/min', enabled BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE (sub_plc_id))""")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_air_flow_log (
            id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            line_id INTEGER, sub_plc_id INTEGER NOT NULL, machine_no TEXT,
            record_date DATE, shift_name TEXT, cycle_seq INTEGER,
            flow_raw INTEGER, flow_rate REAL, consume_raw INTEGER,
            consume_hi INTEGER, consume_l REAL)""")
    cur.execute("""CREATE INDEX IF NOT EXISTS ix_air_log_sub_date_shift
                   ON mes_air_flow_log (sub_plc_id, record_date, shift_name, id)""")
    # cal_factor: per-cycle litres = flow integral × cal_factor (tune vs the
    # D7015 counter without touching the collector).  cycle_flow_int: ∫flow for
    # the cycle (litres at flow_scale 1), written by collector_engine._air_capture.
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS cal_factor REAL NOT NULL DEFAULT 1")
    cur.execute("ALTER TABLE mes_air_flow_log ADD COLUMN IF NOT EXISTS cycle_flow_int REAL")
    # 25-Nov: valid-flow ceiling — any live read above this (L/min) is treated as
    # "line idle / sensor fault", not a real flow (D7020 parks at ~8180 when idle).
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS flow_max_valid REAL NOT NULL DEFAULT 600")
    # 2026-11-26: allow MULTIPLE sensors per sub (air D7020 + gas D7090 …).  Each
    # sensor's rows are discriminated by sensor_id; the live row is keyed by it too.
    cur.execute("ALTER TABLE mes_air_flow_sensors DROP CONSTRAINT IF EXISTS mes_air_flow_sensors_sub_plc_id_key")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_air_sensor_sub_flowreg ON mes_air_flow_sensors (sub_plc_id, flow_reg)")
    cur.execute("ALTER TABLE mes_air_flow_log ADD COLUMN IF NOT EXISTS sensor_id INTEGER")
    cur.execute("""UPDATE mes_air_flow_log l SET sensor_id =
                     (SELECT MIN(id) FROM mes_air_flow_sensors s WHERE s.sub_plc_id = l.sub_plc_id)
                   WHERE l.sensor_id IS NULL""")
    cur.execute("""CREATE INDEX IF NOT EXISTS ix_air_log_sensor_date_shift
                   ON mes_air_flow_log (sensor_id, record_date, shift_name, id)""")
    # live row (collector upserts ~1 s) — keyed by sensor_id.  Create for fresh DBs;
    # existing single-sub-keyed tables are re-keyed by the 26-Nov one-off migration.
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_air_flow_live (
                     sensor_id INTEGER PRIMARY KEY, sub_plc_id INTEGER NOT NULL,
                     line_id INTEGER, machine_no TEXT, ts TIMESTAMPTZ NOT NULL,
                     flow_raw INTEGER, flow_rate REAL, consume_raw INTEGER,
                     consume_hi INTEGER, consume_l REAL, cycle_int REAL)""")
    # 2026-11-26: cycle_flow_peak = the cycle's PEAK flow rate (for a readable trend
    # when the close-moment flow is ~0, e.g. gas that only flows mid-weld).
    # chart_ymax = fixed Y-axis max (L/min) for this sensor's trend; NULL = auto.
    cur.execute("ALTER TABLE mes_air_flow_log ADD COLUMN IF NOT EXISTS cycle_flow_peak REAL")
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS chart_ymax REAL")
    # 2026-11-27: gas composition (volume %) for the liquid-equivalent card.  A
    # CO2/Ar shielding-gas blend consumed as GAS is converted to litres of LIQUID
    # in the UI via per-gas expansion ratios.  NULL on both = plain air sensor →
    # no liquid card.  Display-only: the collector still records gas flow as before.
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS gas_co2_pct REAL")
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS gas_ar_pct REAL")
    # 2026-11-28: signal KIND — a sensor on this table need not be a flow meter.
    # 'flow' (air) / 'gas' render the consumption card; 'vibration' / 'temperature'
    # (and any future scalar signal) render a plain live-value + trend card instead.
    # The collector is kind-agnostic — it still just reads flow_reg × flow_scale — so
    # NO collector change: a vibration/temperature sensor is one more register it reads.
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS kind TEXT")
    cur.execute("UPDATE mes_air_flow_sensors "
                "   SET kind = CASE WHEN gas_co2_pct IS NOT NULL THEN 'gas' ELSE 'flow' END "
                " WHERE kind IS NULL")
    # 2026-12-02: per-sensor HEALTHY band (band_lo..band_hi) for the register card's
    # trend — a green OK zone with a red line where a reading falls outside it (e.g.
    # gas only flows mid-weld: the weld flow should sit in 15-22, so a cycle whose
    # PEAK leaves that band is a bad weld).  NULL on either = no band.  The between-
    # weld 0 is NOT flagged: the shift trend plots the per-cycle PEAK (the weld), and
    # the live number only reddens a real gas-on reading, never the gas-off 0.
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS band_lo REAL")
    cur.execute("ALTER TABLE mes_air_flow_sensors ADD COLUMN IF NOT EXISTS band_hi REAL")
    # 2026-11-27: 1-second flow history (rolling ~65 min) so the seconds-zoom chart
    # shows the PAST, not just data gathered since the card was opened.  A lightweight
    # trigger mirrors each mes_air_flow_live upsert (the collector's ~1 s write) into
    # this table — NO collector code change.  The trigger is best-effort (swallows its
    # own errors, self-prunes), so it can never break the collector's live write.
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_air_flow_live_log (
                     sensor_id INTEGER NOT NULL, ts TIMESTAMPTZ NOT NULL, flow_rate REAL)""")
    cur.execute("""CREATE INDEX IF NOT EXISTS ix_air_live_log_sensor_ts
                     ON mes_air_flow_live_log (sensor_id, ts)""")
    # 2026-12-02: per-minute statistics (40 days) for Idle air / leak, filled by the same
    # trigger in its own guarded sub-block, and the per-sensor stopped-flow limit.
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_air_flow_min (
                     sensor_id INTEGER NOT NULL, minute TIMESTAMPTZ NOT NULL,
                     n INTEGER NOT NULL DEFAULT 0, nv INTEGER NOT NULL DEFAULT 0,
                     sum_v DOUBLE PRECISION NOT NULL DEFAULT 0, min_v REAL, max_v REAL,
                     PRIMARY KEY (sensor_id, minute))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_air_idle_cfg (
                     sensor_id INTEGER PRIMARY KEY, limit_lpm REAL NOT NULL DEFAULT 5,
                     updated_by TEXT, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    cur.execute("""CREATE OR REPLACE FUNCTION air_live_log_fn() RETURNS trigger AS $$
                   BEGIN
                     INSERT INTO mes_air_flow_live_log (sensor_id, ts, flow_rate)
                       VALUES (NEW.sensor_id, NEW.ts, NEW.flow_rate);
                     IF random() < 0.01 THEN
                       DELETE FROM mes_air_flow_live_log WHERE ts < NOW() - INTERVAL '65 minutes';
                     END IF;
                     BEGIN
                       INSERT INTO mes_air_flow_min AS m (sensor_id, minute, n, nv, sum_v, min_v, max_v)
                         VALUES (NEW.sensor_id, date_trunc('minute', NEW.ts), 1,
                                 CASE WHEN NEW.flow_rate BETWEEN 0 AND 1000 THEN 1 ELSE 0 END,
                                 CASE WHEN NEW.flow_rate BETWEEN 0 AND 1000 THEN NEW.flow_rate ELSE 0 END,
                                 CASE WHEN NEW.flow_rate BETWEEN 0 AND 1000 THEN NEW.flow_rate END,
                                 CASE WHEN NEW.flow_rate BETWEEN 0 AND 1000 THEN NEW.flow_rate END)
                       ON CONFLICT (sensor_id, minute) DO UPDATE SET
                         n = m.n + 1, nv = m.nv + EXCLUDED.nv, sum_v = m.sum_v + EXCLUDED.sum_v,
                         min_v = LEAST(m.min_v, EXCLUDED.min_v), max_v = GREATEST(m.max_v, EXCLUDED.max_v);
                       IF random() < 0.0002 THEN
                         DELETE FROM mes_air_flow_min WHERE minute < NOW() - INTERVAL '40 days';
                       END IF;
                     EXCEPTION WHEN OTHERS THEN
                       NULL;
                     END;
                     RETURN NEW;
                   EXCEPTION WHEN OTHERS THEN
                     RETURN NEW;
                   END; $$ LANGUAGE plpgsql""")
    cur.execute("DROP TRIGGER IF EXISTS air_live_log_trg ON mes_air_flow_live")
    cur.execute("""CREATE TRIGGER air_live_log_trg AFTER INSERT OR UPDATE ON mes_air_flow_live
                     FOR EACH ROW EXECUTE FUNCTION air_live_log_fn()""")
    conn.commit()
    _ENSURED = True


@router.get("/lines")
def list_lines(user=Depends(get_current_user_optional)):
    """Active lines for the 'Add sensor' picker (step 1 — choose a line)."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT l.id, l.line_code, l.line_name,
                   (SELECT COUNT(*) FROM mes_plc_configs p WHERE p.line_id = l.id) AS plc_count
              FROM mes_lines l
             WHERE COALESCE(l.is_active, TRUE) = TRUE
             ORDER BY l.line_code""")
        rows = [dict(r) for r in cur.fetchall()]
        conn.rollback()
    return {"rows": rows}


@router.get("/plcs")
def list_plcs(line_id: int = Query(...), user=Depends(get_current_user_optional)):
    """PLCs on a line for the 'Add sensor' picker (step 2 — choose the PLC the
    sensor is wired into).  Sub-machines (parent_plc_id set) are the ones the
    collector polls per cycle, so they're listed first and marked is_sub; the
    flow register is read on that PLC's own session.  sensor_count shows how many
    sensors are already configured on each."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT p.id, p.machine_name, p.machine_no, p.plc_ip, p.plc_port,
                   (p.parent_plc_id IS NOT NULL) AS is_sub,
                   (SELECT COUNT(*) FROM mes_air_flow_sensors s WHERE s.sub_plc_id = p.id) AS sensor_count
              FROM mes_plc_configs p
             WHERE p.line_id = %s
             ORDER BY (p.parent_plc_id IS NULL), p.id""", (line_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.rollback()
    return {"rows": rows}


@router.get("/sensors")
def list_sensors(user=Depends(get_current_user_optional)):
    with get_conn() as conn:
        _ensure(conn)
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT s.id, s.line_id, s.sub_plc_id, s.machine_no, s.station,
                   s.flow_reg, s.consume_reg, s.consume_scale, s.flow_scale,
                   COALESCE(s.flow_max_valid, 600) AS flow_max_valid, s.chart_ymax,
                   s.gas_co2_pct, s.gas_ar_pct, COALESCE(s.kind, 'flow') AS kind,
                   s.band_lo, s.band_hi,
                   s.unit, s.enabled, l.line_code, l.line_name
              FROM mes_air_flow_sensors s
              LEFT JOIN mes_lines l ON l.id = s.line_id
             ORDER BY s.station""")
        rows = [dict(r) for r in cur.fetchall()]
        conn.rollback()
    return {"rows": rows}


def _idle_read(flow, fmax, kind):
    """A scalar signal parks at a garbage value when the station STOPS: a flow / gas /
    vibration register floats HIGH (air D7020 ~8180, vibration D520 ~4090) — caught by
    flow_max_valid; a temperature register floats to 0 (or ~8191), and a real plant
    temperature is never anywhere near 0 °C, so a near-zero temperature is idle too.
    Flow / gas / vibration CAN be a true 0 (no flow, machine still), so NO low floor
    for them — only temperature gets the floor (30-Nov)."""
    if flow is None:
        return True
    f = float(flow)
    if f > float(fmax or 600):
        return True
    if kind == "temperature" and f < 5:
        return True
    return False


def _live_row(cur, sensor_id):
    """Newest ~1 s reading the collector writes (mes_air_flow_live), or None.
    Keyed by sensor_id (26-Nov) so two sensors on one sub don't share a row."""
    try:
        cur.execute("""SELECT flow_rate, consume_l, cycle_int, ts,
                              EXTRACT(EPOCH FROM (NOW() - ts)) AS age_s
                         FROM mes_air_flow_live WHERE sensor_id = %s""", (sensor_id,))
        return cur.fetchone()
    except Exception:
        cur.connection.rollback()
        return None


@router.get("/now")
def now(sensor_id: int = Query(...), user=Depends(get_current_user_optional)):
    """2026-11-21 — live flow + counter, refreshed ~1 s by the collector
    (one primary-key read; the screen polls it every second)."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT sub_plc_id, COALESCE(cal_factor, 1) AS cal, "
                    "COALESCE(flow_max_valid, 600) AS fmax, kind FROM mes_air_flow_sensors WHERE id=%s",
                    (sensor_id,))
        s = cur.fetchone()
        if not s:
            conn.rollback()
            raise HTTPException(404, "Sensor not found")
        r = _live_row(cur, sensor_id)
        conn.rollback()
    if not r or r["ts"] is None:
        return {"live": False}
    _flow = r["flow_rate"]
    _fmax = float(s["fmax"] or 600)
    # An out-of-band live read means the station is idle / the sensor has faulted
    # (D7020 parks ~8180 L/min, vibration ~4090, temperature 0/~8191) — not a real
    # reading.  Show idle instead of the bogus number; "cycle so far" is frozen.
    _idle = _idle_read(_flow, _fmax, s.get("kind"))
    return {"live": True, "idle": _idle,
            "flow": None if _idle else _flow, "flow_raw": _flow, "flow_max": _fmax,
            "cumulative_l": r["consume_l"],
            "cycle_so_far_l": round(float(r["cycle_int"] or 0) * float(s["cal"]), 1),
            "ts": r["ts"].isoformat(), "age_s": round(float(r["age_s"] or 0), 1)}


@router.get("/live")
def live(sensor_id: int = Query(...), user=Depends(get_current_user_optional)):
    with get_conn() as conn:
        _ensure(conn)
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_air_flow_sensors WHERE id=%s", (sensor_id,))
        s = cur.fetchone()
        if not s:
            conn.rollback()
            raise HTTPException(404, "Sensor not found")
        sub = s["sub_plc_id"]
        cal = float(s.get("cal_factor") or 1)
        # latest reading
        cur.execute("""
            SELECT ts, record_date, shift_name, cycle_seq, flow_rate, consume_l,
                   COALESCE(cycle_flow_int, 0) AS cycle_flow_int,
                   EXTRACT(EPOCH FROM (NOW() - ts))::int AS age_s
              FROM mes_air_flow_log WHERE sensor_id=%s ORDER BY id DESC LIMIT 1""", (sensor_id,))
        latest = cur.fetchone()
        shift_total = 0.0        # flow-integrated shift total (litres)
        counter_shift = 0.0      # D7015-counter shift total (ground truth)
        series = []
        shift_min = shift_max = shift_avg = None   # honest per-shift tiles
        if latest:
            rd, sh = latest["record_date"], latest["shift_name"]
            # flow-based shift total = Σ of each cycle's integrated flow;
            # counter shift total = Σ of positive D7015 deltas (coarse, truth).
            cur.execute("""
                WITH s AS (
                    SELECT COALESCE(cycle_flow_int, 0) AS fi,
                           consume_l - LAG(consume_l) OVER (ORDER BY id) AS d
                      FROM mes_air_flow_log
                     WHERE sensor_id=%s AND record_date=%s AND shift_name=%s)
                SELECT COALESCE(SUM(fi), 0) AS flow_tot,
                       COALESCE(SUM(CASE WHEN d > 0 THEN d ELSE 0 END), 0) AS cnt_tot
                  FROM s""", (sensor_id, rd, sh))
            r = cur.fetchone()
            shift_total   = float(r["flow_tot"] or 0) * cal
            counter_shift = float(r["cnt_tot"] or 0)
            # recent flow series for a mini chart (last ~120 cycles)
            cur.execute("""
                SELECT ts, flow_rate, cycle_flow_peak FROM mes_air_flow_log
                 WHERE sensor_id=%s ORDER BY id DESC LIMIT 120""", (sensor_id,))
            # When a fixed Y-axis is set (chart_ymax), plot each cycle's PEAK flow —
            # the close-moment snapshot is ~0 for a bursty medium (e.g. gas mid-weld).
            _use_peak = s.get("chart_ymax") is not None
            _raw = [(x["ts"],
                     float(x["cycle_flow_peak"]) if (_use_peak and x["cycle_flow_peak"] is not None)
                     else (float(x["flow_rate"]) if x["flow_rate"] is not None else None))
                    for x in reversed(cur.fetchall())]
            # 2026-12-01 — the trend line uses the SAME p90*1.8 glitch fence as the
            # Max tile, so a one-sample startup spike (e.g. 32 mm/s on a machine that
            # runs at 13-15) is dropped from the chart too and the Max tile and the
            # graph agree.  The nulled point is bridged by the line (connectNulls).
            _pv = sorted(v for _, v in _raw if v is not None)
            _cap_s = max(_pv[min(len(_pv) - 1, int(0.90 * len(_pv)))] * 1.8, 20) if _pv else None
            series = [{"ts": ts.isoformat() if ts else None,
                       "v": (v if (v is None or _cap_s is None or v <= _cap_s) else None)}
                      for ts, v in _raw]
            # 2026-11-30 — honest Min/Max/Avg for the tiles: the CURRENT shift only
            # (not "last 120 cycles", which can reach into yesterday).  Min & Avg come
            # from the ACTUAL close-moment reading (flow_rate) so a machine running at
            # 3-4 shows Min ~3 (NOT the lowest per-cycle PEAK, which read 12); Max keeps
            # the per-cycle PEAK (when a fixed Y-axis is set) so the worst burst is still
            # shown.  Lone spikes are dropped via a 90th-percentile fence (cap =
            # p90 * 1.8) so neither an impossible 4090 mm/s one-sample glitch nor a
            # single first-cycle startup transient (e.g. 32 mm/s on a machine that
            # runs at 13-15) can inflate Max/Avg.  A SUSTAINED high reading lifts p90
            # with it, so a genuine abnormal-vibration event is still shown.
            cur.execute("""
                WITH base AS (
                    SELECT flow_rate AS fr,
                           CASE WHEN %s THEN COALESCE(cycle_flow_peak, flow_rate)
                                ELSE flow_rate END AS mx
                      FROM mes_air_flow_log
                     WHERE sensor_id=%s AND record_date=%s AND shift_name=%s),
                     m AS (SELECT percentile_cont(0.90) WITHIN GROUP (ORDER BY mx) AS p90
                             FROM base WHERE mx IS NOT NULL),
                     c AS (SELECT GREATEST(COALESCE(p90, 0) * 1.8, 20) AS cap FROM m)
                SELECT MIN(fr) FILTER (WHERE fr IS NOT NULL AND fr <= cap) AS vmin,
                       AVG(fr) FILTER (WHERE fr IS NOT NULL AND fr <= cap) AS vavg,
                       MAX(mx) FILTER (WHERE mx IS NOT NULL AND mx <= cap) AS vmax
                  FROM base, c""", (_use_peak, sensor_id, rd, sh))
            st = cur.fetchone()
            if st:
                shift_min = float(st["vmin"]) if st["vmin"] is not None else None
                shift_max = float(st["vmax"]) if st["vmax"] is not None else None
                shift_avg = round(float(st["vavg"]), 2) if st["vavg"] is not None else None
        lv = _live_row(cur, sensor_id)
        conn.rollback()
    cycle_now = (float(latest["cycle_flow_int"] or 0) * cal) if latest else 0.0
    # 2026-11-21 — a fresh live reading (≤ 15 s) replaces the last cycle's flow /
    # counter, and the counter shift total also counts what came in since that cycle.
    fmax = float(s.get("flow_max_valid") or 600)
    flow_now = latest["flow_rate"] if latest else None
    cum_now = latest["consume_l"] if latest else None
    live_fresh = bool(lv and lv["ts"] is not None and float(lv["age_s"] or 99) <= 15)
    flow_idle = False
    if live_fresh:
        _lf = lv["flow_rate"]
        # 25-Nov: an out-of-band live read = idle/fault (not a real flow) — flag it
        # and keep showing the last completed cycle's flow instead of the garbage.
        # 30-Nov: idle test is kind-aware (temperature also parks at/near 0).
        if _idle_read(_lf, fmax, s.get("kind")):
            flow_idle = True
        else:
            flow_now = _lf
        if lv["consume_l"] is not None:
            if latest and latest["consume_l"] is not None and lv["consume_l"] > latest["consume_l"]:
                counter_shift += float(lv["consume_l"]) - float(latest["consume_l"])
            cum_now = lv["consume_l"]
    return {
        "station": s["station"], "machine_no": s["machine_no"], "unit": s["unit"],
        "flow_reg": s["flow_reg"], "consume_reg": s["consume_reg"],
        "has_counter": bool((s["consume_reg"] or "").strip()),
        "consume_scale": s["consume_scale"], "cal_factor": cal,
        "flow": flow_now,
        "flow_live": live_fresh,
        "flow_idle": flow_idle, "flow_max": fmax,
        "chart_ymax": s.get("chart_ymax"),   # fixed Y-axis max (L/min); None = auto
        "band_lo": s.get("band_lo"), "band_hi": s.get("band_hi"),   # healthy OK zone
        "cumulative_l": cum_now,   # D7015 lifetime total (×50)
        "cycle_l": round(cycle_now, 1),              # this cycle, from the flow integral
        "shift_total_l": round(shift_total, 1),      # shift total, from the flow integral
        "counter_shift_l": round(counter_shift, 1),  # shift total, from the D7015 counter
        "shift": latest["shift_name"] if latest else None,
        "record_date": latest["record_date"].isoformat() if latest and latest["record_date"] else None,
        "age_s": latest["age_s"] if latest else None,
        "ts": latest["ts"].isoformat() if latest and latest["ts"] else None,
        "series": series,
        "shift_min": shift_min, "shift_max": shift_max, "shift_avg": shift_avg,
    }


@router.get("/seconds")
def seconds(sensor_id: int = Query(...), win: int = Query(3600),
            user=Depends(get_current_user_optional)):
    """2026-11-27 — flow history for the seconds-zoom chart, FILLED across the whole
    window: per-cycle PEAK flow (mes_air_flow_log — the whole shift) for the older
    part, plus stored 1-second detail (mes_air_flow_live_log, fed by the air_live_log
    trigger) for the recent part.  Idle reads (> flow_max_valid, e.g. D7090 ~1619 /
    D7020 ~8180 when parked) are nulled → gaps, like the live view.  Returns the
    server `now` so the chart's time axis lines up with the data's own timestamps
    (mixing browser time with server timestamps drew stray crossing lines)."""
    w = max(30, min(int(win or 3600), 3600))
    pts = []
    now_ms = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        try:
            cur.execute("SELECT (EXTRACT(EPOCH FROM NOW()) * 1000)::bigint AS now, "
                        "(SELECT COALESCE(flow_max_valid, 600) FROM mes_air_flow_sensors "
                        " WHERE id = %s) AS fmax", (sensor_id,))
            r0 = cur.fetchone()
            now_ms = int(r0["now"]); fmax = float(r0["fmax"] or 600)

            def _v(x):   # idle-guard a flow value
                return None if (x is None or float(x) > fmax or float(x) < 0) else float(x)

            # where the 1-second detail begins inside the window (None = none stored)
            cur.execute("""SELECT MIN(ts) AS cut FROM mes_air_flow_live_log
                            WHERE sensor_id = %s AND ts >= NOW() - make_interval(secs => %s)""",
                        (sensor_id, w))
            cut = (cur.fetchone() or {}).get("cut")

            # COARSE fill: per-cycle PEAK flow for the window BEFORE the 1-second detail
            cur.execute("""SELECT ts, COALESCE(cycle_flow_peak, flow_rate) AS v
                             FROM mes_air_flow_log
                            WHERE sensor_id = %s AND ts >= NOW() - make_interval(secs => %s)
                              AND (%s::timestamptz IS NULL OR ts < %s)
                            ORDER BY ts""", (sensor_id, w, cut, cut))
            for x in cur.fetchall():
                pts.append({"t": int(x["ts"].timestamp() * 1000), "v": _v(x["v"])})

            # FINE detail: stored 1-second samples (down-sampled to ~2000), idle-nulled
            cur.execute("""
                WITH raw AS (
                  SELECT ts, flow_rate, row_number() OVER (ORDER BY ts) AS rn,
                         count(*) OVER () AS n
                    FROM mes_air_flow_live_log
                   WHERE sensor_id = %s AND ts >= NOW() - make_interval(secs => %s))
                SELECT ts, flow_rate FROM raw
                 WHERE n <= 2000 OR rn %% ((n / 2000) + 1) = 0
                 ORDER BY ts""", (sensor_id, w))
            for x in cur.fetchall():
                pts.append({"t": int(x["ts"].timestamp() * 1000), "v": _v(x["flow_rate"])})
        except Exception:
            conn.rollback()
        conn.rollback()
    pts.sort(key=lambda p: p["t"])
    return {"points": pts, "win": w, "now": now_ms}


@router.get("/history")
def history(sensor_id: int = Query(...),
            date: str | None = Query(None),
            shift: str | None = Query(None),
            user=Depends(get_current_user_optional)):
    with get_conn() as conn:
        _ensure(conn)
        cur = dict_cursor(conn)
        cur.execute("SELECT sub_plc_id, station, unit, COALESCE(cal_factor,1) AS cal_factor "
                    "FROM mes_air_flow_sensors WHERE id=%s", (sensor_id,))
        s = cur.fetchone()
        if not s:
            conn.rollback()
            raise HTTPException(404, "Sensor not found")
        cal = float(s["cal_factor"] or 1)
        cur.execute("""SELECT DISTINCT record_date FROM mes_air_flow_log
                        WHERE sensor_id=%s AND record_date IS NOT NULL
                        ORDER BY record_date DESC LIMIT 60""", (sensor_id,))
        dates = [r["record_date"].isoformat() for r in cur.fetchall()]
        if not date:
            date = dates[0] if dates else None
        rows, totals = [], []
        if date:
            params = [sensor_id, date]
            shift_clause = ""
            if shift:
                # "NONPROD" = non-production time (every period that is not the A or
                # B production shift — the between-shift gaps, startup races, etc.).
                if shift.upper() == "NONPROD":
                    shift_clause = " AND COALESCE(shift_name,'') NOT IN ('A','B')"
                else:
                    shift_clause = " AND shift_name=%s"
                    params.append(shift)
            # cycle_l = integrated flow for the cycle (× cal); counter_l = the
            # coarse D7015 step (reference).
            cur.execute(f"""
                SELECT ts, shift_name, cycle_seq, flow_rate, consume_l,
                       COALESCE(cycle_flow_int, 0) AS cycle_flow_int,
                       GREATEST(consume_l - LAG(consume_l)
                                OVER (PARTITION BY shift_name ORDER BY id), 0) AS cnt_d
                  FROM mes_air_flow_log
                 WHERE sensor_id=%s AND record_date=%s{shift_clause}
                 ORDER BY id DESC LIMIT 3000""", params)
            for r in cur.fetchall():
                rows.append({
                    "ts": r["ts"].isoformat() if r["ts"] else None,
                    "shift": r["shift_name"], "cycle_seq": r["cycle_seq"],
                    "flow": r["flow_rate"], "cumulative_l": r["consume_l"],
                    "cycle_l": round(float(r["cycle_flow_int"] or 0) * cal, 1),
                    "counter_l": round(float(r["cnt_d"] or 0), 1),
                })
            # per-bucket totals for the day (flow-based + counter-based).  A and B are
            # the production shifts; every other period is folded into one
            # "Non-production" card, so the operator sees A, B and non-production air
            # side by side instead of cryptic GAP_BA / GAP_AB rows.
            #   A / B counter  = Σ positive counter deltas WITHIN that shift.
            #   Non-production  = the whole-day counter rise MINUS A and B.  This is the
            #     accurate idle/leak air: the collector logs almost no cycles during the
            #     gaps, so summing "gap rows" reads 0 even when the D7015 counter clearly
            #     rose between the last B cycle and the first A cycle.  day_rise uses
            #     GREATEST(delta,0) over the whole day so a shift-start counter reset
            #     cannot make it negative.
            cur.execute("""
                WITH d AS (
                    SELECT shift_name, flow_rate, COALESCE(cycle_flow_int, 0) AS fi,
                           consume_l, id
                      FROM mes_air_flow_log
                     WHERE sensor_id=%s AND record_date=%s),
                     w AS (
                    SELECT CASE WHEN shift_name IN ('A','B') THEN shift_name
                                ELSE 'Non-production' END AS bucket, flow_rate, fi,
                           GREATEST(consume_l - LAG(consume_l)
                                    OVER (PARTITION BY shift_name ORDER BY id), 0) AS wd
                      FROM d),
                     agg AS (
                    SELECT bucket, COUNT(*) AS cycles, COALESCE(SUM(fi), 0) AS flow_tot,
                           COALESCE(SUM(wd), 0) AS within_cnt,
                           ROUND(AVG(flow_rate)::numeric, 1) AS avg_flow
                      FROM w GROUP BY bucket),
                     dd AS (
                    SELECT GREATEST(consume_l - LAG(consume_l)
                                    OVER (ORDER BY id), 0) AS rstep FROM d),
                     day AS (SELECT COALESCE(SUM(rstep), 0) AS rise FROM dd)
                SELECT agg.bucket AS shift_name, agg.cycles, agg.flow_tot,
                       agg.within_cnt, agg.avg_flow, day.rise
                  FROM agg, day
                 ORDER BY CASE agg.bucket WHEN 'A' THEN 1 WHEN 'B' THEN 2 ELSE 3 END""",
                (sensor_id, date))
            trows = cur.fetchall()
            day_rise = float(trows[0]["rise"]) if trows else 0.0
            ab_within = sum(float(r["within_cnt"] or 0) for r in trows
                            if r["shift_name"] in ("A", "B"))
            nonprod_cnt = max(day_rise - ab_within, 0.0)   # idle/leak air between shifts
            totals = []
            have_np = False
            for r in trows:
                is_np = r["shift_name"] == "Non-production"
                have_np = have_np or is_np
                totals.append({
                    "shift": r["shift_name"], "cycles": r["cycles"],
                    "total_l": round(float(r["flow_tot"] or 0) * cal, 1),
                    "counter_total_l": round(nonprod_cnt if is_np else float(r["within_cnt"] or 0), 1),
                    "avg_flow": float(r["avg_flow"]) if r["avg_flow"] is not None else None})
            # the day had non-production air but no cycle was logged in a gap → still
            # surface it as its own card so the consumption is never hidden.
            if not have_np and nonprod_cnt > 0:
                totals.append({"shift": "Non-production", "cycles": 0, "total_l": 0.0,
                               "counter_total_l": round(nonprod_cnt, 1), "avg_flow": None})
        conn.rollback()
    return {"station": s["station"], "unit": s["unit"], "date": date, "cal_factor": cal,
            "dates": dates, "rows": rows, "totals": totals}


@router.post("/sensors")
def upsert_sensor(body: dict, admin=Depends(require_admin)):
    sid = body.get("id")
    with get_conn() as conn:
        _ensure(conn)
        cur = conn.cursor()
        fields = dict(
            line_id=int(body.get("line_id") or 0),
            sub_plc_id=int(body.get("sub_plc_id") or 0),
            machine_no=body.get("machine_no") or None,
            station=(body.get("station") or "").strip(),
            flow_reg=(body.get("flow_reg") or "").strip().upper(),
            # blank = no cumulative counter (e.g. a gas sensor): consumption is then
            # the flow integral only.  Only the flow register is mandatory.
            consume_reg=(body.get("consume_reg") or "").strip().upper(),
            consume_scale=float(body.get("consume_scale") or 50),
            flow_scale=float(body.get("flow_scale") or 1),
            cal_factor=float(body.get("cal_factor") or 1),
            flow_max_valid=float(body.get("flow_max_valid") or 600),
            chart_ymax=(float(body["chart_ymax"]) if body.get("chart_ymax") not in (None, "") else None),
            band_lo=(float(body["band_lo"]) if body.get("band_lo") not in (None, "") else None),
            band_hi=(float(body["band_hi"]) if body.get("band_hi") not in (None, "") else None),
            gas_co2_pct=(float(body["gas_co2_pct"]) if body.get("gas_co2_pct") not in (None, "") else None),
            gas_ar_pct=(float(body["gas_ar_pct"]) if body.get("gas_ar_pct") not in (None, "") else None),
            # 2026-11-28: flow | gas | vibration | temperature (default flow); drives
            # which card the page renders.  Only the flow meter needs a counter/liquid.
            kind=((body.get("kind") or "flow").strip().lower() or "flow"),
            unit=(body.get("unit") or "L/min").strip(),
            enabled=bool(body.get("enabled", True)),
        )
        if not fields["station"] or not fields["sub_plc_id"] or not fields["flow_reg"]:
            conn.rollback()
            raise HTTPException(400, "station, sub_plc_id and flow_reg are required")
        if sid:
            cols = ", ".join(f"{k}=%s" for k in fields)
            cur.execute(f"UPDATE mes_air_flow_sensors SET {cols}, updated_at=NOW() WHERE id=%s",
                        (*fields.values(), int(sid)))
        else:
            # 26-Nov: multiple sensors per sub are allowed, keyed by (sub_plc_id,
            # flow_reg) — adding the same flow register to a sub updates it in place.
            keys = ", ".join(fields)
            ph = ", ".join(["%s"] * len(fields))
            cur.execute(
                f"INSERT INTO mes_air_flow_sensors ({keys}) VALUES ({ph}) "
                f"ON CONFLICT (sub_plc_id, flow_reg) DO UPDATE SET "
                f"{', '.join(f'{k}=EXCLUDED.{k}' for k in fields)}, updated_at=NOW() RETURNING id",
                tuple(fields.values()))
            sid = cur.fetchone()[0]
        conn.commit()
    return {"ok": True, "id": sid}


@router.delete("/sensors/{row_id}")
def delete_sensor(row_id: int, admin=Depends(require_admin)):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM mes_air_flow_sensors WHERE id=%s", (row_id,))
        conn.commit()
    return {"ok": True}


# ── Idle air / leak (2026-12-02) ────────────────────────────────────────────────
# Operator: "real air hai, leakage hai" — the air sensor keeps reading 11-12 L/min while
# the machine is stopped.  The trigger above keeps per-minute statistics of every live
# reading (mes_air_flow_min, 40 days).  A minute counts as STOPPED when the machine made
# no cycle for at least IDLE_GAP_S before it and none inside it (mes_submachine_ct_log),
# and it has enough valid readings.  Flow in a stopped minute is air used with the
# machine standing still = leakage (or a sensor zero offset).  Days run 08:30 -> 08:30.
IDLE_GAP_S = 120
IDLE_MIN_READINGS = 30            # of ~60 a minute
IDLE_DEFAULT_LIMIT = 5.0          # L/min
DAY_START = timedelta(hours=8, minutes=30)


def _pct(vals, q):
    if not vals:
        return None
    v = sorted(vals)
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def _r(v, d=1):
    return None if v is None else round(float(v), d)


@router.get("/idle")
def idle(sensor_id: int = Query(...), days: int = Query(7, ge=1, le=40), user=Depends(get_current_user_optional)):
    """Stopped-machine air flow per production day, an hourly series, and the state now."""
    now = datetime.now(timezone.utc).astimezone()
    today = (now - DAY_START).date()
    first_day = today - timedelta(days=days - 1)
    start = datetime.combine(first_day, datetime.min.time()).replace(tzinfo=now.tzinfo) + DAY_START
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '20s'")
        cur.execute("""SELECT id, station, machine_no, sub_plc_id, line_id, unit, kind,
                              COALESCE(flow_max_valid, 600) AS fmax
                         FROM mes_air_flow_sensors WHERE id = %s""", (sensor_id,))
        s = cur.fetchone()
        if not s:
            conn.rollback()
            raise HTTPException(404, "Sensor not found")
        cur.execute("SELECT to_regclass('public.mes_air_flow_min') IS NOT NULL AS ok")
        if not cur.fetchone()["ok"]:
            conn.rollback()
            return {"ready": False}
        fmax = float(s["fmax"] or 600)
        limit = IDLE_DEFAULT_LIMIT
        cur.execute("SELECT to_regclass('public.mes_air_idle_cfg') IS NOT NULL AS ok")
        if cur.fetchone()["ok"]:
            cur.execute("SELECT limit_lpm, updated_by, updated_at FROM mes_air_idle_cfg WHERE sensor_id = %s", (sensor_id,))
            c = cur.fetchone()
            if c:
                limit = float(c["limit_lpm"])
        cur.execute("""SELECT minute, nv, sum_v FROM mes_air_flow_min
                        WHERE sensor_id = %s AND minute >= %s AND nv >= %s ORDER BY minute""",
                    (sensor_id, start, IDLE_MIN_READINGS))
        mins = cur.fetchall()
        cur.execute("SELECT min(minute) AS m FROM mes_air_flow_min WHERE sensor_id = %s", (sensor_id,))
        since = cur.fetchone()["m"]
        cur.execute("""SELECT ts_end FROM mes_submachine_ct_log
                        WHERE sub_plc_id = %s AND record_date >= %s AND ts_end >= %s
                        ORDER BY ts_end""",
                    (s["sub_plc_id"], first_day - timedelta(days=1), start - timedelta(seconds=IDLE_GAP_S + 60)))
        cyc = [r["ts_end"].timestamp() for r in cur.fetchall()]
        cur.execute("""SELECT max(ts_end) AS t FROM mes_submachine_ct_log
                        WHERE sub_plc_id = %s AND record_date >= %s""", (s["sub_plc_id"], today - timedelta(days=1)))
        last_cycle = cur.fetchone()["t"]
        live = _live_row(cur, sensor_id)
        cur.execute("""SELECT avg(flow_rate) AS a, count(*) AS n FROM mes_air_flow_live_log
                        WHERE sensor_id = %s AND ts > NOW() - INTERVAL '5 minutes'
                          AND flow_rate BETWEEN 0 AND %s""", (sensor_id, fmax))
        recent = cur.fetchone()
        conn.rollback()

    by_day, by_hour, all_stopped = {}, {}, []
    for m in mins:
        t0 = m["minute"].timestamp()
        avg = float(m["sum_v"]) / int(m["nv"])
        if avg > fmax:
            continue
        i = bisect.bisect_left(cyc, t0 - IDLE_GAP_S)
        stopped = i == len(cyc) or cyc[i] >= t0 + 60
        day = (m["minute"].astimezone(now.tzinfo) - DAY_START).date()
        d = by_day.setdefault(day, {"data_min": 0, "stopped": []})
        d["data_min"] += 1
        if stopped:
            d["stopped"].append(avg)
            all_stopped.append(avg)
            hk = m["minute"].astimezone(now.tzinfo).replace(minute=0, second=0, microsecond=0)
            by_hour.setdefault(hk, []).append(avg)

    def status(med, n):
        if med is None or n < 10:
            return "no_data"
        return "above" if med > limit else "ok"

    days_out = []
    for day in sorted(by_day, reverse=True):
        st = by_day[day]["stopped"]
        med = statistics.median(st) if st else None
        days_out.append({
            "date": day.isoformat(),
            "data_h": _r(by_day[day]["data_min"] / 60, 1),
            "stopped_h": _r(len(st) / 60, 1),
            "flow_median": _r(med, 1), "flow_p10": _r(_pct(st, 0.1), 1), "flow_p90": _r(_pct(st, 0.9), 1),
            "lost_m3": _r(sum(st) / 1000, 2),
            "leak_day_m3": _r(med * 1440 / 1000, 1) if med is not None else None,
            "status": status(med, len(st)),
        })
    hours_out = [{"t": h.isoformat(), "flow": _r(statistics.median(v), 1), "minutes": len(v)}
                 for h, v in sorted(by_hour.items()) if len(v) >= 10]
    med_all = statistics.median(all_stopped) if all_stopped else None
    gap = (now.timestamp() - last_cycle.timestamp()) if last_cycle else None
    flow_now = None
    if live and live.get("flow_rate") is not None and 0 <= float(live["flow_rate"]) <= fmax \
            and float(live.get("age_s") or 999) < 30:
        flow_now = float(live["flow_rate"])
    return {
        "ready": True,
        "sensor": {"id": s["id"], "station": s["station"], "machine_no": s["machine_no"], "unit": s["unit"] or "L/min"},
        "limit_lpm": limit, "gap_s": IDLE_GAP_S, "days": days,
        "since": since.isoformat() if since else None,
        "now": {"running": gap is not None and gap < IDLE_GAP_S,
                "last_cycle": last_cycle.isoformat() if last_cycle else None,
                "since_cycle_s": _r(gap, 0), "flow": _r(flow_now, 1),
                "flow_5min": _r(recent["a"], 1) if recent and recent["n"] else None},
        "summary": {"stopped_h": _r(len(all_stopped) / 60, 1), "flow_median": _r(med_all, 1),
                    "lost_m3": _r(sum(all_stopped) / 1000, 2),
                    "leak_day_m3": _r(med_all * 1440 / 1000, 1) if med_all is not None else None,
                    "status": status(med_all, len(all_stopped))},
        "rows": days_out, "hours": hours_out,
    }


@router.post("/idle/limit")
def idle_limit(body: dict, admin=Depends(require_admin)):
    try:
        sid = int(body.get("sensor_id"))
        lim = float(body.get("limit_lpm"))
    except (TypeError, ValueError):
        raise HTTPException(400, "sensor_id and limit_lpm are required")
    if not (0 < lim <= 200):
        raise HTTPException(400, "Limit must be between 0 and 200 L/min")
    who = (admin or {}).get("username") if isinstance(admin, dict) else None
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""INSERT INTO mes_air_idle_cfg (sensor_id, limit_lpm, updated_by, updated_at)
                       VALUES (%s, %s, %s, NOW())
                       ON CONFLICT (sensor_id) DO UPDATE SET limit_lpm = EXCLUDED.limit_lpm,
                         updated_by = EXCLUDED.updated_by, updated_at = NOW()""", (sid, lim, who))
        conn.commit()
    return {"ok": True, "sensor_id": sid, "limit_lpm": lim}

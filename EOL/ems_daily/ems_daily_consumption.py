#!/usr/bin/env python3
"""EMS daily consumption -> utility.daily_consumption in "Electric DB" (21-12-2026).

Operator: "ek table create krni hai jisme daily wise consumption save ho jaye - total ki, VCB ki, DG ki, solar ki, MLTP ki".
The Utility EMS (192.168.30.14:5500) works the daily figures out live and stores none; this job saves one row per day.

  * Day = production day 08:30 -> 08:30 IST (the EMS day). prod_date = the date the day starts.
  * Per meter: the fwd_kwh counter from the first good reading at/after 08:30 to the first good reading at/after
    08:30 next day, so the days add up with no gap. Matches the EMS trend figures (checked 15-12 .. 20-12).
  * Bad readings are skipped, not counted: 0 / empty, a reading below the last good one (one-off dips, e.g. VCB-1
    18-12 20:51:48 -636.96), or a jump faster than MAX_KW for the time passed. Three readings in a row at a new level =
    the counter was reset or replaced: carry on from there without counting the jump. (The EMS drops the real energy
    around a dip, so on such a day this table is a little higher than the EMS page - and correct.)
  * total_kwh = the EMS formula: VCB-1 import + DG-1 + DG-2 + DG-3 + Solar 50 kW + Solar 360 kW - VCB-1 export.
  * Reads utility.line_ems_readings only; writes only utility.daily_consumption (upsert per day, safe to re-run).

Usage:
  ems_daily_consumption.py            days not saved yet + the last 3 finished days (the daily timer, 08:40)
  ems_daily_consumption.py --all      every day from the first reading (16-06-2026)
  ems_daily_consumption.py --date 2026-12-18   one day
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MES_PHASE2 = "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/Deep (2)/Deep/Phase2"
sys.path.insert(0, MES_PHASE2)
import database  # noqa: E402  MES DB settings (same Postgres); the password is never printed
import psycopg2  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
DAY_START = (8, 30)
END_GRACE = timedelta(minutes=10)      # a day is finished once its 08:30 end reading is in
EDGE_SEARCH = timedelta(minutes=30)    # look this far past an edge for its first good reading
MAX_KW = 5000.0                        # faster than this between two readings = a bad reading
CONFIRM = 3                            # readings in a row at a new level = counter reset / replaced

# column prefix -> utility.energy_meters.id (meter groups HT_PANEL, MLTP_TX, DG_SRC, SOLAR_SRC)
METERS = {
    "vcb1": 51, "vcb2": 52, "vcb3": 53, "vcb4": 54,
    "mltp1": 35, "mltp2": 36, "mltp3": 37,
    "dg1": 38, "dg2": 39, "dg3": 40,
    "solar_50kw": 24, "solar_360kw": 25,
}
EXPORT = ("vcb1", "vcb2", "vcb3", "vcb4")   # Trinity HT meters also count reverse energy (rev_kwh)

DDL = """
CREATE TABLE IF NOT EXISTS utility.daily_consumption (
    prod_date          date PRIMARY KEY,
    day_start          timestamptz NOT NULL,
    day_end            timestamptz NOT NULL,
    total_kwh          numeric(14,2),
    vcb1_import_kwh    numeric(14,2), vcb1_export_kwh numeric(14,2),
    vcb2_import_kwh    numeric(14,2), vcb2_export_kwh numeric(14,2),
    vcb3_import_kwh    numeric(14,2), vcb3_export_kwh numeric(14,2),
    vcb4_import_kwh    numeric(14,2), vcb4_export_kwh numeric(14,2),
    dg1_kwh            numeric(14,2), dg2_kwh numeric(14,2), dg3_kwh numeric(14,2), dg_total_kwh numeric(14,2),
    solar_50kw_kwh     numeric(14,2), solar_360kw_kwh numeric(14,2), solar_total_kwh numeric(14,2),
    mltp1_kwh          numeric(14,2), mltp2_kwh numeric(14,2), mltp3_kwh numeric(14,2), mltp_total_kwh numeric(14,2),
    readings_min       integer,
    bad_readings       integer,
    note               text,
    computed_at        timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE utility.daily_consumption IS
 'Daily energy (kWh) per production day 08:30->08:30 IST. total_kwh = VCB-1 import + DG-1..3 + Solar 50 kW + Solar 360 kW - VCB-1 export (EMS formula). Filled by ems_daily_consumption.py on 192.168.30.15 (user timer ems-daily, 08:40). Bad readings skipped. Do not edit by hand: the job rewrites the last 3 days every morning.';
COMMENT ON COLUMN utility.daily_consumption.prod_date IS 'Production day: from 08:30 on this date to 08:30 next day (IST)';
COMMENT ON COLUMN utility.daily_consumption.readings_min IS 'Fewest readings any of the 12 meters had that day (normal about 2,880 = every 30 s)';
COMMENT ON COLUMN utility.daily_consumption.bad_readings IS 'Readings skipped as bad (0, a dip below the last good reading, or an impossible jump)';
COMMENT ON COLUMN utility.daily_consumption.note IS 'Meters with no data, long gaps or a counter reset that day';
"""

COLS = (["total_kwh"] + [f"{p}_{k}" for p in EXPORT for k in ("import_kwh", "export_kwh")]
        + ["dg1_kwh", "dg2_kwh", "dg3_kwh", "dg_total_kwh", "solar_50kw_kwh", "solar_360kw_kwh", "solar_total_kwh",
           "mltp1_kwh", "mltp2_kwh", "mltp3_kwh", "mltp_total_kwh", "readings_min", "bad_readings", "note"])


def connect():
    cfg = dict(database.DB_CONFIG, database="Electric DB", application_name="ems-daily-consumption")
    c = psycopg2.connect(**cfg)
    c.autocommit = False
    with c.cursor() as k:
        k.execute("SET statement_timeout = '120s'")
    c.commit()
    return c


def day_window(d: date):
    a = datetime(d.year, d.month, d.day, *DAY_START, tzinfo=IST)
    return a, a + timedelta(days=1)


def _ok_step(t0, v0, t1, v1) -> bool:
    """A believable counter step: never down, never faster than MAX_KW for the time passed."""
    return 0 <= v1 - v0 <= MAX_KW * max((t1 - t0).total_seconds(), 30.0) / 3600.0


def energy(rows, a, b):
    """rows = [(log_time, value)] in time order from a to b + EDGE_SEARCH. Returns (kWh or None, n in day, bad, notes)."""
    good = [(t, v) for t, v in rows if v is not None and v > 0]
    n_day = sum(1 for t, _ in rows if a <= t < b)
    bad = sum(1 for t, v in rows if a <= t < b and (v is None or v <= 0))
    in_day = lambda t: a <= t < b            # noqa: E731  (bad readings are counted for the day only)
    notes = []
    # start edge = the first reading at/after 08:30 that the next reading agrees with (a dip at 08:30 is skipped)
    start = None
    for i, (t, v) in enumerate(good):
        if t >= a and (i + 1 == len(good) or _ok_step(t, v, *good[i + 1])):
            start = i
            break
        if in_day(t):
            bad += 1
    if start is None or good[start][0] >= b:
        return None, n_day, bad, ["no data"]
    if good[start][0] > a + timedelta(minutes=5):
        notes.append(f"data starts {good[start][0].astimezone(IST):%d-%m %H:%M}")   # energy before it is not known
    total, (last_t, last_v), pend = 0.0, good[start], []
    max_gap = timedelta(0)
    for t, v in good[start + 1:]:
        if last_t >= b:
            break                                   # the end edge reading (first good one at/after 08:30) is in
        if _ok_step(last_t, last_v, t, v):
            bad += sum(1 for pt, _ in pend if in_day(pt))    # readings skipped on the way were bad
            max_gap = max(max_gap, t - last_t)
            total += v - last_v
            last_t, last_v, pend = t, v, []
            continue
        # bad, or a new level: bad unless the next readings confirm the new level
        pend.append((t, v))
        steady = all(_ok_step(*pend[i], *pend[i + 1]) for i in range(len(pend) - 1))
        if len(pend) >= CONFIRM and steady:
            notes.append(f"counter jumped {last_v:.1f} -> {pend[0][1]:.1f} at {pend[0][0].astimezone(IST):%H:%M}, not counted")
            total += pend[-1][1] - pend[0][1]
            last_t, last_v, pend = pend[-1][0], pend[-1][1], []
        elif not steady:
            bad += sum(1 for pt, _ in pend[:-1] if in_day(pt))
            pend = pend[-1:]
    bad += sum(1 for t, _ in pend if in_day(t))
    if last_t < b - timedelta(minutes=5):
        notes.append(f"data ends {last_t.astimezone(IST):%d-%m %H:%M}")
    if max_gap > timedelta(minutes=15):
        notes.append(f"longest gap {int(max_gap.total_seconds() // 60)} min")
    return total, n_day, bad, notes


def compute_day(c, d: date) -> dict:
    a, b = day_window(d)
    with c.cursor() as k:
        k.execute("""SELECT energy_meter_id, log_time, fwd_kwh, rev_kwh FROM utility.line_ems_readings
                      WHERE energy_meter_id = ANY(%s) AND log_time >= %s AND log_time <= %s
                      ORDER BY energy_meter_id, log_time""", (list(METERS.values()), a, b + EDGE_SEARCH))
        rows = k.fetchall()
    by = {}
    for mid, t, fwd, rev in rows:
        by.setdefault(mid, []).append((t, fwd, rev))
    out, counts, bad_all, notes = {}, [], 0, []
    for name, mid in METERS.items():
        r = by.get(mid, [])
        kwh, n, bad, nt = energy([(t, f) for t, f, _ in r], a, b)
        counts.append(n)
        bad_all += bad
        notes += [(name, x) for x in nt]
        key = f"{name}_import_kwh" if name in EXPORT else f"{name}_kwh"
        out[key] = kwh
        if name in EXPORT:
            exp, _, _, _ = energy([(t, x) for t, _, x in r], a, b)
            out[f"{name}_export_kwh"] = exp if exp is not None else (0.0 if r else None)

    def s(*ks):
        vals = [out.get(x) for x in ks]
        return None if all(v is None for v in vals) else sum(v or 0.0 for v in vals)

    out["dg_total_kwh"] = s("dg1_kwh", "dg2_kwh", "dg3_kwh")
    out["solar_total_kwh"] = s("solar_50kw_kwh", "solar_360kw_kwh")
    out["mltp_total_kwh"] = s("mltp1_kwh", "mltp2_kwh", "mltp3_kwh")
    if out.get("vcb1_import_kwh") is None:
        out["total_kwh"] = None
        notes.append(("total", "not worked out, no VCB-1 data"))
    else:
        out["total_kwh"] = (out["vcb1_import_kwh"] + (out["dg_total_kwh"] or 0.0) + (out["solar_total_kwh"] or 0.0)
                            - (out.get("vcb1_export_kwh") or 0.0))
    for kk, v in list(out.items()):
        if isinstance(v, float):
            out[kk] = round(v, 2)
    out["readings_min"] = min(counts) if counts else 0
    out["bad_readings"] = bad_all
    grouped = {}                                    # "vcb1, vcb2: longest gap 42 min" instead of one line per meter
    for name, msg in notes:
        grouped.setdefault(msg, []).append(name)
    out["note"] = "; ".join(f"{'all meters' if len(n) == len(METERS) else ', '.join(n)}: {m}"
                            for m, n in grouped.items()) or None
    out.update(prod_date=d, day_start=a, day_end=b)
    return out


def save(c, row: dict) -> None:
    cols = ["prod_date", "day_start", "day_end"] + COLS
    sets = ", ".join(f"{x} = EXCLUDED.{x}" for x in cols[1:]) + ", computed_at = now()"
    with c.cursor() as k:
        k.execute(f"INSERT INTO utility.daily_consumption ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                  f"ON CONFLICT (prod_date) DO UPDATE SET {sets}", [row.get(x) for x in cols])
    c.commit()


def first_day(c) -> date:
    with c.cursor() as k:
        k.execute("SELECT min(log_time) FROM utility.line_ems_readings WHERE energy_meter_id = %s", (METERS["vcb1"],))
        t = k.fetchone()[0]
    c.commit()
    t = t.astimezone(IST)
    d = t.date()
    return d if (t.hour, t.minute) >= DAY_START else d - timedelta(days=1)


def last_finished_day() -> date:
    now = datetime.now(IST)
    d = now.date() - timedelta(days=1)          # the day that ends at 08:30 today
    return d if now >= day_window(d)[1] + END_GRACE else d - timedelta(days=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--date")
    args = ap.parse_args()
    c = connect()
    with c.cursor() as k:
        k.execute("SELECT to_regclass('utility.daily_consumption')")
        if k.fetchone()[0] is None:
            k.execute(DDL)                         # first run only: create the table + its comments
            print("created utility.daily_consumption", flush=True)
    c.commit()
    last = last_finished_day()
    if args.date:
        days = [date.fromisoformat(args.date)]
    else:
        start = first_day(c)
        if args.all:
            days = [start + timedelta(days=i) for i in range((last - start).days + 1)]
        else:
            with c.cursor() as k:
                k.execute("SELECT prod_date FROM utility.daily_consumption")
                have = {r[0] for r in k.fetchall()}
            c.commit()
            all_days = [start + timedelta(days=i) for i in range((last - start).days + 1)]
            days = sorted({x for x in all_days if x not in have} | {last - timedelta(days=i) for i in range(3)})
    for d in days:
        if d > last:
            print(f"{d:%d-%m-%Y}: not finished yet, skipped", flush=True)
            continue
        row = compute_day(c, d)
        save(c, row)
        print(f"{d:%d-%m-%Y}: total {row['total_kwh']}  VCB-1 {row['vcb1_import_kwh']}/-{row['vcb1_export_kwh']}  "
              f"DG {row['dg_total_kwh']}  Solar {row['solar_total_kwh']}  MLTP {row['mltp_total_kwh']}  "
              f"readings {row['readings_min']}  bad {row['bad_readings']}" + (f"  [{row['note']}]" if row['note'] else ""),
              flush=True)
        if len(days) > 5:
            time.sleep(0.2)                        # backfill: stay gentle on the shared Postgres
    c.close()


if __name__ == "__main__":
    main()

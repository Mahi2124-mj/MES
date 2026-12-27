"""
Production → Load Capacity  (11-Dec-2026)

Operator: "agar mera loss hai aur maine production bana ke cover kiya hai to uska matlab hai ki capacity improve
ho sakti hai us line ki — ek new page bana de Load Capacity ke naam se, jisme har zone / line ka capacity
improvement ka data aayega".  Choices: every shift counts; each loss type separately; lost time turns into parts
at the cycle time the line really ran that shift.

Per line / date / shift (GAP rows excluded):
  plan        shift_plan of the line's shift row
  actual      OK parts of the shift = the hourly OK columns (OT columns left out), else ok_count
  running CT  average of that shift's cycles (the line's own <table>_ct_log) with 0 < CT <= 2 x ideal CT:
              a longer cycle holds a stop, and stops are already counted in the losses
  losses      the Historical Losses figures (routers.reports._loss_rows: same rules, same numbers)
  extra parts loss seconds / running CT, per loss type and in total = what the lost time could have made
  capacity    actual + extra parts;  improvement % = extra / actual
A shift the line did not run (OK parts under RUN_MIN_SHARE = 10 % of its plan: an idle B shift, a Sunday, a few
trial parts) is listed as "not run" and left out of every total: its whole time shows as speed loss, which is an
idle line, not spare capacity (LOOP_PIPE_1 07-12 B: 58 parts, 7 h 25 m "speed" = +4646 %).
Lines follow the login's scope (same rule as Historical).
    GET /api/reports/load-capacity?date_from&date_to&zone&line_id&shift

Speed: the loss figures take about 3 s per production day (the andon recompute of Historical).  A finished day
(after 09:30 of the next day) is stored once in mes_load_capacity_cache / _days (refreshed after 6 h); today is
always computed live.  A call fills missing finished days for about 20 s and then answers {"pending_days": n} so
the page calls again (progress bar) - no request runs long enough to hit a proxy timeout.  The cache is only
written here; reading MES data is read-only.
"""
import json
import re
import time
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from database import get_conn, dict_cursor
from auth import get_current_user
from routers.reports import _loss_rows, LOSS_KINDS

router = APIRouter(prefix="/api/reports/load-capacity", tags=["load-capacity"])

MAX_DAYS = 62
RUN_MIN_SHARE = 0.10     # a shift with fewer OK parts than this share of its plan was not run
BUDGET_S = 20            # time a call may spend filling the cache before it answers "pending"
CACHE_H = 6              # a stored finished day is recomputed after this many hours
ALL_LINES = {"id": 0, "role": "admin"}     # the cache holds every line; the login's scope is applied afterwards
HOUR_OK = re.compile(r"^hour_\d{4}_\d{4}_ok$")          # the shift's own slots (the OT ones end in _ot_ok)
KINDS = [label for _, label in LOSS_KINDS]


def _prod_date(now=None):
    now = now or datetime.now()
    return now.date() if now.time() >= datetime.strptime("08:30", "%H:%M").time() else now.date() - timedelta(days=1)


def _day_closed(d):
    """Production day d (08:30 d -> 08:30 d+1) is finished, with an hour for the 08:30 tail fold."""
    return datetime.now() >= datetime.combine(d + timedelta(days=1), datetime.strptime("09:30", "%H:%M").time())


def _ensure_cache(cur):
    cur.execute("SELECT to_regclass('mes_load_capacity_cache') IS NOT NULL AS a, "
                "       to_regclass('mes_load_capacity_days') IS NOT NULL AS b")
    r = cur.fetchone()
    if r["a"] and r["b"]:
        return True
    try:
        cur.execute("SAVEPOINT lc_ddl")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_load_capacity_cache (
                           record_date date NOT NULL, line_id int NOT NULL, shift_name text NOT NULL,
                           losses jsonb NOT NULL, PRIMARY KEY (record_date, line_id, shift_name))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_load_capacity_days (
                           record_date date PRIMARY KEY, computed_at timestamptz NOT NULL DEFAULT now())""")
        cur.execute("RELEASE SAVEPOINT lc_ddl")
        cur.connection.commit()
        return True
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT lc_ddl")
        return False


def _day_losses(cur, d):
    """{(line_id, shift): {kind: seconds}} for one production day, every line (Historical's numbers)."""
    return {(r["line_id"], r["shift"]): r["losses"] for r in _loss_rows(cur, ALL_LINES, d, d, None, None, None)}


def _losses(cur, d0, d1):
    """(losses {(line_id, iso date, shift): {kind: s}}, pending finished days not stored yet)."""
    days = [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]
    closed = [d for d in days if _day_closed(d)]
    cache_ok = _ensure_cache(cur) if closed else False
    fresh = set()
    if cache_ok:
        cur.execute("""SELECT record_date FROM mes_load_capacity_days
                        WHERE record_date = ANY(%s) AND computed_at > now() - make_interval(hours => %s)""",
                    (closed, CACHE_H))
        fresh = {r["record_date"] for r in cur.fetchall()}
    out, t0, pending = {}, time.time(), []
    budget = BUDGET_S if cache_ok else float("inf")       # no cache table (read-only copy): all in one call
    for d in sorted((d for d in closed if d not in fresh), reverse=True):      # newest first
        if time.time() - t0 > budget:
            pending.append(d)
            continue
        m = _day_losses(cur, d)
        for (lid, sh), lo in m.items():
            out[(lid, d.isoformat(), sh)] = lo
        if cache_ok:
            try:
                cur.execute("SAVEPOINT lc_w")
                cur.execute("DELETE FROM mes_load_capacity_cache WHERE record_date = %s", (d,))
                for (lid, sh), lo in m.items():
                    cur.execute("""INSERT INTO mes_load_capacity_cache (record_date, line_id, shift_name, losses)
                                   VALUES (%s, %s, %s, %s) ON CONFLICT (record_date, line_id, shift_name)
                                   DO UPDATE SET losses = EXCLUDED.losses""", (d, lid, sh, json.dumps(lo)))
                cur.execute("""INSERT INTO mes_load_capacity_days (record_date, computed_at) VALUES (%s, now())
                               ON CONFLICT (record_date) DO UPDATE SET computed_at = now()""", (d,))
                cur.execute("RELEASE SAVEPOINT lc_w")
                cur.connection.commit()
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT lc_w")       # read-only copy / lock: keep the numbers, skip the cache
    if pending:
        return out, pending
    if fresh:
        cur.execute("""SELECT record_date, line_id, shift_name, losses FROM mes_load_capacity_cache
                        WHERE record_date = ANY(%s)""", (sorted(fresh),))
        for r in cur.fetchall():
            out[(r["line_id"], r["record_date"].isoformat(), r["shift_name"])] = r["losses"]
    for d in days:
        if d not in closed:                                       # today (and yesterday before 09:30): live
            for (lid, sh), lo in _day_losses(cur, d).items():
                out[(lid, d.isoformat(), sh)] = lo
    return out, []


def _scope_lines(cur, user, zone, line_id):
    cur.execute("""SELECT l.id, l.line_name, l.db_table_name, z.zone_name
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE COALESCE(l.is_active, TRUE)
                    ORDER BY z.zone_name NULLS LAST, l.line_name""")
    lines = [dict(r) for r in cur.fetchall()]
    allowed = None
    try:
        cur.execute("SELECT line_id FROM mes_operator_lines WHERE admin_id=%s", (user.get("id"),))
        got = {int(r["line_id"]) for r in cur.fetchall() if r.get("line_id")}
        if got and (user.get("role") or "") not in ("admin", "plant_head"):
            allowed = got
    except Exception:
        cur.connection.rollback()
    norm = lambda s: re.sub(r"[^A-Z0-9]", "", (s or "").upper())
    picks = [ln for ln in lines if allowed is None or int(ln["id"]) in allowed]
    sel = [ln for ln in picks
           if (not line_id or ln["id"] == line_id)
           and (not zone or zone.upper() == "ALL" or norm(ln["zone_name"]) == norm(zone))]
    return picks, sel


def _ideal_ct(cur, line_id):
    cur.execute("""SELECT p.ideal_cycle_time FROM mes_plc_configs p JOIN mes_lines l ON l.id = p.line_id
                    WHERE p.line_id = %s
                      AND ((l.dashboard_plc_id IS NOT NULL AND p.id = l.dashboard_plc_id)
                        OR (l.dashboard_plc_id IS NULL AND p.parent_plc_id IS NULL))
                    ORDER BY p.id LIMIT 1""", (line_id,))
    r = cur.fetchone()
    try:
        return float((r or {}).get("ideal_cycle_time") or 0)
    except (TypeError, ValueError):
        return 0.0


def _shift_rows(cur, ln, d0, d1, shift):
    """{(date, shift): {plan, actual}} from the line's shift rows, and {(date, shift): (running CT, n)}."""
    tbl = (ln.get("db_table_name") or "").strip()
    if not tbl or not re.match(r"^[a-z0-9_]+$", tbl):
        return {}, {}
    cur.execute("SELECT to_regclass(%s) AS r", (f"public.{tbl}",))
    if not cur.fetchone()["r"]:
        return {}, {}
    cur.execute("""SELECT column_name FROM information_schema.columns
                    WHERE table_schema='public' AND table_name=%s""", (tbl,))
    have = {r["column_name"] for r in cur.fetchall()}
    hours = sorted(c for c in have if HOUR_OK.match(c))
    ok_expr = " + ".join(f"COALESCE({c}, 0)" for c in hours) if hours else "COALESCE(ok_count, 0)"
    plan_expr = "COALESCE(shift_plan, 0)" if "shift_plan" in have else "0"
    w, a = ["record_date BETWEEN %s AND %s", "shift_name NOT LIKE 'GAP%%'"], [d0, d1]
    if shift and shift.upper() != "ALL":
        w.append("shift_name = %s"); a.append(shift)
    cur.execute(f"""SELECT record_date, shift_name, MAX({plan_expr}) AS plan, MAX({ok_expr}) AS actual
                      FROM {tbl} WHERE {' AND '.join(w)} GROUP BY record_date, shift_name""", a)
    rows = {(r["record_date"], r["shift_name"]): {"plan": int(r["plan"] or 0), "actual": int(r["actual"] or 0)}
            for r in cur.fetchall()}
    ct = {}
    cur.execute("SELECT to_regclass(%s) AS r", (f"public.{tbl}_ct_log",))
    if cur.fetchone()["r"] and rows:
        ideal = _ideal_ct(cur, ln["id"])
        cap = 2 * ideal if ideal > 0 else 120.0
        w2, a2 = ["record_date BETWEEN %s AND %s", "ct_value > 0", "ct_value <= %s"], [d0, d1, cap]
        if shift and shift.upper() != "ALL":
            w2.append("shift_name = %s"); a2.append(shift)
        cur.execute(f"""SELECT record_date, shift_name, AVG(ct_value) AS ct, COUNT(*) AS n
                          FROM {tbl}_ct_log WHERE {' AND '.join(w2)} GROUP BY record_date, shift_name""", a2)
        ct = {(r["record_date"], r["shift_name"]): (float(r["ct"]), int(r["n"])) for r in cur.fetchall()}
    return rows, ct


def _blank():
    return {"shifts": 0, "plan": 0, "actual": 0, "plan_met": 0, "loss": {k: 0 for k in KINDS}, "loss_total": 0,
            "extra": {k: 0.0 for k in KINDS}, "extra_total": 0.0, "ct_sum": 0.0, "ct_n": 0}


def _add(t, s):
    t["shifts"] += 1
    t["plan"] += s["plan"]; t["actual"] += s["actual"]; t["plan_met"] += 1 if s["plan_met"] else 0
    for k in KINDS:
        t["loss"][k] += s["loss"][k]; t["extra"][k] += s["extra"][k]
    t["loss_total"] += s["loss_total"]; t["extra_total"] += s["extra_total"]
    if s["running_ct"]:
        t["ct_sum"] += s["running_ct"] * s["actual"]; t["ct_n"] += s["actual"]


def _finish(t):
    ex = {k: int(round(v)) for k, v in t["extra"].items()}
    extra = int(round(t["extra_total"]))
    return {"shifts": t["shifts"], "plan": t["plan"], "actual": t["actual"], "plan_met": t["plan_met"],
            "running_ct": round(t["ct_sum"] / t["ct_n"], 2) if t["ct_n"] else None,
            "loss": t["loss"], "loss_total": t["loss_total"], "extra": ex, "extra_total": extra,
            "capacity": t["actual"] + extra,
            "improve_pct": round(extra * 100.0 / t["actual"], 1) if t["actual"] else None}


@router.get("")
def load_capacity(date_from: Optional[str] = None, date_to: Optional[str] = None,
                  zone: Optional[str] = None, line_id: Optional[int] = None,
                  shift: str = Query("ALL", pattern="^(ALL|A|B|C)$"), user=Depends(get_current_user)):
    try:
        d1 = date.fromisoformat(date_to) if date_to else _prod_date()
        d0 = date.fromisoformat(date_from) if date_from else d1 - timedelta(days=6)
    except ValueError:
        raise HTTPException(400, "Dates must be YYYY-MM-DD")
    if d0 > d1:
        d0, d1 = d1, d0
    if (d1 - d0).days >= MAX_DAYS:
        raise HTTPException(400, f"Pick at most {MAX_DAYS} days")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '60s'")
        picks, lines = _scope_lines(cur, user, zone, line_id)
        losses, pending = _losses(cur, d0, d1)
        if pending:
            conn.rollback()
            ndays = (d1 - d0).days + 1
            return {"date_from": d0.isoformat(), "date_to": d1.isoformat(), "pending_days": len(pending),
                    "days": ndays, "done_days": ndays - len(pending)}
        zones, grand = {}, _blank()
        for ln in lines:
            rows, cts = _shift_rows(cur, ln, d0, d1, shift)
            if not rows:
                continue
            tot, detail = _blank(), []
            for (d, sh), pa in sorted(rows.items()):
                lo = losses.get((ln["id"], d.isoformat(), sh)) or {}
                lo = {k: int(lo.get(k, 0) or 0) for k in KINDS}
                lt = sum(lo.values())
                if pa["actual"] <= 0 and pa["plan"] <= 0 and lt == 0:
                    continue                                   # no shift at all
                ran = pa["actual"] > 0 and (pa["plan"] <= 0 or pa["actual"] >= RUN_MIN_SHARE * pa["plan"])
                if not ran:                                    # listed, left out of the totals
                    detail.append({"date": d.isoformat(), "shift": sh, "plan": pa["plan"], "actual": pa["actual"],
                                   "plan_met": False, "ran": False, "running_ct": None, "loss": lo, "loss_total": lt,
                                   "extra": {k: 0 for k in KINDS}, "extra_total": 0, "capacity": pa["actual"],
                                   "improve_pct": None})
                    continue
                ct = (cts.get((d, sh)) or (None, 0))[0]
                ex = {k: (v / ct if ct else 0.0) for k, v in lo.items()}
                s = {"date": d.isoformat(), "shift": sh, "plan": pa["plan"], "actual": pa["actual"],
                     "plan_met": pa["plan"] > 0 and pa["actual"] >= pa["plan"],
                     "running_ct": round(ct, 2) if ct else None, "loss": lo, "loss_total": lt,
                     "extra": ex, "extra_total": sum(ex.values())}
                _add(tot, s); _add(grand, s)
                z = zones.setdefault(ln["zone_name"] or "—", _blank())
                _add(z, s)
                ext = int(round(s["extra_total"]))
                detail.append({**s, "ran": True, "extra": {k: int(round(v)) for k, v in ex.items()}, "extra_total": ext,
                               "capacity": s["actual"] + ext,
                               "improve_pct": round(ext * 100.0 / s["actual"], 1) if s["actual"] else None})
            if not tot["shifts"]:
                continue                                       # not run in the whole period
            zones.setdefault(ln["zone_name"] or "—", _blank())
            zones[ln["zone_name"] or "—"].setdefault("lines", []).append(
                {"line_id": ln["id"], "line_name": ln["line_name"], **_finish(tot), "detail": detail})
        conn.rollback()
    out_z = []
    for zn, z in zones.items():
        if not z.get("lines"):
            continue
        out_z.append({"zone": zn, **_finish(z), "lines": z["lines"]})
    return {"date_from": d0.isoformat(), "date_to": d1.isoformat(), "shift": shift, "kinds": KINDS, "pending_days": 0,
            "zones": out_z, "totals": _finish(grand),
            "picks": {"zones": sorted({ln["zone_name"] or "—" for ln in picks}),
                      "lines": [{"id": ln["id"], "line_name": ln["line_name"], "zone": ln["zone_name"] or "—"} for ln in picks]}}

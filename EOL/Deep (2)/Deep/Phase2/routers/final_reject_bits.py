"""
Quality → Final Reject Bits  (4-Dec-2026; bypass bits 10-Dec-2026)

Operator: "seat slider final mai jo load cell ng and redbin locked part ka fault hai uski bits ka ek
page bna de taki use yahin se monitor aur control kr sku".
10-Dec: "red bin ng ki bhi assign krne ka option dede ussi machine me ... and bypass bit dalne ka
option bhi taki if koi user vha se manual bypass kre to yha bypass show ho, sab view + change".

Every Seat Slider Final has two reject bits.  The line's collector holds them:
  • Load Cell NG  (mes_plc_configs.fi_sa_ng_bit, L230) — the part failed Semi-Auto
  • Red Bin lock  (mes_redbin_bit_master.bit_address, L240) — the part is LOCKED in the Red Bin portal
The collector switches the bit ON when such a part reaches Final (M100 fetch) and keeps it ON
until the Final counts that part (OK or NG), the next part arrives, or 60 s pass.

Each check may also have a BYPASS bit (mes_final_bypass_bit): a bit on the Final PLC that someone
switches on by hand at the machine.  MES only reads it (collector, once a second): the current value is
in mes_final_bypass_state, every change in mes_final_bit_event (action BYPASS).  A bypass changes no hold.

This router serves the page and the Admin → Machines Final form:
    GET  /lines         each SS Final: both bits, bypass bits + state, today's holds and results
    GET  /events        every hold in a date range, with the Final's result (and whether bypassed)
    GET  /bypass        bypass periods in a date range, with the parts held during each
    POST /config        switch a check on/off, change its bit or its bypass bit
    GET  /machine/{id}  the Red Bin bit and bypass bits of one machine (Admin form)
    PUT  /machine/{id}  save them from the Admin form
    GET  /changes       who changed what
Writers: admin, plant head, quality in-charge, or 'full' on the final-reject-bits page.

The Final's result of a hold = the first count row in the Final's own ct_log more than 2 s and at
most 60 s after the hold (the collector's FI_HOLD_MIN_S / FI_HOLD_MAX_S): is_ng → REJECTED,
otherwise PASSED; none → NO COUNT (also every hold in the shift gap: gap parts are not in ct_log).
When the collector records its own release (mes_final_bit_event, collector change of 4-Dec / 10-Dec),
that exact reason is used instead.

Writes go to config tables only (nothing is written to a PLC from here).  The collectors re-read the
settings every 30 s.
"""
import re
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from database import get_conn, dict_cursor
from auth import get_current_user

router = APIRouter(prefix="/api/quality/final-bits", tags=["final-reject-bits"])

PAGE_KEY = "final-reject-bits"
_WRITE_ROLES = ("admin", "plant_head", "quality_incharge")
HOLD_MIN_S, HOLD_MAX_S = 2, 60
BIT_RE = re.compile(r"^[A-Z]{1,2}[0-9A-F]{1,6}$")
BYPASS_RE = re.compile(r"^(X|Y|M|L|B|F|SM|SB)[0-9A-F]{1,6}$")     # bit devices only
TABLE_RE = re.compile(r"^[a-z0-9_]{1,60}$")
KINDS = {"load_cell": "Load Cell NG", "red_bin": "Red Bin lock"}
BYPASS_COL = {"load_cell": "lc_bypass_bit", "red_bin": "rb_bypass_bit"}
STALE_S = 90            # a bypass value older than this is shown as "not read since"
DEF_BIT = {"load_cell": "L230", "red_bin": "L240"}

# the machine the line's collector treats as its Final (collector_engine.load_line_config)
_FINAL_JOIN = """LEFT JOIN LATERAL (SELECT p.* FROM mes_plc_configs p
                                WHERE p.line_id = l.id
                                  AND ((l.dashboard_plc_id IS NOT NULL AND p.id = l.dashboard_plc_id)
                                    OR (l.dashboard_plc_id IS NULL AND p.parent_plc_id IS NULL))
                                ORDER BY p.id LIMIT 1) fi ON TRUE"""


def _first(row):
    """First column of a row from a plain or a dict cursor."""
    if row is None:
        return None
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def _exists(cur, name) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (name,))
    return bool(_first(cur.fetchone()))


_TABLES = ("mes_final_bit_change_log", "mes_final_bit_event", "mes_final_bypass_bit", "mes_final_bypass_state")


def _ensure_tables(cur):
    """The change log (page writes), the collector's hold log, the bypass bits and their state.  New
    tables only; a to_regclass check first, so a normal call runs no DDL at all.  Not remembered in a
    module flag (a rolled-back create would leave it wrong); called only when a setting is saved."""
    if all(_exists(cur, t) for t in _TABLES):
        return
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_final_bit_change_log (
                       id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(),
                       line_id int NOT NULL, kind text NOT NULL,
                       old_bit text, old_enabled boolean, bit text, enabled boolean,
                       changed_by text)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_final_bit_event (
                       id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(),
                       line_id int NOT NULL, bit text, action text NOT NULL,
                       part_code text, why text, reason text, held_s numeric,
                       written boolean)""")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_fbe_line_ts ON mes_final_bit_event (line_id, ts DESC)")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_final_bypass_bit (
                       line_id int PRIMARY KEY, plc_config_id int,
                       lc_bypass_bit text, rb_bypass_bit text,
                       updated_by text, updated_at timestamptz)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_final_bypass_state (
                       line_id int NOT NULL, kind text NOT NULL, bit text, value smallint,
                       since timestamptz, read_at timestamptz, PRIMARY KEY (line_id, kind))""")
    cur.connection.commit()


def _can_write(user) -> bool:
    if (user or {}).get("role") in _WRITE_ROLES:
        return True
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT perm_level FROM mes_user_page_permissions "
                        " WHERE user_id = %s AND page_key = %s", (user.get("id"), PAGE_KEY))
            r = cur.fetchone()
            return bool(r and r[0] == "full")
    except Exception:
        return False


def _prod_window(now=None):
    """The running production day (08:30 → 08:30): its date and start."""
    now = now or datetime.now()
    d = now.date() if now.time() >= datetime.strptime("08:30", "%H:%M").time() else now.date() - timedelta(days=1)
    return d, datetime.combine(d, datetime.strptime("08:30", "%H:%M").time())


def _ss_lines(cur, line_id=None):
    has_bp = _exists(cur, "mes_final_bypass_bit")
    bp_cols = ("NULLIF(TRIM(bp.lc_bypass_bit), '') AS lc_bp_bit, NULLIF(TRIM(bp.rb_bypass_bit), '') AS rb_bp_bit,"
               " bp.updated_by AS bp_by, bp.updated_at AS bp_at"
               if has_bp else
               "NULL::text AS lc_bp_bit, NULL::text AS rb_bp_bit, NULL::text AS bp_by, NULL::timestamptz AS bp_at")
    bp_join = "LEFT JOIN mes_final_bypass_bit bp ON bp.line_id = l.id" if has_bp else ""
    cur.execute(
        f"""SELECT l.id AS line_id, l.line_name, l.db_table_name, z.zone_name,
                  fi.id AS plc_id, fi.machine_name AS final_machine, fi.plc_ip AS final_ip,
                  NULLIF(TRIM(fi.fi_sa_ng_bit), '') AS lc_bit,
                  NULLIF(TRIM(fi.fi_fetch_bit), '') AS fetch_bit,
                  NULLIF(TRIM(bm.bit_address), '') AS rb_bit, bm.enabled AS rb_enabled,
                  bm.updated_by AS rb_by, bm.updated_at AS rb_at, {bp_cols}
             FROM mes_lines l
             LEFT JOIN mes_zones z ON z.id = l.zone_id
             {_FINAL_JOIN}
             LEFT JOIN mes_redbin_bit_master bm ON bm.line_id = l.id
             {bp_join}
            WHERE COALESCE(l.is_active, TRUE)
              AND (l.line_name ~* '_SS$' OR NULLIF(TRIM(fi.fi_sa_ng_bit), '') IS NOT NULL
                   OR bm.line_id IS NOT NULL)
              AND (%s::int IS NULL OR l.id = %s::int)
            ORDER BY l.line_name""", (line_id, line_id))
    return [dict(r) for r in cur.fetchall()]


def _ct_table(cur, db_table_name):
    t = (db_table_name or "").strip().lower()
    if not TABLE_RE.match(t):
        return None
    t += "_ct_log"
    return t if _exists(cur, t) else None


def _events(cur, line, t_from, t_to, limit=3000):
    """Holds on one line in [t_from, t_to), newest first, with the Final's result."""
    ct = _ct_table(cur, line["db_table_name"])
    has_ev = _exists(cur, "mes_final_bit_event")
    # ct_log ts is local time without a zone; ::timestamptz reads it in the session zone (IST)
    nxt = (f"""LEFT JOIN LATERAL (SELECT x.ts::timestamptz AS ts, x.is_ng, x.part_code FROM {ct} x
                                   WHERE x.ts > e.ts + interval '{HOLD_MIN_S} seconds'
                                     AND x.ts <= e.ts + interval '{HOLD_MAX_S} seconds'
                                   ORDER BY x.ts LIMIT 1) n ON TRUE"""
           if ct else "LEFT JOIN LATERAL (SELECT NULL::timestamptz AS ts, NULL::boolean AS is_ng, NULL::text AS part_code) n ON TRUE")
    rel = (f"""LEFT JOIN LATERAL (SELECT v.ts, v.reason, v.held_s FROM mes_final_bit_event v
                                   WHERE v.line_id = %(lid)s AND v.action = 'OFF'
                                     AND v.bit = e.bit_address AND btrim(v.part_code) = btrim(e.part_code)
                                     AND v.ts >= e.ts - interval '2 seconds'
                                     AND v.ts <= e.ts + interval '{HOLD_MAX_S + 15} seconds'
                                   ORDER BY v.ts LIMIT 1) r ON TRUE"""
           if has_ev else "LEFT JOIN LATERAL (SELECT NULL::timestamptz AS ts, NULL::text AS reason, NULL::numeric AS held_s) r ON TRUE")
    cur.execute(
        f"""WITH e AS (
               SELECT f.ts, 'load_cell' AS kind, f.part_code, f.bit_address, f.bit_written,
                      f.shift_name, NULL::text AS note, NULL::text AS red_bin_number
                 FROM mes_sa_fi_quality_log f
                WHERE f.line_id = %(lid)s AND f.station = 'FINAL' AND f.sa_ng
                  AND f.ts >= %(a)s AND f.ts < %(b)s
               UNION ALL
               SELECT b.ts, 'red_bin', b.part_code, b.bit_address, b.bit_written,
                      b.shift_name, b.note, b.red_bin_number
                 FROM mes_redbin_final_block b
                WHERE b.line_id = %(lid)s AND b.ts >= %(a)s AND b.ts < %(b)s)
            SELECT e.*, n.ts AS count_ts, n.is_ng AS count_ng, n.part_code AS count_part,
                   r.ts AS rel_ts, r.reason AS rel_reason, r.held_s AS rel_held,
                   s.ts AS semi_ts
              FROM e
              {nxt}
              {rel}
              LEFT JOIN LATERAL (SELECT q.ts FROM mes_sa_fi_quality_log q
                                  WHERE e.kind = 'load_cell' AND q.part_code = e.part_code
                                    AND q.line_id = %(lid)s AND q.station = 'SEMI' AND q.result = 'NG'
                                    AND q.ts <= e.ts
                                  ORDER BY q.ts DESC LIMIT 1) s ON TRUE
             ORDER BY e.ts DESC LIMIT %(lim)s""",
        {"lid": line["line_id"], "a": t_from, "b": t_to, "lim": limit})
    now = datetime.now().astimezone()
    out = []
    for r in cur.fetchall():
        r = dict(r)
        reason = r["rel_reason"]
        if reason:                                   # the collector's own record
            res = ("rejected" if reason == "NG count" else "passed" if reason == "OK count"
                   else "nocount")
            src = "collector"
        elif r["count_ts"] is not None:
            res, src = ("rejected" if r["count_ng"] else "passed"), "count"
        elif (now - r["ts"]).total_seconds() <= HOLD_MAX_S:
            res, src = "holding", "count"
        else:
            res, src = "nocount", "count"
        out.append({
            "ts": r["ts"].strftime("%Y-%m-%d %H:%M:%S"), "_ts": r["ts"],
            "kind": r["kind"], "part_code": r["part_code"], "bit": r["bit_address"],
            "bit_written": r["bit_written"], "shift": r["shift_name"],
            "red_bin_number": r["red_bin_number"], "note": r["note"],
            "result": res, "result_src": src, "release_reason": reason,
            "count_at": r["count_ts"].strftime("%H:%M:%S") if r["count_ts"] else None,
            "count_after_s": (round((r["count_ts"] - r["ts"]).total_seconds(), 1)
                              if r["count_ts"] else None),
            "count_part": r["count_part"],
            "semi_ng_at": r["semi_ts"].strftime("%Y-%m-%d %H:%M:%S") if r["semi_ts"] else None,
            "line_id": line["line_id"], "line_name": line["line_name"], "bypass": False,
        })
    return out


def _bypass_periods(cur, line_ids, t_from, t_to):
    """Bypass periods per (line, check) that overlap [t_from, t_to), oldest first.  Built from the
    collector's BYPASS rows (ON opens, OFF / UNSET closes); the last row before t_from says whether
    a period was already open.  off_at None = still ON (as far as MES last read)."""
    if not line_ids or not _exists(cur, "mes_final_bit_event"):
        return []
    cur.execute(
        """SELECT * FROM (
               SELECT DISTINCT ON (line_id, why) line_id, why, ts, bit, reason
                 FROM mes_final_bit_event
                WHERE action = 'BYPASS' AND ts < %(a)s AND line_id = ANY(%(ids)s)
                ORDER BY line_id, why, ts DESC) p
           UNION ALL
           SELECT line_id, why, ts, bit, reason FROM mes_final_bit_event
            WHERE action = 'BYPASS' AND ts >= %(a)s AND ts < %(b)s AND line_id = ANY(%(ids)s)
           ORDER BY 1, 2, 3""",
        {"a": t_from, "b": t_to, "ids": list(line_ids)})
    out, open_ = [], {}
    for r in cur.fetchall():
        key = (r["line_id"], r["why"])
        if r["reason"] == "ON":
            if key not in open_:
                open_[key] = {"line_id": r["line_id"], "kind": r["why"], "bit": r["bit"], "on_at": r["ts"],
                              "off_at": None, "end": None}
        else:
            p = open_.pop(key, None)
            if p:
                p["off_at"], p["end"] = r["ts"], r["reason"]
                out.append(p)
    out += list(open_.values())
    return sorted(out, key=lambda p: p["on_at"])


def _in_bypass(periods, line_id, kind, ts):
    for p in periods:
        if p["line_id"] == line_id and p["kind"] == kind and p["on_at"] <= ts and (p["off_at"] is None or ts < p["off_at"]):
            return True
    return False


def _bypass_state(cur):
    if not _exists(cur, "mes_final_bypass_state"):
        return {}
    cur.execute("SELECT line_id, kind, bit, value, since, read_at FROM mes_final_bypass_state")
    return {(r["line_id"], r["kind"]): dict(r) for r in cur.fetchall()}


def _last_bits(cur):
    """The bit last used per (line, kind) — to offer it again when a check is switched back on."""
    if not _exists(cur, "mes_final_bit_change_log"):
        return {}
    cur.execute("""SELECT DISTINCT ON (line_id, kind) line_id, kind, COALESCE(bit, old_bit) AS bit
                     FROM mes_final_bit_change_log
                    WHERE COALESCE(bit, old_bit) IS NOT NULL
                    ORDER BY line_id, kind, ts DESC""")
    return {(r["line_id"], r["kind"]): r["bit"] for r in cur.fetchall()}


def _applied(cur):
    """What each collector says it is using (CFG rows the collector writes on start / change)."""
    if not _exists(cur, "mes_final_bit_event"):
        return {}
    cur.execute("""SELECT DISTINCT ON (line_id, why) line_id, why, bit, ts
                     FROM mes_final_bit_event
                    WHERE action = 'CFG' AND ts > now() - interval '30 days'
                    ORDER BY line_id, why, ts DESC""")
    return {(r["line_id"], r["why"]): {"bit": r["bit"], "at": r["ts"].strftime("%Y-%m-%d %H:%M:%S")}
            for r in cur.fetchall()}


def _fmt(ts):
    return ts.strftime("%Y-%m-%d %H:%M:%S") if ts else None


def _bypass_view(ln, kind, state, applied, periods, now):
    """The bypass part of one check for the status table."""
    bit = ln["lc_bp_bit" if kind == "load_cell" else "rb_bp_bit"]
    ap = applied.get((ln["line_id"], f"{kind}_bypass"))
    v = {"bit": bit, "state": "none", "since": None, "read_at": None, "fresh": False,
         "applied": ap, "picked_up": bool(bit and ap and ap["bit"] == bit),
         "today": {"periods": 0, "seconds": 0}}
    if not bit:
        return v
    st = state.get((ln["line_id"], kind))
    if st and st["bit"] == bit and st["value"] is not None:
        v["state"] = "ON" if st["value"] else "OFF"
        v["since"], v["read_at"] = _fmt(st["since"]), _fmt(st["read_at"])
        v["fresh"] = bool(st["read_at"] and (now - st["read_at"]).total_seconds() <= STALE_S)
    else:
        v["state"] = "waiting"                     # the collector has not read this bit yet
    mine = [p for p in periods if p["line_id"] == ln["line_id"] and p["kind"] == kind]
    v["today"] = {"periods": len(mine),
                  "seconds": int(sum(((p["off_at"] or now) - p["on_at"]).total_seconds() for p in mine))}
    return v


@router.get("/lines")
def lines(user=Depends(get_current_user)):
    d, start = _prod_window()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '15s'")
        rows = _ss_lines(cur)
        last = _last_bits(cur)
        applied = _applied(cur)
        state = _bypass_state(cur)
        now = datetime.now()
        nowz = now.astimezone()
        startz = start.astimezone()
        periods = _bypass_periods(cur, [ln["line_id"] for ln in rows], startz, nowz + timedelta(minutes=1))
        out = []
        for ln in rows:
            ev = _events(cur, ln, start, now + timedelta(minutes=1)) if ln["plc_id"] else []
            for e in ev:
                e["bypass"] = _in_bypass(periods, ln["line_id"], e["kind"], e["_ts"])
            ct = _ct_table(cur, ln["db_table_name"])
            last_count = None
            if ct:
                cur.execute(f"SELECT max(ts) AS m FROM {ct} WHERE ts >= %s", (start,))
                m = cur.fetchone()["m"]
                last_count = m.strftime("%Y-%m-%d %H:%M:%S") if m else None
            checks = {}
            for kind in KINDS:
                mine = [e for e in ev if e["kind"] == kind]
                if kind == "load_cell":
                    bit, on = ln["lc_bit"], bool(ln["lc_bit"])
                else:
                    bit, on = ln["rb_bit"], bool(ln["rb_bit"] and ln["rb_enabled"])
                hold = next((e for e in mine if e["result"] == "holding"), None)
                checks[kind] = {
                    "bit": bit, "enabled": on,
                    "last_bit": bit or last.get((ln["line_id"], kind)) or DEF_BIT[kind],
                    "state": "ON" if hold else "OFF",
                    "holding_part": hold["part_code"] if hold else None,
                    "holding_since": hold["ts"] if hold else None,
                    "today": {"holds": len(mine),
                              "rejected": sum(e["result"] == "rejected" for e in mine),
                              "passed": sum(e["result"] == "passed" for e in mine),
                              "nocount": sum(e["result"] == "nocount" for e in mine),
                              "in_bypass": sum(e["bypass"] for e in mine)},
                    "last_event": mine[0]["ts"] if mine else None,
                    "applied": applied.get((ln["line_id"], kind)),
                    "bypass": _bypass_view(ln, kind, state, applied, periods, nowz),
                }
            out.append({
                "line_id": ln["line_id"], "line_name": ln["line_name"], "zone_name": ln["zone_name"],
                "final_machine": ln["final_machine"], "final_ip": ln["final_ip"], "final_plc_id": ln["plc_id"],
                "fetch_bit": ln["fetch_bit"], "set_up": bool(ln["plc_id"] and ln["fetch_bit"]),
                "last_count_at": last_count, "checks": checks,
                "rb_updated": ({"by": ln["rb_by"], "at": _fmt(ln["rb_at"])} if ln["rb_at"] else None),
                "bp_updated": ({"by": ln["bp_by"], "at": _fmt(ln["bp_at"])} if ln["bp_at"] else None),
            })
        conn.rollback()
    return {"prod_date": str(d), "lines": out, "can_edit": _can_write(user),
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def _range(date_from, date_to):
    try:
        d_to = date.fromisoformat(date_to) if date_to else _prod_window()[0]
        d_from = date.fromisoformat(date_from) if date_from else d_to
    except ValueError:
        raise HTTPException(400, "Dates must be YYYY-MM-DD")
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    if (d_to - d_from).days > 62:
        raise HTTPException(400, "Pick at most 62 days")
    t_from = datetime.combine(d_from, datetime.strptime("08:30", "%H:%M").time())
    t_to = datetime.combine(d_to + timedelta(days=1), datetime.strptime("08:30", "%H:%M").time())
    return d_from, d_to, t_from, t_to


@router.get("/events")
def events(date_from: Optional[str] = None, date_to: Optional[str] = None,
           line_id: Optional[int] = None, kind: str = Query("all"), result: str = Query("all"),
           part_code: Optional[str] = None, bypass: str = Query("all"), user=Depends(get_current_user)):
    """Holds per production day range (each day 08:30 → next 08:30)."""
    d_from, d_to, t_from, t_to = _range(date_from, date_to)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '25s'")
        out = []
        lns = [ln for ln in _ss_lines(cur, line_id) if ln["plc_id"]]
        for ln in lns:
            out += _events(cur, ln, t_from, t_to)
        periods = _bypass_periods(cur, [ln["line_id"] for ln in lns], t_from.astimezone(), t_to.astimezone())
        conn.rollback()
    for e in out:
        e["bypass"] = _in_bypass(periods, e["line_id"], e["kind"], e.pop("_ts"))
    if kind in KINDS:
        out = [e for e in out if e["kind"] == kind]
    if result in ("rejected", "passed", "nocount", "holding"):
        out = [e for e in out if e["result"] == result]
    if bypass in ("yes", "no"):
        out = [e for e in out if e["bypass"] == (bypass == "yes")]
    if part_code:
        q = part_code.strip().upper()
        out = [e for e in out if q in (e["part_code"] or "").upper()]
    out.sort(key=lambda e: e["ts"], reverse=True)
    return {"rows": out[:5000], "date_from": str(d_from), "date_to": str(d_to),
            "truncated": len(out) > 5000}


@router.get("/bypass")
def bypass_periods(date_from: Optional[str] = None, date_to: Optional[str] = None,
                   line_id: Optional[int] = None, kind: str = Query("all"), user=Depends(get_current_user)):
    """Bypass periods (switched on by hand at the Final) in a production day range, with the parts
    MES held at that Final while the bypass was ON."""
    d_from, d_to, t_from, t_to = _range(date_from, date_to)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '25s'")
        lns = [ln for ln in _ss_lines(cur, line_id) if ln["plc_id"]]
        names = {ln["line_id"]: ln["line_name"] for ln in lns}
        periods = _bypass_periods(cur, list(names), t_from.astimezone(), t_to.astimezone())
        if kind in KINDS:
            periods = [p for p in periods if p["kind"] == kind]
        holds = []
        if periods:
            # holds from the first period's start (a period open since before the range counts whole),
            # at most 7 days before the range
            first = max(min(p["on_at"] for p in periods), t_from.astimezone() - timedelta(days=7))
            for ln in lns:
                if any(p["line_id"] == ln["line_id"] for p in periods):
                    holds += _events(cur, ln, first, t_to)
        state = _bypass_state(cur)
        conn.rollback()
    now = datetime.now().astimezone()
    rows = []
    for p in periods:
        mine = [e for e in holds if e["line_id"] == p["line_id"] and e["kind"] == p["kind"]
                and p["on_at"] <= e["_ts"] and (p["off_at"] is None or e["_ts"] < p["off_at"])]
        st = state.get((p["line_id"], p["kind"]))
        rows.append({
            "line_id": p["line_id"], "line_name": names.get(p["line_id"]), "kind": p["kind"], "bit": p["bit"],
            "on_at": _fmt(p["on_at"]), "off_at": _fmt(p["off_at"]), "end": p["end"],
            "ongoing": p["off_at"] is None,
            "read_at": _fmt(st["read_at"]) if (p["off_at"] is None and st) else None,
            "seconds": int(((p["off_at"] or now) - p["on_at"]).total_seconds()),
            "holds": len(mine), "passed": sum(e["result"] == "passed" for e in mine),
            "rejected": sum(e["result"] == "rejected" for e in mine),
            "parts": [{"ts": e["ts"], "part_code": e["part_code"], "result": e["result"]} for e in mine[:50]],
        })
    rows.sort(key=lambda r: r["on_at"], reverse=True)
    return {"rows": rows, "date_from": str(d_from), "date_to": str(d_to)}


# ── writes ─────────────────────────────────────────────────────────────────────────────────────────
def _final_of(cur, line_id):
    """(plc_id, Load Cell bit, fetch bit) of the line's Final, or None."""
    cur.execute("""SELECT p.id, NULLIF(TRIM(p.fi_sa_ng_bit), ''), NULLIF(TRIM(p.fi_fetch_bit), '')
                     FROM mes_plc_configs p JOIN mes_lines l ON l.id = p.line_id
                    WHERE p.line_id = %s
                      AND ((l.dashboard_plc_id IS NOT NULL AND p.id = l.dashboard_plc_id)
                        OR (l.dashboard_plc_id IS NULL AND p.parent_plc_id IS NULL))
                    ORDER BY p.id LIMIT 1""", (line_id,))
    return cur.fetchone()


def _log(cur, line_id, kind, old_bit, old_en, bit, en, who):
    cur.execute("""INSERT INTO mes_final_bit_change_log
                       (line_id, kind, old_bit, old_enabled, bit, enabled, changed_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (line_id, kind, old_bit, old_en, bit, en, who))


def _rb_row(cur, line_id):
    cur.execute("SELECT NULLIF(TRIM(bit_address), ''), enabled, hold_sec "
                "  FROM mes_redbin_bit_master WHERE line_id = %s", (line_id,))
    return cur.fetchone()


def _bp_row(cur, line_id):
    cur.execute("SELECT NULLIF(TRIM(lc_bypass_bit), ''), NULLIF(TRIM(rb_bypass_bit), '') "
                "  FROM mes_final_bypass_bit WHERE line_id = %s", (line_id,))
    return cur.fetchone() or (None, None)


def _norm_bypass(v):
    b = (v or "").strip().upper()
    if b and not BYPASS_RE.match(b):
        raise HTTPException(400, f"{b}: a bypass bit must be a bit device such as L300, M500 or X20")
    return b or None


def _save_check(cur, line_id, plc_id, lc_old, kind, enabled, bit, who):
    """Switch one check on/off or move its bit.  Logs only a real change.  True when changed."""
    if kind == "load_cell":
        old_bit, old_en = lc_old, bool(lc_old)
        new_bit = bit if enabled else None
        if (new_bit or None) == (old_bit or None):
            return False
        cur.execute("UPDATE mes_plc_configs SET fi_sa_ng_bit = %s WHERE id = %s", (new_bit, plc_id))
        _log(cur, line_id, kind, old_bit, old_en, bit or lc_old, enabled, who)
        return True
    o = _rb_row(cur, line_id)
    old_bit, old_en = (o[0], bool(o[1])) if o else (None, False)
    keep_bit = bit or old_bit
    if not keep_bit:
        if not enabled:
            return False
        raise HTTPException(400, "Enter a PLC bit address, e.g. L240")
    if o and keep_bit == old_bit and bool(enabled) == old_en:
        return False
    cur.execute(
        """INSERT INTO mes_redbin_bit_master
               (line_id, plc_config_id, bit_address, hold_sec, enabled, updated_by, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, now())
           ON CONFLICT (line_id) DO UPDATE SET
               plc_config_id = EXCLUDED.plc_config_id, bit_address = EXCLUDED.bit_address,
               enabled = EXCLUDED.enabled, updated_by = EXCLUDED.updated_by, updated_at = now()""",
        (line_id, plc_id, keep_bit, (o[2] if o and o[2] is not None else 5.0), enabled, who))
    _log(cur, line_id, kind, old_bit, old_en, keep_bit, enabled, who)
    return True


def _save_bypass(cur, line_id, plc_id, kind, bit, who, taken):
    """Set / clear one check's bypass bit.  `taken` = bits the bypass may not use (the reject bits and
    the fetch bit).  Logs only a real change.  True when changed."""
    if bit and bit in taken:
        raise HTTPException(400, f"{bit} is already a reject or fetch bit on this Final; a bypass needs its own bit")
    old = _bp_row(cur, line_id)
    old_bit = old[0] if kind == "load_cell" else old[1]
    if (bit or None) == (old_bit or None):
        return False
    col = BYPASS_COL[kind]
    cur.execute(
        f"""INSERT INTO mes_final_bypass_bit (line_id, plc_config_id, {col}, updated_by, updated_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (line_id) DO UPDATE SET plc_config_id = EXCLUDED.plc_config_id,
                {col} = EXCLUDED.{col}, updated_by = EXCLUDED.updated_by, updated_at = now()""",
        (line_id, plc_id, bit, who))
    _log(cur, line_id, f"{kind}_bypass", old_bit, bool(old_bit), bit, bool(bit), who)
    return True


def _who(user):
    return user.get("username") or user.get("name") or "unknown"


class CfgIn(BaseModel):
    line_id: int
    kind: str
    enabled: bool
    bit: Optional[str] = None
    bypass_bit: Optional[str] = None      # None = unchanged, "" = no bypass bit


@router.post("/config")
def config(body: CfgIn, user=Depends(get_current_user)):
    if not _can_write(user):
        raise HTTPException(403, "Not allowed to change the Final reject bits")
    if body.kind not in KINDS:
        raise HTTPException(400, "Unknown check")
    bit = (body.bit or "").strip().upper()
    if body.enabled and not BIT_RE.match(bit):
        raise HTTPException(400, "Enter a PLC bit address, e.g. L230 or M500")
    bp = _norm_bypass(body.bypass_bit) if body.bypass_bit is not None else None
    with get_conn() as conn:
        cur = conn.cursor()
        _ensure_tables(cur)
        r = _final_of(cur, body.line_id)
        if not r:
            raise HTTPException(404, "This line has no Final (main) machine")
        plc_id, lc_old, fetch = r
        cur.execute("SET LOCAL lock_timeout = '3s'")
        changed = _save_check(cur, body.line_id, plc_id, lc_old, body.kind, body.enabled, bit, _who(user))
        if body.bypass_bit is not None:
            rb = _rb_row(cur, body.line_id)
            taken = {b for b in ((bit if body.kind == "load_cell" else lc_old), fetch,
                                 (bit if body.kind == "red_bin" else (rb[0] if rb else None))) if b}
            changed = _save_bypass(cur, body.line_id, plc_id, body.kind, bp, _who(user), taken) or changed
        conn.commit()
    return {"ok": True, "changed": changed}


@router.get("/machine/{plc_id}")
def machine_bits(plc_id: int, user=Depends(get_current_user)):
    """The Red Bin bit and the two bypass bits of one machine (Admin → Machines form).  They are kept
    per line and apply on the line's Final, so they are offered on that machine only."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, line_id FROM mes_plc_configs WHERE id = %s", (plc_id,))
        m = cur.fetchone()
        if not m:
            raise HTTPException(404, "Machine not found")
        lid = m["line_id"]
        cur.execute(f"""SELECT l.line_name, fi.id AS fid, fi.machine_name, NULLIF(TRIM(fi.fi_fetch_bit), '') AS fetch
                         FROM mes_lines l {_FINAL_JOIN} WHERE l.id = %s""", (lid,))
        ln = cur.fetchone() or {}
        pc = conn.cursor()                      # positional rows for the two helpers
        rb = _rb_row(pc, lid)
        bp = _bp_row(pc, lid) if _exists(pc, "mes_final_bypass_bit") else (None, None)
        state = _bypass_state(cur)
        conn.rollback()
    now = datetime.now().astimezone()

    def st(kind, bit):
        s = state.get((lid, kind))
        if not bit:
            return None
        if not (s and s["bit"] == bit and s["value"] is not None):
            return {"state": "waiting"}
        return {"state": "ON" if s["value"] else "OFF", "since": _fmt(s["since"]), "read_at": _fmt(s["read_at"]),
                "fresh": bool(s["read_at"] and (now - s["read_at"]).total_seconds() <= STALE_S)}
    return {
        "plc_id": plc_id, "line_id": lid, "line_name": ln.get("line_name"),
        "is_final": ln.get("fid") == plc_id, "final_plc_id": ln.get("fid"), "final_machine": ln.get("machine_name"),
        "fetch_bit": ln.get("fetch"),
        "red_bin_bit": (rb[0] if rb and rb[1] else None), "red_bin_last_bit": (rb[0] if rb else None),
        "lc_bypass_bit": bp[0], "rb_bypass_bit": bp[1],
        "lc_bypass_state": st("load_cell", bp[0]), "rb_bypass_state": st("red_bin", bp[1]),
        "can_edit": _can_write(user),
    }


class MachineIn(BaseModel):
    red_bin_bit: Optional[str] = None     # None = unchanged, "" = Red Bin check OFF
    lc_bypass_bit: Optional[str] = None   # None = unchanged, "" = none
    rb_bypass_bit: Optional[str] = None


@router.put("/machine/{plc_id}")
def save_machine_bits(plc_id: int, body: MachineIn, user=Depends(get_current_user)):
    if not _can_write(user):
        raise HTTPException(403, "Not allowed to change the Final reject bits")
    rbb = None
    if body.red_bin_bit is not None:
        rbb = body.red_bin_bit.strip().upper()
        if rbb and not BIT_RE.match(rbb):
            raise HTTPException(400, f"{rbb}: enter a PLC bit address, e.g. L240")
    lcb = _norm_bypass(body.lc_bypass_bit) if body.lc_bypass_bit is not None else None
    rbp = _norm_bypass(body.rb_bypass_bit) if body.rb_bypass_bit is not None else None
    who = _who(user)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT line_id FROM mes_plc_configs WHERE id = %s", (plc_id,))
        m = cur.fetchone()
        if not m:
            raise HTTPException(404, "Machine not found")
        lid = m[0]
        _ensure_tables(cur)
        r = _final_of(cur, lid)
        if not r or r[0] != plc_id:
            raise HTTPException(400, "These bits apply on the line's Final machine only")
        _, lc_old, fetch = r
        cur.execute("SET LOCAL lock_timeout = '3s'")
        changed = False
        if body.red_bin_bit is not None:
            changed = _save_check(cur, lid, plc_id, lc_old, "red_bin", bool(rbb), rbb, who) or changed
        rb = _rb_row(cur, lid)
        rb_bit = rb[0] if (rb and rb[1]) else None
        taken = {b for b in (lc_old, fetch, rb_bit) if b}
        if body.lc_bypass_bit is not None:
            changed = _save_bypass(cur, lid, plc_id, "load_cell", lcb, who, taken) or changed
        if body.rb_bypass_bit is not None:
            changed = _save_bypass(cur, lid, plc_id, "red_bin", rbp, who, taken) or changed
        conn.commit()
    return {"ok": True, "changed": changed}


@router.get("/changes")
def changes(line_id: Optional[int] = None, user=Depends(get_current_user)):
    """Who switched what (newest first)."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_final_bit_change_log"):
            return {"rows": []}
        cur.execute("""SELECT c.ts, c.line_id, l.line_name, c.kind, c.old_bit, c.old_enabled,
                              c.bit, c.enabled, c.changed_by
                         FROM mes_final_bit_change_log c LEFT JOIN mes_lines l ON l.id = c.line_id
                        WHERE (%s::int IS NULL OR c.line_id = %s::int)
                        ORDER BY c.ts DESC LIMIT 200""", (line_id, line_id))
        rows = []
        for r in cur.fetchall():
            r = dict(r)
            r["ts"] = r["ts"].strftime("%Y-%m-%d %H:%M:%S")
            rows.append(r)
        return {"rows": rows}

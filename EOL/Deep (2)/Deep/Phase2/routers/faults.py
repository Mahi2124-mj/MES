# ════════════════════════════════════════════════════════════════
# routers/faults.py   →  /api/faults/...
# ════════════════════════════════════════════════════════════════
"""Fault Config (Phase 1 — CONFIG ONLY).

Per-machine fault list, organised by zone → line → machine, mirroring how
poka-yoke / model mapping is configured. Each fault is either a BIT or a DATA
REGISTER on the machine's PLC, plus the value that means "this fault is active".

Phase 2 (separate, not here) will have the collector read these on an NG bit and
write detected faults to a Fault History page. This router only stores the config.

Table (created on first use, additive — no other schema touched):
    mes_fault_config(id, zone_id, line_id, machine_id, machine_name,
                     fault_name, source_type['bit'|'register'], address,
                     trigger_value, is_active, created_at, updated_at)
"""
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from database import get_conn, dict_cursor
from auth import get_current_user, require_admin
from ddl_once import once

router = APIRouter(prefix="/api/faults", tags=["faults"])


@once
def _ensure(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_fault_config (
            id            SERIAL PRIMARY KEY,
            zone_id       INTEGER,
            line_id       INTEGER,
            machine_id    INTEGER NOT NULL,
            machine_name  TEXT,
            fault_name    TEXT NOT NULL,
            source_type   TEXT NOT NULL DEFAULT 'bit',   -- 'bit' | 'register'
            address       TEXT NOT NULL,                 -- PLC bit / register address
            trigger_value INTEGER,                       -- bit: ON value (1); register: the code that = this fault
            is_active     BOOLEAN NOT NULL DEFAULT TRUE,
            created_at    TIMESTAMPTZ DEFAULT NOW(),
            updated_at    TIMESTAMPTZ DEFAULT NOW()
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_fault_cfg_machine "
                "ON mes_fault_config(machine_id)")


class FaultRow(BaseModel):
    fault_name:    str
    source_type:   str = "bit"          # 'bit' | 'register'
    address:       str
    trigger_value: Optional[int] = None
    is_active:     bool = True


class FaultSave(BaseModel):
    zone_id:      Optional[int] = None
    line_id:      Optional[int] = None
    machine_name: Optional[str] = None
    faults:       List[FaultRow] = []


@router.get("/config/{machine_id}")
def get_machine_faults(machine_id: int, user=Depends(get_current_user)):
    """The saved fault list for one machine."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        conn.commit()
        cur.execute(
            "SELECT id, zone_id, line_id, machine_id, machine_name, fault_name, "
            "       source_type, address, trigger_value, is_active "
            "FROM mes_fault_config WHERE machine_id = %s "
            "ORDER BY id",
            (machine_id,),
        )
        return {"machine_id": machine_id, "faults": cur.fetchall()}


@router.post("/config/{machine_id}")
def save_machine_faults(machine_id: int, body: FaultSave, admin=Depends(require_admin)):
    """Replace the whole fault list for one machine (the config editor sends the
    full edited list on Save). Runs in one transaction."""
    # basic validation
    clean: List[FaultRow] = []
    for f in body.faults:
        name = (f.fault_name or "").strip()
        addr = (f.address or "").strip()
        st   = (f.source_type or "bit").strip().lower()
        if st not in ("bit", "register"):
            st = "bit"
        if not name or not addr:
            continue   # skip blank rows
        clean.append(FaultRow(fault_name=name, source_type=st, address=addr,
                              trigger_value=f.trigger_value, is_active=f.is_active))

    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("DELETE FROM mes_fault_config WHERE machine_id = %s", (machine_id,))
        for f in clean:
            cur.execute(
                "INSERT INTO mes_fault_config "
                "  (zone_id, line_id, machine_id, machine_name, fault_name, "
                "   source_type, address, trigger_value, is_active) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (body.zone_id, body.line_id, machine_id, body.machine_name,
                 f.fault_name, f.source_type, f.address, f.trigger_value, f.is_active),
            )
        conn.commit()
    return {"ok": True, "machine_id": machine_id, "count": len(clean)}


# ─────────────────────────────────────────────────────────────────────────────
# FAULT HISTORY  (2026-09-27)
# ─────────────────────────────────────────────────────────────────────────────
# The config above was written with "Phase 2 will read these" in the docstring,
# and nothing ever did — 158 assigned fault bits across 5 Final-Inspection
# machines sat unused.  The line's own collector now reads them (it holds the
# only PLC session) and writes an edge-pair per fault into mes_fault_history:
# rising edge opens a row, falling edge closes it with a duration.
#
# This is the read side: filters, a Pareto, and the same data as a workbook.
import io
from datetime import date, datetime, timedelta
from fastapi import Query
from fastapi.responses import StreamingResponse


@once
def _ensure_hist(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_fault_history (
            id            BIGSERIAL PRIMARY KEY,
            fault_id      INTEGER,
            machine_id    INTEGER NOT NULL,
            line_id       INTEGER,
            zone_id       INTEGER,
            machine_name  TEXT,
            fault_name    TEXT NOT NULL,
            source_type   TEXT,
            address       TEXT,
            trigger_value INTEGER,
            started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            ended_at      TIMESTAMPTZ,
            duration_s    NUMERIC(12,2),
            record_date   DATE,
            shift_name    TEXT
        )""")
    for ddl in (
        "CREATE INDEX IF NOT EXISTS ix_fault_hist_started ON mes_fault_history (started_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_fault_hist_line    ON mes_fault_history (line_id, started_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_fault_hist_machine ON mes_fault_history (machine_id, started_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_fault_hist_date    ON mes_fault_history (record_date, shift_name)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_fault_hist_open ON mes_fault_history "
        "(machine_id, fault_name) WHERE ended_at IS NULL",
    ):
        cur.execute(ddl)


def _hist_scope(cur, user):
    """Lines this user may see — same rule the rest of the app uses."""
    try:
        from routers.shift_compile import _accessible_lines
        return {r["id"] for r in _accessible_lines(cur, user)}
    except Exception:
        cur.execute("SELECT id FROM mes_lines WHERE COALESCE(is_active,TRUE)")
        return {r["id"] for r in cur.fetchall()}


AIR_MIN_S = 3.0      # 2026-12-05: shortest air fault that counts (seconds) — now covered by FAULT_MIN_ON_S
# 2026-12-07 (operator: "jab machine ke HMI me fault show ho tabhi usko actual fault count kiya jaye … abhi HMI me koi
# fault show nahi hota lekin history me fault increase hote jaa rahe hai"; chose "only if ON >= 5 s"): MES cannot see the
# HMI screen — it reads the Fault Config bits, and most of them are sensor conditions that blink ON for one 2-s read
# during normal work (area sensor / light curtain / locate pin: 10,304 of ~21,000 rows since 1-Dec were 2-3 s).  A fault
# now counts only when it stayed ON at least this long; shorter rows stay stored but are not counted or listed.
FAULT_MIN_ON_S = float(__import__("os").environ.get("FAULT_MIN_ON_S", "5") or 5)


# 2026-12-10 (operator: "fault history itni kyu" -> "sab, category bna de ek hi page pe"; count every time) —
# every fault keeps counting exactly as before; each one also gets a CATEGORY from its name, so the page can show
# machine faults apart from HMI prompts, quality NG, safety sensors and air.  First matching rule wins.
CAT_RULES = [
    ("safety",  r"AREA|CURTAIN|\yDOOR|EMERGENCY|\yEMG|E-?STOP|\yE\.STOP|\yGUARD|SAFETY"),
    ("machine", r"COM\.? ?NG|COMMUNICATION|DATA LOGGER|CF-CARD|PROGRAM"),
    ("air",     r"\yAIR\y|PRESSURE|PRESURE|PRESUER|\yLUB|\yOIL\y|GREASE LEVEL|GREAS(E)? PUMP|GREASE EMPTY|\yPOWER|\yWATER|COOLANT|HYDRAULIC|HYDRIC|GAS+ FLOW"),
    ("quality", r"\yNG\y|N\.G|\yMISS|\yMIS\y|\yMIX|WRONG|WRNG|MISMATCH|REJECT|POKA|DOUBLE|BAR ?CODE|\yQR\y|NOT OK|NOT ?MATCH|HOLE DETECTION|RED BIN|\yOK BIN|FITMENT|NOT DONE|NOT COMPLETE|IMPROPER|\ySKIP|REVERSE|TORSION SPRING"),
    ("message", r"PLEASE|\yPLZ|\yPLS\y|\ySCAN|KANBAN|CLEAN|REFILL|\yEMPTY|COUNTER|COMPLETED|PUT PART|PLACE PART|RELOAD|PART NOT|NOT SET|NOT PRESENT|PART ABSENT|WORK ABSENT"),
    ("machine", r"FAULT|\yFLT|FAILT|ALARM|LIMIT|TRIP|MOTOR|SERVO|\yCYL|SENSOR|SENSR|\ySEN\y|OVER|TIME ?OUT|ERROR|ABNORMAL|\yJAM|STUCK|\ySPEED|TORQUE|ROBOT|BROKEN|SWAGING|BUFFER|CLAMP|PROTECT|STOPPER|POSITION|VALVE|\yPUMP|\yLS\y|\yOVL|NOT HOME"),
    ("message", r"\yCHECK|SELECT|CHANGE|RESET|CONFIRM|\ySTART|\yWAIT|\yPUSH|PRESSED|FIRST OPERATE|READY MODE|\yLOAD"),
]
CAT_LABEL = {"machine": "Machine fault", "safety": "Safety sensor", "quality": "Quality / NG",
             "message": "Operator message", "air": "Air / utility", "other": "Other"}
CAT_ORDER = ["machine", "quality", "safety", "message", "air", "other"]


def cat_sql(col="h.fault_name"):
    """SQL CASE giving the category key of a fault name (the same rules everywhere on the page)."""
    parts = [f"WHEN {col} ~* '{rx}' THEN '{key}'" for key, rx in CAT_RULES]
    return "(CASE " + " ".join(parts) + " ELSE 'other' END)"



# 2026-12-22 (operator: "Put part in poka yoke bin wala fault hai agar wo spring miss fault ke sath link hai toh usko
# show mat kar only spring miss wala hi rhne de torsion spring fitment machine par") — LINKED faults: a machine raises
# a FOLLOW-UP message right after a MAIN fault (YHB_RC_05: the bin message started 0-5 s after a SPRING MISS in 1062
# of 1096 cases).  One such event counts once, as the MAIN fault; nothing is deleted:
#   * a follow-up that has a main fault 0-LINK_WINDOW_S s before it (any length) is not shown;
#   * the main fault counts exactly as before (on >= FAULT_MIN_ON_S).  22-Dec 10:00 (operator: "Spring miss wale kyon
#     increase kar diye only put part in poka yoke bin wale hatane the") — short main faults are NOT counted in
#     place of the hidden follow-up any more;
#   * a follow-up with no main fault before it still shows.
# Keyed by machine id + fault NAME (fault ids change when a machine's fault list is saved again).
LINKED_FAULTS = (
    # (machine_id, follow-up fault name, main fault name)
    (115, "PLEASE PUT PART IN POKA-YOKE BIN", "SPRING MISS"),      # YHB_RC_05 TORSION_SPRING_FITMENT
)
LINK_WINDOW_S, LINK_SLACK_S = 30.0, 2.0


def linked_ids(cur, date_from=None, date_to=None, min_on_s=None) -> tuple:
    """(hide ids, count-anyway ids) of LINKED_FAULTS rows between the dates (None = no limit).  One indexed read of
    those machines' two faults; never raises and never aborts the caller's transaction (savepoint)."""
    if not LINKED_FAULTS:
        return set(), set()
    m = float(max(FAULT_MIN_ON_S, AIR_MIN_S) if min_on_s is None else min_on_s)
    hide, promote = set(), set()
    try:
        cur.execute("SAVEPOINT _flink")
        for mid, child, parent in LINKED_FAULTS:
            cur.execute("""SELECT id, upper(btrim(fault_name)) = %s AS is_child, started_at,
                                  COALESCE(duration_s, EXTRACT(EPOCH FROM (now() - started_at)))::float AS dur
                             FROM mes_fault_history
                            WHERE machine_id = %s AND upper(btrim(fault_name)) IN (%s, %s)
                              AND (%s::date IS NULL OR started_at >= %s::date - interval '1 minute')
                              AND (%s::date IS NULL OR started_at < %s::date + interval '1 day 1 minute')
                            ORDER BY started_at, id""",
                        (child, int(mid), child, parent, date_from, date_from, date_to, date_to))
            rows = cur.fetchall()
            mains = [r for r in rows if not r["is_child"]]
            j = 0
            for c in (r for r in rows if r["is_child"]):
                t = c["started_at"]
                lo, hi = t.timestamp() - LINK_WINDOW_S, t.timestamp() + LINK_SLACK_S
                while j < len(mains) and mains[j]["started_at"].timestamp() < lo:
                    j += 1
                k = j
                win = []
                while k < len(mains) and mains[k]["started_at"].timestamp() <= hi:
                    win.append(mains[k]); k += 1
                if not win:
                    continue                     # no main fault before it: the follow-up still shows
                hide.add(c["id"])
        cur.execute("RELEASE SAVEPOINT _flink")
    except Exception as e:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _flink")
            cur.execute("RELEASE SAVEPOINT _flink")
        except Exception:
            pass
        print(f"[FAULTS] linked faults skipped: {(str(e).splitlines() or [''])[0][:120]}", flush=True)
        return set(), set()
    return hide, promote


def fault_counts_sql(a, hide, promote, min_on_s=None) -> str:
    """SQL condition: TRUE for a row that counts / is shown — on >= FAULT_MIN_ON_S, + linked_ids()."""
    m = float(max(FAULT_MIN_ON_S, AIR_MIN_S) if min_on_s is None else min_on_s)
    arr = lambda ids: "ARRAY[" + ",".join(str(int(i)) for i in sorted(ids)) + "]::bigint[]"
    on = f"COALESCE({a}.duration_s, EXTRACT(EPOCH FROM (now() - {a}.started_at))) >= {m}"
    if promote:
        on = f"({on} OR {a}.id = ANY({arr(promote)}))"
    if hide:
        on = f"({on} AND NOT ({a}.id = ANY({arr(hide)})))"
    return on


def _hist_query(cur, user, date_from, date_to, zone_id, line_id, machine_id,
                fault, shift, state, min_s, category=None):
    allowed = _hist_scope(cur, user)
    if not allowed:
        return None, [], []
    where, args = ["h.line_id = ANY(%s)"], [list(allowed)]
    if date_from:
        where.append("h.started_at >= %s::date");        args.append(date_from)
    if date_to:
        where.append("h.started_at < (%s::date + 1)");   args.append(date_to)
    if zone_id:
        where.append("h.zone_id = %s");                  args.append(int(zone_id))
    if line_id:
        where.append("h.line_id = %s");                  args.append(int(line_id))
    if machine_id:
        where.append("h.machine_id = %s");               args.append(int(machine_id))
    if fault:
        where.append("h.fault_name ILIKE %s");           args.append(f"%{fault}%")
    if shift:
        where.append("upper(COALESCE(h.shift_name,'')) = %s"); args.append(shift.upper())
    else:
        # 2026-12-05 (operator: "HMI me jo fault aate h wahi utha, air wale ki qty jyada aa rahi h"):
        # the GAP between shifts is line-off time (air shut off, the bit stays on for hours) — not
        # counted unless that GAP is picked in the Shift filter
        where.append("upper(COALESCE(h.shift_name,'')) NOT LIKE 'GAP%%'")
    # ...and a fault counts only when it stayed on FAULT_MIN_ON_S or more (2026-12-07; was: AIR faults
    # only, AIR_MIN_S): a blink of a sensor during normal work is not an HMI alarm
    # 2026-12-22: + LINKED_FAULTS (a follow-up message counts as its main fault) — linked_ids / fault_counts_sql
    _hide, _prom = linked_ids(cur, date_from, date_to)
    where.append(fault_counts_sql("h", _hide, _prom))
    if state == "open":
        where.append("h.ended_at IS NULL")
    elif state == "closed":
        where.append("h.ended_at IS NOT NULL")
    if min_s:
        where.append("COALESCE(h.duration_s, EXTRACT(EPOCH FROM (now() - h.started_at))) >= %s")
        args.append(float(min_s))
    if category and category in CAT_LABEL:                          # 2026-12-10
        where.append(f"{cat_sql()} = %s");                args.append(category)
    return " AND ".join(where), args, allowed


@router.get("/history")
def fault_history(date_from: Optional[str] = None,
                  date_to:   Optional[str] = None,
                  zone_id:   Optional[int] = None,
                  line_id:   Optional[int] = None,
                  machine_id: Optional[int] = None,
                  fault:     Optional[str] = None,
                  shift:     Optional[str] = None,
                  state:     Optional[str] = None,     # open | closed
                  min_s:     Optional[float] = None,
                  page:      int = Query(1, ge=1),
                  page_size: int = Query(200, ge=1, le=2000),
                  user=Depends(get_current_user),
                  category: Optional[str] = None):
    """Every fault the collectors have recorded, with a Pareto over the same
    filter.  `duration_s` is live for a fault that is still on.
    2026-12-10: `category` (machine / quality / safety / message / air / other) narrows to one category;
    `categories` always gives every category's count over the rest of the filter."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_hist(cur)
        w, args, allowed = _hist_query(cur, user, date_from, date_to, zone_id,
                                       line_id, machine_id, fault, shift, state, min_s,
                                       category=category)
        if w is None:
            return {"rows": [], "total": 0, "pareto": [], "kpis": {},
                    "by_date": [], "by_shift": [], "categories": [],
                    "lines": [], "machines": [], "faults": []}
        # 2026-12-10 — every category's count over the same filter WITHOUT the category pick (the page's tiles)
        w_all, args_all, _a = _hist_query(cur, user, date_from, date_to, zone_id,
                                          line_id, machine_id, fault, shift, state, min_s)
        cur.execute(f"""SELECT {cat_sql()} AS cat, count(*) AS n
                          FROM mes_fault_history h WHERE {w_all} GROUP BY 1""", args_all)
        _cn = {r["cat"]: int(r["n"]) for r in cur.fetchall()}
        categories = [{"key": c, "label": CAT_LABEL[c], "count": _cn.get(c, 0)} for c in CAT_ORDER]

        dur = "COALESCE(h.duration_s, EXTRACT(EPOCH FROM (now() - h.started_at)))"

        #  2026-09-27 — operator: *"mujhe fault ki timing nhi chahiye blki
        #  frequency and occurance chahiye"*.  So everything below counts
        #  OCCURRENCES; duration is still stored, just not what this page is
        #  about.
        cur.execute(f"""SELECT count(*) n,
                               count(*) FILTER (WHERE h.ended_at IS NULL) open,
                               count(DISTINCT h.record_date) AS days,
                               min(h.started_at) AS first_at,
                               max(h.started_at) AS last_at
                          FROM mes_fault_history h WHERE {w}""", args)
        k = dict(cur.fetchone() or {})
        total = int(k.get("n") or 0)

        #  2026-11-10 — operator: Pareto "Per day / Days" → "Per shift /
        #  Shifts".  A shift = record_date + shift_name (the collector files a
        #  B-shift fault after midnight under the shift's own date).  The
        #  GAP_AB / GAP_BA periods between shifts are not shifts: their hits
        #  stay in `hits` but are left out of the per-shift figures.
        sh_ok = "COALESCE(h.shift_name,'') <> '' AND upper(h.shift_name) NOT LIKE 'GAP%%'"
        cur.execute(f"""SELECT count(DISTINCT h.record_date::text || '|' || h.shift_name)
                                 FILTER (WHERE {sh_ok}) AS shifts
                          FROM mes_fault_history h WHERE {w}""", args)
        k_shifts = int((cur.fetchone() or {}).get("shifts") or 0)

        cur.execute(f"""SELECT h.fault_name, min({cat_sql()}) AS category, count(*) AS hits,
                               count(DISTINCT h.record_date) AS on_days,
                               count(DISTINCT h.record_date::text || '|' || h.shift_name)
                                 FILTER (WHERE {sh_ok}) AS on_shifts,
                               count(*) FILTER (WHERE {sh_ok}) AS shift_hits,
                               count(DISTINCT h.machine_id) AS machines,
                               max(h.started_at) AS last_at
                          FROM mes_fault_history h WHERE {w}
                         GROUP BY h.fault_name
                         ORDER BY hits DESC, h.fault_name""", args)
        par = [dict(r) for r in cur.fetchall()]
        tot_n = float(total) or 1.0
        days = max(1, int(k.get("days") or 1))
        run = 0.0
        for p in par:
            p["hits"] = int(p["hits"])
            p["pct"] = round(100.0 * p["hits"] / tot_n, 1)
            run += p["pct"]
            p["cum_pct"] = round(min(run, 100.0), 1)
            #  How often it happens: occurrences per day it was seen at all,
            #  and across the whole filtered range.
            p["per_day_seen"] = round(p["hits"] / max(1, int(p["on_days"] or 1)), 2)
            p["per_day_range"] = round(p["hits"] / days, 2)
            #  Occurrences per shift it was seen in (A/B shifts only).
            p["on_shifts"] = int(p.get("on_shifts") or 0)
            p["shift_hits"] = int(p.get("shift_hits") or 0)
            p["per_shift_seen"] = (round(p["shift_hits"] / p["on_shifts"], 2)
                                   if p["on_shifts"] else None)

        cur.execute(f"""SELECT h.*, {dur} AS dur_s, l.line_name, z.zone_name, {cat_sql()} AS category
                          FROM mes_fault_history h
                          LEFT JOIN mes_lines l ON l.id = h.line_id
                          LEFT JOIN mes_zones z ON z.id = h.zone_id
                         WHERE {w}
                         ORDER BY h.started_at DESC
                         LIMIT %s OFFSET %s""", args + [page_size, (page - 1) * page_size])
        rows = [dict(r) for r in cur.fetchall()]

        #  Frequency over time and over shifts — "how often", the two cuts
        #  that answer it without mentioning duration anywhere.
        cur.execute(f"""SELECT h.record_date AS d, count(*) AS hits
                          FROM mes_fault_history h WHERE {w}
                         GROUP BY h.record_date ORDER BY h.record_date""", args)
        by_date = [{"date": str(r["d"]) if r["d"] else "", "hits": int(r["hits"])}
                   for r in cur.fetchall()]
        cur.execute(f"""SELECT COALESCE(NULLIF(h.shift_name,''),'?') AS sh,
                               count(*) AS hits
                          FROM mes_fault_history h WHERE {w}
                         GROUP BY 1 ORDER BY 1""", args)
        by_shift = [{"shift": r["sh"], "hits": int(r["hits"])} for r in cur.fetchall()]

        #  Filter options, limited to what the caller may see.
        cur.execute("""SELECT l.id, l.line_name, l.zone_id, z.zone_name
                         FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                        WHERE l.id = ANY(%s) ORDER BY z.zone_name, l.line_name""",
                    (list(allowed),))
        lines = [dict(r) for r in cur.fetchall()]
        cur.execute("""SELECT DISTINCT machine_id, machine_name, line_id
                         FROM mes_fault_config WHERE line_id = ANY(%s)
                        ORDER BY machine_name""", (list(allowed),))
        machines = [dict(r) for r in cur.fetchall()]
        cur.execute("""SELECT DISTINCT fault_name FROM mes_fault_config
                        WHERE line_id = ANY(%s) ORDER BY fault_name""", (list(allowed),))
        faults = [r["fault_name"] for r in cur.fetchall()]
        conn.rollback()

    return {"rows": rows, "total": total, "page": page, "page_size": page_size,
            "pareto": par,
            "by_date": by_date, "by_shift": by_shift,
            "categories": categories, "category": category if category in CAT_LABEL else None,
            "kpis": {"occurrences": total,
                     "open": int(k.get("open") or 0),
                     "distinct_faults": len(par),
                     "days": days,
                     "per_day": round(total / days, 2),
                     "shifts": k_shifts,
                     "top_fault": (par[0]["fault_name"] if par else None),
                     "top_hits": (par[0]["hits"] if par else 0),
                     "first_at": k.get("first_at"), "last_at": k.get("last_at")},
            "lines": lines, "machines": machines, "faults": faults}


@router.get("/history-excel")
def fault_history_excel(date_from: Optional[str] = None,
                        date_to:   Optional[str] = None,
                        zone_id:   Optional[int] = None,
                        line_id:   Optional[int] = None,
                        machine_id: Optional[int] = None,
                        fault:     Optional[str] = None,
                        shift:     Optional[str] = None,
                        state:     Optional[str] = None,
                        min_s:     Optional[float] = None,
                        user=Depends(get_current_user),
                        category: Optional[str] = None):
    """Every fault event, the Pareto over the same filter, frequency and (2026-12-10) categories."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    d = fault_history(date_from, date_to, zone_id, line_id, machine_id, fault,
                      shift, state, min_s, 1, 2000, user, category=category)
    hdr_fill = PatternFill("solid", fgColor="1E40AF")
    hdr_font = Font(color="FFFFFF", bold=True)

    def stamp(v):
        return v.strftime("%Y-%m-%d %H:%M:%S") if isinstance(v, datetime) else (v or "")

    wb = Workbook()
    ws = wb.active
    ws.title = "Occurrences"
    head = ["Zone", "Line", "Machine", "Fault", "Category", "Address", "Occurred at",
            "Date", "Shift", "State"]
    ws.append(head)
    for c in ws[1]:
        c.fill, c.font = hdr_fill, hdr_font
        c.alignment = Alignment(horizontal="center")
    for r in d["rows"]:
        ws.append([r.get("zone_name") or "", r.get("line_name") or "",
                   r.get("machine_name") or "", r.get("fault_name") or "",
                   CAT_LABEL.get(r.get("category"), ""),
                   r.get("address") or "", stamp(r.get("started_at")),
                   str(r.get("record_date") or ""), r.get("shift_name") or "",
                   "still on" if not r.get("ended_at") else "cleared"])
    for i, w in enumerate([16, 18, 22, 38, 16, 10, 20, 12, 8, 10], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "A2"

    k = d.get("kpis") or {}
    s2 = wb.create_sheet("Pareto")
    s2.append(["Fault", "Category", "Occurrences", "Share %", "Cumulative %",
               "Shifts it occurred", "Per shift (those shifts)", "Per day (range)",
               "Machines", "Last seen"])
    for c in s2[1]:
        c.fill, c.font = hdr_fill, hdr_font
    for p in d["pareto"]:
        s2.append([p["fault_name"], CAT_LABEL.get(p.get("category"), ""), p["hits"], p["pct"], p["cum_pct"],
                   p.get("on_shifts"), p.get("per_shift_seen"), p.get("per_day_range"),
                   p.get("machines"), stamp(p.get("last_at"))])
    s2.append(["TOTAL", "", k.get("occurrences", 0), 100.0, 100.0,
               k.get("shifts"), "", k.get("per_day"), "", ""])
    s2["A" + str(s2.max_row)].font = Font(bold=True)
    for i, w in enumerate([38, 16, 13, 10, 14, 18, 23, 16, 11, 20], start=1):
        s2.column_dimensions[s2.cell(row=1, column=i).column_letter].width = w
    s2.freeze_panes = "A2"

    s3 = wb.create_sheet("Frequency")
    s3.append(["Date", "Occurrences"])
    for c in s3[1]:
        c.fill, c.font = hdr_fill, hdr_font
    for r in d.get("by_date", []):
        s3.append([r["date"], r["hits"]])
    s3.append([])
    s3.append(["Shift", "Occurrences"])
    for c in s3[s3.max_row]:
        c.fill, c.font = hdr_fill, hdr_font
    for r in d.get("by_shift", []):
        s3.append([r["shift"], r["hits"]])
    for i, w in enumerate([16, 14], start=1):
        s3.column_dimensions[s3.cell(row=1, column=i).column_letter].width = w

    s4 = wb.create_sheet("Categories")                  # 2026-12-10
    s4.append(["Category", "Occurrences", "Share %"])
    for c in s4[1]:
        c.fill, c.font = hdr_fill, hdr_font
    _ct = sum(x["count"] for x in d.get("categories", [])) or 1
    for x in d.get("categories", []):
        s4.append([x["label"], x["count"], round(100.0 * x["count"] / _ct, 1)])
    s4.append(["TOTAL", sum(x["count"] for x in d.get("categories", [])), 100.0])
    s4["A" + str(s4.max_row)].font = Font(bold=True)
    for i, w in enumerate([20, 14, 10], start=1):
        s4.column_dimensions[s4.cell(row=1, column=i).column_letter].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"fault_history_{date_from or 'all'}_{date_to or 'now'}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ════════════════════════════════════════════════════════════════
# 2026-12-18 — Final Fault Videos (operator: "seat slider ki final machine par jo fault aa rhe h uski video clip
# chahiye ek alg tab me … only final machine seat sliders").  Answers: the clip is cut when Play is pressed (camera
# recordings are kept ~33-48 h, so older faults have no video); 10 s before the fault -> 10 s after it clears, at most
# 2 min; a tab in Fault History; the 9 Seat Slider Finals (zone SEAT_SLIDER, the line's Final Inspection machine).
# The list uses the page's own counting rule (_hist_query: ON >= FAULT_MIN_ON_S, no GAP unless picked).
# ════════════════════════════════════════════════════════════════
import os as _os_fv
import time as _time_fv
from fastapi import Request
from fastapi.responses import Response
from auth import get_current_user_optional as _user_opt_fv, username_from_token as _user_tok_fv, get_user_from_db as _user_db_fv

FV_PRE_S = 10.0          # video before the fault starts
FV_POST_S = 10.0         # video after it clears
FV_MAX_S = 120.0         # longest clip; a longer fault shows its first 2 min
FV_VIDEO_ROOT = _os_fv.environ.get(
    "CLIP_ARCHIVE_VIDEO_ROOT", "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos")
_FV_CMS = _os_fv.environ.get("CYCLE_VIDEO_BASE_URL", "http://127.0.0.1:5555").rstrip("/")
_FV_TS = {"at": 0.0, "first": {}}


def _ss_finals(cur):
    """machine id -> line / machine / camera of every Seat Slider zone Final Inspection machine (the line's own
    dashboard machine).  YWD_SS (feature zone Seat Slider) is not a Final and is not included."""
    cur.execute("""SELECT pc.id, pc.line_id, l.line_name, pc.machine_name,
                          NULLIF(TRIM(pc.nf2_camera_id), '') AS cam
                     FROM mes_lines l JOIN mes_plc_configs pc ON pc.line_id = l.id
                    WHERE l.zone_id = 1 AND COALESCE(l.is_active, TRUE)
                      AND pc.machine_name ILIKE '%%FINAL%%'
                      AND ((l.dashboard_plc_id IS NOT NULL AND pc.id = l.dashboard_plc_id)
                        OR (l.dashboard_plc_id IS NULL AND pc.parent_plc_id IS NULL))
                    ORDER BY l.line_name""")
    return {r["id"]: dict(r) for r in cur.fetchall()}


def _fv_footage_from(cam):
    """Earliest recording still on disk for a camera (epoch s), from the CMS file names cam_<camera>_<start ms>.ts;
    the folder is listed at most once a minute."""
    now = _time_fv.time()
    if now - _FV_TS["at"] > 60:
        first = {}
        try:
            for n in _os_fv.listdir(FV_VIDEO_ROOT):
                if not (n.startswith("cam_") and n.endswith(".ts")):
                    continue
                cid, _, ms = n[4:-3].rpartition("_")
                if ms.isdigit():
                    v = int(ms) / 1000.0
                    if v < first.get(cid, 1e12):
                        first[cid] = v
        except OSError:
            pass
        _FV_TS.update(at=now, first=first)
    return _FV_TS["first"].get(cam)


def _fv_window(started_at, ended_at, now=None):
    """(start, end) of a fault's clip, naive local time (the CMS drops the zone too)."""
    now = now or datetime.now()
    s = started_at.astimezone().replace(tzinfo=None) if started_at.tzinfo else started_at
    e = (ended_at.astimezone().replace(tzinfo=None) if (ended_at and ended_at.tzinfo) else ended_at) or now
    t0, t1 = s - timedelta(seconds=FV_PRE_S), e + timedelta(seconds=FV_POST_S)
    t1 = min(t1, t0 + timedelta(seconds=FV_MAX_S), now - timedelta(seconds=1))
    return t0, t1


@router.get("/final-videos")
def final_fault_videos(date_from: Optional[str] = None,
                       date_to:   Optional[str] = None,
                       line_id:   Optional[int] = None,
                       fault:     Optional[str] = None,
                       shift:     Optional[str] = None,
                       category:  Optional[str] = None,
                       min_s:     Optional[float] = None,
                       page:      int = Query(1, ge=1),
                       page_size: int = Query(200, ge=1, le=1000),
                       user=Depends(get_current_user)):
    """Seat Slider Final faults (same counting rule as the Fault History table) with, per row, whether a video
    can still be cut (`video`) and the clip window."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_hist(cur)
        fin = _ss_finals(cur)
        w, args, allowed = _hist_query(cur, user, date_from, date_to, None, line_id, None,
                                       fault, shift, None, min_s, category=category)
        empty = {"rows": [], "total": 0, "page": page, "page_size": page_size, "lines": [], "categories": [],
                 "faults": [], "pre_s": FV_PRE_S, "post_s": FV_POST_S, "max_s": FV_MAX_S}
        if w is None or not fin:
            conn.rollback()
            return empty
        w += " AND h.machine_id = ANY(%s)"
        args = list(args) + [list(fin)]
        cur.execute(f"SELECT count(*) AS n FROM mes_fault_history h WHERE {w}", args)
        total = int(cur.fetchone()["n"] or 0)
        dur = "COALESCE(h.duration_s, EXTRACT(EPOCH FROM (now() - h.started_at)))"
        cur.execute(f"""SELECT h.id, h.machine_id, h.line_id, h.fault_name, h.started_at, h.ended_at,
                               {dur} AS dur_s, h.record_date, h.shift_name, {cat_sql()} AS category
                          FROM mes_fault_history h WHERE {w}
                         ORDER BY h.started_at DESC LIMIT %s OFFSET %s""",
                    args + [page_size, (page - 1) * page_size])
        rows = [dict(r) for r in cur.fetchall()]
        # every category's count over the rest of the filter (the tiles), as on the Fault History tab
        w2, a2, _x = _hist_query(cur, user, date_from, date_to, None, line_id, None, fault, shift, None, min_s)
        cur.execute(f"""SELECT {cat_sql()} AS cat, count(*) AS n FROM mes_fault_history h
                         WHERE {w2} AND h.machine_id = ANY(%s) GROUP BY 1""", list(a2) + [list(fin)])
        cn = {r["cat"]: int(r["n"]) for r in cur.fetchall()}
        cur.execute("""SELECT DISTINCT fault_name FROM mes_fault_config WHERE machine_id = ANY(%s)
                        ORDER BY fault_name""", (list(fin),))
        faults = [r["fault_name"] for r in cur.fetchall()]
        conn.rollback()
    now = datetime.now()
    for r in rows:
        m = fin.get(r["machine_id"]) or {}
        r["line_name"], r["machine_name"] = m.get("line_name"), m.get("machine_name")
        t0, t1 = _fv_window(r["started_at"], r["ended_at"], now)
        first = _fv_footage_from(m.get("cam")) if m.get("cam") else None
        r["clip_from"], r["clip_to"] = t0.isoformat(timespec="seconds"), t1.isoformat(timespec="seconds")
        r["clip_s"] = round(max(0.0, (t1 - t0).total_seconds()), 1)
        r["video"] = bool(m.get("cam") and first and t1.timestamp() > first + 2 and r["clip_s"] >= 3)
        r["video_why"] = (None if r["video"] else "no camera" if not m.get("cam")
                          else "recording no longer kept" if (first is None or t1.timestamp() <= first + 2)
                          else "too new")
    lines = [{"id": m["line_id"], "line_name": m["line_name"]} for m in fin.values() if m["line_id"] in allowed]
    return {**empty, "rows": rows, "total": total, "lines": sorted(lines, key=lambda x: x["line_name"]),
            "categories": [{"key": c, "label": CAT_LABEL[c], "count": cn.get(c, 0)} for c in CAT_ORDER],
            "category": category if category in CAT_LABEL else None, "faults": faults}


@router.get("/final-videos/{fid}/video")
def final_fault_video(fid: int, token: Optional[str] = None, request: Request = None,
                      user_h=Depends(_user_opt_fv)):
    """The clip of one Seat Slider Final fault, cut by the CMS from that Final's camera recording
    (FV_PRE_S before it starts -> FV_POST_S after it clears, at most FV_MAX_S).  <video src> cannot send a header,
    so ?token= is accepted too (signature + live session checked)."""
    import requests
    user = user_h
    if not user and token:
        un = _user_tok_fv(token)
        u = _user_db_fv(un) if un else None
        user = dict(u) if u else None
    if not user:
        raise HTTPException(401, "Login required")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        fin = _ss_finals(cur)
        cur.execute("SELECT id, machine_id, line_id, started_at, ended_at FROM mes_fault_history WHERE id = %s",
                    (fid,))
        f = cur.fetchone()
        allowed = _hist_scope(cur, user) if f else set()
        conn.rollback()
    if not f or f["machine_id"] not in fin or f["line_id"] not in allowed:
        raise HTTPException(404, "Fault not found")
    cam = fin[f["machine_id"]].get("cam")
    if not cam:
        raise HTTPException(404, "No camera on this Final")
    t0, t1 = _fv_window(f["started_at"], f["ended_at"])
    if (t1 - t0).total_seconds() < 3:
        raise HTTPException(425, "The fault has just started; try again in a few seconds")
    first = _fv_footage_from(cam)
    if not first or t1.timestamp() <= first + 2:
        raise HTTPException(410, "The camera recording of this fault is no longer kept")
    fwd = {}
    rng = request.headers.get("range") if request is not None else None
    if rng:
        fwd["Range"] = rng
    try:
        r = requests.get(f"{_FV_CMS}/api/submachine/clip",
                         params={"camera_id": cam, "ts_start": t0.isoformat(), "ts_end": t1.isoformat()},
                         headers=fwd, timeout=60)
    except Exception as exc:
        raise HTTPException(502, f"Camera server unreachable: {str(exc)[:120]}")
    if r.status_code >= 400:
        code = r.status_code
        r.close()
        raise HTTPException(404 if code in (404, 416) else 502, "No video for this fault")
    hd = {h: r.headers[h] for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")
          if h in r.headers}
    hd.setdefault("Accept-Ranges", "bytes")
    hd["Cache-Control"] = "private, max-age=3600"
    print(f"[FAULT-VIDEO] fault={fid} cam={cam} {t0.isoformat(timespec='seconds')} -> "
          f"{t1.isoformat(timespec='seconds')} {r.status_code}", flush=True)
    return Response(content=r.content, status_code=r.status_code,
                    media_type=hd.get("Content-Type", "video/mp4"), headers=hd)


# ════════════════════════════════════════════════════════════════
# 2026-12-18 — Pareto drill-down (operator, photo of the Fault History Pareto: "jaise area sensor ki frequency, un
# timing par click kr hi uski summary aa jaye full breakup end level tk line wise etc sb").  One fault name, over the
# page's own filter and counting rule (_hist_query: ON >= FAULT_MIN_ON_S, no GAP unless picked): where it happens
# (zone / line / machine / bit), when (day by shift, hour of day, line x day), how long it stays on, and every
# occurrence.  drill_line / drill_machine narrow everything except the "where" table to one line / machine.
# ════════════════════════════════════════════════════════════════
FD_ROWS_MAX = 5000
FD_BUCKETS = [(0, 10, "5–10 s"), (10, 30, "10–30 s"), (30, 60, "30 s–1 min"), (60, 300, "1–5 min"),
              (300, 1800, "5–30 min"), (1800, None, "30 min +")]


@router.get("/history-detail")
def fault_history_detail(name: str = Query(..., min_length=1, max_length=300),
                         date_from: Optional[str] = None,
                         date_to:   Optional[str] = None,
                         zone_id:   Optional[int] = None,
                         line_id:   Optional[int] = None,
                         machine_id: Optional[int] = None,
                         shift:     Optional[str] = None,
                         state:     Optional[str] = None,
                         min_s:     Optional[float] = None,
                         category:  Optional[str] = None,
                         drill_line: Optional[int] = None,
                         drill_machine: Optional[int] = None,
                         rows_limit: int = Query(1000, ge=1, le=FD_ROWS_MAX),
                         user=Depends(get_current_user)):
    """Full breakup of ONE fault (exact name) over the Fault History filter."""
    dur = "COALESCE(h.duration_s, EXTRACT(EPOCH FROM (now() - h.started_at)))"
    sh_ok = "COALESCE(h.shift_name,'') <> '' AND upper(h.shift_name) NOT LIKE 'GAP%%'"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure_hist(cur)
        cur.execute("SET LOCAL statement_timeout = '20s'")
        w0, a0, allowed = _hist_query(cur, user, date_from, date_to, zone_id, line_id, machine_id,
                                      None, shift, state, min_s, category=category)
        out = {"name": name, "category": None, "category_label": None, "kpis": {}, "all_hits": 0,
               "where": [], "line_shifts": {}, "by_day": [], "by_shift": [], "by_hour": [], "line_day": {"lines": [], "days": [], "cells": {}},
               "durations": [], "rows": [], "rows_total": 0, "rows_limit": rows_limit,
               "drill_line": drill_line, "drill_machine": drill_machine, "min_on_s": max(FAULT_MIN_ON_S, AIR_MIN_S)}
        if w0 is None:
            conn.rollback()
            return out
        w0 += " AND h.fault_name = %s"
        a0 = list(a0) + [name]
        # where: zone / line / machine / bit, over the whole filter (no drill)
        cur.execute(f"""SELECT COALESCE(z.zone_name, h.zone_name) AS zone_name, h.line_id,
                               COALESCE(l.line_name, h.line_name) AS line_name, h.machine_id,
                               max(h.machine_name) AS machine_name, string_agg(DISTINCT h.address, ', ') AS address,
                               count(*) AS hits, count(*) FILTER (WHERE h.ended_at IS NULL) AS open,
                               count(DISTINCT h.record_date::text || '|' || h.shift_name) FILTER (WHERE {sh_ok}) AS shifts,
                               count(*) FILTER (WHERE {sh_ok}) AS shift_hits,
                               sum({dur}) AS on_s, avg({dur}) AS avg_s, max({dur}) AS max_s,
                               min(h.started_at) AS first_at, max(h.started_at) AS last_at
                          FROM mes_fault_history h
                          LEFT JOIN mes_lines l ON l.id = h.line_id
                          LEFT JOIN mes_zones z ON z.id = h.zone_id
                         WHERE {w0}
                         GROUP BY 1, 2, 3, 4
                         ORDER BY hits DESC, line_name, machine_name""", a0)
        where = [dict(r) for r in cur.fetchall()]
        all_hits = sum(int(r["hits"]) for r in where)
        for r in where:
            for k in ("hits", "open", "shifts", "shift_hits"):
                r[k] = int(r[k] or 0)
            for k in ("on_s", "avg_s", "max_s"):
                r[k] = round(float(r[k] or 0), 1)
            r["pct"] = round(100.0 * r["hits"] / all_hits, 1) if all_hits else 0.0
            r["per_shift"] = round(r["shift_hits"] / r["shifts"], 2) if r["shifts"] else None
        # each line's own shift figures (a line with several machines)
        cur.execute(f"""SELECT h.line_id,
                               count(DISTINCT h.record_date::text || '|' || h.shift_name) FILTER (WHERE {sh_ok}) AS shifts,
                               count(*) FILTER (WHERE {sh_ok}) AS shift_hits
                          FROM mes_fault_history h WHERE {w0} GROUP BY 1""", a0)
        line_sh = {}
        for r in cur.fetchall():
            n_sh, n_hits = int(r["shifts"] or 0), int(r["shift_hits"] or 0)
            line_sh[str(r["line_id"])] = {"shifts": n_sh, "per_shift": round(n_hits / n_sh, 2) if n_sh else None}
        # the drill: one line and / or one machine for everything below
        w, a = w0, list(a0)
        if drill_line:
            w += " AND h.line_id = %s";    a.append(int(drill_line))
        if drill_machine:
            w += " AND h.machine_id = %s"; a.append(int(drill_machine))
        cur.execute(f"""SELECT count(*) AS hits, count(*) FILTER (WHERE h.ended_at IS NULL) AS open,
                               count(DISTINCT h.line_id) AS lines, count(DISTINCT h.machine_id) AS machines,
                               count(DISTINCT h.record_date) AS days,
                               count(DISTINCT h.record_date::text || '|' || h.shift_name) FILTER (WHERE {sh_ok}) AS shifts,
                               count(*) FILTER (WHERE {sh_ok}) AS shift_hits,
                               sum({dur}) AS on_s, avg({dur}) AS avg_s, max({dur}) AS max_s,
                               percentile_cont(0.5) WITHIN GROUP (ORDER BY {dur}) AS median_s,
                               min(h.started_at) AS first_at, max(h.started_at) AS last_at,
                               min({cat_sql()}) AS cat
                          FROM mes_fault_history h WHERE {w}""", a)
        k = dict(cur.fetchone() or {})
        kp = {x: int(k.get(x) or 0) for x in ("hits", "open", "lines", "machines", "days", "shifts", "shift_hits")}
        kp.update({x: round(float(k.get(x) or 0), 1) for x in ("on_s", "avg_s", "max_s", "median_s")})
        kp["per_shift"] = round(kp["shift_hits"] / kp["shifts"], 2) if kp["shifts"] else None
        kp["per_day"] = round(kp["hits"] / kp["days"], 2) if kp["days"] else None
        kp["first_at"], kp["last_at"] = k.get("first_at"), k.get("last_at")
        cat = k.get("cat")
        # when: production day x shift
        cur.execute(f"""SELECT h.record_date AS d, COALESCE(NULLIF(upper(h.shift_name), ''), '?') AS sh,
                               count(*) AS n, sum({dur}) AS on_s
                          FROM mes_fault_history h WHERE {w} GROUP BY 1, 2 ORDER BY 1, 2""", a)
        days, shifts = {}, {}
        for r in cur.fetchall():
            ds = str(r["d"]) if r["d"] else ""
            e = days.setdefault(ds, {"date": ds, "hits": 0, "A": 0, "B": 0, "other": 0})
            n = int(r["n"])
            e["hits"] += n
            e["A" if r["sh"] == "A" else "B" if r["sh"] == "B" else "other"] += n
            s = shifts.setdefault(r["sh"], {"shift": r["sh"], "hits": 0, "on_s": 0.0})
            s["hits"] += n
            s["on_s"] = round(s["on_s"] + float(r["on_s"] or 0), 1)
        # hour of the day (local time), shown in production order 08 -> 07
        cur.execute(f"""SELECT EXTRACT(HOUR FROM h.started_at)::int AS hr, count(*) AS n
                          FROM mes_fault_history h WHERE {w} GROUP BY 1""", a)
        hrs = {int(r["hr"]): int(r["n"]) for r in cur.fetchall()}
        by_hour = [{"h": (8 + i) % 24, "hits": hrs.get((8 + i) % 24, 0)} for i in range(24)]
        # line x production day
        cur.execute(f"""SELECT h.line_id, COALESCE(max(l.line_name), max(h.line_name)) AS line_name,
                               h.record_date AS d, count(*) AS n
                          FROM mes_fault_history h LEFT JOIN mes_lines l ON l.id = h.line_id
                         WHERE {w} GROUP BY h.line_id, h.record_date""", a)
        ld_cells, ld_lines, ld_days = {}, {}, set()
        for r in cur.fetchall():
            ds = str(r["d"]) if r["d"] else ""
            ld_days.add(ds)
            ln = ld_lines.setdefault(r["line_id"], {"line_id": r["line_id"], "line_name": r["line_name"], "hits": 0})
            ln["hits"] += int(r["n"])
            ld_cells.setdefault(str(r["line_id"]), {})[ds] = int(r["n"])
        # how long it stays on
        parts = []
        for i, (lo, hi, _lbl) in enumerate(FD_BUCKETS):
            parts.append(f"count(*) FILTER (WHERE {dur} >= {lo}" + (f" AND {dur} < {hi})" if hi else ")") + f" AS b{i}")
        cur.execute(f"SELECT {', '.join(parts)} FROM mes_fault_history h WHERE {w}", a)
        _b = cur.fetchone() or {}
        bk = [_b.get(f"b{i}") or 0 for i in range(len(FD_BUCKETS))]
        durations = [{"label": lbl, "lo": lo, "hi": hi, "hits": int(n or 0)} for (lo, hi, lbl), n in zip(FD_BUCKETS, bk)]
        # every occurrence, newest first
        cur.execute(f"""SELECT h.id, h.started_at, h.ended_at, {dur} AS dur_s, h.record_date, h.shift_name,
                               h.line_id, COALESCE(l.line_name, h.line_name) AS line_name, h.machine_id,
                               h.machine_name, h.address, COALESCE(z.zone_name, h.zone_name) AS zone_name
                          FROM mes_fault_history h
                          LEFT JOIN mes_lines l ON l.id = h.line_id
                          LEFT JOIN mes_zones z ON z.id = h.zone_id
                         WHERE {w} ORDER BY h.started_at DESC LIMIT %s""", a + [rows_limit])
        rows = [dict(r) for r in cur.fetchall()]
        fin = _ss_finals(cur)
        conn.rollback()
    # a Seat Slider Final occurrence can be played (the Final Fault Videos clip) while its recording is kept
    now = datetime.now()
    for r in rows:
        r["dur_s"] = round(float(r["dur_s"] or 0), 1)
        m = fin.get(r["machine_id"])
        r["video"] = False
        if m and m.get("cam"):
            t0, t1 = _fv_window(r["started_at"], r["ended_at"], now)
            first = _fv_footage_from(m["cam"])
            r["video"] = bool(first and t1.timestamp() > first + 2 and (t1 - t0).total_seconds() >= 3)
            if r["video"]:
                r["clip_from"], r["clip_to"] = t0.isoformat(timespec="seconds"), t1.isoformat(timespec="seconds")
                r["clip_s"] = round((t1 - t0).total_seconds(), 1)
    out.update({"category": cat, "category_label": CAT_LABEL.get(cat), "kpis": kp, "all_hits": all_hits,
                "where": where, "line_shifts": line_sh, "by_day": sorted(days.values(), key=lambda x: x["date"]),
                "by_shift": sorted(shifts.values(), key=lambda x: x["shift"]), "by_hour": by_hour,
                "line_day": {"lines": sorted(ld_lines.values(), key=lambda x: (-x["hits"], x["line_name"] or "")),
                             "days": sorted(ld_days), "cells": ld_cells},
                "durations": durations, "rows": rows, "rows_total": kp["hits"]})
    return out

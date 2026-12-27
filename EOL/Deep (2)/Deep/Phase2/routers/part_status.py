"""
Quality → Part Status  (2026-12-04)

Operator: "ek tab bana de jisme part code daal ke part ka status check kiya ja sake ki wo NG hai ya
OK ya Red Bin locked ya load cell NG".  One part code in, one verdict out, the way the Final
collector decides it (collector_engine._sa_ng_signal_final / _redbin_block_final):
  * Red Bin portal lock (redbin."PartLock", status LOCKED)  -> the Final rejects it (Red Bin bit, L240)
  * the LATEST Semi-Auto verdict wins: NG -> the Final rejects it (L230); a re-test OK clears it
Plus what happened at the Final: the reject signals MES sent and the counts saved with this code.

Read-only.  Every lookup is by part code on an indexed column (quality log, Semi-Auto data log,
Red Bin restriction log, PartLock), and the line ct_logs (no part-code index) are read only from
a few days on (record_date index), so one check costs milliseconds — unlike /api/lines/part-trace,
which scans the whole sub-machine cycle log.
"""
import re
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user
from database import get_conn, dict_cursor
from routers.redbin_lock import _redbin_conn, _ist

router = APIRouter(prefix="/api/quality/part-status", tags=["part-status"])

_CODE_OK = re.compile(r"^[0-9A-Z][0-9A-Z._/-]{2,79}$")
# 00092D61204-1249411081062 -> D/N shift letter, then Y MM DD of manufacture (6 12 04 = 04-12-2026)
_CODE_DAY = re.compile(r"^\d{5}[A-Z](\d)(\d{2})(\d{2})-")
_PAIR_S = 120          # a Semi-Auto verdict and its load capture are written within seconds
_MAX_BACK_DAYS = 60    # Final counts: never read further back than this
# Lines whose Final count is often saved with the PREVIOUS part's code (the count-path code reader
# lags one part; the reject check itself uses the fetch-window code and is right) — 2-Dec finding.
_CODE_LAG_LINES = {13, 15, 19}      # YJC_SS, Y17_SS, YMC_SS


def _code_day(code):
    m = _CODE_DAY.match(code)
    if not m:
        return None
    try:
        return date(2020 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _s(ts):
    return ts.strftime("%Y-%m-%d %H:%M:%S") if ts else None


@router.get("")
def part_status(code: str = Query(..., min_length=3, max_length=100),
                user=Depends(get_current_user)):
    pc = re.sub(r"\s+", "", code).upper()
    if not _CODE_OK.match(pc):
        raise HTTPException(400, "Not a valid part code")
    codes = [pc, pc + ":"]          # some readers leave a trailing ':' on the code

    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL statement_timeout = '8s'")

        # 1) Semi-Auto verdicts + Final load-cell (L230) reject signals
        cur.execute("""
            SELECT ts, station, result, line_id, line_name, plc_id, machine_name, shift_name,
                   bit_address, bit_written
              FROM mes_sa_fi_quality_log
             WHERE part_code = ANY(%s)
             ORDER BY ts LIMIT 300""", (codes,))
        quality = [dict(r) for r in cur.fetchall()]

        # 2) Semi-Auto load-cell captures (the readings)
        cur.execute("""
            SELECT d.ts_server, d.ts_plc, d.sub_plc_id, d.line_id, p.machine_name, d.data_values
              FROM mes_submachine_data_log d
              LEFT JOIN mes_plc_configs p ON p.id = d.sub_plc_id
             WHERE d.part_code = ANY(%s)
             ORDER BY d.ts_server LIMIT 300""", (codes,))
        loads = [dict(r) for r in cur.fetchall()]

        # 3) Red Bin rejects sent at the Final
        cur.execute("""
            SELECT ts, line_id, line_name, machine_name, red_bin_number, record_status,
                   bit_address, bit_written
              FROM mes_redbin_final_block
             WHERE part_code = ANY(%s)
             ORDER BY ts LIMIT 500""", (codes,))
        blocks = [dict(r) for r in cur.fetchall()]

        # 4) Final counts saved with this code (each line's ct_log, from a few days back only)
        seen = [q["ts"].date() for q in quality if q.get("ts")] \
             + [l["ts_server"].date() for l in loads if l.get("ts_server")] \
             + [b["ts"].date() for b in blocks if b.get("ts")]
        today = date.today()
        cday = _code_day(pc)
        starts = [d for d in seen + ([cday] if cday else []) if d and d <= today]
        d0 = (min(starts) if starts else today - timedelta(days=3)) - timedelta(days=1)
        d0 = max(d0, today - timedelta(days=_MAX_BACK_DAYS))
        finals = []
        cur.execute("SELECT id, line_name, db_table_name FROM mes_lines "
                    "WHERE db_table_name IS NOT NULL AND db_table_name <> '' ORDER BY id")
        done = set()
        for ln in cur.fetchall():
            tbl = ln["db_table_name"] + "_ct_log"
            if tbl in done or not re.match(r"^[a-z0-9_]+$", tbl):
                continue
            done.add(tbl)
            cur.execute("SELECT to_regclass(%s) AS e", (tbl,))
            if not cur.fetchone()["e"]:
                continue
            cur.execute("SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = %s AND column_name = 'is_ng'", (tbl,))
            ngcol = "is_ng" if cur.fetchone() else "FALSE AS is_ng"
            cur.execute(f"""
                SELECT ts, shift_name, {ngcol}
                  FROM {tbl}
                 WHERE record_date >= %s AND part_code = ANY(%s)
                 ORDER BY ts LIMIT 50""", (d0, codes))
            for r in cur.fetchall():
                finals.append({"ts": _s(r["ts"]), "line_id": ln["id"], "line_name": ln["line_name"],
                               "shift_name": r["shift_name"], "is_ng": bool(r["is_ng"])})
        finals.sort(key=lambda r: r["ts"] or "")

    # 5) Red Bin portal (its own read-only connection; the page still answers if it is down)
    locks, lock_error = [], None
    try:
        rc = _redbin_conn()
        try:
            rcur = rc.cursor()
            rcur.execute("SELECT column_name FROM information_schema.columns "
                         " WHERE table_schema='public' AND table_name='PartLock'")
            cols = {r[0] for r in rcur.fetchall()}
            has_unl = {"unlockedAt", "unlockedByName"} <= cols
            rcur.execute(
                'SELECT status, "redBinNumber", "recordStatus", "zoneName", "lineName", "partName", '
                '"lockedAt", "lockedByName"'
                + (', "unlockedAt", "unlockedByName"' if has_unl else '')
                + ' FROM "PartLock" WHERE "partCode" = ANY(%s) ORDER BY "lockedAt" DESC', (codes,))
            for r in rcur.fetchall():
                locks.append({"status": r[0], "red_bin_number": r[1], "record_status": r[2],
                              "zone": r[3], "line": r[4], "part_name": r[5],
                              "locked_at": _ist(r[6]), "locked_by": r[7],
                              "unlocked_at": _ist(r[8]) if has_unl else None,
                              "unlocked_by": r[9] if has_unl else None})
        finally:
            rc.close()
    except Exception as e:                       # noqa: BLE001
        lock_error = f"Red Bin portal not reachable: {e}"

    # ---- shape the answer ------------------------------------------------------------------
    # Semi-Auto tests, each paired with its own load capture (same machine, written within seconds)
    used = set()
    semi = []
    for q in quality:
        if q["station"] != "SEMI":
            continue
        best, gap = None, None
        for i, l in enumerate(loads):
            if i in used or l["sub_plc_id"] != q["plc_id"] or not l.get("ts_server") or not q.get("ts"):
                continue
            g = abs((l["ts_server"] - q["ts"]).total_seconds())
            if g <= _PAIR_S and (gap is None or g < gap):
                best, gap = i, g
        if best is not None:
            used.add(best)
        semi.append({"ts": _s(q["ts"]), "line_name": q["line_name"], "machine_name": q["machine_name"],
                     "shift_name": q["shift_name"], "result": q["result"],
                     "readings": loads[best]["data_values"] if best is not None else None})
    extra_loads = [{"ts": _s(l["ts_server"]), "machine_name": l["machine_name"],
                    "readings": l["data_values"]} for i, l in enumerate(loads) if i not in used]

    events = []
    for q in quality:
        if q["station"] == "FINAL":
            events.append({"ts": _s(q["ts"]), "line_name": q["line_name"], "kind": "LOADCELL_REJECT",
                           "bit": q["bit_address"] or "L230", "sent": bool(q["bit_written"])})
    for b in blocks:
        events.append({"ts": _s(b["ts"]), "line_name": b["line_name"], "kind": "REDBIN_REJECT",
                       "bit": b["bit_address"], "sent": bool(b["bit_written"])})
    for f in finals:
        events.append({"ts": f["ts"], "line_name": f["line_name"], "kind": "COUNT",
                       "result": "NG" if f["is_ng"] else "OK",
                       "code_may_lag": f["line_id"] in _CODE_LAG_LINES})
    events.sort(key=lambda e: e["ts"] or "")

    graded = [s for s in semi if s["result"] in ("OK", "NG")]
    last = graded[-1] if graded else None
    lock = next((l for l in locks if l["status"] == "LOCKED"), None) or (locks[0] if locks else None)
    found = bool(quality or loads or blocks or finals or locks)
    if lock and lock["status"] == "LOCKED":
        verdict = "REDBIN_LOCKED"
    elif last and last["result"] == "NG":
        verdict = "SEMI_NG"
    elif last:
        verdict = "OK"
    elif found:
        verdict = "NO_SEMI"
    else:
        verdict = "NOT_FOUND"

    return {
        "part_code": pc,
        "verdict": verdict,
        "last_semi": last,
        "semi_had_ng": any(s["result"] == "NG" for s in graded),
        "lock": lock,
        "lock_error": lock_error,
        "semi": semi,
        "extra_loads": extra_loads,
        "events": events,
        "last_count": next((e for e in reversed(events) if e["kind"] == "COUNT"), None),
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

"""
routers/robot_teach.py — Robot Teach Log (2026-12-12).

Operator: the Recliner MAG robot PLCs count teach-mode entries in a data register (D6003 next to OK/NG D6001/D6002,
D7003 next to D7001/D7002, D6005 / D7005 on the 2-station Round Rec; reset by L110).  Each entry needs a biometric
punch on the machine's eSSL terminal (wired to the PLC).  "Jb koi count badhega to uss time ke aaspaas kiska biometric
lga hai wo record hoga as teaching person."

  * The collector reads the register (collector_engine._teach_poll, registers in mes_robot_teach_cfg) and writes a row
    per rise to mes_robot_teach_event (kind 'teach'; 'start' = a rise found when the collector started).
  * Punches: Maintenance_DX `essl_punch` in maintenance_db (READ-ONLY here), terminal -> machine by essl_machine_map.
    The teaching person = the last punch on that machine's terminal from WINDOW_BEFORE_S before the rise to
    WINDOW_AFTER_S after it.  A terminal whose clock is off (received_at - punch_time, median of 7 days, > 60 s) is
    corrected by that offset.
  * Names: mes_biometric_pin (PIN -> name, Standard Data -> Biometric PINs), else the name stored on the terminal.

  GET /api/robot-teach/log?date_from&date_to&line_id&machine_no   rows + matched person
  DELETE /api/robot-teach/log/{id}                                (14-Dec) admin, the delete password; kept in
                                                                  mes_deleted_items (restorable)
  GET /api/robot-teach/machines                                   the robot cells: register, current count, terminal
  GET /api/robot-teach/pins                                       PINs seen on the robot terminals + names
  PUT /api/robot-teach/pins  {items: [{pin, name}]}               admin + Standard Data unlocked; every change logged
  GET / PUT /api/standard-data/biometric-pins                     the same (Standard Data -> Biometric PINs tab)
"""
from __future__ import annotations

import re
import statistics
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from routers.page_lock import require_unlock

router = APIRouter(prefix="/api/robot-teach", tags=["robot-teach"])
# the PIN list is edited on Standard Data, whose unlock header is sent to /api/standard-data/... only
std_router = APIRouter(prefix="/api/standard-data", tags=["standard-data"])
_STD_LOCK = require_unlock("standard-data")
IST = ZoneInfo("Asia/Kolkata")
WINDOW_BEFORE_S = 600
WINDOW_AFTER_S = 60
OFFSET_MIN_S = 60
ONLINE_S = 40
_PIN_RE = re.compile(r"^[0-9A-Za-z]{1,20}$")


def _exists(cur, t: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (t,))
    return bool((cur.fetchone() or {}).get("ok"))


def _maint():
    """Read-only connection to maintenance_db (None if it cannot be reached)."""
    try:
        from routers.andon import _MAINT_DSN
        c = psycopg2.connect(**_MAINT_DSN, application_name="mes-robot-teach")
        c.set_session(readonly=True, autocommit=True)
        return c
    except Exception as e:
        print(f"[ROBOT-TEACH] maintenance_db not reachable: {str(e)[:120]}", flush=True)
        return None


def _allowed(user) -> Optional[set]:
    try:
        from routers.cb_history import _allowed_lines
        return _allowed_lines(user)
    except Exception:
        return None


def _local(ts) -> datetime:
    if ts is None:
        return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(IST).replace(tzinfo=None)
    return ts


def _dt(d: str, end: bool = False) -> datetime:
    try:
        x = date.fromisoformat(d)
    except Exception:
        raise HTTPException(400, "Dates must be YYYY-MM-DD")
    return datetime.combine(x + timedelta(days=1) if end else x, datetime.min.time())


def _pin_names(cur) -> dict:
    if not _exists(cur, "mes_biometric_pin"):
        return {}
    cur.execute("SELECT pin, name FROM mes_biometric_pin")
    return {str(r["pin"]): r["name"] for r in cur.fetchall()}


def _terminals(mc) -> dict:
    """machine_no -> {sn, online, ip, last_seen}  (Maintenance_DX connections)."""
    out = {}
    if mc is None:
        return out
    k = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    k.execute("""SELECT m.machine_no, m.essl_sn, d.ip, d.last_seen,
                        EXTRACT(EPOCH FROM (NOW() - d.last_seen))::int AS age
                   FROM essl_machine_map m LEFT JOIN essl_device d ON d.sn = m.essl_sn
                  WHERE m.essl_sn IS NOT NULL AND m.essl_sn <> ''""")
    for r in k.fetchall():
        out[str(r["machine_no"]).upper()] = {"sn": r["essl_sn"], "ip": r["ip"],
                                             "online": r["age"] is not None and r["age"] <= ONLINE_S,
                                             "last_seen": r["last_seen"].isoformat(timespec="seconds") if r["last_seen"] else None}
    return out


def _offsets(mc, sns: list) -> dict:
    """sn -> seconds to add to the terminal's punch_time (its clock is behind), when the gap is > OFFSET_MIN_S."""
    if mc is None or not sns:
        return {}
    k = mc.cursor()
    k.execute("""SELECT sn, EXTRACT(EPOCH FROM (received_at - punch_time)) FROM essl_punch
                  WHERE sn = ANY(%s) AND received_at IS NOT NULL AND punch_time > NOW() - INTERVAL '7 days'""", (sns,))
    by = {}
    for sn, lag in k.fetchall():
        if lag is not None:
            by.setdefault(sn, []).append(float(lag))
    out = {}
    for sn, xs in by.items():
        m = statistics.median(xs)
        if abs(m) > OFFSET_MIN_S:
            out[sn] = m
    return out


@router.get("/machines")
def machines(user=Depends(get_current_user)):
    allowed = _allowed(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_robot_teach_cfg"):
            conn.rollback()
            return {"machines": [], "ready": False}
        cur.execute("""SELECT t.plc_id, t.teach_register, t.enabled, p.machine_no, p.machine_name, p.line_id, l.line_name,
                              s.last_value, s.updated_at
                         FROM mes_robot_teach_cfg t JOIN mes_plc_configs p ON p.id = t.plc_id
                         JOIN mes_lines l ON l.id = p.line_id
                         LEFT JOIN mes_robot_teach_state s ON s.plc_id = t.plc_id
                        ORDER BY l.line_name, p.machine_no""")
        rows = [r for r in cur.fetchall() if allowed is None or int(r["line_id"]) in allowed]
        conn.rollback()
    mc = _maint()
    try:
        term = _terminals(mc)
    finally:
        if mc is not None:
            mc.close()
    out = []
    for r in rows:
        tm = term.get(str(r["machine_no"] or "").upper()) or {}
        out.append({"plc_id": r["plc_id"], "machine_no": r["machine_no"], "machine_name": r["machine_name"],
                    "line_id": r["line_id"], "line_name": r["line_name"], "register": r["teach_register"],
                    "enabled": r["enabled"], "count": r["last_value"],
                    "count_at": r["updated_at"].isoformat(timespec="seconds") if r["updated_at"] else None,
                    "terminal": tm.get("sn"), "terminal_online": bool(tm.get("online")), "terminal_seen": tm.get("last_seen")})
    return {"machines": out, "ready": True}


@router.get("/log")
def log(date_from: str = Query(...), date_to: str = Query(...), line_id: Optional[int] = Query(None),
        machine_no: Optional[str] = Query(None), user=Depends(get_current_user)):
    a, b = _dt(date_from), _dt(date_to, end=True)
    if b <= a or (b - a).days > 93:
        raise HTTPException(400, "Pick a range of up to 3 months")
    allowed = _allowed(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur, "mes_robot_teach_event"):
            conn.rollback()
            return {"rows": [], "ready": False, "window": {"before_s": WINDOW_BEFORE_S, "after_s": WINDOW_AFTER_S}}
        sql = """SELECT e.*, l.line_name FROM mes_robot_teach_event e LEFT JOIN mes_lines l ON l.id = e.line_id
                  WHERE e.ts >= %s AND e.ts < %s"""
        args = [a.replace(tzinfo=IST), b.replace(tzinfo=IST)]
        if line_id:
            sql += " AND e.line_id = %s"; args.append(line_id)
        if machine_no:
            sql += " AND upper(e.machine_no) = upper(%s)"; args.append(machine_no)
        cur.execute(sql + " ORDER BY e.ts DESC LIMIT 5000", args)
        evs = [r for r in cur.fetchall() if allowed is None or r["line_id"] is None or int(r["line_id"]) in allowed]
        names = _pin_names(cur)
        conn.rollback()
    mc = _maint()
    punches, devnames, anyname, term, offs = {}, {}, {}, {}, {}
    try:
        term = _terminals(mc)
        sns = sorted({term[str(e["machine_no"] or "").upper()]["sn"] for e in evs if str(e["machine_no"] or "").upper() in term})
        if mc is not None and sns and evs:
            offs = _offsets(mc, sns)
            lo = min(_local(e["ts"]) for e in evs) - timedelta(seconds=WINDOW_BEFORE_S + 3600)
            hi = max(_local(e["ts"]) for e in evs) + timedelta(seconds=WINDOW_AFTER_S + 3600)
            k = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            k.execute("""SELECT sn, pin, punch_time, received_at FROM essl_punch
                          WHERE sn = ANY(%s) AND punch_time BETWEEN %s AND %s ORDER BY punch_time""", (sns, lo, hi))
            for r in k.fetchall():
                t = r["punch_time"] + timedelta(seconds=offs.get(r["sn"], 0.0))
                punches.setdefault(r["sn"], []).append((t, str(r["pin"] or "").strip(), r["punch_time"]))
            k.execute("SELECT sn, pin, name FROM essl_user WHERE COALESCE(name, '') <> ''")
            for r in k.fetchall():
                devnames[(r["sn"], str(r["pin"]))] = r["name"]
                anyname.setdefault(str(r["pin"]), r["name"])      # the name another terminal has for that PIN
    except Exception as e:
        print(f"[ROBOT-TEACH] punch match failed: {str(e)[:160]}", flush=True)
    finally:
        if mc is not None:
            mc.close()
    rows = []
    for e in evs:
        ts = _local(e["ts"])
        tm = term.get(str(e["machine_no"] or "").upper()) or {}
        sn = tm.get("sn")
        best = None
        for t, pin, raw in punches.get(sn, []):
            if ts - timedelta(seconds=WINDOW_BEFORE_S) <= t <= ts + timedelta(seconds=WINDOW_AFTER_S):
                best = (t, pin, raw)          # punches are in time order: the last one in the window wins
        person = None
        if best:
            t, pin, raw = best
            nm = names.get(pin) or devnames.get((sn, pin)) or anyname.get(pin) or ""
            person = {"pin": pin, "name": nm, "punch_at": t.isoformat(timespec="seconds"),
                      "gap_s": int((ts - t).total_seconds()), "clock_fixed": sn in offs,
                      "name_from": "mes" if pin in names else ("terminal" if nm else None)}
        rows.append({"id": e["id"], "ts": ts.isoformat(timespec="seconds"), "line_id": e["line_id"], "line_name": e["line_name"],
                     "machine_no": e["machine_no"], "machine_name": e["machine_name"], "register": e["teach_register"],
                     "count_before": e["count_before"], "count_after": e["count_after"], "delta": e["delta"], "kind": e["kind"],
                     "terminal": sn, "terminal_online": bool(tm.get("online")), "person": person})
    return {"rows": rows, "ready": True, "window": {"before_s": WINDOW_BEFORE_S, "after_s": WINDOW_AFTER_S},
            "maint_db": mc is not None}


@router.get("/pins")
@std_router.get("/biometric-pins")
def pins(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        names = {}
        if _exists(cur, "mes_biometric_pin"):
            cur.execute("SELECT pin, name, updated_by, updated_at FROM mes_biometric_pin")
            names = {str(r["pin"]): r for r in cur.fetchall()}
        conn.rollback()
    mc = _maint()
    seen = {}
    try:
        if mc is not None:
            k = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            k.execute("""SELECT p.pin, count(*) AS n, max(p.punch_time) AS last,
                                string_agg(DISTINCT m.machine_no, ', ' ORDER BY m.machine_no) AS machines,
                                max(NULLIF(u.name, '')) AS dev_name
                           FROM essl_punch p
                           JOIN essl_machine_map m ON m.essl_sn = p.sn
                           LEFT JOIN essl_user u ON u.sn = p.sn AND u.pin = p.pin
                          WHERE upper(m.zone) LIKE 'REC%%' AND p.punch_time > NOW() - INTERVAL '120 days'
                          GROUP BY p.pin""")
            for r in k.fetchall():
                seen[str(r["pin"])] = r
    except Exception as e:
        print(f"[ROBOT-TEACH] pins read failed: {str(e)[:160]}", flush=True)
    finally:
        if mc is not None:
            mc.close()
    out = []
    for pin in sorted(set(seen) | set(names), key=lambda x: (len(x), x)):
        s, n = seen.get(pin) or {}, names.get(pin) or {}
        out.append({"pin": pin, "name": n.get("name") or "", "terminal_name": s.get("dev_name") or "",
                    "punches": int(s.get("n") or 0), "last": s["last"].isoformat(timespec="seconds") if s.get("last") else None,
                    "machines": s.get("machines") or "", "updated_by": n.get("updated_by"),
                    "updated_at": n["updated_at"].isoformat(timespec="seconds") if n.get("updated_at") else None})
    return {"pins": out, "maint_db": mc is not None}


class PinItem(BaseModel):
    pin: str
    name: Optional[str] = None


class PinsIn(BaseModel):
    items: list[PinItem] = []


@router.put("/pins")
@std_router.put("/biometric-pins")
def save_pins(body: PinsIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    if len(body.items) > 500:
        raise HTTPException(400, "Too many PINs")
    items = []
    for it in body.items:
        pin = str(it.pin or "").strip()
        if not _PIN_RE.match(pin):
            raise HTTPException(400, f"PIN '{pin[:20]}': letters and digits only (up to 20)")
        nm = re.sub(r"\s+", " ", str(it.name or "")).strip().upper()
        if len(nm) > 60:
            raise HTTPException(400, f"PIN {pin}: name up to 60 characters")
        items.append((pin, nm))
    if len({p for p, _ in items}) != len(items):
        raise HTTPException(400, "A PIN is sent twice")
    who = (user or {}).get("username")
    changed = 0
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        if not _exists(cur, "mes_biometric_pin"):
            raise HTTPException(503, "The PIN list becomes active after the update is installed")
        cur.execute("SELECT pin, name FROM mes_biometric_pin WHERE pin = ANY(%s) FOR UPDATE", ([p for p, _ in items],))
        old = {r["pin"]: r["name"] for r in cur.fetchall()}
        for pin, nm in items:
            o = old.get(pin)
            if (o or "") == nm:
                continue
            if nm:
                cur.execute("""INSERT INTO mes_biometric_pin (pin, name, updated_by, updated_at) VALUES (%s, %s, %s, now())
                               ON CONFLICT (pin) DO UPDATE SET name = EXCLUDED.name, updated_by = EXCLUDED.updated_by,
                                                              updated_at = now()""", (pin, nm, who))
            else:
                cur.execute("DELETE FROM mes_biometric_pin WHERE pin = %s", (pin,))
            cur.execute("INSERT INTO mes_biometric_pin_log (pin, old_name, new_name, by_user) VALUES (%s, %s, %s, %s)",
                        (pin, o, nm or None, who))
            changed += 1
        conn.commit()
    return {"ok": True, "changed": changed}


@router.delete("/log/{eid}")
def delete_log(eid: int, admin=Depends(require_admin)):
    """2026-12-14 (operator: "historical data page par sabhi tabs me delete ka button"): one teach entry.
    The collector keeps its own last count (mes_robot_teach_state), so a deleted entry is not raised again."""
    from routers import delete_guard as dg
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_robot_teach_event WHERE id = %s FOR UPDATE", (eid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "Teach entry not found")
        bid = dg.trash(cur, "robot-teach", {"id": eid}, dict(r), admin.get("username"), skip_autosave=False)
        cur.execute("DELETE FROM mes_robot_teach_event WHERE id = %s", (eid,))
        conn.commit()
    print(f"[ROBOT-TEACH] {admin.get('username')} deleted teach entry {eid} ({r.get('machine_no')} {r.get('ts')}) "
          f"(backup {bid})", flush=True)
    return {"ok": True, "backup_id": bid}


@router.delete("/log")
def delete_logs(ids: str = Query(..., max_length=6000), admin=Depends(require_admin)):
    """2026-12-14 (operator: Delete all): the teach entries the tab shows (ids), each kept in mes_deleted_items."""
    from routers import delete_guard as dg
    try:
        ids = sorted({int(x) for x in str(ids or "").split(",") if x.strip()})
    except ValueError:
        raise HTTPException(400, "ids must be numbers separated by commas")
    if not ids or len(ids) > 500:
        raise HTTPException(400, "give 1 to 500 ids")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_robot_teach_event WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (ids,))
        rows = [dict(x) for x in cur.fetchall()]
        if not rows:
            raise HTTPException(404, "Teach entry not found")
        for r in rows:
            dg.trash(cur, "robot-teach", {"id": r["id"]}, r, admin.get("username"), skip_autosave=False)
        cur.execute("DELETE FROM mes_robot_teach_event WHERE id = ANY(%s)", ([r["id"] for r in rows],))
        conn.commit()
    print(f"[ROBOT-TEACH] {admin.get('username')} deleted {len(rows)} teach entries (Delete all)", flush=True)
    return {"ok": True, "deleted": len(rows)}

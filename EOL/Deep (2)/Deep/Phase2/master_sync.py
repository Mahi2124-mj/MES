"""
master_sync.py
==============
Keeps MES zones / lines / machines on the maintenance machine master
(maintenance_db.maintenance_machines) — operator, 16-Nov-2026: "baki sab
machine master ke hisab se kar de" (everything follows the master), except the
Loop Pipe Karakuri stations, which stay exactly as they are.

Runs every 15 min in the background leader (main.py), and on demand:
GET /api/machines/master/sync (preview) · POST /api/machines/master/sync (run).

What it changes (each change logged in mes_master_rename_log, run "sync_<ts>",
undoable like the 16-Nov rename):
  machines  name = "MASTER_NAME (MACHINE_NO)" [+ station tag]
            a machine_no that left the master is re-matched by PLC IP when
            exactly one master machine of the same line has that IP and no
            other MES machine uses its number
  lines     line_name = the master line its machines belong to (exactly one)
  zones     zone_name = the master zone of all its lines (exactly one, and no
            other MES zone already has that name)
  copies    mes_processes.process_name (Shift Allocation columns linked to a machine),
            mes_weld_master (machine_name, zone), mes_fault_config.machine_name,
            mes_station_py.zone_name, and the Camera CMS bindings file names
What it only REPORTS (needs a person): a line whose master zone is another MES
zone (moving changes its shifts / breaks / escalation), a master zone with no
MES zone, a machine_no that left the master with no unique IP match.
Never touched: inactive lines, machines without a machine_no, and machines with
station tag KARAKURI.
Also (16-Nov-2026, "sab me zone, line, machine_no"): every pass makes sure each
active line's own tables (<t>_ct_log, <t>_ct_log_trial, <t>) carry zone_name /
line_name / machine_no and the trg_fill_identity insert trigger — a collector
creates a new line's _ct_log without them.
"""
import json
import os
import tempfile
import threading
import time
from datetime import datetime

from psycopg2 import sql

from database import get_conn, dict_cursor
import maint_master

SKIP_TAGS = {"KARAKURI"}            # operator 16-Nov: "karakuri ko rehne de jaise hai"
INTERVAL_S = 15 * 60
CMS_BINDINGS = ("/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/"
                "New folder (2)/New folder (2)/backend/camera_config_bindings.json")

_last = {"at": None, "result": None}
_run_lock = threading.Lock()


def _plan(cur):
    """(changes, notes): changes = [(table, row_id, column, old, new)] in apply order."""
    master = maint_master.rows()               # raises 503 when maintenance_db is down
    by_no = {r["machine_no"]: r for r in master if r["machine_no"]}
    changes, notes = [], []
    cur.execute("""SELECT p.id, p.line_id, p.machine_name, NULLIF(TRIM(p.machine_no), '') AS machine_no,
                          COALESCE(p.station_tag, '') AS station_tag, NULLIF(TRIM(p.plc_ip), '') AS plc_ip,
                          l.line_name, l.is_active
                     FROM mes_plc_configs p JOIN mes_lines l ON l.id = p.line_id
                    ORDER BY p.line_id, p.id""")
    P = cur.fetchall()
    used = {p["machine_no"] for p in P if p["machine_no"]}
    new_no = {}
    for p in P:
        if not p["is_active"] or not p["machine_no"] or p["station_tag"].upper() in SKIP_TAGS:
            continue
        no, m = p["machine_no"], by_no.get(p["machine_no"])
        if not m:
            # the number left the master: unique IP match on the same master line
            lines = {by_no[q["machine_no"]]["line_name"] for q in P
                     if q["line_id"] == p["line_id"] and q["machine_no"] in by_no}
            cand = [r for r in master if p["plc_ip"] and r["ip"] == p["plc_ip"]
                    and (not lines or r["line_name"] in lines) and r["machine_no"] not in used]
            if len(cand) == 1:
                m = cand[0]
                new_no[p["id"]] = m["machine_no"]
                used.add(m["machine_no"])
                changes.append(("mes_plc_configs", p["id"], "machine_no", no, m["machine_no"]))
                no = m["machine_no"]
            else:
                notes.append(f"machine {p['id']} {p['machine_name']}: machine no. {no} is no longer in the "
                             f"maintenance master and has no unique IP match — left as it is")
                continue
        name = maint_master.display_name(m["machine_name"], no, p["station_tag"] or None)
        if name != p["machine_name"]:
            changes.append(("mes_plc_configs", p["id"], "machine_name", p["machine_name"], name))
    # Shift Allocation columns linked to a machine mirror its name (the seeder in
    # routers/manpower.py does the same when the page is opened; this keeps PEFF
    # and the Control Board sheets current without waiting for that).
    expected = {p["id"]: p["machine_name"] for p in P}
    for t, rid, col, old, new in changes:
        if t == "mes_plc_configs" and col == "machine_name":
            expected[rid] = new
    skip = {p["id"] for p in P if p["station_tag"].upper() in SKIP_TAGS}
    cur.execute("""SELECT p.id, p.plc_config_id, p.process_name FROM mes_processes p
                     JOIN mes_lines l ON l.id = p.line_id
                    WHERE p.plc_config_id IS NOT NULL AND l.is_active ORDER BY p.id""")
    for r in cur.fetchall():
        exp = (expected.get(r["plc_config_id"]) or "").strip()[:120]
        if exp and r["plc_config_id"] not in skip and exp != r["process_name"]:
            changes.append(("mes_processes", r["id"], "process_name", r["process_name"], exp))
    # lines: the master line of their machines (after the machine_no changes above)
    cur.execute("SELECT id, line_name, zone_id, is_active FROM mes_lines ORDER BY id")
    L = cur.fetchall()
    line_master_zone = {}
    for l in L:
        if not l["is_active"]:
            continue
        nos = [new_no.get(p["id"], p["machine_no"]) for p in P if p["line_id"] == l["id"] and p["machine_no"]]
        mls = sorted({by_no[n]["line_name"] for n in nos if n in by_no})
        if len(mls) != 1:
            if len(mls) > 1:
                notes.append(f"line {l['id']} {l['line_name']}: machines sit in several master lines {mls} — left as it is")
            continue
        mz = {by_no[n]["zone_name"] for n in nos if n in by_no and by_no[n]["line_name"] == mls[0]}
        line_master_zone[l["id"]] = sorted(mz)[0] if len(mz) == 1 else None
        if mls[0] != l["line_name"]:
            changes.append(("mes_lines", l["id"], "line_name", l["line_name"], mls[0]))
    # zones: the one master zone of all their active lines
    cur.execute("SELECT id, zone_name FROM mes_zones WHERE COALESCE(is_active, TRUE) ORDER BY id")
    Z = cur.fetchall()
    zone_names = {z["zone_name"] for z in Z}
    final_zone = {}
    for z in Z:
        mz = {line_master_zone.get(l["id"]) for l in L if l["zone_id"] == z["id"] and l["id"] in line_master_zone}
        mz.discard(None)
        if len(mz) == 1:
            target = mz.pop()
            if target != z["zone_name"]:
                if target in zone_names:
                    notes.append(f"zone {z['id']} {z['zone_name']}: its lines belong to master zone {target}, "
                                 f"which another MES zone already has — move the lines in Admin")
                    final_zone[z["id"]] = z["zone_name"]
                    continue
                changes.append(("mes_zones", z["id"], "zone_name", z["zone_name"], target))
                zone_names.add(target)
                final_zone[z["id"]] = target
                continue
        final_zone[z["id"]] = z["zone_name"]
    for l in L:
        mz = line_master_zone.get(l["id"])
        if mz and l["zone_id"] in final_zone and final_zone[l["zone_id"]] != mz:
            where = "an MES zone of that name exists — move it in Admin → Lines" if mz in final_zone.values() \
                else "no MES zone has that name yet — create it in Admin → Zones"
            notes.append(f"line {l['id']} {l['line_name']}: master zone is {mz}, MES zone is "
                         f"{final_zone[l['zone_id']]} ({where})")
    return changes, notes


def _apply(conn, cur, changes, run):
    """Write the changes + the copies of the names, all logged under `run`."""
    cur.execute("SET LOCAL lock_timeout = '3s'")
    old_zone = {c[3]: c[4] for c in changes if c[0] == "mes_zones"}
    renamed = {c[1]: (c[3], c[4]) for c in changes if c[0] == "mes_plc_configs" and c[2] == "machine_name"}
    # weld master points at a machine by (line, name): resolve before renaming
    cur.execute("SELECT id, line_id, zone, machine_name FROM mes_weld_master")
    welds = []
    for w in cur.fetchall():
        cur.execute("SELECT id FROM mes_plc_configs WHERE line_id = %s AND TRIM(machine_name) = TRIM(%s) ORDER BY id LIMIT 1",
                    (w["line_id"], w["machine_name"]))
        pr = cur.fetchone()
        welds.append((w, pr["id"] if pr else None))

    def log(tbl, rid, col, old, new):
        cur.execute("""INSERT INTO mes_master_rename_log (run, tbl, row_id, col, old_value, new_value)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (run, tbl, rid, col, None if old is None else str(old), None if new is None else str(new)))

    for tbl, rid, col, old, new in changes:
        cur.execute(f"UPDATE {tbl} SET {col} = %s, updated_at = NOW() WHERE id = %s", (new, rid))
        log(tbl, rid, col, old, new)
    for w, pid in welds:
        new_name = renamed.get(pid, (None, None))[1] if pid else None
        new_zone = old_zone.get(w["zone"])
        for col, new in (("machine_name", new_name), ("zone", new_zone)):
            if new and new != w[col]:
                cur.execute(f"UPDATE mes_weld_master SET {col} = %s WHERE id = %s", (new, w["id"]))
                log("mes_weld_master", w["id"], col, w[col], new)
    for pid, (old, new) in renamed.items():
        cur.execute("""UPDATE mes_fault_config SET machine_name = %s
                        WHERE machine_id = %s AND machine_name = %s RETURNING id""", (new, pid, old))
        for r in cur.fetchall():
            log("mes_fault_config", r["id"], "machine_name", old, new)
    for old, new in old_zone.items():
        cur.execute("UPDATE mes_station_py SET zone_name = %s WHERE zone_name = %s RETURNING id", (new, old))
        for r in cur.fetchall():
            log("mes_station_py", r["id"], "zone_name", old, new)
    conn.commit()


def _sync_cms_names():
    """Copy the MES machine / line / zone names into the Camera CMS bindings
    file (names only; atomic replace; the CMS re-reads it within 30 s)."""
    try:
        data = json.load(open(CMS_BINDINGS))
    except Exception as exc:
        return f"CMS bindings not read: {exc}"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT p.id, p.machine_name, l.line_name, z.zone_name FROM mes_plc_configs p
                         JOIN mes_lines l ON l.id = p.line_id LEFT JOIN mes_zones z ON z.id = l.zone_id""")
        mes = {f"mes:{r['id']}": r for r in cur.fetchall()}
    n = 0
    for b in data.get("bindings", []):
        r = mes.get(b.get("machine_id"))
        if not r:
            continue
        for k in ("machine_name", "line_name", "zone_name"):
            if r[k] and b.get(k) != r[k]:
                b[k] = r[k]; n += 1
    if n:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CMS_BINDINGS), prefix=".bindings_", suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.chmod(tmp, os.stat(CMS_BINDINGS).st_mode & 0o777)
        os.replace(tmp, CMS_BINDINGS)
    return f"CMS bindings: {n} names updated"


_IDENT_TRIGGER = "trg_fill_identity"


def _ensure_identity_columns() -> list:
    """Each active line's own tables carry zone_name / line_name / machine_no
    (16-Nov-2026).  Old rows read the column DEFAULT (the line's values when
    the column was added, no rewrite); the BEFORE INSERT trigger
    mes_fill_identity writes the current names on every new row.
    A lock-free catalog check comes first, so a pass where nothing is missing
    takes no table lock at all; a missing piece gets one try with
    lock_timeout 1 s (never in the :00-:07 / :30-:37 dump windows) and a busy
    table is simply tried again next pass.  Never raises; returns what it added."""
    m = time.localtime().tm_min
    if 0 <= m <= 7 or 30 <= m <= 37:
        return []
    added = []
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT to_regproc('mes_fill_identity') AS f")
            if not (cur.fetchone() or {}).get("f"):
                return []
            cur.execute("""SELECT l.id, l.db_table_name, l.line_name, z.zone_name, p.machine_no
                             FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                             LEFT JOIN mes_plc_configs p ON p.id = l.dashboard_plc_id
                            WHERE l.is_active AND coalesce(l.db_table_name, '') <> ''""")
            lines = cur.fetchall()
            conn.commit()
            for L in lines:
                vals = {"zone_name": L["zone_name"], "line_name": L["line_name"],
                        "machine_no": L["machine_no"]}
                base = L["db_table_name"]
                for t, cols, force in ((base + "_ct_log", ("zone_name", "line_name", "machine_no"), "zone,line,machine"),
                                       (base + "_ct_log_trial", ("zone_name", "line_name", "machine_no"), "zone,line,machine"),
                                       (base, ("zone_name", "machine_no"), "zone,machine")):
                    cur.execute("""SELECT array_agg(attname::text) AS a FROM pg_attribute
                                    WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped""", (t,))
                    have = set((cur.fetchone() or {}).get("a") or [])
                    if not have:
                        conn.commit()
                        continue                      # table not created yet
                    cur.execute("SELECT 1 FROM pg_trigger WHERE tgrelid = to_regclass(%s) AND tgname = %s",
                                (t, _IDENT_TRIGGER))
                    has_trigger = cur.fetchone() is not None
                    conn.commit()
                    miss = [c for c in cols if c not in have]
                    if not miss and has_trigger:
                        continue
                    try:
                        cur.execute("SET LOCAL lock_timeout = '1s'")
                        for col in miss:
                            if vals[col] is None:
                                cur.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} text").format(
                                    sql.Identifier(t), sql.Identifier(col)))
                            else:
                                cur.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} text DEFAULT {}").format(
                                    sql.Identifier(t), sql.Identifier(col), sql.Literal(vals[col])))
                        cur.execute(sql.SQL("CREATE OR REPLACE TRIGGER {} BEFORE INSERT ON {} FOR EACH ROW "
                                            "EXECUTE FUNCTION mes_fill_identity('', {}, 'main', {})").format(
                            sql.Identifier(_IDENT_TRIGGER), sql.Identifier(t),
                            sql.Literal(str(L["id"])), sql.Literal(force)))
                        conn.commit()
                        added.append(t)
                        print(f"[MASTER-SYNC] identity columns added to {t}: {miss or '-'} + trigger", flush=True)
                    except Exception as exc:
                        conn.rollback()
                        print(f"[MASTER-SYNC] identity columns {t}: {str(exc)[:120]} (next pass retries)", flush=True)
    except Exception as exc:
        print(f"[MASTER-SYNC] identity columns check failed: {exc}", flush=True)
    return added


def run_once(dry_run: bool = False) -> dict:
    """One sync pass.  dry_run → the plan only.  Never raises."""
    if not _run_lock.acquire(blocking=False):
        return {"ok": False, "error": "a sync is already running"}
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT to_regclass('mes_master_rename_log') AS t")
            if not (cur.fetchone() or {}).get("t"):
                return {"ok": False, "error": "mes_master_rename_log missing"}
            changes, notes = _plan(cur)
            out = {"ok": True, "dry_run": dry_run, "at": datetime.now().isoformat(timespec="seconds"),
                   "changes": [{"table": t, "id": i, "column": c, "old": o, "new": n} for t, i, c, o, n in changes],
                   "notes": notes, "run": None}
            if changes and not dry_run:
                run = datetime.now().strftime("sync_%Y%m%d_%H%M%S")
                _apply(conn, cur, changes, run)
                out["run"] = run
        if not dry_run:
            added = _ensure_identity_columns()
            if added:
                out["identity_columns_added"] = added
        if changes and not dry_run:
            out["cms"] = _sync_cms_names()
            print(f"[MASTER-SYNC] {out['run']}: {len(changes)} changes applied", flush=True)
        if not dry_run:
            _last.update(at=out["at"], result=out)
        return out
    except Exception as exc:
        out = {"ok": False, "error": str(exc)[:300], "at": datetime.now().isoformat(timespec="seconds")}
        if not dry_run:
            _last.update(at=out["at"], result=out)
        print(f"[MASTER-SYNC] failed: {exc}", flush=True)
        return out
    finally:
        _run_lock.release()


def last_result() -> dict:
    return dict(_last)


def start_master_sync_worker():
    """Background leader only: one pass a minute after start, then every 15 min."""
    def _loop():
        time.sleep(60)
        while True:
            run_once()
            time.sleep(INTERVAL_S)
    threading.Thread(target=_loop, name="master-sync", daemon=True).start()
    print(f"[MASTER-SYNC] worker started — every {INTERVAL_S // 60} min", flush=True)

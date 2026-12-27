"""
routers/machines.py
===================
Machines of a MES line, from the maintenance machine master
(maintenance_db.maintenance_machines, via maint_master.py), plus the
per-machine process graphs below.

16-Nov-2026: the old copy `mes_machines` was dropped.  Names and numbers now
come only from the maintenance master.  The unused raw list (GET /) and
single lookup (GET /lookup) went with it.

Endpoints
---------
GET  /api/machines/by-line/{line_id}     → the master machines of a MES line
                                            (Maintenance closure form: typing a
                                            Machine No. fills the Machine Name)
"""
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from database import get_conn, dict_cursor
from auth import get_current_user, require_admin
import maint_master

router = APIRouter(prefix="/api/machines", tags=["machines"])


#  Selection lists for the Admin forms (16-Nov-2026, operator: "everything is
#  picked from the maintenance master — zone first, then line, then
#  machine_no, and the name comes from the machine_no").
@router.get("/master/zones")
def master_zones(user=Depends(get_current_user)):
    """Zones of the maintenance master, with their line and machine counts."""
    z = {}
    for r in maint_master.active():
        e = z.setdefault(r["zone_name"], {"zone_name": r["zone_name"], "lines": set(), "machines": 0})
        e["lines"].add(r["line_name"]); e["machines"] += 1
    return [{"zone_name": v["zone_name"], "line_count": len(v["lines"]), "machine_count": v["machines"]}
            for v in sorted(z.values(), key=lambda v: v["zone_name"])]


@router.get("/master/lines")
def master_lines(zone: str = Query(...), user=Depends(get_current_user)):
    """Lines of one master zone, with the MES line already linked to each."""
    rows = [r for r in maint_master.active() if r["zone_name"] == zone]
    if not rows:
        raise HTTPException(404, f"Zone '{zone}' is not in the maintenance master")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, line_name FROM mes_lines")
        mes = {}
        for l in cur.fetchall():
            mes.setdefault(l["line_name"], []).append(l["id"])
    out = {}
    for r in rows:
        e = out.setdefault(r["line_name"], {"line_name": r["line_name"], "machine_count": 0,
                                            "mes_line_ids": mes.get(r["line_name"], [])})
        e["machine_count"] += 1
    return sorted(out.values(), key=lambda v: v["line_name"])


@router.get("/master/machines")
def master_machines(line: str = Query(...), user=Depends(get_current_user)):
    """Machines of one master line: machine_no, master name, the name MES
    will store, the PLC IP, and the MES machines already using that number."""
    rows = [r for r in maint_master.active() if r["line_name"] == line]
    if not rows:
        raise HTTPException(404, f"Line '{line}' is not in the maintenance master")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT id, line_id, machine_name, machine_no FROM mes_plc_configs
                        WHERE machine_no = ANY(%s)""", ([r["machine_no"] for r in rows],))
        used = {}
        for p in cur.fetchall():
            used.setdefault(p["machine_no"], []).append(
                {"plc_id": p["id"], "line_id": p["line_id"], "machine_name": p["machine_name"]})
    return [{"machine_no": r["machine_no"], "master_name": r["machine_name"],
             "machine_name": maint_master.display_name(r["machine_name"], r["machine_no"]),
             "zone_name": r["zone_name"], "line_name": r["line_name"], "ip": r["ip"] or None,
             "serial_no": r["serial_no"], "used_by": used.get(r["machine_no"], [])}
            for r in rows]


# Automatic follow-the-master sync (master_sync.py; every 15 min in the background
# leader).  Preview = dry run, POST = run now, /last = the last background pass.
@router.get("/master/sync")
def master_sync_preview(admin=Depends(require_admin)):
    import master_sync
    return master_sync.run_once(dry_run=True)


@router.post("/master/sync")
def master_sync_run(admin=Depends(require_admin)):
    import master_sync
    return master_sync.run_once(dry_run=False)


@router.get("/master/sync/last")
def master_sync_last(admin=Depends(require_admin)):
    import master_sync
    return master_sync.last_result()


@router.get("/by-line/{line_id}")
def list_for_line(line_id: int, user=Depends(get_current_user)):
    """Every active master machine of the line's master line(s), sorted by
    machine_no.  The frontend keeps the list and looks up as the user types."""
    with get_conn() as conn:
        lines = maint_master.lines_for_mes_line(dict_cursor(conn), line_id)
    if not lines:
        return {"zone_name": None, "line_name": None, "machines": []}
    rows = [r for r in maint_master.active() if r["line_name"] in lines]
    rows.sort(key=lambda r: (lines.index(r["line_name"]), r["machine_no"]))
    return {
        "zone_name": ", ".join(sorted({r["zone_name"] for r in rows})) or None,
        "line_name": ", ".join(lines),
        "machines": [{
            "id": r["id"], "zone_name": r["zone_name"], "line_name": r["line_name"],
            "machine_no": r["machine_no"], "machine_name": r["machine_name"],
            "is_active": r["is_active"],
        } for r in rows],
    }


# ═══════════════════════════════════════════════════════════════════════
# MACHINE PROCESS GRAPHS (per-process actual vs. target)
# ═══════════════════════════════════════════════════════════════════════
# Operator's request: "ek machine me 5 process h kisi me 7 h — sabka bar
# graph chahiye, target line ke saath. Machine setup ke saath hi process
# count + name + target value + actual value ka PLC bit set karne ka
# option chahiye."
#
# Schema:
#   mes_machine_processes        — per-machine config (1 row per process)
#   mes_machine_process_log      — collector writes timestamped samples
#                                  for each process; frontend graphs read
#                                  from here.
# ═══════════════════════════════════════════════════════════════════════

class ProcessRow(BaseModel):
    process_no:      int
    process_name:    str
    target_value:    float = 0
    actual_register: str   = ""        # e.g. "D2000", "M100", "Y10"
    register_type:   str   = "word"    # "word" | "bit"
    is_active:       bool  = True


class ProcessBulk(BaseModel):
    processes: List[ProcessRow]


def _ensure_process_tables(conn) -> None:
    """Create both process tables if missing.  Idempotent."""
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_machine_processes (
            id              SERIAL      PRIMARY KEY,
            machine_id      INTEGER     NOT NULL,
            process_no      INTEGER     NOT NULL,
            process_name    TEXT        NOT NULL,
            target_value    NUMERIC(12,2) DEFAULT 0,
            actual_register TEXT        NOT NULL DEFAULT '',
            register_type   TEXT        NOT NULL DEFAULT 'word',
            is_active       BOOLEAN     NOT NULL DEFAULT TRUE,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (machine_id, process_no)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_machine_process_log (
            id           BIGSERIAL   PRIMARY KEY,
            process_id   INTEGER     NOT NULL,
            actual_value NUMERIC(12,2),
            sampled_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS ix_mes_machine_process_log_pid_ts
            ON mes_machine_process_log (process_id, sampled_at DESC)
    """)
    # Per-pulse log (BIT only) — one row per ON event so the Process
    # Graphs page can render "spike width = ON duration" like the main
    # cycle-time chart.  Added 2026-05-13.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mes_machine_process_pulses (
            id           BIGSERIAL   PRIMARY KEY,
            process_id   INTEGER     NOT NULL,
            started_at   TIMESTAMPTZ NOT NULL,
            duration_ms  INTEGER     NOT NULL
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS ix_mes_machine_process_pulses_pid_ts
            ON mes_machine_process_pulses (process_id, started_at DESC)
    """)
    conn.commit()


@router.get("/{machine_id}/processes")
def list_processes(machine_id: int, user=Depends(get_current_user)):
    """Return the process config for a machine, with each row enriched by
    the LATEST sampled actual value (NULL if collector hasn't logged yet)."""
    with get_conn() as conn:
        _ensure_process_tables(conn)
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT p.*,
                   l.actual_value AS latest_value,
                   l.sampled_at   AS latest_at
              FROM mes_machine_processes p
              LEFT JOIN LATERAL (
                  SELECT actual_value, sampled_at
                    FROM mes_machine_process_log
                   WHERE process_id = p.id
                   ORDER BY sampled_at DESC
                   LIMIT 1
              ) l ON TRUE
             WHERE p.machine_id = %s
             ORDER BY p.process_no
        """, (machine_id,))
        return cur.fetchall()


@router.put("/{machine_id}/processes")
def replace_processes(machine_id: int,
                      body: ProcessBulk,
                      admin=Depends(require_admin)):
    """Admin-only: bulk-replace the entire process list for a machine.

    Caller sends the full intended list — anything missing here gets
    deleted (so process_no=3 disappearing from the payload removes its
    row, and its history rows too via ON DELETE CASCADE).  Names get
    trimmed; targets clamped to ≥0; register defaults to 'word'."""
    with get_conn() as conn:
        _ensure_process_tables(conn)
        cur = conn.cursor()

        # Sanity-check the machine exists.  `machine_id` refers to
        # mes_plc_configs.id (the PLC-machine row admin edits in the
        # Machines tab), NOT the legacy mes_machines master list.
        cur.execute("SELECT id FROM mes_plc_configs WHERE id = %s", (machine_id,))
        if not cur.fetchone():
            raise HTTPException(404, "Machine not found")

        # Hard-replace strategy: wipe old config + their log entries, insert fresh.
        cur.execute("""
            DELETE FROM mes_machine_process_log
             WHERE process_id IN (
                 SELECT id FROM mes_machine_processes WHERE machine_id = %s
             )
        """, (machine_id,))
        cur.execute("DELETE FROM mes_machine_processes WHERE machine_id = %s",
                    (machine_id,))

        seen = set()
        for row in body.processes:
            pno  = int(row.process_no)
            if pno in seen:
                continue            # duplicate process_no — skip
            seen.add(pno)
            name = (row.process_name or "").strip() or f"Process {pno}"
            tgt  = max(0.0, float(row.target_value or 0))
            reg  = (row.actual_register or "").strip().upper()
            rtyp = (row.register_type or "word").strip().lower()
            if rtyp not in ("word", "bit"):
                rtyp = "word"
            cur.execute("""
                INSERT INTO mes_machine_processes
                    (machine_id, process_no, process_name, target_value,
                     actual_register, register_type, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (machine_id, pno, name, tgt, reg, rtyp, bool(row.is_active)))
        conn.commit()

    # Return the freshly-stored list so the frontend doesn't need a re-GET.
    return list_processes(machine_id, user={"id": 0})


@router.get("/{machine_id}/processes/log")
def process_log(machine_id: int,
                hours: int = Query(8, ge=1, le=168),
                user=Depends(get_current_user)):
    """Return time-bucketed samples for every process on this machine,
    suitable for stacked bar charts (actual per slot vs. configured
    target).  Bucket size is 1 hour by default; the frontend just
    consumes the rows in order.

    Output shape:
        [
          { process_id: 7, process_name: "Pressing", target: 100,
            samples: [{bucket:"2026-05-04T10:00", actual: 87}, ...] },
          ...
        ]
    """
    from datetime import datetime, timedelta
    with get_conn() as conn:
        _ensure_process_tables(conn)
        cur = dict_cursor(conn)
        # Get the process config first — register_type drives the
        # aggregation choice below (SUM for pulse counts, MAX for
        # cumulative word values).
        cur.execute("""
            SELECT id, process_no, process_name, target_value, register_type
              FROM mes_machine_processes
             WHERE machine_id = %s
             ORDER BY process_no
        """, (machine_id,))
        procs = cur.fetchall()
        if not procs:
            return []

        cutoff = datetime.utcnow() - timedelta(hours=hours)

        # Bucket size = 1 minute always.  Operator wants one bar PER
        # MINUTE (since each PLC sample IS a minute's pulse count) —
        # not aggregated 5/10-min averages.  For very wide windows
        # (e.g. 72h) this produces lots of bars; the frontend's
        # auto-thin bar renderer handles that — bars get narrow but
        # the per-minute granularity is preserved.
        bucket_minutes = 1

        out = []
        for p in procs:
            rtyp = (p.get("register_type") or "word").lower()
            pulses = []
            samples = []

            # BIT: per-pulse rendering — return one row per ON event so the
            # frontend can draw "spike width = ON duration" like the main
            # cycle-time graph.  Per-minute aggregation is dropped.
            if rtyp == "bit":
                cur.execute("""
                    SELECT started_at, duration_ms
                      FROM mes_machine_process_pulses
                     WHERE process_id = %s
                       AND started_at >= %s
                     ORDER BY started_at ASC
                """, (p["id"], cutoff))
                pulses = [
                    {"started_at": r["started_at"].isoformat() if r["started_at"] else None,
                     "duration_ms": int(r["duration_ms"] or 0),
                     "duration_s":  round(float(r["duration_ms"] or 0) / 1000.0, 2)}
                    for r in cur.fetchall()
                ]
            else:
                # WORD: MAX = latest cumulative reading in the bucket.
                # Custom-width buckets via integer-math floor() of the
                # epoch second (date_trunc only supports fixed scales).
                cur.execute(f"""
                    SELECT
                      to_timestamp(
                        floor(extract(epoch from sampled_at) / (60 * %s)) * (60 * %s)
                      ) AS bucket,
                      MAX(actual_value)::NUMERIC(12,2) AS actual
                    FROM mes_machine_process_log
                    WHERE process_id = %s
                      AND sampled_at >= %s
                    GROUP BY bucket
                    ORDER BY bucket ASC
                """, (bucket_minutes, bucket_minutes, p["id"], cutoff))
                samples = [
                    {"bucket": r["bucket"].isoformat() if r["bucket"] else None,
                     "actual": float(r["actual"]) if r["actual"] is not None else None}
                    for r in cur.fetchall()
                ]

            out.append({
                "process_id":     p["id"],
                "process_no":     p["process_no"],
                "process_name":   p["process_name"],
                "target":         float(p["target_value"] or 0),
                "register_type":  rtyp,
                "bucket_minutes": bucket_minutes,
                "window_hours":   hours,
                "window_start":   cutoff.isoformat(),
                "samples":        samples,
                "pulses":         pulses,
            })
        return out

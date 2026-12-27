"""
maint_compat.py — 2026-11-25.  Reading maintenance_db after the Maintenance
app's schema change of 25-Nov (~15:25-15:32):

    maintenance_machines        zone_name / line_name  ->  zone / line
    maintenance_breakdown_data  zone, line, machine_name dropped (machine_no kept)
    andon_history               zone, line dropped (machine_no kept)

Every MES query keeps using the OLD column names.  src(conn, table) returns the
FROM item to use for `table`:
  * the table itself while it still has the old columns (nothing changes), else
  * a sub-select that adds them back — for the machine master by renaming, for
    slips / andon history by joining the machine master on machine_no (checked
    25-Nov: every andon_history and manual-slip row has a machine_no, all of them
    are in the master, and the master's machine numbers are unique).
The column lists are read from information_schema and cached for 60 s, so MES
follows the maintenance schema by itself, whichever way it goes next.
maintenance_db stays read-only: nothing here writes there.
"""
import threading
import time

_TTL_S = 60
_TABLES = ("maintenance_machines", "maintenance_breakdown_data", "andon_history", "andon_system",
           "maintenance_auto_breakdown_slip", "toolroom_auto_breakdown_slip")
# the old columns each table is read with (slips / andon: from the master by machine_no)
_NEEDS = {
    "andon_history": ("zone", "line"),
    "andon_system": ("zone", "line"),
    "maintenance_breakdown_data": ("zone", "line", "machine_name"),
    "maintenance_auto_breakdown_slip": ("zone", "line", "machine_name"),
    "toolroom_auto_breakdown_slip": ("zone", "line", "machine_name"),
}
_cache = {"at": 0.0, "cols": {}}
_lock = threading.Lock()


def cols(conn, table: str) -> set:
    """The table's columns (cached 60 s); an empty set when unknown."""
    with _lock:
        fresh = time.time() - _cache["at"] <= _TTL_S and _cache["cols"]
    if not fresh:
        k = conn.cursor()
        try:
            k.execute("""SELECT table_name, column_name FROM information_schema.columns
                          WHERE table_schema = 'public' AND table_name = ANY(%s)""", (list(_TABLES),))
            got = {}
            for r in k.fetchall():
                t, c = (r["table_name"], r["column_name"]) if isinstance(r, dict) else (r[0], r[1])
                got.setdefault(t, set()).add(c)
        finally:
            k.close()
        with _lock:
            _cache.update(at=time.time(), cols=got)
    with _lock:
        return set(_cache["cols"].get(table, set()))


def master_cols(conn) -> tuple:
    """(zone column, line column) of maintenance_machines as it is now."""
    c = cols(conn, "maintenance_machines")
    return ("zone_name" if "zone_name" in c or "zone" not in c else "zone",
            "line_name" if "line_name" in c or "line" not in c else "line")


def src(conn, table: str, alias: str = None) -> str:
    """FROM item for `table` that has the old column names (see the module note)."""
    a = alias or table
    as_is = table if a == table else f"{table} {a}"
    c = cols(conn, table)
    if not c:                                   # unknown table / no info: leave the query as it was
        return as_is
    if table == "maintenance_machines":
        add = []
        if "zone_name" not in c and "zone" in c:
            add.append("m.zone AS zone_name")
        if "line_name" not in c and "line" in c:
            add.append("m.line AS line_name")
        return f"(SELECT m.*, {', '.join(add)} FROM maintenance_machines m) {a}" if add else as_is
    miss = [x for x in _NEEDS.get(table, ()) if x not in c]
    if not miss:
        return as_is
    if "machine_no" not in c:                   # nothing to look the machine up by
        nulls = ", ".join(f"NULL::text AS {x}" for x in miss)
        return f"(SELECT t.*, {nulls} FROM {table} t) {a}"
    z, l = master_cols(conn)
    pick = {"zone": f"mm.{z}", "line": f"mm.{l}", "machine_name": "mm.machine_name"}
    add = ", ".join(f"{pick[x]} AS {x}" for x in miss)
    return (f"(SELECT t.*, {add} FROM {table} t "
            f"LEFT JOIN maintenance_machines mm ON mm.machine_no = t.machine_no) {a}")

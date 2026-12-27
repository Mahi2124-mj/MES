"""
maint_master.py
===============
The maintenance machine master — maintenance_db.maintenance_machines — as the
one source of zone / line / machine_no / machine_name for the MES lists that
used to read their own copies:

    mes_machines        (copy of the master, last filled 22-Sep)   DROPPED 16-Nov-2026
    mes_machine_master  (Excel upload, own names / station codes)  DROPPED 16-Nov-2026

Users: Maintenance closure form (routers/machines.py by-line), PY Stations
(routers/py_stations.py), PY config + PY bypass station codes
(routers/py_config.py, routers/py_bypass.py), Shift Allocation's master name
(routers/manpower.py).

maintenance_db is only READ (read-only session).  The rows are kept in memory
for 60 s, so a page costs no extra query on most calls.  If maintenance_db is
unreachable, the last good copy is served; with no copy yet, rows() raises
HTTP 503 and rows_or_empty() returns [].

The maintenance app renamed `ip` to `plc_ip` on 29-Oct; both are accepted, so
a column rename on their side cannot break MES.
"""
import re
import threading
import time

import psycopg2
import psycopg2.extras
from fastapi import HTTPException

from routers.andon import _MAINT_DSN

_TTL_S = 60
_RETRY_S = 30            # after a failed read with nothing cached, wait before trying again
_lock = threading.Lock()
_cache = {"at": 0.0, "rows": None, "fail_at": None, "error": ""}


def _fetch():
    conn = psycopg2.connect(**_MAINT_DSN)
    try:
        conn.set_session(readonly=True)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SET statement_timeout = '10s'")
        cur.execute("""SELECT column_name FROM information_schema.columns
                        WHERE table_name = 'maintenance_machines'
                          AND column_name IN ('plc_ip', 'ip', 'serial_no', 'is_active')""")
        have = {r["column_name"] for r in cur.fetchall()}
        ip = "plc_ip" if "plc_ip" in have else ("ip" if "ip" in have else "NULL")
        serial = "serial_no" if "serial_no" in have else "NULL"
        active = "is_active" if "is_active" in have else "TRUE"
        import maint_compat               # 25-Nov-2026: zone_name / line_name -> zone / line
        cur.execute(f"""
            SELECT id, zone_name, line_name, machine_no, machine_name,
                   {ip} AS ip, {serial} AS serial_no, {active} AS is_active
              FROM {maint_compat.src(conn, "maintenance_machines")}
             ORDER BY zone_name, line_name, {serial} NULLS LAST, machine_no""")
        out = []
        for r in cur.fetchall():
            r = dict(r)
            for k in ("zone_name", "line_name", "machine_no", "machine_name", "ip"):
                r[k] = (r[k] or "").strip() if isinstance(r[k], str) or r[k] is None else str(r[k])
            r["is_active"] = r["is_active"] is not False
            out.append(r)
        return out
    finally:
        conn.close()


def rows():
    """Every maintenance machine (active and not), newest copy at most 60 s old."""
    now = time.monotonic()
    with _lock:
        if _cache["rows"] is not None and now - _cache["at"] < _TTL_S:
            return _cache["rows"]
        if _cache["rows"] is None and _cache["fail_at"] is not None and now - _cache["fail_at"] < _RETRY_S:
            raise HTTPException(503, f"Maintenance machine master unavailable: {_cache['error']}")
    try:
        fresh = _fetch()
    except Exception as exc:
        with _lock:
            if _cache["rows"] is not None:
                _cache["at"] = now - _TTL_S + 10        # retry in 10 s, not every call
                return _cache["rows"]
            _cache.update(fail_at=now, error=str(exc)[:200])
        raise HTTPException(503, f"Maintenance machine master unavailable: {exc}")
    with _lock:
        _cache.update(at=now, rows=fresh, fail_at=None, error="")
    return fresh


def rows_or_empty():
    """rows(), or [] when maintenance_db cannot be read (for non-critical labels)."""
    try:
        return rows()
    except Exception:
        return []


def active():
    return [r for r in rows() if r["is_active"]]


def by_machine_no():
    """{machine_no: row} — empty when the master cannot be read."""
    return {r["machine_no"]: r for r in rows_or_empty() if r["machine_no"]}


_STATION_RE = re.compile(r"(SS_[0-9]+|RC_[0-9]+)")


def stations_for_line(line_code, zone_id):
    """Station codes of a MES line, parsed out of the master's machine_no —
    the rule the old Excel list (mes_machine_master) used, unchanged: the
    master line starts with the line_code prefix (YNC-L6 -> YNC) and the
    machine_no carries _SS_nn on a Seat-Slider line (zone 1), _RC_nn
    otherwise.  One entry per code, in station-number order:
        [{"stationCode": "SS_08", "machineName": ..., "fullCode": "YNC_SS_08"}]"""
    if not line_code:
        return []
    pfx = str(line_code).split("-", 1)[0].upper()
    pat = re.compile(r"_SS_[0-9]" if zone_id == 1 else r"_RC_[0-9]")
    best = {}
    for r in active():
        if not r["line_name"].upper().startswith(pfx) or not pat.search(r["machine_no"]):
            continue
        code = _STATION_RE.search(r["machine_no"]).group(1)
        key = (r["serial_no"] is None, r["serial_no"] or 0, r["machine_no"])
        if code not in best or key < best[code][0]:
            best[code] = (key, {"stationCode": code, "machineName": r["machine_name"],
                                "fullCode": r["machine_no"]})
    return [v for _k, v in sorted(best.values(),
                                  key=lambda kv: (int(kv[1]["stationCode"].split("_")[1]),
                                                  kv[1]["stationCode"]))]


def legacy_line_name(cur, line_id: int):
    """The maintenance line name of a MES line by the rule the old
    routers.machines._resolve_nf2_line applied to mes_machines, now applied to
    the master (same result for all 31 lines on 16-Nov-2026: 76 of 76 slip
    aliases identical).  Used by prod_breakdown_slips._line_aliases.
      1. mes_lines.nf2_line_name (admin override)
      2. first token of the line name (YHB in "YHB Recliner") → the first
         master line in the line's zone (nf2_zone_name, else the MES zone)
         that starts with it
      3. the MES line name itself
    Returns None for an unknown line.  cur must be a dict cursor."""
    cur.execute("""SELECT l.line_name, l.nf2_line_name, l.nf2_zone_name, z.zone_name
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE l.id = %s""", (line_id,))
    row = cur.fetchone()
    if not row:
        return None
    if any(m["line_name"] == row["line_name"] for m in active()):
        return row["line_name"]                 # already the master name (16-Nov rename)
    if row["nf2_line_name"]:
        return row["nf2_line_name"]
    zone = (row["nf2_zone_name"] or row["zone_name"] or "").lower()
    raw = row["line_name"] or ""
    token = (raw.split("-", 1)[0].split("_", 1)[0].split(" ", 1)[0] or "").strip().lower()
    if token:
        for m in active():
            if m["zone_name"].lower() == zone and m["line_name"].lower().startswith(token):
                return m["line_name"]
    return raw


def display_name(master_name, machine_no, station_tag=None) -> str:
    """The machine name MES stores and shows (operator, 16-Nov-2026): the
    machine number FIRST, then the master name in brackets, so two machines of
    the same kind on one line never look alike — "YNC_SS_04 (BALL_GUIDE_INSERT)".
    Two MES stations on ONE master machine (Recliner MAG welding ST#1 / ST#2)
    add their station tag: "YHB_RC_01 (ROUND_REC_MAG_WELDING) ST#1"."""
    s = f"{machine_no} ({master_name})" if machine_no else (master_name or "")
    tag = (station_tag or "").strip()
    return f"{s} {tag}" if tag else s


# ── Save rules (16-Nov-2026): nothing outside the master can be saved ──────
def check_zone(zone_name: str) -> str:
    """The zone must be a maintenance-master zone.  Raises 422."""
    z = (zone_name or "").strip()
    if z not in {r["zone_name"] for r in active()}:
        raise HTTPException(422, f"Zone '{z}' is not in the maintenance machine master — pick it from the list.")
    return z


def check_line(line_name: str, zone_name=None) -> str:
    """The line must be a master line (of that zone, when given).  Raises 422."""
    ln = (line_name or "").strip()
    zones = {r["zone_name"] for r in active() if r["line_name"] == ln}
    if not zones:
        raise HTTPException(422, f"Line '{ln}' is not in the maintenance machine master — pick it from the list.")
    if zone_name and zone_name not in zones:
        raise HTTPException(422, f"Line '{ln}' belongs to zone {', '.join(sorted(zones))} in the maintenance "
                                 f"master, not '{zone_name}'.")
    return ln


def machine_identity(cur, line_id: int, machine_no=None, station_tag=None, plc_id=None):
    """(machine_no, station_tag, machine_name) a MES machine must store.

    machine_no None   → keep the machine's current number (old clients that do
                        not send it); station_tag None → keep the current tag.
    The machine_no must be a master machine of the line's master line, and the
    name is always built from it (display_name) — a typed name is ignored.
    Two MES machines on one number must carry different station tags.
    A machine that never had a number (made before 16-Nov, not in the master)
    keeps its name until a number is picked.  Raises 422 / 409.  cur = dict cursor."""
    old = None
    if plc_id:
        cur.execute("SELECT machine_no, station_tag, machine_name FROM mes_plc_configs WHERE id = %s", (plc_id,))
        old = cur.fetchone()
    no = (machine_no or "").strip() if machine_no is not None else ((old or {}).get("machine_no") or "")
    tag = (station_tag or "").strip() if station_tag is not None else ((old or {}).get("station_tag") or "")
    if not no:
        if old:
            return None, (tag or None), old["machine_name"]
        raise HTTPException(422, "Pick the machine from the maintenance master (zone → line → machine no.).")
    m = {r["machine_no"]: r for r in rows()}.get(no)
    if not m:
        raise HTTPException(422, f"Machine no. '{no}' is not in the maintenance machine master.")
    cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
    lr = cur.fetchone()
    if not lr:
        raise HTTPException(404, "Line not found")
    if m["line_name"] != lr["line_name"]:
        raise HTTPException(422, f"Machine no. '{no}' belongs to line {m['line_name']} in the maintenance "
                                 f"master, not {lr['line_name']}.")
    cur.execute("""SELECT id, machine_name, COALESCE(station_tag, '') AS station_tag FROM mes_plc_configs
                    WHERE machine_no = %s AND id IS DISTINCT FROM %s""", (no, plc_id))
    twins = cur.fetchall()
    if twins and (not tag or any(t["station_tag"].strip().upper() == tag.upper() for t in twins)):
        raise HTTPException(409, f"Machine no. '{no}' is already used by "
                                 f"{', '.join(t['machine_name'] for t in twins)} — give each a different "
                                 f"station tag (ST#1, ST#2 …).")
    return no, (tag or None), display_name(m["machine_name"], no, tag)


def line_ids_by_any_name(cur) -> dict:
    """{normalised name: MES line id} for every line's current name AND its
    names before the 16-Nov-2026 rename (mes_master_rename_log), so imports,
    links and Excel files written with "YNC-SS" / "YRA Recliner" still resolve.
    cur = dict cursor."""
    k = lambda s: re.sub(r"[^A-Z0-9]", "", (s or "").upper())   # noqa: E731
    out = {}
    cur.execute("SELECT id, line_name FROM mes_lines ORDER BY is_active DESC NULLS LAST, id")
    for r in cur.fetchall():
        out.setdefault(k(r["line_name"]), r["id"])
    cur.execute("SELECT to_regclass('mes_master_rename_log') AS t")
    if (cur.fetchone() or {}).get("t"):
        cur.execute("""SELECT row_id, old_value FROM mes_master_rename_log
                        WHERE tbl = 'mes_lines' AND col = 'line_name' AND undone_at IS NULL ORDER BY id""")
        for r in cur.fetchall():
            out.setdefault(k(r["old_value"]), r["row_id"])
    out.pop("", None)
    return out


def norm(s) -> str:
    """Line-name key: YNC-SS == YNC_SS == "ync ss"."""
    return (s or "").upper().replace("-", "_").replace(" ", "_").strip("_")


def lines_for_mes_line(cur, line_id: int):
    """Master line name(s) of a MES line.  The two lists share no line key, so
    the line is found through its machines: each mes_plc_configs row's
    machine_no (or, failing that, its PLC IP) points at a master row, and that
    row's line is the line.  A line with no linked machine falls back to the
    normalised name (YNC-SS -> YNC_SS).  Returns [] when nothing matches."""
    cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (line_id,))
    lr = cur.fetchone()
    if not lr:
        return None
    cur.execute("""SELECT NULLIF(TRIM(machine_no), '') AS machine_no,
                          NULLIF(TRIM(plc_ip), '')     AS plc_ip
                     FROM mes_plc_configs WHERE line_id = %s""", (line_id,))
    plcs = cur.fetchall()
    master = active()
    by_no = {r["machine_no"]: r["line_name"] for r in master if r["machine_no"]}
    by_ip = {}
    for r in master:
        if r["ip"]:
            by_ip.setdefault(r["ip"], set()).add(r["line_name"])
    found = []
    for p in plcs:
        hit = {by_no[p["machine_no"]]} if p["machine_no"] in by_no else by_ip.get(p["plc_ip"] or "", set())
        for ln in sorted(hit):
            if ln and ln not in found:
                found.append(ln)
    if found:
        return found
    key = norm(lr["line_name"])
    return sorted({r["line_name"] for r in master if norm(r["line_name"]) == key})

"""approval_route.py — who approves a zone's sheets.

1-Dec-2026 (operator): "YWD zone ki sheets approval ke liye only Jitender ke jaye aur kisi ke
pas nahi, aur sub assy ki only Abhishek ke pas".

A zone listed in ZONE_APPROVERS sends its sheets for approval to those logins ONLY: the Hourly
Sheet (peff_approval), the Control Board weekly sign (cb_approval) and the Retro in-charge step
(bd_retro, through peff_approval._incharges).  Every other zone keeps the Assign Lines rule (the
line's shift / section in-charges).  The other in-charges linked to such a line keep their access
to the line; they only stop receiving, seeing in Awaiting Approval and approving its sheets.
1-Dec 15:30 (operator): "subassy ke approval shift incharge aur section incharge dono ko send karne hai;
only Abhishek isliye bola tha kyon wo Sanjeev ko bhi send ho rahe the" -> SUB_ASSEMBLY = abhishek (section)
+ vinay (shift).  The Control Board weekly sign stays section in-charge only: cb_approval asks
fixed(..., roles=("section_incharge",)).
The zone is the line's own zone (mes_lines.zone_id).  If none of the named logins exists, the
line falls back to the Assign Lines rule so a sheet is never left with nobody to approve it.
"""
import threading
from time import monotonic

ZONE_APPROVERS = {
    "YWD": ("jitender",),
    # 5-Dec (operator): "sub assy zone ki shift incharge user id hai un sab par awaiting approval wali
    # sheets jaani chahiye" -> every SA shift in-charge (vinay, lohan, subrajit) + section in-charge abhishek
    "SUB_ASSEMBLY": ("abhishek", "vinay", "lohan", "subrajit"),
}
APPROVER_ROLES = ("shift_incharge", "section_incharge")
_TTL_S = 60.0
_cache = {"at": -1e9, "by_line": {}}
_lock = threading.Lock()


def _v(r, key, idx):
    return r[key] if isinstance(r, dict) else r[idx]


def _load(cur) -> dict:
    cur.execute("""SELECT l.id, upper(btrim(z.zone_name)) AS zn
                     FROM mes_lines l JOIN mes_zones z ON z.id = l.zone_id""")
    zone_of = {int(_v(r, "id", 0)): _v(r, "zn", 1) for r in cur.fetchall()}
    names = sorted({n.lower() for v in ZONE_APPROVERS.values() for n in v})
    cur.execute("SELECT id, username, role FROM mes_admin WHERE lower(username) = ANY(%s)", (names,))
    who = {str(_v(r, "username", 1)).lower(): {"id": int(_v(r, "id", 0)), "name": str(_v(r, "username", 1)),
                                                "role": _v(r, "role", 2)}
           for r in cur.fetchall()}
    by_line = {}
    for lid, zn in zone_of.items():
        want = ZONE_APPROVERS.get(zn or "")
        if want:
            got = [who[n.lower()] for n in want if n.lower() in who]
            if got:
                by_line[lid] = got
            else:
                print(f"[APPR-ROUTE] zone {zn}: none of {want} exists - line {lid} keeps Assign Lines", flush=True)
    return by_line


def fixed(cur, line_id, roles=None) -> "list | None":
    """The fixed approvers [{id, name}] of the line's zone, or None (Assign Lines rule).
    roles: keep only approvers of these roles (None when none of them has one)."""
    if not line_id:
        return None
    with _lock:
        if monotonic() - _cache["at"] > _TTL_S:
            _cache["by_line"] = _load(cur)
            _cache["at"] = monotonic()
        got = _cache["by_line"].get(int(line_id))
    if got and roles is not None:
        got = [x for x in got if x["role"] in roles]
    return [{"id": x["id"], "name": x["name"]} for x in got] if got else None


def hidden_from(cur, user, line_id) -> bool:
    """True when this in-charge login is not the fixed approver of the line's zone: the line's
    sheets are left out of its Awaiting Approval / Rejected lists."""
    if (user or {}).get("role") not in APPROVER_ROLES:
        return False
    f = fixed(cur, line_id)
    return f is not None and int((user or {}).get("id") or 0) not in {x["id"] for x in f}

"""A person's NAME on every sheet, never the login's code.

18-Dec-2026 (operator, photo of the 4M sheet showing "SANJAY (0107)"): "Name ke sath code number show
nahi hone chahiye ... agar maine special bola hai ki code number bhi show hona chahiye name ke sath only
usi case me show ho nahi toh only name".

Two people may share a name.  The second one's LOGIN becomes "Name (code)" (routers/leaders.py
_leader_identity), because a login must be unique.  The code is only how the login tells them apart:
logins, Admin, Employee Master and the dropdowns that pick a person keep it.  Sheets print the name.

The places the operator asked for a code with the name keep it.  Those are OPERATOR names, not logins,
so nothing here touches them:
  * 4M MAN change details: "NAME (CODE) - PROCESS" (control_board_cin.four_m_values, 23-Nov)
  * Skill Matrix process boxes: "NAME (code)" (12-Dec)
"""
import re
import time
import threading

_TAIL = re.compile(r"\s*\([^()]*\d[^()]*\)\s*$")      # " (0107)" at the end of a login


def sheet_name(login) -> str:
    """A login as a sheet prints it: 'Sanjay (0107)' -> 'Sanjay'.  Only for a LOGIN name
    (mes_admin.username), never for an operator's text."""
    s = str(login or "").strip()
    return _TAIL.sub("", s) or s


def stamp_name(stamp) -> str:
    """A saved sign stamp 'NAME (CODE) · 02-12-2026 14:45' -> 'NAME · 02-12-2026 14:45'."""
    s = str(stamp or "")
    if " · " in s:
        who, rest = s.split(" · ", 1)
        return f"{sheet_name(who)} · {rest}"
    return sheet_name(s) if s else s


# Saved copies (Control Board history, Hourly Sheet snapshots) hold the names as they were printed.
# They also hold operator text with codes, so only the exact coded LOGINS are changed in them.
_LOCK = threading.Lock()
_CACHE = {"at": 0.0, "pats": None}


def _coded_logins(cur) -> list:
    now = time.monotonic()
    with _LOCK:
        if _CACHE["pats"] is not None and now - _CACHE["at"] < 300:
            return _CACHE["pats"]
    cur.execute(r"SELECT username FROM mes_admin WHERE username ~ '\([^()]*[0-9][^()]*\)\s*$'")
    pats = []
    for r in cur.fetchall():
        login = str(r["username"] if isinstance(r, dict) else r[0]).strip()
        name = sheet_name(login)
        if not name or name == login:
            continue
        code = login[len(name):].strip()[1:-1].strip()          # "(0107)" -> "0107"
        pats.append(re.compile(r"(?<![\w])(" + re.escape(name) + r")\s*\(\s*" + re.escape(code) + r"\s*\)",
                               re.IGNORECASE))
    with _LOCK:
        _CACHE.update(at=now, pats=pats)
    return pats


def plain_tree(cur, obj):
    """Every coded login in a saved JSON copy -> its name (case as saved: 'SANJAY (0107)' -> 'SANJAY')."""
    pats = _coded_logins(cur)
    if not pats:
        return obj

    def fix(o):
        if isinstance(o, str):
            if "(" in o:
                for p in pats:
                    o = p.sub(lambda m: m.group(1), o)
            return o
        if isinstance(o, dict):
            return {k: fix(v) for k, v in o.items()}
        if isinstance(o, list):
            return [fix(v) for v in o]
        return o
    return fix(obj)

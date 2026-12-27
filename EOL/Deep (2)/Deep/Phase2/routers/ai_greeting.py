"""
MES Assistant greeting  (4-Dec-2026)

Operator: "isko id based — zone based id h to team based greeting + maan samman, kya chahiye sab puchega".
Answers who the login is and how its own lines are doing right now, so the chat panel opens with a
personal, respectful greeting:

    GET /api/ai/greeting  ->  {
        "kind": "team" | "person" | "plain",
        "name": "Seat Slider team" | "Sandeep ji" | "",
        "role": <login role>,
        "shift": "A" | "B" | "GAP",
        "lines": {"total": n, "running": [..], "stopped": [{"line", "status"}], "on_break": [..],
                  "no_shift": [..]},
        "suggest": [questions for this kind of login]
    }

Zone / team logins (role "operator": ss, rc, lp, sa, ysd, ywd) are greeted as the team of the zone(s)
their assigned lines are in; a person is greeted by name with "ji"; IDs that are not a name (admin, 334,
test) get a plain greeting, department IDs (Quality, 6sigma) their team.  The lines and their status are
the assistant's own (ai_local._scoped_lines / _live_rows = the Dashboard's realtime), so the greeting
always agrees with what the assistant answers.  Read-only.
"""
import re

from fastapi import APIRouter, Depends

from database import get_conn, dict_cursor
from auth import get_current_user

router = APIRouter(prefix="/api/ai", tags=["ai-greeting"])

_NOT_A_NAME = {"admin", "test", "user", "demo", "guest"}
_DEPT_IDS = {"quality": "Quality team", "6sigma": "6 Sigma team", "maint": "Maintenance team",
             "maintenance": "Maintenance team"}
_SUGGEST = {          # wordings the assistant answers per line, fast (checked 4-Dec)
    "team":     ["Today's production of my lines", "Which line has the most NG today?",
                 "Which line had the most breakdown today?", "Which line has the lowest OEE today?"],
    "leader":   ["Today's OEE summary", "Which line has the most NG today?",
                 "Which line had the most breakdown today?", "How many faults today?"],
    "incharge": ["Today's OEE summary", "Which line had the most breakdown today?",
                 "Which line has the lowest OEE today?", "Open PY bypass cases"],
    "quality":  ["Which line has the most NG today?", "Which line has the most NG this week?",
                 "Open PY bypass cases", "Today's OEE summary"],
    "admin":    ["Today's OEE summary", "Today's total production of the plant",
                 "Which line has the lowest OEE today?", "Which line had the most breakdown today?"],
}
_RUN, _BREAK = {"RUNNING"}, {"BREAK", "TEA_BREAK", "LUNCH_BREAK"}
_NO_SHIFT = {"NO_DATA", "SHIFT_CLOSED", "CLOSED", "GAP", "NO_SHIFT"}


def _title(s: str) -> str:
    return " ".join(w[:1].upper() + w[1:].lower() if w.isalpha() else w for w in s.split())


def _zone_title(z: str) -> str:
    z = (z or "").replace("_", " ").strip()
    if len(z) <= 4 and " " not in z:                     # a code such as YWD stays in capitals
        return z.upper()
    return _title(z) if z.isupper() or z.islower() else z


def who(user: dict, lines: list) -> tuple:
    """(kind, name) for the greeting."""
    uname = str((user or {}).get("username") or "").strip()
    role = str((user or {}).get("role") or "").lower()
    if role == "operator":                               # a zone / team panel login
        zones = sorted({l["zone_name"] for l in lines if l.get("zone_name")})
        if len(lines) == 1:
            return "team", f"{lines[0]['line_name']} team"
        if zones:
            return "team", " and ".join(_zone_title(z) for z in zones[:2]) + " team"
        return "team", (uname.upper() + " team") if uname else "team"
    base = re.sub(r"\s*\(\s*\d+\s*\)\s*$", "", uname).strip()      # "Sandeep (0108)" -> "Sandeep"
    low = base.lower()
    if low in _DEPT_IDS:
        return "team", _DEPT_IDS[low]
    if not base or low in _NOT_A_NAME or not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,40}", base):
        return "plain", ""
    return "person", _title(base) + " ji"


def _suggest_key(kind: str, role: str) -> str:
    if kind == "team":
        return "team"
    if role in ("admin", "plant_head"):
        return "admin"
    if role in ("quality_incharge",):
        return "quality"
    if role in ("leader",):
        return "leader"
    return "incharge"


@router.get("/greeting")
def greeting(user=Depends(get_current_user)):
    import ai_local
    with get_conn() as conn:
        cur = dict_cursor(conn)
        lines = ai_local._scoped_lines(cur, user) or []
        conn.rollback()
    kind, name = who(user, lines)
    day, shift = ai_local._prod_day_and_shift()
    live = ai_local._live_rows(lines) if lines and shift != "GAP" else {}
    # a line whose live read did not come back: its own row of the running shift (as stored)
    missing = [l for l in lines if l["id"] not in live] if shift != "GAP" else []
    if missing:
        from psycopg2 import sql as psql
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SET LOCAL statement_timeout = '5s'")
            for l in missing:
                try:
                    cur.execute(psql.SQL("SELECT operating_status FROM {} WHERE record_date = %s AND shift_name = %s "
                                         "ORDER BY updated_at DESC NULLS LAST LIMIT 1")
                                .format(psql.Identifier(l["db_table_name"])), (day, shift))
                    r = cur.fetchone()
                    if r and r.get("operating_status"):
                        live[l["id"]] = {"operating_status": r["operating_status"]}
                except Exception:
                    conn.rollback()
                    cur.execute("SET LOCAL statement_timeout = '5s'")
            conn.rollback()
    running, stopped, on_break, no_shift = [], [], [], []
    for l in lines:
        r = live.get(l["id"]) or {}
        st = str(r.get("operating_status") or "").upper()
        if not r or not st or st in _NO_SHIFT:
            no_shift.append(l["line_name"])
        elif st in _RUN:
            running.append(l["line_name"])
        elif st in _BREAK or "BREAK" == st:
            on_break.append(l["line_name"])
        else:
            stopped.append({"line": l["line_name"], "status": st.replace("_", " ").title()})
    role = str((user or {}).get("role") or "").lower()
    return {"kind": kind, "name": name, "role": role, "shift": shift,
            "lines": {"total": len(lines), "running": running, "stopped": stopped,
                      "on_break": on_break, "no_shift": no_shift},
            "suggest": _SUGGEST[_suggest_key(kind, role)]}

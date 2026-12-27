"""Red Bin Entry (16-Dec-2026, operator): the Red Bin portal's Rejection Entry form inside MES.

The page (mes-frontend/src/pages/RedBinEntry.jsx + src/redbin-entry/, ported from the portal) needs:
  * the masters: read here from the portal's DB (read-only, like Line Rejection), the same lists
    and order as the portal's own /rejection-entry page;
  * every portal call the form makes (save, scan lookup, station parts, names, photo, + Add model):
    sent to the portal's OWN API on :5760, signed in with the MES login of the portal, so the
    Red Bin number, containment, duplicate scan, part lock, PPM scope, QPR mail and the audit
    stay the portal's. Nothing is written to the portal's DB from here.

The MES login of the portal: a portal user (Masters -> Users, role Production Line Leader) whose
username + password sit in .secrets/redbin_entry.json (0600), written by
set_redbin_entry_login.py (Phase2) with a hidden prompt; never logged, never returned. When that
username is a portal "shared login" (src/lib/roles.ts SHARED_LOGINS), the portal records the
person entering (name + employee code, given on the MES page) on every record, like
production.team; otherwise the record carries the login's name and the Line Leader / Operator.

One portal session (12 h cookie) per person entering, kept in memory and renewed on a 401.
Only the calls in ALLOW pass; anything else is refused.
"""
import json
import os
import re
import threading
import time
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from auth import get_current_user
from database import get_conn, dict_cursor
from routers.redbin_lock import _redbin_conn

router = APIRouter(prefix="/api/redbin-entry", tags=["Red Bin Entry"])

RB_URL = os.environ.get("REDBIN_ENTRY_URL", "http://127.0.0.1:5760").rstrip("/")
SECRET_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".secrets", "redbin_entry.json")
PAGE_KEY = "redbin-entry"
# Roles that open the page without a Page Permissions tick (same list as AuthContext roleDefaultCanAccess).
DEFAULT_ROLES = {"production", "section_incharge", "production_incharge", "leader", "shift_incharge"}

# (method, portal path) the form may call. The portal checks its own roles on each.
ALLOW = {
    ("GET", "station-parts"),
    ("GET", "line-leaders"), ("POST", "line-leaders"),
    ("GET", "erp-names"),
    ("GET", "redbin/fitments"),
    ("POST", "redbin/scan-lookup"),
    ("POST", "redbin"),
    ("POST", "redbin/add-model"),
    ("POST", "attachments"),
}
MAX_BODY = 16 * 1024 * 1024            # the portal takes photos up to 15 MB
EMP_CODE_RE = re.compile(r"^[A-Za-z0-9./-]{1,20}$")
SESSION_S = 11 * 3600                  # the portal cookie lives 12 h
MES_ZONE_TO_RB = {"SEAT_SLIDER": "seat slider", "RECLINER": "recliner", "LOOP_PIPE": "loop pipe", "SUB_ASSEMBLY": "sub assembly"}


def _err(status: int, msg: str) -> JSONResponse:
    # The form reads data.error (the portal's shape), not FastAPI's detail.
    return JSONResponse({"error": msg}, status_code=status)


# ── who may use the page ────────────────────────────────────────────────────
def _level(user) -> str:
    """'full', 'read' or '' — Page Permissions first, then the role default."""
    role = (user or {}).get("role")
    if role in ("admin", "plant_head"):
        return "full"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT perm_level FROM mes_user_page_permissions WHERE user_id = %s AND page_key = %s",
                    ((user or {}).get("id"), PAGE_KEY))
        r = cur.fetchone()
        if not r:
            # Same rule as the frontend (AuthContext canAccess): once a login has ANY page granted, that list is
            # complete — the role default no longer applies.
            cur.execute("SELECT 1 FROM mes_user_page_permissions WHERE user_id = %s AND perm_level IN ('read', 'full') AND page_key NOT LIKE '%%::%%' LIMIT 1",
                        ((user or {}).get("id"),))
            if cur.fetchone():
                return ""
    if r:
        lv = r.get("perm_level") or ""
        return lv if lv in ("read", "full") else ""
    return "full" if role in DEFAULT_ROLES else ""


# ── the MES login of the portal ─────────────────────────────────────────────
_secret_cache = {"mtime": None, "cfg": None}


def _secret():
    try:
        st = os.stat(SECRET_FILE)
    except FileNotFoundError:
        return None
    if _secret_cache["mtime"] != st.st_mtime:
        try:
            with open(SECRET_FILE) as f:
                cfg = json.load(f)
            _secret_cache["cfg"] = cfg if cfg.get("username") and cfg.get("password") else None
        except Exception:
            _secret_cache["cfg"] = None
        _secret_cache["mtime"] = st.st_mtime
        _sessions.clear()                        # a new password: sign in again
    return _secret_cache["cfg"]


_sessions = {}                                   # (name, code, zone) -> (cookie, expires monotonic)
_sess_lock = threading.Lock()
_client = None


def _http():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(connect=3, read=45, write=30, pool=5),
                                    follow_redirects=False)
    return _client


def _emp_from(request: Request, user) -> dict:
    """The person entering, from the page (X-RB-Emp); {} when not given or not valid."""
    raw = request.headers.get("x-rb-emp") or ""
    try:
        d = json.loads(unquote(raw)) if raw else {}
    except Exception:
        d = {}
    name = re.sub(r"\s+", " ", str(d.get("name") or "")).strip()
    code = re.sub(r"\s+", "", str(d.get("code") or "")).strip()
    zone = str(d.get("zone") or "").strip() or "ALL"
    if not (2 <= len(name) <= 60) or not EMP_CODE_RE.match(code) or not re.match(r"^[A-Za-z0-9]{1,40}$", zone):
        return {}
    return {"name": name, "code": code, "zone": zone}


def _client_headers(request: Request) -> dict:
    ua = (request.headers.get("user-agent") or "")[:200]
    fwd = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")
    h = {"User-Agent": f"MES Red Bin Entry ({ua})" if ua else "MES Red Bin Entry"}
    if fwd:
        h["X-Forwarded-For"] = fwd.split(",")[0].strip()
    return h


async def _login(emp: dict, request: Request):
    """(cookie, None) or (None, JSONResponse)."""
    cfg = _secret()
    if not cfg:
        return None, _err(503, "The Red Bin login for MES is not set yet — ask the MES admin.")
    body = {"username": cfg["username"], "password": cfg["password"], "employeeName": emp["name"],
            "employeeCode": emp["code"], "workZoneId": emp["zone"]}
    try:
        r = await _http().post(RB_URL + "/api/auth/login", json=body, headers=_client_headers(request))
    except httpx.HTTPError:
        return None, _err(502, "Red Bin is not answering — nothing was saved. Try again in a minute.")
    if r.status_code != 200:
        try:
            msg = (r.json() or {}).get("error") or ""
        except Exception:
            msg = ""
        if r.status_code == 401:
            msg = "The Red Bin login for MES was refused (password changed?) — ask the MES admin."
        return None, _err(502, msg or f"Red Bin sign-in failed ({r.status_code}).")
    tok = None
    for v in r.headers.get_list("set-cookie"):
        if v.startswith("redbin_session="):
            tok = v.split(";", 1)[0].split("=", 1)[1]
    if not tok:
        return None, _err(502, "Red Bin sign-in gave no session.")
    with _sess_lock:
        if len(_sessions) > 500:
            _sessions.clear()
        _sessions[(emp["name"], emp["code"], emp["zone"])] = (tok, time.monotonic() + SESSION_S)
    return tok, None


async def _session(emp: dict, request: Request, fresh: bool = False):
    key = (emp["name"], emp["code"], emp["zone"])
    if not fresh:
        with _sess_lock:
            s = _sessions.get(key)
        if s and s[1] > time.monotonic() and _secret():
            return s[0], None
    return await _login(emp, request)


def _audit_save(user, emp, body: bytes, out: dict):
    try:
        rec = (out or {}).get("record") or {}
        try:
            sent = json.loads(body or b"{}")
        except Exception:
            sent = {}
        det = (f"Red Bin {rec.get('redBinNumber') or '?'} · qty {sent.get('qty')} · "
               f"{(sent.get('rejectionPlanType') or '').lower()} · by {emp.get('name')} ({emp.get('code')})")[:900]
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details, user_id, username)
                           VALUES ('REDBIN_ENTRY', 'redbin_record', 0, %s, %s, %s)""",
                        (det, (user or {}).get("id"), (user or {}).get("username")))
            conn.commit()
    except Exception as e:
        print(f"[RB-ENTRY] audit write failed: {str(e)[:120]}", flush=True)


ZONE_POSTS = {"redbin", "redbin/add-model", "line-leaders", "redbin/scan-lookup"}


def _zone_refused(user, body: bytes):
    rule = _zone_rule(user)
    if rule is None:
        return None
    try:
        zid = (json.loads(body or b"{}") or {}).get("zoneId")
    except Exception:
        zid = None
    if not zid:
        return None                                 # scan-lookup without a zone: the save is checked
    try:
        z = next((x for x in _masters()["zones"] if x["id"] == zid), None)
    except Exception:
        return _err(502, "Red Bin data could not be read — try again in a minute.")
    if z and rule(z.get("code")):
        return None
    return _err(403, "This zone is not given to your MES login — ask the MES admin (Admin → Users → Access → Red Bin Entry).")


# ── the proxy ───────────────────────────────────────────────────────────────
@router.api_route("/rb/{path:path}", methods=["GET", "POST"])
async def rb_proxy(path: str, request: Request, user=Depends(get_current_user)):
    method = request.method.upper()
    if (method, path) not in ALLOW:
        return _err(404, "Not available from MES.")
    lv = await run_in_threadpool(_level, user)
    if not lv or (method != "GET" and lv != "full"):
        return _err(403, "Red Bin Entry: " + ("no access for this login." if not lv else "view only for this login."))
    emp = _emp_from(request, user)
    if not emp:
        if method != "GET":
            return _err(400, "Enter your name and employee code at the top of the page first.")
        emp = {"name": f"MES {user.get('username')}"[:60], "code": "MES", "zone": "ALL"}
    body = b""
    if method == "POST":
        body = await request.body()
        if len(body) > MAX_BODY:
            return _err(413, "The file is too large (max 15 MB).")
        if path in ZONE_POSTS:                     # a zone this login is not given: refused here, never sent
            bad = await run_in_threadpool(_zone_refused, user, body)
            if bad:
                return bad
    hdrs = _client_headers(request)
    if request.headers.get("content-type"):
        hdrs["Content-Type"] = request.headers["content-type"]
    url = f"{RB_URL}/api/{path}"
    qs = request.url.query
    if qs:
        url += "?" + qs
    r = None
    for attempt in (0, 1):
        tok, bad = await _session(emp, request, fresh=attempt == 1)
        if bad:
            return bad
        try:
            r = await _http().request(method, url, content=body if method == "POST" else None,
                                      headers={**hdrs, "Cookie": f"redbin_session={tok}"})
        except httpx.TimeoutException:
            if method == "POST" and path == "redbin":
                return _err(504, "Red Bin did not answer in time — check Rejection History before saving again, the entry may already be saved.")
            return _err(504, "Red Bin did not answer in time — try again.")
        except httpx.HTTPError:
            return _err(502, "Red Bin is not answering — nothing was saved. Try again in a minute.")
        # The portal's middleware answers 401 before any route runs (session gone): sign in again once.
        if r.status_code != 401:
            break
        with _sess_lock:
            _sessions.pop((emp["name"], emp["code"], emp["zone"]), None)
    ctype = r.headers.get("content-type") or "application/json"
    if method == "POST" and path == "redbin" and r.status_code == 200:
        try:
            await run_in_threadpool(_audit_save, user, emp, body, r.json())
        except Exception:
            pass
    return Response(content=r.content, status_code=r.status_code, media_type=ctype.split(";")[0],
                    headers={"Cache-Control": "no-store"})


# ── masters (the portal DB, read-only) ──────────────────────────────────────
_mcache = {"at": 0.0, "data": None}
_mlock = threading.Lock()


def _line_key(name: str):
    n = (name or "").strip()
    rank = 0 if re.match(r"^line[\s-]*\d+", n, re.I) else 2 if re.match(r"^\d", n) else 1
    # numeric-aware, case-insensitive (the portal's localeCompare numeric / base)
    parts = [(0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.findall(r"\d+|\D+", n)]
    return (rank, parts)


def _load_masters() -> dict:
    c = _redbin_conn()
    try:
        k = c.cursor()

        def rows(sql):
            k.execute(sql)
            cols = [d[0] for d in k.description]
            return [dict(zip(cols, r)) for r in k.fetchall()]

        zones = rows('SELECT id, name, code FROM "Zone" WHERE active ORDER BY name')
        lines = rows('SELECT id, name, "zoneId" FROM "ProductionLine" WHERE active ORDER BY name')
        lines.sort(key=lambda x: _line_key(x["name"]))
        machines = rows('SELECT id, name, "zoneId" FROM "Machine" WHERE active ORDER BY name')
        models = rows('SELECT id, name FROM "ModelMaster" WHERE active ORDER BY name')
        parts = rows('SELECT id, "partCode", "partName", models FROM "Part" WHERE active ORDER BY "partName"')
        shifts = rows('SELECT id, name, "zoneId" FROM "Shift" WHERE active ORDER BY name')
        defects = rows('SELECT id, name, category, "zoneName" FROM "Defect" WHERE active ORDER BY name')
        reasons = rows('SELECT id, name FROM "RejectionReason" WHERE active ORDER BY name')
        lmm = {}
        for r in rows('SELECT zone, line, model FROM "LineModelMap"'):
            lmm.setdefault(r["zone"], {}).setdefault(r["line"], []).append(r["model"])
        zmm = {}
        for r in rows('SELECT "zoneId", "modelId" FROM "ModelZone"'):
            zmm.setdefault(r["zoneId"], []).append(r["modelId"])
        return {"zones": zones, "lines": lines, "machines": machines, "models": models, "parts": parts,
                "shifts": shifts, "defects": defects, "reasons": reasons,
                "lineModelMap": lmm, "zoneModelMap": zmm}
    finally:
        try:
            c.rollback()
            c.close()
        except Exception:
            pass


def _masters(force: bool = False) -> dict:
    with _mlock:
        if force or not _mcache["data"] or time.time() - _mcache["at"] > 60:
            _mcache["data"] = _load_masters()
            _mcache["at"] = time.time()
        return _mcache["data"]


# ── zones per login (16-Dec-2026, operator: "module per part selectable in admin assign") ─────────────────────
# Admin → Users → Access → Red Bin Entry lists one module per Red Bin zone, key "zone-<code>" (zone-z1 … zone-z7,
# mes-frontend/src/utils/pageModules.js).  Same rule as the Access panel (AuthContext canAccessModule): a zone's own
# row decides (Show / Hide); a zone with no row shows only while no zone of the page is set to Show.  Admin: all.
ZONE_MOD = PAGE_KEY + "::zone-"


def _zone_rule(user):
    """None = every zone, else a test code -> bool."""
    if (user or {}).get("role") in ("admin", "plant_head"):
        return None
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT page_key, perm_level FROM mes_user_page_permissions WHERE user_id = %s AND page_key LIKE %s",
                    ((user or {}).get("id"), ZONE_MOD + "%"))
        m = {r["page_key"][len(ZONE_MOD):].lower(): (r["perm_level"] or "") for r in cur.fetchall()}
    if not m:
        return None
    granted = any(v in ("read", "full") for v in m.values())
    return lambda code: (m[(code or "").lower()] in ("read", "full")) if (code or "").lower() in m else not granted


def _short(zone_name: str) -> str:
    return re.sub(r"^Zone\s*\d+\s*-\s*", "", zone_name or "").strip().lower()


def _for_login(data: dict, rule) -> dict:
    """The masters cut down to the login's zones (lists that belong to a zone; models / parts / reasons are shared)."""
    if rule is None:
        return data
    zones = [z for z in data["zones"] if rule(z.get("code"))]
    ids = {z["id"] for z in zones}
    shorts = {_short(z["name"]) for z in zones}
    inz = lambda x: not x.get("zoneId") or x["zoneId"] in ids
    return {**data, "zones": zones,
            "lines": [x for x in data["lines"] if inz(x)],
            "machines": [x for x in data["machines"] if inz(x)],
            "shifts": [x for x in data["shifts"] if inz(x)],
            "defects": [x for x in data["defects"] if not x.get("zoneName") or x["zoneName"].strip().lower() in shorts],
            "lineModelMap": {k: v for k, v in data["lineModelMap"].items() if (k or "").strip().lower() in shorts},
            "zoneModelMap": {k: v for k, v in data["zoneModelMap"].items() if k in ids}}


def _defaults(user, zones) -> dict:
    """The page's starting zone (the login's lines, when they are all in one zone) and the name /
    employee code it offers for the person entering."""
    zone_id, code = "", ""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT DISTINCT upper(z.zone_name) AS z FROM mes_operator_lines ol
                         JOIN mes_lines l ON l.id = ol.line_id JOIN mes_zones z ON z.id = l.zone_id
                        WHERE ol.admin_id = %s""", (user.get("id"),))
        zs = [r["z"] for r in cur.fetchall()]
        cur.execute("SELECT employee_code FROM mes_leader_meta WHERE admin_id = %s", (user.get("id"),))
        r = cur.fetchone()
        code = ((r or {}).get("employee_code") or "").strip()
    if len(zones) == 1:                              # one zone for this login: start on it
        zone_id = zones[0]["id"]
    elif len(zs) == 1 and zs[0] in MES_ZONE_TO_RB:
        want = MES_ZONE_TO_RB[zs[0]]
        for z in zones:
            short = re.sub(r"^Zone\s*\d+\s*-\s*", "", z["name"]).strip().lower()
            if short == want:
                zone_id = z["id"]
    return {"zoneId": zone_id, "employeeCode": code if EMP_CODE_RE.match(code or "") else ""}


@router.get("/masters")
def masters(fresh: int = 0, user=Depends(get_current_user)):
    lv = _level(user)
    if not lv:
        return _err(403, "Red Bin Entry: no access for this login.")
    try:
        data = _masters(force=bool(fresh))
    except Exception as e:
        print(f"[RB-ENTRY] masters failed: {str(e)[:160]}", flush=True)
        return _err(502, "Red Bin data could not be read — try again in a minute.")
    rule = _zone_rule(user)
    data = _for_login(data, rule)
    return {**data, "level": lv, "defaults": _defaults(user, data["zones"]), "zoneLimited": rule is not None,
            "configured": bool(_secret()), "isAdmin": user.get("role") in ("admin", "plant_head")}

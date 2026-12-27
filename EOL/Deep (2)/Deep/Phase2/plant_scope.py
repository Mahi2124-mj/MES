"""
plant_scope.py — two plants, Bawal 1 and Bawal 2 (21-Dec-2026).

Operator: "mera second plant bhi h Bawal 2 add kr de and also a option in Bawal 2 for line shift ki m add kru
ya fir koi line zone 1 se 2 me gya h or vo sara data new plant me hi dikhe".  Choices (21-Dec): old data split
by the move date; the login decides the plant (admin gets a switch); names Bawal 1 + Bawal 2.

Which plant a request sees (user_plant):
  * admin / plant_head ........ the plant picked in the side menu (X-MES-Plant header), else its own plant
  * every other login ......... its own plant (mes_admin.plant_id; NULL = Bawal 1); the header is ignored
  * no login (TV wallboards) .. X-MES-Plant (the TV page URL's ?plant=N), default Bawal 1

Which plant / zone a line belongs to on a production date (08:30 -> 08:30): mes_line_moves.  A move "from
date D" puts the line in the new plant + zone from D on; the days before D stay with the old plant + zone.
A line that never moved belongs to mes_lines.plant_id / zone_id on every date.
"""
import contextvars
import threading
import time
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from database import get_conn, dict_cursor

DEFAULT_PLANT = 1
SWITCH_ROLES = ("admin", "plant_head")
IST = ZoneInfo("Asia/Kolkata")
TTL_S = 30.0

_req_plant = contextvars.ContextVar("mes_req_plant", default=None)
print("[PLANT] plant_scope loaded (Bawal 1 / Bawal 2, 21-Dec-2026)", flush=True)


class PlantHeaderMiddleware:
    """Pure ASGI middleware: remembers this request's X-MES-Plant header for user_plant()."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        v = None
        for k, val in scope.get("headers") or ():
            if k == b"x-mes-plant":
                s = val.decode("latin-1").strip()
                v = int(s) if s.isdigit() else None
                break
        tok = _req_plant.set(v)
        try:
            await self.app(scope, receive, send)
        finally:
            _req_plant.reset(tok)


# ── cached tables (30 s; a move clears it at once) ──────────────────────────────────────────────────
_lock = threading.Lock()
_snap = None            # (monotonic time, plants {id: row}, lines {id: (plant_id, zone_id)}, moves {line_id: [rows]})


def invalidate() -> None:
    global _snap
    with _lock:
        _snap = None


def _load():
    global _snap
    s = _snap
    if s and time.monotonic() - s[0] < TTL_S:
        return s
    plants, lines, moves = {}, {}, {}
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, plant_code, plant_name, is_active FROM mes_plants ORDER BY id")
        for r in cur.fetchall():
            plants[r["id"]] = dict(r)
        cur.execute("SELECT id, plant_id, zone_id FROM mes_lines")
        for r in cur.fetchall():
            lines[r["id"]] = (r["plant_id"], r["zone_id"])
        try:
            cur.execute("""SELECT id, line_id, from_plant_id, from_zone_id, to_plant_id, to_zone_id, from_date
                             FROM mes_line_moves ORDER BY line_id, from_date, id""")
            for r in cur.fetchall():
                moves.setdefault(r["line_id"], []).append(dict(r))
        except Exception:
            moves = {}          # table not made yet: nothing has moved
        conn.rollback()
    s = (time.monotonic(), plants, lines, moves)
    with _lock:
        _snap = s
    return s


def prod_today(now: Optional[datetime] = None) -> date:
    """Production date (08:30 -> 08:30) of now."""
    t = now or datetime.now(IST)
    t = t.astimezone(IST) if t.tzinfo else t
    return (t - timedelta(hours=8, minutes=30)).date()


def parse_day(v) -> Optional[date]:
    """'YYYY-MM-DD' / 'DD-MM-YYYY' / date / datetime / None -> date or None."""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


# ── plants ──────────────────────────────────────────────────────────────────────────────────────────
def plants_list() -> list:
    """Active plants, [{id, code, name}] by id."""
    _t, plants, _l, _m = _load()
    return [{"id": p["id"], "code": p["plant_code"], "name": p["plant_name"]}
            for p in plants.values() if p["is_active"]]


def plant_name(plant_id) -> str:
    p = _load()[1].get(plant_id)
    return p["plant_name"] if p else ""


def can_switch(user) -> bool:
    return bool(user) and user.get("role") in SWITCH_ROLES


def home_plant(user) -> int:
    """The login's own plant (Admin -> Users), Bawal 1 when not set."""
    ok = {p["id"] for p in plants_list()}
    p = (user or {}).get("plant_id")
    return p if p in ok else DEFAULT_PLANT


def user_plant(user=None) -> int:
    """The plant this request sees (see the module text)."""
    ok = {p["id"] for p in plants_list()}
    if user and not can_switch(user):
        p = user.get("plant_id")
        return p if p in ok else DEFAULT_PLANT
    h = _req_plant.get()
    if h in ok:
        return h
    return home_plant(user) if user else DEFAULT_PLANT


# ── lines on dates ──────────────────────────────────────────────────────────────────────────────────
def line_segments(line_id: int) -> list:
    """[{start, end, plant_id, zone_id}] in date order; start/end inclusive production dates, None = open."""
    _t, _p, lines, moves = _load()
    mv = moves.get(line_id)
    if not mv:
        pz = lines.get(line_id, (None, None))
        return [{"start": None, "end": None, "plant_id": pz[0], "zone_id": pz[1]}]
    segs, start = [], None
    home = (mv[0]["from_plant_id"], mv[0]["from_zone_id"])
    for m in mv:
        end = m["from_date"] - timedelta(days=1)
        if start is None or start <= end:
            segs.append({"start": start, "end": end, "plant_id": home[0], "zone_id": home[1]})
        home, start = (m["to_plant_id"], m["to_zone_id"]), m["from_date"]
    segs.append({"start": start, "end": None, "plant_id": home[0], "zone_id": home[1]})
    return segs


def line_home(line_id: int, d=None) -> tuple:
    """(plant_id, zone_id) of the line on production date d (default today)."""
    d = parse_day(d) or prod_today()
    for s in line_segments(line_id):
        if (s["start"] is None or s["start"] <= d) and (s["end"] is None or d <= s["end"]):
            return s["plant_id"], s["zone_id"]
    return _load()[2].get(line_id, (None, None))


def line_days(line_id: int, d0, d1, plant_id: Optional[int] = None, zone_id: Optional[int] = None) -> list:
    """[(a, b)] inclusive date ranges inside [d0, d1] when the line was in plant_id (and zone_id if given)."""
    d0, d1 = parse_day(d0), parse_day(d1)
    out = []
    for s in line_segments(line_id):
        if plant_id is not None and s["plant_id"] != plant_id:
            continue
        if zone_id is not None and s["zone_id"] != zone_id:
            continue
        a = s["start"] if d0 is None else (d0 if s["start"] is None else max(d0, s["start"]))
        b = s["end"] if d1 is None else (d1 if s["end"] is None else min(d1, s["end"]))
        if a is None or b is None or a <= b:
            out.append((a, b))
    return out


def plant_line_ids(plant_id: int, d0=None, d1=None) -> set:
    """Lines that belong to plant_id on any production date in [d0, d1] (both None = today)."""
    d0, d1 = parse_day(d0), parse_day(d1)
    if d0 is None and d1 is None:
        d0 = d1 = prod_today()
    elif d0 is None:
        d0 = d1
    elif d1 is None:
        d1 = d0
    return {lid for lid in _load()[2] if line_days(lid, d0, d1, plant_id=plant_id)}


def moved_line_ids() -> set:
    """Lines with at least one recorded move (only these need the date split)."""
    return set(_load()[3])

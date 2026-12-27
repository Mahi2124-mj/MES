"""
routers/power_cut.py — plant power cuts as their own loss ("Power cut").  2026-12-03.

Operator (3-Dec): "power cut hoti hai toh production band ho jati hai, power resume hone par air
pressure low etc. ki wajah se start hone me time lagta hai aur system usko speed loss me count karta
hai (koi andon call nahi hui)".  Choices: an own loss type "Power cut" (Hourly Sheet / dashboard;
Track Record under Others), restart allowance = production resumes in 4-5 min (RESTART_MAX), no
automatic 4M circle.

Detection (background-leader thread, no collector change, no PLC session):
  * every POLL_S seconds every active line's MAIN PLC is pinged (ICMP only — an MC / SLMP socket is
    never opened, FX5 PLCs allow one session);
  * a PLC is DOWN after MISS_N misses in a row (since its first miss), UP again on the first answer;
  * a POWER CUT = at least MIN_DOWN PLCs and half of all monitored ones, in 2+ zones, down together
    (first misses within CLUSTER_S of each other).  One line or one switch dropping out never counts;
  * per line in the cut: down_at = its PLC's first miss, up_at = its first answer again;
    end_at = its first OK part after up_at, at most up_at + RESTART_MAX (air pressure, homing);
  * a line whose ct_log shows a burst of parts right after up_at made parts during the outage (a
    network drop, not a power cut): its window is cancelled.

Tables (own, created once): mes_power_event, mes_power_cut.  Readers use power_ivs() — read-only,
never DDL; no table = no power cut.
GET /api/power-cuts?days=7   events with their lines (any logged-in user)
"""
from __future__ import annotations

import math
import subprocess
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query

from auth import get_current_user
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/power-cuts", tags=["power-cuts"])

POLL_S = 10
MISS_N = 2
MIN_DOWN = 6
CLUSTER_S = 120
RESTART_MAX = timedelta(minutes=5)       # operator: production resumes in 4-5 min
CLOSE_FRAC = 0.8                         # event ends when 80 % of its PLCs answer again
BURST_N, BURST_S = 3, 60                 # parts within 60 s of up_at = made during the outage
EVENT_MAX = timedelta(hours=4)

_ready = False


def _ensure() -> bool:
    """Create the two tables once (new tables only; own short transaction)."""
    global _ready
    if _ready:
        return True
    try:
        with get_conn() as c:
            cur = c.cursor()
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("""CREATE TABLE IF NOT EXISTS mes_power_event (
                               id SERIAL PRIMARY KEY, started_at TIMESTAMP NOT NULL, ended_at TIMESTAMP,
                               plcs INTEGER, down INTEGER, zones INTEGER, note TEXT,
                               created_at TIMESTAMP DEFAULT now())""")
            cur.execute("""CREATE TABLE IF NOT EXISTS mes_power_cut (
                               id SERIAL PRIMARY KEY, event_id INTEGER NOT NULL, line_id INTEGER NOT NULL,
                               plc_ip TEXT, down_at TIMESTAMP NOT NULL, up_at TIMESTAMP, end_at TIMESTAMP,
                               end_why TEXT, cancelled BOOLEAN DEFAULT FALSE, note TEXT,
                               created_at TIMESTAMP DEFAULT now(), UNIQUE (event_id, line_id))""")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_power_cut_line ON mes_power_cut (line_id, down_at)")
            c.commit()
        _ready = True
        print("[POWER] tables ready", flush=True)
    except Exception as e:
        print(f"[POWER] table setup failed: {str(e)[:120]}", flush=True)
    return _ready


# ── reading (loss calculations) ────────────────────────────────────────────
def power_ivs(cur, line_id: int, t0: datetime, t1: datetime) -> list:
    """[(a, b)] naive datetimes: this line's power-cut windows inside [t0, t1], merged.
    Read-only; [] when the table does not exist."""
    try:
        cur.execute("SELECT to_regclass('mes_power_cut') IS NOT NULL AS t")
        if not (cur.fetchone() or {}).get("t"):
            return []
        cur.execute("""SELECT down_at, up_at, end_at FROM mes_power_cut
                        WHERE line_id = %s AND NOT COALESCE(cancelled, FALSE)
                          AND down_at < %s AND COALESCE(end_at, now()::timestamp) > %s
                        ORDER BY down_at""", (line_id, t1, t0))
        rows = cur.fetchall()
    except Exception:
        return []
    now = datetime.now()
    out = []
    for r in rows:
        a = r["down_at"]
        b = r["end_at"] or ((r["up_at"] + RESTART_MAX) if r["up_at"] else now)
        a, b = max(a, t0), min(b, t1, now)
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def overlap_s(a: datetime, b: datetime, ivs: list) -> float:
    return sum(max(0.0, (min(b, y) - max(a, x)).total_seconds()) for x, y in ivs)


def cut_pieces(pieces: list, ivs: list) -> list:
    """(a, b, cat) pieces with the power-cut intervals taken out."""
    if not ivs:
        return list(pieces)
    out = []
    for p in pieces:
        a, b = p[0], p[1]
        segs = [(a, b)]
        for x, y in ivs:
            nxt = []
            for s, e in segs:
                if y <= s or x >= e:
                    nxt.append((s, e))
                    continue
                if s < x:
                    nxt.append((s, x))
                if y < e:
                    nxt.append((y, e))
            segs = nxt
        out.extend((s, e) + tuple(p[2:]) for s, e in segs if e > s)
    return out


# ── monitor (background leader) ────────────────────────────────────────────
def _ping(ip: str) -> bool:
    try:
        r = subprocess.run(["ping", "-c", "1", "-W", "1", ip], capture_output=True, text=True, timeout=4)
        return r.returncode == 0 and "ttl=" in (r.stdout or "").lower()
    except Exception:
        return False


class _Monitor:
    def __init__(self):
        self.plcs = {}           # ip -> {"line_id", "zone_id"}
        self.state = {}          # ip -> {"miss": n, "first_miss": dt|None, "down": bool}
        self.event = None        # {"id", "start", "ips": set()}
        self.loaded_at = 0.0
        self.pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="power-ping")

    def load(self):
        with get_conn() as c:
            cur = dict_cursor(c)
            cur.execute("""SELECT l.id AS line_id, l.zone_id, TRIM(pc.plc_ip) AS ip
                             FROM mes_lines l JOIN mes_plc_configs pc ON pc.line_id = l.id AND pc.parent_plc_id IS NULL
                            WHERE l.is_active IS NOT FALSE AND COALESCE(TRIM(pc.plc_ip), '') <> ''""")
            plcs = {r["ip"]: {"line_id": r["line_id"], "zone_id": r["zone_id"]} for r in cur.fetchall()}
            if self.event is None:                     # an event left open by a restart
                cur.execute("SELECT id, started_at FROM mes_power_event WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1")
                ev = cur.fetchone()
                if ev:
                    cur.execute("SELECT plc_ip FROM mes_power_cut WHERE event_id = %s", (ev["id"],))
                    self.event = {"id": ev["id"], "start": ev["started_at"], "ips": {r["plc_ip"] for r in cur.fetchall()}}
                    print(f"[POWER] resumed open event #{ev['id']} from {ev['started_at']:%H:%M:%S}", flush=True)
            c.rollback()
        self.plcs = plcs
        self.loaded_at = _time.time()

    def poll(self):
        if _time.time() - self.loaded_at > 600 or not self.plcs:
            self.load()
        now = datetime.now()
        ips = list(self.plcs)
        res = dict(zip(ips, self.pool.map(_ping, ips)))
        for ip, ok in res.items():
            s = self.state.setdefault(ip, {"miss": 0, "first_miss": None, "down": False})
            if ok:
                if s["down"]:
                    self.came_up(ip, now)
                s.update(miss=0, first_miss=None, down=False)
            else:
                s["miss"] += 1
                if s["first_miss"] is None:
                    s["first_miss"] = now
                if s["miss"] >= MISS_N:
                    s["down"] = True
        self.check_event(now)
        self.finalize(now)

    def check_event(self, now):
        down = {ip: s for ip, s in self.state.items() if s["down"] and ip in self.plcs}
        if self.event is None:
            if not down:
                return
            # the largest group of PLCs that went silent within CLUSTER_S of each other (a PLC that has
            # been offline for hours must not anchor the window)
            fm = sorted((s["first_miss"], ip) for ip, s in down.items())
            best, j = [], 0
            for i in range(len(fm)):
                while (fm[i][0] - fm[j][0]).total_seconds() > CLUSTER_S:
                    j += 1
                if i - j + 1 > len(best):
                    best = fm[j:i + 1]
            first = best[0][0]
            cluster = {ip for _, ip in best}
            zones = {self.plcs[ip]["zone_id"] for ip in cluster}
            need = max(MIN_DOWN, math.ceil(0.5 * len(self.plcs)))
            if len(cluster) >= need and len(zones) >= 2:
                self.open_event(first, cluster, zones)
            return
        ev = self.event
        late = {ip for ip, s in down.items() if ip not in ev["ips"]
                and abs((s["first_miss"] - ev["start"]).total_seconds()) <= CLUSTER_S}   # not one offline for hours
        if late:
            self.add_lines(late)
        back = sum(1 for ip in ev["ips"] if not self.state.get(ip, {}).get("down"))
        if back >= CLOSE_FRAC * len(ev["ips"]) or now - ev["start"] > EVENT_MAX:
            self.close_event(now)

    def open_event(self, first, cluster, zones):
        with get_conn() as c:
            cur = dict_cursor(c)
            cur.execute("""INSERT INTO mes_power_event (started_at, plcs, down, zones, note)
                           VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                        (first, len(self.plcs), len(cluster), len(zones), "auto (PLC ping)"))
            eid = cur.fetchone()["id"]
            c.commit()
        self.event = {"id": eid, "start": first, "ips": set()}
        print(f"[POWER] power cut #{eid}: {len(cluster)}/{len(self.plcs)} main PLCs in {len(zones)} zones "
              f"down since {first:%H:%M:%S}", flush=True)
        self.add_lines(cluster)

    def add_lines(self, ips):
        with get_conn() as c:
            cur = c.cursor()
            for ip in ips:
                p = self.plcs[ip]
                cur.execute("""INSERT INTO mes_power_cut (event_id, line_id, plc_ip, down_at)
                               VALUES (%s, %s, %s, %s) ON CONFLICT (event_id, line_id) DO NOTHING""",
                            (self.event["id"], p["line_id"], ip, self.state[ip]["first_miss"]))
            c.commit()
        self.event["ips"] |= set(ips)

    def came_up(self, ip, now):
        if self.event is None or ip not in self.event["ips"]:
            return
        with get_conn() as c:
            cur = c.cursor()
            cur.execute("""UPDATE mes_power_cut SET up_at = %s
                            WHERE event_id = %s AND plc_ip = %s AND up_at IS NULL""", (now, self.event["id"], ip))
            c.commit()

    def close_event(self, now):
        ev = self.event
        with get_conn() as c:
            cur = c.cursor()
            cur.execute("UPDATE mes_power_event SET ended_at = %s WHERE id = %s", (now, ev["id"]))
            # a PLC still silent when the plant has power again: the power was back by now
            cur.execute("""UPDATE mes_power_cut SET up_at = %s, note = 'PLC still offline when power returned'
                            WHERE event_id = %s AND up_at IS NULL""", (now, ev["id"]))
            c.commit()
        print(f"[POWER] power cut #{ev['id']} over at {now:%H:%M:%S} "
              f"({(now - ev['start']).total_seconds() / 60:.1f} min, {len(ev['ips'])} lines)", flush=True)
        self.event = None

    def finalize(self, now):
        """end_at = first OK part after up_at (max up_at + RESTART_MAX); a parts burst right
        after up_at = parts made during the outage = not a power cut for that line."""
        with get_conn() as c:
            cur = dict_cursor(c)
            cur.execute("""SELECT p.id, p.line_id, p.up_at, l.db_table_name AS tbl FROM mes_power_cut p
                             JOIN mes_lines l ON l.id = p.line_id
                            WHERE p.up_at IS NOT NULL AND p.end_at IS NULL AND NOT COALESCE(p.cancelled, FALSE)""")
            todo = cur.fetchall()
            for r in todo:
                t = (r["tbl"] or "") + "_ct_log"
                end, why, cancel = None, None, False
                cur.execute("SELECT to_regclass(%s) AS t", (t,))
                if (cur.fetchone() or {}).get("t"):
                    cur.execute(f"""SELECT ts FROM {t} WHERE ts > %s AND ts <= %s AND NOT COALESCE(is_ng, FALSE)
                                     ORDER BY ts LIMIT %s""", (r["up_at"], r["up_at"] + RESTART_MAX, BURST_N))
                    ts = [x["ts"] for x in cur.fetchall()]
                    if len(ts) >= BURST_N and (ts[-1] - r["up_at"]).total_seconds() <= BURST_S \
                            and (ts[-1] - ts[0]).total_seconds() <= 10:
                        cancel = True
                    elif ts:
                        end, why = ts[0], "first OK part"
                if not cancel and end is None and now >= r["up_at"] + RESTART_MAX:
                    end, why = r["up_at"] + RESTART_MAX, "restart allowance"
                if cancel:
                    cur.execute("""UPDATE mes_power_cut SET cancelled = TRUE, note = 'parts made during the outage'
                                    WHERE id = %s""", (r["id"],))
                elif end is not None:
                    cur.execute("UPDATE mes_power_cut SET end_at = %s, end_why = %s WHERE id = %s", (end, why, r["id"]))
            c.commit()


def start_power_monitor() -> None:
    def _loop():
        _time.sleep(30)
        if not _ensure():
            return
        mon = _Monitor()
        print(f"[POWER] monitor started (every {POLL_S}s)", flush=True)
        while True:
            t0 = _time.time()
            try:
                mon.poll()
            except Exception as e:
                print(f"[POWER] poll error: {str(e)[:160]}", flush=True)
            _time.sleep(max(1.0, POLL_S - (_time.time() - t0)))
    threading.Thread(target=_loop, name="power-monitor", daemon=True).start()


@router.get("")
def list_power_cuts(days: int = Query(7, ge=1, le=60), user=Depends(get_current_user)):
    with get_conn() as c:
        cur = dict_cursor(c)
        cur.execute("SELECT to_regclass('mes_power_event') IS NOT NULL AS t")
        if not (cur.fetchone() or {}).get("t"):
            return {"events": []}
        cur.execute("""SELECT * FROM mes_power_event WHERE started_at >= now() - %s * INTERVAL '1 day'
                        ORDER BY started_at DESC""", (days,))
        evs = [dict(r) for r in cur.fetchall()]
        for e in evs:
            cur.execute("""SELECT p.line_id, l.line_name, p.down_at, p.up_at, p.end_at, p.end_why, p.cancelled, p.note
                             FROM mes_power_cut p JOIN mes_lines l ON l.id = p.line_id
                            WHERE p.event_id = %s ORDER BY l.line_name""", (e["id"],))
            e["lines"] = [dict(r) for r in cur.fetchall()]
        c.rollback()
    return {"events": evs}

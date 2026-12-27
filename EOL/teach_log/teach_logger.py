#!/usr/bin/env python3
"""Recliner robot TEACH-MODE log - who taught the robot (12-Dec-2026, operator).

The PLC of each Recliner robot cell counts every entry into teach mode (machines.json: D6003, or
D6005 / D7005 on the 2-station RC-01). Each teach entry comes with a biometric punch on that machine's
eSSL terminal (hard-wired; never before the entry), and the PLC resets the count with L110 at shift end.

This service, separate from MES and from Maintenance_DX (neither is changed):
  * reads ONLY that one register per PLC every POLL_S seconds, own MC4E connection, never writes;
  * an increase (confirmed by a second read) = a teach entry -> saved in teach_log.db (SQLite here);
    a drop = the L110 reset, saved as 'reset';
  * matches each teach entry to the punch on the same machine's terminal around it (the eSSL
    punches are in maintenance_db essl_punch, read-only) -> the teaching person;
  * serves the page + JSON on :PORT (LAN).

Run: systemctl --user {status,restart} teach-log   ·   log: journalctl --user -u teach-log -f
"""
import datetime as dt
import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import psycopg2
import pymcprotocol

HERE = os.path.dirname(os.path.abspath(__file__))
MES_PHASE2 = os.environ.get("MES_PHASE2", os.path.join(os.path.dirname(HERE), "Deep (2)", "Deep", "Phase2"))
PORT = int(os.environ.get("TEACH_PORT", "7495"))
POLL_S = float(os.environ.get("TEACH_POLL_S", "3"))
RETRY_S = 30                       # PLC not reachable: try again after this
# The punch comes WITH the teach entry, never before it (operator, 15-12-2026); on 14-12 it reached the server 1-2 min
# after the count rose (YNC_RC_01 +60 s, YSD_RC_02 +2 min, YHB_RC_01 +2 min 9 s). So: a punch up to 5 min after the
# count ("look up to 5 minutes after"); 30 s before only as slack for the 3-s PLC read and the terminal clock offset.
BEFORE_S = int(os.environ.get("TEACH_MATCH_BEFORE_S", "30"))
AFTER_S = int(os.environ.get("TEACH_MATCH_AFTER_S", "300"))
MAX_VALUE = 30000                  # above this a read is junk, not a count
DB_PATH = os.path.join(HERE, "teach_log.db")

CFG = json.load(open(os.path.join(HERE, "machines.json"), encoding="utf-8"))["machines"]
_db_lock = threading.Lock()
STATUS = {m["machine"]: {"connected": False, "value": None, "read_at": None, "error": None} for m in CFG}


def log(msg):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def now_s():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ local store (SQLite)
def db():
    c = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


with _db_lock:
    _c = db()
    _c.execute("""CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY, ts TEXT NOT NULL, machine TEXT NOT NULL, line TEXT, plc_ip TEXT,
        register TEXT, before INTEGER, after INTEGER, kind TEXT NOT NULL)""")   # kind: teach | reset
    _c.execute("CREATE INDEX IF NOT EXISTS events_ts ON events(ts)")
    _c.commit()
    _c.close()


def save(m, before, after, kind):
    with _db_lock:
        c = db()
        c.execute("INSERT INTO events (ts, machine, line, plc_ip, register, before, after, kind) VALUES (?,?,?,?,?,?,?,?)",
                  (now_s(), m["machine"], m["line"], m["plc_ip"], m["register"], before, after, kind))
        c.commit()
        c.close()


# ------------------------------------------------------------------ PLC readers (read-only)
class Reader(threading.Thread):
    def __init__(self, m):
        super().__init__(daemon=True, name=m["machine"])
        self.m = m
        self.last = None              # last confirmed value; None = not seeded yet (start / reconnect)

    def read(self, plc):
        v = int(plc.batchread_wordunits(headdevice=self.m["register"], readsize=1)[0])
        if v < 0 or v > MAX_VALUE:
            raise ValueError(f"junk value {v}")
        return v

    def run(self):
        st = STATUS[self.m["machine"]]
        while True:
            plc = pymcprotocol.Type4E()
            try:
                plc.soc_timeout = 3
                plc.connect(self.m["plc_ip"], int(self.m.get("plc_port", 5002)))
                st.update(connected=True, error=None)
                self.last = None
                while True:
                    v = self.read(plc)
                    if self.last is None:
                        self.last = v
                        log(f"{self.m['machine']}: {self.m['register']} = {v} (start value, not an event)")
                    elif v != self.last:
                        time.sleep(0.3)
                        if self.read(plc) == v:          # a second read must agree: one junk read is never an event
                            if v > self.last:
                                save(self.m, self.last, v, "teach")
                                log(f"{self.m['machine']}: TEACH {self.last} -> {v}")
                            else:
                                save(self.m, self.last, v, "reset")
                                log(f"{self.m['machine']}: reset {self.last} -> {v}")
                            self.last = v
                    st.update(value=self.last, read_at=now_s())
                    time.sleep(POLL_S)
            except Exception as e:
                st.update(connected=False, error=f"{type(e).__name__}: {e}"[:120])
                log(f"{self.m['machine']}: PLC {self.m['plc_ip']} not readable ({type(e).__name__}: {e}) - retry in {RETRY_S} s")
            finally:
                try:
                    plc.close()
                except Exception:
                    pass
            time.sleep(RETRY_S)


# ------------------------------------------------------------------ biometric punches (maintenance_db, read-only)
def essl_conn():
    sys.path.insert(0, MES_PHASE2)
    import database                                  # MES DB settings; the password is never printed
    cfg = dict(database.DB_CONFIG, database="maintenance_db", application_name="teach-log-ro")
    c = psycopg2.connect(**cfg)
    c.set_session(readonly=True, autocommit=True)
    return c


def match(events):
    """Add the teaching person to each teach event: the first punch on that machine's terminal in the
    AFTER_S after the count (the punch comes with the teach entry and reaches the server 1-2 min later),
    else one in the BEFORE_S slack just before it. Punch times are moved to server time with each
    terminal's usual offset (YSD_RC_02's clock is ~30 min behind)."""
    teach = [e for e in events if e["kind"] == "teach"]
    if not teach:
        return
    sn_of = {m["machine"]: m.get("essl_sn") for m in CFG}
    sns = sorted({sn_of.get(e["machine"]) for e in teach if sn_of.get(e["machine"])})
    t0 = min(dt.datetime.fromisoformat(e["ts"]) for e in teach) - dt.timedelta(seconds=BEFORE_S) - dt.timedelta(hours=2)
    t1 = max(dt.datetime.fromisoformat(e["ts"]) for e in teach) + dt.timedelta(seconds=AFTER_S) + dt.timedelta(hours=2)
    try:
        c = essl_conn()
    except Exception as e:
        for ev in teach:
            ev.update(status="punch data not reachable", error=type(e).__name__)
        return
    try:
        q = c.cursor()
        q.execute("""SELECT sn, percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (received_at - punch_time)))
                       FROM (SELECT sn, received_at, punch_time, row_number() OVER (PARTITION BY sn ORDER BY id DESC) rn
                               FROM essl_punch WHERE sn = ANY(%s)) x WHERE rn <= 50 GROUP BY sn""", (sns,))
        offset = {sn: float(o or 0) for sn, o in q.fetchall()}
        q.execute("SELECT sn, pin, punch_time FROM essl_punch WHERE sn = ANY(%s) AND punch_time BETWEEN %s AND %s",
                  (sns, t0, t1))
        punches = {}
        for sn, pin, pt in q.fetchall():
            punches.setdefault(sn, []).append((pt + dt.timedelta(seconds=offset.get(sn, 0)), pin, pt))
        # The ID is the terminal's own user number (1, 334, 999 ...): ID 1 on one terminal is not ID 1 on another,
        # so a name is taken ONLY from the same terminal.
        q.execute("SELECT sn, pin, name FROM essl_user WHERE coalesce(trim(name), '') <> ''")
        name_on = {(sn, pin): name.strip() for sn, pin, name in q.fetchall()}
        q.execute("SELECT sn, EXTRACT(EPOCH FROM (NOW() - last_seen)) FROM essl_device WHERE sn = ANY(%s)", (sns,))
        age = {sn: float(a or 1e9) for sn, a in q.fetchall()}
    finally:
        c.close()
    for ev in teach:
        sn = sn_of.get(ev["machine"])
        ts = dt.datetime.fromisoformat(ev["ts"])
        win = [p for p in punches.get(sn, []) if ts - dt.timedelta(seconds=BEFORE_S) <= p[0] <= ts + dt.timedelta(seconds=AFTER_S)]
        if not win:
            ev["status"] = "no punch received" + ("" if age.get(sn, 1e9) <= 120 else " (terminal not connected to the server)")
            continue
        after = [p for p in win if p[0] > ts]
        eff, pin, raw = min(after) if after else max(win)
        others = sorted({p[1] for p in win} - {pin})
        ev.update(status="matched", pin=pin, name=name_on.get((sn, pin), ""),
                  punch_at=eff.strftime("%Y-%m-%d %H:%M:%S"), gap_s=int((ts - eff).total_seconds()),
                  others=[{"pin": o, "name": name_on.get((sn, o), "")} for o in others])


# ------------------------------------------------------------------ web
def production_day(d=None):
    """Production date D = D 08:30 -> D+1 08:30 (plant rule)."""
    n = dt.datetime.now()
    if d is None:
        d = (n - dt.timedelta(hours=8, minutes=30)).date()
    start = dt.datetime.combine(d, dt.time(8, 30))
    return d, start, start + dt.timedelta(days=1)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                return self.send(200, open(os.path.join(HERE, "page.html"), "rb").read(), "text/html")
            if u.path == "/api/status":
                return self.send(200, json.dumps([{"machine": m["machine"], "line": m["line"], "plc_ip": m["plc_ip"],
                                                   "register": m["register"], **STATUS[m["machine"]]} for m in CFG]))
            if u.path == "/api/events":
                d = qs.get("date", [None])[0]
                day, start, end = production_day(dt.date.fromisoformat(d) if d else None)
                with _db_lock:
                    c = db()
                    rows = [dict(r) for r in c.execute("SELECT * FROM events WHERE ts >= ? AND ts < ? ORDER BY ts DESC",
                                                       (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")))]
                    c.close()
                match(rows)
                return self.send(200, json.dumps({"date": day.isoformat(), "from": start.isoformat(" "), "to": end.isoformat(" "),
                                                  "events": rows, "match_window": {"before_s": BEFORE_S, "after_s": AFTER_S}}))
            return self.send(404, '{"error": "not found"}')
        except Exception as e:
            return self.send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}))


def main():
    log(f"teach-log: {len(CFG)} machines, poll {POLL_S:g} s, match {BEFORE_S} s before / {AFTER_S} s after, page :{PORT}")
    for m in CFG:
        Reader(m).start()
        time.sleep(0.2)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()

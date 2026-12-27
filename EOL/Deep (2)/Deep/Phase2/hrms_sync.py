"""hrms_sync.py — copy the Savvy HRMS attendance API into the MES database.  2026-12-03.

Operator, 3-Dec: show the HRMS attendance (In / Out, present / absent) in the MES,
and also list the people the API does not send.  The page is HRMS Attendance
(routers/hrms_attendance.py); this script is the only thing that calls HRMS.

Runs outside the MES-API:
  * user timer mes-hrms-sync (every 30 min)       python3 hrms_sync.py
  * the page's "Fetch now" button (admin)         python3 hrms_sync.py --by <login>

  python3 hrms_sync.py                            today and the 2 days before
  python3 hrms_sync.py --from 2026-12-01 --to 2026-12-03
  python3 hrms_sync.py --import-file reply.json   a saved API reply (no HRMS call)
  python3 hrms_sync.py --import-info details.json lookup.json
                                                  HRMS master details of the people
                                                  the API does not send (from the portal)

Credentials: .secrets/hrms_api.json  {"url", "user", "password", "mode"} (mode 600),
saved from the page by an admin.  Without it the run is logged as "not configured".
One run at a time (advisory lock).  A row is only rewritten when a value changed.
Tables (new, nothing else touched):
  mes_hrms_attendance  (paycode, att_date) + the API fields
  mes_hrms_emp_info    code + HRMS grade / designation / department / type / status
  mes_hrms_sync_log    one row per run
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

import psycopg2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from database import DB_CONFIG  # noqa: E402

SECRETS = os.path.join(HERE, ".secrets", "hrms_api.json")
DEFAULT_URL = ("https://toyotaboshoku.savvyhrms.com/SavvyattendanceAPi/"
               "RestServiceImpel.svc/GetAttendance")
LOCK_KEY = 7_203_120_3                     # pg_try_advisory_lock key for this job
MAX_DAYS = 62                              # one call never asks for more than this
HTTP_TIMEOUT = 180

DDL = [
    """CREATE TABLE IF NOT EXISTS mes_hrms_attendance (
         paycode       VARCHAR(20)  NOT NULL,
         att_date      DATE         NOT NULL,
         card_no       VARCHAR(20),
         name          VARCHAR(200),
         dept          VARCHAR(200),
         designation   VARCHAR(200),
         shift_start   TIMESTAMP,
         in_time       VARCHAR(10),
         out_time      VARCHAR(10),
         hrs_work      VARCHAR(10),
         late_arrival  VARCHAR(10),
         early_arrival VARCHAR(10),
         shift_early   VARCHAR(10),
         excess_lunch  VARCHAR(10),
         ot            VARCHAR(10),
         status        VARCHAR(10),
         manual        VARCHAR(2),
         fetched_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
         changed_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
         PRIMARY KEY (paycode, att_date))""",
    "CREATE INDEX IF NOT EXISTS mes_hrms_attendance_date ON mes_hrms_attendance (att_date)",
    """CREATE TABLE IF NOT EXISTS mes_hrms_emp_info (
         code        VARCHAR(20) PRIMARY KEY,
         in_hrms     BOOLEAN     NOT NULL,
         hrms_name   VARCHAR(200),
         grade       VARCHAR(200),
         designation VARCHAR(200),
         department  VARCHAR(200),
         emp_type    VARCHAR(100),
         status      VARCHAR(100),
         branch      VARCHAR(100),
         source      VARCHAR(100),
         updated_at  TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS mes_hrms_sync_log (
         id          BIGSERIAL PRIMARY KEY,
         started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
         finished_at TIMESTAMPTZ,
         from_date   DATE,
         to_date     DATE,
         by_user     VARCHAR(100),
         ok          BOOLEAN,
         http        INTEGER,
         seconds     NUMERIC(8,1),
         rows_got    INTEGER,
         rows_new    INTEGER,
         rows_changed INTEGER,
         people      INTEGER,
         note        TEXT)""",
]

# API field -> column
FIELDS = [("CardNo", "card_no"), ("EmployeeName", "name"), ("Dept", "dept"), ("Designation", "designation"),
          ("In", "in_time"), ("Out", "out_time"), ("Hrswork", "hrs_work"), ("LateArrival", "late_arrival"),
          ("EarlyArrival", "early_arrival"), ("ShiftEarly", "shift_early"), ("ExessLunch", "excess_lunch"),
          ("OT", "ot"), ("Status", "status"), ("Manual", "manual")]
COLS = [c for _, c in FIELDS] + ["shift_start"]


def _s(v, n=200):
    s = "" if v is None else str(v).strip()
    return s[:n] or None


def _api_date(s):
    """'01-Dec-2026' -> date."""
    return datetime.strptime(str(s).strip(), "%d-%b-%Y").date()


def _api_ts(s):
    s = str(s or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%d-%b-%Y %H:%M")
    except ValueError:
        return None


def parse_reply(raw: bytes) -> list[dict]:
    data = json.loads(raw)
    rows = data.get("GetAttendanceResult") if isinstance(data, dict) else data
    if isinstance(rows, str):              # some services wrap the list as a JSON string
        rows = json.loads(rows)
    if not isinstance(rows, list):
        raise ValueError(f"unexpected reply: {str(data)[:200]}")
    out = []
    for r in rows:
        if not isinstance(r, dict) or not str(r.get("Paycode") or "").strip() or not r.get("Date"):
            continue
        row = {"paycode": str(r["Paycode"]).strip()[:20], "att_date": _api_date(r["Date"])}
        for k, c in FIELDS:
            row[c] = _s(r.get(k), 200 if c in ("name", "dept", "designation") else 10)
        row["shift_start"] = _api_ts(r.get("ShiftStart"))
        out.append(row)
    return out


def load_secrets() -> dict | None:
    try:
        with open(SECRETS) as f:
            s = json.load(f)
    except (OSError, ValueError):
        return None
    if not s.get("user") or not s.get("password"):
        return None
    s.setdefault("url", DEFAULT_URL)
    return s


def call_api(sec: dict, d_from: date, d_to: date):
    body = json.dumps({"UserName": sec["user"], "Password": sec["password"], "Paycode": "",
                       "FromDate": d_from.strftime("%d/%m/%Y"), "ToDate": d_to.strftime("%d/%m/%Y")}).encode()
    req = urllib.request.Request(sec.get("url") or DEFAULT_URL, data=body, method="POST",
                                 headers={"UserName": sec["user"], "Password": sec["password"],
                                          "Content-Type": "application/json", "User-Agent": "MES-HRMS-sync"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ensure(cur):
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute("SELECT to_regclass('mes_hrms_attendance') IS NOT NULL AND to_regclass('mes_hrms_emp_info') IS NOT NULL"
                " AND to_regclass('mes_hrms_sync_log') IS NOT NULL")
    if not cur.fetchone()[0]:
        for q in DDL:
            cur.execute(q)


def upsert(cur, rows: list[dict]) -> tuple[int, int]:
    """Insert new rows; rewrite a row only when a value changed.  Returns (new, changed)."""
    new = changed = 0
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in COLS)
    diff = " OR ".join(f"t.{c} IS DISTINCT FROM EXCLUDED.{c}" for c in COLS)
    sql = (f"INSERT INTO mes_hrms_attendance AS t (paycode, att_date, {', '.join(COLS)}) "
           f"VALUES (%s, %s, {', '.join(['%s'] * len(COLS))}) "
           f"ON CONFLICT (paycode, att_date) DO UPDATE SET {sets}, changed_at = now() "
           f"WHERE {diff} RETURNING (xmax = 0)")
    for r in rows:
        cur.execute(sql, [r["paycode"], r["att_date"]] + [r[c] for c in COLS])
        hit = cur.fetchone()
        if hit is None:
            continue
        if hit[0]:
            new += 1
        else:
            changed += 1
    return new, changed


def import_info(cur, details_path: str, lookup_path: str) -> int:
    det = json.load(open(details_path))
    look = {str(r.get("EMPLOYEE_CODE") or "").strip().upper().lstrip("0"): r for r in json.load(open(lookup_path))}
    n = 0
    for d in det:
        code = str(d.get("code") or "").strip()
        if not code:
            continue
        l = look.get(code.upper().lstrip("0")) or {}
        cur.execute("""INSERT INTO mes_hrms_emp_info (code, in_hrms, hrms_name, grade, designation, department,
                                                      emp_type, status, branch, source, updated_at)
                       VALUES (%s, TRUE, %s, %s, %s, %s, %s, %s, %s, %s, now())
                       ON CONFLICT (code) DO UPDATE SET in_hrms = TRUE, hrms_name = EXCLUDED.hrms_name,
                         grade = EXCLUDED.grade, designation = EXCLUDED.designation, department = EXCLUDED.department,
                         emp_type = EXCLUDED.emp_type, status = EXCLUDED.status, branch = EXCLUDED.branch,
                         source = EXCLUDED.source, updated_at = now()""",
                    (code[:20], _s(l.get("EMPLOYEE_NAME")), _s(d.get("grade")), _s(d.get("desig")), _s(d.get("dept")),
                     _s(d.get("type"), 100), _s(d.get("status"), 100), _s(d.get("branch"), 100), "HRMS portal 03-12-2026"))
        n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--by", default="timer")
    ap.add_argument("--import-file")
    ap.add_argument("--import-info", nargs=2, metavar=("DETAILS", "LOOKUP"))
    ap.add_argument("--not-in-hrms", help="comma-separated MES codes the HRMS portal does not know")
    a = ap.parse_args()

    conn = psycopg2.connect(**{**DB_CONFIG, "connect_timeout": 10}, application_name="mes-hrms-sync",
                            options="-c statement_timeout=60000")
    cur = conn.cursor()
    cur.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
    if not cur.fetchone()[0]:
        print("another HRMS sync is running - nothing done", flush=True)
        conn.close()
        return 0
    try:
        ensure(cur)
        conn.commit()
        if a.import_info:
            n = import_info(cur, *a.import_info)
            for code in [c.strip() for c in (a.not_in_hrms or "").split(",") if c.strip()]:
                cur.execute("""INSERT INTO mes_hrms_emp_info (code, in_hrms, source) VALUES (%s, FALSE, %s)
                               ON CONFLICT (code) DO UPDATE SET in_hrms = FALSE, source = EXCLUDED.source, updated_at = now()""",
                            (code[:20], "HRMS portal 03-12-2026: code not found"))
                n += 1
            conn.commit()
            print(f"HRMS master details saved for {n} codes", flush=True)
            return 0

        today = date.today()
        d_to = date.fromisoformat(a.d_to) if a.d_to else today
        d_from = date.fromisoformat(a.d_from) if a.d_from else d_to - timedelta(days=2)
        if d_from > d_to or (d_to - d_from).days >= MAX_DAYS:
            print(f"bad range {d_from} .. {d_to} (max {MAX_DAYS} days)", flush=True)
            return 2
        if not a.import_file and a.by == "timer" and not load_secrets():
            print("HRMS API login not saved yet - nothing fetched", flush=True)   # no log row every 30 min
            return 0
        cur.execute("INSERT INTO mes_hrms_sync_log (from_date, to_date, by_user) VALUES (%s, %s, %s) RETURNING id",
                    (d_from, d_to, str(a.by)[:100]))
        log_id = cur.fetchone()[0]
        conn.commit()

        t0 = time.time()
        http = None
        try:
            if a.import_file:
                raw = open(a.import_file, "rb").read()
                note_src = "saved reply " + os.path.basename(a.import_file)
            else:
                sec = load_secrets()
                if not sec:
                    raise RuntimeError("not configured: an admin saves the API login on the HRMS Attendance page")
                http, raw = call_api(sec, d_from, d_to)
                note_src = f"API ({sec.get('mode') or 'test'})"
                if http != 200:
                    raise RuntimeError(f"HTTP {http}: {raw[:200].decode('utf-8', 'replace')}")
            rows = parse_reply(raw)
            new, changed = upsert(cur, rows)
            people = len({r["paycode"] for r in rows})
            cur.execute("""UPDATE mes_hrms_sync_log SET finished_at = now(), ok = TRUE, http = %s, seconds = %s,
                             rows_got = %s, rows_new = %s, rows_changed = %s, people = %s, note = %s WHERE id = %s""",
                        (http, round(time.time() - t0, 1), len(rows), new, changed, people, note_src, log_id))
            conn.commit()
            print(f"OK {d_from}..{d_to}: {len(rows)} rows, {people} people, {new} new, {changed} changed "
                  f"({time.time() - t0:.1f} s, {note_src})", flush=True)
            return 0
        except Exception as e:
            conn.rollback()
            cur.execute("""UPDATE mes_hrms_sync_log SET finished_at = now(), ok = FALSE, http = %s, seconds = %s,
                             note = %s WHERE id = %s""", (http, round(time.time() - t0, 1), str(e)[:500], log_id))
            conn.commit()
            print(f"FAILED: {str(e)[:300]}", flush=True)
            return 1
    finally:
        try:
            cur.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
            conn.commit()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

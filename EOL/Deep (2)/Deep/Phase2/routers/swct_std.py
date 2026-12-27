"""
routers/swct_std.py — Admin Panel → Production → Standard Data → SWCT.  2026-12-24.

Operator: "Same tab SWCT ka bhi bana de okay jo kaam usme bole the same isme bhi kar dena" (as Line Layout:
Excel upload, line grouping, the SWCTs already in the system assigned, shown on the Control Board and the
Management dashboard) + "sheet each line ki fill hogi na ki ek fill kar di toh us poore group ki auto fill ho
jaye SWCT bahut sari line ki same ho sakti hai lekin fill har line ki alg alg hi hogi".

* An SWCT is the standard of one or more lines: its processes (title, Manual / Auto / Walk totals, the work
  steps No. / Work element / Manual / Auto / Walk) and the process list of the Monitoring sheet.  It makes the
  two Control Board check sheets (Standard Work Monitoring Check Sheet + SWCT Daily Check Sheet).
* Ticks, names and signs stay per LINE and month, as before (control_board_cells docs swct-monitor /
  swct-daily): a group shares the SWCT, never the entries.  Each SWCT has its own entry keys (built-in Seat
  Slider p<n> / r<n>, Recliner rc<n>, every other s<id>p<n> / s<id>r<n>), so a line that changes SWCT never
  shows the old SWCT's ticks in the new rows (they stay saved, Historical shows them with the old SWCT).
* Upload: an Excel workbook.  Every block with a header row Manual / Auto / Walk (+ Work element, No.) is one
  process (title from a "PROCESS" cell above it, else the sheet name); a sheet with a Process column gives one
  process per name.  The result is shown in the tab as an editable table and saved from there (an SWCT can be
  typed in by hand too).  The workbook is kept with the SWCT.
* The two SWCTs that were in the system are rows too (built-in "Seat Slider" / "Recliner"): their sheets stay
  the static files until edited.  Every other (or edited) SWCT's sheets are the Seat Slider sheet files (the
  format the Control Board already uses) with its processes put in: /api/standard-data/swct/page/<key>/<kind>
  (no login: the sheet frame cannot send one, same as /control-board-docs/; CSP sandbox; new key per version).
* An SWCT GROUP = lines with the same SWCT (one SWCT per group, a line in one group at most).  Seeded once
  with what the screens showed until now (24-12 rule, the line's own zone): Seat Slider zone lines = Seat
  Slider, Recliner zone lines = Recliner; other lines show "SWCT not uploaded yet" until grouped.
* Every change of a line's SWCT is logged (mes_swct_line_log): Historical shows an old month with the line's
  SWCT now + every SWCT it had before whose entries are in that month (a deleted SWCT's sheets still open).
* Saves: admin + the Standard Data unlock token; deletes ask the delete password (DeleteGuard) and keep a
  backup (mes_deleted_items); an SWCT or group is only marked deleted.

GET    /api/standard-data/swct[?full=1]              SWCTs (+ their processes with full=1) + groups + zones / lines
GET    /api/standard-data/swct/page/{key}/{kind}     kind = monitor | daily: the sheet (HTML)
POST   /api/standard-data/swct/parse                 {file_name, file_b64} -> processes read from the workbook
POST   /api/standard-data/swct/preview               {data} -> both sheets (HTML), nothing saved
POST   /api/standard-data/swct                       {name, data, file_name?, file_b64?} -> new SWCT
PUT    /api/standard-data/swct/{id}                  {name, data?, file_name?, file_b64?} -> rename / new version
DELETE /api/standard-data/swct/{id}                  (not while a group uses it)
POST   /api/standard-data/swct/groups                {name, swct_id, line_ids}
PUT    /api/standard-data/swct/groups/{id}           {name, swct_id, line_ids}
DELETE /api/standard-data/swct/groups/{id}

25-Dec-2026 (operator, photo of the Recliner Daily sheet: "Jo process hai unko master se pick kar jisse operator name auto add
ho jaye and verified by pe leader ke sign bhi auto and round rec mag welding ko single hi rakhna st#1, st#2 alg alg mat
karna ... aise hi baki zone me bhi"; chose "5, as in SWCT" + "the shift that checked it"): each SWCT process can be linked
to MASTER processes (mes_processes = the Shift Allocation columns), saved as data.processes[i].masters = master keys.  A
master key is the process name without its machine code and ST#n (master_key), so Round Rec MAG ST#1 + ST#2 are ONE
master, and the same key matches the process on every line of the group.  The SWCT Daily sheet then names its processes
from the master and fills OPERATOR NAME (Shift Allocation) + VERIFIED BY (the shift's line leader sign) by itself
(control_board_cells.swct_daily_info).  Changing only the links never makes a new version (the sheets stay as they are).
"""
from __future__ import annotations

import base64
import binascii
import html as _html
import io
import json
import logging
import os
import re
import secrets
import threading
import zipfile
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from ddl_once import once
from routers.page_lock import require_unlock

log = logging.getLogger("swct_std")
_STD_LOCK = require_unlock("standard-data")
router = APIRouter(prefix="/api/standard-data/swct", tags=["swct-std"])

MAX_FILE = 20 * 1024 * 1024            # the workbook as uploaded
MAX_UNZIPPED = 120 * 1024 * 1024       # all its parts together
NAME_MAX = 60
MAX_PROC, MAX_TASKS, MAX_STATIONS = 40, 60, 40
TITLE_MAX, DESC_MAX, NUM_MAX = 160, 400, 12
DOC_BASE = "/control-board-docs/"
KINDS = ("monitor", "daily")
# the sheet files: dist (what the website serves) first, else the source copy
_FE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "mes-frontend"))
_DOC_DIRS = [os.path.join(_FE, "dist", "control-board-docs"), os.path.join(_FE, "public", "control-board-docs")]
TPL = {"monitor": "std-work-monitoring-check-sheet.html", "daily": "swct-daily-check-sheet.html"}
# what the Control Board showed until 24-12 (ControlBoard.jsx DOCS["std-work-monitor"]): key, name, files, prefixes
BUILTIN = [
    ("ss", "Seat Slider", "std-work-monitoring-check-sheet.html", "swct-daily-check-sheet.html", "r", "p"),
    ("rec", "Recliner", "std-work-monitoring-check-sheet-rec.html", "swct-daily-check-sheet-rec.html", "rc", "rc"),
]
PREFIX_RE = re.compile(r"^[a-z0-9]{1,12}$")


# ── 25-Dec-2026: master processes (Shift Allocation columns) ───────────────────
_KEEP_UP = {"MAG", "QR", "RR", "FR", "PWM", "TIG", "LH", "RH", "UA", "SS", "RC", "LP", "SA", "MC", "OK", "NG", "CO2"}
_LOWER = {"AND", "OF", "WITH", "TO", "IN", "ON", "FOR"}
MASTER_MAX = 12


def master_name(process_name) -> str:
    """A Shift Allocation process as people say it: 'YHB_RC_01 (ROUND_REC_MAG_WELDING) ST#1' -> 'Round Rec MAG Welding'
    (no machine code, no ST#n), 'E_Ring,Lighter protector Assy & Pop Gun Riveter' stays as typed."""
    s = str(process_name or "").strip()
    m = re.search(r"\(([^()]*)\)", s)
    if m and m.group(1).strip():
        s = m.group(1)
    s = re.sub(r"\s*\bST\s*#?\s*\d+\s*$", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s.replace("_", " ")).strip(" -,")
    if s and s == s.upper():
        words = []
        for i, w in enumerate(s.split(" ")):
            if w in _KEEP_UP or len(w) == 1 or any(ch.isdigit() for ch in w):
                words.append(w)
            elif w in _LOWER and i:
                words.append(w.lower())
            else:
                words.append(w.capitalize())
        s = " ".join(words)
    return s


def master_key(process_name) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", master_name(process_name).upper()).strip("_")[:80]


def line_masters(cur, line_ids=None) -> dict:
    """{line_id: [{key, label}]}: the line's ACTIVE Shift Allocation processes in their order, one entry per master
    (ST#1 + ST#2 = one)."""
    cur.execute("""SELECT line_id, process_name FROM mes_processes
                    WHERE is_active AND (%s::int[] IS NULL OR line_id = ANY(%s::int[]))
                    ORDER BY line_id, display_order NULLS LAST, id""", (line_ids, line_ids))
    out = {}
    for r in cur.fetchall():
        k = master_key(r["process_name"])
        lst = out.setdefault(str(r["line_id"]), [])
        if k and all(x["key"] != k for x in lst):
            lst.append({"key": k, "label": master_name(r["process_name"])})
    return out


def _no_masters(data) -> dict:
    d = dict(data or {})
    d["processes"] = [{k: v for k, v in p.items() if k != "masters"} for p in d.get("processes") or [] if isinstance(p, dict)]
    return d


# ── tables ───────────────────────────────────────────────────────────────────
@once
def _ensure() -> None:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_swct_seed'))")     # one worker at a time
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_swct (
                         id             SERIAL PRIMARY KEY,
                         name           VARCHAR(80) NOT NULL,
                         builtin        VARCHAR(10),
                         page_key       VARCHAR(40) NOT NULL UNIQUE,
                         monitor_file   VARCHAR(120),
                         daily_file     VARCHAR(120),
                         monitor_prefix VARCHAR(20) NOT NULL DEFAULT '',
                         daily_prefix   VARCHAR(20) NOT NULL DEFAULT '',
                         data           JSONB NOT NULL DEFAULT '{}'::jsonb,
                         src_name       VARCHAR(200),
                         src_xlsx       BYTEA,
                         version        INTEGER NOT NULL DEFAULT 1,
                         uploaded_by    TEXT,
                         uploaded_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                         updated_by     TEXT,
                         updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                         deleted_at     TIMESTAMPTZ,
                         deleted_by     TEXT)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_swct_group (
                         id          SERIAL PRIMARY KEY,
                         name        VARCHAR(80) NOT NULL,
                         swct_id     INTEGER NOT NULL,
                         updated_by  TEXT,
                         updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                         deleted_at  TIMESTAMPTZ,
                         deleted_by  TEXT)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_swct_line (
                         line_id     INTEGER PRIMARY KEY,
                         group_id    INTEGER NOT NULL,
                         set_by      TEXT,
                         set_at      TIMESTAMPTZ NOT NULL DEFAULT now())""")
        # a line's SWCT until it changed (group change / group's SWCT changed / group deleted): Historical opens an
        # old month with the SWCT(s) the line really had, never another zone's (e.g. stray Seat Slider ticks)
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_swct_line_log (
                         id          SERIAL PRIMARY KEY,
                         line_id     INTEGER NOT NULL,
                         swct_id     INTEGER NOT NULL,
                         group_id    INTEGER,
                         until_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                         set_by      TEXT)""")
        _seed(cur)
        conn.commit()


def _doc_file(name: str) -> Optional[str]:
    for d in _DOC_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def _builtin_data(monitor_file: str, daily_file: str) -> dict:
    """The processes of a built-in SWCT, read from its static sheets (for the tab; the sheets stay the files)."""
    try:
        with open(_doc_file(daily_file), encoding="utf-8") as f:
            daily = f.read()
        with open(_doc_file(monitor_file), encoding="utf-8") as f:
            mon = f.read()
        obj = _js_value(daily, "const processData = ")
        sel = re.search(r'<select[^>]*id="processDropdown"[^>]*>(.*?)</select>', daily, re.S)
        opts = dict(re.findall(r'<option value="([^"]+)">(.*?)</option>', sel.group(1))) if sel else {}
        procs = []
        for k, v in obj.items():
            procs.append({"title": str(v.get("title") or "").strip(),
                          "label": _html.unescape(re.sub(r"\s+", " ", opts.get(k, ""))).strip() or None,
                          "totals": {x: str((v.get("totals") or {}).get(x, "")) for x in ("manual", "auto", "walk")},
                          "tasks": [{"no": str(t.get("no", "")), "desc": str(t.get("desc", "")), "m": str(t.get("m", "")),
                                     "a": str(t.get("a", "")), "w": str(t.get("w", ""))} for t in v.get("tasks") or []]})
        stations = [str(s).strip() for s in _js_value(mon, "const processes = ") if str(s).strip()]
        return {"processes": procs, "stations": stations}
    except Exception as e:                    # the sheets still show; the tab lists no steps
        log.warning("swct_std: built-in %s / %s not read: %s", monitor_file, daily_file, e)
        return {"processes": [], "stations": []}


def _seed(cur) -> None:
    """Once ever (no SWCT row at all): the two SWCTs already in the system and the lines they were shown on."""
    cur.execute("SELECT 1 FROM mes_swct LIMIT 1")
    if cur.fetchone():
        return
    ids = {}
    for key, name, mf, df, mp, dp in BUILTIN:
        cur.execute("""INSERT INTO mes_swct (name, builtin, page_key, monitor_file, daily_file, monitor_prefix,
                                             daily_prefix, data, uploaded_by, updated_by)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'system', 'system') RETURNING id""",
                    (name, key, secrets.token_hex(16), mf, df, mp, dp, json.dumps(_builtin_data(mf, df))))
        ids[key] = cur.fetchone()["id"]
    cur.execute("""SELECT l.id, UPPER(COALESCE(z.zone_name, '')) AS zone
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id""")
    lines = cur.fetchall()
    plan = [("SEAT SLIDER", ids["ss"], [r["id"] for r in lines if re.search(r"SEAT[\s_-]*SLIDER", r["zone"])]),
            ("RECLINER", ids["rec"], [r["id"] for r in lines if r["zone"].strip() == "RECLINER"])]
    for gname, sid, line_ids in plan:
        cur.execute("INSERT INTO mes_swct_group (name, swct_id, updated_by) VALUES (%s, %s, 'system') RETURNING id",
                    (gname, sid))
        gid = cur.fetchone()["id"]
        for lid in line_ids:
            cur.execute("""INSERT INTO mes_swct_line (line_id, group_id, set_by) VALUES (%s, %s, 'system')
                           ON CONFLICT (line_id) DO NOTHING""", (lid, gid))


# ── JS literals of the sheet files ───────────────────────────────────────────
def _close_of(s: str, i: int) -> int:
    """s[i] is '{' or '[': the index just past its matching bracket (strings and // comments skipped)."""
    depth, q, j, n = 0, None, i, len(s)
    while j < n:
        c = s[j]
        if q:
            if c == "\\":
                j += 2
                continue
            if c == q:
                q = None
        elif c in "\"'`":
            q = c
        elif c == "/" and s.startswith("//", j):
            k = s.find("\n", j)
            j = n if k < 0 else k
            continue
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    raise ValueError("unbalanced brackets")


_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def _js_to_json(src: str):
    """A JS object / array literal (bare keys, ' or " strings, trailing commas, // comments) -> Python."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'":
            j, buf = i + 1, []
            while j < n and src[j] != c:
                if src[j] == "\\" and j + 1 < n:
                    e = src[j + 1]
                    buf.append("\\" + e if e in '"\\/bfnrtu' else ("\\\"" if e == '"' else e))
                    j += 2
                    continue
                buf.append('\\"' if src[j] == '"' else ("\\n" if src[j] == "\n" else src[j]))
                j += 1
            out.append('"' + "".join(buf) + '"')
            i = j + 1
            continue
        if c == "/" and src.startswith("//", i):
            k = src.find("\n", i)
            i = n if k < 0 else k
            continue
        m = _IDENT.match(src, i)
        if m:
            w, k = m.group(0), m.end()
            out.append(json.dumps(w) if src[k:k + 40].lstrip().startswith(":") else w)
            i = k
            continue
        out.append(c)
        i += 1
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(out)))


def _js_value(src: str, anchor: str):
    i = src.index(anchor) + len(anchor)
    return _js_to_json(src[i:_close_of(src, i)])


# ── the data ─────────────────────────────────────────────────────────────────
def _t(v, mx: int) -> str:
    s = "" if v is None else str(v)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s).strip()[:mx]


def _one(v, mx: int) -> str:
    return re.sub(r"\s+", " ", _t(v, mx * 2)).strip()[:mx]


def _norm(data) -> dict:
    """The SWCT as typed / read: tidied and checked."""
    if not isinstance(data, dict):
        raise HTTPException(422, "No SWCT data")
    raw = data.get("processes") or []
    if not isinstance(raw, list):
        raise HTTPException(422, "No SWCT data")
    procs = []
    for n, p in enumerate(raw, 1):
        if not isinstance(p, dict):
            continue
        title = _one(p.get("title"), TITLE_MAX)
        tasks = []
        for t in p.get("tasks") or []:
            if not isinstance(t, dict):
                continue
            row = {"no": _one(t.get("no"), 10), "desc": _one(t.get("desc"), DESC_MAX),
                   "m": _one(t.get("m"), NUM_MAX), "a": _one(t.get("a"), NUM_MAX), "w": _one(t.get("w"), NUM_MAX)}
            if any(row.values()):
                tasks.append(row)
        if not title and not tasks:
            continue
        if not title:
            raise HTTPException(422, f"Process {n}: the process name is missing")
        if len(tasks) > MAX_TASKS:
            raise HTTPException(422, f"{title}: at most {MAX_TASKS} work steps")
        tot = p.get("totals") if isinstance(p.get("totals"), dict) else {}
        totals = {k: _one(tot.get(k), NUM_MAX) for k in ("manual", "auto", "walk")}
        proc = {"title": title, "totals": totals, "tasks": tasks}
        label = _one(p.get("label"), TITLE_MAX)
        if label:
            proc["label"] = label
        # 25-Dec-2026: the master processes this SWCT process stands for (Shift Allocation -> operator name)
        ms = p.get("masters") if isinstance(p.get("masters"), list) else []
        keys = []
        for x in ms:
            k = re.sub(r"[^A-Z0-9_]+", "", str(x or "").upper())[:80]
            if k and k not in keys:
                keys.append(k)
        if len(keys) > MASTER_MAX:
            raise HTTPException(422, f"{title}: at most {MASTER_MAX} master processes")
        if keys:
            proc["masters"] = keys
        procs.append(proc)
    if not procs:
        raise HTTPException(422, "Add at least one process")
    if len(procs) > MAX_PROC:
        raise HTTPException(422, f"At most {MAX_PROC} processes")
    st = data.get("stations") if isinstance(data.get("stations"), list) else []
    stations = [s for s in (_one(x, TITLE_MAX) for x in st) if s]
    if not stations:
        stations = [p["title"] for p in procs]
    if len(stations) > MAX_STATIONS:
        raise HTTPException(422, f"Monitoring sheet: at most {MAX_STATIONS} processes")
    return {"processes": procs, "stations": stations}


# ── Excel ────────────────────────────────────────────────────────────────────
def _open(file_b64: str) -> bytes:
    try:
        raw = base64.b64decode(file_b64 or "", validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "The file could not be read")
    if not raw:
        raise HTTPException(422, "Pick an Excel file")
    if len(raw) > MAX_FILE:
        raise HTTPException(413, "The file is larger than 20 MB")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise HTTPException(413, "The workbook is too large when unpacked")
        if "xl/workbook.xml" not in z.namelist():
            raise HTTPException(422, "This is not an Excel workbook (.xlsx / .xlsm)")
    except zipfile.BadZipFile:
        raise HTTPException(422, "This is not an Excel workbook (.xlsx / .xlsm). An old .xls file: save it as .xlsx first.")
    return raw


_H_M = re.compile(r"^(manual(\s*(work|time|operation))?(\s*time)?(\s*\(?\s*sec\.?\s*\)?)?|man\.?|m)$", re.I)
_H_A = re.compile(r"^(auto(matic)?(\s*(feed|time|m/?c))?(\s*time)?(\s*\(?\s*sec\.?\s*\)?)?|machine(\s*time)?|m/?c\s*time|a)$", re.I)
_H_W = re.compile(r"^(walk(ing)?(\s*time)?(\s*\(?\s*sec\.?\s*\)?)?|w)$", re.I)
_H_DESC = re.compile(r"work\s*element|element|description|desc\b|work\s*content|work\s*detail|work\s*step|work\s*sequence|"
                     r"operation\s*(step|detail|description)|activit|^work$|^steps?$|details?\s*of\s*work|^job", re.I)
_H_NO = re.compile(r"^(s\.?\s*no|sr\.?\s*no|sl\.?\s*no|step\s*no|seq(uence)?(\s*no)?|no|#)\.?$", re.I)
_H_PROC = re.compile(r"^(process|process\s*name|station|station\s*name|operation\s*name)$", re.I)
_PROC_LABEL = re.compile(r"^(process\s*name|operation\s*name|station\s*name|process|station)\s*(?:[:：\-–]+\s*(.*))?$", re.I)


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return ""
    if isinstance(v, (int, float)):
        x = round(float(v), 2)
        return ("%.2f" % x).rstrip("0").rstrip(".") if x != int(x) else str(int(x))
    if isinstance(v, datetime):
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()


def _num(s: str) -> Optional[float]:
    m = re.match(r"^\s*(-?\d+(?:[.,]\d+)?)", s or "")
    return float(m.group(1).replace(",", ".")) if m else None


def _fmt(x: float) -> str:
    return _cell_text(round(x, 2))


def _parse_xlsx(raw: bytes) -> dict:
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    except Exception as e:
        raise HTTPException(422, f"The workbook could not be read ({type(e).__name__})")
    processes, warnings, sheets = [], [], []
    for ws in wb.worksheets:
        sheets.append(ws.title)
        maxr, maxc = min(ws.max_row or 0, 1500), min(ws.max_column or 0, 60)
        if not maxr or not maxc:
            continue
        grid = {}
        for r, row in enumerate(ws.iter_rows(min_row=1, max_row=maxr, max_col=maxc, values_only=True), 1):
            for c, v in enumerate(row, 1):
                t = _cell_text(v)
                if t:
                    grid[(r, c)] = t
        tl = {}                                       # merged cell -> its top-left cell (where the value is)
        for rng in ws.merged_cells.ranges:
            if rng.min_row > maxr or rng.min_col > maxc:
                continue
            for r in range(rng.min_row, min(rng.max_row, maxr) + 1):
                for c in range(rng.min_col, min(rng.max_col, maxc) + 1):
                    if (r, c) != (rng.min_row, rng.min_col):
                        tl[(r, c)] = (rng.min_row, rng.min_col)

        def val(r, c):
            return grid.get(tl.get((r, c), (r, c)), "")

        def own(r, c):                               # the cell's own value (merged: only at its top-left)
            return "" if (r, c) in tl else grid.get((r, c), "")

        def header(r):
            cols = {"m": None, "a": None, "w": None}
            for c in range(1, maxc + 1):
                t = own(r, c)
                if not t or len(t) > 30:
                    continue
                for k, rx in (("m", _H_M), ("a", _H_A), ("w", _H_W)):
                    if cols[k] is None and rx.match(t):
                        cols[k] = c
                        break
            if None in cols.values() or len(set(cols.values())) < 3 or max(cols.values()) - min(cols.values()) > 8:
                return None
            return cols

        found = 0
        r = 1
        while r <= maxr:
            cols = header(r)
            if not cols:
                r += 1
                continue
            left = min(cols.values())
            desc_c = no_c = proc_c = None
            for rr in (r, r - 1, r - 2):
                if rr < 1:
                    continue
                for c in range(1, left):
                    t = val(rr, c)
                    if not t or len(t) > 40:
                        continue
                    if desc_c is None and _H_DESC.search(t) and not _H_NO.match(t):
                        desc_c = tl.get((rr, c), (rr, c))[1]
                    elif no_c is None and _H_NO.match(t):
                        no_c = tl.get((rr, c), (rr, c))[1]
                    elif proc_c is None and _H_PROC.match(t):
                        proc_c = tl.get((rr, c), (rr, c))[1]
            if desc_c is None:                       # the column left of the times with the most text below
                best = (0, None)
                for c in range(1, left):
                    if c in (no_c, proc_c):
                        continue
                    k = sum(1 for rr in range(r + 1, min(maxr, r + 40) + 1) if len(own(rr, c)) > 3 and _num(own(rr, c)) is None)
                    if k > best[0]:
                        best = (k, c)
                desc_c = best[1]
            if desc_c is None:
                warnings.append(f"{ws.title}: row {r} has Manual / Auto / Walk but no Work element column")
                r += 1
                continue
            # the process name: a "PROCESS ..." cell above the header (its own text after ':' or the next cell)
            title = ""
            for rr in range(r - 1, max(0, r - 16), -1):
                for c in range(1, maxc + 1):
                    t = own(rr, c)
                    m = _PROC_LABEL.match(t) if t and len(t) < 200 else None
                    if not m or re.match(r"^process\s*(no|number|sr)\b", t, re.I):
                        continue
                    title = (m.group(2) or "").strip()
                    if not title:
                        title = next((val(rr, cc) for cc in range(c + 1, maxc + 1)
                                      if val(rr, cc) and not tl.get((rr, cc), (0, 0))[1] == c), "")
                    if title:
                        break
                if title:
                    break
            blocks, order = {}, []
            totals, last_proc, blanks, end = None, "", 0, maxr
            for rr in range(r + 1, maxr + 1):
                if header(rr):
                    end = rr - 1
                    break
                texts = [val(rr, c) for c in range(1, max(cols.values()) + 1)]
                if any(re.match(r"^(grand\s*)?total\b", t, re.I) for t in texts if t):
                    totals = {k: val(rr, cols[x]) for k, x in (("manual", "m"), ("auto", "a"), ("walk", "w"))}
                    end = rr
                    break
                row = {"no": val(rr, no_c) if no_c else "", "desc": val(rr, desc_c),
                       "m": own(rr, cols["m"]), "a": own(rr, cols["a"]), "w": own(rr, cols["w"])}
                if row["desc"] and (rr, desc_c) in tl and tl[(rr, desc_c)][0] != rr:
                    row["desc"] = "" if not (row["m"] or row["a"] or row["w"]) else row["desc"]
                if not any(row.values()):
                    blanks += 1
                    if blanks >= 4:
                        end = rr
                        break
                    continue
                blanks = 0
                if (not (row["m"] or row["a"] or row["w"] or row["no"])
                        and re.match(r"^(prepared|checked|approved|verified|remarks?|note|sign)", row["desc"], re.I)):
                    end = rr
                    break
                pname = (val(rr, proc_c) if proc_c else "") or last_proc
                last_proc = pname
                if pname not in blocks:
                    blocks[pname] = []
                    order.append(pname)
                blocks[pname].append(row)
            for pname in order:
                tasks = blocks[pname]
                if not tasks:
                    continue
                if totals and len(order) == 1:
                    tot = totals
                else:
                    tot = {}
                    for k, x in (("manual", "m"), ("auto", "a"), ("walk", "w")):
                        nums = [_num(t[x]) for t in tasks]
                        tot[k] = _fmt(sum(v for v in nums if v is not None)) if any(v is not None for v in nums) else ""
                name = pname or title or (ws.title if not re.match(r"^sheet\s*\d*$", ws.title, re.I) else "")
                processes.append({"title": name or f"PROCESS {len(processes) + 1}", "totals": tot, "tasks": tasks})
                found += 1
            r = end + 1
        if not found:
            warnings.append(f"{ws.title}: no table with Manual / Auto / Walk columns")
    if not processes:
        raise HTTPException(422, "No SWCT table found. The sheet needs a header row with Manual, Auto and Walk columns "
                                 "and a Work element column (one table per process).")
    return {"processes": processes[:MAX_PROC], "stations": [p["title"] for p in processes[:MAX_PROC]],
            "warnings": warnings + ([f"Only the first {MAX_PROC} processes were read"] if len(processes) > MAX_PROC else []),
            "sheets": sheets}


# ── the generated sheets ─────────────────────────────────────────────────────
_cache, _cache_lock = {}, threading.Lock()


def _js(obj) -> str:
    return (json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _h(s) -> str:
    return _html.escape(str(s or ""), quote=True)


def _swap(src: str, anchor: str, value: str) -> str:
    i = src.index(anchor)
    j0 = i + len(anchor)
    j1 = _close_of(src, j0)
    if src[j1:j1 + 1] == ";":
        j1 += 1
    return src[:i] + anchor + value + ";" + src[j1:]


def _render_monitor(src: str, data: dict, prefix: str) -> str:
    # 5 blank rows as in the format: the boxes after the table keep their places (their keys are positions)
    names = [_h(s) for s in data.get("stations") or []] + [""] * 5
    src = _swap(src, "const processes = ", _js(names))
    old = 'id="r${index + 1}-d${i}"'
    if old not in src:
        raise ValueError("monitoring: circle id anchor missing")
    return src.replace(old, 'id="%s${index + 1}-d${i}"' % prefix)


def _render_daily(src: str, data: dict, prefix: str) -> str:
    procs = data.get("processes") or []
    pd, opts, rows = {}, [], 18
    for n, p in enumerate(procs, 1):
        k = f"{prefix}{n}"
        tasks = [{"no": _h(t.get("no")), "desc": _h(t.get("desc") or ("-" if (t.get("m") or t.get("a") or t.get("w")) else "")),
                  "m": _h(t.get("m")), "a": _h(t.get("a")), "w": _h(t.get("w"))} for t in p.get("tasks") or []]
        rows = max(rows, len(tasks))
        pd[k] = {"title": p.get("title") or "", "totals": {x: str((p.get("totals") or {}).get(x, "")) for x in ("manual", "auto", "walk")},
                 "tasks": tasks}
        label = p.get("label") or "%d. %s" % (n, p.get("title") or "")
        opts.append('                <option value="%s">%s</option>' % (k, _h(label)))
    src = _swap(src, "const processData = ", _js(pd))
    src, k1 = re.subn(r'(<select[^>]*id="processDropdown"[^>]*>)(.*?)(\s*</select>)',
                      lambda m: m.group(1) + "\n" + "\n".join(opts) + m.group(3), src, count=1, flags=re.S)
    src, k2 = re.subn(r'(<span id="processTitleDisplay">)(.*?)(</span>)',
                      lambda m: m.group(1) + _h(procs[0].get("title") if procs else "") + m.group(3), src, count=1, flags=re.S)
    old = "for (let i = 0; i < 18; i++) {"
    if not (k1 and k2 and old in src):
        raise ValueError("daily: anchor missing")
    return src.replace(old, "for (let i = 0; i < %d; i++) {" % rows, 1)


def _render(kind: str, row: dict) -> str:
    p = _doc_file(TPL[kind])
    if not p:
        raise HTTPException(500, "The SWCT sheet format file is missing")
    mt = os.path.getmtime(p)
    ck = (row["page_key"], kind)
    with _cache_lock:
        hit = _cache.get(ck)
        if hit and hit[0] == mt:
            return hit[1]
    with open(p, encoding="utf-8") as f:
        src = f.read()
    data = row["data"] if isinstance(row["data"], dict) else json.loads(row["data"] or "{}")
    try:
        out = (_render_monitor(src, data, row["monitor_prefix"]) if kind == "monitor"
               else _render_daily(src, data, row["daily_prefix"]))
    except (ValueError, IndexError) as e:
        log.error("swct_std: %s sheet of SWCT %s not made: %s", kind, row.get("id"), e)
        raise HTTPException(500, "The SWCT sheet format has changed: this sheet cannot be made")
    out = out.replace("<head>", '<head>\n<base href="%s">' % DOC_BASE, 1)
    with _cache_lock:
        if len(_cache) > 300:
            _cache.clear()
        _cache[ck] = (mt, out)
    return out


# ── read ─────────────────────────────────────────────────────────────────────
def _iso(v):
    return v.isoformat() if v else None


def _swct_row(r, full: bool) -> dict:
    static = bool(r["monitor_file"] and r["daily_file"])
    base = f"/api/standard-data/swct/page/{r['page_key']}/"
    data = r["data"] if isinstance(r["data"], dict) else json.loads(r["data"] or "{}")
    out = {"id": r["id"], "name": r["name"], "builtin": r["builtin"], "static": static,
           "files": {"monitor": r["monitor_file"], "daily": r["daily_file"]} if static else None,
           "src": None if static else {"monitor": base + "monitor", "daily": base + "daily"},
           "prefix": {"monitor": r["monitor_prefix"], "daily": r["daily_prefix"]},
           "processes": len(data.get("processes") or []), "stations": len(data.get("stations") or []),
           "src_name": r["src_name"], "version": r["version"],
           "uploaded_by": r["uploaded_by"], "uploaded_at": _iso(r["uploaded_at"]),
           "updated_by": r["updated_by"], "updated_at": _iso(r["updated_at"])}
    if full:
        out["data"] = data
    return out


def _state(cur, full: bool = False) -> dict:
    cur.execute("SELECT line_id, array_agg(DISTINCT swct_id ORDER BY swct_id) AS ids FROM mes_swct_line_log GROUP BY line_id")
    past = {str(r["line_id"]): list(r["ids"]) for r in cur.fetchall()}
    cur.execute("""SELECT id, name, builtin, page_key, monitor_file, daily_file, monitor_prefix, daily_prefix, data,
                          src_name, version, uploaded_by, uploaded_at, updated_by, updated_at, deleted_at
                     FROM mes_swct
                    WHERE deleted_at IS NULL OR id IN (SELECT swct_id FROM mes_swct_line_log) ORDER BY id""")
    rows = cur.fetchall()
    swcts = [_swct_row(r, full) for r in rows if not r["deleted_at"]]
    gone = [{**_swct_row(r, False), "deleted": True} for r in rows if r["deleted_at"]]
    cur.execute("SELECT * FROM mes_swct_group WHERE deleted_at IS NULL ORDER BY id")
    groups = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT line_id, group_id FROM mes_swct_line")
    by_group = {}
    for r in cur.fetchall():
        by_group.setdefault(r["group_id"], []).append(r["line_id"])
    live = {s["id"] for s in swcts}
    out = {"swcts": swcts, "old_swcts": gone, "past": past,
           "groups": [{"id": g["id"], "name": g["name"], "swct_id": g["swct_id"] if g["swct_id"] in live else None,
                       "line_ids": sorted(by_group.get(g["id"], [])), "updated_by": g["updated_by"],
                       "updated_at": _iso(g["updated_at"])} for g in groups]}
    if full:
        cur.execute("""SELECT l.id, l.line_name, l.zone_id, COALESCE(z.zone_name, 'OTHER') AS zone_name,
                              COALESCE(l.is_active, TRUE) AS active
                         FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id ORDER BY 4, 2""")
        zones = {}
        for r in cur.fetchall():
            z = zones.setdefault(r["zone_name"], {"zone_id": r["zone_id"], "zone_name": r["zone_name"], "lines": []})
            z["lines"].append({"line_id": r["id"], "line_name": r["line_name"], "active": bool(r["active"])})
        out["zones"] = list(zones.values())
        out["masters"] = line_masters(cur)      # 25-Dec-2026: for linking SWCT processes to Shift Allocation processes
    return out


@router.get("")
def list_swct(full: int = Query(0), user=Depends(get_current_user)):
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = _state(cur, bool(full))
        conn.rollback()
    return out


@router.get("/page/{key}/{kind}")
def swct_page(key: str, kind: str):
    """The check sheet (no login: opened in the sheet frame, like /control-board-docs/)."""
    if not re.fullmatch(r"[0-9a-f]{32}", key or "") or kind not in KINDS:
        raise HTTPException(404, "Not found")
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        # a deleted SWCT's sheets still open: Historical shows old months with them
        cur.execute("""SELECT id, page_key, monitor_file, daily_file, monitor_prefix, daily_prefix, data
                         FROM mes_swct WHERE page_key = %s""", (key,))
        r = cur.fetchone()
        conn.rollback()
    if not r:
        raise HTTPException(404, "Not found")
    if r["monitor_file"] and r["daily_file"]:
        return RedirectResponse(DOC_BASE + r[kind + "_file"], status_code=307)
    return Response(content=_render(kind, dict(r)), media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=600",
                             "Content-Security-Policy": "sandbox allow-scripts allow-modals allow-popups"})


# ── write ────────────────────────────────────────────────────────────────────
class ParseIn(BaseModel):
    file_name: str = Field("", max_length=200)
    file_b64: str


class SwctIn(BaseModel):
    name: str = Field(..., max_length=200)
    data: Optional[dict] = None
    file_name: Optional[str] = Field(None, max_length=200)
    file_b64: Optional[str] = None


def _who(user) -> str:
    return (user or {}).get("username") or "?"


def _clean_name(v, what="Name") -> str:
    v = re.sub(r"\s+", " ", str(v or "")).strip()
    if not v:
        raise HTTPException(422, f"{what} is required")
    if len(v) > NAME_MAX:
        raise HTTPException(422, f"{what}: at most {NAME_MAX} characters")
    return v


def _check_renders(data: dict) -> dict:
    """The two sheets made from this data (before anything is saved): {monitor, daily} HTML."""
    row = {"id": 0, "page_key": "check-" + secrets.token_hex(8), "data": data, "monitor_prefix": "s0r", "daily_prefix": "s0p"}
    try:
        return {k: _render(k, row) for k in KINDS}
    finally:
        with _cache_lock:
            for k in KINDS:
                _cache.pop((row["page_key"], k), None)


class PreviewIn(BaseModel):
    data: dict


@router.post("/preview")
def preview(body: PreviewIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Both check sheets of the SWCT as typed / read, nothing saved."""
    return _check_renders(_norm(body.data))


@router.post("/parse")
def parse(body: ParseIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Read the processes from a workbook, nothing saved (the tab shows them to check / correct)."""
    return _parse_xlsx(_open(body.file_b64))


@router.post("")
def add_swct(body: SwctIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    _ensure()
    name = _clean_name(body.name, "SWCT name")
    data = _norm(body.data)
    raw = _open(body.file_b64) if body.file_b64 else None
    _check_renders(data)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT 1 FROM mes_swct WHERE deleted_at IS NULL AND LOWER(name) = LOWER(%s)", (name,))
        if cur.fetchone():
            raise HTTPException(409, f"An SWCT named {name} already exists: edit it instead")
        cur.execute("""INSERT INTO mes_swct (name, page_key, data, src_name, src_xlsx, uploaded_by, updated_by)
                       VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s) RETURNING id""",
                    (name, secrets.token_hex(16), json.dumps(data), ((body.file_name or "")[:200] or None) if raw else None,
                     raw, _who(user), _who(user)))
        sid = cur.fetchone()["id"]
        cur.execute("UPDATE mes_swct SET monitor_prefix = %s, daily_prefix = %s WHERE id = %s",
                    (f"s{sid}r", f"s{sid}p", sid))
        conn.commit()
        out = _state(cur, True)
        conn.rollback()
    return {"ok": True, "id": sid, **out}


@router.put("/{swct_id:int}")
def edit_swct(swct_id: int, body: SwctIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Rename; with data: a new version (new sheet address; a built-in one is made from the format from now on,
    with its own entry keys, so the month's ticks stay in place).  The old version goes to the backup."""
    from routers import delete_guard as dg
    _ensure()
    name = _clean_name(body.name, "SWCT name")
    data = _norm(body.data) if body.data is not None else None
    raw = _open(body.file_b64) if body.file_b64 else None
    if data is not None:
        _check_renders(data)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_swct WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (swct_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "SWCT not found")
        cur.execute("SELECT 1 FROM mes_swct WHERE deleted_at IS NULL AND LOWER(name) = LOWER(%s) AND id <> %s",
                    (name, swct_id))
        if cur.fetchone():
            raise HTTPException(409, f"An SWCT named {name} already exists")
        try:                                   # 25-Dec-2026: only the master links changed?
            same = data is not None and _no_masters(_norm(old["data"])) == _no_masters(data)
        except HTTPException:
            same = False
        if data is None or data == old["data"]:
            cur.execute("UPDATE mes_swct SET name = %s, updated_by = %s, updated_at = now() WHERE id = %s",
                        (name, _who(user), swct_id))
        elif same:
            # the links are read when the sheet opens: same sheets, same version; the old data is kept in the backup
            keep = {k: v for k, v in dict(old).items() if k != "src_xlsx"}
            dg.trash(cur, "swct-links", {"swct_id": swct_id, "version": old["version"]}, keep, _who(user))
            new = old["data"] if isinstance(old["data"], dict) else json.loads(old["data"] or "{}")
            new = json.loads(json.dumps(new))
            for p, q in zip(new.get("processes") or [], data["processes"]):
                if q.get("masters"):
                    p["masters"] = q["masters"]
                else:
                    p.pop("masters", None)
            cur.execute("UPDATE mes_swct SET name = %s, data = %s::jsonb, updated_by = %s, updated_at = now() WHERE id = %s",
                        (name, json.dumps(new), _who(user), swct_id))
        else:
            keep = {k: v for k, v in dict(old).items() if k != "src_xlsx"}
            dg.trash(cur, "swct-version", {"swct_id": swct_id, "version": old["version"]}, keep, _who(user))
            cur.execute("""UPDATE mes_swct SET name = %s, data = %s::jsonb, page_key = %s, monitor_file = NULL,
                                  daily_file = NULL, version = version + 1, updated_by = %s, updated_at = now()
                            WHERE id = %s""",
                        (name, json.dumps(data), secrets.token_hex(16), _who(user), swct_id))
            if raw:
                cur.execute("""UPDATE mes_swct SET src_name = %s, src_xlsx = %s, uploaded_by = %s, uploaded_at = now()
                                WHERE id = %s""", ((body.file_name or "")[:200] or None, raw, _who(user), swct_id))
        conn.commit()
        out = _state(cur, True)
        conn.rollback()
    return {"ok": True, **out}


@router.delete("/{swct_id:int}")
def delete_swct(swct_id: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Marked deleted (kept, with a backup); not while a group uses it."""
    from routers import delete_guard as dg
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_swct WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (swct_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "SWCT not found")
        cur.execute("SELECT name FROM mes_swct_group WHERE deleted_at IS NULL AND swct_id = %s ORDER BY id", (swct_id,))
        used = [r["name"] for r in cur.fetchall()]
        if used:
            raise HTTPException(409, f"Used by the group {', '.join(used)}: give that group another SWCT or delete it first")
        keep = {k: v for k, v in dict(old).items() if k != "src_xlsx"}
        bid = dg.trash(cur, "swct", {"swct_id": swct_id}, keep, _who(user))
        cur.execute("UPDATE mes_swct SET deleted_at = now(), deleted_by = %s WHERE id = %s", (_who(user), swct_id))
        conn.commit()
        out = _state(cur, True)
        conn.rollback()
    return {"ok": True, "backup_id": bid, **out}


# ── groups ───────────────────────────────────────────────────────────────────
class GroupIn(BaseModel):
    name: str = Field(..., max_length=200)
    swct_id: Optional[int] = None
    line_ids: List[int] = Field(default_factory=list, max_length=400)


def _log_lines(cur, rows, who: str) -> None:
    """rows = [(line_id, swct_id, group_id)]: the line had that SWCT until now."""
    for lid, sid, gid in rows:
        if sid:
            cur.execute("INSERT INTO mes_swct_line_log (line_id, swct_id, group_id, set_by) VALUES (%s, %s, %s, %s)",
                        (lid, sid, gid, who))


def _save_group(cur, gid: Optional[int], body: GroupIn, who: str) -> int:
    name = _clean_name(body.name, "Group name").upper()
    lines = sorted(set(int(i) for i in body.line_ids))
    if not body.swct_id:
        raise HTTPException(422, "Pick the SWCT")
    if not lines:
        raise HTTPException(422, "Pick at least one line")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_swct_group'))")       # one group save at a time
    cur.execute("SELECT 1 FROM mes_swct WHERE deleted_at IS NULL AND id = %s", (body.swct_id,))
    if not cur.fetchone():
        raise HTTPException(422, "The picked SWCT no longer exists: reload the page")
    cur.execute("SELECT id FROM mes_lines WHERE id = ANY(%s)", (lines,))
    if len(cur.fetchall()) != len(lines):
        raise HTTPException(422, "A picked line no longer exists: reload the page")
    cur.execute("""SELECT 1 FROM mes_swct_group WHERE deleted_at IS NULL AND UPPER(name) = %s
                     AND id IS DISTINCT FROM %s""", (name, gid))
    if cur.fetchone():
        raise HTTPException(409, f"An SWCT group named {name} already exists")
    # what changes for each line (logged: Historical keeps showing a line's old months with its old SWCT)
    cur.execute("""SELECT l.line_id, l.group_id, g.swct_id FROM mes_swct_line l JOIN mes_swct_group g ON g.id = l.group_id
                    WHERE l.line_id = ANY(%s) OR l.group_id = %s""", (lines, gid if gid is not None else -1))
    now = cur.fetchall()
    _log_lines(cur, [(r["line_id"], r["swct_id"], r["group_id"]) for r in now
                     if r["swct_id"] != body.swct_id or r["line_id"] not in lines], who)
    if gid is None:
        cur.execute("INSERT INTO mes_swct_group (name, swct_id, updated_by) VALUES (%s, %s, %s) RETURNING id",
                    (name, body.swct_id, who))
        gid = cur.fetchone()["id"]
    else:
        cur.execute("""UPDATE mes_swct_group SET name = %s, swct_id = %s, updated_by = %s, updated_at = now()
                        WHERE id = %s AND deleted_at IS NULL""", (name, body.swct_id, who, gid))
        if cur.rowcount == 0:
            raise HTTPException(404, "Group not found")
    # the group's lines: lines left out leave it; a picked line of another group moves here
    cur.execute("DELETE FROM mes_swct_line WHERE group_id = %s AND NOT (line_id = ANY(%s))", (gid, lines))
    for lid in lines:
        cur.execute("""INSERT INTO mes_swct_line (line_id, group_id, set_by) VALUES (%s, %s, %s)
                       ON CONFLICT (line_id) DO UPDATE SET group_id = EXCLUDED.group_id, set_by = EXCLUDED.set_by,
                                                         set_at = now()
                       WHERE mes_swct_line.group_id <> EXCLUDED.group_id""", (lid, gid, who))
    return gid


@router.post("/groups")
def add_group(body: GroupIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        gid = _save_group(cur, None, body, _who(user))
        conn.commit()
        out = _state(cur, True)
        conn.rollback()
    return {"ok": True, "id": gid, **out}


@router.put("/groups/{group_id:int}")
def edit_group(group_id: int, body: GroupIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    from routers import delete_guard as dg
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_swct_group WHERE id = %s AND deleted_at IS NULL", (group_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Group not found")
        cur.execute("SELECT line_id FROM mes_swct_line WHERE group_id = %s ORDER BY line_id", (group_id,))
        before = {**dict(old), "line_ids": [r["line_id"] for r in cur.fetchall()]}
        dg.trash(cur, "swct-group-edit", {"group_id": group_id}, before, _who(user))
        _save_group(cur, group_id, body, _who(user))
        conn.commit()
        out = _state(cur, True)
        conn.rollback()
    return {"ok": True, **out}


@router.delete("/groups/{group_id:int}")
def delete_group(group_id: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Marked deleted (kept); its lines then show "SWCT not uploaded yet" until put in another group."""
    from routers import delete_guard as dg
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_swct_group WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (group_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Group not found")
        cur.execute("SELECT line_id FROM mes_swct_line WHERE group_id = %s ORDER BY line_id", (group_id,))
        line_ids = [r["line_id"] for r in cur.fetchall()]
        bid = dg.trash(cur, "swct-group", {"group_id": group_id}, {**dict(old), "line_ids": line_ids}, _who(user))
        _log_lines(cur, [(lid, old["swct_id"], group_id) for lid in line_ids], _who(user))
        cur.execute("UPDATE mes_swct_group SET deleted_at = now(), deleted_by = %s WHERE id = %s",
                    (_who(user), group_id))
        cur.execute("DELETE FROM mes_swct_line WHERE group_id = %s", (group_id,))
        conn.commit()
        out = _state(cur, True)
        conn.rollback()
    return {"ok": True, "backup_id": bid, **out}

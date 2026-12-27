"""
routers/ojt_records.py — OJT ("ON JOB TRAINING") records, 2026-11-26.

Operator (26-Nov-2026): the maintenance app's OJT format (Maintenance Documents → OJT,
TBDI / HR / F / 014) on the MES Change Information Note page, as its second type
("CIN wale page ke saath add kar de, uske andar do type: ek CIN ka aur dusra OJT ka").
Same form, typed by hand as in the maintenance app (operator: "keep it as is"):
training subjects, duration, trainer, date of training; a table of employees
(code, name, department / area, signature); details of the training; trainer's
signature.  Form + saved list.  MES's own table: the maintenance app is not touched.

Table mes_ojt_records (created on the first save; the GETs never run DDL) and
mes_ojt_log (create / edit, old → new, who, when).  DELETE (admin / plant_head):
the delete password is asked by DeleteGuard; the record is kept in
mes_deleted_items (kind "ojt-record"), so it can be put back.

2026-11-26 (operator, later): OJT standards per zone live in Standard Data → OJT (a group of
processes + the training details; routers/standard_data.py, mes_std_ojt).  When MES raises a
Change Information Note for an operator change, the OJT of the process he was put on is
attached to it at once (attach_cin_ojts, run by the CIN sweep): training subject = the
group's process names, details = the standard's, the operator in the employee table, the
note's date, trainer = the line leader of that shift (his signature as the trainer's).

GET    /api/ojt                list (newest date first)
GET    /api/ojt/{id}           one record
POST   /api/ojt                {training_subjects, duration, trainer, date_of_training, rows[], details, trainer_signature}
PUT    /api/ojt/{id}           same body
DELETE /api/ojt/{id}           admin / plant_head
GET    /api/ojt/form-info      {today, trainers[]} for the blank form

2026-12-05 (operator, photo of the blank OJT form): "trainer me leader name and shift incharge
section incharge ka drop-down laga de taki wo agar kisi ko special training dena chahe toh unke
sign fetch ho jaye … current day se past date ke liye fill nahi honi chahiye aur na hi future
date ke liye".
  • Trainer = a pick from the line leaders, shift in-charges and section in-charges of the
    login's zone(s) (form-info); the record keeps the login (trainer_id), so the trainer's
    saved signature shows on the sheet.  A typed trainer name is refused (400) on a new
    record or when the trainer is changed; an unchanged trainer is kept as it is.
  • Date of training = today's production date (08:30 → 08:30), set by the server on a new
    record; any other date → 400.  A saved record keeps its own date (it cannot be changed).
2026-12-05 (later, operator): "save hand type OJT in historical data okay with zone line etc filter"
  • A hand-typed OJT belongs to a LINE (picked above the sheet; required on a new record; a line of
    the login).  Column mes_ojt_records.line_id (added by _ensure on the first save).  An OJT
    attached to a CIN takes the CIN's line.  The list / one record carry line_id, line_name and
    zone_name; Historical Data → OJT filters them by zone / line / month.
  • A hand-typed OJT with a line is seen by the logins of that line (and its maker).
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2.extras import Json
from pydantic import BaseModel

from auth import FLOOR_SCOPED_ROLES, get_current_user, require_admin
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code
from ddl_once import once
from html import escape as _esc
from html.parser import HTMLParser

router = APIRouter(prefix="/api/ojt", tags=["ojt"])

MAX_ROWS = 200
TEXT_MAX = 300
# 2026-11-27 — the operator signs on the screen (the pad in OjtRecords.jsx): the
# signature cell then holds a PNG data URL.  Typed text still works (120 chars).
SIGN_MAX = 150_000
_SIGN_RE = re.compile(r"^data:image/png;base64,[A-Za-z0-9+/=]+$")
LONG_MAX = 4000
ROW_KEYS = ("emp_code", "emp_name", "dept_area", "signature")
FIELDS = ("training_subjects", "duration", "trainer", "date_of_training", "details", "trainer_signature")
# 2026-12-05 — who can be picked as the trainer
TRAINER_ROLES = ("leader", "shift_incharge", "section_incharge")
ROLE_LABEL = {"leader": "Line Leader", "shift_incharge": "Shift In-charge", "section_incharge": "Section In-charge"}


@once
def _ensure(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_ojt_records (
                     id                 SERIAL PRIMARY KEY,
                     training_subjects  TEXT NOT NULL DEFAULT '',
                     duration           TEXT NOT NULL DEFAULT '',
                     trainer            TEXT NOT NULL DEFAULT '',
                     date_of_training   DATE,
                     rows               JSONB NOT NULL DEFAULT '[]'::jsonb,
                     details            TEXT NOT NULL DEFAULT '',
                     trainer_signature  TEXT NOT NULL DEFAULT '',
                     created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                     created_by         TEXT,
                     updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                     updated_by         TEXT)""")
    # 2026-11-26: the note it is attached to, the standard it came from, the trainer's login
    # 2026-12-05: the line of a hand-typed OJT (one attached to a CIN takes the CIN's line)
    for col in ("cin_id", "std_id", "trainer_id", "line_id"):
        cur.execute(f"ALTER TABLE mes_ojt_records ADD COLUMN IF NOT EXISTS {col} INTEGER")
    cur.execute("""CREATE UNIQUE INDEX IF NOT EXISTS mes_ojt_records_cin ON mes_ojt_records (cin_id)
                    WHERE cin_id IS NOT NULL""")
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_ojt_log (
                     id          SERIAL PRIMARY KEY,
                     ojt_id      INTEGER NOT NULL,
                     action      TEXT NOT NULL,
                     old_values  JSONB,
                     new_values  JSONB,
                     by_user     TEXT,
                     at          TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("CREATE INDEX IF NOT EXISTS mes_ojt_log_ojt ON mes_ojt_log (ojt_id)")


def _exists(cur) -> bool:
    cur.execute("SELECT to_regclass('public.mes_ojt_records') AS t")
    return bool((cur.fetchone() or {}).get("t"))


class OjtRow(BaseModel):
    emp_code: Optional[str] = ""
    emp_name: Optional[str] = ""
    dept_area: Optional[str] = ""
    signature: Optional[str] = ""


class OjtBody(BaseModel):
    training_subjects: Optional[str] = ""
    duration: Optional[str] = ""
    trainer: Optional[str] = ""
    date_of_training: Optional[str] = ""
    rows: List[OjtRow] = []
    details: Optional[str] = ""
    trainer_signature: Optional[str] = ""
    trainer_id: Optional[int] = None          # 2026-12-05: the trainer picked from the list
    line_id: Optional[int] = None             # 2026-12-05: the line of a hand-typed OJT


def _t(s, n=TEXT_MAX) -> str:
    return re.sub(r"[ \t]+", " ", str(s or "").replace("\r", "")).strip()[:n]


def _sign(v) -> str:
    """A row's signature: a drawn PNG (data URL, checked and size-capped) or short text."""
    s = str(v or "").strip()
    if s.startswith("data:"):
        if len(s) > SIGN_MAX or not _SIGN_RE.match(s):
            raise HTTPException(400, "The signature picture is not valid or too large: sign again")
        return s
    return _t(s, 120)


# ── 2026-11-27 (operator): the training details can carry BOLD / coloured text and pictures
# ("slider zone ki OJT me images bhi hai … kuch font/heading bold hai, bold and colour change
# ka option").  Such details are HTML from the editor; this allow-list keeps only simple
# formatting (b / i / u, colour, lists, tables) and pictures stored by Standard Data
# (/api/standard-data/ojt-image/<key>).  Everything else (scripts, links, events, other
# images) is dropped.  Plain-text details (the older ones) stay plain text.
RICH_MAX = 60000
_RICH_RE = re.compile(r"<(b|strong|i|em|u|br|div|p|span|font|img|ul|ol|li|table)\b", re.I)
_R_TAGS = {"b", "strong", "i", "em", "u", "br", "div", "p", "span", "font", "ul", "ol", "li", "img",
           "table", "thead", "tbody", "tr", "td", "th"}
_R_VOID = {"br", "img"}
_R_DROP = {"script", "style", "head", "title", "xml", "template", "iframe", "object", "svg", "math",
           "noscript", "textarea", "select", "button", "frameset", "applet"}     # dropped with what is inside
_R_COLOR = re.compile(r"^(#[0-9a-f]{3,8}|rgba?\(\s*[\d.]+%?\s*,\s*[\d.]+%?\s*,\s*[\d.]+%?\s*(,\s*[\d.]+\s*)?\)|[a-z]{3,20})$", re.I)
_R_DECO = re.compile(r"^(underline|line-through|none)( (underline|line-through))?$", re.I)
_R_STYLE = {"color": _R_COLOR, "background-color": _R_COLOR,
            "font-weight": re.compile(r"^(bold|bolder|normal|[1-9]00)$", re.I),
            "font-style": re.compile(r"^(italic|normal)$", re.I),
            "text-decoration": _R_DECO, "text-decoration-line": _R_DECO,
            "text-align": re.compile(r"^(left|right|center|justify)$", re.I)}
OJT_IMG_RE = re.compile(r"^/api/standard-data/ojt-image/[0-9a-f]{32}$")
# 2026-11-27 (operator): "picture thoda sa left ya right karna chahu toh nahi ho rahi" — a picture may
# keep a gap on its left, as a share of the line ("margin-left: 12.5%"), so it sits anywhere across.
_R_IMG_GAP = re.compile(r"^(\d{1,2}(\.\d{1,2})?)%$")


class _Rich(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.drop = [], [], 0

    @staticmethod
    def _attrs(t, a):
        out = {}
        if t == "img":
            src = str(a.get("src") or "").strip()
            if not OJT_IMG_RE.match(src):
                return None
            out["src"] = src
            out["alt"] = str(a.get("alt") or "")[:80]
            w = str(a.get("width") or "").strip()
            if w.isdigit() and 8 <= int(w) <= 2000:
                out["width"] = w
            for part in str(a.get("style") or "").split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    m = _R_IMG_GAP.match(v.strip())
                    if k.strip().lower() == "margin-left" and m and float(m.group(1)) <= 95:
                        out["style"] = f"margin-left: {v.strip()}"
            return out
        if t == "font":
            c = str(a.get("color") or "").strip()
            if _R_COLOR.match(c):
                out["color"] = c
        if t in ("td", "th"):
            for k in ("colspan", "rowspan"):
                v = str(a.get(k) or "").strip()
                if v.isdigit() and 1 <= int(v) <= 50:
                    out[k] = v
        keep = []
        for part in str(a.get("style") or "").split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                k, v = k.strip().lower(), v.strip()
                rx = _R_STYLE.get(k)
                if rx and rx.match(v):
                    keep.append(f"{k}: {v}")
        if keep:
            out["style"] = "; ".join(keep)
        return out

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in _R_DROP:
            self.drop += 1
            return
        if self.drop or t not in _R_TAGS:
            return
        a = self._attrs(t, dict(attrs))
        if a is None:
            return
        self.out.append("<" + t + "".join(f' {k}="{_esc(v, quote=True)}"' for k, v in a.items()) + ">")
        if t not in _R_VOID:
            self.stack.append(t)

    def handle_startendtag(self, tag, attrs):
        t = tag.lower()
        self.handle_starttag(tag, attrs)
        if t not in _R_VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in _R_DROP:
            self.drop = max(0, self.drop - 1)
            return
        if self.drop or t in _R_VOID or t not in self.stack:
            return
        while self.stack:
            x = self.stack.pop()
            self.out.append(f"</{x}>")
            if x == t:
                break

    def handle_data(self, d):
        if not self.drop:
            self.out.append(_esc(d, quote=False))


def is_rich(s) -> bool:
    return bool(_RICH_RE.search(str(s or "")))


def rich_html(s) -> str:
    """The allow-listed HTML of the editor's details (see above)."""
    p = _Rich()
    p.feed(str(s or "").replace("\r", ""))
    p.close()
    while p.stack:
        p.out.append(f"</{p.stack.pop()}>")
    return "".join(p.out).strip()


def rich_blank(h) -> bool:
    """No words and no picture."""
    if "<img" in h:
        return False
    return not re.sub(r"(&nbsp;|\xa0|\s)+", "", re.sub(r"<[^>]*>", "", h))


def details_of(v, plain_max=LONG_MAX) -> str:
    """Training details as kept: allow-listed HTML when formatted, else the plain text."""
    if is_rich(v):
        h = rich_html(v)
        if len(h) > RICH_MAX:
            raise HTTPException(400, "The training details are too long")
        return "" if rich_blank(h) else h
    return _t(v, plain_max)


def _is_quality(user) -> bool:
    """2026-11-27 (operator): "quality ke liye OJT ko read only rahne de" — the Quality
    in-charge and the Quality department see the OJT but cannot change it."""
    if not user or user.get("role") in ("admin", "plant_head"):
        return False
    if user.get("role") == "quality_incharge":
        return True
    if user.get("role") != "department":
        return False
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT lower(COALESCE(d.slug, d.name, '')) AS s FROM mes_admin a
                         LEFT JOIN mes_departments d ON d.id = a.department_id WHERE a.id = %s""", (user.get("id"),))
        return ((cur.fetchone() or {}).get("s") or "") == "quality"


def _no_quality(user) -> None:
    if _is_quality(user):
        raise HTTPException(403, "Quality can view the OJT only")


def _clean(body: OjtBody) -> dict:
    d = (body.date_of_training or "").strip()
    day = None
    if d:
        try:
            day = date.fromisoformat(d[:10])
        except ValueError:
            raise HTTPException(400, "Date of training must be a date (YYYY-MM-DD)")
    rows = [{k: (_sign(getattr(r, k)) if k == "signature" else _t(getattr(r, k), 120)) for k in ROW_KEYS}
            for r in (body.rows or [])][:MAX_ROWS]
    while len(rows) > 1 and not any(rows[-1].values()):   # trailing empty rows are not kept
        rows.pop()
    out = {"training_subjects": _t(body.training_subjects), "duration": _t(body.duration, 80),
           "trainer": _t(body.trainer, 120), "date_of_training": day, "rows": rows,
           "details": details_of(body.details), "trainer_signature": _t(body.trainer_signature, 120)}
    if not (out["training_subjects"] or out["trainer"] or out["details"] or day
            or any(any(r.values()) for r in rows)):
        raise HTTPException(400, "Nothing filled in")
    return out


def _lmap(cur) -> dict:
    """{line_id: (line_name, zone_name)} of every line."""
    cur.execute("""SELECT l.id, l.line_name, z.zone_name FROM mes_lines l
                     LEFT JOIN mes_zones z ON z.id = l.zone_id""")
    return {int(x["id"]): (x.get("line_name") or f"Line {x['id']}", x.get("zone_name") or "") for x in cur.fetchall()}


def _line_of(r: dict) -> Optional[int]:
    """An OJT's line: the CIN's line when attached, else its own (hand-typed)."""
    lid = r.get("cin_line_id") if r.get("cin_id") else r.get("line_id")
    return int(lid) if lid else None


def _out(r: dict, lmap: Optional[dict] = None) -> dict:
    rows = r.get("rows") or []
    lid = _line_of(r)
    ln = (lmap or {}).get(lid) if lid else None
    return {"id": r["id"], "line_id": lid, "line_name": ln[0] if ln else None, "zone_name": ln[1] if ln else None, "training_subjects": r.get("training_subjects") or "", "duration": r.get("duration") or "",
            "trainer": sheet_name(r.get("trainer")),
            "date_of_training": r["date_of_training"].isoformat() if r.get("date_of_training") else "",
            "rows": rows, "details": r.get("details") or "", "trainer_signature": sheet_name(r.get("trainer_signature")),
            "count": sum(1 for x in rows if (x.get("emp_name") or x.get("emp_code"))),
            "cin_id": r.get("cin_id"), "cin_no": f"CIN-{int(r['cin_id']):05d}" if r.get("cin_id") else None,
            "std_id": r.get("std_id"), "trainer_id": r.get("trainer_id"),
            "created_by": r.get("created_by"), "updated_by": r.get("updated_by"),
            "created_at": r["created_at"].isoformat(timespec="minutes") if r.get("created_at") else None,
            "updated_at": r["updated_at"].isoformat(timespec="minutes") if r.get("updated_at") else None}


def _who(user) -> str:
    return str((user or {}).get("username") or "user")[:100]


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in d.items()}


def _line_scope(cur, user) -> Optional[set]:
    """1-Dec (operator: "login id ke according hi show ho — ss ki login hai toh only ss ke"):
    None = every line; else the lines assigned to this login in Assign Lines — the same rule
    as /api/lines/ (admin sees all; a floor role with no lines sees none; any other login
    with no lines sees all)."""
    if (user or {}).get("role") == "admin":
        return None
    cur.execute("SELECT line_id FROM mes_operator_lines WHERE admin_id = %s", (int((user or {}).get("id") or 0),))
    ids = {int(r["line_id"]) for r in cur.fetchall()}
    if ids:
        return ids
    return set() if (user or {}).get("role") in FLOOR_SCOPED_ROLES else None


def _visible(r: dict, scope: Optional[set], user) -> bool:
    """An OJT follows the line of the CIN it is attached to; a hand-typed one (no CIN)
    is shown to the login that made it."""
    if scope is None:
        return True
    if r.get("cin_id"):
        return r.get("cin_line_id") is not None and int(r["cin_line_id"]) in scope
    if str(r.get("created_by") or "") == _who(user):
        return True
    return bool(r.get("line_id")) and int(r["line_id"]) in scope     # 2026-12-05: the logins of its line


def _today() -> date:
    """Today's production date (08:30 → 08:30)."""
    from routers.standard_data import prod_date
    return prod_date()


def _trainer_rows(cur) -> list:
    """Every login that can be picked as the trainer, with its zone(s): a leader's zone tag
    (Employee Master) plus the zones of the lines assigned to it."""
    cur.execute("""SELECT a.id, a.username, a.role,
                          COALESCE(lm.signature_image LIKE 'data:image/%%', FALSE) AS signed,
                          lz.zone_name AS tag_zone,
                          (SELECT array_agg(DISTINCT z.zone_name) FROM mes_operator_lines ol
                             JOIN mes_lines l ON l.id = ol.line_id JOIN mes_zones z ON z.id = l.zone_id
                            WHERE ol.admin_id = a.id AND COALESCE(l.is_active, TRUE)) AS line_zones
                     FROM mes_admin a
                     LEFT JOIN mes_leader_meta lm ON lm.admin_id = a.id
                     LEFT JOIN mes_zones lz ON lz.id = lm.zone_id
                    WHERE a.role = ANY(%s) AND COALESCE(trim(a.username), '') <> ''
                    ORDER BY lower(a.username)""", (list(TRAINER_ROLES),))
    out = []
    for r in cur.fetchall():
        zones = set(r.get("line_zones") or [])
        if r.get("tag_zone"):
            zones.add(r["tag_zone"])
        out.append({"id": int(r["id"]), "name": sheet_name(r["username"]), "role": r["role"],
                    "role_label": ROLE_LABEL.get(r["role"], r["role"]), "zones": sorted(zones),
                    "signed": bool(r.get("signed"))})
    return out


def _user_zones(cur, user, scope: Optional[set]) -> Optional[set]:
    """The zones a login works in: the zones of its lines plus its own zone tag.  None = all
    (admin, an unassigned office login, or a login with no zone at all)."""
    if scope is None:
        return None
    zones = set()
    if scope:
        cur.execute("""SELECT DISTINCT z.zone_name FROM mes_lines l JOIN mes_zones z ON z.id = l.zone_id
                        WHERE l.id = ANY(%s)""", (sorted(scope),))
        zones |= {r["zone_name"] for r in cur.fetchall() if r.get("zone_name")}
    cur.execute("""SELECT z.zone_name FROM mes_leader_meta lm JOIN mes_zones z ON z.id = lm.zone_id
                    WHERE lm.admin_id = %s""", (int((user or {}).get("id") or 0),))
    zones |= {r["zone_name"] for r in cur.fetchall() if r.get("zone_name")}
    return zones or None


def _trainer_of(cur, tid) -> dict:
    """A picked trainer: must be a line leader / shift in-charge / section in-charge login."""
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        tid = 0
    cur.execute("SELECT id, username FROM mes_admin WHERE id = %s AND role = ANY(%s)", (tid, list(TRAINER_ROLES)))
    r = cur.fetchone()
    if not r or not str(r.get("username") or "").strip():
        raise HTTPException(400, "Pick the trainer from the list (line leader / shift in-charge / section in-charge)")
    return {"id": int(r["id"]), "name": _t(sheet_name(r["username"]), 120)}


@router.get("/form-info")
def form_info(user=Depends(get_current_user)):
    """The blank form's fixed date (today's production date) and the trainer list of the
    login's zone(s).  Read only, no DDL."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        scope = _line_scope(cur, user)
        zones = _user_zones(cur, user, scope)
        rows = [t for t in _trainer_rows(cur) if zones is None or zones & set(t["zones"])]
        lines = _user_lines(cur, scope)
        conn.rollback()
    return {"today": _today().isoformat(), "trainers": rows, "lines": lines}


def _user_lines(cur, scope: Optional[set]) -> list:
    """The active lines a login may give a hand-typed OJT to (its lines; every line when unscoped)."""
    cur.execute("""SELECT l.id, l.line_name, COALESCE(z.zone_name, '') AS zone_name FROM mes_lines l
                     LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE COALESCE(l.is_active, TRUE) ORDER BY z.zone_name NULLS LAST, l.line_name""")
    return [{"id": int(x["id"]), "name": x["line_name"] or f"Line {x['id']}", "zone": x["zone_name"]}
            for x in cur.fetchall() if scope is None or int(x["id"]) in scope]


def _line_ok(cur, lid, user) -> int:
    """A hand-typed OJT's line: an active line of the login."""
    try:
        lid = int(lid)
    except (TypeError, ValueError):
        lid = 0
    if not any(x["id"] == lid for x in _user_lines(cur, _line_scope(cur, user))):
        raise HTTPException(400, "Pick the line of this OJT (one of your lines)")
    return lid


_SELECT = """SELECT o.*, c.line_id AS cin_line_id
               FROM mes_ojt_records o LEFT JOIN mes_cb_cin c ON c.id = o.cin_id"""


@router.get("")
def list_ojt(user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur):
            return {"items": []}
        scope = _line_scope(cur, user)
        lmap = _lmap(cur)                              # before the list query (same cursor)
        cur.execute(_SELECT + """
                        ORDER BY o.date_of_training DESC NULLS LAST, o.id DESC LIMIT 1000""")
        items = [_out(dict(r), lmap) for r in cur.fetchall() if _visible(dict(r), scope, user)]
        # 2026-11-27 — the list carries no drawn signatures (the page opens a record
        # with GET /api/ojt/{id}); `signed` says a row has one
        for o in items:
            o["rows"] = [{**x, "signature": "" if str(x.get("signature") or "").startswith("data:") else x.get("signature"),
                          "signed": bool(x.get("signature"))} for x in (o.get("rows") or [])]
        return {"items": items}


@router.get("/{oid}")
def get_ojt(oid: int, user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur):
            raise HTTPException(404, "OJT record not found")
        cur.execute(_SELECT + " WHERE o.id = %s", (oid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "OJT record not found")
        if not _visible(dict(r), _line_scope(cur, user), user):
            raise HTTPException(403, "This OJT belongs to a line not assigned to your login")
        return _out(dict(r), _lmap(cur))


@router.post("")
def create_ojt(body: OjtBody, user=Depends(get_current_user)):
    _no_quality(user)
    v = _clean(body)
    who = _who(user)
    # 2026-12-05: an OJT is filled for today only (production date) — set here when not sent
    today = _today()
    if v["date_of_training"] is None:
        v["date_of_training"] = today
    elif v["date_of_training"] != today:
        raise HTTPException(400, f"The OJT can be filled for today only ({today:%d-%m-%Y}), not for a past or future date")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        tid = None
        if body.trainer_id:                            # 2026-12-05: the trainer is picked from the list
            t = _trainer_of(cur, body.trainer_id)
            v["trainer"], tid = t["name"], t["id"]
        elif v["trainer"]:
            raise HTTPException(400, "Pick the trainer from the list (line leader / shift in-charge / section in-charge)")
        if not body.line_id:                           # 2026-12-05: the line (Historical Data filters by it)
            raise HTTPException(400, "Pick the line of this OJT (above the sheet)")
        lid = _line_ok(cur, body.line_id, user)
        _ensure(cur)
        cur.execute("""INSERT INTO mes_ojt_records (training_subjects, duration, trainer, date_of_training, rows,
                                                     details, trainer_signature, trainer_id, line_id, created_by, updated_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (v["training_subjects"], v["duration"], v["trainer"], v["date_of_training"], Json(v["rows"]),
                     v["details"], v["trainer_signature"], tid, lid, who, who))
        r = dict(cur.fetchone())
        cur.execute("INSERT INTO mes_ojt_log (ojt_id, action, new_values, by_user) VALUES (%s,'create',%s,%s)",
                    (r["id"], Json(_jsonable({**v, "trainer_id": tid, "line_id": lid})), who))
        lmap = _lmap(cur)
        conn.commit()
    print(f"[OJT] record {r['id']} created by {who}", flush=True)
    return _out(r, lmap)


@router.put("/{oid}")
def update_ojt(oid: int, body: OjtBody, user=Depends(get_current_user)):
    _no_quality(user)
    v = _clean(body)
    who = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur):
            raise HTTPException(404, "OJT record not found")
        _ensure(cur)                                   # the 26-Nov columns (trainer_id) exist
        cur.execute("SELECT * FROM mes_ojt_records WHERE id = %s FOR UPDATE", (oid,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "OJT record not found")
        old = dict(old)
        # 2026-12-05: a saved OJT keeps its own date (an undated one may only get today's)
        old_day = old.get("date_of_training")
        # 2026-12-23 (operator: "list tab me bhi purane OJT lock kar de"): an OJT of an earlier production
        # day is locked for every login but the admin
        if old_day is not None and old_day < _today() and (user or {}).get("role") != "admin":
            raise HTTPException(423, "This OJT is of an earlier day and is locked: only the admin can correct it")
        if v["date_of_training"] != old_day:
            if old_day is None and v["date_of_training"] in (None, _today()):
                v["date_of_training"] = _today()
            else:
                raise HTTPException(400, "The date of training cannot be changed: the OJT is filled for its own day only")
        # the trainer: a new pick from the list, unchanged, or cleared; a typed name is refused
        otid = old.get("trainer_id")
        btid = int(body.trainer_id) if body.trainer_id else None
        if btid and btid != otid:
            t = _trainer_of(cur, btid)
            v["trainer"], keep_tid = t["name"], t["id"]
        elif sheet_name(v["trainer"]) == sheet_name(old.get("trainer")):
            keep_tid = otid
        elif not v["trainer"]:
            keep_tid = None
        else:
            raise HTTPException(400, "Pick the trainer from the list (line leader / shift in-charge / section in-charge)")
        # 2026-12-05: a hand-typed OJT's line can be moved to another line of the login; one
        # attached to a CIN follows the CIN (its own line_id stays empty)
        olid = old.get("line_id")
        lid = olid
        if not old.get("cin_id") and body.line_id and int(body.line_id) != (olid or 0):
            lid = _line_ok(cur, body.line_id, user)
        cin_line = None
        if old.get("cin_id"):
            cur.execute("SELECT line_id FROM mes_cb_cin WHERE id = %s", (old["cin_id"],))
            cin_line = (cur.fetchone() or {}).get("line_id")
        lmap = _lmap(cur)
        changed = {k: v[k] for k in (*FIELDS, "rows") if (old.get(k) or ("" if k != "rows" else [])) != (v[k] or ("" if k != "rows" else []))}
        if keep_tid != otid:
            changed["trainer_id"] = keep_tid
        if lid != olid:
            changed["line_id"] = lid
        if not changed:
            return _out({**old, "cin_line_id": cin_line}, lmap)
        cur.execute("""UPDATE mes_ojt_records SET training_subjects=%s, duration=%s, trainer=%s, date_of_training=%s,
                              rows=%s, details=%s, trainer_signature=%s, trainer_id=%s, line_id=%s, updated_at=now(), updated_by=%s
                        WHERE id=%s RETURNING *""",
                    (v["training_subjects"], v["duration"], v["trainer"], v["date_of_training"], Json(v["rows"]),
                     v["details"], v["trainer_signature"], keep_tid, lid, who, oid))
        r = dict(cur.fetchone())
        cur.execute("INSERT INTO mes_ojt_log (ojt_id, action, old_values, new_values, by_user) VALUES (%s,'edit',%s,%s,%s)",
                    (oid, Json(_jsonable({k: old.get(k) for k in changed})), Json(_jsonable(changed)), who))
        conn.commit()
    return _out({**r, "cin_line_id": cin_line}, lmap)


@router.delete("")
def delete_ojts(ids: str = Query(..., max_length=6000), user=Depends(require_admin)):
    """2026-12-14 (operator: Delete all): the OJT records the Historical → OJT tab shows (ids).  Each is kept in
    mes_deleted_items (restorable); a CIN's OJT is not attached again (attach_cin_ojts)."""
    from routers import delete_guard as dg
    try:
        ids = sorted({int(x) for x in str(ids or "").split(",") if x.strip()})
    except ValueError:
        raise HTTPException(400, "ids must be numbers separated by commas")
    if not ids or len(ids) > 500:
        raise HTTPException(400, "give 1 to 500 ids")
    who = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur):
            raise HTTPException(404, "OJT record not found")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_ojt_records WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (ids,))
        rows = [dict(x) for x in cur.fetchall()]
        if not rows:
            raise HTTPException(404, "OJT record not found")
        for r in rows:
            data = _out(r)
            dg.trash(cur, "ojt-record", {"id": r["id"]}, data, who, skip_autosave=False)
            cur.execute("DELETE FROM mes_ojt_records WHERE id = %s", (r["id"],))
            cur.execute("INSERT INTO mes_ojt_log (ojt_id, action, old_values, by_user) VALUES (%s,'delete',%s,%s)",
                        (r["id"], Json(data), who))
        conn.commit()
    print(f"[OJT] {len(rows)} records deleted by {who} (Delete all): {[r['id'] for r in rows]}", flush=True)
    return {"ok": True, "deleted": len(rows)}


@router.delete("/{oid}")
def delete_ojt(oid: int, user=Depends(require_admin)):
    """Delete a record (admin / plant_head; DeleteGuard asks the delete password
    first).  The record is kept in mes_deleted_items, so it can be put back."""
    from routers import delete_guard as dg
    who = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur):
            raise HTTPException(404, "OJT record not found")
        cur.execute("SELECT * FROM mes_ojt_records WHERE id = %s FOR UPDATE", (oid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "OJT record not found")
        data = _out(dict(r))
        bid = dg.trash(cur, "ojt-record", {"id": oid}, data, who, skip_autosave=False)
        cur.execute("DELETE FROM mes_ojt_records WHERE id = %s", (oid,))
        cur.execute("INSERT INTO mes_ojt_log (ojt_id, action, old_values, by_user) VALUES (%s,'delete',%s,%s)",
                    (oid, Json(data), who))
        conn.commit()
    print(f"[OJT] record {oid} deleted by {who} (backup {bid})", flush=True)
    return {"ok": True, "id": oid, "backup_id": bid}



# 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin login deletes an employee's signature
# (a row's drawn sign); HTTP DELETE = the delete password is asked.  The record as it was is kept in mes_deleted_items.
# (The trainer's sign is the picked trainer's saved signature: pick another trainer to change it.)
@router.delete("/{oid}/sign")
def delete_ojt_sign(oid: int, row: int = Query(..., ge=0, le=500), user=Depends(get_current_user)):
    if (user or {}).get("role") != "admin":
        raise HTTPException(403, "Only the admin can delete a sign")
    from routers import delete_guard as dg
    who = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _exists(cur):
            raise HTTPException(404, "OJT record not found")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT * FROM mes_ojt_records WHERE id = %s FOR UPDATE", (oid,))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "OJT record not found")
        r = dict(r)
        rows = list(r.get("rows") or [])
        if row >= len(rows) or not isinstance(rows[row], dict) or not str(rows[row].get("signature") or "").strip():
            raise HTTPException(404, "This row has no signature")
        dg.trash(cur, "ojt-sign", {"id": oid, "row": row}, _out(r), who, skip_autosave=False)
        old = rows[row].get("signature")
        rows[row] = {**rows[row], "signature": ""}
        cur.execute("UPDATE mes_ojt_records SET rows = %s, updated_at = now(), updated_by = %s WHERE id = %s",
                    (Json(rows), who, oid))
        cur.execute("INSERT INTO mes_ojt_log (ojt_id, action, old_values, by_user) VALUES (%s,'sign-delete',%s,%s)",
                    (oid, Json({"row": row, "emp_code": rows[row].get("emp_code"), "emp_name": rows[row].get("emp_name"),
                                "sign_chars": len(str(old or ""))}), who))
        conn.commit()
        cur.execute(_SELECT + " WHERE o.id = %s", (oid,))
        out = _out(dict(cur.fetchone()), _lmap(cur))
    print(f"[OJT] record {oid} row {row + 1}: signature DELETED by {who}", flush=True)
    return out


# ── 2026-11-26: OJT attached to the Change Information Note ─────────────────
OJT_FROM = date(2026, 11, 26)     # notes from this day on get their OJT (older ones are left as they are)
_PROC_RE = re.compile(r"^\S+\s*\(([^)]+)\)")


def proc_name(process) -> str:
    """The process name of a Shift Allocation column: the master machine name of
    "YHB_RC_01 (ROUND_REC_MAG_WELDING) ST#1" → ROUND_REC_MAG_WELDING; a column without a
    machine keeps its own name ("Manual Movement", "Oiling")."""
    s = str(process or "").strip()
    m = _PROC_RE.match(s)
    return (m.group(1) if m else re.sub(r"\s+(ST#\d+|KARAKURI)$", "", s, flags=re.I)).strip()


def pkey(s) -> str:
    """Names compared in one form (case, spaces, dashes and underscores ignored)."""
    return re.sub(r"[^A-Z0-9&,.]+", "", str(s or "").upper())


def attach_cin_ojts(cur) -> int:
    """Every active note MES raised for an operator change (from OJT_FROM) whose process
    belongs to an OJT standard of its zone gets that OJT once.  Also fills the trainer of
    a MES-made OJT that is still untouched once the line leader is saved in Shift Allocation.
    Returns how many OJTs were added."""
    from routers.control_board_cin import leader_of
    cur.execute("SELECT to_regclass('public.mes_std_ojt') AS t")
    if not (cur.fetchone() or {}).get("t"):
        return 0
    cur.execute("SELECT * FROM mes_std_ojt")                  # line_id may not exist yet (read path: no DDL)
    stds = [dict(r) for r in cur.fetchall()]
    if not stds:
        return 0
    _ensure(cur)
    idx = {}
    # 2026-11-27: an OJT of one line (YRA_SS, its processes merged its own way) comes first;
    # a process that line has no OJT for falls back to its zone's OJT
    for s in stds:
        for p in (s.get("processes") or []):
            idx[(("L", s["line_id"]) if s.get("line_id") else pkey(s["zone_name"]), pkey(p))] = s
    cur.execute("""SELECT c.id, c.line_id, c.mark_date, c.shift_name, c.op_code, c.op_name, c.process,
                          l.line_name, z.zone_name
                     FROM mes_cb_cin c JOIN mes_lines l ON l.id = c.line_id
                     LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE c.source = 'AUTO' AND c.active AND c.mark_date >= %s AND coalesce(c.process, '') <> ''
                      AND NOT EXISTS (SELECT 1 FROM mes_ojt_records o WHERE o.cin_id = c.id)""", (OJT_FROM,))
    notes = [dict(x) for x in cur.fetchall()]
    # 2026-12-14: a note whose OJT was deleted (Historical → OJT, CIN & OJT) does not get it again
    gone = set()
    if notes:
        cur.execute("SELECT to_regclass('public.mes_deleted_items') AS t")
        if (cur.fetchone() or {}).get("t"):
            cur.execute("""SELECT DISTINCT (data->>'cin_id')::int AS c FROM mes_deleted_items
                            WHERE kind = 'ojt-record' AND COALESCE(data->>'cin_id', '') ~ '^[0-9]+$'""")
            gone = {int(x["c"]) for x in cur.fetchall()}
    n = 0
    for c in notes:
        if c["id"] in gone:
            continue
        pk = pkey(proc_name(c.get("process")))
        s = idx.get((("L", c["line_id"]), pk)) or idx.get((pkey(c.get("zone_name")), pk))
        if not s:
            continue
        ld = leader_of(cur, c["line_id"], c["mark_date"], c.get("shift_name"))
        rows = [{"emp_code": _t(c.get("op_code"), 120), "emp_name": _t(c.get("op_name"), 120),
                 "dept_area": _t(c.get("line_name"), 120), "signature": ""}]
        # 2026-12-07: the OJT's own name when it has one (e.g. 4 WAY / 6 WAY FINAL INSPECTION)
        v = {"training_subjects": _t((s.get("title") or "").strip() or ", ".join(s.get("processes") or [])),
             "duration": _t(s.get("duration"), 80),
             "trainer": ld["name"] if ld else "", "date_of_training": c["mark_date"], "rows": rows,
             "details": details_of(s.get("details")), "trainer_signature": ld["name"] if ld else ""}
        cur.execute("""INSERT INTO mes_ojt_records (training_subjects, duration, trainer, date_of_training, rows, details,
                                                     trainer_signature, cin_id, std_id, trainer_id, created_by, updated_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'MES','MES')
                       ON CONFLICT (cin_id) WHERE cin_id IS NOT NULL DO NOTHING RETURNING id""",
                    (v["training_subjects"], v["duration"], v["trainer"], v["date_of_training"], Json(v["rows"]),
                     v["details"], v["trainer_signature"], c["id"], s["id"], ld["id"] if ld else None))
        x = cur.fetchone()
        if x:
            cur.execute("INSERT INTO mes_ojt_log (ojt_id, action, new_values, by_user) VALUES (%s,'attach',%s,'MES')",
                        (x["id"], Json({**_jsonable(v), "cin_id": c["id"], "std_id": s["id"]})))
            n += 1
            print(f"[OJT] record {x['id']} attached to CIN-{c['id']:05d} ({c.get('line_name')}, {proc_name(c.get('process'))})", flush=True)
    # the trainer, once the line leader is saved (only while MES's own record is untouched)
    cur.execute("""SELECT o.id, c.line_id, c.mark_date, c.shift_name FROM mes_ojt_records o
                     JOIN mes_cb_cin c ON c.id = o.cin_id
                    WHERE o.updated_by = 'MES' AND coalesce(o.trainer, '') = '' AND c.mark_date >= %s""", (OJT_FROM,))
    for o in [dict(x) for x in cur.fetchall()]:
        ld = leader_of(cur, o["line_id"], o["mark_date"], o.get("shift_name"))
        if ld:
            cur.execute("""UPDATE mes_ojt_records SET trainer = %s, trainer_signature = %s, trainer_id = %s
                            WHERE id = %s AND updated_by = 'MES' AND coalesce(trainer, '') = ''""",
                        (ld["name"], ld["name"], ld["id"], o["id"]))
    return n

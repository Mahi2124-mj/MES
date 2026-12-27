"""
routers/line_layouts.py — Admin Panel → Production → Standard Data → Line Layout.  2026-12-24.

Operator: "Standard data page me ek aur tab bana de line layout ke name se usme mai excel sheet me layout
upload karunga aur management dashboard par reflect hoga and line grouping ka option bhi add kar dena
jisse us group ki line me same layout reflect ho aur jo layout tere pas hai unko assign bhi kar dena baki
mai baad me upload kar dunga".

* A LAYOUT is one drawn page.  Upload: an Excel workbook (.xlsx / .xlsm); the picked worksheet's
  drawing (Excel shapes, connectors, text boxes, PNG / JPEG pictures) is drawn to SVG by the same
  converter as the Control Board layouts (Control_Board_Docs/_convert/xlsx_layout_to_html.py) and
  kept here with the original file.  A layout drawn only with cell colours has no drawing: the upload
  says so.  The four layouts that were already in the system are rows too ("built-in", their page is
  the static file in /control-board-docs/).
* A LAYOUT GROUP is a set of lines with the same layout(s) (one or more, in tab order).  A line is in
  one layout group at most.  These are NOT the Line Groups tab (that is the CIN rule).
* Every line of a group shows the group's layouts on the Control Board (Layout / Yamazumi Chart) and
  on the Management dashboard; a line in no group shows "Layout not uploaded yet".
* Seeded once (first use) with what the screens showed until now: Seat Slider lines except YRA_SS =
  Without + With Advance Bending, YRA_SS = YRA-SS, Recliner lines = Recliner.
* A drawn page is served at /api/standard-data/line-layouts/page/<key> (no login: the sheet frame cannot send one,
  same as /control-board-docs/).  The key is random and changes with every new version.  The page is
  served with a CSP sandbox, so it never runs as the MES site itself.
* Saves and deletes: admin + the Standard Data unlock token (as every Standard Data tab); deletes ask
  the delete password (DeleteGuard) and keep a backup (mes_deleted_items); a layout or group is only
  marked deleted (deleted_at), never removed.

GET    /api/standard-data/line-layouts                    layouts + groups + zones / lines
GET    /api/standard-data/line-layouts/page/{key}         the drawn page (HTML)
POST   /api/standard-data/line-layouts/preview            {file_name, file_b64, sheet?} -> sheets + drawn page, nothing saved
POST   /api/standard-data/line-layouts                    {name, file_name, file_b64, sheet} -> new layout
POST   /api/standard-data/line-layouts/{id}/version       {file_name, file_b64, sheet} -> new drawing, same layout and groups
PUT    /api/standard-data/line-layouts/{id}               {name}
PUT    /api/standard-data/line-layouts/{id}/edits         {edits: {m: {shape: [dx, dy]}, t: {text: [lines]}} | null}

* 2026-12-26 (operator: "yahan edit ka option bhi de" -> the texts of the drawing + "boxes move karne ka option bhi de";
  "company name box me only company name hi aaye and uploaded dated box me only line name jis bhi line ka mai layout open
  karu"; legend symbols smaller, on one line).  EDIT = moved boxes + changed texts, kept as `edits` on top of the drawing
  (the drawing itself is never changed: "Reset to Excel" brings it back; a new version clears them).  Every page is served
  with /control-board-docs/line-layout.js (header: company name only, "As on" + the line of ?line=; one-line legend;
  the edits; the editor with #lledit=1).  Built-in layouts are served here too (their static file + the script).
DELETE /api/standard-data/line-layouts/{id}
POST   /api/standard-data/line-layouts/groups             {name, layout_ids, line_ids}
PUT    /api/standard-data/line-layouts/groups/{id}        {name, layout_ids, line_ids}
DELETE /api/standard-data/line-layouts/groups/{id}
"""
from __future__ import annotations

import base64
import binascii
import importlib.util
import io
import os
import re
import secrets
import threading
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor
from ddl_once import once
from routers.page_lock import require_unlock

_STD_LOCK = require_unlock("standard-data")
router = APIRouter(prefix="/api/standard-data/line-layouts", tags=["line-layouts"])
IST = ZoneInfo("Asia/Kolkata")

MAX_FILE = 20 * 1024 * 1024            # the workbook as uploaded
MAX_UNZIPPED = 120 * 1024 * 1024       # all its parts together (a broken / packed file is refused)
NAME_MAX = 60
DOC_BASE = "/control-board-docs/"
# the converter and the workbook the legend's operator icon comes from (as for the built-in layouts)
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
_CONV = os.path.join(_ROOT, "Control_Board_Docs", "_convert", "xlsx_layout_to_html.py")
_ICON_BOOK = os.path.join(_ROOT, "Control_Board_Docs", "SS Line Layout(1).xlsx")

# what the Control Board / Management dashboard showed until 24-12 (ControlBoard.jsx DOCS["layout-yamazumi"])
BUILTIN = [
    ("Without Advance Bending", "seat-slider-line-layout.html"),
    ("With Advance Bending", "seat-slider-line-layout-advance-bending.html"),
    ("YRA-SS", "yra-ss-line-layout.html"),
    ("Recliner", "recliner-line-layout.html"),
]


# ── tables ───────────────────────────────────────────────────────────────────
@once
def _ensure() -> None:
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        # one worker at a time (two CREATE TABLE IF NOT EXISTS at once can still collide); seeded in the same go
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_line_layout_seed'))")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_line_layout (
                         id          SERIAL PRIMARY KEY,
                         name        VARCHAR(80) NOT NULL,
                         page_key    VARCHAR(40) NOT NULL UNIQUE,
                         static_file VARCHAR(120),
                         html        TEXT,
                         src_name    VARCHAR(200),
                         src_sheet   VARCHAR(120),
                         src_xlsx    BYTEA,
                         shapes      INTEGER,
                         version     INTEGER NOT NULL DEFAULT 1,
                         uploaded_by TEXT,
                         uploaded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                         updated_by  TEXT,
                         updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                         deleted_at  TIMESTAMPTZ,
                         deleted_by  TEXT)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_line_layout_group (
                         id          SERIAL PRIMARY KEY,
                         name        VARCHAR(80) NOT NULL,
                         layout_ids  INTEGER[] NOT NULL DEFAULT '{}',
                         updated_by  TEXT,
                         updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                         deleted_at  TIMESTAMPTZ,
                         deleted_by  TEXT)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_line_layout_line (
                         line_id     INTEGER PRIMARY KEY,
                         group_id    INTEGER NOT NULL,
                         set_by      TEXT,
                         set_at      TIMESTAMPTZ NOT NULL DEFAULT now())""")
        # 2026-12-26: Edit (moved boxes + changed texts on top of the drawing); ALTER only when missing (no lock otherwise)
        cur.execute("""SELECT column_name FROM information_schema.columns
                        WHERE table_schema = current_schema() AND table_name = 'mes_line_layout'""")
        have = {r["column_name"] for r in cur.fetchall()}
        for col, typ in (("edits", "JSONB"), ("edited_by", "TEXT"), ("edited_at", "TIMESTAMPTZ")):
            if col not in have:
                cur.execute(f"ALTER TABLE mes_line_layout ADD COLUMN IF NOT EXISTS {col} {typ}")
        _seed(cur)
        conn.commit()


def _seed(cur) -> None:
    """Once ever (no layout row at all, deleted ones included): the layouts already in the system and the
    lines they were shown on, so nothing changes on the screens.  Runs under _ensure's lock."""
    cur.execute("SELECT 1 FROM mes_line_layout LIMIT 1")
    if cur.fetchone():
        return
    ids = {}
    for name, f in BUILTIN:
        cur.execute("""INSERT INTO mes_line_layout (name, page_key, static_file, uploaded_by, updated_by)
                       VALUES (%s, %s, %s, 'system', 'system') RETURNING id""", (name, secrets.token_hex(16), f))
        ids[f] = cur.fetchone()["id"]
    cur.execute("""SELECT l.id, l.line_name, UPPER(COALESCE(z.zone_name, '')) AS zone
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id""")
    lines = cur.fetchall()
    yra = lambda n: bool(re.match(r"^YRA[\s_-]?SS$", str(n or "").strip(), re.I))
    plan = [("SEAT SLIDER", [ids["seat-slider-line-layout.html"], ids["seat-slider-line-layout-advance-bending.html"]],
             [r["id"] for r in lines if re.search(r"SEAT[\s_-]*SLIDER", r["zone"]) and not yra(r["line_name"])]),
            ("YRA-SS", [ids["yra-ss-line-layout.html"]], [r["id"] for r in lines if yra(r["line_name"])]),
            ("RECLINER", [ids["recliner-line-layout.html"]], [r["id"] for r in lines if r["zone"] == "RECLINER"])]
    for gname, lids, line_ids in plan:
        cur.execute("""INSERT INTO mes_line_layout_group (name, layout_ids, updated_by) VALUES (%s, %s, 'system')
                       RETURNING id""", (gname, lids))
        gid = cur.fetchone()["id"]
        for lid in line_ids:
            cur.execute("""INSERT INTO mes_line_layout_line (line_id, group_id, set_by) VALUES (%s, %s, 'system')
                           ON CONFLICT (line_id) DO NOTHING""", (lid, gid))


# ── the converter ────────────────────────────────────────────────────────────
_conv_mod, _conv_lock, _icon = None, threading.Lock(), None
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _conv():
    global _conv_mod
    with _conv_lock:
        if _conv_mod is None:
            spec = importlib.util.spec_from_file_location("xlsx_layout_to_html", _CONV)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _conv_mod = mod
    return _conv_mod


def _legend_icon(conv) -> str:
    """The operator icon of the built-in layouts' legend (same symbol set on every layout)."""
    global _icon
    if _icon is None:
        try:
            b = conv.Book(_ICON_BOOK, "drawing1.xml")
            _icon = b.image_uri(next((k for k, v in b.rels.items() if v.endswith("image2.png")), "")) or ""
        except Exception:
            _icon = ""
    return _icon


def _base(p: str) -> str:
    return p.replace("\\", "/").rsplit("/", 1)[-1]


def _sheets(z: zipfile.ZipFile) -> list:
    """[{name, sheet_file, drawing, shapes}] in workbook order."""
    try:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    except (KeyError, ET.ParseError):
        raise HTTPException(422, "This is not an Excel workbook (.xlsx / .xlsm)")
    names = set(z.namelist())
    out = []
    for s in wb.iter(_MAIN + "sheet"):
        tgt = rels.get(s.get(_REL + "id")) or ""
        sf = _base(tgt)
        drawing, shapes = None, 0
        srel = "xl/worksheets/_rels/%s.rels" % sf
        if sf and srel in names:
            for r in ET.fromstring(z.read(srel)):
                if str(r.get("Type", "")).endswith("/drawing"):
                    drawing = _base(r.get("Target", ""))
                    break
        if drawing and "xl/drawings/" + drawing in names:
            d = ET.fromstring(z.read("xl/drawings/" + drawing))
            shapes = len(list(d))
        else:
            drawing = None
        out.append({"name": s.get("name") or sf, "sheet_file": sf, "drawing": drawing, "shapes": shapes})
    return out


def _open(file_b64: str) -> tuple:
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
    except zipfile.BadZipFile:
        raise HTTPException(422, "This is not an Excel workbook (.xlsx / .xlsm). An old .xls file: save it as .xlsx first.")
    return raw, z


def _draw(z: zipfile.ZipFile, sheet: Optional[str], title: str) -> dict:
    """The picked (or first drawn) worksheet -> {sheets, sheet, shapes, caption, html}."""
    sheets = _sheets(z)
    drawn = [s for s in sheets if s["drawing"] and s["shapes"]]
    if not drawn:
        raise HTTPException(422, "No drawing in this workbook: the layout must be drawn with Excel shapes or pictures "
                                 "(a layout made only with cell colours cannot be shown).")
    s = next((x for x in drawn if x["name"] == sheet), None) if sheet else drawn[0]
    if s is None:
        raise HTTPException(422, f"Sheet {sheet!r} has no drawing")
    conv = _conv()
    try:
        book = conv.Book.__new__(conv.Book)
        book.z = z
        book.theme = conv.Book._theme(book) if "xl/theme/theme1.xml" in z.namelist() else {}
        if not hasattr(book, "ln_widths"):
            book.ln_widths = []
        relname = "xl/drawings/_rels/%s.rels" % s["drawing"]
        book.rels = conv.Book._rels(book, relname) if relname in z.namelist() else {}
        book.drawing = ET.fromstring(z.read("xl/drawings/" + s["drawing"]))
        book.markers = {}
        nodes = []
        for _kind, _row, _col, shp in conv.anchors(book):
            if shp is None:
                continue
            if shp.tag.endswith("pic"):              # EMF / WMF pictures are skipped, as for the built-in layouts
                blip = shp.find(".//a:blip", conv.NS)
                if blip is None or book.image_uri(blip.get(conv.R_EMBED)) is None:
                    continue
            nodes.append(shp)
        if not nodes:
            raise HTTPException(422, f"Sheet {s['name']!r}: nothing that can be drawn (only EMF pictures?)")
        texts = conv.sheet_texts(z, s["sheet_file"])
        cap = next((t for (_r, _c), t in sorted(texts.items()) if t.lower().startswith("as on")), "")
        svg = conv.svg_for(book, nodes)
        html = conv.page(title, cap, svg, conv.legend_html(book, _legend_icon(conv)),
                         "Uploaded " + datetime.now(IST).strftime("%d-%m-%Y"))
    except HTTPException:
        raise
    except Exception as e:                           # a drawing the converter cannot read
        raise HTTPException(422, f"Sheet {s['name']!r} could not be drawn ({type(e).__name__})")
    # relative script / asset paths (cb-pdf.js, cb-pdf-render.js) resolve in /control-board-docs/
    html = html.replace("<head>", '<head>\n<base href="%s">' % DOC_BASE, 1)
    return {"sheets": [{"name": x["name"], "shapes": x["shapes"]} for x in sheets if x["drawing"] and x["shapes"]],
            "sheet": s["name"], "shapes": len(nodes), "caption": cap, "html": html}


def _title(name: str) -> str:
    t = re.sub(r"\s+", " ", str(name or "")).strip().upper()
    return t if "LAYOUT" in t else (t + " LINE LAYOUT")


def _clean_name(v, what="Name") -> str:
    v = re.sub(r"\s+", " ", str(v or "")).strip()
    if not v:
        raise HTTPException(422, f"{what} is required")
    if len(v) > NAME_MAX:
        raise HTTPException(422, f"{what}: at most {NAME_MAX} characters")
    return v


# ── read ─────────────────────────────────────────────────────────────────────
def _layout_row(r) -> dict:
    # 2026-12-26: every layout's page is served here (built-ins too: their static file + line-layout.js + the edits)
    return {"id": r["id"], "name": r["name"], "builtin": bool(r["static_file"]),
            "file": r["static_file"] or None,
            "src": f"/api/standard-data/line-layouts/page/{r['page_key']}",
            "edited": bool(r.get("edited")), "edited_by": r.get("edited_by"),
            "edited_at": r["edited_at"].isoformat() if r.get("edited_at") else None,
            "src_name": r["src_name"], "src_sheet": r["src_sheet"], "shapes": r["shapes"], "version": r["version"],
            "uploaded_by": r["uploaded_by"], "uploaded_at": r["uploaded_at"].isoformat() if r["uploaded_at"] else None,
            "updated_by": r["updated_by"], "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None}


def _state(cur) -> dict:
    cur.execute("""SELECT id, name, page_key, static_file, src_name, src_sheet, shapes, version,
                          uploaded_by, uploaded_at, updated_by, updated_at,
                          (edits IS NOT NULL) AS edited, edited_by, edited_at
                     FROM mes_line_layout WHERE deleted_at IS NULL ORDER BY id""")
    layouts = [_layout_row(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM mes_line_layout_group WHERE deleted_at IS NULL ORDER BY id")
    groups = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT line_id, group_id FROM mes_line_layout_line")
    by_group = {}
    for r in cur.fetchall():
        by_group.setdefault(r["group_id"], []).append(r["line_id"])
    live = {l["id"] for l in layouts}
    cur.execute("""SELECT l.id, l.line_name, l.zone_id, COALESCE(z.zone_name, 'OTHER') AS zone_name,
                          COALESCE(l.is_active, TRUE) AS active
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id ORDER BY 4, 2""")
    zones = {}
    for r in cur.fetchall():
        z = zones.setdefault(r["zone_name"], {"zone_id": r["zone_id"], "zone_name": r["zone_name"], "lines": []})
        z["lines"].append({"line_id": r["id"], "line_name": r["line_name"], "active": bool(r["active"])})
    return {"layouts": layouts,
            "groups": [{"id": g["id"], "name": g["name"], "layout_ids": [i for i in (g["layout_ids"] or []) if i in live],
                        "line_ids": sorted(by_group.get(g["id"], [])), "updated_by": g["updated_by"],
                        "updated_at": g["updated_at"].isoformat() if g["updated_at"] else None} for g in groups],
            "zones": list(zones.values())}


@router.get("")
def list_layouts(user=Depends(get_current_user)):
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = _state(cur)
        conn.rollback()
    return out


# 2026-12-26: the page script (header, one-line legend, edits, editor) — a static file, so it changes without a restart
_FE = os.path.join(_ROOT, "Deep (2)", "Deep", "mes-frontend")
_DOC_DIRS = [os.path.join(_FE, "dist", "control-board-docs"), os.path.join(_FE, "public", "control-board-docs")]
_JS = "line-layout.js"
_js_v = {"m": None, "v": "0"}


def _doc_file(name: str) -> Optional[str]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,118}", name or ""):
        return None
    for d in _DOC_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def _static_page(name: str) -> Optional[str]:
    p = _doc_file(name) if name.endswith(".html") else None
    if not p:
        return None
    with open(p, encoding="utf-8") as f:
        page = f.read()
    # its relative scripts (cb-pdf.js) resolve in /control-board-docs/, as an uploaded page's
    return page if "<base " in page else page.replace("<head>", '<head>\n<base href="%s">' % DOC_BASE, 1)


def _js_version() -> str:
    import hashlib
    p = _doc_file(_JS)
    if not p:
        return "0"
    m = os.path.getmtime(p)
    if _js_v["m"] != m:
        with open(p, "rb") as f:
            _js_v.update(m=m, v=hashlib.md5(f.read()).hexdigest()[:8])
    return _js_v["v"]


def _with_script(page: str, edits) -> str:
    import json
    data = json.dumps({"edits": edits or None}, separators=(",", ":")).replace("<", "\\u003c")
    tag = '<script>window.__LL=%s;</script><script src="%s?v=%s"></script>' % (data, _JS, _js_version())
    i = page.rfind("</body>")
    return page[:i] + tag + "\n" + page[i:] if i >= 0 else page + tag


@router.get("/page/{key}")
def layout_page(key: str):
    """The drawn page (no login: opened in the sheet frame, like /control-board-docs/)."""
    if not re.fullmatch(r"[0-9a-f]{32}", key or ""):
        raise HTTPException(404, "Not found")
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT static_file, html, edits FROM mes_line_layout
                        WHERE page_key = %s AND deleted_at IS NULL""", (key,))
        r = cur.fetchone()
        conn.rollback()
    if not r:
        raise HTTPException(404, "Not found")
    if r["static_file"]:
        page = _static_page(r["static_file"])
        if page is None:                                 # file not found here: as before
            return RedirectResponse(DOC_BASE + r["static_file"], status_code=307)
    else:
        page = r["html"] or ""
    return Response(content=_with_script(page, r["edits"]), media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=3600",
                             # never runs as the MES site itself, even when opened on its own
                             "Content-Security-Policy": "sandbox allow-scripts allow-modals allow-popups"})


# ── upload ───────────────────────────────────────────────────────────────────
class FileIn(BaseModel):
    file_name: str = Field("", max_length=200)
    file_b64: str
    sheet: Optional[str] = Field(None, max_length=120)
    name: Optional[str] = Field(None, max_length=200)


@router.post("/preview")
def preview(body: FileIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Draw the file without saving: the sheets with a drawing, and the page of the picked (or first) one."""
    _raw, z = _open(body.file_b64)
    return _draw(z, body.sheet, _title(body.name or "Line layout"))


def _who(user) -> str:
    return (user or {}).get("username") or "?"


@router.post("")
def add_layout(body: FileIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    _ensure()
    name = _clean_name(body.name, "Layout name")
    raw, z = _open(body.file_b64)
    d = _draw(z, body.sheet, _title(name))
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT 1 FROM mes_line_layout WHERE deleted_at IS NULL AND LOWER(name) = LOWER(%s)", (name,))
        if cur.fetchone():
            raise HTTPException(409, f"A layout named {name} already exists: upload a new version of it instead")
        cur.execute("""INSERT INTO mes_line_layout (name, page_key, html, src_name, src_sheet, src_xlsx, shapes,
                                                    uploaded_by, updated_by)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (name, secrets.token_hex(16), d["html"], (body.file_name or "")[:200] or None, d["sheet"],
                     raw, d["shapes"], _who(user), _who(user)))
        lid = cur.fetchone()["id"]
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, "id": lid, **out}


@router.post("/{layout_id:int}/version")
def new_version(layout_id: int, body: FileIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """A new drawing for a layout: its groups keep it; the old drawing is kept in the backup."""
    from routers import delete_guard as dg
    _ensure()
    raw, z = _open(body.file_b64)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_line_layout WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (layout_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Layout not found")
        d = _draw(z, body.sheet, _title(old["name"]))
        keep = {k: v for k, v in dict(old).items() if k != "src_xlsx"}
        dg.trash(cur, "line-layout-version", {"layout_id": layout_id, "version": old["version"]}, keep, _who(user))
        cur.execute("""UPDATE mes_line_layout SET page_key = %s, static_file = NULL, html = %s, src_name = %s,
                              src_sheet = %s, src_xlsx = %s, shapes = %s, version = version + 1,
                              uploaded_by = %s, uploaded_at = now(), updated_by = %s, updated_at = now(),
                              edits = NULL, edited_by = NULL, edited_at = NULL
                        WHERE id = %s""",
                    (secrets.token_hex(16), d["html"], (body.file_name or "")[:200] or None, d["sheet"], raw,
                     d["shapes"], _who(user), _who(user), layout_id))
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, **out}


class RenameIn(BaseModel):
    name: str = Field(..., max_length=200)


@router.put("/{layout_id:int}")
def rename_layout(layout_id: int, body: RenameIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    _ensure()
    name = _clean_name(body.name, "Layout name")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT 1 FROM mes_line_layout WHERE deleted_at IS NULL AND LOWER(name) = LOWER(%s)
                         AND id <> %s""", (name, layout_id))
        if cur.fetchone():
            raise HTTPException(409, f"A layout named {name} already exists")
        cur.execute("""UPDATE mes_line_layout SET name = %s, updated_by = %s, updated_at = now()
                        WHERE id = %s AND deleted_at IS NULL""", (name, _who(user), layout_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Layout not found")
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, **out}


class EditsIn(BaseModel):
    edits: Optional[dict] = None


def _num(v) -> float:
    import math
    x = float(v)
    if not math.isfinite(x) or abs(x) > 100000:
        raise ValueError
    return round(x, 2)


def _clean_edits(e) -> Optional[dict]:
    """{m: {shape no: [dx, dy]}, t: {text no: [lines]}} as the page script sends it; nothing else is kept."""
    if not e:
        return None
    m_in, t_in = e.get("m") or {}, e.get("t") or {}
    if not isinstance(m_in, dict) or not isinstance(t_in, dict) or len(m_in) > 5000 or len(t_in) > 5000:
        raise HTTPException(422, "Edits not understood")
    m, t = {}, {}
    try:
        for k, v in m_in.items():
            if not re.fullmatch(r"\d{1,5}", str(k)) or not isinstance(v, (list, tuple)) or len(v) != 2:
                raise ValueError
            dx, dy = _num(v[0]), _num(v[1])
            if abs(dx) >= 0.05 or abs(dy) >= 0.05:
                m[str(int(k))] = [dx, dy]
        for k, v in t_in.items():
            if not re.fullmatch(r"\d{1,5}", str(k)) or not isinstance(v, (list, tuple)) or len(v) > 40:
                raise ValueError
            if any(not isinstance(x, str) or len(x) > 500 for x in v):
                raise ValueError
            t[str(int(k))] = [x.replace("\u200b", "") for x in v]
    except (ValueError, TypeError):
        raise HTTPException(422, "Edits not understood")
    return {"m": m, "t": t} if (m or t) else None


@router.put("/{layout_id:int}/edits")
def save_edits(layout_id: int, body: EditsIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Moved boxes + changed texts of a layout (null = back to the Excel drawing).  The page gets a new key, so every
    screen loads it at once; the edits before are kept in the backup."""
    import json
    from routers import delete_guard as dg
    _ensure()
    ed = _clean_edits(body.edits)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, name, version, edits, edited_by, edited_at FROM mes_line_layout "
                    "WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (layout_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Layout not found")
        if old["edits"]:
            dg.trash(cur, "line-layout-edits", {"layout_id": layout_id, "version": old["version"]}, dict(old), _who(user))
        cur.execute("""UPDATE mes_line_layout SET edits = %s::jsonb, edited_by = %s, edited_at = %s, page_key = %s,
                              updated_by = %s, updated_at = now()
                        WHERE id = %s""",
                    (json.dumps(ed) if ed else None, _who(user) if ed else None, datetime.now(IST) if ed else None,
                     secrets.token_hex(16), _who(user), layout_id))
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, **out}


@router.delete("/{layout_id:int}")
def delete_layout(layout_id: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Marked deleted (kept); taken out of every group (their lines show the group's other layouts, or the note)."""
    from routers import delete_guard as dg
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT id, name, static_file, src_name, src_sheet, version, edits FROM mes_line_layout
                        WHERE id = %s AND deleted_at IS NULL FOR UPDATE""", (layout_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Layout not found")
        cur.execute("SELECT id, name, layout_ids FROM mes_line_layout_group WHERE deleted_at IS NULL AND %s = ANY(layout_ids)",
                    (layout_id,))
        gs = [dict(r) for r in cur.fetchall()]
        bid = dg.trash(cur, "line-layout", {"layout_id": layout_id}, {**dict(old), "groups": gs}, _who(user))
        cur.execute("UPDATE mes_line_layout SET deleted_at = now(), deleted_by = %s WHERE id = %s", (_who(user), layout_id))
        cur.execute("""UPDATE mes_line_layout_group SET layout_ids = array_remove(layout_ids, %s), updated_by = %s,
                              updated_at = now() WHERE %s = ANY(layout_ids)""", (layout_id, _who(user), layout_id))
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, "backup_id": bid, **out}


# ── groups ───────────────────────────────────────────────────────────────────
class GroupIn(BaseModel):
    name: str = Field(..., max_length=200)
    layout_ids: List[int] = Field(default_factory=list, max_length=20)
    line_ids: List[int] = Field(default_factory=list, max_length=400)


def _save_group(cur, gid: Optional[int], body: GroupIn, who: str) -> int:
    name = _clean_name(body.name, "Group name").upper()
    lids = list(dict.fromkeys(int(i) for i in body.layout_ids))
    lines = sorted(set(int(i) for i in body.line_ids))
    if not lines:
        raise HTTPException(422, "Pick at least one line")
    if not lids:
        raise HTTPException(422, "Pick at least one layout")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('mes_line_layout_group'))")   # one group save at a time
    cur.execute("SELECT id FROM mes_line_layout WHERE deleted_at IS NULL AND id = ANY(%s)", (lids,))
    if len(cur.fetchall()) != len(lids):
        raise HTTPException(422, "A picked layout no longer exists: reload the page")
    cur.execute("SELECT id FROM mes_lines WHERE id = ANY(%s)", (lines,))
    if len(cur.fetchall()) != len(lines):
        raise HTTPException(422, "A picked line no longer exists: reload the page")
    cur.execute("""SELECT 1 FROM mes_line_layout_group WHERE deleted_at IS NULL AND UPPER(name) = %s
                     AND id IS DISTINCT FROM %s""", (name, gid))
    if cur.fetchone():
        raise HTTPException(409, f"A layout group named {name} already exists")
    if gid is None:
        cur.execute("""INSERT INTO mes_line_layout_group (name, layout_ids, updated_by) VALUES (%s, %s, %s)
                       RETURNING id""", (name, lids, who))
        gid = cur.fetchone()["id"]
    else:
        cur.execute("""UPDATE mes_line_layout_group SET name = %s, layout_ids = %s, updated_by = %s, updated_at = now()
                        WHERE id = %s AND deleted_at IS NULL""", (name, lids, who, gid))
        if cur.rowcount == 0:
            raise HTTPException(404, "Group not found")
    # the group's lines: lines left out leave it; a picked line of another group moves here
    cur.execute("DELETE FROM mes_line_layout_line WHERE group_id = %s AND NOT (line_id = ANY(%s))", (gid, lines))
    for lid in lines:
        cur.execute("""INSERT INTO mes_line_layout_line (line_id, group_id, set_by) VALUES (%s, %s, %s)
                       ON CONFLICT (line_id) DO UPDATE SET group_id = EXCLUDED.group_id, set_by = EXCLUDED.set_by,
                                                         set_at = now()
                       WHERE mes_line_layout_line.group_id <> EXCLUDED.group_id""", (lid, gid, who))
    return gid


@router.post("/groups")
def add_group(body: GroupIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        gid = _save_group(cur, None, body, _who(user))
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, "id": gid, **out}


@router.put("/groups/{group_id:int}")
def edit_group(group_id: int, body: GroupIn, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    from routers import delete_guard as dg
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_line_layout_group WHERE id = %s AND deleted_at IS NULL", (group_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Group not found")
        cur.execute("SELECT line_id FROM mes_line_layout_line WHERE group_id = %s ORDER BY line_id", (group_id,))
        before = {**dict(old), "line_ids": [r["line_id"] for r in cur.fetchall()]}
        dg.trash(cur, "line-layout-group-edit", {"group_id": group_id}, before, _who(user))
        _save_group(cur, group_id, body, _who(user))
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, **out}


@router.delete("/groups/{group_id:int}")
def delete_group(group_id: int, user=Depends(require_admin), _lock=Depends(_STD_LOCK)):
    """Marked deleted (kept); its lines then show "Layout not uploaded yet" until put in another group."""
    from routers import delete_guard as dg
    _ensure()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_line_layout_group WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (group_id,))
        old = cur.fetchone()
        if not old:
            raise HTTPException(404, "Group not found")
        cur.execute("SELECT line_id FROM mes_line_layout_line WHERE group_id = %s ORDER BY line_id", (group_id,))
        line_ids = [r["line_id"] for r in cur.fetchall()]
        bid = dg.trash(cur, "line-layout-group", {"group_id": group_id}, {**dict(old), "line_ids": line_ids}, _who(user))
        cur.execute("UPDATE mes_line_layout_group SET deleted_at = now(), deleted_by = %s WHERE id = %s",
                    (_who(user), group_id))
        cur.execute("DELETE FROM mes_line_layout_line WHERE group_id = %s", (group_id,))
        conn.commit()
        out = _state(cur)
        conn.rollback()
    return {"ok": True, "backup_id": bid, **out}

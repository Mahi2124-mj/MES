"""
routers/model_master.py — Model Master (16-Nov-2026)
====================================================
Operator: "zone, line select hogi to us line ki main machine automatic aa
jayegi, usme jo bit (model address) define hai vo apne aap — yahan se change
nahi kar sakte — bas uske aage value aur model ka naam likh kar save; alag
table me, Model Master ke naam se."

Per line: the value the line's MAIN machine (mes_lines.dashboard_plc_id) puts
in its model register → the model name.  Stored in mes_model_master, separate
from the PY Model Master (mes_py_model_master).  Since 16-Nov-2026 it is the
SOURCE of the line model list: every save rewrites mes_model_mappings for the
line (see sync_mappings), which the collectors re-read every 60 s.

GET /api/model-master/line/{line_id}   the line, its main machine + model address, the saved rows
PUT /api/model-master/line/{line_id}   replace the line's rows: [{model_value, model_name, model_no}]  (admin)

1-Dec-2026 (operator): "Model name ke right side me Product No. (Part Code) ke name se column, isme jo
bhi value hogi wo hourly sheet me PRODUCT NO wale column me jayegi" — product_no per model (text,
capitals, 40 characters at most).  /api/peff/data gives each product row its model's product_no and
the Hourly Sheet prints it under PRODUCT NO.  A save that does not send product_no (an old screen
still open) keeps the stored value.  Column added by the deploy (ALTER, short lock timeout).
"""
import os
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/model-master", tags=["model-master"])


# ── 16-Nov-2026 — Model Master is THE source of a line's models ─────────────
# Operator: "ab model MES Model Master se padega".  The collectors (and every
# dashboard / report) read a line's models from mes_model_mappings by model
# NUMBER, and the collectors re-read it every 60 s.  So a line that has rows
# in Model Master gets its mes_model_mappings rows rewritten from them
# (number + name; ideal_ct is kept) — live within a minute, no collector
# restart.  The other writers of mes_model_mappings (Admin → Lines "Save
# models", Excel import, PUT /api/config/models, PY-model rename) leave such a
# line alone.  A line with NO Model Master rows keeps working exactly as before.
def _scalar(cur, sql, args=()):
    cur.execute(sql, args)
    r = cur.fetchone()
    if r is None:
        return None
    return list(r.values())[0] if isinstance(r, dict) else r[0]


# Per-model ideal CT is applied by the collector (collector_engine._model_ct_on)
# only on the MODEL_CT_LINES lines and the Sub-Assembly / Loop Pipe zones; the
# hourly report treats ANY line with a model CT as model-aware, so a CT is only
# accepted where the collector really uses it.  Same env + defaults as there.
_MODEL_CT_LINES = {int(x) for x in os.getenv("MODEL_CT_LINES", "6").split(",") if x.strip()}
_CT_ZONES = {int(os.getenv("SA_ZONE_ID", "7") or 7), int(os.getenv("LP_ZONE_ID", "6") or 6)}


def ct_supported(line_id, zone_id) -> bool:
    try:
        return int(line_id) in _MODEL_CT_LINES or int(zone_id or 0) in _CT_ZONES
    except (TypeError, ValueError):
        return False


def is_managed(cur, line_id) -> bool:
    """True when this line's models come from Model Master."""
    try:
        if not _scalar(cur, "SELECT to_regclass('mes_model_master') IS NOT NULL"):
            return False
        return bool(_scalar(cur, "SELECT EXISTS (SELECT 1 FROM mes_model_master "
                                 "WHERE line_id = %s AND is_active)", (line_id,)))
    except Exception:
        return False


def managed_line_ids(cur) -> list:
    try:
        if not _scalar(cur, "SELECT to_regclass('mes_model_master') IS NOT NULL"):
            return []
        cur.execute("SELECT DISTINCT line_id FROM mes_model_master WHERE is_active")
        return [list(r.values())[0] if isinstance(r, dict) else r[0] for r in cur.fetchall()]
    except Exception:
        return []


def sync_mappings(cur, line_id) -> dict:
    """Rewrite the line's mes_model_mappings from Model Master (same
    transaction as the caller).  No-op when the line has no Model Master rows,
    so an emptied Model Master never leaves a running line with no models.
    Copies number, name and ideal_ct."""
    if not is_managed(cur, line_id):
        return {"synced": False}
    cur.execute("""DELETE FROM mes_model_mappings mp
                    WHERE mp.line_id = %s
                      AND NOT EXISTS (SELECT 1 FROM mes_model_master m
                                       WHERE m.line_id = mp.line_id AND m.is_active
                                         AND m.model_value = mp.model_number)""", (line_id,))
    removed = cur.rowcount
    # 16-Nov-2026 (later) — the per-model ideal CT lives in Model Master too
    cur.execute("""INSERT INTO mes_model_mappings (line_id, model_number, model_name, ideal_ct)
                   SELECT line_id, model_value, model_name, ideal_ct FROM mes_model_master
                    WHERE line_id = %s AND is_active
                   ON CONFLICT (line_id, model_number) DO UPDATE
                      SET model_name = EXCLUDED.model_name, ideal_ct = EXCLUDED.ideal_ct
                    WHERE (mes_model_mappings.model_name, mes_model_mappings.ideal_ct)
                          IS DISTINCT FROM (EXCLUDED.model_name, EXCLUDED.ideal_ct)""",
                (line_id,))
    return {"synced": True, "removed": removed, "upserted": cur.rowcount}


_KEEP = object()   # "ideal_ct not sent" marker


class ModelRow(BaseModel):
    model_value: int
    model_name: str
    model_no: Optional[str] = None     # 16-Nov-2026: the model's number, typed by the operator
    ideal_ct: Optional[float] = None   # 16-Nov-2026: per-model ideal CT (s); CT lines only
    product_no: Optional[str] = None   # 1-Dec-2026: Product No. (part code) -> Hourly Sheet PRODUCT NO.


PRODUCT_NO_MAX = 40


def clean_product_no(v) -> Optional[str]:
    v = re.sub(r"\s+", " ", str(v or "")).strip().upper()
    return v or None


def _line_info(cur, line_id: int) -> dict:
    cur.execute("SELECT to_regclass('mes_model_master') AS t")
    if not (cur.fetchone() or {}).get("t"):
        raise HTTPException(503, "Model Master table is missing")
    cur.execute("""SELECT l.id AS line_id, l.line_name, l.zone_id, z.zone_name,
                          p.id AS plc_id, p.machine_no, p.machine_name, p.model_address
                     FROM mes_lines l
                     LEFT JOIN mes_zones z ON z.id = l.zone_id
                     LEFT JOIN mes_plc_configs p ON p.id = l.dashboard_plc_id
                    WHERE l.id = %s""", (line_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Line not found")
    d = dict(row)
    d["ct_supported"] = ct_supported(d["line_id"], d.get("zone_id"))
    return d


def _rows(cur, line_id: int) -> list:
    cur.execute("""SELECT id, model_value, model_name, model_no, product_no, ideal_ct, machine_no, model_address,
                          updated_by, updated_at
                     FROM mes_model_master
                    WHERE line_id = %s AND is_active
                    ORDER BY model_value""", (line_id,))
    out = [dict(r) for r in cur.fetchall()]
    for r in out:
        if r.get("ideal_ct") is not None:
            r["ideal_ct"] = float(r["ideal_ct"])
    return out


@router.get("/line/{line_id}")
def get_line_models(line_id: int, user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        info = _line_info(cur, line_id)
        return {**info, "rows": _rows(cur, line_id)}


@router.put("/line/{line_id}")
def save_line_models(line_id: int, rows: List[ModelRow], admin=Depends(require_admin)):
    clean, seen = [], set()
    for r in rows:
        # model names in UPPER CASE with "_" between words (operator, 16-Nov: "jo bhi model, _ zaroor use karna")
        name = re.sub(r"[^A-Z0-9]+", "_", (r.model_name or "").upper()).strip("_")
        if r.model_value is None or r.model_value < 0:
            raise HTTPException(422, f"Value {r.model_value}: must be 0 or more")
        if not name:
            raise HTTPException(422, f"Value {r.model_value}: model name is empty")
        if r.model_value in seen:
            raise HTTPException(422, f"Value {r.model_value} is entered twice")
        seen.add(r.model_value)
        # a client that does not send ideal_ct (an old screen still open) keeps
        # the stored CT — only an explicit value / null changes it
        ct = r.ideal_ct if "ideal_ct" in r.model_fields_set else _KEEP
        if ct is not _KEEP and ct is not None and not (0 < float(ct) <= 600):
            raise HTTPException(422, f"Value {r.model_value}: ideal CT must be between 0 and 600 s")
        pno = clean_product_no(r.product_no) if "product_no" in r.model_fields_set else _KEEP
        if pno is not _KEEP and pno and len(pno) > PRODUCT_NO_MAX:
            raise HTTPException(422, f"Value {r.model_value}: product no. is {PRODUCT_NO_MAX} characters at most")
        clean.append((r.model_value, name, (r.model_no or "").strip() or None,
                      ct if ct is _KEEP else (round(float(ct), 2) if ct is not None else None), pno))
    who = (admin or {}).get("username") or "admin"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        info = _line_info(cur, line_id)
        if not info.get("plc_id"):
            raise HTTPException(422, "This line has no main machine (Admin → Lines → Dashboard PLC)")
        if any(c is _KEEP or p is _KEEP for _v, _n, _m, c, p in clean):
            cur.execute("SELECT model_value, ideal_ct, product_no FROM mes_model_master WHERE line_id = %s", (line_id,))
            _old = {r["model_value"]: r for r in cur.fetchall()}
            clean = [(v, n, m, (_old.get(v) or {}).get("ideal_ct") if c is _KEEP else c,
                      (_old.get(v) or {}).get("product_no") if p is _KEEP else p) for v, n, m, c, p in clean]
        if not info["ct_supported"] and any(c is not None for _v, _n, _m, c, _p in clean):
            raise HTTPException(422, "Per-model CT is used only on Loop Pipe, Sub-Assembly and YWD_SS lines; "
                                     "leave CT empty for this line")
        # rows removed from the list are deleted; the rest upserted with the
        # line / main machine / model address as they are now
        cur.execute("DELETE FROM mes_model_master WHERE line_id = %s AND NOT (model_value = ANY(%s))",
                    (line_id, [v for v, _n, _m, _c, _p in clean] or [-1]))
        for value, name, model_no, ct, pno in clean:
            cur.execute("""
                INSERT INTO mes_model_master
                       (zone_id, zone_name, line_id, line_name, plc_id, machine_no, machine_name,
                        model_address, model_value, model_name, model_no, ideal_ct, product_no, created_by, updated_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (line_id, model_value) DO UPDATE SET
                       model_name    = EXCLUDED.model_name,
                       model_no      = EXCLUDED.model_no,
                       product_no    = EXCLUDED.product_no,
                       ideal_ct      = EXCLUDED.ideal_ct,
                       zone_id       = EXCLUDED.zone_id,
                       zone_name     = EXCLUDED.zone_name,
                       line_name     = EXCLUDED.line_name,
                       plc_id        = EXCLUDED.plc_id,
                       machine_no    = EXCLUDED.machine_no,
                       machine_name  = EXCLUDED.machine_name,
                       model_address = EXCLUDED.model_address,
                       is_active     = TRUE,
                       updated_by    = EXCLUDED.updated_by,
                       updated_at    = now()
                 WHERE (mes_model_master.model_name, mes_model_master.model_no, mes_model_master.ideal_ct,
                        mes_model_master.product_no,
                        mes_model_master.plc_id, mes_model_master.model_address, mes_model_master.is_active)
                       IS DISTINCT FROM
                       (EXCLUDED.model_name, EXCLUDED.model_no, EXCLUDED.ideal_ct, EXCLUDED.product_no,
                        EXCLUDED.plc_id, EXCLUDED.model_address, TRUE)
            """, (info["zone_id"], info["zone_name"], line_id, info["line_name"], info["plc_id"],
                  info["machine_no"], info["machine_name"], info["model_address"], value, name, model_no, ct, pno, who, who))
        sync_mappings(cur, line_id)     # 16-Nov-2026 — collectors pick it up within 60 s
        conn.commit()
        return {**info, "rows": _rows(cur, line_id)}

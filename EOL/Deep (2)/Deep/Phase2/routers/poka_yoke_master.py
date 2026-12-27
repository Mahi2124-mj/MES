"""
routers/poka_yoke_master.py — Poka Yoke Master (16-Nov-2026)
============================================================
Operator: "Model Master ke paas tab bana Poka Yoke Master ke naam se: us line
ke jo model hain aur unki jo value hai uske hisab se poka yoke define karenge —
D-bit output ka number, phir us D-bit ki value, uska naam; zone, line,
machine_no to aa hi jayenge.  Model define ke baad jo model value dalenge uske
liye poka yoke honge; table Poka Yoke Master ke naam se."

Per line → machine → model (a value from mes_model_master): the poka-yokes,
each = D-bit output number + that D-bit's value + PY name.  Stored in
mes_poka_yoke_master with zone / line / machine copied in.  Separate from the
existing PY tables (mes_py_master, mes_py_config…); nothing reads it yet.

GET /api/poka-yoke-master/line/{line_id}                       line, its machines, its models (Model Master), all PY rows
PUT /api/poka-yoke-master/line/{line_id}/model/{model_value}?machine_no=…   replace that machine + model's PYs (admin)
"""
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user, require_admin
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/poka-yoke-master", tags=["poka-yoke-master"])

_DBIT_RE = re.compile(r"^[A-Z]{1,2}[0-9A-F]+(\.[0-9A-F]{1,2})?$")


class PyRow(BaseModel):
    sensor_input: Optional[str] = None  # 16-Nov-2026: sensor input letter, e.g. X
    sensor_no: Optional[str] = None     # sensor 1 number, e.g. 18  (X18)
    sensor_no_2: Optional[str] = None   # sensor 2 number, e.g. 19  (X19) — at most 2 sensors per PY
    py_name: str
    d_bit: str
    d_bit_value: int


def _need_tables(cur):
    cur.execute("SELECT to_regclass('mes_poka_yoke_master') AS a, to_regclass('mes_model_master') AS b")
    r = cur.fetchone() or {}
    if not r.get("a") or not r.get("b"):
        raise HTTPException(503, "Poka Yoke Master / Model Master table is missing")


def _line(cur, line_id: int) -> dict:
    cur.execute("""SELECT l.id AS line_id, l.line_name, l.zone_id, z.zone_name, l.dashboard_plc_id
                     FROM mes_lines l LEFT JOIN mes_zones z ON z.id = l.zone_id
                    WHERE l.id = %s""", (line_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Line not found")
    return dict(row)


@router.get("/line/{line_id}")
def get_line(line_id: int, user=Depends(get_current_user)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _need_tables(cur)
        info = _line(cur, line_id)
        cur.execute("""SELECT id AS plc_id, machine_no, machine_name, (id = %s) AS is_main
                         FROM mes_plc_configs
                        WHERE line_id = %s AND machine_no IS NOT NULL
                        ORDER BY (id = %s) DESC, machine_no""",
                    (info["dashboard_plc_id"], line_id, info["dashboard_plc_id"]))
        machines = [dict(r) for r in cur.fetchall()]
        cur.execute("""SELECT model_value, model_name, model_no FROM mes_model_master
                        WHERE line_id = %s AND is_active ORDER BY model_value""", (line_id,))
        models = [dict(r) for r in cur.fetchall()]
        cur.execute("""SELECT id, machine_no, model_value, model_name, model_no, sensor_input, sensor_no, sensor_no_2, py_name, d_bit, d_bit_value,
                              updated_by, updated_at
                         FROM mes_poka_yoke_master
                        WHERE line_id = %s AND is_active
                        ORDER BY machine_no, model_value, id""", (line_id,))
        rows = [dict(r) for r in cur.fetchall()]
        return {**info, "machines": machines, "models": models, "rows": rows}


@router.put("/line/{line_id}/model/{model_value}")
def save_model_pys(line_id: int, model_value: int, rows: List[PyRow],
                   machine_no: str = Query(...), admin=Depends(require_admin)):
    clean, seen = [], set()
    for r in rows:
        name = re.sub(r"\s+", " ", (r.py_name or "").strip()).upper()   # PY names in UPPER CASE (operator, 16-Nov)
        dbit = re.sub(r"\s+", "", (r.d_bit or "")).upper()
        if not name:
            raise HTTPException(422, f"{dbit or 'A row'}: PY name is empty")
        if not _DBIT_RE.match(dbit):
            raise HTTPException(422, f"'{r.d_bit}' is not a D-bit output number (e.g. D424)")
        if r.d_bit_value is None or r.d_bit_value < 0:
            raise HTTPException(422, f"{dbit}: value must be 0 or more")
        if dbit in seen:
            raise HTTPException(422, f"{dbit} is entered twice for this model")
        seen.add(dbit)
        clean.append((name, dbit, int(r.d_bit_value), (r.sensor_no or "").strip().upper() or None,
                      re.sub(r"\s+", "", (r.sensor_input or "")).upper() or None,
                      (r.sensor_no_2 or "").strip().upper() or None))
    who = (admin or {}).get("username") or "admin"
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _need_tables(cur)
        info = _line(cur, line_id)
        cur.execute("""SELECT id, machine_no, machine_name FROM mes_plc_configs
                        WHERE line_id = %s AND machine_no = %s
                        ORDER BY (station_tag IS NOT NULL), id LIMIT 1""", (line_id, machine_no))
        mach = cur.fetchone()
        if not mach:
            raise HTTPException(422, f"{machine_no} is not a machine of {info['line_name']}")
        cur.execute("""SELECT model_name, model_no FROM mes_model_master
                        WHERE line_id = %s AND model_value = %s AND is_active""", (line_id, model_value))
        model = cur.fetchone()
        if not model:
            raise HTTPException(422, f"Model value {model_value} is not in Model Master for "
                                     f"{info['line_name']} — define the model first")
        cur.execute("""DELETE FROM mes_poka_yoke_master
                        WHERE line_id = %s AND machine_no = %s AND model_value = %s
                          AND NOT (d_bit = ANY(%s))""",
                    (line_id, machine_no, model_value, [d for _n, d, _v, _s, _i, _s2 in clean] or [""]))
        for name, dbit, val, sensor, sensor_in, sensor2 in clean:
            cur.execute("""
                INSERT INTO mes_poka_yoke_master
                       (zone_id, zone_name, line_id, line_name, plc_id, machine_no, machine_name,
                        model_value, model_name, model_no, sensor_input, sensor_no, sensor_no_2, py_name, d_bit,
                        d_bit_value, created_by, updated_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (line_id, machine_no, model_value, d_bit) DO UPDATE SET
                       sensor_input = EXCLUDED.sensor_input, sensor_no = EXCLUDED.sensor_no,
                       sensor_no_2 = EXCLUDED.sensor_no_2,
                       py_name = EXCLUDED.py_name, d_bit_value = EXCLUDED.d_bit_value,
                       model_name = EXCLUDED.model_name, model_no = EXCLUDED.model_no,
                       zone_id = EXCLUDED.zone_id, zone_name = EXCLUDED.zone_name,
                       line_name = EXCLUDED.line_name, plc_id = EXCLUDED.plc_id,
                       machine_name = EXCLUDED.machine_name, is_active = TRUE,
                       updated_by = EXCLUDED.updated_by, updated_at = now()
                 WHERE (mes_poka_yoke_master.sensor_input, mes_poka_yoke_master.sensor_no,
                        mes_poka_yoke_master.sensor_no_2, mes_poka_yoke_master.py_name, mes_poka_yoke_master.d_bit_value,
                        mes_poka_yoke_master.model_name, mes_poka_yoke_master.model_no,
                        mes_poka_yoke_master.plc_id, mes_poka_yoke_master.is_active)
                       IS DISTINCT FROM
                       (EXCLUDED.sensor_input, EXCLUDED.sensor_no, EXCLUDED.sensor_no_2, EXCLUDED.py_name, EXCLUDED.d_bit_value, EXCLUDED.model_name, EXCLUDED.model_no,
                        EXCLUDED.plc_id, TRUE)
            """, (info["zone_id"], info["zone_name"], line_id, info["line_name"], mach["id"],
                  machine_no, mach["machine_name"], model_value, model["model_name"], model["model_no"],
                  sensor_in, sensor, sensor2, name, dbit, val, who, who))
        conn.commit()
    return get_line(line_id, user=admin)

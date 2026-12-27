"""
routers/plants.py
=================
CRUD for mes_plants.
All write operations require admin JWT.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from database import get_conn, dict_cursor
from auth import get_current_user, require_admin

router = APIRouter(prefix="/api/plants", tags=["plants"])


# ── Schemas ────────────────────────────────────────────────────
class PlantCreate(BaseModel):
    plant_code:  str
    plant_name:  str
    location:    Optional[str] = None
    timezone:    str = "Asia/Kolkata"


class PlantUpdate(BaseModel):
    plant_name:  Optional[str] = None
    location:    Optional[str] = None
    timezone:    Optional[str] = None
    is_active:   Optional[bool] = None


# ── Routes ─────────────────────────────────────────────────────

@router.get("/")
def list_plants(user=Depends(get_current_user)):
    """Return all plants with line counts. Public."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT
                p.*,
                COUNT(l.id)                                    AS total_lines,
                COUNT(l.id) FILTER (WHERE l.is_active = true)  AS active_lines,
                COUNT(l.id) FILTER (WHERE l.collector_status = 'running') AS running_lines
            FROM mes_plants p
            LEFT JOIN mes_lines l ON l.plant_id = p.id
            GROUP BY p.id
            ORDER BY p.plant_name
        """)
        return cur.fetchall()


# ── Line moves (21-Dec-2026) ───────────────────────────────────
# Operator: "a option in Bawal 2 for line shift ki m add kru ya fir koi line zone 1 se 2 me gya h or vo sara
# data new plant me hi dikhe" + choice "Split by move date": a move from date D puts the line in the new
# plant + zone from production date D on; the days before D stay with the old plant + zone (plant_scope.py).
class LineMove(BaseModel):
    line_id:    int
    to_zone_id: int
    from_date:  str                  # production date (DD-MM-YYYY or YYYY-MM-DD), today or earlier
    note:       Optional[str] = None


def _moves_table(cur) -> bool:
    cur.execute("SELECT to_regclass('public.mes_line_moves') IS NOT NULL AS ok")
    return bool(cur.fetchone()["ok"])


@router.get("/line-moves")
def list_line_moves(line_id: Optional[int] = None, user=Depends(get_current_user)):
    """Every recorded move, newest first; is_last = the line's latest move (the only one that can be deleted)."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _moves_table(cur):
            conn.rollback()
            return []
        cur.execute("""
            SELECT m.id, m.line_id, l.line_code, l.line_name, m.from_date, m.note, m.by_name, m.at,
                   m.from_plant_id, fp.plant_name AS from_plant, m.from_zone_id, fz.zone_name AS from_zone,
                   m.to_plant_id, tp.plant_name AS to_plant, m.to_zone_id, tz.zone_name AS to_zone,
                   m.id = (SELECT m2.id FROM mes_line_moves m2 WHERE m2.line_id = m.line_id
                            ORDER BY m2.from_date DESC, m2.id DESC LIMIT 1) AS is_last
              FROM mes_line_moves m
              JOIN mes_lines l ON l.id = m.line_id
              LEFT JOIN mes_plants fp ON fp.id = m.from_plant_id
              LEFT JOIN mes_zones  fz ON fz.id = m.from_zone_id
              LEFT JOIN mes_plants tp ON tp.id = m.to_plant_id
              LEFT JOIN mes_zones  tz ON tz.id = m.to_zone_id
             WHERE (%s::int IS NULL OR m.line_id = %s::int)
             ORDER BY m.from_date DESC, m.id DESC
        """, (line_id, line_id))
        rows = cur.fetchall()
        conn.rollback()
        return rows


@router.post("/line-moves", status_code=201)
def move_line(body: LineMove, admin=Depends(require_admin)):
    """Move a line to another zone (of this or the other plant) from a production date."""
    import plant_scope as PS
    d = PS.parse_day(body.from_date)
    if not d:
        raise HTTPException(400, "Enter the move date as DD-MM-YYYY")
    if d > PS.prod_today():
        raise HTTPException(400, "The move date cannot be later than today")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT id, line_code, plant_id, zone_id FROM mes_lines WHERE id = %s FOR UPDATE",
                    (body.line_id,))
        line = cur.fetchone()
        if not line:
            conn.rollback()
            raise HTTPException(404, "Line not found")
        cur.execute("""SELECT z.id, z.plant_id, z.zone_name FROM mes_zones z
                         JOIN mes_plants p ON p.id = z.plant_id
                        WHERE z.id = %s AND z.is_active AND p.is_active""", (body.to_zone_id,))
        zone = cur.fetchone()
        if not zone:
            conn.rollback()
            raise HTTPException(400, "Pick an active zone")
        if zone["id"] == line["zone_id"] and zone["plant_id"] == line["plant_id"]:
            conn.rollback()
            raise HTTPException(400, f"{line['line_code']} is already in {zone['zone_name']}")
        cur.execute("SELECT MAX(from_date) AS d FROM mes_line_moves WHERE line_id = %s", (body.line_id,))
        last = cur.fetchone()["d"]
        if last and d <= last:
            conn.rollback()
            raise HTTPException(400, f"{line['line_code']} already moved on {last:%d-%m-%Y}: pick a later date "
                                     "or delete that move first")
        who = admin.get("username") or ""
        cur.execute("""INSERT INTO mes_line_moves (line_id, from_plant_id, from_zone_id, to_plant_id, to_zone_id,
                                                  from_date, note, by_name)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (body.line_id, line["plant_id"], line["zone_id"], zone["plant_id"], zone["id"], d,
                     (body.note or "").strip() or None, who))
        mid = cur.fetchone()["id"]
        cur.execute("UPDATE mes_lines SET plant_id = %s, zone_id = %s, updated_at = NOW() WHERE id = %s",
                    (zone["plant_id"], zone["id"], body.line_id))
        cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
                       VALUES ('LINE_MOVED', 'line', %s, %s)""",
                    (body.line_id, f"move {mid}: plant {line['plant_id']} zone {line['zone_id']} -> plant "
                                   f"{zone['plant_id']} zone {zone['id']} from {d:%d-%m-%Y} by {who}"))
        conn.commit()
    PS.invalidate()
    return {"ok": True, "id": mid, "line_id": body.line_id, "to_plant_id": zone["plant_id"],
            "to_zone_id": zone["id"], "from_date": d.isoformat()}


class LineMoveDate(BaseModel):
    from_date: str                  # new production date (DD-MM-YYYY or YYYY-MM-DD), today or earlier


@router.put("/line-moves/{move_id}")
def change_line_move_date(move_id: int, body: LineMoveDate, admin=Depends(require_admin)):
    """22-Dec-2026 operator: "shift date ko change krne ka option bhi de" -- change the date of a line move.
    The line stays where it is today (the date is today or earlier); only the split of the days between the
    old and the new plant / zone changes.  The date must stay between the line's previous and next move."""
    import plant_scope as PS
    d = PS.parse_day(body.from_date)
    if not d:
        raise HTTPException(400, "Enter the move date as DD-MM-YYYY")
    if d > PS.prod_today():
        raise HTTPException(400, "The move date cannot be later than today")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _moves_table(cur):
            conn.rollback()
            raise HTTPException(404, "Move not found")
        cur.execute("""SELECT l.id, l.line_code FROM mes_lines l
                        WHERE l.id = (SELECT line_id FROM mes_line_moves WHERE id = %s) FOR UPDATE""", (move_id,))
        line = cur.fetchone()
        if not line:
            conn.rollback()
            raise HTTPException(404, "Move not found")
        cur.execute("SELECT id, from_date FROM mes_line_moves WHERE line_id = %s ORDER BY from_date, id",
                    (line["id"],))
        mvs = cur.fetchall()
        i = next(k for k, m in enumerate(mvs) if m["id"] == move_id)
        old = mvs[i]["from_date"]
        if d == old:
            conn.rollback()
            return {"ok": True, "unchanged": True, "from_date": d.isoformat()}
        if i > 0 and d <= mvs[i - 1]["from_date"]:
            conn.rollback()
            raise HTTPException(400, f"{line['line_code']} moved before on {mvs[i - 1]['from_date']:%d-%m-%Y}: "
                                     "pick a later date")
        if i + 1 < len(mvs) and d >= mvs[i + 1]["from_date"]:
            conn.rollback()
            raise HTTPException(400, f"{line['line_code']} moves again on {mvs[i + 1]['from_date']:%d-%m-%Y}: "
                                     "pick an earlier date")
        who = admin.get("username") or ""
        cur.execute("UPDATE mes_line_moves SET from_date = %s WHERE id = %s", (d, move_id))
        cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
                       VALUES ('LINE_MOVE_DATE_CHANGED', 'line', %s, %s)""",
                    (line["id"], f"move {move_id}: date {old:%d-%m-%Y} -> {d:%d-%m-%Y} by {who}"))
        conn.commit()
    PS.invalidate()
    return {"ok": True, "from_date": d.isoformat(), "old_date": old.isoformat()}


@router.delete("/line-moves/{move_id}")
def delete_line_move(move_id: int, admin=Depends(require_admin)):
    """Undo a line's LATEST move: the line goes back to its old plant + zone (kept in Deleted items)."""
    import plant_scope as PS
    from routers.delete_guard import trash
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _moves_table(cur):
            conn.rollback()
            raise HTTPException(404, "Move not found")
        cur.execute("SELECT * FROM mes_line_moves WHERE id = %s", (move_id,))
        mv = cur.fetchone()
        if not mv:
            conn.rollback()
            raise HTTPException(404, "Move not found")
        cur.execute("""SELECT id FROM mes_line_moves WHERE line_id = %s
                        ORDER BY from_date DESC, id DESC LIMIT 1""", (mv["line_id"],))
        if cur.fetchone()["id"] != move_id:
            conn.rollback()
            raise HTTPException(400, "Only the line's latest move can be deleted")
        cur.execute("SELECT id FROM mes_lines WHERE id = %s FOR UPDATE", (mv["line_id"],))
        who = admin.get("username") or ""
        trash(cur, "line_move", {"id": move_id}, dict(mv), who)
        cur.execute("DELETE FROM mes_line_moves WHERE id = %s", (move_id,))
        cur.execute("UPDATE mes_lines SET plant_id = %s, zone_id = %s, updated_at = NOW() WHERE id = %s",
                    (mv["from_plant_id"], mv["from_zone_id"], mv["line_id"]))
        cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
                       VALUES ('LINE_MOVE_DELETED', 'line', %s, %s)""",
                    (mv["line_id"], f"move {move_id} deleted by {who}: back to plant {mv['from_plant_id']} "
                                    f"zone {mv['from_zone_id']}"))
        conn.commit()
    PS.invalidate()
    return {"ok": True}


@router.get("/{plant_id}")
def get_plant(plant_id: int, user=Depends(get_current_user)):
    """Return one plant with its lines. Public."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM mes_plants WHERE id = %s", (plant_id,))
        plant = cur.fetchone()
        if not plant:
            raise HTTPException(404, "Plant not found")

        cur.execute("""
            SELECT id, line_code, line_name, is_active, collector_status
            FROM mes_lines WHERE plant_id = %s ORDER BY line_code
        """, (plant_id,))
        plant = dict(plant)
        plant["lines"] = cur.fetchall()
        return plant


@router.post("/", status_code=201)
def create_plant(body: PlantCreate, admin=Depends(require_admin)):
    """Create a new plant. Admin only."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""
            INSERT INTO mes_plants (plant_code, plant_name, location, timezone)
            VALUES (%s, %s, %s, %s) RETURNING *
        """, (body.plant_code, body.plant_name, body.location, body.timezone))
        plant = cur.fetchone()

        conn.cursor().execute("""
            INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
            VALUES ('PLANT_CREATED', 'plant', %s, %s)
        """, (plant["id"], f"code={body.plant_code}"))

    return plant


@router.put("/{plant_id}")
def update_plant(plant_id: int, body: PlantUpdate, admin=Depends(require_admin)):
    """Update plant details. Admin only."""
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "Nothing to update")

    sets   = ", ".join(f"{k} = %s" for k in updates)
    values = list(updates.values()) + [plant_id]

    with get_conn() as conn:
        conn.cursor().execute(
            f"UPDATE mes_plants SET {sets}, updated_at = NOW() WHERE id = %s",
            values
        )
        conn.cursor().execute("""
            INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
            VALUES ('PLANT_UPDATED', 'plant', %s, %s)
        """, (plant_id, str(updates)))

    return {"ok": True, "message": "Plant updated"}


@router.delete("/{plant_id}")
def delete_plant(plant_id: int, admin=Depends(require_admin)):
    """Soft-delete (deactivate) a plant. Admin only."""
    with get_conn() as conn:
        conn.cursor().execute(
            "UPDATE mes_plants SET is_active = false, updated_at = NOW() WHERE id = %s",
            (plant_id,)
        )
        conn.cursor().execute("""
            INSERT INTO mes_audit_log (action, entity_type, entity_id, details)
            VALUES ('PLANT_DEACTIVATED', 'plant', %s, '')
        """, (plant_id,))
    return {"ok": True, "message": "Plant deactivated"}
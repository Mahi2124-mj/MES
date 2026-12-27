"""
routers/user_signature.py - a signature for ANY login (Admin -> Users), 2026-11-26.

Operator (26-Nov): "admin panel me users id ke saamne signature ka box lagaa de
jaise employee master me leader ke liye lagaa rakha hai ... signature auto clean
ho jaye and size auto compress ho jaye ... mai jis bhi id ke signature upload kar
dunga toh jab wo user apni id se login karke kisi sheet ko approve karega toh
approve wale input me name ki jagah signature aaye".

The image goes where every sign is already read from: mes_leader_meta.
signature_image by login id (Hourly Sheet checked-by, Control Board weekly sign,
Retro check sheet, CIN, breakdown slips).  So an uploaded sign shows at once
wherever that login approves; without one the name is shown as before.  The
page cleans and shrinks the photo first (utils/cleanSignature.js, as Employee
Master); the server only checks it is a small image.  Leaders' signs (Employee
Master) are the same rows - one sign per login.  No DDL here: the table and its
column exist (routers/leaders.py makes them).

GET    /api/user-signatures             {signs: {id: data URL}}   (admin / plant_head)
PUT    /api/user-signatures/{id}        {signature_image}          (admin / plant_head)
DELETE /api/user-signatures/{id}        (delete password; the image kept in mes_deleted_items)
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import require_admin
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/user-signatures", tags=["user-signatures"])

MAX_LEN = 400_000          # same cap as /api/leaders/{id}/signature (a clean sign is 7-25 k)


def _user(cur, user_id: int) -> dict:
    cur.execute("SELECT id, username FROM mes_admin WHERE id = %s", (user_id,))
    r = cur.fetchone()
    if not r:
        raise HTTPException(404, "No such user")
    return r


class SignBody(BaseModel):
    signature_image: Optional[str] = None


@router.get("")
def list_signs(user=Depends(require_admin)):
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT m.admin_id, m.signature_image FROM mes_leader_meta m
                         JOIN mes_admin a ON a.id = m.admin_id
                        WHERE m.signature_image LIKE 'data:image/%%'""")
        out = {str(r["admin_id"]): r["signature_image"] for r in cur.fetchall()}
        conn.rollback()
    return {"signs": out}


@router.put("/{user_id}")
def set_sign(user_id: int, body: SignBody, user=Depends(require_admin)):
    img = (body.signature_image or "").strip()
    if not img.startswith("data:image/"):
        raise HTTPException(400, "The signature must be an image")
    if len(img) > MAX_LEN:
        raise HTTPException(400, "The signature image is too large (max ~300 KB)")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        u = _user(cur, user_id)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""INSERT INTO mes_leader_meta (admin_id, signature_image) VALUES (%s, %s)
                       ON CONFLICT (admin_id) DO UPDATE SET signature_image = EXCLUDED.signature_image,
                                                            updated_at = now()""", (user_id, img))
        try:
            cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details, user_id, username)
                           VALUES ('SIGNATURE_SET', 'user', %s, %s, %s, %s)""",
                        (user_id, f"signature of {u['username']}", user.get("id"), user.get("username")))
        except Exception:
            conn.rollback()
            raise HTTPException(500, "Could not save the signature")
        conn.commit()
    print(f"[USER-SIGN] {u['username']}: signature set by {user.get('username')}", flush=True)
    return {"ok": True, "id": user_id, "username": u["username"]}


@router.delete("/{user_id}")
def delete_sign(user_id: int, user=Depends(require_admin)):
    """Remove a login's signature (DeleteGuard asks the delete password first);
    the image is kept in mes_deleted_items, so it can be put back."""
    from routers import delete_guard as dg
    with get_conn() as conn:
        cur = dict_cursor(conn)
        u = _user(cur, user_id)
        cur.execute("SELECT signature_image FROM mes_leader_meta WHERE admin_id = %s FOR UPDATE", (user_id,))
        r = cur.fetchone() or {}
        if not r.get("signature_image"):
            raise HTTPException(404, "This user has no signature")
        bid = dg.trash(cur, "user-signature", {"admin_id": user_id},
                       {"username": u["username"], "signature_image": r["signature_image"]},
                       user.get("username"), skip_autosave=False)
        cur.execute("UPDATE mes_leader_meta SET signature_image = NULL, updated_at = now() WHERE admin_id = %s", (user_id,))
        conn.commit()
    print(f"[USER-SIGN] {u['username']}: signature removed by {user.get('username')} (backup {bid})", flush=True)
    return {"ok": True, "id": user_id, "backup_id": bid}

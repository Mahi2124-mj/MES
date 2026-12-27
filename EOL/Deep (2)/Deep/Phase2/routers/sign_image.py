"""routers/sign_image.py — 2026-12-16 (operator: "browser me jis bhi sheet par signature box hai uski jagah approve
button ana chahiye, signature box only lan app and android apk me rahe"; answers: the sheet's approver only; the
login's saved signature, else its name).  The picture put in a sign box when an approver presses Approve in the
browser: the login's saved signature (Admin → Users / Employee Master, mes_leader_meta.signature_image), else its
name in capitals drawn as a PNG (so every sheet, PDF and saved copy shows it like a sign).  No router, no DDL."""
from __future__ import annotations

import base64
import io
from typing import Optional

_FONTS = ("/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf",
          "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
          "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")
IMG_MAX = 600_000                     # a saved signature is at most 400 k characters (routers/user_signature.py)


def saved_sign(cur, uid: int) -> Optional[str]:
    cur.execute("SELECT signature_image FROM mes_leader_meta WHERE admin_id = %s", (int(uid or 0),))
    r = cur.fetchone() or {}
    img = r.get("signature_image") if isinstance(r, dict) else (r[0] if r else None)
    return img if img and str(img).startswith("data:image/") and len(str(img)) <= IMG_MAX else None


def name_png(name: str) -> str:
    from PIL import Image, ImageDraw, ImageFont
    text = (str(name or "").strip() or "?").upper()[:40]
    font = None
    for f in _FONTS:
        try:
            font = ImageFont.truetype(f, 44)
            break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()
    x0, y0, x1, y1 = ImageDraw.Draw(Image.new("RGBA", (1, 1))).textbbox((0, 0), text, font=font)
    im = Image.new("RGBA", (x1 - x0 + 24, y1 - y0 + 20), (255, 255, 255, 0))
    ImageDraw.Draw(im).text((12 - x0, 10 - y0), text, font=font, fill=(15, 23, 42, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def approve_image(cur, user) -> str:
    uid = int((user or {}).get("id") or 0)
    return saved_sign(cur, uid) or name_png(str((user or {}).get("username") or uid))

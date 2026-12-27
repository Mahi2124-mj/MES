"""
Hourly Sheet approval — Prepared by (line leader) / Checked by (shift in-charge)
==============================================================================
2026-11-23 (operator): "Hourly sheet me jo bottom me prepared by and checked by
hai unke saamne sign ke input laga de; prepared by me leader ke sign fetch karne
hai aur checked by ke sign ke liye hourly sheet ko shift incharge ki id pe
bhejna hai; incharge ko sheet mile toh approved button ho jispe tap karte hi
sign fetch ho jaye aur uske baad finally hourly sheet historical data me save
ho jayegi."  Sent AUTOMATICALLY at shift end; the shift-end history copy stays
and is updated on approval.  In-charge signatures will come from a page the
operator builds later — until then (and for anyone without one) the name is
shown.

2026-11-23 evening (operator): a main-menu page "Awaiting Approval" where the
sheets wait, ZONE-WISE — a Seat Slider in-charge gets only Seat Slider sheets,
a Recliner in-charge only Recliner ones.  Chosen: the sheet goes to EVERY shift
in-charge linked to the line (Admin → Users → Assign Lines: SS lines → himanshu
+ naveen, recliner lines → jony + sandeep, Loop Pipe → sanjay); whoever approves
first signs.  The leader's in-charge picker (first version) is gone.

Flow, one row per line / production date / shift (A, B):
  OPEN      the shift is running
  SENT      the shift ended: the leader's sign is put (Prepared by) and the
            line's shift in-charges have it on Awaiting Approval (+ one app
            notification per in-charge per batch, not one per sheet)
  APPROVED  an in-charge approved: their sign is put (Checked by); the saved
            history copy is rebuilt with both signs; typed entries lock for
            non-admin

The shift-end step runs from the Hourly Sheet history saver (peff_history.
save_shift, 10 min after the shift end), so the first saved copy already shows
the leader's sign; `catch_up()` sends copies saved without one (the shifts that
ended before this went live).  Shifts before START are never touched.

2026-11-25 (operator): "Awaiting Approval page me sheets approval section head ko
bhi de de, abhi sirf incharge ke pas hai" — the line's SECTION in-charges (role
section_incharge, same Assign Lines link) get the sheets too (list + app
notification) and may approve; still the first Approve signs.
2026-11-28 (operator): "Jis bhi sheet pe approval ka button hai uspe reject ka bhi button de de
and jab user reject kare toh reason input kare ki kyon reject kiya hai and reject hone ke baad us
user ke pas wapas chali jayegi jahaan se aayi thi fir wo correction karke again approval ke liye
send karega".  Chosen: the sheet goes back to the LINE LEADER (the Shift Allocation leader who
prepared it); only that shift's typed entries open again (peff_history.put_manual) until it is
sent again; the leader sees it on Awaiting Approval → "Rejected · to correct".
  SENT → REJECTED   an approver taps ✕ Reject with a reason (POST /reject): the leader gets an
                    app notification; the reason shows on the sheet and on Awaiting Approval
  REJECTED → SENT   the leader (or a production login of the line, or admin) corrects it and taps
                    "Send again for approval" (POST /resend): the in-charges are notified again
Signatures: mes_leader_meta.signature_image by login (the leader's comes from
the Shift Allocation leader of that line / date / shift).  Rows keep only the
login ids; the image is read when shown (GET /sign/{id}), so the saved copies
stay small.

2026-12-05 (operator): "Hourly sheet ke checked by sign ke liye bhi signature box bana de OJT jaise
and approval ke liye same rule laga dena ki agar yahaan sign ho jate hai toh approval send ki zaroorat
nahi hai" — the Control Board rule (cb_approval direct sign, 2-Dec): the CHECKED BY box takes a sign
drawn on the screen (the OJT sign pad), and a sheet signed there needs no approval:
  OPEN / SENT / REJECTED → SIGNED   PUT /direct-sign: any login with the line, from the moment
                    "Send to In-charge" opens (SEND_BEFORE the shift end); once only.  A sent
                    sheet leaves Awaiting Approval (the list shows SENT only); approve / reject /
                    send answer 409.  SIGNED locks the typed entries like APPROVED (admin only).
The drawn image is kept in mes_peff_direct_sign (one row per sheet, out of mes_peff_approval, whose
rows the lists read whole); the approval row keeps the signer's login in approved_id / approved_at
(so the copy catch-up sees the sign time) and the sheet shows only the sign and the time, no name.
"""
from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from sheet_names import sheet_name   # 18-Dec: a person's name on a sheet, not the login's code

router = APIRouter(prefix="/api/peff-approval", tags=["peff-approval"])

# 2026-11-24 (operator): "Nov month ki sari hourly bhej de approval ke liye",
# then "sirf 15 nov ke baad ki bhej de" — the saved sheets from 16-Nov go too
# (was 2026-11-23, the go-live).
START = date(2026, 11, 16)           # earlier shifts have no approval
CATCHUP_REBUILDS = 150               # saved copies rebuilt per saver run (paced)
CATCHUP_PAUSE_S = 0.5
SHIFTS = ("A", "B")
END_DELAY = timedelta(minutes=10)    # same moment as the history copy
# 2026-11-30 (operator: "send to incharge ka button ... shift end se 10 min pahle show ho ... button
# dabane se hi send ho, apne aap nahi") — shifts ending from MANUAL_SEND_FROM are sent only with the
# sheet's "Send to In-charge" button, which opens SEND_BEFORE the shift end.
MANUAL_SEND_FROM = datetime(2026, 11, 30, 18, 0)
SEND_BEFORE = timedelta(minutes=30)   # 5-Dec (operator): was 10 min — the sign box opens 30 min before the end
SEE_ALL = ("admin", "plant_head")    # every line on Awaiting Approval (view only)
APPROVE_ROLES = ("shift_incharge", "section_incharge")   # 25-Nov: section heads approve too
# 2026-12-11 (operator): "section incharge ki id pe approval ke liye only 4M, Operator Visualization aur Track Record
# sheet; shift incharge approval me 1 week se jyada pending ho to section incharge ke forward ho jaye" — the Hourly
# Sheet and the Retro in-charge step go to the line's SHIFT in-charges; the SECTION in-charges get them only when
# they have waited FORWARD_DAYS since they were sent (or at once on a line with no shift in-charge, e.g. YWD).
FORWARD_DAYS = 7
# 28-Nov: may correct + send a rejected sheet again — logins linked to the line (Assign Lines): the zone
# panel logins (role operator: ss, rc, sa, lp, ywd …, where the leader fills the sheet), a leader whose
# login has the line, production.  The sheet is filled on the panel, so it goes back there.
FIX_ROLES = ("operator", "leader", "production", "production_incharge")
REASON_MIN, REASON_MAX = 3, 300
SIGN_MAX = 150_000                   # 5-Dec: a drawn sign (PNG data URL) — the OJT / Control Board limit
SIGN_OPEN = ("OPEN", "SENT", "REJECTED")
DONE = ("APPROVED", "SIGNED")
# 2026-12-14 (operator: "historical data se delete hone ke baad approval aur pending task se bhi hat jana chahiye"):
# the shift's saved Hourly Sheet was deleted on Historical Data -> its approval is closed (close_for_deleted_copy)
DELETED = "DELETED"
DELETED_MSG = "Its saved Hourly Sheet was deleted on Historical Data: this shift is out of the approval"
_ready = False
_lock = threading.Lock()


def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        cur.execute("SET LOCAL lock_timeout = '3s'")
        # 28-Nov-2026 — lock-free when everything exists.  "ALTER TABLE … ADD COLUMN IF NOT
        # EXISTS" and "CREATE INDEX IF NOT EXISTS" take the table lock BEFORE they look, so
        # the first call of every worker after a restart waited on the Hourly Sheet saver
        # (it holds this table ~20 s every 5 min), hit the 3 s lock timeout and answered 500
        # — and the sheet hid its PREPARED BY / CHECKED BY boxes.  Look in the catalogue
        # first; run a statement only for what is really missing.
        cur.execute("""SELECT to_regclass('public.mes_peff_approval')         IS NOT NULL AS t,
                              to_regclass('public.mes_peff_approval_log')     IS NOT NULL AS l,
                              to_regclass('public.mes_peff_approval_sent')    IS NOT NULL AS i,
                              to_regclass('public.mes_peff_approval_pending') IS NOT NULL AS old_i""")
        have_rel = cur.fetchone()
        cur.execute("""SELECT column_name FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'mes_peff_approval'
                          AND column_name IN ('notified_at', 'reject_reason', 'rejected_id', 'rejected_at')""")
        have = {r["column_name"] for r in cur.fetchall()}
        if (have_rel["t"] and have_rel["l"] and have_rel["i"] and not have_rel["old_i"]
                and have == {"notified_at", "reject_reason", "rejected_id", "rejected_at"}):
            cur.connection.commit()
            _ready = True
            return
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_peff_approval (
                           line_id      INTEGER NOT NULL,
                           prod_date    DATE    NOT NULL,
                           shift        TEXT    NOT NULL,
                           status       TEXT    NOT NULL DEFAULT 'OPEN',
                           incharge_id  INTEGER,
                           picked_by    TEXT,
                           picked_at    TIMESTAMP,
                           prepared_id  INTEGER,
                           prepared_at  TIMESTAMP,
                           sent_at      TIMESTAMP,
                           approved_id  INTEGER,
                           approved_at  TIMESTAMP,
                           updated_at   TIMESTAMP NOT NULL DEFAULT now(),
                           PRIMARY KEY (line_id, prod_date, shift))""")
        # 2026-11-23 v2: one notification per in-charge per batch (cold table)
        cur.execute("ALTER TABLE mes_peff_approval ADD COLUMN IF NOT EXISTS notified_at TIMESTAMP")
        # 2026-11-28: reject with a reason (ALTER only when missing: no lock once added)
        cur.execute("""SELECT column_name FROM information_schema.columns
                        WHERE table_name = 'mes_peff_approval' AND column_name IN ('reject_reason', 'rejected_id', 'rejected_at')""")
        have = {r["column_name"] for r in cur.fetchall()}
        for col, typ in (("reject_reason", "TEXT"), ("rejected_id", "INTEGER"), ("rejected_at", "TIMESTAMP")):
            if col not in have:
                cur.execute(f"ALTER TABLE mes_peff_approval ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("""CREATE TABLE IF NOT EXISTS mes_peff_approval_log (
                           id         BIGSERIAL PRIMARY KEY,
                           line_id    INTEGER NOT NULL,
                           prod_date  DATE    NOT NULL,
                           shift      TEXT    NOT NULL,
                           action     TEXT    NOT NULL,
                           detail     JSONB,
                           by_user    TEXT,
                           at         TIMESTAMP NOT NULL DEFAULT now())""")
        cur.execute("DROP INDEX IF EXISTS mes_peff_approval_pending")      # v1: by picked in-charge
        cur.execute("""CREATE INDEX IF NOT EXISTS mes_peff_approval_sent
                           ON mes_peff_approval (line_id) WHERE status = 'SENT'""")
        cur.connection.commit()
        _ready = True


def _ensure_sign(cur) -> None:
    """5-Dec: the drawn CHECKED BY signs — created by the first sign (no DDL on reads)."""
    cur.execute("SELECT to_regclass('public.mes_peff_direct_sign') IS NOT NULL AS t")
    if (cur.fetchone() or {}).get("t"):
        return
    cur.execute("""CREATE TABLE IF NOT EXISTS mes_peff_direct_sign (
                       line_id    INTEGER NOT NULL,
                       prod_date  DATE    NOT NULL,
                       shift      TEXT    NOT NULL,
                       image      TEXT    NOT NULL,
                       signed_id  INTEGER,
                       signed_by  TEXT,
                       signed_at  TIMESTAMP NOT NULL DEFAULT now(),
                       PRIMARY KEY (line_id, prod_date, shift))""")


def _png(img) -> str:
    """A drawn sign: a PNG data URL of at most SIGN_MAX characters."""
    import base64
    s = str(img or "")
    head = "data:image/png;base64,"
    if not s.startswith(head) or len(s) > SIGN_MAX:
        raise HTTPException(400, "The sign must be a picture drawn on the screen")
    try:
        raw = base64.b64decode(s[len(head):], validate=True)
    except Exception:
        raise HTTPException(400, "The sign picture is damaged")
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(400, "The sign picture is damaged")
    return s


# ── helpers ──────────────────────────────────────────────────────────────
def _parse(ds: str) -> date:
    try:
        return date.fromisoformat(str(ds)[:10])
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")


def _shift_ok(shift: str) -> str:
    s = str(shift or "").upper()
    if s not in SHIFTS:
        raise HTTPException(400, "shift must be A or B")
    return s


def shift_end(cur, line_id: int, d: date, shift: str) -> Optional[datetime]:
    """End of this line's shift on production date d (B crosses midnight)."""
    cur.execute("""SELECT start_time, end_time FROM mes_shift_configs
                    WHERE line_id = %s AND shift_name = %s""", (line_id, shift))
    r = cur.fetchone()
    if not r or r["start_time"] is None or r["end_time"] is None:
        return None
    st, en = datetime.combine(d, r["start_time"]), datetime.combine(d, r["end_time"])
    return en + timedelta(days=1) if en <= st else en


def _ended(cur, line_id: int, d: date, shift: str, now: Optional[datetime] = None) -> bool:
    end = shift_end(cur, line_id, d, shift)
    return bool(end and (now or datetime.now()) >= end + END_DELAY)


def _leader_id(cur, line_id: int, d: date, shift: str) -> Optional[int]:
    """The Shift Allocation line leader of this line / date / shift."""
    cur.execute("""SELECT leader_id FROM mes_leader_shift_alloc
                    WHERE line_id = %s AND shift_date = %s AND shift_name = %s""", (line_id, d, shift))
    r = cur.fetchone()
    return int(r["leader_id"]) if r and r["leader_id"] else None


def _g(r, key, idx):
    return r[key] if isinstance(r, dict) else r[idx]


def pools(cur, line_id: int) -> tuple:
    """(shift in-charges, section in-charges) of the line, each [{id, name}]: the zone's fixed approvers
    (routers/approval_route.py, 1-Dec) when it has some, else Admin → Users → Assign Lines."""
    from routers import approval_route
    if not line_id:
        return [], []
    if approval_route.fixed(cur, line_id) is not None:
        return (approval_route.fixed(cur, line_id, roles=("shift_incharge",)) or [],
                approval_route.fixed(cur, line_id, roles=("section_incharge",)) or [])
    cur.execute("""SELECT a.id, a.username, a.role FROM mes_operator_lines ol
                     JOIN mes_admin a ON a.id = ol.admin_id
                    WHERE ol.line_id = %s AND a.role = ANY(%s)
                    ORDER BY lower(a.username)""", (line_id, list(APPROVE_ROLES)))
    rows = cur.fetchall()
    one = lambda r: {"id": int(_g(r, "id", 0)), "name": str(_g(r, "username", 1))}
    return ([one(r) for r in rows if _g(r, "role", 2) == "shift_incharge"],
            [one(r) for r in rows if _g(r, "role", 2) == "section_incharge"])


def _naive(t):
    if t is None:
        return None
    if isinstance(t, str):
        try:
            t = datetime.fromisoformat(t.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(t, date) and not isinstance(t, datetime):
        t = datetime.combine(t, datetime.min.time())
    return t.astimezone().replace(tzinfo=None) if t.tzinfo is not None else t


def forwarded(since, now=None) -> bool:
    """A sheet sent at `since` has waited FORWARD_DAYS (at `now`): the section in-charges get it too."""
    t = _naive(since)
    return bool(t) and (_naive(now) or datetime.now()) - t >= timedelta(days=FORWARD_DAYS)


def pick(pl: tuple, since=None, now=None) -> list:
    """Who approves a sheet sent at `since`: the shift in-charges; + the section in-charges once forwarded;
    the section in-charges alone on a line with no shift in-charge."""
    sh, se = pl
    if not sh:
        return list(se)
    if forwarded(since, now):
        ids = {i["id"] for i in sh}
        return list(sh) + [x for x in se if x["id"] not in ids]
    return list(sh)


def _incharges(cur, line_id: int, since=None, now=None) -> list:
    """Who gets the sheet and may approve it (11-Dec, see FORWARD_DAYS): the line's shift in-charges; the
    section in-charges once it has waited FORWARD_DAYS since `since` (when it was sent), or at once when the
    line has no shift in-charge.  since=None (not sent yet): the shift in-charges."""
    return pick(pools(cur, line_id), since, now)


def _user_lines(cur, uid: int) -> set:
    cur.execute("SELECT line_id FROM mes_operator_lines WHERE admin_id = %s", (uid,))
    return {int(r["line_id"]) for r in cur.fetchall()}


def _name(cur, uid: Optional[int]) -> Optional[str]:
    if not uid:
        return None
    cur.execute("SELECT username FROM mes_admin WHERE id = %s", (uid,))
    r = cur.fetchone()
    return sheet_name(r["username"]) if r else f"user {uid}"


def _who(user) -> str:
    return str((user or {}).get("username") or (user or {}).get("id") or "MES")[:100]


def _log(cur, line_id, d, shift, action, detail, by) -> None:
    cur.execute("""INSERT INTO mes_peff_approval_log (line_id, prod_date, shift, action, detail, by_user)
                   VALUES (%s, %s, %s, %s, %s::jsonb, %s)""",
                (line_id, d, shift, action, json.dumps(detail or {}, default=str), by))


def close_for_deleted_copy(cur, line_id: int, d: date, shift: str, by: str) -> Optional[str]:
    """2026-12-14 (operator): the shift's saved Hourly Sheet was deleted on Historical Data.  An approval not finished
    (OPEN / SENT / REJECTED, or none yet) is closed: status DELETED.  The row is kept and the old status is in
    mes_peff_approval_log, so nothing is lost.  It then leaves Awaiting Approval, Pending Tasks (Rejected), the
    reminders and the forwarding, and the sheet shows no approval box (as before START); approve / reject / send /
    sign refuse it.  APPROVED / SIGNED stay as they are.  Returns the old status ("NONE" = there was no row), or
    None when nothing changed.  In the caller's transaction."""
    if d < START or shift not in SHIFTS:
        return None
    _ensure(cur)
    cur.execute("""INSERT INTO mes_peff_approval (line_id, prod_date, shift, status) VALUES (%s, %s, %s, 'DELETED')
                   ON CONFLICT DO NOTHING RETURNING line_id""", (line_id, d, shift))
    if cur.fetchone():
        _log(cur, line_id, d, shift, "deleted", {"was": None, "why": "saved copy deleted on Historical Data"}, by)
        return "NONE"
    r = _row(cur, line_id, d, shift, lock=True)
    if not r or r["status"] not in SIGN_OPEN:
        return None
    cur.execute("""UPDATE mes_peff_approval SET status = 'DELETED', updated_at = %s
                    WHERE line_id = %s AND prod_date = %s AND shift = %s""", (datetime.now(), line_id, d, shift))
    _log(cur, line_id, d, shift, "deleted", {"was": r["status"], "why": "saved copy deleted on Historical Data"}, by)
    return r["status"]


def _row(cur, line_id, d, shift, lock=False) -> Optional[dict]:
    cur.execute(f"""SELECT * FROM mes_peff_approval
                     WHERE line_id = %s AND prod_date = %s AND shift = %s{' FOR UPDATE' if lock else ''}""",
                (line_id, d, shift))
    r = cur.fetchone()
    return dict(r) if r else None


def _iso(t) -> Optional[str]:
    return t.isoformat(timespec="minutes") if t else None


# ── shift end (called by the history saver) ─────────────────────────────
def at_shift_end(line_id: int, d: date, shift: str, notify: bool = True) -> bool:
    """The shift has ended (its history copy is being saved): put the leader's
    sign and send to the line's shift in-charges.  Idempotent; False when
    nothing changed.  notify=False: no app notification (catch-up)."""
    if d < START or shift not in SHIFTS:
        return False
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        if not _ended(cur, line_id, d, shift):
            conn.rollback()
            return False
        end = shift_end(cur, line_id, d, shift)
        if end and end >= MANUAL_SEND_FROM:              # 30-Nov: only "Send to In-charge" sends it
            conn.rollback()
            return False
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("""INSERT INTO mes_peff_approval (line_id, prod_date, shift) VALUES (%s, %s, %s)
                       ON CONFLICT DO NOTHING""", (line_id, d, shift))
        r = _row(cur, line_id, d, shift, lock=True)
        if not r or r["status"] != "OPEN":
            conn.commit()
            return False
        now = datetime.now()
        prep = r.get("prepared_id") or _leader_id(cur, line_id, d, shift)
        incs = _incharges(cur, line_id)
        cur.execute("""UPDATE mes_peff_approval
                          SET status = 'SENT', prepared_id = %s, prepared_at = %s, sent_at = %s,
                              notified_at = %s, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (prep, now, now, None if notify else now, now, line_id, d, shift))
        _log(cur, line_id, d, shift, "sent", {"prepared_id": prep, "incharges": [i["id"] for i in incs],
                                              "notify": notify}, "MES (shift end)")
        conn.commit()
    print(f"[PEFF-APPR] line {line_id} {d} {shift}: shift ended -> SENT to "
          f"{', '.join(i['name'] for i in incs) or 'nobody (no shift in-charge linked)'}", flush=True)
    return True


def notify_new() -> int:
    """One app notification per in-charge for the sheets sent since the last
    batch ("N Hourly Sheets waiting for approval" → Awaiting Approval), instead
    of one per sheet (an SS in-charge has 14 lines)."""
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("""SELECT p.line_id, p.prod_date, p.shift, p.sent_at, l.line_name
                             FROM mes_peff_approval p JOIN mes_lines l ON l.id = p.line_id
                            WHERE p.status = 'SENT' AND p.notified_at IS NULL FOR UPDATE OF p""")
            rows = cur.fetchall()
            if not rows:
                conn.rollback()
                return 0
            per: dict = {}
            for r in rows:
                for i in _incharges(cur, r["line_id"], r["sent_at"]):
                    per.setdefault(i["id"], []).append(r["line_name"])
            cur.execute("""UPDATE mes_peff_approval SET notified_at = now()
                            WHERE status = 'SENT' AND notified_at IS NULL""")
            conn.commit()
        from routers.push import send_to_user
        for uid, names in per.items():
            n = len(names)
            send_to_user(uid, "Hourly Sheet approval",
                         (f"{n} Hourly Sheets waiting for your approval: " if n > 1 else "Hourly Sheet waiting for your approval: ")
                         + ", ".join(sorted(set(names)))[:180],
                         url="/awaiting-approval", tag="peff-approval")
        if per:
            print(f"[PEFF-APPR] notified {len(per)} in-charge(s) about {len(rows)} sheet(s)", flush=True)
        return len(per)
    except Exception as e:
        print(f"[PEFF-APPR] notify failed: {str(e)[:140]}", flush=True)
        return 0
    finally:
        notify_forward()


class _Busy(Exception):
    pass


def notify_forward(now=None) -> int:
    """11-Dec: the Hourly Sheets that have waited FORWARD_DAYS with the shift in-charges now reach the section
    in-charges too — ONE app notification per section in-charge per batch, each sheet once (log 'forwarded').
    The Retro in-charge step follows (bd_retro.notify_forward)."""
    n = 0
    try:
        now = now or datetime.now()
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("SELECT pg_try_advisory_xact_lock(7181211) AS ok")      # one forward run at a time
            if not cur.fetchone()["ok"]:
                conn.rollback()
                rows = []
                raise _Busy()
            cur.execute("""SELECT p.line_id, p.prod_date, p.shift, p.sent_at, l.line_name
                             FROM mes_peff_approval p JOIN mes_lines l ON l.id = p.line_id
                            WHERE p.status = 'SENT' AND p.sent_at <= %s
                              AND NOT EXISTS (SELECT 1 FROM mes_peff_approval_log g
                                               WHERE g.line_id = p.line_id AND g.prod_date = p.prod_date
                                                 AND g.shift = p.shift AND g.action = 'forwarded' AND g.at >= p.sent_at)""",
                        (now - timedelta(days=FORWARD_DAYS),))
            rows = cur.fetchall()
            per, pl = {}, {}
            for r in rows:
                lid = int(r["line_id"])
                if lid not in pl:
                    pl[lid] = pools(cur, lid)
                sh, se = pl[lid]
                to = se if sh else []                  # no shift in-charge: the section in-charges had it from the start
                for i in to:
                    per.setdefault(i["id"], []).append(r["line_name"])
                _log(cur, lid, r["prod_date"], r["shift"], "forwarded",
                     {"to": [i["id"] for i in to], "days": FORWARD_DAYS}, "MES (7 days with the shift in-charge)")
            conn.commit()
        if per:
            from routers.push import send_to_user
            for uid, names in per.items():
                k = len(names)
                send_to_user(uid, "Hourly Sheet approval",
                             f"{k} Hourly Sheet{'s' if k > 1 else ''} pending with the shift in-charge for over "
                             f"{FORWARD_DAYS} days, now with you: " + ", ".join(sorted(set(names)))[:150],
                             url="/awaiting-approval", tag="peff-approval-fwd")
            print(f"[PEFF-APPR] forwarded {len(rows)} sheet(s) to {len(per)} section in-charge(s)", flush=True)
        n = len(per)
    except _Busy:
        pass
    except Exception as e:
        print(f"[PEFF-APPR] forward failed: {str(e)[:140]}", flush=True)
    try:
        from routers import bd_retro
        bd_retro.notify_forward(now)
    except Exception as e:
        print(f"[PEFF-APPR] retro forward failed: {str(e)[:140]}", flush=True)
    return n


def catch_up() -> int:
    """Run at the end of every history-saver run.
    (1) Copies saved without an approval step (shifts that ended before START
        moved back — 2026-11-24: the sheets from 16-Nov — or a step that failed):
        send them now; notify_new() right after gives each in-charge ONE
        notification for the whole batch.
    (2) A saved copy older than its approval step (sent / approved after the
        copy was saved) is rebuilt so it shows the signs — newest first, at
        most CATCHUP_REBUILDS per run with a pause between, so a big batch
        (300+ copies) never loads the API; the rest go next run."""
    n = 0
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            _ensure(cur)
            cur.execute("""SELECT h.line_id, h.prod_date, h.shift FROM mes_peff_history h
                             LEFT JOIN mes_peff_approval p
                                    ON p.line_id = h.line_id AND p.prod_date = h.prod_date AND p.shift = h.shift
                            WHERE h.prod_date >= %s AND (p.line_id IS NULL OR p.status = 'OPEN')
                              AND (h.prod_date < %s OR (h.prod_date = %s AND h.shift = 'A'))
                            ORDER BY h.prod_date, h.shift, h.line_id""",
                        (START, MANUAL_SEND_FROM.date(), MANUAL_SEND_FROM.date()))
            todo = [(int(r["line_id"]), r["prod_date"], r["shift"]) for r in cur.fetchall()]
            conn.rollback()
        for lid, d, sh in todo:
            if at_shift_end(lid, d, sh):
                n += 1
        if n:
            print(f"[PEFF-APPR] catch-up: {n} saved sheet(s) sent for approval", flush=True)
    except Exception as e:
        print(f"[PEFF-APPR] catch-up failed: {str(e)[:140]}", flush=True)
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("""SELECT h.line_id, h.prod_date, h.shift, h.final FROM mes_peff_history h
                             JOIN mes_peff_approval p
                               ON p.line_id = h.line_id AND p.prod_date = h.prod_date AND p.shift = h.shift
                            WHERE h.prod_date >= %s AND p.status IN ('SENT', 'APPROVED', 'REJECTED', 'SIGNED')
                              AND h.saved_at < GREATEST(p.sent_at, p.approved_at, p.rejected_at)
                            ORDER BY h.prod_date DESC, h.shift DESC, h.line_id
                            LIMIT %s""", (START, CATCHUP_REBUILDS))
            stale = [(int(r["line_id"]), r["prod_date"], r["shift"], bool(r["final"])) for r in cur.fetchall()]
            conn.rollback()
        if stale:
            from routers.peff_history import save_shift
            import time as _t
            done = 0
            for lid, d, sh, fin in stale:
                try:
                    save_shift(lid, d, sh, final=fin, force=True)
                    done += 1
                except Exception as e:
                    print(f"[PEFF-APPR] copy rebuild failed ({lid} {d} {sh}): {str(e)[:120]}", flush=True)
                _t.sleep(CATCHUP_PAUSE_S)
            print(f"[PEFF-APPR] {done} saved cop{'y' if done == 1 else 'ies'} rebuilt with the signs", flush=True)
    except Exception as e:
        print(f"[PEFF-APPR] copy catch-up failed: {str(e)[:140]}", flush=True)
    return n


def is_approved(cur, line_id: int, d: date, shift: str) -> Optional[str]:
    """The approver's name when this sheet is approved (typed entries then lock)."""
    try:
        _ensure(cur)
        r = _row(cur, line_id, d, shift)
    except Exception:
        return None
    if r and r["status"] == "APPROVED":
        return _name(cur, r.get("approved_id")) or "the shift in-charge"
    if r and r["status"] == "SIGNED":                    # 5-Dec: signed on the sheet = approved
        return "the CHECKED BY sign on the sheet"
    return None


def is_rejected(cur, line_id: int, d: date, shift: str) -> bool:
    """28-Nov: a rejected sheet's typed entries open again (any day) until it is sent again."""
    try:
        _ensure(cur)
        r = _row(cur, line_id, d, shift)
    except Exception:
        return False
    return bool(r and r["status"] == "REJECTED")


# ── what the sheet shows ────────────────────────────────────────────────
def _may_approve(user, incs: list) -> bool:
    return (user or {}).get("role") in APPROVE_ROLES and int((user or {}).get("id") or 0) in {i["id"] for i in incs}


def _line_leaders(cur, line_id: int) -> list:
    """Leader logins linked to the line (Assign Lines): who gets a rejected sheet with no Shift Allocation leader."""
    cur.execute("""SELECT a.id FROM mes_operator_lines ol JOIN mes_admin a ON a.id = ol.admin_id
                    WHERE ol.line_id = %s AND a.role = 'leader'""", (line_id,))
    return [int(r["id"]) for r in cur.fetchall()]


def _panels(cur, line_id: int) -> list:
    """The zone panel logins of the line (role operator, Assign Lines): where the sheet is filled."""
    cur.execute("""SELECT a.id FROM mes_operator_lines ol JOIN mes_admin a ON a.id = ol.admin_id
                    WHERE ol.line_id = %s AND a.role = 'operator'""", (line_id,))
    return [int(r["id"]) for r in cur.fetchall()]


def _back_to(cur, r: dict, line_id: int, d: date, shift: str) -> list:
    """28-Nov: who a rejected sheet goes back to (app notification): the leader who prepared it
    (Shift Allocation; else the leader logins of the line) and the line's zone panel login(s)."""
    pid = (r or {}).get("prepared_id") or _leader_id(cur, line_id, d, shift)
    ids = [int(pid)] if pid else _line_leaders(cur, line_id)
    return sorted(set(ids) | set(_panels(cur, line_id)))


def _may_fix(cur, user, r: dict, line_id: int, d: date, shift: str) -> bool:
    """May correct a rejected sheet and send it again: admin / plant_head, or a panel / leader /
    production login linked to the line (it can open the line's sheet)."""
    role = (user or {}).get("role")
    uid = int((user or {}).get("id") or 0)
    if role in SEE_ALL:
        return True
    return role in FIX_ROLES and line_id in _user_lines(cur, uid)


def _reason(txt) -> str:
    t = " ".join(str(txt or "").split())
    if len(t) < REASON_MIN:
        raise HTTPException(400, "Write why it is rejected")
    return t[:REASON_MAX]


def view(cur, line_id: int, d: date, shift: str, user=None) -> dict:
    """Status, who signed and when, the line's in-charges, and whether THIS
    user may approve.  The service user (saved copies) gets no actions."""
    _ensure(cur)
    if d < START:
        return {"status": "NONE"}
    r = _row(cur, line_id, d, shift) or {}
    status = r.get("status") or "OPEN"
    if status == DELETED:                                # 2026-12-14: no approval box, as before START
        return {"status": "NONE", "deleted": True}
    if status not in ("OPEN", "SENT", "APPROVED", "REJECTED", "SIGNED"):
        status = "SENT"                                  # v1 rows (WAITING)
    prep_id = r.get("prepared_id")
    # 1-Dec-2026 (operator): the line leader's sign shows as soon as Shift Allocation names
    # one, while the shift is still running; sending the sheet then fixes that leader.
    if not prep_id:
        prep_id = _leader_id(cur, line_id, d, shift)
    incs = _incharges(cur, line_id, r.get("sent_at") if status == "SENT" else None)
    end = shift_end(cur, line_id, d, shift)
    open_at = end - SEND_BEFORE if end else None
    now = datetime.now()

    def person(pid, at):
        if not pid:
            return None
        return {"id": int(pid), "name": _name(cur, pid), "at": _iso(at), "sign": f"/api/peff-approval/sign/{int(pid)}"}
    if status == "APPROVED":
        checked = person(r.get("approved_id"), r.get("approved_at"))
    elif status == "SIGNED":
        # 5-Dec: signed on the sheet — the sign and the time only (no name, as on the Control Board).
        # The image is read when shown (GET /sign/direct): the saved copies keep the link only.
        checked = {"id": None, "name": "Signed on the sheet", "at": _iso(r.get("approved_at")), "direct": True,
                   "sign": f"/api/peff-approval/sign/direct?line_id={int(line_id)}&date={d.isoformat()}&shift={shift}"}
    else:
        checked = None
    sign_open = bool(open_at and now >= open_at)
    return {
        "status": status,
        "incharges": incs,
        "prepared": person(prep_id, r.get("prepared_at")),
        "prepared_missing": status != "OPEN" and not prep_id,      # no leader in Shift Allocation
        "approved": checked,
        "signed": status == "SIGNED",
        # 5-Dec: the CHECKED BY box takes a sign drawn on the screen — any login with the line (the GET
        # checked that), from when "Send to In-charge" opens, while nobody has approved / signed it
        "can_sign": user is not None and status in SIGN_OPEN and sign_open,
        # 2026-12-16: browser — the CHECKED BY box is an Approve button for a shift / section in-charge of the line
        "can_box_approve": user is not None and status in SIGN_OPEN and sign_open and _box_approver(cur, user, line_id),
        "sent_at": _iso(r.get("sent_at")),
        "can_approve": user is not None and status == "SENT" and _may_approve(user, incs),
        # 2026-11-28: reject (an approver, with a reason) / send again (the leader, after correcting)
        "can_reject": user is not None and status == "SENT" and _may_approve(user, incs),
        "rejected": ({"name": _name(cur, r.get("rejected_id")), "at": _iso(r.get("rejected_at")),
                      "reason": r.get("reject_reason") or ""} if status == "REJECTED" else None),
        "can_resend": user is not None and status == "REJECTED" and _may_fix(cur, user, r, line_id, d, shift),
        # 2026-11-30: "Send to In-charge" (server clock: panel clocks may be off)
        "can_send": user is not None and status == "OPEN" and _may_fix(cur, user, r, line_id, d, shift),
        # 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin deletes the CHECKED BY sign
        "can_unsign": user is not None and status in DONE and (user or {}).get("role") == "admin",
        "send_from": _iso(open_at),
        "send_open": sign_open,
        "send_in_s": int((open_at - now).total_seconds()) if open_at and now < open_at else 0,
    }


def _check_line(user, line_id: int) -> None:
    from routers.cb_history import _check_line as chk
    chk(user, line_id)


@router.get("")
def get_approval(line_id: int = Query(...), date_: str = Query(..., alias="date"),
                 shift: str = Query(...), user=Depends(get_current_user)):
    _check_line(user, line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = view(cur, line_id, _parse(date_), _shift_ok(shift), user)
        conn.rollback()
    return out


# 5-Dec: declared BEFORE /sign/{admin_id} (first match wins; "direct" is no login id).  The saved
# copies pass every /api/peff-approval/sign/ request through to the live API, so this one too.
@router.get("/sign/direct")
def get_direct_sign(line_id: int = Query(...), date_: str = Query(..., alias="date"),
                    shift: str = Query(...), user=Depends(get_current_user)):
    """The CHECKED BY sign drawn on the sheet (data URL)."""
    _check_line(user, line_id)
    d, sh = _parse(date_), _shift_ok(shift)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("SELECT to_regclass('public.mes_peff_direct_sign') IS NOT NULL AS t")
        r = None
        if (cur.fetchone() or {}).get("t"):
            cur.execute("""SELECT image FROM mes_peff_direct_sign
                            WHERE line_id = %s AND prod_date = %s AND shift = %s""", (line_id, d, sh))
            r = cur.fetchone()
        conn.rollback()
    if not r:
        raise HTTPException(404, "Not signed on the sheet")
    return {"name": "Signed on the sheet", "image": r["image"]}


@router.get("/sign/{admin_id}")
def get_sign(admin_id: int, user=Depends(get_current_user)):
    """A login's signature image (data URL) and name; no image → the name is shown."""
    with get_conn() as conn:
        cur = dict_cursor(conn)
        cur.execute("""SELECT a.username, m.signature_image FROM mes_admin a
                         LEFT JOIN mes_leader_meta m ON m.admin_id = a.id WHERE a.id = %s""", (admin_id,))
        r = cur.fetchone()
        conn.rollback()
    if not r:
        raise HTTPException(404, "No such user")
    img = r.get("signature_image") or None
    return {"name": sheet_name(r["username"]), "image": img if img and str(img).startswith("data:image/") else None}


class ApproveBody(BaseModel):
    line_id: int
    date: str
    shift: str


@router.post("/approve")
def approve(body: ApproveBody, user=Depends(get_current_user)):
    """A shift in-charge linked to the line, once sent; the first to approve
    signs.  The saved history copy is then rebuilt with both signs."""
    d, sh = _parse(body.date), _shift_ok(body.shift)
    uid = int((user or {}).get("id") or 0)
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        r = _row(cur, body.line_id, d, sh, lock=True)
        if r and r["status"] == DELETED:
            raise HTTPException(409, DELETED_MSG)
        if r and r["status"] == "APPROVED":
            raise HTTPException(409, f"Already approved by {_name(cur, r.get('approved_id'))}")
        if r and r["status"] == "SIGNED":
            raise HTTPException(409, "Already signed on the sheet (CHECKED BY): no approval needed")
        if r and r["status"] == "REJECTED":
            raise HTTPException(409, f"Rejected by {_name(cur, r.get('rejected_id'))}: it comes back when the leader sends it again")
        if not r or r["status"] == "OPEN":
            raise HTTPException(409, "This sheet has not been sent for approval yet (it goes at the shift end)")
        if not _may_approve(user, _incharges(cur, body.line_id, (r or {}).get("sent_at"))):
            raise HTTPException(403, "Only a shift in-charge of this line can approve its Hourly Sheet "
                                     f"(its section in-charge after {FORWARD_DAYS} days)")
        now = datetime.now()
        cur.execute("""UPDATE mes_peff_approval SET status = 'APPROVED', approved_id = %s, approved_at = %s, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (uid, now, now, body.line_id, d, sh))
        _log(cur, body.line_id, d, sh, "approved", {"approved_id": uid}, by)
        conn.commit()
        out = view(cur, body.line_id, d, sh, user)
        conn.rollback()
    print(f"[PEFF-APPR] line {body.line_id} {d} {sh}: approved by {by}", flush=True)
    _refresh_copy(body.line_id, d, sh)
    return out


class RejectBody(BaseModel):
    line_id: int
    date: str
    shift: str
    reason: str = ""


def _dmy(d: date) -> str:
    return d.strftime("%d-%m-%Y")


@router.post("/reject")
def reject(body: RejectBody, user=Depends(get_current_user)):
    """28-Nov: an approver of the line rejects a SENT sheet with a reason; it goes back to the
    line leader (app notification) and its typed entries open again until it is sent again."""
    d, sh = _parse(body.date), _shift_ok(body.shift)
    why = _reason(body.reason)
    uid = int((user or {}).get("id") or 0)
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        r = _row(cur, body.line_id, d, sh, lock=True)
        if r and r["status"] == DELETED:
            raise HTTPException(409, DELETED_MSG)
        if r and r["status"] == "APPROVED":
            raise HTTPException(409, f"Already approved by {_name(cur, r.get('approved_id'))}")
        if r and r["status"] == "SIGNED":
            raise HTTPException(409, "Already signed on the sheet (CHECKED BY): no approval needed")
        if r and r["status"] == "REJECTED":
            raise HTTPException(409, f"Already rejected by {_name(cur, r.get('rejected_id'))}")
        if not r or r["status"] == "OPEN":
            raise HTTPException(409, "This sheet has not been sent for approval yet (it goes at the shift end)")
        if not _may_approve(user, _incharges(cur, body.line_id, (r or {}).get("sent_at"))):
            raise HTTPException(403, "Only a shift in-charge of this line can reject its Hourly Sheet "
                                     f"(its section in-charge after {FORWARD_DAYS} days)")
        now = datetime.now()
        cur.execute("""UPDATE mes_peff_approval SET status = 'REJECTED', reject_reason = %s, rejected_id = %s,
                              rejected_at = %s, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (why, uid, now, now, body.line_id, d, sh))
        to = _back_to(cur, r, body.line_id, d, sh)
        _log(cur, body.line_id, d, sh, "rejected", {"reason": why, "rejected_id": uid, "back_to": to}, by)
        cur.execute("SELECT line_name FROM mes_lines WHERE id = %s", (body.line_id,))
        lname = str((cur.fetchone() or {}).get("line_name") or body.line_id)
        conn.commit()
        out = view(cur, body.line_id, d, sh, user)
        conn.rollback()
    print(f"[PEFF-APPR] line {body.line_id} {d} {sh}: rejected by {by} -> back to {to or 'nobody'}", flush=True)
    _notify(to, "Hourly Sheet rejected",
            f"{lname} · {_dmy(d)} shift {sh} rejected by {by}: {why}"[:200], "peff-reject",
            f"/peff-sheet?line_id={body.line_id}&date={d.isoformat()}&shift={sh}")
    _refresh_copy(body.line_id, d, sh)
    return out


@router.post("/send")
def send(body: ApproveBody, user=Depends(get_current_user)):
    """30-Nov: the line sends its Hourly Sheet to the in-charges (OPEN → SENT) with "Send to
    In-charge", from SEND_BEFORE the shift end.  Nothing is sent without it."""
    d, sh = _parse(body.date), _shift_ok(body.shift)
    if d < START:
        raise HTTPException(400, "Sheets before 16-Nov have no approval")
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        if not _may_fix(cur, user, {}, body.line_id, d, sh):
            raise HTTPException(403, "Only the line's panel, leader or production login sends the sheet")
        end = shift_end(cur, body.line_id, d, sh)
        if not end:
            raise HTTPException(400, "This shift is not set up for the line")
        now = datetime.now()
        if now < end - SEND_BEFORE:
            raise HTTPException(409, f"Send to In-charge opens at {end - SEND_BEFORE:%H:%M}, 30 min before the shift end")
        incs = _incharges(cur, body.line_id)
        if not incs:
            raise HTTPException(409, "No shift in-charge linked to this line (Admin → Users → Assign Lines)")
        cur.execute("""INSERT INTO mes_peff_approval (line_id, prod_date, shift) VALUES (%s, %s, %s)
                       ON CONFLICT DO NOTHING""", (body.line_id, d, sh))
        r = _row(cur, body.line_id, d, sh, lock=True)
        if r["status"] == DELETED:
            raise HTTPException(409, DELETED_MSG)
        if r["status"] == "REJECTED":
            raise HTTPException(409, "Rejected sheet: correct it, then use Send again")
        if r["status"] == "SIGNED":
            raise HTTPException(409, "Already signed on the sheet (CHECKED BY): no approval needed")
        if r["status"] != "OPEN":
            raise HTTPException(409, "Already sent to the in-charge")
        prep = r.get("prepared_id") or _leader_id(cur, body.line_id, d, sh)
        cur.execute("""UPDATE mes_peff_approval
                          SET status = 'SENT', prepared_id = %s, prepared_at = %s, sent_at = %s,
                              notified_at = NULL, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (prep, now, now, now, body.line_id, d, sh))
        _log(cur, body.line_id, d, sh, "sent", {"prepared_id": prep, "incharges": [i["id"] for i in incs],
                                                 "button": True}, by)
        conn.commit()
        out = view(cur, body.line_id, d, sh, user)
        conn.rollback()
    print(f"[PEFF-APPR] line {body.line_id} {d} {sh}: sent by {by} to "
          f"{', '.join(i['name'] for i in incs)}", flush=True)
    threading.Thread(target=notify_new, name="peff-appr-notify", daemon=True).start()
    _refresh_copy(body.line_id, d, sh)
    return out


@router.post("/resend")
def resend(body: ApproveBody, user=Depends(get_current_user)):
    """28-Nov: the corrected sheet goes to the line's approvers again (REJECTED → SENT)."""
    d, sh = _parse(body.date), _shift_ok(body.shift)
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        r = _row(cur, body.line_id, d, sh, lock=True)
        if not r or r["status"] != "REJECTED":
            raise HTTPException(409, "Only a rejected sheet is sent again")
        if not _may_fix(cur, user, r, body.line_id, d, sh):
            raise HTTPException(403, "Only the line leader (or production of this line) sends it again")
        now = datetime.now()
        cur.execute("""UPDATE mes_peff_approval SET status = 'SENT', sent_at = %s, notified_at = NULL, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (now, now, body.line_id, d, sh))
        _log(cur, body.line_id, d, sh, "resent", {"was_rejected_by": r.get("rejected_id"),
                                                   "reason": r.get("reject_reason")}, by)
        conn.commit()
        out = view(cur, body.line_id, d, sh, user)
        conn.rollback()
    print(f"[PEFF-APPR] line {body.line_id} {d} {sh}: sent again by {by}", flush=True)
    threading.Thread(target=notify_new, name="peff-appr-notify", daemon=True).start()
    _refresh_copy(body.line_id, d, sh)
    return out


class SignBody(BaseModel):
    line_id: int
    date: str
    shift: str
    image: str


def _box_approver(cur, user, line_id: int) -> bool:
    """2026-12-16 (browser Approve in the CHECKED BY box): a shift or section in-charge of the line (pools), or admin."""
    from routers.control_board_cells import is_admin
    if not user:
        return False
    if is_admin(user):
        return True
    sh, se = pools(cur, line_id)
    return _may_approve(user, list(sh) + list(se))


class ApproveBoxBody(BaseModel):
    line_id: int
    date: str
    shift: str


@router.post("/direct-approve")
def direct_approve(body: ApproveBoxBody, user=Depends(get_current_user)):
    """2026-12-16 (operator: "browser me jis bhi sheet par signature box hai uski jagah approve button ana chahiye,
    signature box only lan app and android apk me rahe"): Approve in the CHECKED BY box (browser) — a shift / section
    in-charge of the line only; the box gets the login's saved signature, else a picture of its name.  Otherwise
    exactly a sign drawn in the box (direct_sign: from SEND_BEFORE the end, once, SIGNED)."""
    _check_line(user, body.line_id)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        if not _box_approver(cur, user, body.line_id):
            conn.rollback()
            raise HTTPException(403, "Only a shift / section in-charge of the line can approve here")
        from routers.sign_image import approve_image
        img = approve_image(cur, user)
        conn.rollback()
    return _direct_sign(SignBody(line_id=body.line_id, date=body.date, shift=body.shift, image=img), user, img, "approved")


@router.put("/direct-sign")
def direct_sign(body: SignBody, user=Depends(get_current_user)):
    """5-Dec: a sign drawn in the CHECKED BY box (OPEN / SENT / REJECTED → SIGNED).  Any login with
    the line, from SEND_BEFORE the shift end; once.  No approval is needed after it: a sent sheet
    leaves Awaiting Approval, and the typed entries lock as for an approved one (admin only)."""
    return _direct_sign(body, user)


def _direct_sign(body: SignBody, user, img: Optional[str] = None, how: str = "signed"):
    _check_line(user, body.line_id)
    d, sh = _parse(body.date), _shift_ok(body.shift)
    if d < START:
        raise HTTPException(400, "Sheets before 16-Nov have no CHECKED BY sign")
    img = img or _png(body.image)
    uid = int((user or {}).get("id") or 0) or None
    by = _who(user)
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        end = shift_end(cur, body.line_id, d, sh)
        if not end:
            raise HTTPException(400, "This shift is not set up for the line")
        now = datetime.now()
        if now < end - SEND_BEFORE:
            raise HTTPException(409, f"The CHECKED BY sign opens at {end - SEND_BEFORE:%H:%M}, 30 min before the shift end")
        _ensure_sign(cur)
        cur.execute("""INSERT INTO mes_peff_approval (line_id, prod_date, shift) VALUES (%s, %s, %s)
                       ON CONFLICT DO NOTHING""", (body.line_id, d, sh))
        r = _row(cur, body.line_id, d, sh, lock=True)
        if r["status"] == DELETED:
            raise HTTPException(409, DELETED_MSG)
        if r["status"] == "APPROVED":
            raise HTTPException(409, f"Already approved by {_name(cur, r.get('approved_id'))}")
        if r["status"] == "SIGNED":
            raise HTTPException(409, "Already signed on the sheet")
        was = r["status"] if r["status"] in SIGN_OPEN else "SENT"
        prep = r.get("prepared_id") or _leader_id(cur, body.line_id, d, sh)
        cur.execute("""UPDATE mes_peff_approval
                          SET status = 'SIGNED', prepared_id = %s, prepared_at = COALESCE(prepared_at, %s),
                              approved_id = %s, approved_at = %s, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (prep, now, uid, now, now, body.line_id, d, sh))
        cur.execute("""INSERT INTO mes_peff_direct_sign (line_id, prod_date, shift, image, signed_id, signed_by, signed_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (line_id, prod_date, shift) DO UPDATE
                          SET image = EXCLUDED.image, signed_id = EXCLUDED.signed_id,
                              signed_by = EXCLUDED.signed_by, signed_at = EXCLUDED.signed_at""",
                    (body.line_id, d, sh, img, uid, by, now))
        _log(cur, body.line_id, d, sh, "signed", {"signed_id": uid, "was": was, "prepared_id": prep,
                                                   "sign_chars": len(img), "how": how}, by)
        conn.commit()
        out = view(cur, body.line_id, d, sh, user)
        conn.rollback()
    print(f"[PEFF-APPR] line {body.line_id} {d} {sh}: CHECKED BY {how} on the sheet by {by} (was {was})", flush=True)
    _refresh_copy(body.line_id, d, sh)
    return out


def _notify(uids: list, title: str, body: str, tag: str, url: str) -> None:
    """The reject notification opens the sheet itself (the zone panels have no Awaiting Approval)."""
    if not uids:
        return
    def go():
        try:
            from routers.push import send_to_user
            for u in uids:
                send_to_user(u, title, body, url=url, tag=tag)
        except Exception as e:
            print(f"[PEFF-APPR] notify failed: {str(e)[:140]}", flush=True)
    threading.Thread(target=go, name="peff-appr-reject-notify", daemon=True).start()


@router.get("/rejected")
def rejected(user=Depends(get_current_user)):
    """28-Nov: Awaiting Approval → Rejected: the rejected sheets this login corrects (the leader it
    went back to, leader / production of the line) or approves (to see them come back); admin /
    plant_head all.  can_resend marks the ones this login may send again."""
    uid = int((user or {}).get("id") or 0)
    role = (user or {}).get("role")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        lines = None if role in SEE_ALL else _user_lines(cur, uid)
        cur.execute("""SELECT p.*, l.line_name, COALESCE(z.zone_name, 'OTHER') AS zone_name
                         FROM mes_peff_approval p
                         JOIN mes_lines l ON l.id = p.line_id
                         LEFT JOIN mes_zones z ON z.id = l.zone_id
                        WHERE p.status = 'REJECTED'
                          AND (%s::int[] IS NULL OR p.line_id = ANY(%s::int[]) OR p.prepared_id = %s)
                        ORDER BY p.rejected_at DESC NULLS LAST""",
                    (None if lines is None else sorted(lines), None if lines is None else sorted(lines), uid))
        out = []
        from routers import approval_route
        for r in cur.fetchall():
            r = dict(r)
            lid, d, sh = int(r["line_id"]), r["prod_date"], r["shift"]
            if approval_route.hidden_from(cur, user, lid):      # 1-Dec: zone with fixed approvers
                continue
            out.append({"line_id": lid, "line_name": r["line_name"], "zone": r["zone_name"],
                        "date": d.isoformat(), "shift": sh, "reason": r.get("reject_reason") or "",
                        "rejected_by": _name(cur, r.get("rejected_id")), "rejected_at": _iso(r.get("rejected_at")),
                        "prepared_by": _name(cur, r.get("prepared_id")),
                        "can_open": lines is None or lid in lines,
                        "can_resend": _may_fix(cur, user, r, lid, d, sh)})
        conn.rollback()
    return {"rejected": out}


def _refresh_copy(line_id: int, d: date, shift: str) -> None:
    """Rebuild the saved history copy (a few seconds later) so it shows the signs."""
    try:
        from routers.peff_history import _refresh_later
        _refresh_later(line_id, d, shift)
    except Exception as e:
        print(f"[PEFF-APPR] copy refresh failed ({line_id} {d} {shift}): {str(e)[:120]}", flush=True)


# ── Awaiting Approval page ──────────────────────────────────────────────
@router.get("/pending")
def pending(days: int = Query(7, ge=1, le=62), user=Depends(get_current_user)):
    """Awaiting Approval (main menu): the sheets SENT for the lines linked to
    this login — zone by zone — plus those approved in the last `days` days.
    admin / plant_head see every line (view only); only a shift in-charge of
    the line can approve."""
    uid = int((user or {}).get("id") or 0)
    role = (user or {}).get("role")
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        lines = None if role in SEE_ALL else _user_lines(cur, uid)
        if lines is not None and not lines:
            conn.rollback()
            return {"waiting": [], "approved": [], "can_approve": False, "scope": "none"}
        cur.execute("""SELECT p.*, l.line_name, COALESCE(z.zone_name, 'OTHER') AS zone_name, l.zone_id
                         FROM mes_peff_approval p
                         JOIN mes_lines l ON l.id = p.line_id
                         LEFT JOIN mes_zones z ON z.id = l.zone_id
                        WHERE (p.status = 'SENT' OR (p.status = 'APPROVED' AND p.approved_at >= now() - %s * INTERVAL '1 day'))
                          AND (%s::int[] IS NULL OR p.line_id = ANY(%s::int[]))
                        ORDER BY zone_name, p.prod_date DESC, p.shift DESC, l.line_name""",
                    (days, None if lines is None else sorted(lines), None if lines is None else sorted(lines)))
        rows = cur.fetchall()
        names: dict = {}

        def nm(i):
            if i and i not in names:
                names[i] = _name(cur, i)
            return names.get(i) if i else None
        pl: dict = {}
        waiting, approved = [], []
        from routers import approval_route
        approver = role in APPROVE_ROLES
        for r in rows:
            lid = int(r["line_id"])
            if approval_route.hidden_from(cur, user, lid):      # 1-Dec: zone with fixed approvers
                continue
            if lid not in pl:
                pl[lid] = pools(cur, lid)
            # 11-Dec: shift in-charges; the section in-charges after FORWARD_DAYS
            incs = pick(pl[lid], r["sent_at"], None if r["status"] == "SENT" else r["approved_at"])
            if approver and uid not in {i["id"] for i in incs} and int(r["approved_id"] or 0) != uid:
                continue                                         # an in-charge sees only the sheets it approves
            item = {"line_id": lid, "line_name": r["line_name"], "zone": r["zone_name"],
                    "date": r["prod_date"].isoformat(), "shift": r["shift"], "sent_at": _iso(r["sent_at"]),
                    "prepared_by": nm(r["prepared_id"]), "incharges": [i["name"] for i in incs],
                    "forwarded": bool(pl[lid][0]) and forwarded(r["sent_at"])}
            if r["status"] == "SENT":
                item["can_approve"] = _may_approve(user, incs)
                waiting.append(item)
            else:
                item.update(approved_by=nm(r["approved_id"]), approved_at=_iso(r["approved_at"]))
                approved.append(item)
        conn.rollback()
    approved.sort(key=lambda x: x.get("approved_at") or "", reverse=True)
    return {"waiting": waiting, "approved": approved, "days": days,
            "can_approve": role in APPROVE_ROLES, "scope": "all" if lines is None else "lines"}


def copy_view(line_id: int, d: date, shift: str):
    """The approval as the saved history copy shows it (no actions), or None
    before the go-live (the copy then has no approval part at all)."""
    if d < START:
        return None
    with get_conn() as conn:
        cur = dict_cursor(conn)
        out = view(cur, line_id, d, shift, None)
        conn.rollback()
    return out


# ── 2026-12-18: the admin deletes the CHECKED BY sign ─────────────────────
@router.delete("/sign")
def delete_sign(line_id: int = Query(...), date_: str = Query(..., alias="date"), shift: str = Query(...),
                user=Depends(get_current_user)):
    """Operator: "Admin ko sign delete karne ka right dede".  The admin login only; HTTP DELETE = the delete password
    is asked (delete_guard).  The CHECKED BY sign (approved on Awaiting Approval / ✓ Approve in the box / drawn in
    the box) comes off; the sheet is back where it was before: an approved one SENT again (Awaiting Approval, no new
    notification); one signed in the box its status before the sign (OPEN / SENT / REJECTED).  The approval row and the
    drawn sign are kept in mes_deleted_items; the saved copy is rebuilt."""
    if (user or {}).get("role") != "admin":
        raise HTTPException(403, "Only the admin can delete a sign")
    from routers import delete_guard as dg
    d, sh = _parse(date_), _shift_ok(shift)
    by = _who(user)
    now = datetime.now()
    with get_conn() as conn:
        cur = dict_cursor(conn)
        _ensure(cur)
        _ensure_sign(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        r = _row(cur, line_id, d, sh, lock=True)
        if not r or r["status"] not in DONE:
            raise HTTPException(404, "There is no CHECKED BY sign on this sheet")
        was = r["status"]
        cur.execute("""SELECT * FROM mes_peff_direct_sign WHERE line_id = %s AND prod_date = %s AND shift = %s""",
                    (line_id, d, sh))
        ds = cur.fetchone()
        if was == "APPROVED":
            back = "SENT"
        else:
            cur.execute("""SELECT detail->>'was' AS was FROM mes_peff_approval_log
                            WHERE line_id = %s AND prod_date = %s AND shift = %s AND action = 'signed'
                            ORDER BY at DESC LIMIT 1""", (line_id, d, sh))
            lg = cur.fetchone()
            back = lg["was"] if lg and lg["was"] in SIGN_OPEN else ("SENT" if r.get("sent_at") else "OPEN")
        dg.trash(cur, "peff-sign", {"line_id": line_id, "date": d.isoformat(), "shift": sh},
                 {"approval": r, "sign": dict(ds) if ds else None}, by, False)
        cur.execute("""UPDATE mes_peff_approval SET status = %s, approved_id = NULL, approved_at = NULL, updated_at = %s
                        WHERE line_id = %s AND prod_date = %s AND shift = %s""", (back, now, line_id, d, sh))
        cur.execute("DELETE FROM mes_peff_direct_sign WHERE line_id = %s AND prod_date = %s AND shift = %s",
                    (line_id, d, sh))
        _log(cur, line_id, d, sh, "unsigned", {"was": was, "back_to": back, "approved_id": r.get("approved_id"),
                                               "approved_at": r.get("approved_at"), "drawn": bool(ds)}, by)
        conn.commit()
        out = view(cur, line_id, d, sh, user)
        conn.rollback()
    print(f"[PEFF-APPR] line {line_id} {d} {sh}: CHECKED BY sign DELETED by {by} ({was} -> {back})", flush=True)
    _refresh_copy(line_id, d, sh)
    return out

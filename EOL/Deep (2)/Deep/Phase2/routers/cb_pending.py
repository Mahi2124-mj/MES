"""
routers/cb_pending.py — Supervisor dashboard → "Pending Tasks"  (2026-11-19)
==========================================================================
Operator: "supervisor dashboard me Pending Task ka ek button … control board wale
agar koi bhi task pending hai wo usme list ho jaaye … category wise tile … zone /
line filter … jis line ka dashboard open hai usi se related".

One read-only list of everything still open on the Control Board side, per line:

  4m      4M Change Control Sheet   red circles of today's production day still
                                    missing Product / Action / Quality Result / Status
  ops     Operator Visualization    the line ran today but today's column is empty
  cin     Change Information Note   Part A to fill / to submit, or Quality feedback;
                                    (24-Nov) OK / NG qty of each monitoring day (7
                                    after ●, 3 after a direct □), the closing part to
                                    send, Quality to close (termination date);
                                    (14-Dec) an other-line note's one row + closing part too
  slip    Breakdown Slip            production half not filled (locked ones flagged)
  retro   Retro Check               closed slip: production to fill / Quality to sign
  rejected  Rejected · to correct   (2026-11-28) a sheet an approver rejected with a reason and
                                    sent back: Hourly Sheet, a Control Board sheet's week, Retro
                                    check, Change Information Note — opened, corrected and sent
                                    again from here (operator: "jo reject sheet wapas aayegi unko
                                    pending task wale button me daal de"; the zone panels never get
                                    Awaiting Approval: they are the initiators)

2026-12-03 (operator): a task waiting for Quality or an in-charge (CIN approval / closing, Retro
check sign / approve / send) shows only on the logins that must act on it (_for_user), not on the
zone panels (rc, ss, sa, lp, ywd) that filled and sent it.  Admin sees everything.

It reads the same tables and rules as the sheets themselves; the Admin "Alarm
Permission" switches (alarms / close blocks) do not hide anything here.  Today =
the line's production day (08:30 → 08:30).  Lines follow the login's scope
(/api/lines).

GET /api/control-board/pending-tasks?line_id=&zone_id=
"""
from datetime import date, datetime, timedelta
from typing import Optional

import psycopg2.extras
from fastapi import APIRouter, Depends, Query

from auth import get_current_user
from database import get_conn, dict_cursor

router = APIRouter(prefix="/api/control-board", tags=["control-board"])

CATS = (("rejected", "Rejected · to correct"), ("4m", "4M Change Control"), ("ops", "Operator Visualization"),
        ("cin", "Change Information Note"), ("slip", "Breakdown Slip"), ("retro", "Retro Check"))
# 2026-11-28: a weekly sign doc → its Control Board sheet (?sheet=)
CB_SHEET = {"track-record": "track-sheet", "track-record-inr": "track-sheet", "operator": "operator-visual", "4m": "4m-change",
            "defect-std": "defect-recording", "defect-rec": "defect-recording", "5s-daily": "5s-daily",
            "swct-monitor": "std-work-monitor"}
CIN_DAYS = 30
# the 4M sheet's row names
PARAM_TXT = {"MAN": "Man", "MATERIAL": "Material", "MACHINE": "Machine", "METHOD": "Method",
             "TOOL_BREAKAGE": "Tool breakage / M/C B/D", "POWER_FAILURE": "Power failure / air pressure low",
             "UNPLANNED_LEAVE": "Operator on unplanned leave"}


def _dmy(d) -> str:
    return d.strftime("%d-%m") if isinstance(d, (date, datetime)) else str(d or "")[8:10] + "-" + str(d or "")[5:7]


def _item(cat, line, d, shift, title, detail, who, link, state="todo", ref=None, since=None) -> dict:
    return {"cat": cat, "line_id": line["id"], "line_name": line.get("line_name"), "zone_id": line.get("zone_id"),
            "zone_name": line.get("zone_name"), "date": str(d) if d else None, "shift": shift, "title": title,
            "detail": detail, "who": who, "link": link, "state": state, "ref": ref, "since": since}


def _four_m(cur, lines, today_of, errs) -> list:
    from routers import control_board_4m as m4
    out = []
    try:
        m4._ensure(cur)
    except Exception as e:
        errs.append(f"4M: {str(e)[:100]}")
        return out
    for L in lines:
        d = today_of(L["id"])
        try:
            rows = m4._rows(cur, L["id"], d, d)
        except Exception as e:
            cur.connection.rollback()
            errs.append(f"4M {L.get('line_name')}: {str(e)[:80]}")
            continue
        for r in rows:
            miss = m4._missing(r)
            if not miss:
                continue
            what = (r.get("change_text") or "").strip()
            sl = r.get("slip") or {}
            title = PARAM_TXT.get(r.get("param"), r.get("param") or "4M") + (
                f" · slip #{sl.get('id') or sl.get('no')}" if sl and (sl.get("id") or sl.get("no")) else "") + (
                f" · {what[:70]}" if what else "")
            out.append(_item("4m", L, r.get("mark_date") or d, r.get("shift_name"), title,
                             "Fill: " + ", ".join(miss), "Supervisor", "/control-board?sheet=4m-change",
                             ref=r.get("slip_key") or None))
    return out


def _ops(cur, lines, today_of, errs) -> list:
    from routers import control_board_4m as m4
    out = []
    for L in lines:
        d = today_of(L["id"])
        try:
            ran = [sh for sh in ("A", "B") if m4._line_ran(cur, L["id"], d, sh)]
            if ran and not m4._ops_day_filled(cur, L["id"], d):
                out.append(_item("ops", L, d, "/".join(ran), f"Operator status for {_dmy(d)} not filled",
                                 f"The line ran in shift {' and '.join(ran)}; mark today's column for every operator.",
                                 "Line leader", "/control-board?sheet=operator-visual"))
        except Exception as e:
            cur.connection.rollback()
            errs.append(f"Operator sheet {L.get('line_name')}: {str(e)[:80]}")
    return out


def _cin(cur, lines, errs) -> list:
    from routers import control_board_cin as c
    out, by_id = [], {L["id"]: L for L in lines}
    try:
        c.ensure(cur)
        cur.execute("""SELECT c.*, l.line_name, z.zone_name FROM mes_cb_cin c
                         JOIN mes_lines l ON l.id = c.line_id LEFT JOIN mes_zones z ON z.id = l.zone_id
                        WHERE c.line_id = ANY(%s) AND c.mark_date >= %s AND (c.active OR c.source <> 'AUTO')
                        ORDER BY c.mark_date DESC, c.id DESC""",
                    (list(by_id), date.today() - timedelta(days=CIN_DAYS)))
        for r in cur.fetchall():
            r = dict(r)
            s = c.summary(r)
            L = by_id.get(r["line_id"])
            if not L:
                continue
            who_txt = f" · {s['who']}" if s.get("who") else ""
            link = f"/change-info-note?id={r['id']}"
            rj = s.get("rejected")                   # 2026-11-28: Quality rejected it — the Rejected tile
            if rj:
                out.append(_item("rejected", L, r["mark_date"], r.get("shift_name"),
                                 f"Change Information Note {s['no']}{who_txt}",
                                 f"Rejected by {str(rj.get('by') or 'Quality').upper()}: {rj.get('reason')} — correct "
                                 + ("Part A, then press Submit to Quality" if rj.get("stage") == "a"
                                    else "the closing part, then press Send to Quality"),
                                 "Line leader", link, ref=f"cin:{r['id']}"))
                continue
            if s["status"] in ("A_PENDING", "QA_PENDING"):
                if s["status"] == "A_PENDING":
                    detail = ("Fill Part A: " + ", ".join(s["missing_a"])) if s["missing_a"] else "Part A filled: press Submit to Quality"
                    who = "Line leader"
                else:
                    detail = "Quality approval: check Part B, then press \u2713 Approve"   # 2026-11-26
                    who = "Quality"
                out.append(_item("cin", L, r["mark_date"], r.get("shift_name"), f"{s['no']}{who_txt}", detail, who,
                                 link, ref=r["id"]))
            if s["status"] == "END_PENDING":
                out.append(_item("cin", L, r["mark_date"], r.get("shift_name"), f"{s['no']}{who_txt}",
                                 f"Sent for closing{(' by ' + s['end_by']) if s.get('end_by') else ''}: "
                                 "write the comments, then Approve & Close", "Quality", link, ref=f"{r['id']}:end"))
            # 2026-11-24 (operator): the date-wise OK / NG qty of every monitoring day
            # (after ● the training days of the process — 2026-12-14 —, 3 after a direct □) and then the closing part
            if not (r.get("source") == "AUTO" and r.get("active")) or r.get("end_at") \
                    or s["status"] in ("CLOSED", "CANCELLED", "NOT_REQUIRED"):
                continue
            n = c.span_of(r)
            # 2026-12-14 (operator): "Pending Tasks me bhi other line CIN add kar de" — a note of an operator from
            # another line / zone (no monitoring days) lists its one row and then its closing part too, from
            # CIN_START (as the CIN pop-up's reminders); the ● / □ notes from SPAN_FROM, as before
            since = c.SPAN_FROM if c.marked(r) else c.CIN_START
            rows = c.mes_rows(cur, r)
            todo = [o for o in rows if o["date"] >= since and not (o["ok"] and o["ng"])
                    and c._shift_started(cur, r["line_id"], o["date"], o.get("shift"))]
            for o in todo:
                out.append(_item("cin", L, o["date"], o.get("shift"), f"{s['no']}{who_txt}",
                                 f"Fill OK / NG qty for {_dmy(o['date'])}" + (f" ({o['shift']})" if o.get("shift") else "")
                                 + (f" · day {o['day']} of {n}" if n > 1 else "") + " (date-wise table)",
                                 "Line leader", link, ref=f"{r['id']}:q{o['i']}"))
            # 2026-11-26: after Quality's approval; the sums / end batch code are worked out
            if r.get("part_b_at") and c.span_ready(r) and rows and rows[-1]["date"] >= since \
                    and all(o["ok"] and o["ng"] for o in rows):
                miss = c.missing_end(cur, r, rows)
                out.append(_item("cin", L, rows[-1]["date"], rows[-1].get("shift"), f"{s['no']}{who_txt}",
                                 ("Fill " + ", ".join(miss) + ", then " if miss else "Closing part filled: ")
                                 + "press Send to Quality", "Line leader", link, ref=f"{r['id']}:close"))
    except Exception as e:
        cur.connection.rollback()
        errs.append(f"CIN: {str(e)[:100]}")
    return out


def _slips(cur, lines, user, errs) -> list:
    out = []
    try:
        from routers import prod_breakdown_slips as p
        aliases = p._line_aliases(cur)
        by_id = {L["id"]: L for L in lines}
        unl = p._unlocked_ids(cur)
        cache = {}
        with p._maint_conn() as mc:
            mcur = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            for src, tbl in p.SRC_TABLES.items():
                mcur.execute(f"""SELECT id, zone, line, machine_no, machine_name, shift, slip_date,
                                        bd_start_date, bd_start_time, created_at
                                   FROM {tbl} WHERE COALESCE(prod_stage,'PENDING_MAINTENANCE') = 'PENDING_PRODUCTION'""")
                for r in mcur.fetchall():
                    lid = aliases.get(p._norm(r.get("line")))
                    L = by_id.get(lid)
                    if not L:
                        continue
                    d = dict(r); d["src"] = src
                    p._lock_fields(d, p._fill_deadline(cur, d, cache), user, unl)
                    mach = d.get("machine_no") or d.get("machine_name")
                    out.append(_item("slip", L, d.get("slip_date") or d.get("bd_start_date"), d.get("shift"),
                                     f"Slip #{d['id']}" + (f" · {mach}" if mach else ""),
                                     ("Locked: the fill window closed" if d.get("locked")
                                      else "Fill the production half (leader, operator, category, problem)")
                                     + f" · B/D {str(d.get('bd_start_time') or '')[:5]}",
                                     "Production", "/prod-breakdown-slip",
                                     state="locked" if d.get("locked") else "todo", ref=f"{src}:{d['id']}",
                                     since=str(d.get("created_at") or "")[:16] or None))
    except Exception as e:
        cur.connection.rollback()
        errs.append(f"Breakdown slips: {str(e)[:100]}")
    return out


def _retro(cur, lines, errs) -> list:
    out = []
    try:
        from routers import bd_retro as br
        from routers import prod_breakdown_slips as p
        from routers.breakdown_history import MAINT_TABLES
        aliases = p._line_aliases(cur)
        by_id = {L["id"]: L for L in lines}
        slips = []
        with p._maint_conn() as mc:
            mcur = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            for src, (table, dept, is_auto) in MAINT_TABLES.items():
                import maint_compat           # 25-Nov-2026: manual slips lost line / machine_name
                mcur.execute(f"""SELECT id, line, machine_no, machine_name, shift, slip_date, bd_start_date
                                   FROM {maint_compat.src(mc, table)} WHERE COALESCE(bd_start_date, slip_date) >= %s
                                   {"AND prod_stage = 'COMPLETED'" if is_auto else ""}""", (br.RETRO_FROM,))
                for r in mcur.fetchall():
                    L = by_id.get(aliases.get(p._norm(r.get("line"))))
                    if L:
                        slips.append((src, dict(r), L))
        if not slips:
            return out
        br._ensure(cur)
        # only these columns: Pending Tasks is polled every minute by every Supervisor wall
        cur.execute(f"""SELECT src, slip_id, status, return_note{', return_by' if br._ret_cols else ''}
                          FROM {br.TABLE} WHERE (src, slip_id) IN %s""",
                    (tuple((s, r["id"]) for s, r, _ in slips),))
        rows = {(x["src"], x["slip_id"]): x for x in cur.fetchall()}
        st = {k: x["status"] for k, x in rows.items()}
        for src, r, L in slips:
            s = st.get((src, r["id"])) or "pending"
            if s == "signed":
                continue
            if s == "returned":                          # 2026-11-28: rejected — the Rejected tile
                x = rows.get((src, r["id"])) or {}
                mach = r.get("machine_no") or r.get("machine_name")
                out.append(_item("rejected", L, r.get("bd_start_date") or r.get("slip_date"), r.get("shift"),
                                 f"Retro check · slip #{r['id']}" + (f" · {mach}" if mach else ""),
                                 f"Rejected by {str(x.get('return_by') or 'Quality').upper()}: {x.get('return_note') or ''}"
                                 " — correct it, ✍ Sign and Send to In-charge again", "Production",
                                 f"/prod-breakdown-slip?tab=retro&slip={src}:{r['id']}", ref=f"retro:{src}:{r['id']}"))
                continue
            quality = s == "submitted"
            inch = s in ("incharge", "approved")          # 25-Nov: in-charge step
            mach = r.get("machine_no") or r.get("machine_name")
            out.append(_item("retro", L, r.get("bd_start_date") or r.get("slip_date"), r.get("shift"),
                             f"Slip #{r['id']}" + (f" · {mach}" if mach else ""),
                             "Quality to sign the retro check" if quality
                             else "In-charge to approve the retro check" if s == "incharge"
                             else "In-charge to send the approved retro check to Quality" if s == "approved"
                             else ("Sent back by Quality: correct, sign and send to the in-charge again" if s == "returned"
                                   else "Fill the retro check (back side of the slip), sign and send to the in-charge"),
                             "Quality" if quality else "In-charge" if inch else "Production",
                             "/awaiting-approval" if inch else "/prod-breakdown-slip?tab=retro",
                             ref=f"{src}:{r['id']}"))
    except Exception as e:
        cur.connection.rollback()
        errs.append(f"Retro check: {str(e)[:100]}")
    return out


def _rejected(cur, lines, errs) -> list:
    """2026-11-28: Hourly Sheets and Control Board weeks rejected by their approver (with the reason),
    waiting for the line to correct them and send them again."""
    out, by_id = [], {L["id"]: L for L in lines}
    for what, fn in (("Hourly Sheet", _rej_hourly), ("weekly sheets", _rej_weekly)):
        try:
            cur.execute("SAVEPOINT pt_rej")
            out += fn(cur, by_id)
            cur.execute("RELEASE SAVEPOINT pt_rej")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT pt_rej")
            errs.append(f"Rejected {what}: {str(e)[:100]}")
    return out


def _name_of(cur, uid) -> str:
    if not uid:
        return "—"
    cur.execute("SELECT username FROM mes_admin WHERE id = %s", (uid,))
    r = cur.fetchone()
    return str((r or {}).get("username") or f"user {uid}").upper()


def _rej_hourly(cur, by_id) -> list:
    cur.execute("SELECT to_regclass('mes_peff_approval') IS NOT NULL AS t")
    if not (cur.fetchone() or {}).get("t"):
        return []
    cur.execute("""SELECT * FROM mes_peff_approval WHERE status = 'REJECTED' AND line_id = ANY(%s)
                    ORDER BY prod_date DESC, shift DESC""", (list(by_id),))
    out = []
    for r in cur.fetchall():
        L = by_id[int(r["line_id"])]
        d, sh = r["prod_date"], r["shift"]
        out.append(_item("rejected", L, d, sh, f"Hourly Sheet · {d:%d-%m-%Y} shift {sh}",
                         f"Rejected by {_name_of(cur, r.get('rejected_id'))}: {r.get('reject_reason') or ''}"
                         " — correct the typed entries, then press ↻ Send again (beside CHECKED BY)",
                         "Line leader", f"/peff-sheet?line_id={L['id']}&date={d.isoformat()}&shift={sh}",
                         ref=f"hourly:{L['id']}:{d}:{sh}"))
    return out


def _rej_weekly(cur, by_id) -> list:
    cur.execute("SELECT to_regclass('mes_cb_week_approval') IS NOT NULL AS t")
    if not (cur.fetchone() or {}).get("t"):
        return []
    from routers.cb_approval import DOCS
    cur.execute("""SELECT * FROM mes_cb_week_approval WHERE status = 'REJECTED' AND line_id = ANY(%s)
                    ORDER BY to_date DESC""", (list(by_id),))
    out = []
    for r in cur.fetchall():
        L = by_id[int(r["line_id"])]
        a, b = r["from_date"], r["to_date"]
        label = DOCS.get(r["doc"], {}).get("label", r["doc"])
        out.append(_item("rejected", L, a, None, f"{label} · week {r['week']} ({a:%d-%m} – {b:%d-%m})",
                         f"Rejected by {_name_of(cur, r.get('rejected_id'))}: {r.get('reject_reason') or ''}"
                         " — that week's boxes are open again; correct them, then press ↻ Send week "
                         f"{r['week']} again (sheet header)", "Line leader",
                         f"/control-board?sheet={CB_SHEET.get(r['doc'], '')}&line={L['id']}&date={a.isoformat()}"
                         + ("&part=INR" if r["doc"] == "track-record-inr" else ""),
                         ref=f"week:{r['doc']}:{L['id']}:{r['month']}:{r['week']}"))
    return out


def _for_user(cur, user, items: list, errs: list) -> list:
    """2026-12-03 (operator: "jiske pas approval ke liye gaye hai unki id pe show hone chahiye"): a task
    waiting for Quality or an in-charge shows only on the logins that act on it, never on the zone
    panels that sent it.  Quality: a Change Information Note = Part B users (control_board_cin.can_b),
    a Retro check = the quality_incharge logins (bd_retro.SIGN_ROLES).  In-charge = the line's approvers
    (peff_approval._incharges, zone-fixed approvers included).  Admin / plant head see everything; every
    other task is unchanged."""
    if (user or {}).get("role") in ("admin", "plant_head"):
        return items
    if not any(it.get("who") in ("Quality", "In-charge") for it in items):
        return items
    role = (user or {}).get("role")
    q_cin, inc, out = None, {}, []
    try:
        cur.execute("SAVEPOINT pt_who")
        for it in items:
            w = it.get("who")
            if w == "Quality":
                if it.get("cat") == "retro":
                    from routers.bd_retro import SIGN_ROLES
                    if role not in SIGN_ROLES:
                        continue
                else:
                    if q_cin is None:
                        from routers.control_board_cin import can_b
                        q_cin = bool(can_b(cur, user))
                    if not q_cin:
                        continue
            elif w == "In-charge":
                from routers import peff_approval as pa
                lid = it.get("line_id")
                if lid not in inc:
                    inc[lid] = pa._may_approve(user, pa._incharges(cur, lid))
                if not inc[lid]:
                    continue
            out.append(it)
        cur.execute("RELEASE SAVEPOINT pt_who")
        return out
    except Exception as e:                       # never show a panel someone else's approvals
        cur.execute("ROLLBACK TO SAVEPOINT pt_who")
        errs.append(f"Task owners: {str(e)[:100]}")
        return [it for it in items if it.get("who") not in ("Quality", "In-charge")]


@router.get("/pending-tasks")
def pending_tasks(line_id: Optional[int] = Query(None), zone_id: Optional[int] = Query(None),
                  user=Depends(get_current_user)):
    from routers.lines import list_lines
    from routers.control_board_cin import _prod_today
    scoped = [l for l in (list_lines(plant_id=None, user=user) or []) if l.get("is_active") is not False]
    opts = [{"id": l["id"], "line_name": l.get("line_name"), "zone_id": l.get("zone_id"),
             "zone_name": l.get("zone_name")} for l in scoped]
    lines = [l for l in opts if (line_id is None or l["id"] == line_id)
             and (zone_id is None or l.get("zone_id") == zone_id)]
    errs, items = [], []
    if lines:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '20s'")
            days = {}

            def today_of(lid):
                if lid not in days:
                    days[lid] = _prod_today(cur, lid)
                return days[lid]
            items += _four_m(cur, lines, today_of, errs)
            items += _ops(cur, lines, today_of, errs)
            items += _cin(cur, lines, errs)
            items += _slips(cur, lines, user, errs)
            items += _retro(cur, lines, errs)
            items += _rejected(cur, lines, errs)                 # 2026-11-28
            items = _for_user(cur, user, items, errs)            # 2026-12-03: approvals → the approver only
            conn.rollback()
    counts = {k: 0 for k, _ in CATS}
    for it in items:
        counts[it["cat"]] = counts.get(it["cat"], 0) + 1
    order = {k: i for i, (k, _) in enumerate(CATS)}           # the tiles' order
    items.sort(key=lambda x: (order.get(x["cat"], 9), x["line_name"] or "", str(x["date"] or ""), x["title"]))
    return {"categories": [{"key": k, "label": lab, "count": counts.get(k, 0)} for k, lab in CATS],
            "items": items, "total": len(items), "lines": opts,
            "zones": sorted({(l["zone_id"], l["zone_name"]) for l in opts if l.get("zone_id")}, key=lambda z: str(z[1])),
            "errors": errs, "generated_at": datetime.now().isoformat(timespec="seconds")}

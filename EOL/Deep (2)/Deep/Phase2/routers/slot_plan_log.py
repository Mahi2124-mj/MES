"""routers/slot_plan_log.py — dated hourly-slot plans (22-Dec-2026).

Operator (on the line's Hourly Slots tab): a slot's plan changed today must not change what an OLD date's Hourly
Monitoring Sheet shows ("puri date ki open karu toh old data ke according show ho").  The sheet (and the Management
dashboard's Hourly button, the same sheet) read the PLAN row straight from mes_hourly_slots, so a change rewrote
every old sheet.  The shift's own dashboard row (hour_*_plan) cannot be used instead: the collector stores its own
time-based plan there (on Recliner / Loop Pipe lines every hour differs from the slot plan).

So every save of the slots logs each slot whose plan changed: old plan, new plan, when, who.  The plan of an hour
= the plan in force when that hour ENDED: the old plan of the first change made after the hour's end, else the
slot's current plan.  Dates before the first logged change show the current plans, exactly as before.
Writers: routers/config.py save_slots (line Hourly Slots tab), routers/zones.py set_zone_slots (zone-wide).
Reader: routers/peff.py (Hourly Monitoring Sheet data)."""
from datetime import datetime
from zoneinfo import ZoneInfo

from ddl_once import once

IST = ZoneInfo("Asia/Kolkata")
TABLE = "mes_hourly_slot_plan_log"


@once
def _ensure(cur) -> None:
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                      id          BIGSERIAL PRIMARY KEY,
                      line_id     INTEGER      NOT NULL,
                      shift_name  VARCHAR(10)  NOT NULL,
                      slot_label  VARCHAR(100) NOT NULL,
                      old_plan    INTEGER,
                      new_plan    INTEGER,
                      changed_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
                      changed_by  TEXT)""")
    cur.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_line_shift_at ON {TABLE} (line_id, shift_name, changed_at)")


def snapshot(cur, line_id: int) -> dict:
    """{(shift_name, slot_label): plan_pieces} of a line's slots now (call before the save)."""
    cur.execute("SELECT shift_name, slot_label, plan_pieces FROM mes_hourly_slots WHERE line_id = %s", (line_id,))
    out = {}
    for r in cur.fetchall():
        sh, lab, p = (r["shift_name"], r["slot_label"], r["plan_pieces"]) if isinstance(r, dict) else r
        out[(str(sh), str(lab))] = None if p is None else int(p)
    return out


def record(cur, line_id: int, before: dict, after: dict, user=None) -> int:
    """Log every slot whose plan differs between `before` and `after` (added: old None, removed: new None).
    Runs in the save's own transaction, so a failed save logs nothing.  Returns the number of rows logged."""
    keys = [k for k in set(before) | set(after) if before.get(k) != after.get(k)]
    if not keys:
        return 0
    _ensure(cur)
    who = (user or {}).get("username") if isinstance(user, dict) else None
    for sh, lab in sorted(keys):
        cur.execute(f"INSERT INTO {TABLE} (line_id, shift_name, slot_label, old_plan, new_plan, changed_by) "
                    f"VALUES (%s, %s, %s, %s, %s, %s)", (line_id, sh, lab, before.get((sh, lab)), after.get((sh, lab)), who))
    return len(keys)


def _aware(t: datetime) -> datetime:
    return t.replace(tzinfo=IST) if t.tzinfo is None else t


def _log_rows(cur, line_id: int, shift: str, after: datetime) -> list:
    """[(slot_label, old_plan, changed_at)] of the line / shift's plan changes after `after`, oldest first;
    [] while no change was ever logged (table not there yet)."""
    cur.execute("SELECT to_regclass(%s) AS t", (TABLE,))
    r = cur.fetchone()
    if not (r["t"] if isinstance(r, dict) else r[0]):
        return []
    cur.execute(f"SELECT slot_label, old_plan, changed_at FROM {TABLE} "
                f"WHERE line_id = %s AND shift_name = %s AND changed_at > %s ORDER BY changed_at, id",
                (line_id, shift, after))
    return [(x["slot_label"], x["old_plan"], x["changed_at"]) if isinstance(x, dict) else tuple(x) for x in cur.fetchall()]


def plans_in_force(cur, line_id: int, shift: str, slots: list, ends: list) -> list:
    """Each slot's plan as it was when that hour ended (`ends[i]`, the hour's end datetime).  Returns a list of
    plans in slot order; a slot without a later change (or added later) keeps its current plan_pieces."""
    cur_plans = [s.get("plan_pieces") for s in slots]
    if not slots or not ends or all(e is None for e in ends):
        return cur_plans
    first = min(_aware(e) for e in ends if e is not None)
    log = _log_rows(cur, line_id, shift, first)
    if not log:
        return cur_plans
    out = []
    for s, end, p in zip(slots, ends, cur_plans):
        if end is None:
            out.append(p); continue
        e = _aware(end)
        hit = next((old for lab, old, at in log if lab == s.get("slot_label") and at > e), "none")
        out.append(p if hit == "none" or hit is None else hit)
    return out

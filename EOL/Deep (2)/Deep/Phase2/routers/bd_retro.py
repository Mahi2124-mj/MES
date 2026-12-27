"""
routers/bd_retro.py  —  RETROACTIVE CHECK (back side of the breakdown slip)
==========================================================================
2026-11-19, operator: the "VERIFICATION REPORT AFTER UNEXPECTED 4 M CHANGE
(RETROACTIVE CHECK)" sheet is the back side of the breakdown slip.  When
maintenance / tool room have filled and CLOSED a slip, its retro opens for
production; production fills it and sends it to Quality; once Quality signs,
it is saved with that slip, and the slip's PDF (Historical → Breakdown
History, ⬇ Download PDF) carries it as page 2.

The slips live in maintenance_db (Maintenance_DX) and are only READ here.
The retro itself is stored in the MES DB:

    mes_bd_retro       one row per slip (src, slip_id): the sheet as JSON,
                       status, who filled / signed and when
    mes_bd_retro_log   every save / submit / sign / return (with the data)

Status:  (no row) / draft  → production to fill
         returned          → Quality sent it back, production to correct
         submitted         → waiting for Quality's sign
         signed            → done, read-only

Which slips need one: every CLOSED slip (auto Maintenance / Tool Room slips
at prod_stage COMPLETED, and manual 9965 slips, which are closed when made)
whose breakdown date is on or after RETRO_FROM (go-live, env BD_RETRO_FROM).

2026-11-25, operator: the "SPEC. (PROCESS & PRODUCT)" rows are filled from
Admin → Standard Data → Retro for the slip's machine number ("PARAMETER :
SPECIFICATION", capitals, first ROWS parameters) and are read-only like the
other fields that come from the slip.  The sheet remembers them (data.auto_specs)
when it is first saved, so a later change in Standard Data never alters a sheet
that production has already started; a sheet not saved yet shows the current list.

2026-11-25, operator (later): the sheet goes through the line's in-charge first —
production fills every SPEC row's six OBSERVATION (CHANGE) boxes, picks OK / NG
in RESULT CONFIRMATION STATUS (Before + After), taps ✍ Sign (the Shift
Allocation line leader's sign goes in INSPECTED BY), then Send to In-charge.
The line's shift / section in-charges (as the Hourly Sheet) get it on Awaiting
Approval with an app notification; the first ✓ Approve puts their sign in
APPROVED BY, and an in-charge then sends it to Quality.  Quality signs or sends
it back as before (a send-back clears both signs: sign and approve again).
Status:  draft / returned → incharge → approved → submitted → signed.

GET  /api/bd-retro/list?state=production|incharge|quality|done|all
GET  /api/bd-retro/one?src=&id=         slip + retro (or the prefilled blank)
PUT  /api/bd-retro/one?src=&id=         production saves (draft)
POST /api/bd-retro/leader-sign?src=&id= production: the line leader's sign in INSPECTED BY
POST /api/bd-retro/to-incharge?src=&id= production sends it to the line's in-charges
POST /api/bd-retro/approve?src=&id=     an in-charge approves (sign in APPROVED BY)
POST /api/bd-retro/to-quality?src=&id=  an in-charge sends the approved sheet to Quality
GET  /api/bd-retro/pending-incharge     Awaiting Approval: sheets with / approved by the in-charges
POST /api/bd-retro/submit?src=&id=      (old "Send to Quality" by production: refused since 25-Nov)
POST /api/bd-retro/sign?src=&id=        Quality signs (locks it)
POST /api/bd-retro/return?src=&id=      Quality sends it back with a note
POST /api/bd-retro/reject?src=&id=      the in-charge rejects it with a reason (2026-11-28)

2026-11-28 (operator): "Jis bhi sheet pe approval ka button hai uspe reject ka bhi button de de and
jab user reject kare toh reason input kare … reject hone ke baad us user ke pas wapas chali jayegi
jahaan se aayi thi fir wo correction karke again approval ke liye send karega".  The in-charge's
✕ Reject (status incharge) sends the sheet back to production exactly like Quality's send-back:
status returned with the reason, both signs cleared, production corrects → ✍ Sign → Send to
In-charge again.  Both notify the production login that sent it (and the leader who signed);
who rejected and when are kept (return_by / return_at).
"""
import json
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional

import psycopg2.extras
import maint_compat              # 25-Nov-2026: maintenance_db schema change -> old column names via maint_compat.src()
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from database import get_conn, dict_cursor
from sheet_names import sheet_name, stamp_name   # 18-Dec: a person's name on a sheet, not the login's code
from routers.andon import _maint_conn, _user_line_scope
from routers.breakdown_history import MAINT_TABLES, _in_scope, _load_slip, _s, _stage_label

router = APIRouter(prefix="/api/bd-retro", tags=["bd-retro"])

RETRO_FROM = os.getenv("BD_RETRO_FROM", "2026-11-19")
TABLE = os.getenv("BD_RETRO_TABLE", "mes_bd_retro")          # the test copy uses its own table
LOG_TABLE = TABLE + "_log"
ROWS = 11                         # S.N. 1-11 (19-Nov evening: the sheet's blank first row is S.N. 1)
MAX_TEXT = 400

# who may do what (admin / plant_head: everything)
FILL_ROLES = {"production", "section_incharge", "production_incharge", "shift_incharge",
              "leader", "operator"}
SIGN_ROLES = {"quality_incharge"}         # 19-Nov operator: Quality incharge only
DONE_DAYS = 60                    # the "Signed" list goes back this far
INCHARGE, APPROVED = "incharge", "approved"   # 25-Nov: with the in-charge / approved, not yet with Quality
OK_NG = ("OK", "NG")

# 2026-11-28 (operator): "jin parameter ke spec numeric values me hai jaise air pressure: 0.4-0.45 MPa
# BEFORE UNEXPECTED CHANGE me by default - rahega aur baki parameter ke ok,ng ka pop-up de de".
# A SPEC row whose specification is a measured value (a number with a unit, a range or a tolerance:
# "0.4 ~ 0.45 MPA", "34.8 ± 0.5", "10 L/MIN. - MIN.") opens with "-" in its three BEFORE UNEXPECTED
# CHANGE boxes; the other rows (visual checks: "NO MIXING, NO CRACK …", "OK", a GO / NO GO gauge)
# are picked OK / NG on the sheet in BEFORE and AFTER (RetroSheet.jsx; operator, same day: "after
# wale me bhi").  The same test is in RetroSheet.jsx (retroNumSpec): keep the two alike.
DASH = "-"
_NUM = r"[ØO]?[0-9]+(?:\.[0-9]+)?|[ØO]?\.[0-9]+"
_UNIT = (r"(?:MPA|KPA|BAR|PSI|KGF?|KG/CM|GRAMS?|GMS?|MM|CM|MTRS?|METERS?|M/MIN|L/MIN|LTRS?|LITERS?|LITRES?"
         r"|LPM|KN|N|NM|KA|AMPS?|A|V|VOLTS?|CYCLES?|SECS?|SECONDS?|MINS?|MINUTES?|MAX|MIN|°|DEG|%)")
_RX_UNIT = re.compile(r"(?:^|[^A-Z0-9])(?:" + _NUM + r")\s*" + _UNIT + r"(?![A-Z])")
_RX_RANGE = re.compile(r"(?:^|[^A-Z])[0-9]+(?:\.[0-9]+)?\s*(?:~|±|\+/-|-|–|\(|\+|TO(?![A-Z]))\s*[-+(]?\s*[ØO]?\.?[0-9]")
_RX_START = re.compile(r"^\s*(?:DIA\.?\s*|Ø\s*|//\s*\|?\s*)?[-+]?[0-9]+(?:\.[0-9]+)?(?![A-Z])")
_RX_NOGO = re.compile(r"(?:^|[^A-Z])NO[ -]?GO(?![A-Z])")


def _num_spec(spec) -> bool:
    """A measured-value SPEC ("PARAMETER : SPECIFICATION": the part after the first ':')."""
    s = _t(spec).upper()
    if ":" in s:
        s = s.split(":", 1)[1]
    s = s.strip()
    if not s or _RX_NOGO.search(s):
        return False
    return bool(_RX_UNIT.search(s) or _RX_RANGE.search(s) or _RX_START.search(s))


def _mode_key(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().upper()


def _row_modes(data: dict, sdm: Optional[dict] = None) -> list:
    """2026-12-05 (operator): per SPEC row, how its OBSERVATION boxes are filled —
    {"spec", "b": "dash"|"okng"|"number", "v": "number"|"text"|"okng", "set_b": bool} (None for an
    empty row).  Standard Data → Retro sets it per parameter (sdm, standard_data.retro_modes:
    matched on the SPEC text, else on the parameter); unset = Auto, from the SPEC (_num_spec)."""
    out = []
    for r in (data.get("rows") or []):
        spec = _mode_key((r or {}).get("spec")) if isinstance(r, dict) else ""
        if not spec:
            out.append(None)
            continue
        num = _num_spec(spec)
        m = (sdm or {}).get(spec) or (sdm or {}).get(_mode_key(spec.split(":", 1)[0])) or {}
        out.append({"spec": spec, "b": m.get("b") or ("dash" if num else "okng"),
                    "v": m.get("v") or ("number" if num else "okng"), "set_b": bool(m.get("b"))})
    return out


# 2026-12-25 (operator: "retro me jab kisi parameter ke before me dash hai usme abhi dash editable hai usko fix kar de
# usme only dash hi rahega seat slider ko chhodkar baki sab zone me karde okay slider ko as it is rhne de"): outside the
# SEAT_SLIDER zone a "-" BEFORE row keeps "-" in its three BEFORE boxes (not editable on the sheet, enforced on save);
# Seat Slider keeps "-" as a default that can be typed over.
DASH_FREE_ZONES = ("SEATSLIDER",)             # zone names, letters only


def _dash_locked(slip: dict) -> bool:
    z = re.sub(r"[^A-Z]", "", str((slip or {}).get("zone") or "").upper())
    return bool(z) and z not in DASH_FREE_ZONES


def _dash_before(data: dict, modes: Optional[list] = None, lock: bool = False) -> dict:
    """A "-" BEFORE row (a measured-value SPEC, or set in Standard Data) opens with "-" in its
    three BEFORE boxes — only when all three are empty, so nothing typed is ever changed.
    2026-12-05: a row set to OK / NG or Number in Standard Data drops three "-" left from before.
    lock (25-Dec, every zone but Seat Slider): a "-" BEFORE row is always "-", "-", "-".
    Sheets being filled only (draft / returned)."""
    if modes is None:
        modes = _row_modes(data)
    for r, m in zip(data.get("rows") or [], modes):
        if not isinstance(r, dict) or not m:
            continue
        b = r.get("b") or []
        if m["b"] == "dash" and (lock or not any(_t(x) for x in b)):
            r["b"] = [DASH, DASH, DASH]
        elif m["b"] in ("okng", "number") and m.get("set_b") and len(b) == 3 and all(_t(x) == DASH for x in b):
            r["b"] = ["", "", ""]
    return data

_ready = False
_ret_cols = False                 # 2026-11-28: return_by / return_at present (set by _ensure)


def _ensure(cur) -> None:
    global _ready, _ret_cols
    if _ready:
        return
    cur.execute("SELECT count(*) AS n FROM pg_class WHERE relname IN (%s, %s) AND relkind = 'r'",
                (TABLE, LOG_TABLE))
    if int((cur.fetchone() or {}).get("n") or 0) < 2:
        with get_conn() as c2:                      # own transaction
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                    src         VARCHAR(16) NOT NULL,
                    slip_id     INTEGER     NOT NULL,
                    status      VARCHAR(12) NOT NULL DEFAULT 'draft',
                    data        JSONB       NOT NULL DEFAULT '{{}}'::jsonb,
                    zone        TEXT,
                    line        TEXT,
                    machine_no  TEXT,
                    slip_date   DATE,
                    prod_by_id  INTEGER,
                    prod_by     VARCHAR(100),
                    prod_at     TIMESTAMPTZ,
                    qa_by_id    INTEGER,
                    qa_by       VARCHAR(100),
                    qa_name     VARCHAR(100),
                    qa_at       TIMESTAMPTZ,
                    return_note TEXT,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (src, slip_id))""")
            k.execute(f"""CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
                    id          BIGSERIAL PRIMARY KEY,
                    src         VARCHAR(16) NOT NULL,
                    slip_id     INTEGER     NOT NULL,
                    action      VARCHAR(12) NOT NULL,
                    by_id       INTEGER,
                    by_name     VARCHAR(100),
                    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
                    note        TEXT,
                    data        JSONB)""")
            k.execute(f"CREATE INDEX IF NOT EXISTS ix_{LOG_TABLE}_slip ON {LOG_TABLE} (src, slip_id, at)")
    # 2026-11-28: who sent it back (Quality or the in-charge) and when — ALTER only when missing
    cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                    WHERE table_name = %s AND column_name IN ('return_by', 'return_at')""", (TABLE,))
    if int((cur.fetchone() or {}).get("n") or 0) < 2:
        with get_conn() as c2:
            k = c2.cursor()
            k.execute("SET LOCAL lock_timeout = '3s'")
            k.execute(f"""ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS return_by VARCHAR(100),
                                              ADD COLUMN IF NOT EXISTS return_at TIMESTAMPTZ""")
    _ret_cols = True
    _ready = True


# ── who ────────────────────────────────────────────────────────────────────
def _dept(user) -> str:
    did = (user or {}).get("department_id")
    if not did:
        return ""
    with get_conn() as c:
        cur = dict_cursor(c)
        cur.execute("SELECT slug FROM mes_departments WHERE id = %s", (did,))
        r = cur.fetchone()
    return str((r or {}).get("slug") or "").lower()


def _is_admin(user) -> bool:
    return (user or {}).get("role") in ("admin", "plant_head")


def _rights(user) -> Dict[str, bool]:
    role = (user or {}).get("role")
    if role in ("admin", "plant_head"):
        return {"can_fill": True, "can_sign": True}
    dept = _dept(user) if role == "department" else ""
    # 2026-11-19 (operator): Quality's sign = the quality_incharge logins only
    return {"can_fill": role in FILL_ROLES or dept == "production",
            "can_sign": role in SIGN_ROLES}


def _who(user) -> str:
    return str((user or {}).get("username") or (user or {}).get("id") or "?")[:100]


# ── the sheet ──────────────────────────────────────────────────────────────
def _t(v, n=MAX_TEXT) -> str:
    return "" if v is None else str(v).strip()[:n]


def _T(v, n=MAX_TEXT) -> str:
    """A sheet entry: trimmed, cut to size, CAPITALS (19-Nov operator: "retro sheet me
    sab input capital letter me hona chaiye, chahe auto fill ho ya manual")."""
    return _t(v, n).upper()


def _spec_T(v, n=MAX_TEXT) -> str:
    """A SPEC row from Standard Data → Retro ("PARAMETER : Specification"): the parameter in
    CAPITALS, the specification as typed (2026-12-19, operator: "Specifications me lower case
    font bhi allow kar de" — and on the sheet too).  Everything else on the sheet stays _T."""
    s = _t(v, n)
    p, sep, rest = s.partition(":")
    return p.upper() + sep + rest if sep else s.upper()


def _keep_spec_case(rows: list, auto_specs) -> list:
    """2026-12-19: rows normalised by _norm_rows (all CAPITALS) get back the case of the
    Standard Data SPEC they hold (same text, case aside).  Typed rows stay in CAPITALS."""
    for i, sp in enumerate(auto_specs or []):
        if i < len(rows) and isinstance(rows[i], dict) and rows[i].get("spec") and rows[i]["spec"] == _T(sp):
            rows[i]["spec"] = _spec_T(sp)
    return rows


def _blank_row(sn="") -> dict:
    return {"sn": sn, "spec": "", "b": ["", "", ""], "a": ["", "", ""], "e": ["", "", ""], "remarks": ""}


def _blank_sign() -> dict:
    return {"b": "", "a": "", "e": "", "remarks": ""}


# 2026-11-19 evening (operator): what comes from the slip is NOT editable, and
# CHANGE POINT (DETAIL) = only the front side's "Action taken on problem".
# A field the slip leaves empty stays open for production to fill.
AUTO_KEYS = ("product", "line", "date", "process", "shift", "change_detail")


def _slip_variant(cur, slip: dict) -> Optional[str]:
    """2026-12-25 (operator: "jab breakdown ho toh model ke according hi parameter reflect hone chahiye retro sheet me"):
    on a line whose Retro parameters are kept per model set (standard_data.RETRO_VARIANT_LINES: SA_4W_YNC, SA_6W_YRA),
    the set of the slip's model: the slip's model text (4WAY INNER, 6 WAY OTR LH ...), else the line's MES model at the
    breakdown start, else its latest MES model.  None on every other line (one set).  Never fails the sheet."""
    try:
        from routers.standard_data import RETRO_VARIANT_LINES, retro_variant_of
    except Exception:                         # noqa: BLE001
        return None
    line = str(slip.get("line") or "").strip().upper()
    if line not in RETRO_VARIANT_LINES:
        return None
    v = retro_variant_of(slip.get("model_no"))
    if v:
        return v
    try:
        cur.execute("SAVEPOINT _slip_var")
        cur.execute("SELECT id FROM mes_lines WHERE upper(line_name) = %s ORDER BY id LIMIT 1", (line,))
        r = cur.fetchone()
        if r:
            lid = r["id"] if isinstance(r, dict) else r[0]
            at = None
            d = str(slip.get("bd_start_date") or slip.get("slip_date") or "")[:10]
            t = str(slip.get("bd_start_time") or "").strip()[:8]
            try:
                at = datetime.fromisoformat(f"{d}T{t}") if d and t else None
            except ValueError:
                at = None
            asks = [("SELECT model_name FROM mes_line_model_log WHERE line_id = %s AND started_at <= %s "
                     "ORDER BY started_at DESC LIMIT 1", (lid, at))] if at else []
            asks.append(("SELECT model_name FROM mes_line_model_log WHERE line_id = %s "
                         "ORDER BY started_at DESC LIMIT 1", (lid,)))
            for sql, args in asks:            # the model at the breakdown, else the latest one
                if v:
                    break
                cur.execute(sql, args)
                m = cur.fetchone()
                v = retro_variant_of((m["model_name"] if isinstance(m, dict) else m[0]) if m else None)
        cur.execute("RELEASE SAVEPOINT _slip_var")
    except Exception as e:                    # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _slip_var")
        except Exception:                     # noqa: BLE001
            pass
        print(f"[BD-RETRO] model set for {slip.get('machine_no')}: {e}", flush=True)
    return v


def _std_specs(cur, machine_no, variant=None) -> list:
    """Standard Data → Retro for this machine (25-Dec: and the slip's model set); never fails the sheet."""
    try:
        from routers.standard_data import retro_specs
        cur.execute("SAVEPOINT _std_retro")
        out = [_spec_T(x) for x in retro_specs(cur, machine_no, variant)][:ROWS]
        cur.execute("RELEASE SAVEPOINT _std_retro")
        return out
    except Exception as e:                    # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _std_retro")
        except Exception:                     # noqa: BLE001
            pass
        print(f"[BD-RETRO] standard specs for {machine_no}: {e}", flush=True)
        return []


def _std_modes(cur, slip: dict) -> dict:
    """2026-12-05: Standard Data → Retro BEFORE / AFTER-END modes of the slip's machine (25-Dec: and model set);
    never fails the sheet."""
    machine_no = slip.get("machine_no")
    try:
        from routers.standard_data import retro_modes
        variant = _slip_variant(cur, slip)
        cur.execute("SAVEPOINT _std_modes")
        out = retro_modes(cur, machine_no, variant)
        cur.execute("RELEASE SAVEPOINT _std_modes")
        return out
    except Exception as e:                    # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT _std_modes")
        except Exception:                     # noqa: BLE001
            pass
        print(f"[BD-RETRO] standard modes for {machine_no}: {e}", flush=True)
        return {}


def _auto_specs(cur, slip: dict, saved: Optional[dict]) -> list:
    """The SPEC rows that come from Standard Data: what the saved sheet recorded,
    else (sheet not saved yet, or saved before 25-Nov with nothing typed in it)
    the machine's current list."""
    if isinstance(saved, dict) and isinstance(saved.get("auto_specs"), list) and saved["auto_specs"]:
        return [_spec_T(x) for x in saved["auto_specs"]][:ROWS]
    if isinstance(saved, dict) and any(_row_has(r) for r in _norm_rows(saved.get("rows"))):
        return []
    return _std_specs(cur, slip.get("machine_no"), _slip_variant(cur, slip))


def _defaults(slip: dict, specs: Optional[list] = None) -> dict:
    """The sheet as it opens: header from the slip, the change marked as a
    machine breakdown / tool breakage, its detail = the action taken; the SPEC
    rows from Standard Data → Retro (25-Nov)."""
    d = slip.get("slip_date") or slip.get("bd_start_date") or ""
    try:
        d = datetime.strptime(str(d)[:10], "%Y-%m-%d").strftime("%d-%m-%Y")
    except ValueError:
        d = str(d)
    mach = " · ".join(x for x in (_t(slip.get("machine_no")), _t(slip.get("machine_name"))) if x)
    return _dash_before({
        "product": _T(slip.get("model_no")), "line": _T(slip.get("line")), "date": d,
        "process": mach.upper(), "shift": _T(slip.get("shift")),
        "change": {"tool_bd": True, "power_air": False, "op_leave": False},
        "change_detail": _T(slip.get("action_taken_on_problem")),
        "rows": [dict(_blank_row(str(i)), spec=(specs[i - 1] if specs and i <= len(specs) else ""))
                 for i in range(1, ROWS + 1)],
        "auto_specs": list(specs or []),
        "result": _blank_sign(), "inspected": _blank_sign(), "approved": _blank_sign(),
        "qa": _blank_sign(),
    })


def _locked(base: dict) -> list:
    """The fields the slip filled — shown read-only on the sheet (25-Nov: and the
    SPEC rows that came from Standard Data → Retro, as rows.<i>.spec)."""
    return ([k for k in AUTO_KEYS if _t(base.get(k))] + ["change.tool_bd"]
            + [f"rows.{i}.spec" for i in range(len(base.get("auto_specs") or []))])


def _row_has(r: dict) -> bool:
    return bool(_t(r.get("spec")) or _t(r.get("remarks"))
                or any(_t(x) for g in ("b", "a", "e") for x in (r.get(g) or [])))


def _norm_rows(rows: Any) -> list:
    """Rows numbered S.N. 1-11.  A sheet saved before 19-Nov evening had a blank
    first row (no S.N.) and then S.N. 1-10: an empty first row is dropped, one that
    production filled becomes S.N. 1 — nothing typed is lost."""
    rows = [r if isinstance(r, dict) else {} for r in (rows if isinstance(rows, list) else [])]
    if (len(rows) > 1 and str(rows[1].get("sn") or "").strip() == "1"
            and str(rows[0].get("sn") or "").strip() != "1" and not _row_has(rows[0])):
        rows = rows[1:]
    clean = []
    n = len(rows) if any(_row_has(r) for r in rows[ROWS:]) else ROWS     # never cut a filled row
    for i in range(max(ROWS, n)):
        r = rows[i] if i < len(rows) else {}
        row = _blank_row(str(i + 1))
        row["spec"] = _T(r.get("spec"))
        for g in ("b", "a", "e"):
            v = r.get(g) if isinstance(r.get(g), list) else []
            row[g] = [_T(v[j], 60) if j < len(v) else "" for j in range(3)]
        row["remarks"] = _T(r.get("remarks"))
        clean.append(row)
    return clean


def _clean(data: Any, base: dict, lock: bool = True) -> dict:
    """Only the sheet's own fields, as strings, cut to size; qa is never taken
    from the client (Quality's sign is written by /sign).  lock: the fields the
    slip filled are taken from the slip, whatever the client sent."""
    if not isinstance(data, dict):
        raise HTTPException(400, "bad sheet")
    out = json.loads(json.dumps(base))
    for k in ("product", "line", "date", "process", "shift"):
        if k in data:
            out[k] = _T(data.get(k), 120)
    if "change_detail" in data:
        out["change_detail"] = _T(data.get("change_detail"))
    ch = data.get("change")
    if isinstance(ch, dict):
        out["change"] = {k: bool(ch.get(k)) for k in ("tool_bd", "power_air", "op_leave")}
    rows = data.get("rows")
    if isinstance(rows, list):
        out["rows"] = _norm_rows(rows)
    if lock:
        for k in AUTO_KEYS:
            if _t(base.get(k)):
                out[k] = base[k]
        out["change"]["tool_bd"] = True
        for i, sp in enumerate(base.get("auto_specs") or []):     # 25-Nov: Standard Data SPEC rows
            out["rows"][i]["spec"] = sp
    else:                                                       # 19-Dec: as sent, the SPEC's case kept
        _keep_spec_case(out["rows"], base.get("auto_specs"))
    out["auto_specs"] = list(base.get("auto_specs") or [])     # never taken from the client
    for g in ("result", "inspected", "approved"):
        v = data.get(g)
        if isinstance(v, dict):
            out[g] = {k: _T(v.get(k), 120) for k in ("b", "a", "e", "remarks")}
            if g == "result":                    # 25-Nov: Before / After = OK or NG (picked)
                for k in ("b", "a"):
                    if out[g][k] not in OK_NG:
                        out[g][k] = ""
            elif v.get("sign_id"):               # a stored sign (only stored data carries one)
                out[g]["sign_id"] = int(v["sign_id"])
                out[g]["sign_at"] = _t(v.get("sign_at"), 40)
    return out


def _keep_signs(data: dict, stored: Optional[dict], client: Any = None) -> dict:
    """INSPECTED BY / APPROVED BY are written by the server only (✍ Sign, ✓ Approve):
    keep what is stored; from the client only the remarks."""
    for g in ("inspected", "approved"):
        prev = dict(((stored or {}).get(g)) or _blank_sign())
        cl = (client or {}).get(g) if isinstance(client, dict) else None
        if isinstance(cl, dict):
            prev["remarks"] = _T(cl.get("remarks"), 120)
        data[g] = prev
    return data


def _spec_rows(data: dict) -> list:
    return [r for r in (data.get("rows") or []) if _t(r.get("spec"))]


def _obs_missing(data: dict) -> list:
    """25-Nov: every SPEC row needs all six OBSERVATION (CHANGE) boxes (Before ×3, After ×3)."""
    rows = data.get("rows") or []
    if not _spec_rows(data):
        return ["at least one SPEC. row"]
    bad = [str(i + 1) for i, r in enumerate(rows) if _t(r.get("spec"))
           and not all(_t(x) for g in ("b", "a") for x in ((r.get(g) or []) + ["", "", ""])[:3])]
    return [f"OBSERVATION (CHANGE) of S.N. {', '.join(bad)}"] if bad else []


def _sign_missing(data: dict) -> list:
    """What must be filled before ✍ Sign."""
    miss = []
    if not _t(data.get("change_detail")):
        miss.append("CHANGE POINT (DETAIL)")
    miss += _obs_missing(data)
    res = data.get("result") or {}
    if res.get("b") not in OK_NG or res.get("a") not in OK_NG:
        miss.append("RESULT CONFIRMATION STATUS (OK / NG, Before and After)")
    return miss


def _missing(data: dict) -> list:
    """What production must do before Send to In-charge (25-Nov flow)."""
    miss = _sign_missing(data)
    if not (data.get("inspected") or {}).get("sign_id"):
        miss.append("✍ Sign (line leader, INSPECTED BY)")
    return miss


# ── 25-Nov: line, leader, in-charges ────────────────────────────────────────
def _line_id(cur, slip: dict) -> Optional[int]:
    from routers import prod_breakdown_slips as p
    try:
        return p._line_aliases(cur).get(p._norm(slip.get("line")))
    except Exception:
        return None


def _slip_day_shift(slip: dict):
    d = slip.get("slip_date") or slip.get("bd_start_date")
    try:
        d = date.fromisoformat(str(d)[:10])
    except ValueError:
        d = None
    sh = str(slip.get("shift") or "").strip().upper()[:1]
    return d, (sh if sh in ("A", "B") else None)


def _leader(cur, slip: dict, user=None) -> Optional[dict]:
    """The Shift Allocation leader of the slip's line / date / shift; a leader
    login pressing Sign signs as themself when nobody is allocated."""
    from routers import peff_approval as pa
    lid = _line_id(cur, slip)
    d, sh = _slip_day_shift(slip)
    uid = pa._leader_id(cur, lid, d, sh) if lid and d and sh else None
    if not uid and (user or {}).get("role") == "leader":
        uid = int(user["id"])
    return {"id": uid, "name": pa._name(cur, uid)} if uid else None


def _approvers(cur, slip: dict, since=None) -> list:
    """Who approves the retro check, as the Hourly Sheet (11-Dec): the line's shift in-charges; the section
    in-charges once it has waited peff_approval.FORWARD_DAYS since it was sent to the in-charge (`since` =
    prod_at), or at once on a line with no shift in-charge."""
    from routers import peff_approval as pa
    lid = _line_id(cur, slip)
    return pa._incharges(cur, lid, since) if lid else []


def _may_approve(user, incs: list) -> bool:
    from routers import peff_approval as pa
    return pa._may_approve(user, incs)


def _stamp(name: str, at: datetime) -> str:
    return f"{sheet_name(name).upper()} · {at:%d-%m-%Y %H:%M}"


# ── storage ────────────────────────────────────────────────────────────────
def _closed(slip: dict) -> bool:
    return slip.get("stage") in ("COMPLETED", "CLOSED", "RESOLVED")


def _row(cur, src: str, sid: int) -> Optional[dict]:
    cur.execute(f"SELECT * FROM {TABLE} WHERE src = %s AND slip_id = %s", (src, sid))
    r = cur.fetchone()
    return dict(r) if r else None


def _out(r: Optional[dict]) -> Optional[dict]:
    if not r:
        return None
    o = {k: _s(v) for k, v in r.items() if k != "data"}
    o["data"] = r.get("data") or {}
    return o


def _named(data: dict, ro: Optional[dict]) -> Optional[dict]:
    """18-Dec (operator): the sheet prints a person's name, never the login's code — the saved sign
    stamps ("SANJAY (0107) · 02-12-2026 14:45") and the notes above the sheet.  Display only: the
    stored data and the logins are not changed."""
    for dd in (data or {}, (ro or {}).get("data") or {}):
        for g in ("result", "inspected", "approved", "qa"):
            sg = dd.get(g)
            if isinstance(sg, dict):
                for k in ("a", "b", "e"):
                    if isinstance(sg.get(k), str) and sg[k]:
                        sg[k] = stamp_name(sg[k])
    for k in ("prod_by", "qa_name", "return_by"):
        if ro and ro.get(k):
            ro[k] = sheet_name(ro[k])
    return ro


def _log(cur, src, sid, action, user, data=None, note=None):
    cur.execute(f"""INSERT INTO {LOG_TABLE} (src, slip_id, action, by_id, by_name, note, data)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (src, sid, action, (user or {}).get("id"), _who(user), note,
                 json.dumps(data) if data is not None else None))


def retro_for_pdf(src: str, sid: int) -> Optional[dict]:
    """The saved retro of one slip (any status) for the slip PDF, else None."""
    try:
        with get_conn() as c:
            cur = dict_cursor(c)
            cur.execute("SELECT to_regclass(%s) AS t", (TABLE,))
            if not (cur.fetchone() or {}).get("t"):
                return None
            o = _out(_row(cur, src, sid))
            if o and isinstance(o.get("data"), dict):
                o["data"]["rows"] = _keep_spec_case(_norm_rows(o["data"].get("rows")), o["data"].get("auto_specs"))
            return _named({}, o)                     # 18-Dec: the PDF prints names, never login codes
    except Exception:
        return None


def _slip_ctx(src: str, sid: int, user, view=None) -> dict:
    if src not in MAINT_TABLES:
        raise HTTPException(400, "Retro check is kept for Maintenance_DX slips only")
    return _load_slip(src, sid, user, view)          # 404 / 403 (line scope) inside; view only for GET /one


# ── endpoints ──────────────────────────────────────────────────────────────
def _received_at(r: dict) -> Optional[str]:
    """18-Dec (operator): when the retro check reached production = when the slip was closed.
    An auto slip is closed (COMPLETED) once maintenance / tool room have submitted it and production
    has filled its part, whichever came last; a manual slip when it was submitted."""
    seen = []
    for v in (r.get("submitted_at"), r.get("production_at")):
        if isinstance(v, str) and v.strip():
            try:
                v = datetime.fromisoformat(v.strip().replace(" ", "T")[:19])
            except ValueError:
                v = None
        if isinstance(v, datetime):
            seen.append(v.replace(tzinfo=None) if v.tzinfo is None else v.astimezone().replace(tzinfo=None))
    return max(seen).isoformat(timespec="seconds") if seen else None


@router.get("/list")
def retro_list(state: str = Query("all"), user=Depends(get_current_user)):
    rights = _rights(user)
    scope = _user_line_scope(user)
    slips = []
    with _maint_conn() as mc:
        cur = mc.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        for src, (table, dept, is_auto) in MAINT_TABLES.items():
            cur.execute(f"""
                SELECT id, zone, line, machine_no, machine_name, model_no, shift, slip_date,
                       bd_start_date, bd_start_time, category, mc_down_time_minutes,
                       submitted_at{", production_at" if is_auto else ""}
                  FROM {maint_compat.src(mc, table)}
                 WHERE COALESCE(bd_start_date, slip_date) >= %s
                   {"AND prod_stage = 'COMPLETED'" if is_auto else ""}""", (RETRO_FROM,))
            for r in cur.fetchall():
                if _in_scope(scope, r.get("line")):
                    d = {k: _s(v) for k, v in r.items() if k not in ("submitted_at", "production_at")}
                    d.update(src=src, dept=dept, received_at=_received_at(r))
                    slips.append(d)
    saved = {}
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        if slips:
            cur.execute(f"""SELECT src, slip_id, status, prod_by, prod_at, qa_name, qa_at, return_note,
                                   {"return_by, return_at," if _ret_cols else ""} updated_at
                              FROM {TABLE} WHERE (src, slip_id) IN %s""",
                        (tuple((s["src"], s["id"]) for s in slips),))
            saved = {(r["src"], r["slip_id"]): r for r in cur.fetchall()}
    cutoff = (date.today().toordinal() - DONE_DAYS)
    rows, counts = [], {"production": 0, "incharge": 0, "quality": 0, "done": 0}
    for s in slips:
        r = saved.get((s["src"], s["id"])) or {}
        st = r.get("status") or "pending"
        bucket = ("done" if st == "signed" else "quality" if st == "submitted"
                  else "incharge" if st in (INCHARGE, APPROVED) else "production")
        if bucket == "done":
            d0 = str(s.get("bd_start_date") or s.get("slip_date") or "")[:10]
            try:
                if date.fromisoformat(d0).toordinal() < cutoff:
                    continue
            except ValueError:
                pass
        counts[bucket] += 1
        if state not in ("all", bucket):
            continue
        s.update({"key": f"{s['src']}:{s['id']}", "retro_status": st, "bucket": bucket,
                  "prod_by": r.get("prod_by"), "prod_at": _s(r.get("prod_at")),
                  "qa_name": r.get("qa_name"), "qa_at": _s(r.get("qa_at")),
                  "return_note": r.get("return_note"), "return_by": r.get("return_by"),
                  "return_at": _s(r.get("return_at")), "updated_at": _s(r.get("updated_at")),
                  "stage": "COMPLETED", "stage_label": _stage_label("COMPLETED", s.get("dept"))})
        rows.append(s)
    rows.sort(key=lambda x: (str(x.get("bd_start_date") or x.get("slip_date") or ""),
                             str(x.get("bd_start_time") or ""), x["id"]), reverse=True)
    return {"rows": rows, "counts": counts, "from": RETRO_FROM, "now": datetime.now().isoformat(timespec="seconds"), **rights}


@router.get("/one")
def retro_one(src: str, id: int, view: Optional[str] = None, user=Depends(get_current_user)):
    # 22-Dec: view=oldslip (Historical → Old Breakdown Slip, read only) — see breakdown_history._view_scope
    slip = _slip_ctx(src, id, user, view)
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        r = _row(cur, src, id)
        base = _defaults(slip, _auto_specs(cur, slip, (r or {}).get("data") if r else None))
        incs = _approvers(cur, slip, (r or {}).get("prod_at") if (r or {}).get("status") in (INCHARGE, APPROVED) else None)
        leader = _leader(cur, slip, user)
        sdm = _std_modes(cur, slip)                       # 5-Dec: Standard Data BEFORE / AFTER-END modes
    # with Quality / signed: shown exactly as production sent it
    lock = not r or r.get("status") not in ("submitted", "signed")
    if r:
        data = _clean(r.get("data") or {}, base, lock=lock)
        _keep_signs(data, r.get("data") or {})
        data["qa"] = (r.get("data") or {}).get("qa") or _blank_sign()
    else:
        data = base
    st = (r or {}).get("status") or "pending"
    modes = _row_modes(data, sdm)
    if st in ("pending", "draft", "returned"):        # 28-Nov: "-" in BEFORE of a measured-value SPEC
        _dash_before(data, modes, _dash_locked(slip))
    may = _may_approve(user, incs)
    ro = _named(data, _out(r))
    return {"slip": slip, "retro": ro, "data": data, "closed": _closed(slip),
            "modes": [None if m is None else {k: m[k] for k in ("spec", "b", "v")} for m in modes],
            "locked": _locked(base), "missing": _missing(data), "sign_missing": _sign_missing(data),
            "dash_lock": _dash_locked(slip),                 # 25-Dec: "-" BEFORE boxes fixed (not Seat Slider)
            "admin": _is_admin(user), "incharges": [i["name"] for i in incs], "leader": leader,
            "can_approve": st == INCHARGE and may,
            "can_reject": st == INCHARGE and may,             # 28-Nov: ✕ Reject with a reason
            "can_send_quality": st == APPROVED and (may or _is_admin(user)),
            # 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the last sign (admin only)
            "can_unsign": _last_sign(st, data) if (user or {}).get("role") == "admin" else None,
            **_rights(user)}


class SaveBody(BaseModel):
    data: Dict[str, Any]


class SignBody(BaseModel):
    name: Optional[str] = None
    note: Optional[str] = None


def _save(src: str, sid: int, body: SaveBody, user, submit: bool) -> dict:
    rights = _rights(user)
    if not rights["can_fill"]:
        raise HTTPException(403, "Only production fills the retro check")
    slip = _slip_ctx(src, sid, user)
    if not _closed(slip):
        raise HTTPException(409, "The retro check opens once maintenance / tool room have closed the slip")
    _clean(body.data, _defaults(slip))         # bad sheet -> 400 before the DB
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute(f"SELECT status, data FROM {TABLE} WHERE src = %s AND slip_id = %s FOR UPDATE", (src, sid))
        old = cur.fetchone()
        st = (old or {}).get("status")
        # 25-Nov: the SPEC rows from Standard Data (what this sheet recorded, else the current list)
        data = _clean(body.data, _defaults(slip, _auto_specs(cur, slip, (old or {}).get("data") if old else None)))
        _keep_signs(data, (old or {}).get("data") if old else None, body.data)
        if st not in ("signed", "submitted", INCHARGE, APPROVED):
            # 28-Nov (an admin correction keeps what was sent); 5-Dec: Standard Data modes
            _dash_before(data, _row_modes(data, _std_modes(cur, slip)), _dash_locked(slip))
        if submit:
            miss = _missing(data)
            if miss:
                raise HTTPException(400, "Fill first: " + ", ".join(miss))
        if st in ("signed", "submitted", INCHARGE, APPROVED) and _is_admin(user):
            # 2026-11-20 — operator: admin may edit all data, past included.  An
            # admin correction changes the sheet's content only: the status, the
            # production sender and Quality's sign stay exactly as they were.
            data["qa"] = ((old or {}).get("data") or {}).get("qa") or _blank_sign()
            cur.execute(f"UPDATE {TABLE} SET data = %s, updated_at = now() WHERE src = %s AND slip_id = %s",
                        (json.dumps(data), src, sid))
            _log(cur, src, sid, "admin-edit", user, data)
            r = _row(cur, src, sid)
            return {"ok": True, "retro": _named(data, _out(r)), "data": data, "missing": _missing(data),
                    "admin_correction": True}
        if st == "signed":
            raise HTTPException(409, "Quality has signed this retro check: it cannot be changed")
        if st == "submitted":
            raise HTTPException(409, "This retro check is with Quality for sign")
        if st in (INCHARGE, APPROVED):
            raise HTTPException(409, "This retro check is with the in-charge: it cannot be changed now")
        new = "submitted" if submit else ("returned" if st == "returned" else "draft")
        sd = slip.get("slip_date") or slip.get("bd_start_date")
        cur.execute(f"""
            INSERT INTO {TABLE} (src, slip_id, status, data, zone, line, machine_no, slip_date,
                                 prod_by_id, prod_by, prod_at, updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
            ON CONFLICT (src, slip_id) DO UPDATE SET
                status = EXCLUDED.status, data = EXCLUDED.data, zone = EXCLUDED.zone,
                line = EXCLUDED.line, machine_no = EXCLUDED.machine_no, slip_date = EXCLUDED.slip_date,
                prod_by_id = EXCLUDED.prod_by_id, prod_by = EXCLUDED.prod_by,
                prod_at = COALESCE(EXCLUDED.prod_at, {TABLE}.prod_at),
                return_note = CASE WHEN EXCLUDED.status = 'submitted' THEN NULL ELSE {TABLE}.return_note END,
                updated_at = now()""",
                    (src, sid, new, json.dumps(data), slip.get("zone"), slip.get("line"),
                     slip.get("machine_no"), sd or None, (user or {}).get("id"), _who(user),
                     datetime.now() if submit else None))
        _log(cur, src, sid, "submit" if submit else "save", user, data)
        r = _row(cur, src, sid)
    return {"ok": True, "retro": _named(data, _out(r)), "data": data, "missing": _missing(data)}


@router.put("/one")
def retro_save(src: str, id: int, body: SaveBody, user=Depends(get_current_user)):
    return _save(src, id, body, user, submit=False)


@router.post("/submit")
def retro_submit(src: str, id: int, body: SaveBody, user=Depends(get_current_user)):
    # 25-Nov: production no longer sends to Quality — ✍ Sign → Send to In-charge;
    # the in-charge sends it to Quality after approving.
    raise HTTPException(409, "Use ✍ Sign and Send to In-charge: the in-charge sends it to Quality after approval")


@router.post("/sign")
def retro_sign(src: str, id: int, body: SignBody, user=Depends(get_current_user)):
    if not _rights(user)["can_sign"]:
        raise HTTPException(403, "Only Quality signs the retro check")
    _slip_ctx(src, id, user)
    name = _t(body.name, 100) or _who(user)
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute(f"SELECT status, data FROM {TABLE} WHERE src = %s AND slip_id = %s FOR UPDATE", (src, id))
        r = cur.fetchone()
        if not r or r["status"] != "submitted":
            raise HTTPException(409, "Only a retro check sent by production can be signed")
        data = r["data"] or {}
        now = datetime.now()
        stamp = f"{sheet_name(name)} · {now:%d-%m-%Y %H:%M}"
        # 2026-11-26 (operator: the Quality in-charge's uploaded sign did not show) — like the
        # in-charge's Approve, the sign keeps WHO signed (sign_id), so the sheet and its PDF show
        # that login's signature (Admin → Users → Signature); without one the name · time shows.
        data["qa"] = {"b": stamp, "a": stamp, "e": stamp, "remarks": _t(body.note),
                      "sign_id": int((user or {}).get("id") or 0) or None,
                      "sign_at": now.isoformat(timespec="minutes")}
        cur.execute(f"""UPDATE {TABLE} SET status = 'signed', data = %s, qa_by_id = %s, qa_by = %s,
                               qa_name = %s, qa_at = now(), updated_at = now()
                         WHERE src = %s AND slip_id = %s""",
                    (json.dumps(data), (user or {}).get("id"), _who(user), name, src, id))
        _log(cur, src, id, "sign", user, None, body.note)
        out = _row(cur, src, id)
    return {"ok": True, "retro": _out(out)}


@router.post("/return")
def retro_return(src: str, id: int, body: SignBody, user=Depends(get_current_user)):
    if not _rights(user)["can_sign"]:
        raise HTTPException(403, "Only Quality sends a retro check back")
    slip = _slip_ctx(src, id, user)
    note = _t(body.note)
    if not note:
        raise HTTPException(400, "Write what production should correct")
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute(f"SELECT status, data, prod_by_id FROM {TABLE} WHERE src = %s AND slip_id = %s FOR UPDATE", (src, id))
        r = cur.fetchone()
        if not r or r["status"] != "submitted":
            raise HTTPException(409, "Only a retro check waiting for sign can be sent back")
        data = r["data"] or {}
        to = _back_to(r)
        for g in ("inspected", "approved"):          # 25-Nov: sign and approve again after the correction
            data[g] = dict(_blank_sign(), remarks=((data.get(g) or {}).get("remarks") or ""))
        cur.execute(f"""UPDATE {TABLE} SET status = 'returned', return_note = %s, return_by = %s, return_at = now(),
                               data = %s, updated_at = now()
                         WHERE src = %s AND slip_id = %s""", (note, _who(user), json.dumps(data), src, id))
        _log(cur, src, id, "return", user, None, note)
        out = _row(cur, src, id)
    _notify_back(to, slip, src, id, f"sent back by Quality ({_who(user)})", note)
    return {"ok": True, "retro": _out(out)}


def _back_to(r: Optional[dict]) -> list:
    """28-Nov: who a sheet sent back goes to — the production login that sent it and the line
    leader who signed INSPECTED BY."""
    ids = set()
    if (r or {}).get("prod_by_id"):
        ids.add(int(r["prod_by_id"]))
    sid = (((r or {}).get("data") or {}).get("inspected") or {}).get("sign_id")
    if sid:
        try:
            ids.add(int(sid))
        except (TypeError, ValueError):
            pass
    return sorted(ids)


def _notify_back(uids: list, slip: dict, src: str, sid: int, what: str, note: str) -> None:
    if not uids:
        return
    def go():
        try:
            from routers.push import send_to_user
            mach = slip.get("machine_no") or slip.get("machine_name") or ""
            for u in uids:
                send_to_user(u, "Retro check rejected",
                             (f"Retro check of {slip.get('line')} · slip #{sid}" + (f" ({mach})" if mach else "")
                              + f" {what}: {note}")[:200], url=f"/prod-breakdown-slip?tab=retro&slip={src}:{sid}",
                             tag="bd-retro-reject")
        except Exception as e:                       # noqa: BLE001
            print(f"[BD-RETRO] reject notify failed: {str(e)[:120]}", flush=True)
    import threading
    threading.Thread(target=go, name="bd-retro-reject-notify", daemon=True).start()


# ── 25-Nov: ✍ Sign → Send to In-charge → ✓ Approve → Send to Quality ───────────
def _flow_row(cur, src: str, sid: int):
    cur.execute("SET LOCAL lock_timeout = '3s'")
    cur.execute(f"SELECT status, data, prod_by_id, prod_at FROM {TABLE} WHERE src = %s AND slip_id = %s FOR UPDATE", (src, sid))
    return cur.fetchone()


def _upsert(cur, src, sid, slip, status, data, user, sent=False):
    sd = slip.get("slip_date") or slip.get("bd_start_date")
    cur.execute(f"""
        INSERT INTO {TABLE} (src, slip_id, status, data, zone, line, machine_no, slip_date,
                             prod_by_id, prod_by, prod_at, updated_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        ON CONFLICT (src, slip_id) DO UPDATE SET
            status = EXCLUDED.status, data = EXCLUDED.data, zone = EXCLUDED.zone,
            line = EXCLUDED.line, machine_no = EXCLUDED.machine_no, slip_date = EXCLUDED.slip_date,
            prod_by_id = EXCLUDED.prod_by_id, prod_by = EXCLUDED.prod_by,
            prod_at = COALESCE(EXCLUDED.prod_at, {TABLE}.prod_at),
            return_note = CASE WHEN EXCLUDED.status = 'incharge' THEN NULL ELSE {TABLE}.return_note END,
            updated_at = now()""",
                (src, sid, status, json.dumps(data), slip.get("zone"), slip.get("line"),
                 slip.get("machine_no"), sd or None, (user or {}).get("id"), _who(user),
                 datetime.now() if sent else None))


def _prod_step(src: str, sid: int, body: SaveBody, user, step: str) -> dict:
    """✍ Sign (step 'sign') or Send to In-charge (step 'send'): production, own sheet."""
    if not _rights(user)["can_fill"]:
        raise HTTPException(403, "Only production fills the retro check")
    slip = _slip_ctx(src, sid, user)
    if not _closed(slip):
        raise HTTPException(409, "The retro check opens once maintenance / tool room have closed the slip")
    _clean(body.data, _defaults(slip))              # bad sheet -> 400 before the DB
    incs, who_to = [], []
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        old = _flow_row(cur, src, sid)
        st = (old or {}).get("status")
        if st in ("signed", "submitted", INCHARGE, APPROVED):
            raise HTTPException(409, "This retro check has already been sent")
        stored = (old or {}).get("data") if old else None
        data = _clean(body.data, _defaults(slip, _auto_specs(cur, slip, stored)))
        _keep_signs(data, stored, body.data)
        _dash_before(data, _row_modes(data, _std_modes(cur, slip)), _dash_locked(slip))   # 28-Nov; 5-Dec modes; 25-Dec lock
        if step == "sign":
            miss = _sign_missing(data)
            if miss:
                raise HTTPException(400, "Fill first: " + ", ".join(miss))
            ld = _leader(cur, slip, user)
            if not ld:
                d, sh = _slip_day_shift(slip)
                raise HTTPException(409, f"No line leader in Shift Allocation for {slip.get('line')} "
                                         f"{d.strftime('%d-%m-%Y') if d else ''} shift {sh or '?'}: allocate the leader first")
            now = datetime.now()
            # the sheet's format: the sign in BEFORE and AFTER (double sign), END stays
            data["inspected"] = {"b": _stamp(ld["name"], now), "a": _stamp(ld["name"], now), "e": "",
                                 "remarks": (data.get("inspected") or {}).get("remarks", ""),
                                 "sign_id": ld["id"], "sign_at": now.isoformat(timespec="minutes")}
            new = "returned" if st == "returned" else "draft"
        else:
            miss = _missing(data)
            if miss:
                raise HTTPException(400, "Fill first: " + ", ".join(miss))
            incs = _approvers(cur, slip)
            if not incs:
                raise HTTPException(409, f"No shift / section in-charge is linked to {slip.get('line')} "
                                         "(Admin → Users → Assign Lines)")
            new = INCHARGE
        data["approved"] = _blank_sign() if step == "send" else data.get("approved") or _blank_sign()
        data["qa"] = ((stored or {}).get("qa")) or _blank_sign()
        _upsert(cur, src, sid, slip, new, data, user, sent=step == "send")
        _log(cur, src, sid, "leader-sign" if step == "sign" else "to-incharge", user, data)
        r = _row(cur, src, sid)
        who_to = [i["id"] for i in incs]
    if step == "send" and who_to:
        try:
            from routers.push import send_to_user
            mach = slip.get("machine_no") or slip.get("machine_name") or ""
            for uid in who_to:
                send_to_user(uid, "Retro check approval",
                             f"Retro check of {slip.get('line')} · slip #{sid}" + (f" ({mach})" if mach else "")
                             + " waiting for your approval", url="/awaiting-approval", tag="bd-retro")
        except Exception as e:                       # noqa: BLE001
            print(f"[BD-RETRO] notify failed: {str(e)[:120]}", flush=True)
    return {"ok": True, "retro": _named(data, _out(r)), "data": data, "missing": _missing(data)}


@router.post("/leader-sign")
def retro_leader_sign(src: str, id: int, body: SaveBody, user=Depends(get_current_user)):
    return _prod_step(src, id, body, user, "sign")


@router.post("/to-incharge")
def retro_to_incharge(src: str, id: int, body: SaveBody, user=Depends(get_current_user)):
    return _prod_step(src, id, body, user, "send")


@router.post("/approve")
def retro_approve(src: str, id: int, user=Depends(get_current_user)):
    """A shift / section in-charge of the line: their sign in APPROVED BY (first approval signs)."""
    slip = _slip_ctx(src, id, user)
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        r = _flow_row(cur, src, id)
        if not r or r["status"] != INCHARGE:
            raise HTTPException(409, "Only a retro check sent to the in-charge can be approved"
                                + (" (already approved)" if r and r["status"] in (APPROVED, "submitted", "signed") else ""))
        if not _may_approve(user, _approvers(cur, slip, r.get("prod_at"))):
            raise HTTPException(403, "Only a shift in-charge of this line can approve (its section in-charge after 7 days)")
        from routers import peff_approval as pa
        data = r["data"] or {}
        now = datetime.now()
        name = pa._name(cur, (user or {}).get("id")) or _who(user)
        data["approved"] = {"b": _stamp(name, now), "a": _stamp(name, now), "e": "",
                            "remarks": (data.get("approved") or {}).get("remarks", ""),
                            "sign_id": int(user["id"]), "sign_at": now.isoformat(timespec="minutes")}
        cur.execute(f"UPDATE {TABLE} SET status = %s, data = %s, updated_at = now() WHERE src = %s AND slip_id = %s",
                    (APPROVED, json.dumps(data), src, id))
        _log(cur, src, id, "approve", user, None)
        out = _row(cur, src, id)
    return {"ok": True, "retro": _out(out)}


@router.post("/reject")
def retro_reject(src: str, id: int, body: SignBody, user=Depends(get_current_user)):
    """28-Nov: an in-charge of the line rejects a sheet sent to them, with a reason: back to
    production (status returned, both signs cleared), who corrects, signs and sends it again."""
    slip = _slip_ctx(src, id, user)
    note = " ".join(_t(body.note).split())
    if len(note) < 3:
        raise HTTPException(400, "Write why it is rejected")
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        r = _flow_row(cur, src, id)
        if not r or r["status"] != INCHARGE:
            raise HTTPException(409, "Only a retro check sent to the in-charge can be rejected"
                                + (" (already approved)" if r and r["status"] in (APPROVED, "submitted", "signed") else ""))
        if not _may_approve(user, _approvers(cur, slip, r.get("prod_at"))):
            raise HTTPException(403, "Only a shift in-charge of this line can reject (its section in-charge after 7 days)")
        to = _back_to(r)
        data = r["data"] or {}
        for g in ("inspected", "approved"):
            data[g] = dict(_blank_sign(), remarks=((data.get(g) or {}).get("remarks") or ""))
        cur.execute(f"""UPDATE {TABLE} SET status = 'returned', return_note = %s, return_by = %s, return_at = now(),
                               data = %s, updated_at = now()
                         WHERE src = %s AND slip_id = %s""", (note, _who(user), json.dumps(data), src, id))
        _log(cur, src, id, "reject", user, None, note)
        out = _row(cur, src, id)
    _notify_back(to, slip, src, id, f"rejected by {_who(user)}", note)
    return {"ok": True, "retro": _out(out)}


@router.post("/to-quality")
def retro_to_quality(src: str, id: int, user=Depends(get_current_user)):
    """The approved sheet goes to Quality (an in-charge of the line, or admin)."""
    slip = _slip_ctx(src, id, user)
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        r = _flow_row(cur, src, id)
        if not r or r["status"] != APPROVED:
            raise HTTPException(409, "Only an approved retro check can be sent to Quality")
        if not (_may_approve(user, _approvers(cur, slip, r.get("prod_at"))) or _is_admin(user)):
            raise HTTPException(403, "Only an in-charge of this line sends it to Quality")
        cur.execute(f"UPDATE {TABLE} SET status = 'submitted', updated_at = now() WHERE src = %s AND slip_id = %s",
                    (src, id))
        _log(cur, src, id, "to-quality", user, None)
        out = _row(cur, src, id)
    return {"ok": True, "retro": _out(out)}


def notify_forward(now=None) -> int:
    """11-Dec: retro checks waiting with the shift in-charges for peff_approval.FORWARD_DAYS reach the section
    in-charges too — one app notification per section in-charge per batch, each check once (log 'forwarded').
    Called from peff_approval.notify_forward."""
    from routers import peff_approval as pa
    from routers import prod_breakdown_slips as p
    now = now or datetime.now()
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT pg_try_advisory_xact_lock(7181212) AS ok")
        if not cur.fetchone()["ok"]:
            c.rollback()
            return 0
        cur.execute(f"""SELECT t.src, t.slip_id, t.line, t.prod_at FROM {TABLE} t
                         WHERE t.status = %s AND t.prod_at <= %s
                           AND NOT EXISTS (SELECT 1 FROM {LOG_TABLE} g WHERE g.src = t.src AND g.slip_id = t.slip_id
                                              AND g.action = 'forwarded' AND g.at >= t.prod_at)""",
                    (INCHARGE, now - timedelta(days=pa.FORWARD_DAYS)))
        rows = cur.fetchall()
        if not rows:
            c.rollback()
            return 0
        alias = p._line_aliases(cur)
        per, pl = {}, {}
        for r in rows:
            lid = alias.get(p._norm(r["line"]))
            if lid and lid not in pl:
                pl[lid] = pa.pools(cur, lid)
            sh, se = pl.get(lid) or ([], [])
            to = se if sh else []
            for i in to:
                per.setdefault(i["id"], []).append(str(r["line"] or ""))
            _log(cur, r["src"], r["slip_id"], "forwarded", {"id": None, "username": "MES"},
                 {"to": [i["id"] for i in to], "days": pa.FORWARD_DAYS}, "7 days with the shift in-charge")
        c.commit()
    if per:
        from routers.push import send_to_user
        for uid, names in per.items():
            k = len(names)
            send_to_user(uid, "Retro check approval",
                         f"{k} retro check{'s' if k > 1 else ''} pending with the shift in-charge for over "
                         f"{pa.FORWARD_DAYS} days, now with you: " + ", ".join(sorted(set(names)))[:150],
                         url="/awaiting-approval", tag="retro-fwd")
        print(f"[BD-RETRO] forwarded {len(rows)} retro check(s) to {len(per)} section in-charge(s)", flush=True)
    return len(per)


@router.get("/pending-incharge")
def retro_pending_incharge(days: int = Query(7, ge=1, le=62), user=Depends(get_current_user)):
    """Awaiting Approval: retro checks with the in-charge (to approve) or approved
    (to send to Quality) for the login's lines; plus those the in-charges approved
    in the last `days` days.  admin / plant_head: every line, view only."""
    from routers import peff_approval as pa
    from routers import prod_breakdown_slips as p
    from routers import approval_route
    uid = int((user or {}).get("id") or 0)
    role = (user or {}).get("role")
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        lines = None if role in pa.SEE_ALL else pa._user_lines(cur, uid)
        if lines is not None and not lines:
            return {"waiting": [], "approved": [], "scope": "none"}
        alias = p._line_aliases(cur)
        cur.execute(f"""SELECT src, slip_id, status, data, zone, line, machine_no, slip_date, prod_by, prod_at,
                               updated_at, qa_name
                          FROM {TABLE}
                         WHERE status IN (%s, %s)
                            OR (status IN ('submitted', 'signed') AND data -> 'approved' ->> 'sign_at' IS NOT NULL
                                AND updated_at >= now() - %s * INTERVAL '1 day')""", (INCHARGE, APPROVED, days))
        rows = cur.fetchall()
        pl_by_line, waiting, approved = {}, [], []
        approver = role in pa.APPROVE_ROLES
        for r in rows:
            lid = alias.get(p._norm(r["line"]))
            if lines is not None and lid not in lines:
                continue
            if lid and approval_route.hidden_from(cur, user, lid):   # 1-Dec: zone with fixed approvers
                continue
            if lid not in pl_by_line:
                pl_by_line[lid] = pa.pools(cur, lid) if lid else ([], [])
            ap = (r["data"] or {}).get("approved") or {}
            # 11-Dec: shift in-charges; the section in-charges after FORWARD_DAYS; an in-charge sees only its own
            incs = pa.pick(pl_by_line[lid], r["prod_at"], None if r["status"] == INCHARGE else (ap.get("sign_at") or r["updated_at"]))
            if approver and uid not in {i["id"] for i in incs} and str(ap.get("sign_id") or "") != str(uid):
                continue
            item = {"key": f"{r['src']}:{r['slip_id']}", "src": r["src"], "id": r["slip_id"], "line": r["line"],
                    "zone": r["zone"] or "OTHER", "machine_no": r["machine_no"], "slip_date": _s(r["slip_date"]),
                    # 2026-12-03: the slip's shift (Awaiting Approval shift filter)
                    "shift": str((r["data"] or {}).get("shift") or "").strip().upper()[:1] or None,
                    "retro_status": r["status"], "sent_by": r["prod_by"], "sent_at": _s(r["prod_at"]),
                    "incharges": [i["name"] for i in incs], "approved_by": (ap.get("b") or "").split(" · ")[0] or None,
                    "forwarded": bool(pl_by_line[lid][0]) and r["status"] == INCHARGE and pa.forwarded(r["prod_at"]),
                    "approved_at": ap.get("sign_at"), "stage": "COMPLETED",
                    "stage_label": _stage_label("COMPLETED", None)}
            if r["status"] in (INCHARGE, APPROVED):
                may = _may_approve(user, incs)
                item["can_approve"] = r["status"] == INCHARGE and may
                item["can_send_quality"] = r["status"] == APPROVED and (may or _is_admin(user))
                waiting.append(item)
            else:
                approved.append(item)
    waiting.sort(key=lambda x: (x["retro_status"] != INCHARGE, x.get("sent_at") or ""), reverse=False)
    approved.sort(key=lambda x: x.get("approved_at") or "", reverse=True)
    return {"waiting": waiting, "approved": approved, "days": days,
            "can_approve": role in pa.APPROVE_ROLES, "scope": "all" if lines is None else "lines"}


# ── 2026-12-18: the admin deletes a sign ─────────────────────────────────
# Operator: "Admin ko sign delete karne ka right dede".  The admin login only; HTTP DELETE = the delete password is
# asked (delete_guard).  Only the LAST sign of the sheet comes off (Quality's, else the in-charge's, else the line
# leader's), so no later step is left without the one before it; the sheet goes back one step:
#   Sign (QA)    signed    -> submitted  (with Quality again)
#   APPROVED BY  approved / submitted -> incharge (waits for the in-charge's approval again)
#   INSPECTED BY draft / returned / incharge -> draft / returned (production signs and sends it again)
# The sheet as it was is kept in mes_deleted_items.
SIGN_LABELS = {"inspected": "INSPECTED BY", "approved": "APPROVED BY", "qa": "Sign (QA)"}


def _has_sign(s) -> bool:
    s = s or {}
    return bool(s.get("sign_id") or _t(s.get("b")) or _t(s.get("a")))


def _last_sign(st: str, data: dict) -> Optional[str]:
    data = data or {}
    if st == "signed":
        return "qa"
    if st in (APPROVED, "submitted"):
        return "approved" if _has_sign(data.get("approved")) else None
    if st in (INCHARGE, "draft", "returned"):
        return "inspected" if _has_sign(data.get("inspected")) else None
    return None


@router.delete("/sign")
def retro_unsign(src: str, id: int, which: str = Query(..., pattern="^(inspected|approved|qa)$"),
                 user=Depends(get_current_user)):
    if (user or {}).get("role") != "admin":
        raise HTTPException(403, "Only the admin can delete a sign")
    from routers import delete_guard as dg
    _slip_ctx(src, id, user)
    with get_conn() as c:
        cur = dict_cursor(c)
        _ensure(cur)
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute(f"SELECT * FROM {TABLE} WHERE src = %s AND slip_id = %s FOR UPDATE", (src, id))
        r = cur.fetchone()
        if not r:
            raise HTTPException(404, "There is no sign on this retro check")
        r = dict(r)
        st, data = r["status"], dict(r.get("data") or {})
        last = _last_sign(st, data)
        if last != which:
            raise HTTPException(409, f"Only the last sign can be deleted: {SIGN_LABELS[last]}" if last
                                else "There is no sign on this retro check")
        dg.trash(cur, "bd-retro-sign", {"src": src, "slip_id": id, "which": which}, r, _who(user), False)
        old = data.get(which) or {}
        data[which] = dict(_blank_sign(), remarks=old.get("remarks") or "")
        if which == "qa":
            new = "submitted"
            cur.execute(f"""UPDATE {TABLE} SET status = %s, data = %s, qa_by_id = NULL, qa_by = NULL, qa_name = NULL,
                                   qa_at = NULL, updated_at = now() WHERE src = %s AND slip_id = %s""",
                        (new, json.dumps(data), src, id))
        else:
            new = INCHARGE if which == "approved" else (st if st in ("draft", "returned") else "draft")
            cur.execute(f"UPDATE {TABLE} SET status = %s, data = %s, updated_at = now() WHERE src = %s AND slip_id = %s",
                        (new, json.dumps(data), src, id))
        _log(cur, src, id, "unsign", user, {"which": which, "was": st, "back_to": new, "sign": old})
        c.commit()
        out = _row(cur, src, id)
    print(f"[BD-RETRO] {src} #{id}: {SIGN_LABELS[which]} sign DELETED by {_who(user)} ({st} -> {new})", flush=True)
    return {"ok": True, "retro": _out(out)}

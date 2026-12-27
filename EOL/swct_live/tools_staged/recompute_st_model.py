"""Re-time the stored Seat Track cycles of one day with the trained step model, exactly as the live service does
(swct_live.apply_step_model), from the saved hand + body logs.

    python tools_staged/recompute_st_model.py YYYYMMDD [--dry]

Only cycles already in swct.sqlite are rewritten (events, steps, complete); date / shift stay as the PLC gave them.
Cycles the model cannot place keep the rules. Back up data/swct.sqlite first. --dry prints the result without writing.
"""
import datetime as dt
import json
import os
import sqlite3
import statistics as st
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import engine as E                     # noqa: E402
import numpy as np                     # noqa: E402
import st_model as SM                  # noqa: E402

day = sys.argv[1]
dry = "--dry" in sys.argv
MODEL = os.getenv("SWCT_STEP_MODEL", os.path.join(ROOT, "models", "st_step_model.pt"))
import torch                           # noqa: E402
torch.set_num_threads(4)
m = SM.StepModel(MODEL)
tr = E.Tracks()
feat = {"04": {}, "05": {}}
lo = hi = None
for cam in ("04", "05"):
    bodies = {}
    bfn = os.path.join(ROOT, "data", "pose", f"{day}_{cam}_body.jsonl")
    if os.path.exists(bfn):
        for ln in open(bfn):
            try:
                tb, bd = json.loads(ln)
            except Exception:
                continue
            bodies[round(tb, 2)] = bd
    for ln in open(os.path.join(ROOT, "data", "pose", f"{day}_{cam}.jsonl")):
        try:
            t, bits, wr = json.loads(ln)
        except Exception:
            continue
        tr.add(cam, t, E.zone_bits_wr(cam, wr))
        feat[cam][int(round(t / SM.SLOT))] = SM.frame_vec(E, cam, wr, bodies.get(round(t, 2)))
        lo = t if lo is None else min(lo, t)
        hi = t if hi is None else max(hi, t)


def apply_model(ev, nxt, e1s, e2s):
    """Same as swct_live.apply_step_model, on this script's tracks / features."""
    if ev.get("a1") is None or nxt.get("a1") is None or ev.get("e2") is None or ev.get("e2n") is None:
        return False
    a1, a1n = ev["a1"], nxt["a1"]
    if not 2.0 <= a1n - a1 <= 60.0:
        return False
    s0, s1_ = int(round(a1 / SM.SLOT)), int(round(a1n / SM.SLOT))
    pad = SM.WIN // 2 + 2
    slots = np.arange(s0 - pad, s1_ + pad)
    X = np.zeros((len(slots), SM.NF), np.float32)
    for o, cam in ((0, "04"), (SM.CAM_NF, "05")):
        d, have = feat[cam], np.zeros(len(slots), bool)
        for i, s_ in enumerate(slots.tolist()):
            v = d.get(s_)
            if v is not None:
                X[i, o:o + SM.CAM_NF] = v; have[i] = True
        SM.fill_hold(X[:, o:o + SM.CAM_NF], have)
    ts = slots * SM.SLOT
    X[:, 2 * SM.CAM_NF:] = SM.plc_feats(ts, e1s, e2s)
    idx = np.arange(pad, pad + (s1_ - s0))
    dec = SM.decode(m.logp(X, idx), ts[idx], ev["e1n"], ev["e2"], ev["e2n"])
    if dec is None:
        return False
    ev["rule_ev"] = {k: ev.get(k) for k in SM.EVENTS[1:] + ["arr2", "l2_seen", "n_bg1", "n_bg2"]}
    ev.update(dec)
    ev["n_bg1"] = E._bg(tr, "04", ev["bg1"], ev["p1"])[1]
    ev["n_bg2"] = E._bg(tr, "05", ev["bg2"], ev["p2"])[1]
    ev["sil1"] = E._first(tr, "04", "SIL", ev["p1"], ev["s1"])
    ev["u1_end"], ev["l1_start"] = E._split_touch(tr, "04", ev["a1"], ev["bg1"])
    ev["u2_end"], ev["l2_start"] = E._split_touch(tr, "05", ev["a2"], ev["bg2"])
    reg2 = E._run_containing(tr, "05", "REG", ev["a2"], ev["l1"], ev["a2"] + 1)
    ev["arr2"] = max(reg2[0], ev["l1"]) if reg2 else ev["l1"]
    ev["l2_seen"] = 1
    ev["by"] = "model"
    return True


db = sqlite3.connect(f"file:{os.path.join(ROOT, 'data', 'swct.sqlite')}" + ("?mode=ro" if dry else ""), uri=True, timeout=30)
e1s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=13 AND ts BETWEEN ? AND ? ORDER BY ts", (lo - 3600, hi + 600))]
e2s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=14 AND ts BETWEEN ? AND ? ORDER BY ts", (lo - 3600, hi + 600))]
stored = {round(r[0], 2) for r in db.execute("SELECT e1 FROM cycles WHERE e1 BETWEEN ? AND ?", (lo - 60, hi + 60))}
prev, n, nm, out = None, 0, 0, []
for i in range(len(e1s) - 1):
    e1, e1n = e1s[i], e1s[i + 1]
    if not lo <= e1 <= hi:
        continue
    e1nn = e1s[i + 2] if i + 2 < len(e1s) else hi + 10
    ev = E.segment(tr, e1, e1n, e2s, prev.get("s1") if prev else None, prev.get("e2") if prev else None)
    if ev.get("a1") is not None:
        ev["arr1"] = E.arrival_st1(tr, ev["a1"], prev["l2"] if prev and prev.get("l2") else ev["a1"] - 15)
    nxt = E.segment(tr, e1n, e1nn, e2s, ev.get("s1"), ev.get("e2"))
    if nxt.get("a1") is not None:
        nxt["arr1"] = E.arrival_st1(tr, nxt["a1"], ev["l2"] if ev.get("l2") else nxt["a1"] - 15)
        if apply_model(ev, nxt, e1s, e2s):
            nm += 1
            if ev.get("l2"):
                nxt["arr1"] = E.arrival_st1(tr, nxt["a1"], ev["l2"])
    ev["arr1_next"] = nxt.get("arr1")
    prev = ev
    key = round(e1, 2)
    if key not in stored or ev.get("a1") is None:
        continue
    s = E.steps(ev, nxt)
    out.append(s)
    if not dry:
        db.execute("UPDATE cycles SET arr1=?, events=?, steps=?, complete=? WHERE e1=?",
                   (ev.get("arr1") or ev.get("a1"), json.dumps(ev), json.dumps(s), 1 if s.get("complete") else 0, key))
    n += 1
if not dry:
    db.commit()
L = [s for s in out if s.get("complete") and s.get("cycle") and s["cycle"] <= 45]
msg = f"{day}: {'would re-time' if dry else 're-timed'} {n} cycles, {nm} by the model ({dt.datetime.fromtimestamp(lo):%H:%M}–{dt.datetime.fromtimestamp(hi):%H:%M})"
for k in ("auto1", "auto2"):
    v = [s[k] for s in L if s.get(k)]
    if v:
        md = st.median(v)
        msg += f"; {k} within 0.5 s {100 * sum(1 for x in v if abs(x - md) <= 0.5) / len(v):.1f} %"
print(msg)

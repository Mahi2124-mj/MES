"""Re-time stored cycles of one day with the current engine, from the saved hand log (data/pose).

Usage: python recompute.py YYYYMMDD
Only cycles whose video was timed (pose log covers them) are rewritten; date / shift stay as the PLC gave them.
Safe to run while the service runs (SQLite WAL; the service never rewrites a finished cycle).
"""
import datetime as dt
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as E  # noqa: E402

day = sys.argv[1]
tr = E.Tracks()
lo = hi = None
for cam in ("04", "05"):
    fn = os.path.join(HERE, "data", "pose", f"{day}_{cam}.jsonl")
    if not os.path.exists(fn):
        sys.exit(f"no hand log {fn}")
    for ln in open(fn):
        try:
            t, bits, wr = json.loads(ln)
        except Exception:
            continue
        tr.add(cam, t, E.zone_bits_wr(cam, wr))
        lo = t if lo is None else min(lo, t)
        hi = t if hi is None else max(hi, t)
db = sqlite3.connect(os.path.join(HERE, "data", "swct.sqlite"), timeout=30)
e1s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=13 AND ts BETWEEN ? AND ? ORDER BY ts", (lo - 60, hi + 60))]
e2s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=14 AND ts BETWEEN ? AND ? ORDER BY ts", (lo - 60, hi + 60))]
stored = {round(r[0], 2) for r in db.execute("SELECT e1 FROM cycles")}
prev, n = None, 0
evs = []
for i in range(len(e1s) - 1):
    ev = E.segment(tr, e1s[i], e1s[i + 1], e2s, prev.get("s1") if prev else None, prev.get("e2") if prev else None)
    if ev.get("a1") is not None:
        ev["arr1"] = E.arrival_st1(tr, ev["a1"], prev["l2"] if prev and prev.get("l2") else ev["a1"] - 15)
    evs.append(ev)
    prev = ev
for i, ev in enumerate(evs):
    key = round(ev["e1"], 2)
    if key not in stored or ev.get("a1") is None:
        continue
    nxt = evs[i + 1] if i + 1 < len(evs) else None
    ev["arr1_next"] = nxt.get("arr1") if nxt else None
    st = E.steps(ev, nxt)
    db.execute("UPDATE cycles SET arr1=?, events=?, steps=?, complete=? WHERE e1=?",
               (ev.get("arr1") or ev.get("a1"), json.dumps(ev), json.dumps(st), 1 if st.get("complete") else 0, key))
    n += 1
db.commit()
print(f"{day}: re-timed {n} cycles (hand log {dt.datetime.fromtimestamp(lo):%H:%M:%S}–{dt.datetime.fromtimestamp(hi):%H:%M:%S})")

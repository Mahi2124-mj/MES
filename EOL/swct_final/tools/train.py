"""Tune the Final step rules (final_engine.P) on recorded pose frames, scored against the line's PLC.

    python tools/train.py [--save] pose1.jsonl [pose2.jsonl ...]

No hand labels exist, so the score uses what the line itself says:
  count   one operator loop per part: |loops / PLC parts - 1| should be ~0
  steady  machine time (hands out -> next PLC cycle end) should be nearly the same every cycle:
          share of timed cycles within ±0.5 s of the median
  bad_f1  unload + load + button under 0.5 s is impossible: share of such cycles
  timed   share of parts that get all five steps
score = steady + timed - 2*count - 2*bad_f1. Coordinate search, two rounds. --save writes data/params.json
(the service loads it at start-up). Read-only towards energydb.
"""
import datetime as dt, json, os, statistics as st, sys, time
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import final_engine as E
import final_live as F
import psycopg2

save = "--save" in sys.argv
START = None
for a in sys.argv[1:]:
    if a.startswith("--start="):
        START = json.loads(a[8:])
files = [a for a in sys.argv[1:] if not a.startswith("--")]
fr = []
for fn in files:
    for ln in open(fn):
        r = json.loads(ln); fr.append((r["t"], r["p"]))
fr.sort(key=lambda x: x[0])
# drop duplicate times (overlapping files), keep the first
ded, last = [], -1
for x in fr:
    if x[0] - last >= 0.06:
        ded.append(x); last = x[0]
fr = ded
pieces, cur = [], [fr[0]]
for a, b in zip(fr, fr[1:]):
    if b[0] - a[0] > 3:
        pieces.append(cur); cur = []
    cur.append(b)
pieces.append(cur)
pieces = [p for p in pieces if len(p) > 80]
c = psycopg2.connect(**F.DB_CFG); c.set_session(readonly=True, autocommit=True)
cur = c.cursor()
cur.execute(f"SELECT ts FROM {F.PLC_TABLE} WHERE ts BETWEEN %s AND %s ORDER BY ts",
            (dt.datetime.fromtimestamp(fr[0][0]), dt.datetime.fromtimestamp(fr[-1][0])))
ends = [r[0].timestamp() for r in cur.fetchall()]
parts = sum(1 for e in ends if any(p[0][0] + 10 < e < p[-1][0] - 10 for p in pieces))
print(f"frames {len(fr)} in {len(pieces)} pieces, {dt.datetime.fromtimestamp(fr[0][0]):%H:%M}–{dt.datetime.fromtimestamp(fr[-1][0]):%H:%M}, PLC parts {parts}")


def evaluate(p):
    L = []
    for pc in pieces:
        L += [l for l in E.loops(E.smooth(E.states(pc, p)), ends, p) if pc[0][0] + 10 < l["g0"] and l["n0"] < pc[-1][0] - 10]
    comp = [l for l in L if l["complete"] and l["loop"] <= 25]
    mach = [l["machine"] for l in comp if l.get("machine")]
    med = st.median(mach) if mach else 0
    steady = sum(1 for m in mach if abs(m - med) <= 0.5) / max(1, len(mach))
    bad_f1 = sum(1 for l in comp if l["F1"] < 0.5) / max(1, len(comp))
    count = abs(len(L) / max(1, parts) - 1)
    timed = len(comp) / max(1, parts)
    score = steady + timed - 2 * count - 2 * bad_f1
    med_of = lambda k: round(st.median([l[k] for l in comp]), 2) if comp else None
    return {"score": round(score, 4), "loops": len(L), "timed": round(timed, 3), "steady": round(steady, 3), "count_err": round(count, 3),
            "bad_f1": round(bad_f1, 3), "machine_med": round(med, 2), **{k: med_of(k) for k in ("F1", "F2", "F3", "F4", "F5", "loop")}}


GRID = json.loads(os.getenv("TRAIN_GRID")) if os.getenv("TRAIN_GRID") else {
    "nose": [0.2, 0.25, 0.3, 0.35, 0.45],
    "h_cx": [845, 865, 885, 905, 925],
    "l_cx": [750, 770, 790, 810],
    "l_top": [300, 330, 360, 390],
    "fg_gap": [0.5, 0.75, 1.0, 1.5],
    "h_min": [0.4, 0.6, 0.9, 1.2],
    "f_steady": [2, 3, 4, 6, 8],
    "f_miss": [0, 1, 2, 3],
    "fg_cx_max": [860, 900, 940],
    "plc_before_fg": [0.5, 1.0, 1.5],
}
t0 = time.time()
base = evaluate(dict(E.P))
best = dict(E.P)
if START:
    best.update(START)
    print("from  ", evaluate(best))
print("start ", base)
cur_s = evaluate(best)["score"]
for rnd in (1, 2):
    for k, vals in GRID.items():
        res = []
        for v in vals:
            p = dict(best); p[k] = v
            res.append((evaluate(p)["score"], v))
        s, v = max(res)
        if s > cur_s + 1e-4 and v != best[k]:
            print(f"round {rnd}: {k} {best[k]} -> {v}  score {cur_s:.4f} -> {s:.4f}")
            best[k] = v; cur_s = s
final = evaluate(best)
print("result", final)
print("changed", {k: (E.P[k], best[k]) for k in GRID if best[k] != E.P[k]}, f"in {time.time() - t0:.0f} s")
if save:
    out = {k: v for k, v in best.items() if k not in ("fg", "prot")}
    out["_trained"] = dt.datetime.now().strftime("%d-%m-%Y %H:%M")
    out["_frames"] = len(fr); out["_parts"] = parts; out["_before"] = base; out["_after"] = final
    json.dump(out, open(os.path.join(HERE, "data", "params.json"), "w"), indent=1)
    print("saved data/params.json")

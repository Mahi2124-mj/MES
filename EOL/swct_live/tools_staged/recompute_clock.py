"""Re-time the stored cycles of the given days with a per-camera, per-CMS-file clock correction.
offset(cam, file) = median machine time in that file - reference (median over files); frame time += offset.
python recompute_clock.py <src_dir> <db> day1 [day2 ...]      (writes only to <db>)"""
import json, os, re, sqlite3, statistics as st, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import engine as E
src, dbf, days = sys.argv[1], sys.argv[2], sys.argv[3:]
log = open(os.path.join(src, "data", "swct_live.log")).read()
starts = {"04": set(), "05": set()}
for cam, ms in re.findall(r"\[(04|05)\] following cam_cam_ball_guide_machine_\d\d_\d+_(\d{13})\.ts", log):
    starts[cam].add(int(ms) / 1000)
starts = {k: sorted(v) for k, v in starts.items()}
def fid(cam, t):
    lo = None
    for s in starts[cam]:
        if s <= t: lo = s
        else: break
    return lo
frames = {"04": [], "05": []}
for d in days:
    for cam in ("04", "05"):
        for ln in open(os.path.join(src, "data", "pose", f"{d}_{cam}.jsonl")):
            try: t, b, wr = json.loads(ln)
            except Exception: continue
            frames[cam].append((t, E.zone_bits_wr(cam, wr)))
lo = min(t for v in frames.values() for t, _ in v); hi = max(t for v in frames.values() for t, _ in v)
db = sqlite3.connect(dbf, timeout=30)
e1s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=13 AND ts BETWEEN ? AND ? ORDER BY ts", (lo - 60, hi + 60))]
e2s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=14 AND ts BETWEEN ? AND ? ORDER BY ts", (lo - 60, hi + 60))]
stored = {round(r[0], 2) for r in db.execute("SELECT e1 FROM cycles")}
def run(off):
    tr = E.Tracks()
    for cam in ("04", "05"):
        for t, b in frames[cam]:
            tr.add(cam, t + off.get((cam, fid(cam, t)), 0.0), b)
    prev, evs = None, []
    for i in range(len(e1s) - 1):
        ev = E.segment(tr, e1s[i], e1s[i + 1], e2s, prev.get("s1") if prev else None)
        if ev.get("a1") is not None:
            ev["arr1"] = E.arrival_st1(tr, ev["a1"], prev["l2"] if prev and prev.get("l2") else ev["a1"] - 15)
        evs.append(ev); prev = ev
    out = []
    for i, ev in enumerate(evs):
        if round(ev["e1"], 2) not in stored or ev.get("a1") is None: continue
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        ev["arr1_next"] = nxt.get("arr1") if nxt else None
        out.append((ev, E.steps(ev, nxt)))
    return out
base = run({})
mt = {}
for ev, s in base:
    if not s.get("complete") or not s.get("cycle") or s["cycle"] > 45: continue
    mt.setdefault(("04", fid("04", ev["s1"])), []).append(s["auto1"])
    if s.get("auto2"): mt.setdefault(("05", fid("05", ev["s2"])), []).append(s["auto2"])
ref = {cam: st.median([st.median(v) for (c, f), v in mt.items() if c == cam and len(v) >= 8]) for cam in ("04", "05")}
off = {(c, f): round(st.median(v) - ref[c], 2) for (c, f), v in mt.items() if len(v) >= 8}
print("reference", ref, "offsets:", len(off), "range", min(off.values()), max(off.values()))
res = run(off)
n = 0
for ev, s in res:
    db.execute("UPDATE cycles SET arr1=?, events=?, steps=?, complete=? WHERE e1=?",
               (ev.get("arr1") or ev.get("a1"), json.dumps(ev), json.dumps(s), 1 if s.get("complete") else 0, round(ev["e1"], 2)))
    n += 1
db.commit(); json.dump({f"{c}_{f}": v for (c, f), v in off.items()}, open(os.path.join(HERE, "clock_offsets.json"), "w"), indent=0)
print("re-timed", n, "cycles with clock correction")

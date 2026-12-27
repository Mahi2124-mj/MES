"""Train the Seat Track step model (st_model.py) on the saved pose logs, then compare it with the rules on an unseen shift.

    python tools_staged/train_st_model.py --days 20261203,...,20261208 --split "2026-12-08 08:00" [--test-end "2026-12-08 17:30"]

Read-only: reads data/pose/*.jsonl and data/swct.sqlite (mode=ro). Writes only tools_staged/st_step_model.pt.candidate
and tools_staged/st_eval.json. CPU only; run with nice 19. THREADS (default 8) torch threads, PROCS (default 6) parsers.
"""
import datetime as dt
import json
import os
import sqlite3
import statistics as st
import sys
import time


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import numpy as np                      # noqa: E402
import engine as E                      # noqa: E402
import st_model as M                    # noqa: E402

args = sys.argv[1:]
def arg(name, default=None):
    return args[args.index(name) + 1] if name in args else default
DAYS = arg("--days").split(",")
SPLIT = dt.datetime.strptime(arg("--split"), "%Y-%m-%d %H:%M").timestamp()
TEST_END = dt.datetime.strptime(arg("--test-end", "2099-01-01 00:00"), "%Y-%m-%d %H:%M").timestamp()
T0 = time.time()
log = lambda *a: print(f"[{time.time() - T0:6.0f} s]", *a, flush=True)


def parse(job):
    day, cam = job
    import engine as E_
    import st_model as M_
    hp = os.path.join(ROOT, "data", "pose", f"{day}_{cam}.jsonl")
    bp = os.path.join(ROOT, "data", "pose", f"{day}_{cam}_body.jsonl")
    slots, feats, bits = [], [], []
    bf = open(bp) if os.path.exists(bp) else None
    for ln in open(hp):
        bl = bf.readline() if bf else ""
        try:
            t, _b, wr = json.loads(ln)
        except Exception:
            continue
        body = None
        if bl:
            try:
                tb, body = json.loads(bl)
                if abs(tb - t) > 0.01:
                    body = None
            except Exception:
                body = None
        slots.append(int(round(t / M_.SLOT)))
        feats.append(M_.frame_vec(E_, cam, wr, body))
        bits.append(E_.zone_bits_wr(cam, wr))
    return cam, np.array(slots, np.int64), (np.stack(feats) if feats else np.zeros((0, M_.CAM_NF), np.float32)), np.array(bits, np.int64)


# ── 1. pose logs -> per-slot features + zone bits ──
jobs = [(d, c) for d in DAYS for c in ("04", "05") if os.path.exists(os.path.join(ROOT, "data", "pose", f"{d}_{c}.jsonl"))]
import multiprocessing                  # noqa: E402
with multiprocessing.get_context("fork").Pool(int(os.getenv("PROCS", "6"))) as pool:   # fork: the script body must not re-run
    parts = pool.map(parse, jobs)
log("parsed", len(jobs), "files,", sum(len(p[1]) for p in parts), "frames")
smin = min(p[1].min() for p in parts if len(p[1])); smax = max(p[1].max() for p in parts if len(p[1]))
N = int(smax - smin + 1)
X = np.zeros((N, M.NF), np.float32)
tr = E.Tracks()
for cam, sl, ft, bt in parts:
    o = 0 if cam == "04" else M.CAM_NF
    X[sl - smin, o:o + M.CAM_NF] = ft
    d = tr.d[cam]
    for s, b in zip(sl.tolist(), bt.tolist()):
        d[s] = b
for cam, o in (("04", 0), ("05", M.CAM_NF)):
    have = X[:, o + M.CAM_NF - 1] > 0
    M.fill_hold(X[:, o:o + M.CAM_NF], have)
ts = (np.arange(N) + smin) * M.SLOT
del parts
log(f"grid {N} slots {dt.datetime.fromtimestamp(ts[0]):%d-%m %H:%M} – {dt.datetime.fromtimestamp(ts[-1]):%d-%m %H:%M}")

# ── 2. PLC ends + rule events (current engine, as recompute.py) ──
db = sqlite3.connect(f"file:{os.path.join(ROOT, 'data', 'swct.sqlite')}?mode=ro", uri=True)
e1s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=13 AND ts BETWEEN ? AND ? ORDER BY ts", (ts[0] - 60, ts[-1] + 60))]
e2s = [r[0] for r in db.execute("SELECT ts FROM plc WHERE sub=14 AND ts BETWEEN ? AND ? ORDER BY ts", (ts[0] - 60, ts[-1] + 60))]
X[:, 2 * M.CAM_NF:] = M.plc_feats(ts, e1s, e2s)
evs, prev = [], None
for i in range(len(e1s) - 1):
    ev = E.segment(tr, e1s[i], e1s[i + 1], e2s, prev.get("s1") if prev else None, prev.get("e2") if prev else None)
    if ev.get("a1") is not None:
        ev["arr1"] = E.arrival_st1(tr, ev["a1"], prev["l2"] if prev and prev.get("l2") else ev["a1"] - 15)
    evs.append(ev); prev = ev
cyc = []
for i, ev in enumerate(evs[:-1]):
    nxt = evs[i + 1]
    if ev.get("a1") is None or nxt.get("a1") is None:
        continue
    s = E.steps(ev, nxt)
    cyc.append({"ev": ev, "a1n": nxt["a1"], "arr1n": nxt.get("arr1"), "nxt": nxt, "st": s})
log("rule cycles", len(cyc), "complete", sum(1 for c in cyc if c["st"].get("complete")))


def ordered(ev, a1n):
    seq = [ev.get(k) for k in M.EVENTS] + [a1n]
    return all(x is not None for x in seq) and all(b >= a for a, b in zip(seq, seq[1:]))


# ── 3. labels: rule cycles that pass every PLC check ──
by_day = {}
for c in cyc:
    s = c["st"]
    if s.get("complete") and s.get("cycle") and s["cycle"] <= 40 and s.get("auto1") and s.get("auto2"):
        by_day.setdefault(dt.datetime.fromtimestamp(c["ev"]["e1"]).strftime("%Y%m%d"), []).append(c)
good = []
for d, L in by_day.items():
    m1 = st.median([c["st"]["auto1"] for c in L]); m2 = st.median([c["st"]["auto2"] for c in L])
    for c in L:
        if abs(c["st"]["auto1"] - m1) <= 0.5 and abs(c["st"]["auto2"] - m2) <= 0.5 and not c["ev"].get("e2_late") \
                and ordered(c["ev"], c["a1n"]):
            good.append(c)
y = np.full(N, -1, np.int8)
for c in good:
    ev = c["ev"]; bnd = [ev[k] for k in M.EVENTS] + [c["a1n"]]
    for k in range(len(M.CLASSES)):
        a, b = int(round(bnd[k] / M.SLOT)) - smin, int(round(bnd[k + 1] / M.SLOT)) - smin
        y[max(a, 0):max(b, 0)] = k
trm = (y >= 0) & (ts < SPLIT)
idx_tr = np.nonzero(trm)[0][::2]
log(f"label cycles {len(good)} (train {sum(1 for c in good if c['ev']['e1'] < SPLIT)}), train slots {len(idx_tr)}",
    {k: int((y[idx_tr] == i).sum()) for i, k in enumerate(M.CLASSES)})

# ── 4. train ──
import torch                            # noqa: E402
torch.set_num_threads(int(os.getenv("THREADS", "8")))
mu = X[idx_tr].mean(0); sd = X[idx_tr].std(0) + 1e-3
Xn = (X - mu) / sd
yt = torch.from_numpy(y[idx_tr].astype(np.int64))
cnt = np.bincount(y[idx_tr], minlength=len(M.CLASSES)).astype(np.float32)
wts = torch.tensor((cnt.sum() / (len(cnt) * np.maximum(cnt, 1))) ** 0.5, dtype=torch.float32)
torch.manual_seed(7); np.random.seed(7)
net = M.build_net()
opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-3)
lossf = torch.nn.CrossEntropyLoss(weight=wts)
te_idx = np.nonzero((y >= 0) & (ts >= SPLIT) & (ts < TEST_END))[0]
EPOCHS = int(os.getenv("EPOCHS", "8"))
for ep in range(EPOCHS):
    net.train(); perm = np.random.permutation(len(idx_tr)); tot = 0.0
    for i in range(0, len(perm), 1024):
        b = perm[i:i + 1024]
        W = torch.from_numpy(M.windows_at(Xn, idx_tr[b]))
        opt.zero_grad(); loss = lossf(net(W), yt[b]); loss.backward(); opt.step(); tot += loss.item() * len(b)
    net.eval()
    with torch.no_grad():
        def acc(ix):
            ok = 0
            for j in range(0, len(ix), 4096):
                ok += int((net(torch.from_numpy(M.windows_at(Xn, ix[j:j + 4096]))).argmax(1).numpy() == y[ix[j:j + 4096]]).sum())
            return ok / max(1, len(ix))
        log(f"epoch {ep + 1}: loss {tot / len(perm):.3f}  slot accuracy train {acc(idx_tr[:200000]):.3f}  unseen {acc(te_idx):.3f}")
tmp = M.MODEL_FILE + ".candidate"
torch.save({"state": net.state_dict(), "mu": mu.tolist(), "sd": sd.tolist(),
            "meta": {"trained": dt.datetime.now().strftime("%d-%m-%Y %H:%M"), "slots": int(len(idx_tr)),
                     "cycles": sum(1 for c in good if c["ev"]["e1"] < SPLIT), "days": DAYS,
                     "split": dt.datetime.fromtimestamp(SPLIT).strftime("%d-%m-%Y %H:%M")}}, tmp)

# ── 5. unseen shift: rules vs model, same anchors ──
mdl = M.StepModel(tmp)
rows = []
for c in cyc:
    ev = c["ev"]
    if not (SPLIT <= ev["e1"] < TEST_END) or ev.get("e2") is None or ev.get("e2n") is None:
        continue
    a, b = int(round(ev["a1"] / M.SLOT)) - smin, int(round(c["a1n"] / M.SLOT)) - smin
    if b - a < 20 or b - a > 600:
        continue
    ix = np.arange(a, b)
    dec = M.decode(mdl.logp(X, ix), ts[ix], ev["e1n"], ev["e2"], ev["e2n"])
    if dec is None:
        continue
    mev = dict(ev); mev.update(dec)
    mev["n_bg1"] = E._bg(tr, "04", mev["bg1"], mev["p1"])[1]
    mev["n_bg2"] = E._bg(tr, "05", mev["bg2"], mev["p2"])[1]
    mev["sil1"] = E._first(tr, "04", "SIL", mev["p1"], mev["s1"])
    mev["u1_end"], mev["l1_start"] = E._split_touch(tr, "04", mev["a1"], mev["bg1"])
    mev["u2_end"], mev["l2_start"] = E._split_touch(tr, "05", mev["a2"], mev["bg2"])
    reg2 = E._run_containing(tr, "05", "REG", mev["a2"], mev["l1"], mev["a2"] + 1)
    mev["arr2"] = max(reg2[0], mev["l1"]) if reg2 else mev["l1"]
    mev["l2_seen"] = 1
    rows.append({"e1": ev["e1"], "rule": c["st"], "model": E.steps(mev, c["nxt"]),
                 "ev_rule": {k: ev.get(k) for k in M.EVENTS + ["arr2"]}, "ev_model": {k: mev.get(k) for k in M.EVENTS + ["arr2"]}})


def summary(key):
    L = [r[key] for r in rows if r[key].get("complete") and r[key].get("cycle") and r[key]["cycle"] <= 45]
    out = {"cycles": len(L)}
    for m in ("auto1", "auto2"):
        v = [s[m] for s in L if s.get(m)]
        md = st.median(v)
        out[m + "_median"] = round(md, 2)
        out[m + "_within_0.5s"] = round(sum(1 for x in v if abs(x - md) <= 0.5) / len(v), 3)
        out[m + "_within_1s"] = round(sum(1 for x in v if abs(x - md) <= 1.0) / len(v), 3)
    for k in ("S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12", "cycle"):
        v = [s[k] for s in L if s.get(k) is not None]
        if v:
            out[k] = round(st.median(v), 2)
    return out


log("unseen cycles compared", len(rows))
log("RULES:", json.dumps(summary("rule")))
log("MODEL:", json.dumps(summary("model")))
for k in M.EVENTS[1:]:
    d = [abs(r["ev_model"][k] - r["ev_rule"][k]) for r in rows if r["ev_model"].get(k) is not None and r["ev_rule"].get(k) is not None]
    if d:
        log(f"  {k}: model vs rules |diff| median {st.median(d):.2f} s, > 1 s in {100 * sum(1 for x in d if x > 1) / len(d):.1f} %")
json.dump(rows, open(os.path.join(HERE, "st_eval.json"), "w"))
log("candidate", tmp)

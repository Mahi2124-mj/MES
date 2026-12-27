"""Train the local Final step model (final_model.py) on recorded pose frames, then compare it with the rules.

    python tools/train_model.py --split HH:MM [--save] pose1.jsonl [pose2.jsonl ...]

Frames before --split train the model; frames after it are only used to test (never seen in training).
Labels come from cycles the rules timed that pass every PLC check. CPU only, nice 19, 4 threads.
"""
import datetime as dt, json, os, statistics as st, sys, time
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import numpy as np
import torch
import final_engine as E
import final_live as F            # loads data/params.json (trained rules) and the DB settings
import final_model as M
import psycopg2

torch.set_num_threads(int(os.getenv("THREADS", "4")))
args = sys.argv[1:]
save = "--save" in args
split = None
if "--split" in args:
    split = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(args[args.index("--split") + 1])).timestamp()
files = [a for a in args if a.endswith(".jsonl")]
fr = []
for fn in files:
    for ln in open(fn):
        r = json.loads(ln); fr.append((r["t"], r["p"]))
fr.sort(key=lambda x: x[0])
ded, last = [], -1
for x in fr:
    if x[0] - last >= 0.06:
        ded.append(x); last = x[0]
fr = ded
c = psycopg2.connect(**F.DB_CFG); c.set_session(readonly=True, autocommit=True)
cur = c.cursor()
cur.execute(f"SELECT ts FROM {F.PLC_TABLE} WHERE ts BETWEEN %s AND %s ORDER BY ts",
            (dt.datetime.fromtimestamp(fr[0][0] - 60), dt.datetime.fromtimestamp(fr[-1][0] + 60)))
ends = [r[0].timestamp() for r in cur.fetchall()]
print(f"frames {len(fr)} {dt.datetime.fromtimestamp(fr[0][0]):%H:%M}–{dt.datetime.fromtimestamp(fr[-1][0]):%H:%M}, split {dt.datetime.fromtimestamp(split):%H:%M}")

# ── pseudo-labels from rule-timed cycles that pass every PLC check ──
seq = E.smooth(E.states(fr))
rule = E.loops(seq, ends)
comp = [l for l in rule if l["complete"] and l["loop"] <= 20]
med = st.median([l["machine"] for l in comp if l.get("machine")])
good = [l for l in comp if l.get("machine") and abs(l["machine"] - med) <= 0.7 and l["F1"] >= 0.8 and l.get("f0")]
print(f"rule cycles {len(rule)}, timed {len(comp)}, used as labels {len(good)} (machine {med:.2f} s ±0.7)")
ts, X = M.frame_features(fr)
y = np.full(len(ts), -1, np.int64)
CI = {k: i for i, k in enumerate(M.CLASSES)}
for l in good:
    g0, h0, f0, n0, plc = l["g0"], l["h0"], l["f0"], l["n0"], l["plc"]
    p0, f4 = l.get("p0"), l.get("F4") or 0
    def lab(a, b, k):
        y[np.searchsorted(ts, a):np.searchsorted(ts, b)] = CI[k]
    lab(g0, h0, "F3")
    if plc >= h0:
        lab(h0, plc, "F5"); lab(plc, f0, "F1")
    else:
        lab(h0, f0, "F1")
    if p0 is not None and f4 > 0:
        lab(p0, p0 + f4, "F4")
    lab(f0, n0, "F2")
tr = (y >= 0) & (ts < split)
te = (y >= 0) & (ts >= split)
print("labelled frames: train", int(tr.sum()), "test", int(te.sum()), "per class (train)", {k: int(((y == i) & tr).sum()) for k, i in CI.items()})
mu = X[ts < split].mean(0); sd = X[ts < split].std(0) + 1e-3
W = M.windows((X - mu) / sd)
Wt, yt = torch.from_numpy(W[tr]), torch.from_numpy(y[tr])
cnt = np.bincount(y[tr], minlength=len(M.CLASSES)).astype(np.float32)
wts = torch.tensor((cnt.sum() / (len(cnt) * np.maximum(cnt, 1))) ** 0.5, dtype=torch.float32)
torch.manual_seed(7)
net = M.build_net()
opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-3)
lossf = torch.nn.CrossEntropyLoss(weight=wts)
t0 = time.time()
for ep in range(14):
    net.train(); perm = torch.randperm(len(yt)); tot = 0.0
    for i in range(0, len(perm), 512):
        b = perm[i:i + 512]
        opt.zero_grad(); loss = lossf(net(Wt[b]), yt[b]); loss.backward(); opt.step(); tot += loss.item() * len(b)
    if ep in (0, 4, 9, 13):
        net.eval()
        with torch.no_grad():
            acc = lambda m: float((net(torch.from_numpy(W[m])).argmax(1).numpy() == y[m]).mean())
            print(f"epoch {ep + 1}: loss {tot / len(yt):.3f} frame accuracy train {acc(tr):.3f} test {acc(te):.3f}  ({time.time() - t0:.0f} s)")
net.eval()
with torch.no_grad():
    pr = net(torch.from_numpy(W[te])).argmax(1).numpy()
cm = np.zeros((5, 5), int)
for a, b in zip(y[te], pr):
    cm[a, b] += 1
print("test confusion (rows = label, cols = model):", M.CLASSES)
for k, row in zip(M.CLASSES, cm):
    print(f"  {k}: {row.tolist()}  recall {row[CI[k]] / max(1, row.sum()):.2f}")
os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
tmp = M.MODEL_FILE + ".candidate"
torch.save({"state": net.state_dict(), "mu": mu.tolist(), "sd": sd.tolist(),
            "meta": {"trained": dt.datetime.now().strftime("%d-%m-%Y %H:%M"), "frames": int(tr.sum()), "cycles": len(good),
                     "split": dt.datetime.fromtimestamp(split).strftime("%H:%M")}}, tmp)


# ── end-to-end on the unseen stretch: rules vs model ──
def metrics(L, a, b):
    L = [l for l in L if a + 10 < l["g0"] and l["n0"] < b - 10]
    parts = sum(1 for e in ends if a + 10 < e < b - 10)
    cp = [l for l in L if l["complete"] and l["loop"] <= 25]
    mach = [l["machine"] for l in cp if l.get("machine")]
    md = st.median(mach) if mach else 0
    return {"parts": parts, "loops": len(L), "timed": round(len(cp) / max(1, parts), 3),
            "steady": round(sum(1 for m in mach if abs(m - md) <= 0.5) / max(1, len(mach)), 3),
            "bad_f1": round(sum(1 for l in cp if l["F1"] < 0.5) / max(1, len(cp)), 3), "machine_med": round(md, 2),
            **{k: round(st.median([l[k] for l in cp]), 2) for k in ("F3", "F4", "F5", "F1", "F2", "loop")}}

test_fr = [x for x in fr if x[0] >= split - 30]
a_, b_ = split, fr[-1][0]
rule_t = E.loops(E.smooth(E.states(test_fr)), ends)
mdl = M.StepModel(tmp)
model_t = M.model_loops(test_fr, ends, mdl)
print("unseen stretch, rules:", metrics(rule_t, a_, b_))
print("unseen stretch, model:", metrics(model_t, a_, b_))
json.dump({"rule": [l for l in rule_t], "model": [l for l in model_t]}, open(os.path.join(HERE, "data", "model_eval.json"), "w"))
if save:
    os.replace(tmp, M.MODEL_FILE)
    print("saved", M.MODEL_FILE)
else:
    print("candidate kept at", tmp)

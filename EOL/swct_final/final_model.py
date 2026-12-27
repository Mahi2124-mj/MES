"""Local step model for SWCT Final Inspection (YNC-SS). 07-12-2026.

A small temporal CNN looks at ~3 s of the Final operator's body pose (17 keypoints + box, 8 fps) and gives, for every
frame, the probability of each step: F3 FG bin + pick + walk, F4 protector, F5 waiting, F1 unload/load/button,
F2 check + marking. Trained on cycles the rules timed AND that pass every PLC check (one loop per part, steady machine
time, possible unload time), i.e. pseudo-labels of high confidence; tested on a later, unseen stretch.

Decoding keeps the anchors that are reliable on their own (FG-bin visits from the wrist, the PLC cycle end) and lets the
model place the hidden boundaries: back at the machine (h0) and hands out with the part (f0), with the order fixed:
  g0 ──F3── h0 ──(F4/F5)── plc ──F1── f0 ──F2── n0      (if the machine finished first: h0 ──F1/F4── f0)
"""
import json
import math
import os

import numpy as np

import final_engine as E

CLASSES = ["F3", "F4", "F5", "F1", "F2"]
WIN = 24                     # frames each side is half of: 24 frames = 3 s window centred on the frame
NF = 17 * 3 + 6 + 4          # keypoints (x, y, conf) + box/presence + wrist-zone flags
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_FILE = os.path.join(HERE, "data", "step_model.pt")


def frame_features(frames, p=None):
    """frames [(t, people)] -> (times, X[N, NF]) for the Final operator picked like the rules do (missing = zeros)."""
    p = p or E.P
    ts, X, prev = [], [], None
    for t, people in frames:
        s = E.pick(people, prev)
        v = np.zeros(NF, np.float32)
        if s:
            prev = s[2]
            k, b = s[1]["k"], s[1]["b"]
            for i, (x, y, c) in enumerate(k):
                v[3 * i] = x / 1280.0; v[3 * i + 1] = y / 1048.0; v[3 * i + 2] = c
            j = 51
            v[j:j + 4] = [b[0] / 1280.0, b[1] / 1048.0, b[2] / 1280.0, b[3] / 1048.0]
            v[j + 4] = s[2] / 1280.0
            v[j + 5] = 1.0                                      # operator found
            for n, w in enumerate((k[9], k[10])):
                v[j + 6 + n] = 1.0 if w[2] >= E.CONF and E._in(p["fg"], w[0], w[1]) else 0.0
                v[j + 8 + n] = 1.0 if w[2] >= E.CONF and E._in(p["prot"], w[0], w[1]) else 0.0
        ts.append(t); X.append(v)
    return np.array(ts), np.stack(X) if X else np.zeros((0, NF), np.float32)


def windows(X):
    """X[N, NF] -> W[N, NF, WIN] (zero padded at the ends)."""
    n = len(X)
    pad = np.zeros((WIN // 2, X.shape[1]), np.float32)
    Xp = np.concatenate([pad, X, pad])
    idx = np.arange(WIN)[None, :] + np.arange(n)[:, None]
    return np.transpose(Xp[idx], (0, 2, 1)).astype(np.float32)


def build_net():
    import torch.nn as nn
    return nn.Sequential(
        nn.Conv1d(NF, 64, 5, padding=2), nn.BatchNorm1d(64), nn.ReLU(),
        nn.Conv1d(64, 64, 5, padding=2), nn.BatchNorm1d(64), nn.ReLU(),
        nn.Conv1d(64, 64, 5, padding=4, dilation=2), nn.BatchNorm1d(64), nn.ReLU(),
        nn.AdaptiveAvgPool1d(1), nn.Flatten(), nn.Dropout(0.2), nn.Linear(64, len(CLASSES)))


class StepModel:
    def __init__(self, path=MODEL_FILE):
        import torch
        self.torch = torch
        ck = torch.load(path, map_location="cpu", weights_only=False)
        self.net = build_net(); self.net.load_state_dict(ck["state"]); self.net.eval()
        self.mu, self.sd = np.array(ck["mu"], np.float32), np.array(ck["sd"], np.float32)
        self.meta = ck.get("meta", {})

    def proba(self, X):
        """X[N, NF] -> P[N, 5] (log-probabilities)."""
        if not len(X):
            return np.zeros((0, len(CLASSES)), np.float32)
        Xn = (X - self.mu) / self.sd
        W = windows(Xn)
        out = []
        with self.torch.no_grad():
            for i in range(0, len(W), 2048):
                out.append(self.torch.log_softmax(self.net(self.torch.from_numpy(W[i:i + 2048])), 1).numpy())
        return np.concatenate(out)


def decode_loop(ts, LP, g0, n0, plc, h_min_gap=0.4):
    """Best h0 and f0 inside one loop given per-frame log-probs. Order: F3 [g0,h0) · F4/F5 [h0,plc) · F1 [plc|h0, f0) ·
    F2 [f0, n0). Returns (h0, f0) or None. O(n²) over the loop's frames (~100 frames)."""
    i0, i1 = np.searchsorted(ts, g0), np.searchsorted(ts, n0)
    if i1 - i0 < 12:
        return None
    t = ts[i0:i1]; L = LP[i0:i1]
    c = {k: np.concatenate([[0.0], np.cumsum(L[:, n])]) for n, k in enumerate(CLASSES)}
    mach = np.concatenate([[0.0], np.cumsum(np.maximum(L[:, 1], L[:, 2]))])   # F4 or F5, whichever fits the frame
    seg = lambda key, a, b: c[key][b] - c[key][a] if b > a else 0.0
    m = len(t)
    ip = int(np.searchsorted(t, plc))
    best, arg = -math.inf, None
    for a in range(1, m - 2):                          # a = index of h0
        if t[a] - t[0] < h_min_gap:
            continue
        sF3 = seg("F3", 0, a)
        for b in range(a + 1, m - 1):                  # b = index of f0
            if t[b] < plc:                             # hands out only after the machine finished
                continue
            if ip >= a:
                s = sF3 + (mach[ip] - mach[a]) + seg("F1", ip, b) + seg("F2", b, m)
            else:
                s = sF3 + seg("F1", a, b) + seg("F2", b, m)
            if s > best:
                best, arg = s, (a, b)
    if arg is None:
        return None
    return float(t[arg[0]]), float(t[arg[1]])


def model_loops(frames, plc_ends, model, p=None):
    """Same loops as final_engine.loops (FG visits + PLC), with h0 / f0 placed by the model; protector = frames in the
    pre-PLC stretch the model calls F4. Loops the decode cannot place keep the rule result."""
    p = p or E.P
    seq = E.smooth(E.states(frames, p))
    rule = E.loops(seq, plc_ends, p)
    ts, X = frame_features(frames, p)
    LP = model.proba(X)
    out = []
    for l in rule:
        if l["loop"] > E.MAX_LOOP:
            out.append(l); continue
        if l.get("plc") is None:                       # the rules gave up before looking up the PLC end
            cand = [e for e in plc_ends if l["g0"] < e <= l["n0"] - p["plc_before_fg"]]
            if not cand:
                out.append(l); continue
            l = dict(l); l["plc"] = round(cand[-1], 2)
        r = decode_loop(ts, LP, l["g0"], l["n0"], l["plc"])
        if r is None:
            out.append(l); continue
        h0, f0 = r
        plc, g0, n0 = l["plc"], l["g0"], l["n0"]
        i_a, i_b = np.searchsorted(ts, min(h0, plc)), np.searchsorted(ts, f0)
        a_end = np.searchsorted(ts, plc) if plc >= h0 else i_b
        pre = LP[np.searchsorted(ts, h0):a_end]
        prot = float(np.sum(pre[:, 1] > pre[:, 2])) * E.DT if len(pre) else 0.0
        if plc >= h0:
            prot = min(prot, plc - h0); wait, unl, idle = plc - h0 - prot, f0 - plc, 0.0
        else:
            prot = min(prot, f0 - h0); wait, unl, idle = 0.0, f0 - h0 - prot, h0 - plc
        nxt = [e for e in plc_ends if e > f0]
        m = dict(l)
        m.update({"F3": round(h0 - g0, 2), "F4": round(prot, 2), "F5": round(wait, 2), "F1": round(unl, 2),
                  "F2": round(n0 - f0, 2), "machine": round(nxt[0] - f0, 2) if nxt else None, "machine_idle": round(idle, 2),
                  "h0": round(h0, 2), "f0": round(f0, 2), "complete": 1, "by": "model"})
        m.pop("reason", None)
        out.append(m)
    return out

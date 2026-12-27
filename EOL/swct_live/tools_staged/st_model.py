"""Local step model for SWCT Seat Track (YNC-SS, SS-04 + SS-05). 08-12-2026. STAGED: not used by the live service.

A small temporal CNN looks at 3 s of both cameras (wrist positions, work-zone flags, body centre, people in view) plus
the time since each machine's last PLC cycle end, and gives for every 0.1 s slot the probability of each step.
Trained on cycles the rules timed AND whose machine times agree with the PLC (pseudo-labels of high confidence);
tested on a later shift it never saw.

Decoding keeps the anchors the rules find reliably (first fixture touch at ST-1 = a1, the next cycle's a1, the PLC
ends) and lets the model place the inner boundaries in the fixed SWCT order:
  a1 ─S2─ bg1 ─S3─ p1 ─S4─ s1 ─S5─ l1 ─W2─ a2 ─S8─ bg2 ─S9─ p2 ─S10─ s2 ─S11─ l2 ─W1─ next a1
W2 = walk to ST-2 + put parts on the stand (+ waiting for ST-2); W1 = walk back (+ waiting for ST-1 + pick input part).
"""
import json
import os

import numpy as np

SLOT = 0.1
WIN = 30                          # slots: 3 s window centred on the slot
CLASSES = ["S2", "S3", "S4", "S5", "W2", "S8", "S9", "S10", "S11", "W1"]
EVENTS = ["a1", "bg1", "p1", "s1", "l1", "a2", "bg2", "p2", "s2", "l2"]   # event k starts class k
CAM_NF = 18
NF = 2 * CAM_NF + 2
W_IMG, H_IMG = 704.0, 576.0
CONF = 0.35
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_FILE = os.path.join(HERE, "st_step_model.pt")


def frame_vec(E, cam, wr, body):
    """One camera frame -> CAM_NF floats. wr = [[lwrist, rwrist] per person], body = [[sh_l, sh_r, hip_l, hip_r] ...]."""
    v = np.zeros(CAM_NF, np.float32)
    bits = E.zone_bits_wr(cam, wr) if wr else 0
    for i in range(7):
        v[i] = 1.0 if bits & (1 << i) else 0.0
    best, best_key = None, None
    for i, (l, r) in enumerate(wr or []):
        pb = E.zone_bits_wr(cam, [[l, r]])
        key = (1 if pb & E.BIT["REG"] else 0, bin(pb).count("1"), max(l[2], r[2]))
        if best_key is None or key > best_key:
            best, best_key = i, key
    n = 0
    for i, (l, r) in enumerate(wr or []):
        bd = body[i] if body and i < len(body) else None
        if max(l[2], r[2]) >= CONF or (bd and max(p[2] for p in bd) > 0.5):
            n += 1
    if best is not None:
        l, r = wr[best]
        v[7:13] = [l[0] / W_IMG, l[1] / H_IMG, l[2], r[0] / W_IMG, r[1] / H_IMG, r[2]]
        bd = body[best] if body and best < len(body) else None
        if bd:
            pts = [p for p in bd if p[2] > 0.3]
            if pts:
                v[13] = sum(p[0] for p in pts) / len(pts) / W_IMG
                v[14] = sum(p[1] for p in pts) / len(pts) / H_IMG
                v[15] = 1.0
    v[16] = min(n, 3) / 3.0
    v[17] = 1.0                                           # a timed frame
    return v


def fill_hold(X, have, hold=2):
    """Forward-fill missing slots from the last frame for up to `hold` slots (8 fps leaves one empty 0.1 s slot)."""
    last, age = None, 99
    for i in range(len(X)):
        if have[i]:
            last, age = X[i], 0
        else:
            age += 1
            if last is not None and age <= hold:
                X[i] = last


def plc_feats(t, e1s, e2s):
    """Seconds since each machine's last PLC end (machine stopped), capped at 40 s, scaled to 0..1.
    Deliberately NOT the time until the next end: that would hand the model the machine time it is checked against."""
    out = np.zeros((len(t), 2), np.float32)
    for j, es in enumerate((np.asarray(e1s), np.asarray(e2s))):
        if not len(es):
            out[:, j] = 1.0
            continue
        k = np.searchsorted(es, t)
        prev = np.where(k > 0, es[np.maximum(k - 1, 0)], -1e12)
        out[:, j] = np.minimum(t - prev, 40.0) / 40.0
    return out


def windows_at(X, idx):
    """X[N, NF], idx[B] -> W[B, NF, WIN] (edges clamped)."""
    off = np.arange(WIN) - WIN // 2
    j = np.clip(idx[:, None] + off[None, :], 0, len(X) - 1)
    return np.transpose(X[j], (0, 2, 1)).astype(np.float32)


def build_net():
    import torch.nn as nn
    return nn.Sequential(
        nn.Conv1d(NF, 64, 5, padding=2), nn.BatchNorm1d(64), nn.ReLU(),
        nn.Conv1d(64, 64, 5, padding=2), nn.BatchNorm1d(64), nn.ReLU(),
        nn.Conv1d(64, 64, 5, padding=4, dilation=2), nn.BatchNorm1d(64), nn.ReLU(),
        nn.AdaptiveAvgPool1d(1), nn.Flatten(), nn.Dropout(0.2), nn.Linear(64, len(CLASSES)))


SKIPPABLE = {2, 7, 8}             # S4, S10, S11 may last 0 slots (button hidden / pressed on the way out)


def decode(LP, t, e1n, e2, e2n):
    """Monotonic Viterbi over the slots of one cycle [a1, next a1). LP[n, 10] log-probs, t[n] slot times.
    Physical limits from the PLC: the ST-1 start (s1) is >= 9 s before ST-1's next end; ST-2 is not loaded before its
    machine stopped (a2 >= e2 - 2.5); the ST-2 start (s2) is >= 9 s before ST-2's next end.
    Returns {event: time} for bg1..l2 (a1 = t[0]), or None if no path fits."""
    n, K = LP.shape
    NEG = -1e9
    L = LP.copy()
    L[t > e1n - 9.0, :3] = NEG                # ST-1 must be started by then
    L[t < e2 - 2.5, 5:9] = NEG                # ST-2 work only after ST-2 stopped
    L[t > e2n - 9.0, 5:8] = NEG               # ST-2 must be started by then
    D = np.full((n, K), NEG)
    B = np.zeros((n, K), np.int16)
    D[0, 0] = L[0, 0]
    for i in range(1, n):
        prev = D[i - 1]
        best = prev.copy(); arg = np.arange(K)
        for k in range(1, K):                 # advance from k-1, or skip over zero-length states
            j = k - 1
            cand, src = prev[j], j
            while j in SKIPPABLE and j - 1 >= 0:
                j -= 1
                if prev[j] > cand:
                    cand, src = prev[j], j
            if cand > best[k]:
                best[k], arg[k] = cand, src
        D[i] = best + L[i]
        B[i] = arg
    if D[-1, K - 1] <= NEG / 2:
        return None
    path = np.zeros(n, np.int16)
    k = K - 1
    for i in range(n - 1, -1, -1):
        path[i] = k
        k = B[i, k] if i > 0 else k
    ev = {}
    for c in range(1, K):
        w = np.nonzero(path >= c)[0]
        ev[EVENTS[c]] = round(float(t[w[0]]), 2) if len(w) else None
    return ev


class StepModel:
    def __init__(self, path=MODEL_FILE):
        import torch
        self.torch = torch
        ck = torch.load(path, map_location="cpu", weights_only=False)
        self.net = build_net(); self.net.load_state_dict(ck["state"]); self.net.eval()
        self.mu, self.sd = np.array(ck["mu"], np.float32), np.array(ck["sd"], np.float32)
        self.meta = ck.get("meta", {})

    def logp(self, X, idx):
        Xn = (X - self.mu) / self.sd
        out = []
        with self.torch.no_grad():
            for i in range(0, len(idx), 4096):
                W = windows_at(Xn, idx[i:i + 4096])
                out.append(self.torch.log_softmax(self.net(self.torch.from_numpy(W)), 1).numpy())
        return np.concatenate(out) if out else np.zeros((0, len(CLASSES)), np.float32)

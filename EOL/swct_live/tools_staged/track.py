"""Operator tracking for one camera from the body log: writes a filtered hand log with only the operator's wrists.
python track.py <src_pose_dir> <out_pose_dir> <day> <cam>"""
import json, sys, math
src, out, day, cam = sys.argv[1:5]
WORK = {"05": (240, 265, 390, 390), "04": (475, 160, 600, 290)}[cam]     # shoulder-mid while working at the fixture
def centre(b, w):
    sl, sr, hl, hr = b
    pts = [p for p in (sl, sr) if p[2] > 0.3] or [p for p in (hl, hr) if p[2] > 0.3] or [p for p in w if p[2] > 0.35]
    if not pts:
        return None
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
body = {}
for ln in open(f"{src}/{day}_{cam}_body.jsonl"):
    try: t, b = json.loads(ln); body[t] = b
    except Exception: pass
op, op_t = None, -1e9
n_multi = n_drop = 0
with open(f"{out}/{day}_{cam}.jsonl", "w") as fo:
    for ln in open(f"{src}/{day}_{cam}.jsonl"):
        try: t, bits, wr = json.loads(ln)
        except Exception: continue
        b = body.get(t)
        if b is None or len(b) != len(wr) or len(wr) <= 1:
            keep = wr
            if b is not None and len(wr) == 1:
                c = centre(b[0], wr[0])
                if c: op, op_t = c, t
        else:
            n_multi += 1
            cs = [centre(bb, ww) for bb, ww in zip(b, wr)]
            if op is not None and t - op_t < 3.0:
                cand = [(math.dist(c, op), i) for i, c in enumerate(cs) if c]
                cand = [x for x in cand if x[0] < 160]
            else:
                x0, y0, x1, y1 = WORK
                cand = [(0, i) for i, c in enumerate(cs) if c and x0 <= c[0] <= x1 and y0 <= c[1] <= y1]
            if cand:
                i = min(cand)[1]; keep = [wr[i]]; op, op_t = cs[i], t
            else:
                keep = []
            n_drop += len(wr) - len(keep)
        fo.write(json.dumps([t, bits, keep], separators=(",", ":")) + "\n")
print(f"{day} cam {cam}: multi-person frames {n_multi}, persons dropped {n_drop}")

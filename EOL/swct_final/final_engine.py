"""SWCT Final Inspection (YNC-SS) — pure step logic. No I/O here.

Built 07-12-2026 from the offline trial (Camera_Frame_Check/YNC-SS_Final_SWCT_Trial_07-12-2026), checked by eye on
3 cycles (within ~0.5 s). Camera YNC_SS_FINAL, 1280x1048, one operator at the Final machine.

Operator loop seen on video, from one part dropped in the FG bin to the next:
  F3  FG bin + pick next part + walk back      first FG-bin touch -> back at the machine
  F4  Fit upper protector (at the blue tray)    hands in PROT before the PLC cycle end
  F5  Waiting for the machine                  rest of the time at the machine before the PLC cycle end
  F1  Unload + load + press button             PLC cycle end -> hands come out with the finished part
  F2  Visual check + marking (pen)             hands out, face to camera -> next FG-bin touch
The five add up exactly to the loop. Machine time = hands out -> next PLC cycle end.
"""

# ── camera geometry (full-resolution pixels) ──
FG = (430, 760, 930, 1048)        # blue FG bin, bottom
PROT = (930, 600, 1090, 790)      # in front of the blue tray: upper protector is fitted on the part here
CONF = 0.3
DT = 0.125                        # 8 fps

# Tunable rules (07-12-2026: made adjustable for training; these defaults = the first live version).
P = {
    "fg": FG, "prot": PROT,
    "fg_cx_max": 900,      # FG touch only counts when the operator stands left of this (not the next station)
    "l_cx": 790,           # left of this = at the bin / left side
    "l_top": 330,          # box top below this line = bent over (bin work)
    "nose": 0.3,           # face visibility: below = back to camera
    "h_cx": 885,           # right of this = at the machine
    "fg_gap": 1.0,         # FG touches closer than this = one visit
    "h_min": 0.6,          # shortest stretch at the machine that counts as being back
    "f_steady": 4,         # frames looked at after 'hands out' (front / FG)
    "f_miss": 0,           # of those, how many may be something else (a short break in view)
    "plc_before_fg": 1.0,  # the PLC end of this part comes at least this long before the next FG visit
}

STEPS = [  # key, name, SWCT element(s), SWCT spec (s) or None when SWCT has no separate figure
    ("F3", "FG bin + pick next part + walk back", "E4 (FG bin, walk) + E1", None),
    ("F4", "Fit upper protector", "E2", 4.0),
    ("F5", "Waiting for the machine", "— (loss)", 0.0),
    ("F1", "Unload + load + press button", "E3 (+ unload of E4)", 2.0),
    ("F2", "Visual check + marking", "E4 (check, marking)", None),
]
SWCT = [  # Control_Board_Docs/9_swct.html, process p9 FINAL INSPECTION
    ("E1", "Pick the input part from WIP stand by LH hand", 1.0, None, None),
    ("E2", "Pick the upper protector by RH hand & set in part", 4.0, None, None),
    ("E3", "Part load in M/C fixture by LH hand & touch the button by RH hand", 2.0, 10.0, None),
    ("E4", "Pick the unloaded part, visual check, marking, put on FG bin & walk", 5.5, None, 0.5),
]
STD_LOOP = 13.0   # 12.5 manual + 0.5 walk
STD_AUTO = 10.0
STD_E1E4 = 7.0    # E1 + E4 + walk: compared with F3 + F2 (+ the unload inside F1)
MAX_LOOP = 30.0


def _in(r, x, y):
    return r[0] <= x <= r[2] and r[1] <= y <= r[3]


def pick(people, prev):
    """The Final operator: standing in the work area (box centre x 420-1090, feet low in the picture), nearest to the
    last position. The next station's operator stands at the right edge (box left > 1080) and is skipped."""
    best = None
    for p in people:
        b = p["b"]
        cx = (b[0] + b[2]) / 2
        if not (420 <= cx <= 1090) or b[3] < 560 or b[0] > 1080:
            continue
        d = abs(cx - prev) if prev is not None else 0
        if best is None or d < best[0]:
            best = (d, p, cx)
    return best


def states(frames, p=None):
    p = p or P
    """frames: [(t, people)] sorted. Returns [(t, state, wrists)] with state
    G = hand in the FG bin, L = bent at the bin / left side, H = at the machine (back to camera or hands hidden),
    F = in front of the machine facing the camera with hands visible (check + marking), '.' = operator not found."""
    out, prev = [], None
    for t, people in frames:
        s = pick(people, prev)
        if not s:
            out.append((t, ".", None))
            continue
        prev = s[2]
        k, cx, top = s[1]["k"], s[2], s[1]["b"][1]
        ws = [w for w in (k[9], k[10]) if w[2] >= CONF]
        nose = max(k[0][2], k[1][2], k[2][2])
        if any(_in(p["fg"], w[0], w[1]) for w in ws) and cx < p["fg_cx_max"]:
            st = "G"
        elif cx < p["l_cx"] or top >= p["l_top"]:
            st = "L"
        elif nose < p["nose"] or not ws or cx >= p["h_cx"]:
            st = "H"
        else:
            st = "F"
        out.append((t, st, (k[9], k[10])))
    return out


def smooth(seq):
    out, last = [], "H"
    for t, s, w in seq:
        if s == ".":
            s = last
        out.append((t, s, w))
        last = s
    return out


def fg_clusters(seq, p=None):
    p = p or P
    """Start / end of each visit to the FG bin (touches less than 1 s apart belong to one visit)."""
    cl, last_g = [], None
    for t, s, _ in seq:
        if s != "G":
            continue
        if last_g is None or t - last_g > p["fg_gap"]:
            cl.append([t, t])
        else:
            cl[-1][1] = t
        last_g = t
    return cl


def _machine_visit(seq, a, b, p=None):
    p = p or P
    """First stretch at the machine (state H) of >= 0.6 s strictly between a and b, else None."""
    run0, last = None, None
    for t, s, _ in seq:
        if t <= a:
            continue
        if t >= b:
            break
        if s == "H":
            if run0 is None:
                run0 = t
            last = t
            if last - run0 >= p["h_min"]:
                return run0
        else:
            run0 = None
    return None


def merge_visits(seq, cl, p=None):
    p = p or P
    """Bin work after the drop (pushing the part into its slot, picking the next part) can touch the FG bin again more
    than 1 s later. A new FG visit only counts once the operator has been back at the machine in between."""
    if not cl:
        return cl
    out = [list(cl[0])]
    for a, b in cl[1:]:
        if _machine_visit(seq, out[-1][1], a, p) is None:
            out[-1][1] = b
        else:
            out.append([a, b])
    return out


def loops(seq, plc_ends, p=None):
    """seq from smooth(states()); plc_ends: sorted epoch seconds of the Final PLC cycle ends.
    Returns one dict per operator loop (FG visit to next FG visit)."""
    p = p or P
    cl = merge_visits(seq, fg_clusters(seq, p), p)
    out = []
    for (g0, g1), (n0, _) in zip(cl, cl[1:]):
        loop = n0 - g0
        rec = {"g0": round(g0, 2), "n0": round(n0, 2), "loop": round(loop, 2), "complete": 0}
        if loop > MAX_LOOP:
            rec["reason"] = "long loop (stop)"
            out.append(rec)
            continue
        w = [(t, s, wr) for t, s, wr in seq if g1 < t < n0]
        # back at the machine: first stretch at the machine of >= 0.6 s after leaving the FG bin
        h0, i = None, 0
        while i < len(w):
            if w[i][1] == "H":
                j = i
                while j + 1 < len(w) and w[j + 1][1] == "H":
                    j += 1
                if w[j][0] - w[i][0] >= p["h_min"]:
                    h0 = w[i][0]
                    break
                i = j + 1
            else:
                i += 1
        if h0 is None:
            rec["reason"] = "machine visit not seen"
            out.append(rec)
            continue
        # the machine's cycle end for this part: the last one in the loop, at least 1 s before the part goes into the bin
        cand = [e for e in plc_ends if g0 < e <= n0 - p["plc_before_fg"]]
        if not cand:
            rec["reason"] = "no PLC cycle end in the loop"
            out.append(rec)
            continue
        plc = cand[-1]
        # hands out with the finished part: first steady 'front' stretch after the machine finished (an earlier turn
        # towards the camera while the machine still runs is not the unload)
        start = max(h0, plc)
        ww = [x for x in w if x[0] > start]
        f0 = None
        for k, (t, s, _) in enumerate(ww):
            win = ww[k:k + p["f_steady"]]
            if s == "F" and len(win) == p["f_steady"] and sum(1 for x in win if x[1] in "FG") >= p["f_steady"] - p["f_miss"]:
                f0 = t
                break
        if f0 is None:
            rec["reason"] = "check + marking not seen"
            out.append(rec)
            continue
        prot_t = [t for t, s, wr in seq if h0 <= t < f0 and wr and any(x[2] >= CONF and _in(p["prot"], x[0], x[1]) for x in wr)]
        prot = (max(prot_t) - min(prot_t) + DT) if prot_t else 0.0
        p0 = min(prot_t) if prot_t else None
        if plc >= h0:              # operator at the machine before it finished: protector, then waiting
            prot = min(prot, plc - h0)
            wait, unl, m_idle = plc - h0 - prot, f0 - plc, 0.0
        else:                      # machine finished before the operator came back: it waited for the operator
            prot = min(prot, f0 - h0)
            wait, unl, m_idle = 0.0, f0 - h0 - prot, h0 - plc
        nxt = [e for e in plc_ends if e > f0]
        rec.update({
            "plc": round(plc, 2),
            "F3": round(h0 - g0, 2),
            "F4": round(prot, 2),
            "F5": round(wait, 2),
            "F1": round(unl, 2),
            "F2": round(n0 - f0, 2),
            "machine": round(nxt[0] - f0, 2) if nxt else None,
            "machine_idle": round(m_idle, 2),
            "h0": round(h0, 2), "f0": round(f0, 2), "p0": round(p0, 2) if p0 is not None else None,
        })
        rec["complete"] = 1 if all(rec[k] >= 0 for k in ("F1", "F2", "F3", "F4", "F5")) else 0
        if not rec["complete"]:
            rec["reason"] = "steps out of order"
        out.append(rec)
    return out

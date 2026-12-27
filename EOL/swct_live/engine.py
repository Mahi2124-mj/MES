"""SWCT element timing for YNC-SS Seat Track (SWCT process P3) from wrist positions + PLC cycle ends.

Pure logic, no I/O: the live service and the offline test both feed it.
Times are epoch seconds; wrist samples arrive at ~10 per second per camera (slot = 0.1 s).

Cameras: "04" = SS-04 (Seat Track-1), "05" = SS-05 (Seat Track-2), both 704x576.
Zones were marked on the camera views on 02-12-2026 and checked against video frame by frame.
"""
from __future__ import annotations

import numpy as np

SLOT = 0.1
CONF = 0.35
# PLC "cycle complete" arrives this long after the machine visibly stops (median over 33 cycles each, 02-12-2026)
PLC_DELAY = {"04": 1.59, "05": 1.48}

R = lambda *b: [tuple(b)]
ZONES = {
    "04": {
        "FIX": [(290, 140, 455, 345), (430, 265, 485, 335)],   # fixture + start button
        "FIXO": [(290, 140, 430, 345), (430, 140, 455, 265)],  # fixture only
        "BTN": [(430, 265, 485, 335)],                         # start button (near-left corner of the silver bin)
        "RED": [(320, 365, 445, 548)],                         # red ball-guide bin (core: one entry = one pick)
        "REDX": [(320, 365, 445, 548), (440, 400, 478, 480)],  # + the bin's right corner (first pick is often there)
        "SIL": [(485, 185, 565, 300)],                         # silver bin
        "REG": [(290, 140, 560, 576)],                         # operator's work area at Seat Track-1
    },
    "05": {
        "FIX": [(330, 220, 525, 440), (460, 420, 572, 505)],
        "FIXO": [(330, 220, 525, 420)],
        "BTN": [(460, 420, 572, 505)],                         # green start button box
        "RED": [(300, 482, 445, 576)],
        "REDX": [(290, 475, 455, 576)],
        "REG": [(280, 200, 620, 576)],
    },
}
BIT = {z: 1 << i for i, z in enumerate(["FIX", "FIXO", "BTN", "RED", "SIL", "REG", "REDX"])}

# SWCT P3 (Control_Board_Docs/9_swct.html, processData.p3) — manual / auto / walk seconds
SWCT = [
    ("E1", "Pick the input part by LH hand from stand LH side", 1.0, 0, 0),
    ("E2", "Unload the part from Seat Track-1 by RH hand & put on WIP stand", 1.0, 0, 0),
    ("E3", "Load the sub-assy part in m/c fixture by both hands", 1.4, 0, 0),
    ("E4", "Pick the ball guide, place on block by both hands", 5.3, 0, 0),
    ("E5", "Touch the start button by RH hand", 1.0, 17.0, 0),
    ("E6", "Pick the part from WIP stand & visual check for ball-guide damage", 1.4, 0, 0),
    ("E7", "Pick the new part from stand by LH hand", 1.1, 0, 0),
    ("E8", "Walk to Seat Track-2", 0, 0, 1.3),
    ("E9", "Put the new part from WIP stand by LH hand", 1.0, 0, 0),
    ("E10", "Put the unloaded part of Seat Track-1 on stand by RH hand", 1.0, 0, 0),
    ("E11", "Unload the part from Seat Track-2 by RH hand", 1.0, 0, 0),
    ("E12", "Part visual check for ball-guide damage by both hands", 2.1, 0, 0),
    ("E13", "Put the unloaded part on stand by RH hand", 1.0, 0, 0),
    ("E14", "Pick the new part from WIP stand by RH hand & load in m/c fixture", 2.1, 0, 0),
    ("E15", "Pick the ball guide, place on block by both hands", 4.8, 0, 0),
    ("E16", "Touch the push button by RH hand & walk to next cycle", 1.0, 17.0, 1.5),
]
# What the camera can time, in cycle order: (key, name, SWCT elements, SWCT seconds, where)
STEPS = [
    ("S1", "Pick input part", "E1", 1.0, "ST-1"),
    ("S2", "Unload + load", "E2-E3", 2.4, "ST-1"),
    ("S3", "Ball guides", "E4", 5.3, "ST-1"),
    ("S4", "Start button", "E5", 1.0, "ST-1"),
    ("S5", "WIP check + pick part", "E6-E7", 2.5, "ST-1"),
    ("S6", "Walk to ST-2", "E8", 1.3, "walk"),
    ("S7", "Put parts on stand", "E9-E10", 2.0, "ST-2"),
    ("S8", "Unload + load", "E11+E14", 3.1, "ST-2"),
    ("S9", "Ball guides", "E15", 4.8, "ST-2"),
    ("S10", "Start button", "E16", 1.0, "ST-2"),
    ("S11", "Visual check + put on stand", "E12-E13", 3.1, "ST-2"),   # done after the start, during machine time
    ("S12", "Walk to ST-1", "E16 walk", 1.5, "walk"),
]
MIN_LOAD = 0.8            # seconds: shortest real unload + load seen on video (02-12-2026)
STD_CYCLE = 29.0          # SWCT manual 26.2 + walk 2.8
STD_AUTO = 17.0


def zone_bits_wr(cam: str, wr) -> int:
    """Same as zone_bits, from the logged wrists [[left, right], ...] (lets old hand logs use new zones)."""
    return zone_bits(cam, [[None] * 9 + [l, r] for l, r in wr])


def zone_bits(cam: str, persons) -> int:
    """persons: [[[x, y, conf] x17], ...] keypoints. Returns the zones any wrist is in."""
    bits = 0
    zs = ZONES[cam]
    for kp in persons:
        for k in (9, 10):
            x, y, c = kp[k]
            if c <= CONF:
                continue
            for z, rects in zs.items():
                if any(a <= x <= cc and b <= y <= d for a, b, cc, d in rects):
                    bits |= BIT[z]
    return bits


class Tracks:
    """slot -> zone bits, per camera. Old slots are dropped by prune()."""

    def __init__(self):
        self.d = {"04": {}, "05": {}}

    def add(self, cam: str, t: float, bits: int) -> None:
        self.d[cam][int(round(t / SLOT))] = bits

    def prune(self, before: float) -> None:
        s = int(before / SLOT)
        for cam in self.d:
            for k in [k for k in self.d[cam] if k < s]:
                del self.d[cam][k]

    def max_gap(self, cam: str, ta: float, tb: float) -> float:
        """Longest stretch (s) without a timed frame between ta and tb."""
        s0, s1 = int(round(ta / SLOT)), int(round(tb / SLOT))
        d, last, g = self.d[cam], s0, 0
        for s in range(s0, s1):
            if s in d:
                g = max(g, s - last); last = s
        return max(g, s1 - last) * SLOT

    def latest(self, cam: str):
        return max(self.d[cam]) * SLOT if self.d[cam] else None

    def arr(self, cam: str, zone: str, ta: float, tb: float):
        s0, s1 = int(round(ta / SLOT)), int(round(tb / SLOT))
        if s1 <= s0:
            return s0, np.zeros(0, bool)
        d, b = self.d[cam], BIT[zone]
        a = np.zeros(s1 - s0, bool)
        last_v, last_s = False, -99                    # a sample holds until the next one (max 0.3 s): 8 fps / 4 fps safe
        for i, s in enumerate(range(s0 - 3, s1)):
            v = d.get(s)
            if v is not None:
                last_v, last_s = (v & b) != 0, s
            if s >= s0:
                a[s - s0] = last_v and s - last_s <= 2
        x = a.copy()                                   # fill 1-slot holes, drop 1-slot blips
        if len(a) > 2:
            x[1:-1] |= (~a[1:-1]) & a[:-2] & a[2:]
            y = x.copy()
            y[1:-1] &= ~((x[1:-1]) & ~x[:-2] & ~x[2:])
            x = y
        return s0, x


def _first(tr, cam, z, ta, tb):
    s0, a = tr.arr(cam, z, ta, tb)
    w = np.nonzero(a)[0]
    return (s0 + w[0]) * SLOT if len(w) else None


def _last(tr, cam, z, ta, tb):
    s0, a = tr.arr(cam, z, ta, tb)
    w = np.nonzero(a)[0]
    return (s0 + w[-1]) * SLOT if len(w) else None


def _runs(tr, cam, z, ta, tb, min_len=1, gap=0):
    """[(start, end)] of presence runs; runs closer than `gap` slots are merged."""
    s0, a = tr.arr(cam, z, ta, tb)
    out, st = [], None
    for i, v in enumerate(a):
        if v and st is None:
            st = i
        if not v and st is not None:
            out.append([st, i]); st = None
    if st is not None:
        out.append([st, len(a)])
    merged = []
    for r in out:
        if merged and r[0] - merged[-1][1] <= gap:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    return [((s0 + a_) * SLOT, (s0 + b_) * SLOT) for a_, b_ in merged if b_ - a_ >= min_len]


def _bg(tr, cam, ta, tb):
    """Ball-guide phase: (start, picks). Start = first hand in the bin incl. its corner; picks = entries into the
    bin core, +1 when the first pick was made at the corner (checked frame by frame, 02-12-2026)."""
    xs = _runs(tr, cam, "REDX", ta, tb, min_len=1, gap=2)
    if not xs:
        return None, 0
    start = xs[0][0]
    core = _runs(tr, cam, "RED", start, tb + 0.5, min_len=1, gap=2)
    n = len(core) + (1 if not core or core[0][0] - start > 0.5 else 0)
    return start, n


def _dwell_start(tr, cam, z, ta, tb, n=3):
    rs = _runs(tr, cam, z, ta, tb, min_len=n)
    return rs[0][0] if rs else None


def _run_containing(tr, cam, z, t, ta, tb, gap=10):
    for a, b in _runs(tr, cam, z, ta, tb, gap=gap):
        if a - SLOT <= t <= b + SLOT:
            return a, b
    return None


def _split_touch(tr, cam, ta, tb):
    """Fixture touches between ta and tb: first run = unload, later run = load.
    Returns (end of unload touch, start of load touch) or (None, None) if one continuous touch."""
    rs = _runs(tr, cam, "FIXO", ta, tb, min_len=1, gap=2)
    if len(rs) < 2:
        return None, None
    return rs[0][1], rs[-1][0]


def _start_press(tr, cam, ta, tb, off):
    """Start button press = the button-zone touch within 2 s after the hands last leave the fixture; if the button is
    hidden (arm in the way), the fixture exit + off. Later button-zone passes (WIP check at the silver bin) are not
    starts. Trained 02-12-2026 on 292 cycles against the fixed machine time (PLC end): ST-1 within +-0.5 s
    66.8 % -> 76.6 %, false late starts 3.7 % -> 0; fixture -> start 1.0 s, as on video."""
    fixo = _last(tr, cam, "FIXO", ta, tb)
    if fixo is None:
        return None
    runs = _runs(tr, cam, "BTN", fixo - 0.3, min(tb, fixo + 2.0), min_len=1, gap=1)
    return round(runs[-1][0] + 0.1, 2) if runs else round(fixo + off, 2)


def segment(tr: Tracks, e1: float, e1n: float, e2_list, prev_s1=None, prev_e2=None):
    """One operator cycle starting at Seat Track-1 after its PLC cycle end e1 (next ST-1 end e1n).
    Returns a dict of event times (None when not seen)."""
    ev = {"e1": e1, "e1n": e1n}
    lo = max(e1 - 2.5, (prev_s1 + 8) if prev_s1 else -1e18)
    a1 = _first(tr, "04", "FIX", lo, e1n - 10)
    ev["a1"] = a1
    if a1 is None:
        return ev
    s1 = _start_press(tr, "04", a1, e1n - 8, 0.6) or _last(tr, "04", "FIX", a1, e1n - 8)
    ev["s1"] = s1
    bg1, _ = _bg(tr, "04", a1 + MIN_LOAD, s1)   # unload + load takes >= 0.8 s; earlier red-bin passes = carrying the part
    ev["bg1"] = bg1
    if bg1 is not None:
        p1 = _last(tr, "04", "FIXO", bg1, s1) or bg1
        ev["p1"] = p1
        ev["n_bg1"] = _bg(tr, "04", bg1, p1)[1]
        ev["sil1"] = _first(tr, "04", "SIL", p1, s1)
        u_end, l_start = _split_touch(tr, "04", a1, bg1)
        ev["u1_end"], ev["l1_start"] = u_end, l_start
    reg = _run_containing(tr, "04", "REG", s1, s1 - 20, s1 + 15)
    ev["l1"] = reg[1] if reg else None
    if reg and reg[1] < s1:                     # start estimated past the moment he left: cap it
        s1 = ev["s1"] = round(reg[1], 2)
    # ST-2 machine cycle the operator works on in this cycle. When ST-2 runs about half a cycle ahead of ST-1
    # (B shift, 02-12-2026) the first candidate ended before the operator left ST-1 and leaves no time window
    # for the ST-2 visit; then the next ST-2 cycle is the right one.
    cands = [t for t in e2_list if a1 - 15 < t < e1n]
    e2 = e2n = None
    for cand in cands:
        nn = next((t for t in e2_list if t > cand + 5), None)
        if nn is None or nn - 10 > max(cand - 2.5, (s1 or a1) + 0.5):
            e2, e2n = cand, nn
            break
    if e2 is None and cands:
        e2 = cands[0]
        e2n = next((t for t in e2_list if t > e2 + 5), None)
    if e2 is None and ev.get("l1") is not None:
        # operator came back to ST-1 late (after a stop / absence): ST-2 finished > 15 s before his first ST-1 touch.
        # Take the last ST-2 end before he left ST-1 that the previous cycle did not use (03-12 review).
        late = [t for t in e2_list if a1 - 300 < t < ev["l1"] + 2 and (prev_e2 is None or t > prev_e2 + 5)]
        if late:
            e2 = late[-1]
            e2n = next((t for t in e2_list if t > e2 + 5), None)
            ev["e2_late"] = 1
    ev["e2"], ev["e2n"] = e2, e2n
    if e2 is None or e2n is None:
        return ev
    a2 = _first(tr, "05", "FIX", max(e2 - 2.5, s1 + 0.5), e2n - 10)
    ev["a2"] = a2
    if a2 is None:
        return ev
    # ST-2 start: the button is pressed after the last ball guide is taken from the red bin. The arm hides the
    # button box from this camera, so take the later of (last button-zone touch, end of last red-bin pick + 0.2 s).
    # Checked 02-12-2026 on 44 cycles: machine time spread 0.65 s -> 0.37 s with this rule.
    s2 = _start_press(tr, "05", a2, e2n - 8, 0.3)
    if s2 is None:
        btn = _last(tr, "05", "BTN", a2, e2n - 8)
        reds = _runs(tr, "05", "RED", a2, e2n - 8, min_len=2)
        red_end = reds[-1][1] + 0.2 if reds else None
        s2 = max(x for x in (btn, red_end) if x is not None) if (btn or red_end) else _last(tr, "05", "FIX", a2, e2n - 8)
    ev["s2"] = s2
    bg2, _ = _bg(tr, "05", a2 + MIN_LOAD, s2)
    ev["bg2"] = bg2
    if bg2 is not None:
        p2 = _last(tr, "05", "FIXO", bg2, s2) or bg2
        ev["p2"] = p2
        ev["n_bg2"] = _bg(tr, "05", bg2, p2)[1]
        u_end, l_start = _split_touch(tr, "05", a2, bg2)
        ev["u2_end"], ev["l2_start"] = u_end, l_start
    reg2 = _run_containing(tr, "05", "REG", a2, s1, a2 + 1)
    ev["arr2"] = max(reg2[0], ev["l1"]) if reg2 and ev.get("l1") else (reg2[0] if reg2 else None)
    reg2b = _run_containing(tr, "05", "REG", s2, s2 - 20, s2 + 15)
    if reg2b and reg2b[1] < s2:                 # start estimated past the moment he left: cap it (03-12 review)
        s2 = ev["s2"] = round(reg2b[1], 2)
    # No hand in the work area at the start: the operator pressed start and walked straight back (B shift, 02-12-2026,
    # checked on video). The visual check was done before the start, so S11 = 0 and the cycle still counts.
    ev["l2"] = reg2b[1] if reg2b else s2
    ev["l2_seen"] = 1 if reg2b else 0
    if ev.get("e2_late") and (e2n is None or e2n - s2 < 10.0):
        # late-arrival match gives an impossible ST-2 machine time (< 10 s): wrong ST-2 cycle, drop the ST-2 half
        for k in ("e2", "e2n", "a2", "s2", "bg2", "p2", "n_bg2", "u2_end", "l2_start", "arr2", "l2", "l2_seen"):
            ev[k] = None
        ev["e2_late"] = 0
    return ev


def arrival_st1(tr: Tracks, a1: float, after: float):
    r = _run_containing(tr, "04", "REG", a1, after, a1 + 1)
    return max(r[0], after) if r else None


def steps(ev: dict, nxt: dict | None):
    """Step durations (seconds) for one cycle (arrival at ST-1 -> next arrival at ST-1).
    ev = this cycle's events, nxt = the next cycle's events (for the walk back and the cycle time)."""
    g = lambda a, b: (round(b - a, 2) if a is not None and b is not None and b >= a else None)
    o = {}
    t_m1 = ev["e1"] - PLC_DELAY["04"]
    arr1 = ev.get("arr1")
    if arr1 is not None and ev.get("a1") is not None:
        o["wait_op1"] = g(arr1, t_m1) if arr1 < t_m1 else 0.0          # operator waits for ST-1 to stop
        o["S1"] = g(max(arr1, t_m1), ev["a1"]) if ev["a1"] > max(arr1, t_m1) else 0.0
    o["S2"] = g(ev.get("a1"), ev.get("bg1"))
    if ev.get("u1_end") is not None:                                   # finer: unload touch / hands away / load touch
        o["S2_unload"] = g(ev["a1"], ev["u1_end"]); o["S2_away"] = g(ev["u1_end"], ev["l1_start"])
        o["S2_load"] = g(ev["l1_start"], ev.get("bg1"))
    o["S3"] = g(ev.get("bg1"), ev.get("p1"))
    o["S4"] = g(ev.get("p1"), ev.get("s1"))
    o["silver1"] = 1 if ev.get("sil1") is not None else 0
    o["S5"] = g(ev.get("s1"), ev.get("l1"))
    o["S6"] = g(ev.get("l1"), ev.get("arr2"))
    if ev.get("e2") is not None and ev.get("arr2") is not None and ev.get("a2") is not None:
        t_m2 = ev["e2"] - PLC_DELAY["05"]
        o["wait_op2"] = g(ev["arr2"], t_m2) if ev["arr2"] < t_m2 else 0.0
        o["S7"] = g(max(ev["arr2"], t_m2), ev["a2"]) if ev["a2"] > max(ev["arr2"], t_m2) else 0.0
    o["S8"] = g(ev.get("a2"), ev.get("bg2"))
    if ev.get("u2_end") is not None:
        o["S8_unload"] = g(ev["a2"], ev["u2_end"]); o["S8_away"] = g(ev["u2_end"], ev["l2_start"])
        o["S8_load"] = g(ev["l2_start"], ev.get("bg2"))
    o["S9"] = g(ev.get("bg2"), ev.get("p2"))
    o["S10"] = g(ev.get("p2"), ev.get("s2"))
    o["S11"] = g(ev.get("s2"), ev.get("l2"))
    if ev.get("l2_seen") == 0:
        o["S11_left_at_start"] = 1
    if nxt and nxt.get("arr1") is not None:
        o["S12"] = g(ev.get("l2"), nxt["arr1"])
        o["cycle"] = g(arr1, nxt["arr1"])
    o["n_bg1"], o["n_bg2"] = ev.get("n_bg1"), ev.get("n_bg2")
    if o.get("S3") and ev.get("n_bg1"):
        o["per_bg1"] = round(o["S3"] / ev["n_bg1"], 2)
    if o.get("S9") and ev.get("n_bg2"):
        o["per_bg2"] = round(o["S9"] / ev["n_bg2"], 2)
    o["auto1"] = g(ev.get("s1"), ev.get("e1n"))
    o["auto2"] = g(ev.get("s2"), ev.get("e2n"))
    o["motion1"] = g(ev.get("s1"), ev["e1n"] - PLC_DELAY["04"]) if ev.get("s1") else None
    o["motion2"] = g(ev.get("s2"), ev["e2n"] - PLC_DELAY["05"]) if ev.get("s2") and ev.get("e2n") else None
    o["idle_m1"] = g(t_m1, ev.get("a1"))
    if ev.get("e2") is not None:
        o["idle_m2"] = g(ev["e2"] - PLC_DELAY["05"], ev.get("a2"))
    o["manual1"] = g(ev.get("a1"), ev.get("s1"))
    o["manual2"] = g(ev.get("a2"), ev.get("s2"))
    keys = ["S%d" % i for i in range(1, 13)]
    o["complete"] = all(o.get(k) is not None for k in keys if k != "S7") and o.get("cycle") is not None
    return o

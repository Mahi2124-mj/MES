"""Overnight audit of SWCT Live: checks every new cycle, flags doubtful ones, keeps frame sheets from the stored
cycle clips (never the cameras), and writes a morning report.

Run: python audit.py            (by a user timer every 15 min; read-only on swct.sqlite; nice 19)
Out: data/audit/YYYYMMDD.jsonl, data/audit/frames/YYYYMMDD/*.jpg, data/audit/report.html, data/audit/summary.json
"""
import datetime as dt
import io
import json
import os
import random
import sqlite3
import statistics as st
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as E  # noqa: E402

DATA = os.path.join(HERE, "data")
AUD = os.path.join(DATA, "audit")
STATE = os.path.join(AUD, "state.json")
STOP_AFTER = dt.datetime(2026, 12, 4, 9, 30)       # temporary: 03-12 production day + night
MAX_SHEETS = 8                                     # frame sheets per run (keeps the load tiny)
SPEC = {k: std for k, _n, _e, std, _w in E.STEPS}
NAME = {k: n for k, n, _e, _s, _w in E.STEPS}

os.makedirs(AUD, exist_ok=True)
try:
    os.nice(19)
except Exception:
    pass


def hms(t):
    return dt.datetime.fromtimestamp(t).strftime("%H:%M:%S")


def flags_for(st_, ev, med):
    f = []
    miss = [k for k in SPEC if k != "S7" and not isinstance(st_.get(k), (int, float))]
    if miss:
        f.append("incomplete:" + ",".join(miss))
    cyc = st_.get("cycle")
    if isinstance(cyc, (int, float)):
        if cyc > 45:
            f.append(f"stop:{cyc:.0f}s")
        elif cyc < 18:
            f.append(f"too_short:{cyc:.1f}s")
    for k, m in (("auto1", med.get("auto1")), ("auto2", med.get("auto2"))):
        v = st_.get(k)
        if isinstance(v, (int, float)) and m and abs(v - m) > 1.0 and (not cyc or cyc <= 45):
            # longer = the machine really ran longer (seen on video 02-12-2026); shorter = start timed too late
            f.append(f"{'machine_slow' if v > m else 'start_suspect'}_{k[-1]}:{v - m:+.1f}s")
    for k, spec in SPEC.items():
        v = st_.get(k)
        if isinstance(v, (int, float)) and v > max(3 * spec, spec + 4) and (not cyc or cyc <= 45):
            f.append(f"long_{k}:{v:.1f}s")
    for k in ("n_bg1", "n_bg2"):
        v = st_.get(k)
        if isinstance(v, (int, float)) and not 3 <= v <= 5:
            f.append(f"picks_{k[-1]}:{v}")
    if st_.get("S11_left_at_start"):
        f.append("left_at_start")
    if ev.get("e2") is None:
        f.append("no_st2_plc")
    return f


WIN = {"S1": ("04", "arr1", "a1"), "S2": ("04", "a1", "bg1"), "S3": ("04", "bg1", "p1"), "S4": ("04", "p1", "s1"),
       "S5": ("04", "s1", "l1"), "S6": ("both", "l1", "arr2"), "S7": ("05", "arr2", "a2"), "S8": ("05", "a2", "bg2"),
       "S9": ("05", "bg2", "p2"), "S10": ("05", "p2", "s2"), "S11": ("05", "s2", "l2"), "S12": ("both", "l2", "arr1_next")}


def window(tag, ev):
    """Camera and time window that shows the flagged step (so the sheet is readable)."""
    if tag.startswith("long_"):
        cam, a, b = WIN.get(tag[5:], ("both", "arr1", "arr1_next"))
    elif tag.endswith("_1"):
        cam, a, b = "04", "p1", "l1"
    elif tag.endswith("_2"):
        cam, a, b = "05", "p2", "l2"
    elif tag == "control":
        cam, a, b = "05", "a2", "l2"
    else:
        cam, a, b = "both", "arr1", "arr1_next"
    t0, t1 = ev.get(a), ev.get(b)
    if t0 is None or t1 is None or t1 <= t0:
        cam, t0, t1 = "both", ev.get("arr1") or ev["e1"], ev.get("arr1_next") or ev["e1"] + 30
    return cam, t0 - 1.0, min(t1 + 1.0, t0 + 25)


def sheet(e1, rd, ev, tag):
    """Frames of the flagged step from the stored cycle clip: one camera at half size (both cameras at quarter size)."""
    day = dt.datetime.fromtimestamp(e1).strftime("%Y%m%d")      # clips are filed by calendar date
    clip = os.path.join(DATA, "clips", day, f"{round(e1, 2):.2f}.mp4")
    meta = os.path.join(DATA, "clips", day, f"{round(e1, 2):.2f}.json")
    if not (os.path.exists(clip) and os.path.exists(meta)):
        return None
    from PIL import Image, ImageDraw
    m = json.load(open(meta))
    cam, t0, t1 = window(tag, ev)
    crop = {"04": "crop=704:576:0:0,scale=352:-1", "05": "crop=704:576:704:0,scale=352:-1", "both": "scale=704:-1"}[cam]
    fps = 3 if cam != "both" else 2
    raw = subprocess.run(["nice", "-n", "19", "ffmpeg", "-v", "error", "-ss", f"{max(0, t0 - m['start']):.2f}", "-t", f"{t1 - t0:.2f}",
                          "-i", clip, "-vf", f"fps={fps},{crop}", "-f", "image2pipe", "-vcodec", "png", "-"],
                         capture_output=True, timeout=120).stdout
    ims, i = [], 0
    while True:
        j = raw.find(b"\x89PNG", i + 1)
        chunk = raw[i:j] if j > 0 else raw[i:]
        if chunk.startswith(b"\x89PNG"):
            ims.append(Image.open(io.BytesIO(chunk)).convert("RGB"))
        if j < 0:
            break
        i = j
    if not ims:
        return None
    cols = 6 if cam != "both" else 3
    w, h = ims[0].size
    out = Image.new("RGB", (cols * w, ((len(ims) + cols - 1) // cols) * h), "black")
    d = ImageDraw.Draw(out)
    for n, im in enumerate(ims):
        x, y = (n % cols) * w, (n // cols) * h
        out.paste(im, (x, y))
        d.rectangle([x, y, x + 64, y + 13], fill="black")
        d.text((x + 2, y + 1), f"{t0 - e1 + n / fps:5.1f}s", fill="yellow")
    folder = os.path.join(AUD, "frames", day)
    os.makedirs(folder, exist_ok=True)
    fn = os.path.join(folder, f"{hms(e1).replace(':', '')}_{tag}_cam{cam}.jpg")
    out.save(fn, quality=72)
    return os.path.relpath(fn, AUD)


def main():
    if dt.datetime.now() > STOP_AFTER:
        return
    state = json.load(open(STATE)) if os.path.exists(STATE) else {"last_created": time.time() - 3 * 3600, "sampled": []}
    c = sqlite3.connect(f"file:{os.path.join(DATA, 'swct.sqlite')}?mode=ro", uri=True, timeout=30)
    rows = c.execute("SELECT e1, record_date, shift, events, steps, complete, created FROM cycles "
                     "WHERE created > ? ORDER BY e1", (state["last_created"],)).fetchall()
    recent = [json.loads(s) for (s,) in c.execute("SELECT steps FROM cycles ORDER BY e1 DESC LIMIT 60")]
    med = {}
    for k in ("auto1", "auto2"):
        v = [x[k] for x in recent if isinstance(x.get(k), (int, float)) and (x.get("cycle") or 0) <= 45]
        med[k] = st.median(v) if len(v) >= 10 else None
    made = 0
    sampled = set(state.get("sampled", []))
    for e1, rd, sh, ev, s_, comp, created in rows:
        ev, s_ = json.loads(ev), json.loads(s_)
        fl = flags_for(s_, ev, med)
        hour = f"{rd} {hms(e1)[:2]}"
        rec = {"e1": e1, "t": hms(e1), "date": rd, "shift": sh, "complete": comp, "cycle": s_.get("cycle"), "flags": fl,
               "steps": {k: s_.get(k) for k in list(SPEC) + ["auto1", "auto2", "n_bg1", "n_bg2", "wait_op1", "wait_op2"]}}
        serious = [f for f in fl if not f.startswith(("left_at_start", "stop:", "picks_"))]   # pick counts are not reliable
        tag = None
        if serious and made < MAX_SHEETS:
            tag = serious[0].split(":")[0]
        elif not fl and hour not in sampled and random.random() < 0.15 and made < MAX_SHEETS:
            tag = "control"; sampled.add(hour)
        if tag:
            try:
                rec["sheet"] = sheet(e1, rd, ev, tag)
                made += 1
            except Exception as e:
                rec["sheet_error"] = repr(e)
        with open(os.path.join(AUD, f"{rd.replace('-', '')}.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        state["last_created"] = max(state["last_created"], created)
    # PLC cycles that never became a stored cycle (missed by the timer)
    since = time.time() - 3 * 3600
    plc = [t for (t,) in c.execute("SELECT ts FROM plc WHERE sub=13 AND ts > ? ORDER BY ts", (since,))]
    import bisect
    have = sorted(e for (e,) in c.execute("SELECT e1 FROM cycles WHERE e1 > ?", (since - 60,)))
    def stored(t):
        i = bisect.bisect_left(have, t - 0.05)
        return i < len(have) and abs(have[i] - t) <= 0.05
    missed = [t for t in plc[:-3] if not stored(t)]
    state["sampled"] = sorted(sampled)[-48:]
    state["missed_last_3h"] = len(missed)
    json.dump(state, open(STATE, "w"))
    report()


def report():
    """Hour-by-hour table + flagged cycles with their frame sheets (newest production day)."""
    files = sorted(f for f in os.listdir(AUD) if f.endswith(".jsonl"))
    recs = []
    for fn in files[-2:]:
        for ln in open(os.path.join(AUD, fn)):
            try:
                recs.append(json.loads(ln))
            except Exception:
                pass
    by_hour = {}
    for r in recs:
        h = f"{r['date']} {r['t'][:2]}:00"
        b = by_hour.setdefault(h, {"n": 0, "complete": 0, "flags": {}})
        b["n"] += 1
        b["complete"] += 1 if r["complete"] else 0
        for f in r["flags"]:
            k = f.split(":")[0]
            b["flags"][k] = b["flags"].get(k, 0) + 1
    summ = {"updated": dt.datetime.now().strftime("%d-%m-%Y %H:%M"), "hours": by_hour,
            "cycles": len(recs), "complete": sum(1 for r in recs if r["complete"])}
    json.dump(summ, open(os.path.join(AUD, "summary.json"), "w"), indent=1)
    rows = "".join(f"<tr><td>{h}</td><td>{b['n']}</td><td>{b['complete']}</td><td>{100 * b['complete'] / max(1, b['n']):.0f}%</td>"
                   f"<td>{', '.join(f'{k} {v}' for k, v in sorted(b['flags'].items(), key=lambda x: -x[1]))}</td></tr>"
                   for h, b in sorted(by_hour.items(), key=lambda x: (x[0][:10], (int(x[0][11:13]) + 24) if int(x[0][11:13]) < 8 else int(x[0][11:13]))))
    shots = "".join(f"<div><p>{r['date']} {r['t']} · {', '.join(r['flags']) or 'control (no flag)'}</p>"
                    f"<img src='{r['sheet']}' loading='lazy'></div>" for r in recs if r.get("sheet"))
    html = (f"<!doctype html><meta charset='utf-8'><title>SWCT audit</title><style>body{{font:13px sans-serif;margin:16px}}"
            f"table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:3px 8px}}img{{max-width:100%}}</style>"
            f"<h2>SWCT Live audit — updated {summ['updated']}</h2><p>{summ['cycles']} cycles checked, {summ['complete']} fully timed.</p>"
            f"<table><tr><th>Hour</th><th>Cycles</th><th>Complete</th><th>%</th><th>Flags</th></tr>{rows}</table><h3>Frame sheets</h3>{shots}")
    open(os.path.join(AUD, "report.html"), "w").write(html)


if __name__ == "__main__":
    main()

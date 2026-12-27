"""SWCT night study, every night (13-12-2026): pose (yolo11n-pose, CPU only) for all operator-view cameras in
cameras.json, in rotation, from the CMS recordings of the last working day. Read-only on the recordings and the DB.

Each night (timer 04:00, stops itself at STOP_AT 07:55):
- Round r uses window WINDOWS[(r - 1) % 2]: A shift 10:30-11:00, then B shift 21:30-22:00, then A again ...
- Sample day = the latest of yesterday / the day before / 3 days back whose window is still on disk and where the plant
  ran (>= PLANT_MIN PLC parts in that half hour), so Sunday and holidays are skipped.
- A camera runs only if its machines (or its line) made parts in the window; otherwise it waits for another night.
- A camera starts only if it can finish before STOP_AT (time learned per camera; first guess from the frame size).
- Done = a person was seen in >= SEEN_MIN of the frames. An empty view twice in a round, no recording 3 times, an
  error 3 times or the machine idle on 5 sample days = skipped for that round (state.json keeps the reason).
  When only idle-line cameras are left, the round ends at once and the next round (other window) tries them.
- When every camera is done or skipped, the next round starts with the other window.
Output: pose/<sample date>/<key>_<HHMM>.jsonl (same format as the pilot) + one line per camera in pose/index.jsonl.
Pilot cameras sampled on 11-12-2026 (pose/2026-12-11/<key>.jsonl) count as done in round 1.
Env: WORKERS (6), THR (2 torch threads each), STOP_AT (07:55), DRY=1 (only print the plan)."""
import os, sys, json, time, glob, re, ast, subprocess, datetime as dt

D = os.path.dirname(os.path.abspath(__file__))
EOL = os.path.dirname(D)
PY = "/home/server/Bin-Filling/.venv/bin/python"
V = "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos"
WINDOWS = [("10:30:00", "11:00:00"), ("21:30:00", "22:00:00")]
WORKERS = int(os.getenv("WORKERS", "6"))
THR = os.getenv("THR", "2")
FPS = "8"
PLANT_MIN = 3000      # PLC parts plant-wide in the half hour (a working day has ~13000)
CAM_MIN = 10          # parts on the camera's machines in the half hour
SEEN_MIN = 0.2        # share of frames with a person
DRY = os.getenv("DRY") == "1"
STATE = os.path.join(D, "state.json")
os.makedirs(os.path.join(D, "logs"), exist_ok=True)
now = dt.datetime.now()
hh, mm = (int(x) for x in os.getenv("STOP_AT", "07:55").split(":"))
stop = now.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
log = sys.stdout if DRY else open(os.path.join(D, "logs", f"rotation_{now:%Y-%m-%d}.log"), "a", buffering=1)


def say(*a):
    log.write(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a) + "\n")


def save(st):
    if DRY:
        return
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE)


def db():
    import psycopg2
    cfg = {}
    for n in ast.parse(open(os.path.join(EOL, "swct_live", "swct_live.py")).read()).body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DB_CFG":
            cfg = eval(compile(ast.Expression(n.value), "cfg", "eval"), {"os": os, "int": int, "dict": dict})
    cfg.update(connect_timeout=5, application_name="swct_night (read-only)",
               options="-c default_transaction_read_only=on -c statement_timeout=20000")
    return psycopg2.connect(**cfg)


def ts_files():
    """{cam_id: [start epoch s, ...]} of the CMS recordings on disk."""
    out = {}
    rx = re.compile(r"^cam_(.+)_(\d{13})\.ts$")
    for e in os.scandir(V):
        m = rx.match(e.name)
        if m:
            out.setdefault(m.group(1), []).append(int(m.group(2)) / 1000)
    for v in out.values():
        v.sort()
    return out


def covered(starts, a):
    """True if a recording file started at or before the window start (files are 30 min, new one when one ends)."""
    return bool(starts) and starts[0] <= a + 60


def size_class(c):
    px = (c.get("w") or 704) * (c.get("h") or 576)
    return 0 if px <= 704 * 576 else 1 if px <= 1280 * 1048 else 2


def first_guess(c, learned=None):
    """Wall seconds per sample minute for a camera not run yet: the slowest camera of the same frame size measured so
    far (14-12: 2304x1296 took 70-89 s, the fixed guess was 170), else the pilot figure (704x576 with 4 running:
    ~110 s), more for big frames (decode)."""
    if learned and size_class(c) in learned:
        return learned[size_class(c)]
    return (120, 140, 170)[size_class(c)]


def main():
    cams = json.load(open(os.path.join(D, "cameras.json")))["cameras"]
    keys = {c["key"] for c in cams}
    if os.path.exists(STATE):
        st = json.load(open(STATE))
    else:
        st = {"round": 1, "done": {}, "tries": {}, "skipped": {}, "spm": {}}
        for c in cams:      # pilot cameras: sampled 11-12-2026 10:30-11:30
            if c.get("pilot") and os.path.exists(os.path.join(D, "pose", "2026-12-11", c["key"] + ".jsonl")):
                st["done"][c["key"]] = {"date": "2026-12-11", "window": "10:30-11:30", "pilot": True}
    if stop - time.time() < 1200:
        say("too late to start (stop at", os.getenv("STOP_AT", "07:55") + ")"); return
    pending = [c for c in cams if c["key"] not in st["done"] and c["key"] not in st["skipped"]]
    # Only cameras whose line did not run in this round's window are left (e.g. YJC_SS at 10:30): don't spend whole
    # nights waiting for them - the next round uses the other shift's window and tries every camera again.
    if pending and all(st["tries"].get(c["key"], {}).get("idle") for c in pending):
        w0 = WINDOWS[(st["round"] - 1) % len(WINDOWS)][0][:5]
        for c in pending:
            st["skipped"][c["key"]] = f"line not running in the {w0} window ({st['tries'][c['key']]['idle']} sample days)"
        say("only idle-line cameras left, moved to the next round:", [c["key"] for c in pending])
        pending = []
    if not pending:
        say(f"round {st['round']} complete: {len(st['done'])} done, {len(st['skipped'])} skipped; next round")
        st = {"round": st["round"] + 1, "done": {}, "tries": {}, "skipped": {}, "spm": st.get("spm", {}),
              "last_round": {"round": st["round"], "done": len(st["done"]), "skipped": st["skipped"]}}
        save(st)
        pending = list(cams)
    w_from, w_to = WINDOWS[(st["round"] - 1) % len(WINDOWS)]
    files = ts_files()
    con = db(); cur = con.cursor()
    day = a = b = None
    for back in (1, 2, 3):
        d = (now - dt.timedelta(days=back)).date()
        a_ = dt.datetime.combine(d, dt.time.fromisoformat(w_from)).timestamp()
        b_ = dt.datetime.combine(d, dt.time.fromisoformat(w_to)).timestamp()
        if b_ > time.time() - 3600:
            continue
        on_disk = sum(1 for c in pending if covered(files.get(c["cam"], []), a_))
        cur.execute("select count(*) from mes_submachine_ct_log where ts_end >= to_timestamp(%s) and ts_end < to_timestamp(%s)", (a_, b_))
        parts = cur.fetchone()[0]
        say(f"candidate {d} {w_from[:5]}-{w_to[:5]}: plant parts {parts}, pending cameras with recording {on_disk}/{len(pending)}")
        if parts >= PLANT_MIN and on_disk:
            day, a, b = d, a_, b_
            break
    if day is None:
        say("no working day with recordings in reach; nothing to do tonight"); con.close(); return
    cur.execute("""select sub_plc_id, line_name, count(*) from mes_submachine_ct_log
                   where ts_end >= to_timestamp(%s) and ts_end < to_timestamp(%s) group by 1, 2""", (a, b))
    by_sub, by_line = {}, {}
    for sub, line, n in cur.fetchall():
        by_sub[sub] = by_sub.get(sub, 0) + n
        by_line[line] = by_line.get(line, 0) + n
    cur.execute("select distinct sub_plc_id from mes_submachine_ct_log where ts_end > now() - interval '7 days'")
    seen_subs = {r[0] for r in cur.fetchall()}
    con.close()

    tag = w_from[:2] + w_from[3:5]
    out_dir = os.path.join(D, "pose", day.isoformat())
    os.makedirs(out_dir, exist_ok=True)
    jobs = []
    for c in pending:
        if not covered(files.get(c["cam"], []), a):
            t = st["tries"].setdefault(c["key"], {}); t["norec"] = t.get("norec", 0) + 1
            say("no recording for the window:", c["key"])
            if t["norec"] >= 3:
                st["skipped"][c["key"]] = f"no recording 3 nights (last {day} {w_from[:5]})"
            continue
        checkable = bool(c.get("check_lines")) or any(s in seen_subs for s in c["subs"])
        n_sub = sum(by_sub.get(s, 0) for s in c["subs"])
        n_line = sum(by_line.get(l, 0) for l in c.get("check_lines", []))
        if checkable and n_sub < CAM_MIN and n_line < 5 * CAM_MIN:
            t = st["tries"].setdefault(c["key"], {}); t["idle"] = t.get("idle", 0) + 1
            say(f"line idle in the window ({n_sub} machine / {n_line} line parts), next night:", c["key"])
            if t["idle"] >= 5:
                st["skipped"][c["key"]] = f"machine not running on 5 sample days (last {day} {w_from[:5]})"
            continue
        jobs.append(c)
    save(st)
    say(f"round {st['round']}, sample {day} {w_from[:5]}-{w_to[:5]}: {len(jobs)} cameras to run, {WORKERS} at a time,"
        f" stop at {os.getenv('STOP_AT', '07:55')}")
    learned = {}
    for c in cams:
        if c["key"] in st["spm"]:
            k = size_class(c)
            learned[k] = max(learned.get(k, 0), st["spm"][c["key"]])
    if DRY:
        for c in jobs:
            print(f"  {c['key']:40s} {c['w']}x{c['h']} est {st['spm'].get(c['key'], first_guess(c, learned)) * (b - a) / 60 / 60:.0f} min")
        return

    run = []
    def est(c):
        return st["spm"].get(c["key"], first_guess(c, learned)) * (b - a) / 60 * 1.1
    while jobs or run:
        while jobs and len(run) < WORKERS:
            fit = [c for c in jobs if time.time() + est(c) < stop]
            if not fit:
                say("no camera can finish before the stop time; left for the next nights:", [c["key"] for c in jobs])
                jobs = []; break
            c = fit[0]; jobs.remove(c)
            out = os.path.join(out_dir, f"{c['key']}_{tag}.jsonl")
            env = dict(os.environ, THR=THR, FPS=FPS, CROP=",".join(str(v) for v in c["crop"]), CUDA_VISIBLE_DEVICES="")
            lf = open(os.path.join(D, "logs", f"{day}_{c['key']}_{tag}.log"), "a")
            p = subprocess.Popen(["nice", "-n", "19", PY, "-I", os.path.join(D, "pose_run.py"), c["cam"], day.isoformat(),
                                  w_from, w_to, out], stdout=lf, stderr=subprocess.STDOUT, env=env)
            run.append((p, c, lf, out, time.time())); say("started", c["key"], "pid", p.pid, f"(est {est(c) / 60:.0f} min)")
        time.sleep(5)
        for item in run[:]:
            p, c, lf, out, t0 = item
            if p.poll() is None:
                continue
            run.remove(item); lf.close()
            secs = time.time() - t0
            t = st["tries"].setdefault(c["key"], {})
            if p.returncode == 0 and os.path.exists(out):
                n = seen = 0
                for line in open(out):
                    n += 1
                    if '"p":[]' not in line:
                        seen += 1
                share = seen / n if n else 0
                spm = secs / ((b - a) / 60)
                st["spm"][c["key"]] = round(spm if c["key"] not in st["spm"] else 0.5 * st["spm"][c["key"]] + 0.5 * spm, 1)
                with open(os.path.join(D, "pose", "index.jsonl"), "a") as ix:
                    ix.write(json.dumps({"key": c["key"], "cam": c["cam"], "round": st["round"], "date": day.isoformat(),
                                         "window": f"{w_from[:5]}-{w_to[:5]}", "frames": n, "seen": round(share, 3),
                                         "secs": round(secs), "file": os.path.relpath(out, D)}) + "\n")
                if share >= SEEN_MIN:
                    st["done"][c["key"]] = {"date": day.isoformat(), "window": f"{w_from[:5]}-{w_to[:5]}", "frames": n,
                                            "seen": round(share, 3)}
                    say(f"finished {c['key']}: {n} frames, person in {share:.0%}, {secs / 60:.0f} min")
                else:
                    t["empty"] = t.get("empty", 0) + 1
                    say(f"finished {c['key']} but a person only in {share:.0%} of frames (empty view {t['empty']}x)")
                    if t["empty"] >= 2:
                        st["skipped"][c["key"]] = f"no operator seen twice (last {day} {w_from[:5]}, {share:.0%})"
            elif p.returncode == 2:
                t["norec"] = t.get("norec", 0) + 1; say("no recording:", c["key"])
                if t["norec"] >= 3:
                    st["skipped"][c["key"]] = f"no recording 3 nights (last {day} {w_from[:5]})"
            else:
                t["error"] = t.get("error", 0) + 1; say("FAILED", c["key"], "rc", p.returncode, "- see its log")
                if t["error"] >= 3:
                    st["skipped"][c["key"]] = f"failed 3 times (rc {p.returncode})"
            save(st)
        if time.time() > stop:
            for p, c, lf, out, t0 in run:
                p.terminate(); say("STOPPED at the stop time:", c["key"])
            for p, c, lf, out, t0 in run:
                try:
                    p.wait(30)
                except subprocess.TimeoutExpired:
                    p.kill()
                lf.close()
                if os.path.exists(out + ".part"):
                    os.remove(out + ".part")      # unfinished; the camera runs again on another night
            break
    left = [c["key"] for c in cams if c["key"] not in st["done"] and c["key"] not in st["skipped"]]
    say(f"night done: round {st['round']} has {len(st['done'])} done, {len(st['skipped'])} skipped, {len(left)} left")
    save(st)


if __name__ == "__main__":
    main()

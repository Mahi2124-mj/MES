"""SWCT night study pilot driver. Runs pose_run.py for every camera in stations.json, WORKERS at a time,
and stops everything at STOP_AT (default 07:55) so the day shift never shares the CPU with it.
Usage: run_night.py <YYYY-MM-DD> [HH:MM:SS from] [HH:MM:SS to]   (defaults: stations.json sample window)"""
import sys, os, json, time, subprocess, datetime as dt
D = os.path.dirname(os.path.abspath(__file__))
PY = "/home/server/Bin-Filling/.venv/bin/python"
cfg = json.load(open(os.path.join(D, "stations.json")))
day = sys.argv[1]
t_from = sys.argv[2] if len(sys.argv) > 2 else cfg["sample"]["from"]
t_to = sys.argv[3] if len(sys.argv) > 3 else cfg["sample"]["to"]
WORKERS = int(os.getenv("WORKERS", "4"))
hh, mm = (int(x) for x in os.getenv("STOP_AT", "07:55").split(":"))
stop = dt.datetime.now().replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
out_dir = os.path.join(D, "pose", day); os.makedirs(out_dir, exist_ok=True)
log = open(os.path.join(D, "logs", f"night_{day}.log"), "a", buffering=1)
def say(*a): log.write(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a) + "\n")
if stop - time.time() < 600:
    say("too late to start, stop time", os.getenv("STOP_AT", "07:55")); sys.exit(0)
jobs = [c for s in cfg["stations"] for c in s["cams"] if not os.path.exists(os.path.join(out_dir, c["key"] + ".jsonl"))]
say(f"start {day} {t_from}-{t_to}: {len(jobs)} cameras, {WORKERS} at a time, stop at {os.getenv('STOP_AT', '07:55')}")
run = []
while jobs or run:
    while jobs and len(run) < WORKERS:
        c = jobs.pop(0)
        env = dict(os.environ, THR=os.getenv("THR", "2"), FPS=str(cfg["sample"].get("fps", 8)), CROP=",".join(str(v) for v in c["crop"]), CUDA_VISIBLE_DEVICES="")
        lf = open(os.path.join(D, "logs", f"{day}_{c['key']}.log"), "a")
        p = subprocess.Popen(["nice", "-n", "19", PY, "-I", os.path.join(D, "pose_run.py"), c["cam"], day, t_from, t_to,
                              os.path.join(out_dir, c["key"] + ".jsonl")], stdout=lf, stderr=subprocess.STDOUT, env=env)
        run.append((p, c, lf)); say("started", c["key"], "pid", p.pid)
    time.sleep(5)
    for p, c, lf in run[:]:
        if p.poll() is not None:
            say("finished", c["key"], "rc", p.returncode); lf.close(); run.remove((p, c, lf))
    if time.time() > stop:
        for p, c, lf in run:
            p.terminate(); say("STOPPED at deadline", c["key"])
        for p, c, lf in run:
            try: p.wait(30)
            except subprocess.TimeoutExpired: p.kill()
        say("deadline reached; unfinished cameras left:", [c["key"] for p, c, lf in run] + [c["key"] for c in jobs]); break
say("all done")

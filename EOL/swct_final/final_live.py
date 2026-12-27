"""SWCT Live — YNC-SS FINAL INSPECTION. Times every Final cycle step by step from the CMS recording + the line's PLC.

Read-only towards the CMS recordings, the PLC table (energydb) and the MES (login check). Writes only under
swct_final/data. Listens on 127.0.0.1:7491; the page is the "Final inspection" tab of SWCT Live (:7490), which
passes /api/final/* through, so the MES login and the MES /swct/ frame work unchanged. Started 07-12-2026.
"""
import datetime as dt
import json
import multiprocessing as mp
import os
import queue
import re
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import final_engine as E

_PF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "params.json")
if os.path.exists(_PF):                       # trained rules (tools/train.py); defaults in final_engine.P otherwise
    try:
        E.P.update({k: v for k, v in json.load(open(_PF)).items() if not k.startswith("_")})
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
os.makedirs(os.path.join(DATA, "pose"), exist_ok=True)
PORT = int(os.getenv("SWCTF_PORT", "7491"))
BIND = os.getenv("SWCTF_BIND", "127.0.0.1")
VIDEO_ROOT = os.getenv("SWCTF_VIDEO_ROOT", "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos")
MODEL = os.getenv("SWCTF_MODEL", os.path.join(os.path.dirname(HERE), "swct_live", "models", "yolo11n-pose.pt"))
CAM = os.getenv("SWCTF_CAM", "cam_final_inspection_1784645338")       # YNC_SS_FINAL, 1280x1048
PLC_TABLE = "ync_dashboard_complete_ct_log"                              # YNC-SS Final = the line's main counter
FPS = float(os.getenv("SWCTF_FPS", "8"))
CROP = (300, 150, 1280, 1048)
IMGSZ = int(os.getenv("SWCTF_IMGSZ", "576"))
THREADS = int(os.getenv("SWCTF_THREADS", "3"))
MES_API = os.getenv("SWCTF_MES_API", "http://127.0.0.1:8080")
BUF_MIN = 40            # minutes of pose frames kept in memory (and reloaded from the log after a restart)
POSE_KEEP_DAYS = 7
def _db_cfg():
    """Same read-only DB settings as SWCT Live; taken from its source at start-up so no second copy of the login
    is kept here. DB_* environment variables win when set."""
    import ast
    cfg = {}
    try:
        src = os.path.join(os.path.dirname(HERE), "swct_live", "swct_live.py")
        for n in ast.parse(open(src).read()).body:
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DB_CFG":
                cfg = eval(compile(ast.Expression(n.value), "cfg", "eval"), {"os": os, "int": int, "dict": dict})
    except Exception:
        cfg = {}
    for k, e in (("host", "DB_HOST"), ("port", "DB_PORT"), ("dbname", "DB_NAME"), ("user", "DB_USER"), ("password", "DB_PASSWORD")):
        if os.getenv(e):
            cfg[k] = int(os.getenv(e)) if k == "port" else os.getenv(e)
    cfg.setdefault("host", "127.0.0.1"); cfg.setdefault("port", 5432); cfg.setdefault("dbname", "energydb")
    cfg["connect_timeout"] = 5
    cfg["application_name"] = "swct_final (read-only)"
    return cfg


DB_CFG = _db_cfg()
LOGF = open(os.path.join(DATA, "final_live.log"), "a", buffering=1)


def log(msg: str) -> None:
    LOGF.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def low_priority() -> None:
    try:
        os.nice(19 - os.nice(0))
    except OSError:
        pass
    subprocess.run(["ionice", "-c2", "-n7", "-p", str(os.getpid())], check=False, capture_output=True)


# ─────────────────────────────── camera worker (own process) ───────────────────────────────
def _start_pts(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=20)
        return float(r.stdout.strip())
    except Exception:
        return 1.4


def _dims(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20)
        w, h = r.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return 1280, 1048


def worker(out_q, status) -> None:
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    low_priority()
    import numpy as np
    import torch
    torch.set_num_threads(THREADS)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    from ultralytics import YOLO
    model = YOLO(MODEL)
    ts_re = re.compile(r"^cam_" + re.escape(CAM) + r"_(\d{13})\.ts$")

    def newest():
        best = None
        with os.scandir(VIDEO_ROOT) as it:
            for e in it:
                m = ts_re.match(e.name)
                if m and (best is None or int(m.group(1)) > best[0]):
                    best = (int(m.group(1)), e.path)
        return best

    first = True
    while True:
        src = newest()
        if not src:
            status["cam"] = {"state": "no recording file", "t": time.time()}
            time.sleep(10)
            continue
        try:
            run_file(src[0], src[1], first, model, np, out_q, status, newest)
        except Exception as e:
            log(f"worker error: {e!r}")
            time.sleep(3)
        first = False


def run_file(ms, path, from_live_edge, model, np, out_q, status, newest):
    epoch0, spts = ms / 1000.0, _start_pts(path)
    W, H = _dims(path)
    x0, y0, x1, y1 = CROP
    x1, y1 = min(x1, W), min(y1, H)
    cmd = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-copyts",
           "-fflags", "+discardcorrupt", "-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0",
           "-vf", f"fps={FPS},showinfo", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pts_q: queue.Queue = queue.Queue()
    done = threading.Event()

    def feed():
        f = open(path, "rb")
        if from_live_edge:
            f.seek(max(0, os.path.getsize(path) - 6 * 1024 * 1024) // 188 * 188)   # ~15 s before the live edge
        idle_since, last_chk = None, 0.0
        try:
            while not done.is_set():
                chunk = f.read(1 << 18)
                if chunk:
                    p.stdin.write(chunk); p.stdin.flush(); idle_since = None
                    continue
                now = time.time(); idle_since = idle_since or now
                if now - last_chk > 2:
                    last_chk = now
                    nx = newest()
                    if nx and nx[0] > ms and now - idle_since > 3:   # the CMS moved on to a new file
                        break
                if now - idle_since > 120:
                    log("source idle 120 s")
                    break
                time.sleep(0.25)
        except (BrokenPipeError, OSError):
            pass
        finally:
            f.close()
            try:
                p.stdin.close()
            except Exception:
                pass

    def errs():
        rx = re.compile(r"pts_time:\s*([0-9.]+)")
        for ln in iter(p.stderr.readline, b""):
            s_ = ln.decode("utf-8", "replace")
            m = rx.search(s_)
            if m and "Parsed_showinfo" in s_:
                pts_q.put(float(m.group(1)))

    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=errs, daemon=True).start()
    log(f"following {os.path.basename(path)} ({'live edge' if from_live_edge else 'from start'}) {W}x{H}")
    n = 0; skip = False; t_rate = time.time(); n_rate = 0
    try:
        while True:
            buf = p.stdout.read(W * H * 3)
            if len(buf) < W * H * 3:
                break
            try:
                pts = pts_q.get(timeout=5)
            except queue.Empty:
                continue
            t = epoch0 + (pts - spts)
            lag = time.time() - t
            n += 1
            if lag > 60: skip = True             # behind: every other frame until caught up
            elif lag < 20: skip = False
            if skip and n % 2:
                continue
            img = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            r = model.predict(np.ascontiguousarray(img[y0:y1, x0:x1]), imgsz=IMGSZ, conf=0.25, device="cpu", verbose=False)[0]
            people = []
            if r.keypoints is not None and len(r.boxes):
                for bx, kp, kc in zip(r.boxes.xyxy.tolist(), r.keypoints.xy.tolist(), r.keypoints.conf.tolist()):
                    people.append({"b": [round(bx[0] + x0), round(bx[1] + y0), round(bx[2] + x0), round(bx[3] + y0)],
                                   "k": [[round(x + x0), round(y + y0), round(c, 2)] for (x, y), c in zip(kp, kc)]})
            out_q.put((round(t, 3), people))
            n_rate += 1
            if time.time() - t_rate > 5:
                status["cam"] = {"state": "running", "file": os.path.basename(path), "lag_s": round(lag, 1),
                                 "fps": round(n_rate / (time.time() - t_rate), 1), "t": time.time(), "half_rate": skip}
                t_rate, n_rate = time.time(), 0
    finally:
        done.set()
        try:
            p.kill()
        except Exception:
            pass
        p.wait()


# ─────────────────────────────────────────── main process ───────────────────────────────────────────
DBF = os.path.join(DATA, "final.sqlite")


def sdb():
    c = sqlite3.connect(DBF, timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS loops (g0 REAL PRIMARY KEY, n0 REAL, record_date TEXT, shift TEXT,
                 complete INTEGER, steps TEXT, updated REAL)""")
    c.execute("CREATE INDEX IF NOT EXISTS loops_day ON loops(record_date, shift)")
    return c


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.frames: deque = deque()          # (t, people)
        self.plc: list = []                   # (ts, record_date, shift, ct, part_code)
        self.plc_ok = 0.0
        self.status = None
        self.last_final = 0.0
        self.pose_q: queue.Queue = queue.Queue()
        self.clip_seen: set = set()


S = State()


def pose_file(t):
    return os.path.join(DATA, "pose", f"{dt.datetime.fromtimestamp(t):%Y%m%d}.jsonl")


def pose_writer() -> None:
    buf, last = [], time.time()
    while True:
        try:
            buf.append(S.pose_q.get(timeout=2))
        except queue.Empty:
            pass
        if buf and (len(buf) >= 200 or time.time() - last > 5):
            by = {}
            for t, pp in buf:
                by.setdefault(pose_file(t), []).append(json.dumps({"t": t, "p": pp}, separators=(",", ":")))
            for fn, lines in by.items():
                with open(fn, "a") as f:
                    f.write("\n".join(lines) + "\n")
            buf, last = [], time.time()


def consumer(q) -> None:
    while True:
        t, people = q.get()
        with S.lock:
            S.frames.append((t, people))
            lim = time.time() - BUF_MIN * 60
            while S.frames and S.frames[0][0] < lim:
                S.frames.popleft()
        S.pose_q.put((t, people))


def resume_from_log() -> None:
    lim = time.time() - BUF_MIN * 60
    got = []
    for d in (1, 0):
        fn = pose_file(time.time() - d * 86400)
        if not os.path.exists(fn):
            continue
        with open(fn) as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if r["t"] >= lim:
                    got.append((r["t"], r["p"]))
    got.sort(key=lambda x: x[0])
    with S.lock:
        S.frames.extend(got)
    log(f"resumed {len(got)} frames from the pose log")


def plc_loop() -> None:
    import psycopg2
    conn = None
    while True:
        try:
            if conn is None or conn.closed:
                conn = psycopg2.connect(**DB_CFG)
                conn.set_session(readonly=True, autocommit=True)
            with conn.cursor() as cur:
                cur.execute(f"""SELECT ts, record_date, shift_name, ct_value, part_code FROM {PLC_TABLE}
                                WHERE ts > now() - interval '2 hours' ORDER BY ts""")
                rows = [(r[0].timestamp(), str(r[1]), r[2], float(r[3]) if r[3] is not None else None, r[4])
                        for r in cur.fetchall()]
            S.plc = rows
            S.plc_ok = time.time()
        except Exception as e:
            log(f"plc read failed: {e!r}")
            try:
                conn and conn.close()
            except Exception:
                pass
            conn = None
        time.sleep(3)


def prod_day(t):
    d = dt.datetime.fromtimestamp(t)
    if d.hour * 60 + d.minute < 510:
        d -= dt.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


_MODEL = None


def time_loops(frames, ends):
    """Steps of each loop: the local step model (data/step_model.pt, tools/train_model.py) when present, else the rules."""
    global _MODEL
    if _MODEL is None:
        try:
            import torch
            torch.set_num_threads(2)
            import final_model
            _MODEL = final_model.StepModel() if os.path.exists(final_model.MODEL_FILE) else False
            log(f"step model: {'loaded ' + json.dumps(_MODEL.meta) if _MODEL else 'none, using the rules'}")
        except Exception as e:
            log(f"step model failed to load ({e!r}), using the rules")
            _MODEL = False
    if _MODEL:
        import final_model
        return final_model.model_loops(frames, ends, _MODEL)
    return E.loops(E.smooth(E.states(frames)), ends)


def finalize_loop() -> None:
    while True:
        time.sleep(15)
        try:
            finalize_once()
        except Exception as e:
            log(f"finalize error: {e!r}")


def finalize_once() -> None:
    with S.lock:
        fr = list(S.frames)
    plc = list(S.plc)
    if len(fr) < 80 or not plc:
        return
    t_end = fr[-1][0]
    fr = [x for x in fr if x[0] >= t_end - 15 * 60]
    ends = [p[0] for p in plc]
    # a restart or a disk stall leaves a hole in the frames: time each unbroken piece on its own
    pieces, cur = [], [fr[0]]
    for a, b in zip(fr, fr[1:]):
        if b[0] - a[0] > 3:
            pieces.append(cur); cur = []
        cur.append(b)
    pieces.append(cur)
    done = []
    for pc in pieces:
        if len(pc) < 40:
            continue
        done += [l for l in time_loops(pc, ends) if l["n0"] < t_end - 20 and l["g0"] > pc[0][0] + 5]
    if not done:
        return
    with closing(sdb()) as c:
        for l in done:
            ref = l.get("plc") or l["n0"]
            near = min(plc, key=lambda p: abs(p[0] - ref))
            rd, sh = (near[1], near[2]) if abs(near[0] - ref) < 60 else (prod_day(l["g0"]), None)
            if near and abs(near[0] - ref) < 60:
                l["part_code"] = near[4]
            # the same loop found again (a frame or two later) replaces the earlier row
            c.execute("DELETE FROM loops WHERE g0 BETWEEN ? AND ?", (l["g0"] - 1.5, l["g0"] + 1.5))
            c.execute("INSERT INTO loops VALUES (?,?,?,?,?,?,?)",
                      (l["g0"], l["n0"], rd, sh, l["complete"], json.dumps(l), time.time()))
        c.commit()
    S.last_final = time.time()
    for l in done:                                    # cycle video, newest first in the clip queue
        k = round(l["g0"], 2)
        if l["n0"] > time.time() - 1800 and not os.path.exists(clip_path(k)) and k not in S.clip_seen:
            S.clip_seen.add(k)
            _clipq.put(k)


def retention_loop() -> None:
    while True:
        try:
            lim = time.time() - POSE_KEEP_DAYS * 86400
            for fn in os.listdir(os.path.join(DATA, "pose")):
                fp = os.path.join(DATA, "pose", fn)
                if os.path.getmtime(fp) < lim:
                    os.remove(fp)
        except Exception as e:
            log(f"retention error: {e!r}")
        time.sleep(3600)


# ─────────────────────────────────── cycle videos (07-12-2026) ───────────────────────────────────
import hashlib
import hmac

CLIPS = os.path.join(DATA, "clips")
CLIP_KEEP_DAYS = 7
os.makedirs(CLIPS, exist_ok=True)
_clipq: queue.Queue = queue.Queue()
_clip_busy: set = set()
_clip_mx = threading.Lock()
_clip_sem = threading.Semaphore(1)                 # one encode at a time (2 threads, nice 19)
SECRET = os.urandom(32)                            # signs short-lived video links (a <video> tag cannot send the login)


def clip_path(key: float) -> str:
    day = dt.datetime.fromtimestamp(key).strftime("%Y%m%d")
    os.makedirs(os.path.join(CLIPS, day), exist_ok=True)
    return os.path.join(CLIPS, day, f"{key:.2f}.mp4")


def cam_files():
    rx = re.compile(r"^cam_" + re.escape(CAM) + r"_(\d{13})\.ts$")
    out = []
    with os.scandir(VIDEO_ROOT) as it:
        for e in it:
            m = rx.match(e.name)
            if m:
                out.append((int(m.group(1)) / 1000.0, e.path))
    return sorted(out)


def pieces(t0: float, t1: float):
    fs = cam_files()
    res = []
    for i, (ep, path) in enumerate(fs):
        end = fs[i + 1][0] if i + 1 < len(fs) else time.time()
        a, b = max(t0, ep), min(t1, end)
        if b - a > 0.05:
            res.append((path, a - ep, b - a))
    return res


def _codec(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20)
        names = r.stdout.split()
        return names[0] if names else ""
    except Exception:
        return ""


def _keyframe_before(path, off, spts):
    """Seconds into the file of the last keyframe at or before `off` (the camera sends one every ~1 s)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{max(0, off - 4):.2f}%{off + 0.5:.2f}",
                        "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=30)
    kf = [float(l.split(",")[0]) - spts for l in r.stdout.split() if ",K" in l]
    kf = [k for k in kf if k <= off + 0.01]
    return max(kf) if kf else None


def make_clip(key: float):
    """One Final cycle, FG-bin visit to the next (+1 s before, +0.5 s after). Cached on disk.
    07-12-2026: the camera records H.264 1280x1048, so the clip is cut straight from the recording (original quality,
    ~0.2 s, no re-encode), starting at the keyframe just before the cycle; the real start time goes in the .json.
    A cycle that spans two recording files (rare) or another codec is re-encoded at full size (CRF 21)."""
    path = clip_path(key)
    if os.path.exists(path):
        return path
    with closing(sdb()) as c:
        row = c.execute("SELECT g0, n0 FROM loops WHERE g0 BETWEEN ? AND ?", (key - 0.01, key + 0.01)).fetchone()
    if not row:
        return None
    c0, c1 = row[0] - 1.0, row[1] + 0.5
    ps = pieces(c0, c1)
    if not ps:
        log(f"clip {key}: no recording")
        return None
    tmp = path[:-4] + ".part.mp4"
    start = c0
    args = None
    if len(ps) == 1 and _codec(ps[0][0]) == "h264":
        fp, off, dur = ps[0]
        ep = int(re.search(r"_(\d{13})\.ts$", fp).group(1)) / 1000.0
        kf = _keyframe_before(fp, off, _start_pts(fp))
        if kf is not None:
            start = ep + kf
            args = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    "-ss", f"{kf:.3f}", "-i", fp, "-t", f"{c1 - start:.3f}", "-map", "0:v:0", "-c", "copy",
                    "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", tmp]
    if args is None:
        args = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        fil, labs = [], []
        for i, (fp, off, dur) in enumerate(ps):
            pre = min(5.0, off)                   # decode from up to 5 s earlier (open GOP), then trim
            args += ["-ss", f"{off - pre:.3f}", "-t", f"{dur + pre:.3f}", "-i", fp]
            fil.append(f"[{i}:v]trim=start={pre:.3f},setpts=PTS-STARTPTS[p{i}]")
            labs.append(f"[p{i}]")
        fil.append("".join(labs) + (f"concat=n={len(labs)}:v=1:a=0" if len(labs) > 1 else "null") + "[v]")
        args += ["-filter_complex", ";".join(fil), "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                 "-pix_fmt", "yuv420p", "-threads", "2", "-movflags", "+faststart", tmp]
    with _clip_sem:
        if os.path.exists(path):
            return path
        r = subprocess.run(args, capture_output=True, timeout=300)
    if r.returncode != 0 or not os.path.exists(tmp):
        log(f"clip {key} failed: {r.stderr.decode('utf-8', 'replace')[-300:]}")
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None
    os.replace(tmp, path)
    with open(path[:-4] + ".json", "w") as f:
        json.dump({"start": start, "end": c1, "copy": "-c" in args}, f)
    return path


def clip_async(key: float) -> None:
    with _clip_mx:
        if key in _clip_busy:
            return
        _clip_busy.add(key)

    def run():
        try:
            make_clip(key)
        except Exception as e:
            log(f"clip {key} error {e!r}")
        finally:
            with _clip_mx:
                _clip_busy.discard(key)
    threading.Thread(target=run, daemon=True).start()


def clip_loop() -> None:
    """A video for every cycle soon after it is timed (the CMS deletes the raw recording after ~1.5 days).
    Newest first; older cycles of the last 30 h are filled in when nothing new is waiting."""
    time.sleep(20)
    old, last_scan = [], 0.0
    while True:
        if time.time() - last_scan > 600:            # every 10 min: cycles of the last 30 h still without a video
            with closing(sdb()) as c:
                rows = [round(r[0], 2) for r in c.execute("SELECT g0 FROM loops WHERE g0 > ? ORDER BY g0 DESC", (time.time() - 30 * 3600,))]
            old = [k for k in rows if not os.path.exists(clip_path(k))]
            last_scan = time.time()
            if old:
                log(f"clip backfill: {len(old)} cycles without a video")
        try:
            key = _clipq.get(timeout=2)               # new cycles first
        except queue.Empty:
            key = old.pop(0) if old else None
        if key is None or os.path.exists(clip_path(key)):
            continue
        with _clip_mx:
            if key in _clip_busy:
                continue
            _clip_busy.add(key)
        try:
            make_clip(key)
        except Exception as e:
            log(f"clip loop error {e!r}")
        finally:
            with _clip_mx:
                _clip_busy.discard(key)
        time.sleep(1)


def clip_retention() -> None:
    while True:
        try:
            lim = (dt.date.today() - dt.timedelta(days=CLIP_KEEP_DAYS)).strftime("%Y%m%d")
            for d in os.listdir(CLIPS):
                if d < lim:
                    fp = os.path.join(CLIPS, d)
                    for fn in os.listdir(fp):
                        os.remove(os.path.join(fp, fn))
                    os.rmdir(fp)
        except Exception as e:
            log(f"clip retention error {e!r}")
        time.sleep(3600)


def sign(key: str, exp: int) -> str:
    return hmac.new(SECRET, f"{key}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def cycle_detail(key: float):
    with closing(sdb()) as c:
        row = c.execute("SELECT g0, n0, record_date, shift, complete, steps FROM loops WHERE g0 BETWEEN ? AND ?",
                        (key - 0.01, key + 0.01)).fetchone()
        if not row:
            return None
        num = c.execute("SELECT count(*) FROM loops WHERE record_date=? AND g0 <= ?", (row[2], row[0])).fetchone()[0]
        prev = c.execute("SELECT g0 FROM loops WHERE g0 < ? ORDER BY g0 DESC LIMIT 1", (row[0],)).fetchone()
        nxt = c.execute("SELECT g0 FROM loops WHERE g0 > ? ORDER BY g0 LIMIT 1", (row[0],)).fetchone()
    l = json.loads(row[5])
    segs = []
    if row[4] and l.get("h0") and l.get("f0") and l.get("plc"):
        g0, h0, f0, n0, plc, p0, f4 = l["g0"], l["h0"], l["f0"], l["n0"], l["plc"], l.get("p0"), l.get("F4") or 0
        segs.append(("F3", g0, h0))
        if plc >= h0:
            if p0 is not None and f4 > 0:
                if p0 - h0 > 0.1: segs.append(("F5", h0, p0))
                segs.append(("F4", p0, p0 + f4))
                if plc - (p0 + f4) > 0.1: segs.append(("F5", p0 + f4, plc))
            elif plc - h0 > 0.1:
                segs.append(("F5", h0, plc))
            segs.append(("F1", plc, f0))
        else:
            if p0 is not None and f4 > 0:
                if p0 - h0 > 0.1: segs.append(("F1", h0, p0))
                segs.append(("F4", p0, p0 + f4))
                segs.append(("F1", p0 + f4, f0))
            else:
                segs.append(("F1", h0, f0))
        segs.append(("F2", f0, n0))
    info = {"g0": row[0], "n0": row[1], "no": num, "date": row[2], "shift": row[3], "complete": row[4],
            "steps": {k: l.get(k) for k in ("F1", "F2", "F3", "F4", "F5", "loop", "machine", "machine_idle")},
            "part_code": l.get("part_code"), "reason": l.get("reason"), "plc": l.get("plc"), "by": l.get("by", "rules"),
            "segments": [{"key": k, "t0": round(a, 2), "t1": round(b, 2)} for k, a, b in segs],
            "prev": prev[0] if prev else None, "next": nxt[0] if nxt else None}
    path = clip_path(round(row[0], 2))
    if os.path.exists(path):
        try:
            meta_ = json.load(open(path[:-4] + ".json"))
        except Exception:
            meta_ = {"start": row[0] - 1.0}
        exp = int(time.time()) + 3600
        k = f"{round(row[0], 2):.2f}"
        info["video"] = {"url": f"final/clip/{k}.mp4?exp={exp}&sig={sign(k, exp)}", "start": meta_["start"]}
    else:
        clip_async(round(row[0], 2))
        info["video"] = None
    return info


# ─────────────────────────────────────────── API ───────────────────────────────────────────
_tok: dict = {}


def auth_user(token: str):
    if not token:
        return None
    hit = _tok.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        req = urllib.request.Request(MES_API + "/api/auth/me", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=8) as r:
            me = json.loads(r.read() or b"{}")
    except Exception:
        _tok.pop(token, None)
        return None
    name = me.get("username") or me.get("name") or "user"
    _tok[token] = (time.time() + 300, name)
    return name


def meta():
    return {"line": "YNC-SS", "process": "FINAL INSPECTION (SWCT P9)", "camera": "YNC_SS_FINAL",
            "steps": [{"key": k, "name": n, "swct": s, "std": v} for k, n, s, v in E.STEPS],
            "swct": [{"no": a, "desc": b, "manual": c, "auto": d, "walk": e} for a, b, c, d, e in E.SWCT],
            "std_loop": E.STD_LOOP, "std_auto": E.STD_AUTO, "std_e1e4": E.STD_E1E4}


def live():
    st = dict(S.status.get("cam", {})) if S.status is not None else {}
    last = None
    with closing(sdb()) as c:
        r = c.execute("SELECT n0 FROM loops ORDER BY g0 DESC LIMIT 1").fetchone()
        last = r[0] if r else None
    return {"cam": st, "plc_ok": round(time.time() - S.plc_ok, 1) if S.plc_ok else None,
            "plc_last": S.plc[-1][0] if S.plc else None, "frames": len(S.frames), "last_loop": last}


def cycles(date, shift, max_loop):
    import statistics as stt
    q, a = "SELECT g0, record_date, shift, complete, steps FROM loops WHERE record_date=?", [date]
    if shift:
        q += " AND shift=?"; a.append(shift)
    with closing(sdb()) as c:
        rows = c.execute(q + " ORDER BY g0", a).fetchall()
        shifts = [r[0] for r in c.execute("SELECT DISTINCT shift FROM loops WHERE record_date=? AND shift IS NOT NULL ORDER BY 1", (date,))]
    out = []
    for n, (g0, rd, sh, comp, stp) in enumerate(rows, 1):
        d = json.loads(stp)
        out.append({"no": n, "g0": g0, "date": rd, "shift": sh, "complete": comp,
                    **{k: d.get(k) for k in ("F1", "F2", "F3", "F4", "F5", "loop", "machine", "machine_idle", "part_code", "reason")}})
    ok = [x for x in out if x["complete"] and x["loop"] is not None and x["loop"] <= max_loop]
    summ = {}
    for k in ("F1", "F2", "F3", "F4", "F5", "loop", "machine", "machine_idle"):
        v = [x[k] for x in ok if isinstance(x[k], (int, float))]
        if v:
            summ[k] = {"n": len(v), "median": round(stt.median(v), 2), "avg": round(stt.mean(v), 2),
                       "min": round(min(v), 2), "max": round(max(v), 2)}
    return {"cycles": out, "summary": summ, "shifts": shifts, "n_all": len(out),
            "n_complete": sum(1 for x in out if x["complete"]), "n_used": len(ok), "max_loop": max_loop}


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _file(self, fn, ctype):
        size = os.path.getsize(fn)
        rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "") or "")
        a, b = 0, size - 1
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                a = int(rng.group(1)); b = int(rng.group(2)) if rng.group(2) else size - 1
            else:
                a = max(0, size - int(rng.group(2)))
            b = min(b, size - 1)
            if a > b:
                self.send_response(416); self.send_header("Content-Range", f"bytes */{size}"); self.end_headers(); return
            self.send_response(206); self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(b - a + 1))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        with open(fn, "rb") as f:
            f.seek(a); left = b - a + 1
            while left > 0:
                chunk = f.read(min(1 << 16, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == "/api/ping":
            return self._json({"ok": True})
        m = re.fullmatch(r"/final/clip/(\d{10}\.\d{2})\.mp4", u.path)
        if m:                                         # signed 1 h link: a <video> tag cannot send the login
            key, exp = m.group(1), q.get("exp", "0")
            if not exp.isdigit() or int(exp) < time.time() or not hmac.compare_digest(sign(key, int(exp)), q.get("sig", "")):
                return self._json({"error": "link expired"}, 403)
            fn = clip_path(float(key))
            if not os.path.exists(fn):
                return self._json({"error": "not ready"}, 404)
            return self._file(fn, "video/mp4")
        h = self.headers.get("Authorization", "")
        if not auth_user(h[7:] if h.lower().startswith("bearer ") else ""):
            return self._json({"error": "login required"}, 401)
        if u.path == "/api/final/meta":
            return self._json(meta())
        if u.path == "/api/final/live":
            return self._json(live())
        if u.path == "/api/final/cycles":
            d = q.get("date") or ""
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
                return self._json({"error": "date"}, 400)
            sh = q.get("shift", "")
            if sh and not re.fullmatch(r"[A-Za-z0-9 _-]{1,20}", sh):
                return self._json({"error": "shift"}, 400)
            try:
                mx = min(120.0, max(12.0, float(q.get("max_loop", "25"))))
            except ValueError:
                mx = 25.0
            return self._json(cycles(d, sh, mx))
        if u.path == "/api/final/cycle":
            k = q.get("g0", "")
            if not re.fullmatch(r"\d{10}(\.\d{1,3})?", k):
                return self._json({"error": "g0"}, 400)
            d = cycle_detail(float(k))
            return self._json(d) if d else self._json({"error": "no such cycle"}, 404)
        return self._json({"error": "not found"}, 404)


def main() -> None:
    low_priority()
    mp.set_start_method("spawn")
    mgr = mp.Manager()
    status = mgr.dict()
    S.status = status
    q = mp.Queue(maxsize=5000)
    procs = {}

    def spawn():
        p = mp.Process(target=worker, args=(q, status), daemon=True, name="swctf-cam")
        p.start(); procs["cam"] = p
        log(f"worker pid {p.pid}")

    sdb().close()
    resume_from_log()
    spawn()
    threading.Thread(target=consumer, args=(q,), daemon=True).start()
    for fn in (plc_loop, finalize_loop, retention_loop, pose_writer, clip_loop, clip_retention):
        threading.Thread(target=fn, daemon=True).start()

    def watch():
        while True:
            time.sleep(10)
            p = procs.get("cam")
            if p is not None and not p.is_alive():
                log(f"worker exited ({p.exitcode}) — restarting")
                spawn()
    threading.Thread(target=watch, daemon=True).start()
    log(f"SWCT Final live started on {BIND}:{PORT}; rules: " + json.dumps({k: v for k, v in E.P.items() if k not in ("fg", "prot")}))
    ThreadingHTTPServer((BIND, PORT), H).serve_forever()


if __name__ == "__main__":
    main()

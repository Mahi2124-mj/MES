"""SWCT Live — YNC-SS Seat Track (SWCT process P3), every cycle, element by element. 2026-12-02.

Operator: "production wale tab me add kar, YNC ke liye live kar, SWCT me jitne element hain utne track kar,
aur zyada breakup ho sake to wo bhi; har cycle ka aana chahiye; abhi only YNC".

READ-ONLY towards everything else:
  * video: follows the files the CMS already writes for cameras SS-04 / SS-05 (never connects to a camera);
  * PLC: reads mes_submachine_ct_log (sub 13 = SS-04, sub 14 = SS-05) in energydb, read-only session;
  * login: the MES's own (token checked with MES /api/auth/me); no password kept here.
Writes only under swct_live/data (SQLite + pose log + two snapshot JPEGs). CPU only (GPU hidden), nice 19,
idle I/O. Page + API on :7490; the MES shows it in Production -> SWCT Live (YNC).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import multiprocessing as mp
import os
import queue
import re
import sqlite3
from contextlib import closing
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
sys.path.insert(0, HERE)
import engine as E  # noqa: E402
import numpy as np  # noqa: E402
import st_model as SM  # noqa: E402   08-12-2026: trained step model (tools_staged/train_st_model.py)

PORT = int(os.getenv("SWCT_PORT", "7490"))
VIDEO_ROOT = os.getenv("SWCT_VIDEO_ROOT", "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos")
MODEL = os.getenv("SWCT_MODEL", os.path.join(HERE, "models", "yolo11n-pose.pt"))
FPS = float(os.getenv("SWCT_FPS", "8"))
CROP = {"04": (240, 40, 704, 576), "05": (120, 80, 640, 576)}   # work area only (faster, same scale)
IMGSZ = int(os.getenv("SWCT_IMGSZ", "544"))
THREADS = int(os.getenv("SWCT_THREADS", "4"))
MES_API = os.getenv("SWCT_MES_API", "http://127.0.0.1:8080")
FINAL_API = os.getenv("SWCT_FINAL_API", "http://127.0.0.1:7491")     # 07-12-2026: YNC-SS Final inspection service
LINE_ID, LINE = 2, "YNC_SS"
CAMS = {"04": "cam_ball_guide_machine_04_1784269309", "05": "cam_ball_guide_machine_05_1784269398"}
SUBS = {13: "04", 14: "05"}
POSE_KEEP_DAYS = 7
STEP_MODEL = os.getenv("SWCT_STEP_MODEL", os.path.join(HERE, "models", "st_step_model.pt"))   # "" = rules only
DB_CFG = dict(host=os.getenv("DB_HOST", "127.0.0.1"), port=int(os.getenv("DB_PORT", "5432")),
              dbname=os.getenv("DB_NAME", "energydb"), user=os.getenv("DB_USER", "postgres"),
              password=os.getenv("DB_PASS", "tbdi@123"), connect_timeout=5,
              application_name="swct_live (read-only)")

SNAP = os.getenv("SWCT_SNAP_DIR", "/dev/shm/swct_live")              # live pictures in RAM, never on a busy disk
os.makedirs(os.path.join(DATA, "pose"), exist_ok=True)
os.makedirs(SNAP, exist_ok=True)
LOGF = open(os.path.join(DATA, "swct_live.log"), "a", buffering=1)


def log(msg: str) -> None:
    LOGF.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def low_priority() -> None:
    try:
        os.nice(19 - os.nice(0))
    except OSError:
        pass
    # best-effort, lowest level: yields to the CMS / MES disk traffic but is never starved (idle class was)
    subprocess.run(["ionice", "-c2", "-n7", "-p", str(os.getpid())], check=False, capture_output=True)


# ─────────────────────────────── camera worker (one process per camera) ───────────────────────────────
def _load_model():
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    low_priority()
    import torch
    torch.set_num_threads(THREADS)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    from ultralytics import YOLO
    return YOLO(MODEL)


def _predict(model, img, cam, np):
    x0, y0, x1, y1 = CROP[cam]
    r = model.predict(np.ascontiguousarray(img[y0:y1, x0:x1]), imgsz=IMGSZ, conf=0.2, device="cpu", verbose=False)[0]
    persons = []
    if r.keypoints is not None and len(r.boxes):
        for kp, kc in zip(r.keypoints.xy.tolist(), r.keypoints.conf.tolist()):
            persons.append([[round(x + x0), round(y + y0), round(c, 2)] for (x, y), c in zip(kp, kc)])
    return persons


def _start_pts(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=20)
        return float(r.stdout.strip())
    except Exception:
        return 1.4


def gapper(job_q, out_q) -> None:
    """Times stretches the live workers missed (service restart, disk stall) from the recorded files."""
    import numpy as np
    model = _load_model()
    W, H = 704, 576
    while True:
        cam, ta, tb = job_q.get()
        n = 0
        for fp, off, dur in pieces(cam, ta, tb):
            ep = int(re.search(r"_(\d{13})\.ts$", fp).group(1)) / 1000.0
            spts = _start_pts(fp)
            p = subprocess.Popen(["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-copyts",
                                  "-ss", f"{off:.3f}", "-t", f"{dur:.3f}", "-i", fp, "-map", "0:v:0",
                                  "-vf", f"fps={FPS},showinfo", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            pts_q: queue.Queue = queue.Queue()

            def errs():
                rx = re.compile(r"pts_time:\s*([0-9.]+)")
                for ln in iter(p.stderr.readline, b""):
                    s_ = ln.decode("utf-8", "replace")
                    m = rx.search(s_)
                    if m and "Parsed_showinfo" in s_:
                        pts_q.put(float(m.group(1)))
            threading.Thread(target=errs, daemon=True).start()
            while True:
                buf = p.stdout.read(W * H * 3)
                if len(buf) < W * H * 3:
                    break
                try:
                    pts = pts_q.get(timeout=10)
                except queue.Empty:
                    continue
                t = ep + (pts - spts)
                persons = _predict(model, np.frombuffer(buf, np.uint8).reshape(H, W, 3), cam, np)
                out_q.put((cam, round(t, 2), E.zone_bits(cam, persons), [[q_[9], q_[10]] for q_ in persons],
                           [[q_[5], q_[6], q_[11], q_[12]] for q_ in persons]))
                n += 1
            p.wait()
        log(f"[gap {cam}] {dt.datetime.fromtimestamp(ta):%H:%M:%S}-{dt.datetime.fromtimestamp(tb):%H:%M:%S} timed {n} frames")
def worker(cam: str, out_q, status) -> None:
    model = _load_model()
    import numpy as np
    import cv2
    ts_re = re.compile(r"^cam_" + re.escape(CAMS[cam]) + r"_(\d{13})\.ts$")
    W, H = 704, 576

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
            status[cam] = {"state": "no recording file", "t": time.time()}
            time.sleep(10)
            continue
        ms, path = src
        try:
            run_file(cam, ms, path, first, _start_pts(path), model, out_q, status, newest, np, cv2, W, H)
        except Exception as e:  # never let the worker die
            log(f"[{cam}] worker error: {e!r}")
            time.sleep(3)
        first = False


def run_file(cam, ms, path, from_live_edge, spts, model, out_q, status, newest, np, cv2, W, H):
    """Decode one CMS file (from the live edge on start-up, else from its beginning) until the CMS moves on."""
    epoch0 = ms / 1000.0
    cmd = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-copyts",
           "-fflags", "+discardcorrupt", "-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0",
           "-vf", f"fps={FPS},showinfo", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pts_q: queue.Queue = queue.Queue()
    done = threading.Event()

    def feed():
        f = open(path, "rb")
        if from_live_edge:
            size = os.path.getsize(path)
            f.seek(max(0, size - 4 * 1024 * 1024) // 188 * 188)       # ~10 s before the live edge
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
                    if nx and nx[0] > ms and now - idle_since > 3:   # the CMS moved to a new file
                        break
                if now - idle_since > 120:
                    log(f"[{cam}] source idle 120 s")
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
            m = rx.search(ln.decode("utf-8", "replace"))
            if m and "Parsed_showinfo" in ln.decode("utf-8", "replace"):
                pts_q.put(float(m.group(1)))

    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=errs, daemon=True).start()
    log(f"[{cam}] following {os.path.basename(path)} ({'live edge' if from_live_edge else 'from start'})")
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
            if lag > 60: skip = True                      # behind: time every other frame until caught up
            elif lag < 20: skip = False
            if skip and n % 2:
                continue
            img = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            persons = _predict(model, img, cam, np)
            bits = E.zone_bits(cam, persons)
            wr = [[p_[9], p_[10]] for p_ in persons]
            body = [[p_[5], p_[6], p_[11], p_[12]] for p_ in persons]    # shoulders + hips: who stands where
            out_q.put((cam, round(t, 2), bits, wr, body))
            n_rate += 1
            if n % 5 == 0:                                 # snapshot for the live page
                snap = img.copy()
                for rects, col in ((E.ZONES[cam]["FIX"], (255, 200, 0)), (E.ZONES[cam]["RED"], (0, 0, 255)),
                                   (E.ZONES[cam]["BTN"], (0, 255, 255))):
                    for a, b, c_, d in rects:
                        cv2.rectangle(snap, (a, b), (c_, d), col, 1)
                for l_, r_ in wr:
                    for (x, y, c), col in ((l_, (0, 255, 0)), (r_, (255, 0, 255))):
                        if c > E.CONF:
                            cv2.circle(snap, (int(x), int(y)), 9, col, 3)
                stamp = dt.datetime.fromtimestamp(t).strftime("%d-%m-%Y %H:%M:%S")
                cv2.putText(snap, stamp, (8, 566), 0, 0.6, (255, 255, 255), 2)
                tmp = os.path.join(SNAP, f".live_{cam}.jpg")
                cv2.imwrite(tmp, snap, [cv2.IMWRITE_JPEG_QUALITY, 70])
                os.replace(tmp, os.path.join(SNAP, f"live_{cam}.jpg"))
            if time.time() - t_rate > 5:
                status[cam] = {"state": "running", "file": os.path.basename(path), "lag_s": round(lag, 1),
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
DBF = os.path.join(DATA, "swct.sqlite")


def sdb():
    c = sqlite3.connect(DBF, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS cycles (e1 REAL PRIMARY KEY, record_date TEXT, shift TEXT, arr1 REAL,
                 events TEXT, steps TEXT, complete INTEGER, created REAL)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_cycles_date ON cycles(record_date, shift)")
    c.execute("""CREATE TABLE IF NOT EXISTS plc (sub INTEGER, ts REAL, record_date TEXT, shift TEXT, seq INTEGER,
                 ct REAL, model TEXT, PRIMARY KEY (sub, ts))""")
    if "model_no" not in [r[1] for r in c.execute("PRAGMA table_info(plc)")]:
        c.execute("ALTER TABLE plc ADD COLUMN model_no INTEGER")
    c.execute("CREATE TABLE IF NOT EXISTS models (model_no INTEGER PRIMARY KEY, name TEXT, product_no TEXT, updated REAL)")
    return c


def qone(sql, args=()):
    """One-shot read; the connection is closed again (2026-12-03: unclosed connections hit the 1024-file limit)."""
    with closing(sdb()) as c:
        return c.execute(sql, args).fetchone()


def qall(sql, args=()):
    with closing(sdb()) as c:
        return c.execute(sql, args).fetchall()


class State:
    def __init__(self):
        self.tr = E.Tracks()
        self.lock = threading.Lock()
        self.plc = {13: [], 14: []}              # [(ts, record_date, shift, seq, ct, model)]
        self.done_e1 = set()
        self.feat = {"04": {}, "05": {}}         # slot -> step-model features (st_model.frame_vec), last 40 min
        self.prev = {}                           # e1 -> events (for the chain: prev s1 / l2)
        self.latest = {"04": None, "05": None}
        self.status = None
        self.started = time.time()
        self.cycles_written = 0


S = State()


_plog: queue.Queue = queue.Queue(maxsize=200000)


def pose_log(cam, t, bits, wr, body=None):
    try:
        _plog.put_nowait((cam, t, json.dumps([t, bits, wr], separators=(",", ":"))))
        if body is not None:                    # YYYYMMDD_<cam>_body.jsonl: [t, [[shL, shR, hipL, hipR], ...]]
            _plog.put_nowait((f"{cam}_body", t, json.dumps([t, body], separators=(",", ":"))))
    except queue.Full:
        pass


def pose_writer() -> None:
    while True:
        time.sleep(5)
        lines = {}
        while True:
            try:
                cam, t, ln = _plog.get_nowait()
            except queue.Empty:
                break
            day = dt.datetime.fromtimestamp(t).strftime("%Y%m%d")
            lines.setdefault((day, cam), []).append(ln)
        for (day, cam), ls in lines.items():
            try:
                with open(os.path.join(DATA, "pose", f"{day}_{cam}.jsonl"), "a") as f:
                    f.write("\n".join(ls) + "\n")
            except Exception as e:
                log(f"pose log error {e!r}")


def consumer(q) -> None:
    while True:
        item = q.get()
        cam, t, bits, wr = item[:4]
        body = item[4] if len(item) > 4 else None
        try:
            fv = SM.frame_vec(E, cam, wr, body)
        except Exception:
            fv = None
        with S.lock:
            S.tr.add(cam, t, bits)
            if fv is not None:
                S.feat[cam][int(round(t / SM.SLOT))] = fv
            S.latest[cam] = max(S.latest[cam] or 0, t)
        try:
            pose_log(cam, t, bits, wr, body)
        except Exception as e:
            log(f"pose log error {e!r}")


def plc_loop() -> None:
    import psycopg2
    conn, last = None, {13: time.time() - 3600, 14: time.time() - 3600}
    last_models = 0.0
    c = sdb()
    for sub in (13, 14):                                  # resume from what is stored
        rows = c.execute("SELECT ts, record_date, shift, seq, ct, model FROM plc WHERE sub=? AND ts>? ORDER BY ts",
                         (sub, time.time() - 3 * 3600)).fetchall()
        S.plc[sub] = [tuple(r) for r in rows]
        if rows:
            last[sub] = rows[-1][0]
    while True:
        try:
            if conn is None or conn.closed:
                conn = psycopg2.connect(**DB_CFG)
                conn.set_session(readonly=True, autocommit=True)
                with conn.cursor() as k:
                    k.execute("SET statement_timeout = 5000")
            with conn.cursor() as k:
                k.execute("""SELECT sub_plc_id, extract(epoch from ts_end), record_date::text, shift_name, cycle_seq,
                                    ct_seconds, model_name, model_number
                               FROM mes_submachine_ct_log
                              WHERE line_id = %s AND sub_plc_id IN (13, 14) AND record_date >= current_date - 1
                                AND ts_end > to_timestamp(%s) ORDER BY ts_end""", (LINE_ID, min(last.values())))
                rows = k.fetchall()
            if time.time() - last_models > 600:              # Model Master: model number -> name, Product No.
                last_models = time.time()
                try:
                    with conn.cursor() as k:
                        k.execute("""SELECT model_value::text, model_name, product_no FROM mes_model_master
                                      WHERE line_id = %s""", (LINE_ID,))
                        for mv, mn, pn in k.fetchall():
                            if str(mv).strip().isdigit():
                                c.execute("INSERT OR REPLACE INTO models VALUES (?,?,?,?)", (int(mv), mn, pn, time.time()))
                    c.commit()
                except Exception as e:                       # never let the model lookup stop the cycle polling
                    log(f"model master read error {e!r}")
            new = 0
            for sub, ts, rd, sh, seq, ct, model, mno in rows:
                ts = float(ts)
                if ts <= last[sub]:
                    continue
                rec = (ts, rd, sh, seq, float(ct or 0), model)
                with S.lock:
                    S.plc[sub].append(rec)
                    S.plc[sub] = S.plc[sub][-2000:]
                c.execute("INSERT OR IGNORE INTO plc (sub, ts, record_date, shift, seq, ct, model, model_no) VALUES (?,?,?,?,?,?,?,?)",
                          (sub,) + rec + (mno,))
                last[sub] = ts; new += 1
            if new:
                c.commit()
        except Exception as e:
            log(f"plc poll error {e!r}")
            try:
                conn.close()
            except Exception:
                pass
            conn = None
            time.sleep(10)
        time.sleep(3)


_SM = None


def step_model():
    """The trained step model (loaded once), or None = rules only."""
    global _SM
    if _SM is None:
        _SM = False
        if STEP_MODEL and os.path.exists(STEP_MODEL):
            try:
                import torch
                torch.set_num_threads(2)
                _SM = SM.StepModel(STEP_MODEL)
                log(f"step model loaded: {_SM.meta}")
            except Exception as e:
                log(f"step model not loaded ({e!r}); rules only")
    return _SM or None


def apply_step_model(ev: dict, nxt: dict, e1s, e2s) -> bool:
    """Re-place this cycle's inner step boundaries (bg1 .. l2) with the trained model. The anchors stay the rules'
    (a1, next a1, PLC ends); the rule times are kept in ev["rule_ev"]. Caller holds S.lock. False = rules kept."""
    m = step_model()
    if not m or ev.get("a1") is None or nxt.get("a1") is None or ev.get("e2") is None or ev.get("e2n") is None:
        return False
    a1, a1n = ev["a1"], nxt["a1"]
    if not 2.0 <= a1n - a1 <= 60.0:
        return False
    s0, s1_ = int(round(a1 / SM.SLOT)), int(round(a1n / SM.SLOT))
    pad = SM.WIN // 2 + 2
    slots = np.arange(s0 - pad, s1_ + pad)
    X = np.zeros((len(slots), SM.NF), np.float32)
    for o, cam in ((0, "04"), (SM.CAM_NF, "05")):
        d, have = S.feat[cam], np.zeros(len(slots), bool)
        for i, s_ in enumerate(slots.tolist()):
            v = d.get(s_)
            if v is not None:
                X[i, o:o + SM.CAM_NF] = v; have[i] = True
        SM.fill_hold(X[:, o:o + SM.CAM_NF], have)
    ts = slots * SM.SLOT
    X[:, 2 * SM.CAM_NF:] = SM.plc_feats(ts, e1s, e2s)
    idx = np.arange(pad, pad + (s1_ - s0))
    dec = SM.decode(m.logp(X, idx), ts[idx], ev["e1n"], ev["e2"], ev["e2n"])
    if dec is None:
        return False
    ev["rule_ev"] = {k: ev.get(k) for k in SM.EVENTS[1:] + ["arr2", "l2_seen", "n_bg1", "n_bg2"]}
    ev.update(dec)
    ev["n_bg1"] = E._bg(S.tr, "04", ev["bg1"], ev["p1"])[1]
    ev["n_bg2"] = E._bg(S.tr, "05", ev["bg2"], ev["p2"])[1]
    ev["sil1"] = E._first(S.tr, "04", "SIL", ev["p1"], ev["s1"])
    ev["u1_end"], ev["l1_start"] = E._split_touch(S.tr, "04", ev["a1"], ev["bg1"])
    ev["u2_end"], ev["l2_start"] = E._split_touch(S.tr, "05", ev["a2"], ev["bg2"])
    reg2 = E._run_containing(S.tr, "05", "REG", ev["a2"], ev["l1"], ev["a2"] + 1)
    ev["arr2"] = max(reg2[0], ev["l1"]) if reg2 else ev["l1"]
    ev["l2_seen"] = 1
    ev["by"] = "model"
    return True


def finalize_loop() -> None:
    """Write a cycle once the video for it (and the start of the next cycle) has been timed."""
    c = sdb()
    for (e1,) in c.execute("SELECT e1 FROM cycles WHERE created > ?", (time.time() - 6 * 3600,)):
        S.done_e1.add(round(e1, 2))
    while True:
        time.sleep(2)
        try:
            with S.lock:
                p13 = list(S.plc[13]); e2s = [r[0] for r in S.plc[14]]
                cov = min(S.latest["04"] or 0, S.latest["05"] or 0)
                if cov:
                    S.tr.prune(cov - 40 * 60)
                    cut = int((cov - 40 * 60) / SM.SLOT)
                    for d_ in S.feat.values():
                        for k_ in [k_ for k_ in d_ if k_ < cut]:
                            del d_[k_]
            ends = [r[0] for r in p13]
            for i in range(len(ends) - 1):
                e1, e1n = ends[i], ends[i + 1]
                key = round(e1, 2)
                if key in S.done_e1 or e1 < S.started - 30:
                    continue
                e1nn = ends[i + 2] if i + 2 < len(ends) else None
                ready = (e1nn is not None and cov >= e1nn - 8) or (cov >= e1n + 90)
                if not ready and e1nn is None:
                    # early: ST-2 of this cycle has finished (its PLC end is known) and the operator has started the next
                    # cycle at ST-1 -> everything of this cycle is known; finalize now instead of one cycle later
                    with S.lock:
                        e2s_ = [t for t in e2s if t > e1 - 15]
                        prov = E.segment(S.tr, e1, e1n, e2s, None) if len(e2s_) >= 2 else {}
                        nx_a1 = E._first(S.tr, "04", "FIX", max(e1n - 2.5, (prov.get("s1") or e1n) + 8), cov) if prov.get("e2n") else None
                    ready = bool(prov.get("s2") and nx_a1 and cov >= max(nx_a1 + 2, prov["e2n"] + 1))
                if not ready:
                    continue
                with S.lock:
                    hi_ = (e1nn - 8) if e1nn is not None else e1n + 40
                    full = all(S.tr.max_gap(c_, e1 - 3, hi_) <= 1.0 for c_ in ("04", "05"))
                if not full and time.time() - e1n < 20 * 60:
                    continue                           # a stretch is still being timed from the recording
                with S.lock:
                    prev = S.prev.get(round(ends[i - 1], 2)) if i > 0 else None
                    ev = E.segment(S.tr, e1, e1n, e2s, prev.get("s1") if prev else None, prev.get("e2") if prev else None)
                    if ev.get("a1") is not None:
                        ev["arr1"] = E.arrival_st1(S.tr, ev["a1"], prev["l2"] if prev and prev.get("l2") else ev["a1"] - 15)
                    nxt = None
                    if e1nn is not None or ev.get("s1"):
                        nxt = E.segment(S.tr, e1n, e1nn if e1nn is not None else cov + 10, e2s, ev.get("s1"), ev.get("e2"))
                        if nxt.get("a1") is not None:
                            nxt["arr1"] = E.arrival_st1(S.tr, nxt["a1"], ev["l2"] if ev.get("l2") else nxt["a1"] - 15)
                    if nxt and nxt.get("a1") is not None:
                        try:
                            if apply_step_model(ev, nxt, ends, e2s) and ev.get("l2"):
                                nxt["arr1"] = E.arrival_st1(S.tr, nxt["a1"], ev["l2"])
                        except Exception as e_:
                            log(f"step model error {e_!r}")
                    ev["arr1_next"] = nxt.get("arr1") if nxt else None
                    S.prev[key] = ev
                    for k in [k for k in S.prev if k < e1 - 3600]:
                        del S.prev[k]
                st = E.steps(ev, nxt) if ev.get("a1") is not None else {"complete": False}
                meta = p13[i]
                c.execute("INSERT OR REPLACE INTO cycles VALUES (?,?,?,?,?,?,?,?)",
                          (key, meta[1], meta[2], ev.get("arr1") or ev.get("a1"), json.dumps(ev), json.dumps(st),
                           1 if st.get("complete") else 0, time.time()))
                c.commit()
                S.done_e1.add(key); S.cycles_written += 1
                _clipq.put(key)
        except Exception as e:
            log(f"finalize error {e!r}")
            time.sleep(5)


def resume_from_log() -> None:
    """After a restart: reload the last 45 min of timed hands so no cycle is lost; gaps are timed by gapper."""
    since = time.time() - 45 * 60
    n = 0
    for cam in ("04", "05"):
        for day in sorted({dt.datetime.fromtimestamp(since).strftime("%Y%m%d"), dt.datetime.now().strftime("%Y%m%d")}):
            fn = os.path.join(DATA, "pose", f"{day}_{cam}.jsonl")
            if not os.path.exists(fn):
                continue
            bodies = {}
            bfn = os.path.join(DATA, "pose", f"{day}_{cam}_body.jsonl")
            if os.path.exists(bfn):
                with open(bfn, "rb") as f:
                    f.seek(max(0, os.path.getsize(bfn) - 20 * 1024 * 1024))
                    for ln in f.read().split(b"\n")[1:]:
                        try:
                            tb, bd = json.loads(ln)
                        except Exception:
                            continue
                        if tb >= since:
                            bodies[round(tb, 2)] = bd
            with open(fn, "rb") as f:
                f.seek(max(0, os.path.getsize(fn) - 12 * 1024 * 1024))
                for ln in f.read().split(b"\n")[1:]:
                    try:
                        t, bits, wr = json.loads(ln)
                    except Exception:
                        continue
                    if t >= since:
                        S.tr.add(cam, t, E.zone_bits_wr(cam, wr)); n += 1
                        S.feat[cam][int(round(t / SM.SLOT))] = SM.frame_vec(E, cam, wr, bodies.get(round(t, 2)))
                        S.started = min(S.started, t)
    log(f"resumed {n} timed frames from the hand log (from {dt.datetime.fromtimestamp(S.started):%H:%M:%S})")


def gap_scan(job_q) -> None:
    asked = set()
    time.sleep(60)
    while True:
        try:
            now = time.time()
            for cam in ("04", "05"):
                with S.lock:
                    live = S.latest[cam]
                    slots = sorted(s for s in S.tr.d[cam] if s * E.SLOT >= max(S.started, now - 45 * 60))
                if not live or not slots:
                    continue
                last = slots[0]
                for s in slots[1:] + [int(round((live - 30) / E.SLOT))]:
                    if (s - last) * E.SLOT > 1.5 and s * E.SLOT <= live - 30:
                        a, b = last * E.SLOT - 1, s * E.SLOT + 1
                        while a < b:
                            k = (cam, round(a))
                            if k not in asked:
                                asked.add(k); job_q.put((cam, a, min(b, a + 600)))
                            a += 600
                    last = s
        except Exception as e:
            log(f"gap scan error {e!r}")
        time.sleep(30)


def retention_loop() -> None:
    while True:
        cut = (dt.date.today() - dt.timedelta(days=POSE_KEEP_DAYS)).strftime("%Y%m%d")
        try:
            for fn in os.listdir(os.path.join(DATA, "pose")):
                if fn[:8] < cut:
                    os.remove(os.path.join(DATA, "pose", fn))
            ccut = (dt.date.today() - dt.timedelta(days=CLIP_KEEP_DAYS)).strftime("%Y%m%d")
            for d_ in os.listdir(CLIPS):
                if re.fullmatch(r"\d{8}", d_) and d_ < ccut:
                    for fn in os.listdir(os.path.join(CLIPS, d_)):
                        os.remove(os.path.join(CLIPS, d_, fn))
                    os.rmdir(os.path.join(CLIPS, d_))
        except Exception as e:
            log(f"retention error {e!r}")
        time.sleep(3600)


# ─────────────────────────────────────────── cycle video ───────────────────────────────────────────
CLIPS = os.path.join(DATA, "clips")
CLIP_KEEP_DAYS = 7
os.makedirs(CLIPS, exist_ok=True)
_clipq: queue.Queue = queue.Queue()
_clip_sem = threading.Semaphore(2)              # at most two encodes at a time
_clip_busy: set = set()
_clip_mx = threading.Lock()
SECRET = os.urandom(32)                         # signs short-lived video links (a <video> tag cannot send the login)


def clip_path(key: float) -> str:
    day = dt.datetime.fromtimestamp(key).strftime("%Y%m%d")
    os.makedirs(os.path.join(CLIPS, day), exist_ok=True)
    return os.path.join(CLIPS, day, f"{key:.2f}.mp4")


def cycle_window(ev: dict, st: dict):
    t0 = ev.get("arr1") or ev.get("a1")
    if t0 is None:
        return None
    t1 = ev.get("arr1_next")
    if t1 is None and ev.get("l2") is not None and st.get("S12") is not None:
        t1 = ev["l2"] + st["S12"]
    t1 = t1 or ev.get("l2") or ev.get("s2") or (t0 + 30)
    return t0, t1


def cam_files(cam: str):
    rx = re.compile(r"^cam_" + re.escape(CAMS[cam]) + r"_(\d{13})\.ts$")
    out = []
    with os.scandir(VIDEO_ROOT) as it:
        for e in it:
            m = rx.match(e.name)
            if m:
                out.append((int(m.group(1)) / 1000.0, e.path))
    return sorted(out)


def pieces(cam: str, t0: float, t1: float):
    fs = cam_files(cam)
    res = []
    for i, (ep, path) in enumerate(fs):
        end = fs[i + 1][0] if i + 1 < len(fs) else time.time()
        a, b = max(t0, ep), min(t1, end)
        if b - a > 0.05:
            res.append((path, a - ep, b - a))
    return res


def make_clip(key: float):
    """SS-04 | SS-05 side by side for one cycle, H.264 (plays in every browser). Cached on disk."""
    path = clip_path(key)
    if os.path.exists(path):
        return path
    row = qone("SELECT events, steps FROM cycles WHERE e1=?", (key,))
    if not row:
        return None
    ev, st = json.loads(row[0]), json.loads(row[1])
    w = cycle_window(ev, st)
    if not w:
        return None
    c0, c1 = w[0], w[1]
    args = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    fil, idx = [], 0
    for cam in ("04", "05"):
        ps = pieces(cam, c0, c1)
        if not ps:
            log(f"clip {key}: no recording for SS-{cam}")
            return None
        labs = []
        for fp, off, dur in ps:
            pre = min(5.0, off)                   # decode from 5 s earlier (open-GOP HEVC), then trim
            args += ["-ss", f"{off - pre:.3f}", "-t", f"{dur + pre:.3f}", "-i", fp]
            fil.append(f"[{idx}:v]trim=start={pre:.3f},setpts=PTS-STARTPTS,fps=25,scale=704:576[p{idx}]")
            labs.append(f"[p{idx}]"); idx += 1
        fil.append("".join(labs) + (f"concat=n={len(labs)}:v=1:a=0" if len(labs) > 1 else "null") + f"[v{cam}]")
    fil.append("[v04][v05]hstack=inputs=2[v]")
    tmp = path[:-4] + ".part.mp4"
    args += ["-filter_complex", ";".join(fil), "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
             "-g", "25", "-r", "25", "-pix_fmt", "yuv420p", "-threads", "2", "-movflags", "+faststart", tmp]
    with _clip_sem:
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
        json.dump({"start": c0, "end": c1}, f)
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
    """A video for every cycle, made right after the cycle is timed (the CMS deletes raw files after ~1.5 days)."""
    time.sleep(20)
    try:                                                  # backfill: cycles of the last 30 h that have no video yet
        for (e1,) in qall("SELECT e1 FROM cycles WHERE e1 > ? ORDER BY e1", (time.time() - 30 * 3600,)):
            if not os.path.exists(clip_path(round(e1, 2))):
                _clipq.put(round(e1, 2))
    except Exception as e:
        log(f"clip backfill error {e!r}")
    while True:
        key = _clipq.get()
        time.sleep(3)
        try:
            with _clip_mx:
                if key in _clip_busy:
                    continue
                _clip_busy.add(key)
            try:
                make_clip(key)
            finally:
                with _clip_mx:
                    _clip_busy.discard(key)
        except Exception as e:
            log(f"clip loop error {e!r}")


def sign(key: str, exp: int) -> str:
    return hmac.new(SECRET, f"{key}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def segments(ev: dict, st: dict):
    t_m1 = ev["e1"] - E.PLC_DELAY["04"]
    t_m2 = ev["e2"] - E.PLC_DELAY["05"] if ev.get("e2") else None
    arr1, arr2 = ev.get("arr1"), ev.get("arr2")
    w = cycle_window(ev, st)
    b = {"S1": (max(arr1, t_m1) if arr1 is not None else None, ev.get("a1")),
         "S2": (ev.get("a1"), ev.get("bg1")), "S3": (ev.get("bg1"), ev.get("p1")), "S4": (ev.get("p1"), ev.get("s1")),
         "S5": (ev.get("s1"), ev.get("l1")), "S6": (ev.get("l1"), arr2),
         "S7": (max(arr2, t_m2) if arr2 is not None and t_m2 else arr2, ev.get("a2")),
         "S8": (ev.get("a2"), ev.get("bg2")), "S9": (ev.get("bg2"), ev.get("p2")), "S10": (ev.get("p2"), ev.get("s2")),
         "S11": (ev.get("s2"), ev.get("l2")), "S12": (ev.get("l2"), w[1] if w else None)}
    out = []
    if st.get("wait_op1"):
        out.append({"key": "W1", "name": "Operator waiting (ST-1 machine)", "swct": "loss", "std": 0.0, "where": "ST-1",
                    "t0": arr1, "t1": t_m1, "actual": st.get("wait_op1")})
    for key, name, el, std, where in E.STEPS:
        if key == "S7" and st.get("wait_op2"):
            out.append({"key": "W2", "name": "Operator waiting (ST-2 machine)", "swct": "loss", "std": 0.0, "where": "ST-2",
                        "t0": arr2, "t1": t_m2, "actual": st.get("wait_op2")})
        a, z = b[key]
        out.append({"key": key, "name": name, "swct": el, "std": std, "where": where, "t0": a, "t1": z, "actual": st.get(key)})
        if key == "S2" and ev.get("u1_end") is not None:
            out += [{"key": "S2a", "sub": 1, "name": "Unload", "swct": "E2", "t0": ev["a1"], "t1": ev["u1_end"], "actual": st.get("S2_unload")},
                    {"key": "S2b", "sub": 1, "name": "Part to WIP stand", "swct": "", "t0": ev["u1_end"], "t1": ev["l1_start"], "actual": st.get("S2_away")},
                    {"key": "S2c", "sub": 1, "name": "Load", "swct": "E3", "t0": ev["l1_start"], "t1": ev.get("bg1"), "actual": st.get("S2_load")}]
        if key == "S8" and ev.get("u2_end") is not None:
            out += [{"key": "S8a", "sub": 1, "name": "Unload", "swct": "E11", "t0": ev["a2"], "t1": ev["u2_end"], "actual": st.get("S8_unload")},
                    {"key": "S8b", "sub": 1, "name": "Hands away", "swct": "", "t0": ev["u2_end"], "t1": ev["l2_start"], "actual": st.get("S8_away")},
                    {"key": "S8c", "sub": 1, "name": "Load", "swct": "E14", "t0": ev["l2_start"], "t1": ev.get("bg2"), "actual": st.get("S8_load")}]
    mach = [{"name": "ST-1 machine", "t0": ev.get("s1"), "t1": ev["e1n"] - E.PLC_DELAY["04"] if ev.get("e1n") else None,
             "actual": st.get("auto1"), "std": E.STD_AUTO},
            {"name": "ST-2 machine", "t0": ev.get("s2"), "t1": ev["e2n"] - E.PLC_DELAY["05"] if ev.get("e2n") else None,
             "actual": st.get("auto2"), "std": E.STD_AUTO}]
    return out, mach


def cycle_detail(key: float):
    row = qone("SELECT e1, record_date, shift, arr1, events, steps, complete FROM cycles WHERE e1=?", (key,))
    if not row:
        return None
    e1, rd, sh, arr1, evs, sts, comp = row
    ev, st = json.loads(evs), json.loads(sts)
    segs, mach = segments(ev, st)
    no = qone("SELECT count(*) FROM cycles WHERE record_date=? AND e1<=?", (rd, e1))[0]
    d = {"e1": e1, "no": no, "date": rd, "shift": sh, "t": arr1, "steps": st, "segments": segs, "machines": mach,
         "complete": comp, "window": cycle_window(ev, st)}
    with closing(sdb()) as c_:
        d.update(model_of(c_, e1))
    path = clip_path(key)
    if os.path.exists(path):
        meta = json.load(open(path[:-4] + ".json"))
        exp = int(time.time()) + 3600
        d["video"] = {"url": f"/clip/{key:.2f}.mp4?exp={exp}&sig={sign(f'{key:.2f}', exp)}", "start": meta["start"]}
    else:
        d["video"] = None
        if time.time() - e1 < 30 * 3600:
            clip_async(key)
            d["preparing"] = True
        else:
            d["preparing"] = False
    return d


# ─────────────────────────────────────────── live view ───────────────────────────────────────────
def live() -> dict:
    now = time.time()
    with S.lock:
        p13 = list(S.plc[13]); p14 = list(S.plc[14])
        lat = dict(S.latest)
        e1 = p13[-1][0] if p13 else None
        info = {"now": now, "latest": lat, "status": dict(S.status) if S.status else {},
                "last_plc": {"ST-1": p13[-1][0] if p13 else None, "ST-2": p14[-1][0] if p14 else None}}
        where = None
        for cam in ("04", "05"):
            t = lat[cam]
            if not t:
                continue
            for s in range(int(round(t / E.SLOT)), int(round((t - 1.5) / E.SLOT)), -1):
                b = S.tr.d[cam].get(s, 0)
                if b & E.BIT["REG"]:
                    zone = ("button" if b & E.BIT["BTN"] else "fixture" if b & E.BIT["FIX"] else
                            "red ball-guide bin" if b & E.BIT["RED"] else
                            "silver bin" if b & E.BIT.get("SIL", 0) and cam == "04" else "work area")
                    where = {"station": "Seat Track-1" if cam == "04" else "Seat Track-2", "zone": zone, "t": s * E.SLOT}
                    break
            if where and cam == "04":
                break
        info["operator"] = where
        if e1:
            a1 = E._first(S.tr, "04", "FIX", e1 - 2.5, now)
            info["current"] = {"e1": e1, "a1": a1}
            if a1:
                info["current"]["bg1"] = E._dwell_start(S.tr, "04", "RED", a1, now)
    return info


# ─────────────────────────────────────────── web ───────────────────────────────────────────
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


def model_of(c, e1: float):
    r = c.execute("""SELECT p.model, p.model_no, m.product_no FROM plc p LEFT JOIN models m ON m.model_no = p.model_no
                      WHERE p.sub = 13 AND abs(p.ts - ?) < 0.02""", (e1,)).fetchone()
    return {"model": r[0], "model_no": r[1], "product_no": r[2]} if r else {}


def cycles_api(date: str, shift: str):
    with closing(sdb()) as c:
        return _cycles_api(c, date, shift)


def _cycles_api(c, date: str, shift: str):
    q = "SELECT e1, record_date, shift, arr1, steps, complete FROM cycles WHERE record_date=?"
    args = [date]
    if shift:
        q += " AND shift=?"; args.append(shift)
    rows = c.execute(q + " ORDER BY e1", args).fetchall()
    out = []
    for n, (e1, rd, sh, arr1, st, comp) in enumerate(rows, 1):
        d_ = {"no": n, "e1": e1, "date": rd, "shift": sh, "t": arr1, "steps": json.loads(st), "complete": comp,
              "video": os.path.exists(clip_path(round(e1, 2)))}
        d_.update(model_of(c, e1))
        out.append(d_)
    return out


def summary(cyc):
    import statistics as st
    keys = [s[0] for s in E.STEPS] + ["cycle", "auto1", "auto2", "idle_m1", "idle_m2", "wait_op1", "wait_op2",
                                      "n_bg1", "n_bg2", "per_bg1", "per_bg2", "S2_unload", "S2_away", "S2_load",
                                      "S8_unload", "S8_away", "S8_load", "motion1", "motion2"]
    out = {}
    for k in keys:
        v = [c["steps"].get(k) for c in cyc if isinstance(c["steps"].get(k), (int, float))]
        if v:
            out[k] = {"n": len(v), "median": round(st.median(v), 2), "avg": round(st.mean(v), 2),
                      "min": round(min(v), 2), "max": round(max(v), 2), "last": v[-1]}
    return out


def pareto(d_from: str, d_to: str, shift: str, max_cycle: float):
    """Loss vs SWCT per element: for every fully timed cycle, loss = actual - spec when slower (s). Sorted, cumulative.
    Cycles longer than max_cycle (stoppages, breakdowns, breaks) are counted apart so they don't swamp the elements."""
    with closing(sdb()) as c:
        return _pareto(c, d_from, d_to, shift, max_cycle)


def _pareto(c, d_from: str, d_to: str, shift: str, max_cycle: float):
    import statistics as st
    q = "SELECT e1, record_date, shift, steps FROM cycles WHERE complete=1 AND record_date BETWEEN ? AND ?"
    args = [d_from, d_to]
    if shift:
        q += " AND shift=?"; args.append(shift)
    rows = c.execute(q + " ORDER BY e1", args).fetchall()
    numb, cnt = {}, {}
    for (e1, rd) in c.execute("SELECT e1, record_date FROM cycles WHERE record_date BETWEEN ? AND ? ORDER BY e1", (d_from, d_to)):
        cnt[rd] = cnt.get(rd, 0) + 1; numb[round(e1, 2)] = cnt[rd]
    cyc = [(e1, rd, sh, json.loads(stp)) for e1, rd, sh, stp in rows]
    normal = [x for x in cyc if isinstance(x[3].get("cycle"), (int, float)) and x[3]["cycle"] <= max_cycle]
    longc = [x for x in cyc if isinstance(x[3].get("cycle"), (int, float)) and x[3]["cycle"] > max_cycle]
    # The Seat Track-2 stand is seen by the camera together with the walkway (and passers-by), so the split between
    # walking and stand work there is not reliable yet (checked on video 02-12-2026). Only the sums are: report those.
    MERGE = {"S6": ("S7", "Walk to ST-2 + put parts on stand", "E8-E10", 3.3, "ST-2"),
             "S11": ("S12", "Visual check, put on stand + walk to ST-1", "E12-E13 + walk", 4.6, "ST-2")}
    cats = []
    for k, name, el, std, where in E.STEPS:
        if k in ("S7", "S12"):
            continue
        if k in MERGE:
            _, name, el, std, where = MERGE[k]
        cats.append((k, name, el, std, where))
    cats.append(("WOP", "Operator waiting (machine)", "loss", 0.0, "both"))
    def val(stp, k):
        if k == "WOP":
            return (stp.get("wait_op1") or 0) + (stp.get("wait_op2") or 0)
        if k in MERGE:
            a_, b_ = stp.get(k), stp.get(MERGE[k][0])
            return round(a_ + b_, 2) if isinstance(a_, (int, float)) and isinstance(b_, (int, float)) else None
        return stp.get(k)
    out = []
    for k, name, el, std, where in cats:
        vals = []
        for e1, rd, sh, stp in normal:
            v = val(stp, k)
            if isinstance(v, (int, float)):
                vals.append((v, e1, rd, sh))
        if not vals:
            continue
        tol = max(0.3, 0.1 * std)
        loss = [max(0.0, v - std) for v, *_ in vals]
        worst = sorted(vals, key=lambda x: -x[0])[:10]
        extra = {}
        for ek, sk in (("S3", "1"), ("S9", "2")):
            if k == ek:
                nb = [x[3].get("n_bg" + sk) for x in normal if isinstance(x[3].get("n_bg" + sk), (int, float))]
                pb = [x[3].get("per_bg" + sk) for x in normal if isinstance(x[3].get("per_bg" + sk), (int, float))]
                if nb and pb:
                    extra = {"bg_count": st.median(nb), "bg_each": round(st.median(pb), 2)}
        out.append({"key": k, "name": name, "swct": el, "std": std, "where": where, "n": len(vals), **extra,
                    "median": round(st.median([v for v, *_ in vals]), 2), "avg": round(st.mean([v for v, *_ in vals]), 2),
                    "loss_total": round(sum(loss), 1), "loss_per_cycle": round(sum(loss) / len(vals), 2),
                    "over_pct": round(100 * sum(1 for v, *_ in vals if v > std + tol) / len(vals), 1),
                    "worst": [{"e1": e1, "no": numb.get(round(e1, 2)), "date": rd, "shift": sh, "actual": round(v, 2),
                               "loss": round(max(0.0, v - std), 2)} for v, e1, rd, sh in worst]})
    out.sort(key=lambda x: -x["loss_total"])
    tot = sum(x["loss_total"] for x in out) or 1.0
    run = 0.0
    for x in out:
        run += x["loss_total"]; x["share"] = round(100 * x["loss_total"] / tot, 1); x["cum"] = round(100 * run / tot, 1)
    faster = [{"key": x["key"], "name": x["name"], "swct": x["swct"], "std": x["std"], "median": x["median"]}
              for x in out if x["std"] >= 1.0 and x["median"] < 0.5 * x["std"]]
    cyct = [x[3]["cycle"] for x in normal]
    med = round(st.median(cyct), 2) if cyct else None
    def mach(key):
        v = [x[3].get(key) for x in normal if isinstance(x[3].get(key), (int, float))]
        return {"median": round(st.median(v), 2), "per_cycle": round(st.mean(v), 2), "n": len(v)} if v else None
    return {"from": d_from, "to": d_to, "shift": shift, "max_cycle": max_cycle, "std_cycle": E.STD_CYCLE,
            "cycles": len(cyc), "normal": len(normal), "long": len(longc),
            "long_time": round(sum(x[3]["cycle"] - E.STD_CYCLE for x in longc), 1),
            "long_list": [{"e1": e1, "no": numb.get(round(e1, 2)), "date": rd, "shift": sh, "cycle": round(stp["cycle"], 1)}
                          for e1, rd, sh, stp in sorted(longc, key=lambda x: -x[3]["cycle"])[:15]],
            "median_cycle": med, "pph": round(2 * 3600 / med, 1) if med else None,
            "avg_cycle": round(st.mean(cyct), 2) if cyct else None,
            "shifts": [r[0] for r in c.execute("SELECT DISTINCT shift FROM cycles WHERE record_date BETWEEN ? AND ? AND shift IS NOT NULL ORDER BY 1", (d_from, d_to))],
            "pph_swct": round(2 * 3600 / E.STD_CYCLE, 1), "loss_per_cycle": round(sum(x["loss_per_cycle"] for x in out), 2),
            "elements": out, "faster": faster, "machine_wait": {"ST-1": mach("idle_m1"), "ST-2": mach("idle_m2")}}


PAGE = os.path.join(HERE, "page.html")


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
        if not os.path.exists(fn):
            return self._json({"error": "not ready"}, 404)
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

    def _user(self):
        h = self.headers.get("Authorization", "")
        return auth_user(h[7:] if h.lower().startswith("bearer ") else "")

    def _final_stream(self):
        """Pass a signed Final cycle video (with Range, for seeking) from the SWCT Final service."""
        hdr = {}
        if self.headers.get("Range"):
            hdr["Range"] = self.headers["Range"]
        try:
            r = urllib.request.urlopen(urllib.request.Request(FINAL_API + self.path, headers=hdr), timeout=20)
        except urllib.error.HTTPError as e:
            b = e.read() or b'{"error":"final"}'
            self.send_response(e.code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers()
            return self.wfile.write(b)
        except Exception:
            return self._json({"error": "SWCT Final service not running"}, 503)
        with r:
            self.send_response(r.status)
            for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Cache-Control"):
                if r.headers.get(h):
                    self.send_header(h, r.headers[h])
            self.end_headers()
            try:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                return

    def _final(self):
        """Pass /api/final/* to the SWCT Final service (127.0.0.1:7491, own login check), JSON only."""
        try:
            req = urllib.request.Request(FINAL_API + self.path, headers={"Authorization": self.headers.get("Authorization", "")})
            with urllib.request.urlopen(req, timeout=20) as r:
                b, code = r.read(), r.status
        except urllib.error.HTTPError as e:
            b, code = (e.read() or b'{"error":"final"}'), e.code
        except Exception:
            return self._json({"error": "SWCT Final service not running"}, 503)
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        if self.path != "/api/login":
            return self._json({"error": "not found"}, 404)
        n = int(self.headers.get("Content-Length") or 0)
        if n > 4096:
            return self._json({"error": "too large"}, 413)
        body = self.rfile.read(n)
        try:
            req = urllib.request.Request(MES_API + "/api/auth/login", data=body, method="POST",
                                         headers={"Content-Type": self.headers.get("Content-Type", "application/x-www-form-urlencoded")})
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.loads(r.read() or b"{}")
            return self._json({"access_token": d.get("access_token")})
        except urllib.error.HTTPError as e:
            return self._json({"error": "login failed"}, e.code if e.code in (400, 401, 403, 423, 429) else 401)
        except Exception:
            return self._json({"error": "MES not reachable"}, 502)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path in ("/", "/index.html"):
            b = open(PAGE, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        if u.path == "/api/ping":
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            return self.wfile.write(b'{"ok":true}')
        m = re.fullmatch(r"/clip/(\d{10}\.\d{2})\.mp4", u.path)
        if m:
            key, exp = m.group(1), q.get("exp", "0")
            if not exp.isdigit() or int(exp) < time.time() or not hmac.compare_digest(sign(key, int(exp)), q.get("sig", "")):
                return self._json({"error": "link expired"}, 403)
            return self._file(clip_path(float(key)), "video/mp4")
        if u.path.startswith("/final/clip/"):           # 07-12-2026: Final cycle videos (signed link, checked by swct-final)
            return self._final_stream()
        if not self._user():
            return self._json({"error": "login required"}, 401)
        if u.path.startswith("/api/final/"):              # 07-12-2026: Final inspection tab = service swct-final
            return self._final()
        if u.path == "/api/meta":
            return self._json({"line": "YNC-SS", "process": "SEAT TRACK (SWCT P3)", "steps": E.STEPS,
                               "swct": E.SWCT, "std_cycle": E.STD_CYCLE, "std_auto": E.STD_AUTO, "plc_delay": E.PLC_DELAY})
        if u.path == "/api/live":
            return self._json(live())
        if u.path == "/api/cycles":
            d = q.get("date") or ""
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
                return self._json({"error": "date"}, 400)
            sh = q.get("shift", "")
            if sh and not re.fullmatch(r"[A-Za-z0-9 _-]{1,20}", sh):
                return self._json({"error": "shift"}, 400)
            cyc = cycles_api(d, sh)
            shifts = [r[0] for r in qall("SELECT DISTINCT shift FROM cycles WHERE record_date=? ORDER BY 1", (d,))]
            return self._json({"cycles": cyc, "summary": summary(cyc), "shifts": shifts})
        if u.path == "/api/pareto":
            a, b = q.get("from", ""), q.get("to", "")
            if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", a) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", b)):
                return self._json({"error": "dates"}, 400)
            sh = q.get("shift", "")
            if sh and not re.fullmatch(r"[A-Za-z0-9 _-]{1,20}", sh):
                return self._json({"error": "shift"}, 400)
            try:
                mc = min(600.0, max(30.0, float(q.get("max_cycle", "45"))))
            except ValueError:
                mc = 45.0
            return self._json(pareto(a, b, sh, mc))
        if u.path == "/api/cycle":
            k = q.get("e1", "")
            if not re.fullmatch(r"\d{10}\.\d{1,2}", k):
                return self._json({"error": "e1"}, 400)
            d = cycle_detail(round(float(k), 2))
            return self._json(d) if d else self._json({"error": "no such cycle"}, 404)
        m = re.fullmatch(r"/api/snap/(04|05)", u.path)
        if m:
            fn = os.path.join(SNAP, f"live_{m.group(1)}.jpg")
            if not os.path.exists(fn):
                return self._json({"error": "no frame yet"}, 404)
            b = open(fn, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        return self._json({"error": "not found"}, 404)


def main() -> None:
    low_priority()
    mp.set_start_method("spawn")
    mgr = mp.Manager()
    status = mgr.dict()
    S.status = status
    q = mp.Queue(maxsize=5000)
    procs = {}

    def spawn(cam):
        p = mp.Process(target=worker, args=(cam, q, status), daemon=True, name=f"swct-{cam}")
        p.start(); procs[cam] = p
        log(f"worker {cam} pid {p.pid}")

    resume_from_log()
    for cam in CAMS:
        spawn(cam)
    job_q = mp.Queue()
    gp = mp.Process(target=gapper, args=(job_q, q), daemon=True, name="swct-gap")
    gp.start()
    threading.Thread(target=gap_scan, args=(job_q,), daemon=True).start()
    for fn in (consumer,):
        threading.Thread(target=fn, args=(q,), daemon=True).start()
    for fn in (plc_loop, finalize_loop, retention_loop, pose_writer, clip_loop):
        threading.Thread(target=fn, daemon=True).start()

    def watch():
        while True:
            time.sleep(10)
            for cam, p in list(procs.items()):
                if not p.is_alive():
                    log(f"worker {cam} exited ({p.exitcode}) — restarting")
                    spawn(cam)
    threading.Thread(target=watch, daemon=True).start()
    log(f"SWCT live started on :{PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()

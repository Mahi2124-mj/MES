#!/usr/bin/env python3
"""
CVR pilot — Continuous Video Recording on ONE camera, without touching anything.
(2026-11-19, operator: "sub assy me kisi ek camera pr alag se try kr, kuch change ya band nhi krna")

What it does
  * Never connects to the camera (most plant cameras allow ONE video session and the
    CMS holds it).  It follows the file the CMS is already writing for that camera
    (videos/cam_<camera>_<ms>.ts, a new one every 30 min) and copies the bytes into
    its own recorder — the same way the real CVR recorder would take them from the
    camera.
  * The recorder (ffmpeg, stream copy, no conversion) cuts 1-minute files aligned to
    the clock: data/seg/YYYYmmdd_HHMMSS.ts.
  * Index: data/index.sqlite — one row per 1-minute file (start, end, bytes).
  * Clip on tap: /clip?t0=&t1= copies a cycle's seconds out of the 1-minute files
    (no conversion, HEVC as the camera sends it) → MP4 with byte-range support.
    /clip?...&view=h264 converts that one clip to H.264 only so browsers without
    HEVC (Firefox on Linux) can show it — the real CVR has H.264 cameras.
  * Page: /  — the two machines on this camera, their recent cycles, a CVR clip for
    every cycle next to today's archive clip (if it has one), and live numbers.

Nothing in the CMS, the MES, the database or the camera is changed.  Database: read
only (cycles).  Writes only under ./data.  Low priority (nice 19, idle I/O).

Run:   ../"Deep (2)/Deep/Phase2/.venv-linux/bin/python" cvr_pilot.py
Stop:  kill $(cat data/pilot.pid)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PHASE2 = os.path.join(os.path.dirname(HERE), "Deep (2)", "Deep", "Phase2")
VIDEO_ROOT = os.getenv("CVR_VIDEO_ROOT", "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos")
ARCHIVE_ROOT = os.getenv("CVR_ARCHIVE_ROOT", "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/clips")
CAMERA = os.getenv("CVR_CAMERA", "cam_rainforce_bolt_pjw_m_c_1788930501")      # SA_4W_YNC bolt projection
SUBS = [int(x) for x in os.getenv("CVR_SUBS", "194,208").split(",")]           # machines on this camera
PORT = int(os.getenv("CVR_PORT", "7480"))
DATA = os.path.join(HERE, "data")
SEG = os.path.join(DATA, "seg")
CLIPS = os.path.join(DATA, "clips")
RETAIN_H = float(os.getenv("CVR_RETAIN_H", "48"))        # pilot keeps 2 days
CLIP_CACHE_H = 6
PREROLL, POSTROLL = 1.0, 1.0
LAG_S = float(os.getenv("CVR_LAG_S", "0.8"))   # capture → this recorder delay (CMS write + polling)
FFMPEG = "/usr/bin/ffmpeg"
MES_API = os.getenv("CVR_MES_API", "http://127.0.0.1:8080")   # login is the MES login (cvr.tbdi.in is public)
MAX_CLIP_S = 180                                                 # a cycle clip, never a long export
_view_sem = threading.Semaphore(1)                               # one H.264 view conversion at a time
TS_RE = re.compile(r"^cam_" + re.escape(CAMERA) + r"_(\d{13})\.ts$")
SEG_RE = re.compile(r"^(\d{8}_\d{6})\.ts$")

os.makedirs(SEG, exist_ok=True)
os.makedirs(CLIPS, exist_ok=True)
LOG = open(os.path.join(DATA, "pilot.log"), "a", buffering=1)
STATE = {"started": time.time(), "source": None, "bytes_in": 0, "switches": 0, "rec_restarts": 0,
         "rec_pid": None, "last_clip_ms": None, "clips_built": 0, "errors": 0}


def log(msg: str) -> None:
    LOG.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def low_priority() -> None:
    try:
        os.nice(19)
    except OSError:
        pass
    try:
        subprocess.run(["ionice", "-c3", "-p", str(os.getpid())], check=False, capture_output=True)
    except OSError:
        pass


# ── source: the file the CMS writes for this camera ─────────────────────────────
def newest_source():
    best = None
    with os.scandir(VIDEO_ROOT) as it:
        for e in it:
            m = TS_RE.match(e.name)
            if m and (best is None or int(m.group(1)) > best[0]):
                best = (int(m.group(1)), e.path)
    return best


def recorder_loop() -> None:
    """Pipe the CMS file's bytes (following each new 30-min file) into ffmpeg, which
    writes 1-minute files.  Restarts itself if anything stops."""
    while True:
        try:
            _record_once()
        except Exception as e:                       # never let the pilot die
            STATE["errors"] += 1
            log(f"recorder error: {e!r}")
        STATE["rec_restarts"] += 1
        time.sleep(5)


def _record_once() -> None:
    src = newest_source()
    if not src:
        log("no source file yet")
        time.sleep(10)
        return
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "warning",
           "-fflags", "+genpts+discardcorrupt", "-f", "mpegts", "-i", "pipe:0",
           "-map", "0:v:0", "-c", "copy",
           "-f", "segment", "-segment_time", "60", "-segment_atclocktime", "1",
           "-reset_timestamps", "1", "-strftime", "1", "-segment_format", "mpegts",
           os.path.join(SEG, "%Y%m%d_%H%M%S.ts")]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=LOG, preexec_fn=lambda: os.nice(19))
    STATE["rec_pid"] = p.pid
    log(f"recorder started pid {p.pid}")
    cur_ms, path = src
    f = open(path, "rb")
    size = os.path.getsize(path)
    f.seek(size - size % 188)                        # live edge, on a TS packet boundary (names = real time)
    STATE["source"] = os.path.basename(path)
    idle_since, last_check = None, 0.0
    try:
        while p.poll() is None:
            chunk = f.read(1 << 20)
            if chunk:
                p.stdin.write(chunk)
                STATE["bytes_in"] += len(chunk)
                idle_since = None
                continue
            now = time.time()
            idle_since = idle_since or now
            if now - last_check > 2:
                last_check = now
                nxt = newest_source()
                # the CMS started a new file and the old one stopped growing → follow it
                if nxt and nxt[0] > cur_ms and now - idle_since > 3:
                    f.close()
                    cur_ms, path = nxt
                    f = open(path, "rb")
                    STATE["source"] = os.path.basename(path)
                    STATE["switches"] += 1
                    log(f"following new CMS file {STATE['source']}")
                    continue
            if now - idle_since > 120:
                log("source idle 120 s — restarting recorder")
                break
            time.sleep(0.3)
    finally:
        try:
            f.close()
        except Exception:
            pass
        try:
            p.stdin.close()
        except Exception:
            pass
        try:
            p.wait(timeout=10)
        except Exception:
            p.kill()


# ── index ───────────────────────────────────────────────────────────────────────
def db():
    c = sqlite3.connect(os.path.join(DATA, "index.sqlite"), timeout=10)
    c.execute("""CREATE TABLE IF NOT EXISTS seg (name TEXT PRIMARY KEY, t_start REAL, t_end REAL,
                 bytes INTEGER, closed INTEGER)""")
    c.execute("CREATE TABLE IF NOT EXISTS kf (name TEXT PRIMARY KEY, kfs TEXT)")
    return c


def keyframes(name: str) -> list:
    """Keyframe positions (s from the segment's start) — stored once a segment is closed."""
    c = db()
    row = c.execute("SELECT kfs FROM kf WHERE name = ?", (name,)).fetchone()
    if row:
        c.close()
        return json.loads(row[0])
    fp = os.path.join(SEG, name)
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
                        "-show_entries", "frame=pts_time", "-of", "csv=p=0", fp], capture_output=True, text=True, timeout=30)
    st = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0", fp],
                        capture_output=True, text=True, timeout=30).stdout.strip()
    base = float(st or 0)
    ks = sorted(round(float(x) - base, 3) for x in r.stdout.split() if x.strip())
    closed = c.execute("SELECT closed FROM seg WHERE name = ?", (name,)).fetchone()
    if closed and closed[0]:
        c.execute("INSERT OR REPLACE INTO kf VALUES (?, ?)", (name, json.dumps(ks)))
        c.commit()
    c.close()
    return ks


def index_loop() -> None:
    while True:
        try:
            names = sorted(n for n in os.listdir(SEG) if SEG_RE.match(n))
            starts = [time.mktime(dt.datetime.strptime(SEG_RE.match(n).group(1), "%Y%m%d_%H%M%S").timetuple())
                      for n in names]
            c = db()
            for i, n in enumerate(names):
                closed = i < len(names) - 1
                t_end = starts[i + 1] if closed else time.time()
                c.execute("INSERT OR REPLACE INTO seg VALUES (?,?,?,?,?)",
                          (n, starts[i], t_end, os.path.getsize(os.path.join(SEG, n)), int(closed)))
            c.execute(f"DELETE FROM seg WHERE name NOT IN ({','.join('?' * len(names)) or 'NULL'})", names)
            c.commit()
            todo = [r[0] for r in c.execute("SELECT name FROM seg WHERE closed = 1 AND name NOT IN (SELECT name FROM kf)")]
            c.close()
            for n in todo[-5:]:                       # keyframe list as soon as a file closes → fast taps
                keyframes(n)
        except Exception as e:
            STATE["errors"] += 1
            log(f"index error: {e!r}")
        time.sleep(15)


def retention_loop() -> None:
    while True:
        try:
            cut = time.time() - RETAIN_H * 3600
            for n in os.listdir(SEG):
                fp = os.path.join(SEG, n)
                if os.path.getmtime(fp) < cut:
                    os.remove(fp)
            ccut = time.time() - CLIP_CACHE_H * 3600
            for n in os.listdir(CLIPS):
                fp = os.path.join(CLIPS, n)
                if os.path.getmtime(fp) < ccut:
                    os.remove(fp)
        except Exception as e:
            log(f"retention error: {e!r}")
        time.sleep(600)


# ── clip on tap ─────────────────────────────────────────────────────────────────
_build_locks: dict = {}
_build_guard = threading.Lock()


def _ff(args: list) -> str:
    r = subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y"] + args, capture_output=True, text=True, timeout=60)
    return "" if r.returncode == 0 else (r.stderr or "ffmpeg failed")[-200:]


def build_clip(t0: float, t1: float, view: str = "") -> tuple:
    a, b = t0 - PREROLL, t1 + POSTROLL
    c = db()
    rows = c.execute("SELECT name, t_start, t_end FROM seg WHERE t_end > ? AND t_start < ? ORDER BY t_start",
                     (a - 2, b + 2)).fetchall()
    c.close()
    if not rows:
        return None, "not recorded (before the pilot started, or older than 48 h)"
    if rows[0][1] > a:
        return None, "the start of this cycle is before the pilot started"
    key = hashlib.sha1(f"{t0:.3f}-{t1:.3f}".encode()).hexdigest()[:16]
    out = os.path.join(CLIPS, key + ".mp4")
    out_view = os.path.join(CLIPS, key + ".h264.mp4")
    with _build_guard:
        lock = _build_locks.setdefault(key, threading.Lock())
    with lock:
        t_begin = time.time()
        if not os.path.exists(out):
            # position inside a segment: wall time - segment start + capture lag
            first, first_start = rows[0][0], rows[0][1]
            pos_a = a - first_start + LAG_S
            ks = [k for k in keyframes(first) if k <= pos_a + 0.01]
            kf = ks[-1] if ks else 0.0                    # start on the keyframe just before
            mp4 = ["-map", "0:v:0", "-c", "copy", "-tag:v", "hvc1", "-movflags", "+faststart", "-f", "mp4", out + ".part"]
            last_name, last_start = rows[-1][0], rows[-1][1]
            if len(rows) == 1 or b - first_start + LAG_S <= rows[0][2] - first_start:
                err = _ff(["-ss", f"{kf:.3f}", "-i", os.path.join(SEG, first),
                           "-t", f"{(b - first_start + LAG_S) - kf:.3f}"] + mp4)
            else:                                         # spans 1-minute files: cut the ends, join
                parts, tmp = [], []
                p0 = os.path.join(CLIPS, key + ".p0.ts")
                err = _ff(["-ss", f"{kf:.3f}", "-i", os.path.join(SEG, first), "-map", "0:v:0", "-c", "copy", "-f", "mpegts", p0])
                parts.append(p0); tmp.append(p0)
                for n, _, _ in rows[1:-1]:
                    parts.append(os.path.join(SEG, n))
                pn = os.path.join(CLIPS, key + ".pn.ts")
                err = err or _ff(["-i", os.path.join(SEG, last_name), "-t", f"{max(0.1, b - last_start + LAG_S):.3f}",
                                  "-map", "0:v:0", "-c", "copy", "-f", "mpegts", pn])
                parts.append(pn); tmp.append(pn)
                lst = os.path.join(CLIPS, key + ".txt")
                with open(lst, "w") as fh:
                    fh.writelines(f"file '{x}'\n" for x in parts)
                tmp.append(lst)
                err = err or _ff(["-f", "concat", "-safe", "0", "-i", lst] + mp4)
                for x in tmp:
                    try:
                        os.remove(x)
                    except OSError:
                        pass
            if err or not os.path.exists(out + ".part"):
                STATE["errors"] += 1
                return None, "cut failed: " + err
            os.replace(out + ".part", out)
            STATE["clips_built"] += 1
            STATE["last_clip_ms"] = round((time.time() - t_begin) * 1000)
            log(f"clip {key} built in {STATE['last_clip_ms']} ms ({os.path.getsize(out)} B)")
        if view != "h264":
            return out, None
        if not os.path.exists(out_view):              # viewing aid only (browsers without HEVC)
            r = subprocess.run(["nice", "-n", "15", FFMPEG, "-nostdin", "-loglevel", "error", "-i", out,
                                "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                                "-vf", "scale=1280:-2", "-pix_fmt", "yuv420p", "-threads", "4",
                                "-movflags", "+faststart", "-f", "mp4", out_view + ".part"],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                return None, "H.264 view failed: " + (r.stderr or "")[-200:]
            os.replace(out_view + ".part", out_view)
        return out_view, None


# ── cycles (read only) ──────────────────────────────────────────────────────────
def cycles(hours: float = 2.0) -> list:
    sys.path.insert(0, PHASE2)
    import database                                   # noqa: E402 — the MES's own connection settings
    with database.get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '10s'")
        cur.execute("""SELECT c.sub_plc_id, p.machine_name, c.line_id, c.record_date::text, c.shift_name, c.cycle_seq,
                              extract(epoch from c.ts_start), extract(epoch from c.ts_end), c.ct_seconds, c.is_ng
                         FROM mes_submachine_ct_log c JOIN mes_plc_configs p ON p.id = c.sub_plc_id
                        WHERE c.sub_plc_id = ANY(%s) AND c.ts_end >= now() - make_interval(secs => %s)
                        ORDER BY c.ts_end DESC LIMIT 600""", (SUBS, hours * 3600))
        rows = cur.fetchall()
        conn.rollback()
    return [{"sub": r[0], "machine": r[1], "line_id": r[2], "date": r[3], "shift": r[4], "seq": r[5],
             "t0": float(r[6]), "t1": float(r[7]), "ct": float(r[8] or 0), "ng": bool(r[9])} for r in rows]


def stats() -> dict:
    c = db()
    rows = c.execute("SELECT t_start, t_end, bytes, closed FROM seg ORDER BY t_start").fetchall()
    c.close()
    closed = [r for r in rows if r[3]]
    last10 = closed[-10:]
    mb_min = (sum(r[2] for r in last10) / 1e6) / max(1e-9, sum(r[1] - r[0] for r in last10) / 60) if last10 else None
    cpu = None
    pid = STATE.get("rec_pid")
    try:
        with open(f"/proc/{pid}/stat") as fh:
            parts = fh.read().split(")")[-1].split()
        ticks = int(parts[11]) + int(parts[12])
        age = time.time() - STATE.get("_rec_t", time.time())
        prev = STATE.get("_rec_ticks")
        if prev is not None and age > 0:
            cpu = round((ticks - prev) / os.sysconf("SC_CLK_TCK") / age * 100, 2)
        STATE["_rec_ticks"], STATE["_rec_t"] = ticks, time.time()
    except Exception:
        pass
    return {"camera": CAMERA, "machines": SUBS, "running_since": dt.datetime.fromtimestamp(STATE["started"]).isoformat(timespec="seconds"),
            "source_file": STATE["source"], "files_followed": STATE["switches"],
            "segments": len(rows), "segments_bytes": sum(r[2] for r in rows),
            "recorded_from": dt.datetime.fromtimestamp(rows[0][0]).isoformat(timespec="seconds") if rows else None,
            "newest_segment_age_s": round(time.time() - rows[-1][0], 1) if rows else None,
            "mb_per_min": round(mb_min, 2) if mb_min else None,
            "tb_30d_this_camera_22h": round(mb_min * 60 * 22.5 * 30 / 1e6, 2) if mb_min else None,
            "recorder_cpu_pct": cpu, "clips_built": STATE["clips_built"], "last_clip_ms": STATE["last_clip_ms"],
            "recorder_restarts": STATE["rec_restarts"], "errors": STATE["errors"]}


# ── login: the MES's own (token checked by the MES API; no password is kept here) ─────
_tok_ok: dict = {}


def auth_user(token: str):
    if not token:
        return None
    hit = _tok_ok.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        req = urllib.request.Request(MES_API + "/api/auth/me", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=8) as r:
            me = json.loads(r.read() or b"{}")
    except Exception:
        _tok_ok.pop(token, None)
        return None
    name = me.get("username") or me.get("name") or "user"
    _tok_ok[token] = (time.time() + 300, name)
    if len(_tok_ok) > 500:
        for k in [k for k, v in _tok_ok.items() if v[0] < time.time()]:
            _tok_ok.pop(k, None)
    return name


ARCH_Q = {"date": re.compile(r"^\d{4}-\d{2}-\d{2}$"), "line_id": re.compile(r"^\d{1,6}$"),
          "shift": re.compile(r"^[A-Z]{1,3}$"), "sub": re.compile(r"^\d{1,6}$"), "seq": re.compile(r"^\d{1,7}$")}


# ── web ─────────────────────────────────────────────────────────────────────────
def PAGE() -> str:                                   # read on every request (a kept file handle returns "" after the first read)
    with open(os.path.join(HERE, "pilot.html"), encoding="utf-8") as fh:
        return fh.read()


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _token(self, q) -> str:
        h = self.headers.get("Authorization", "")
        return h[7:] if h.lower().startswith("bearer ") else q.get("token", "")

    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/api/login":
            return self._json({"error": "not found"}, 404)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 4096:
                return self._json({"error": "bad request"}, 400)
            body = self.rfile.read(n)
            req = urllib.request.Request(MES_API + "/api/auth/login", data=body, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    tok = json.loads(r.read() or b"{}").get("access_token")
            except urllib.error.HTTPError as e:
                detail = "Incorrect username or password" if e.code == 401 else (
                    "Too many attempts — try again later" if e.code == 429 else f"Login failed ({e.code})")
                log(f"login refused ({e.code}) from {self.headers.get('CF-Connecting-IP') or self.client_address[0]}")
                return self._json({"error": detail}, 401)
            user = auth_user(tok or "")
            log(f"login ok: {user} from {self.headers.get('CF-Connecting-IP') or self.client_address[0]}")
            return self._json({"access_token": tok, "user": user})
        except Exception as e:
            log(f"login error: {e!r}")
            return self._json({"error": "login service not answering"}, 502)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path not in ("/", "/index.html") and not auth_user(self._token(q)):
                return self._json({"error": "login required"}, 401)
            if u.path in ("/", "/index.html"):
                body = PAGE().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/stats":
                self._json(stats())
            elif u.path == "/api/cycles":
                c = db()
                first = (c.execute("SELECT min(t_start) FROM seg").fetchone() or [None])[0]
                c.close()
                rows = cycles(float(q.get("hours", 2)))
                for r in rows:
                    r["recorded"] = bool(first and r["t0"] - PREROLL >= first)
                    # does today's clip archive have this cycle? (read only: a file check)
                    base = os.path.join(ARCHIVE_ROOT, r["date"], f"line_{r['line_id']}", r["shift"],
                                        f"sub_{r['sub']}", f"cycle_{r['seq']}")
                    r["archive"] = os.path.exists(base + ".mp4") or os.path.exists(base + "_ng.mp4")
                self._json({"cycles": rows, "recorded_from": first})
            elif u.path == "/clip":
                t0, t1 = float(q["t0"]), float(q["t1"])
                if not (0 < t1 - t0 <= MAX_CLIP_S) or t0 < time.time() - (RETAIN_H + 1) * 3600:
                    return self._json({"error": "a cycle clip of up to 3 minutes from the last 48 h"}, 400)
                if q.get("view") == "h264":
                    with _view_sem:
                        path, err = build_clip(t0, t1, "h264")
                else:
                    path, err = build_clip(t0, t1, "")
                if err:
                    return self._json({"error": err}, 404)
                self._serve(path)
            elif u.path == "/archive":                 # today's archive clip of a cycle (read only)
                if not all(k in q and ARCH_Q[k].match(q[k]) for k in ARCH_Q):
                    return self._json({"error": "bad request"}, 400)
                base = os.path.join(ARCHIVE_ROOT, q["date"], f"line_{q['line_id']}", q["shift"],
                                    f"sub_{q['sub']}", f"cycle_{q['seq']}")
                fp = base + ("_ng.mp4" if q.get("ng") == "true" else ".mp4")
                if not os.path.exists(fp):
                    fp = base + (".mp4" if q.get("ng") == "true" else "_ng.mp4")
                if not os.path.exists(fp):
                    return self._json({"error": "no archive clip"}, 404)
                self._serve(fp)
            else:
                self._json({"error": "not found"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            STATE["errors"] += 1
            log(f"http error {u.path}: {e!r}")
            try:
                self._json({"error": str(e)[:200]}, 500)
            except Exception:
                pass

    def _serve(self, path):
        size = os.path.getsize(path)
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        start, end = 0, size - 1
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                buf = fh.read(min(262144, left))
                if not buf:
                    break
                self.wfile.write(buf)
                left -= len(buf)


def main() -> None:
    low_priority()
    with open(os.path.join(DATA, "pilot.pid"), "w") as fh:
        fh.write(str(os.getpid()))
    log(f"pilot start: camera {CAMERA}, machines {SUBS}, port {PORT}")
    for fn in (recorder_loop, index_loop, retention_loop):
        threading.Thread(target=fn, daemon=True, name=fn.__name__).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()

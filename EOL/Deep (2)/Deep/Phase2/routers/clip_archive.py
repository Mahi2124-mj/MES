"""
clip_archive.py — keep the clips operators actually open, on disk, forever.

WHY
There is no per-cycle video file anywhere.  Each camera writes ONE rolling
MPEG-TS (~1 GB, ~50 min of footage) and every click cuts its window out of that
file — a full transcode (HEVC -> H.264, rescaled, resampled to CFR 25 because
the cameras deliver ~13 fps against a nominal 25).  Measured on this box: a
first click costs 2.7 s, the same clip again costs 0.68 s once CMS has it
cached.  There is no GPU here, so that transcode is CPU and it IS the wait.

So render the ones that get clicked BEFORE anyone clicks, and keep them.

WHICH ONES, AND WHY NOT ALL
Measured over a full day: 175,354 cycles.  All of them would be 312 GB/day
(fine — 21 TB free) but ~13 CPU cores running 24/7 (not fine — 67 camera
recorders already hold this box at load ~35).  The ones operators actually open
are the over-target dots and the Alarms; the ordinary green cycles are never
touched.  That subset is ~34% of cycles: ~79 GB and ~3.7 cores a day, and it is
exactly the set behind the yellow OVER TARGET badge and the Alarm markers.

Everything else is untouched and still renders on demand, exactly as before.

THE 50-MINUTE DEADLINE
The rolling .ts holds only ~50 minutes.  A clip that is not rendered inside that
window can never be rendered — the footage is gone.  So the worker walks the
NEWEST unarchived cycles first and ignores anything already past the window;
falling behind loses clips rather than queueing work that would fail anyway.

HOW IT RENDERS
Through the very same /cycle-video routes the browser uses, so the archived file
is byte-identical to what a click would have produced — including the Alarm
clip's extension through the following cycle.  Rebuilding the window arithmetic
here would risk archiving something subtly different from what gets served.

SERVING
On a hit the route streams the file straight off disk with real HTTP Range
support.  Starlette 0.36's FileResponse does NOT implement Range, and without it
the player cannot seek or scrub, so the byte-range handling below is written out
rather than inherited.
"""

import bisect
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import date, datetime, timedelta
from typing import Optional

import requests
from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from database import get_conn, dict_cursor


def _int_env(name: str, default: int, low: int = 0) -> int:
    try:
        return max(low, int(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return default


# Sits on the 21 TB video volume next to the rolling .ts files, NOT in /tmp —
# /tmp here is tmpfs (RAM) and is swept every 10 minutes, which is precisely
# what this module exists to outlive.
ARCHIVE_ROOT = os.environ.get(
    "CLIP_ARCHIVE_ROOT",
    "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/clips")

ENABLED      = os.environ.get("CLIP_ARCHIVE", "1") == "1"
# 2026-12-07 — COPY MODE ON A SECOND DISK (operator: "separate disk … one by one zone … all connections").
# For the zones listed in COPY_ZONES_FILE a cycle clip is CUT WITHOUT RE-ENCODING (ffmpeg -c copy: ~0.2 s and
# ~0.2 core a clip instead of 1.5-6 s and 1-15 cores; measured 07-12 on live footage) and written under
# COPY_ROOT on sdd instead of ARCHIVE_ROOT on the video disk.  It keeps the camera's own format and size and
# starts on the keyframe at or before the cycle (cameras send one a second).  Zones are added one by one by
# editing the file — re-read every minute, no restart.  Every reader looks in BOTH roots (clip_paths), so the
# clips already on the video disk keep playing.  Falls back to the old re-encode on the video disk whenever
# COPY_ROOT's disk is not mounted or has less than COPY_MIN_FREE_GB free.  Copy clips are deleted by kind
# (OK / over target / NG) after the days set in the CMS: Admin -> Storage & Retention -> "Clip retention by
# type" (video_config.json "clip_retention", CMS defaults 7 / 30 / 30).
COPY_ROOT = os.environ.get(
    "CLIP_COPY_ROOT", "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/eol-clips")
COPY_ZONES_FILE = os.environ.get(
    "CLIP_COPY_ZONES_FILE",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "clip_copy_zones.json"))
COPY_MIN_FREE_GB = float(os.environ.get("CLIP_COPY_MIN_FREE_GB", "1000") or 1000)
COPY_TAIL_S = 0.5            # a copy starts up to ~1 s early on a keyframe; keep the end too
# 2026-12-08 — copies are built in RAM and written to sdd in one go (see _render_direct)
COPY_TMP_DIR = os.environ.get("CLIP_COPY_TMP", "/dev/shm/mes_clipcopy")
COPY_TMP_MAX_S = float(os.environ.get("CLIP_COPY_TMP_MAX_S", "300") or 300)    # longer windows: on disk
COPY_TMP_MIN_FREE_GB = float(os.environ.get("CLIP_COPY_TMP_MIN_FREE_GB", "8") or 8)
CMS_VIDEO_CFG = os.environ.get(
    "CMS_VIDEO_CONFIG",
    "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/"
    "New folder (2)/New folder (2)/backend/video_config.json")
COPY_RETAIN_DEFAULTS = {"ok": 7, "over": 30, "ng": 30}   # the CMS's own defaults
# 2026-08-12 — sized to KEEP UP, now that the chatter-extraction fix returned
# ~40 cores.  The plant produces ~2 cycles/s; one archive pass costs ~2.8 s of
# wall (render + validate + proxy) but only ~6 core-seconds, so ~6 in flight
# tracks production at roughly 13 cores.  Serialised at 1 it fell permanently
# behind and clips aged out of the .ts window unarchived.
# Sized from measurement, not guesswork: one clip costs ~14 core-seconds and
# ~9.7 s of wall (most of it waiting on CMS, not burning CPU).  63-77 clips/min
# therefore needs ~12 in flight and ~15-22 cores — and this box genuinely has
# ~39 free once you measure real CPU instead of loadavg.
# The fast lane below now handles the clips that matter most, so the bulk
# round no longer needs to run wide — 18 + 8 together pushed the box to load 76.
# 2026-08-12 — raised 8 -> 16 once _drain() removed the lockstep barrier.  With
# the barrier in place extra workers were pointless (they just waited on the
# slowest clip of each chunk); without it a slot is refilled the instant it
# frees, so the width is real.  A clip is latency-bound, not CPU-bound — most of
# its ~6 s is spent seeking a growing 1 GB .ts, not encoding — so 16 in flight
# costs far less than 16 cores.  MIN_IDLE_CORES is still the hard ceiling.
# 2026-08-12 (later) — 16 -> 10 once rendering moved in-process.  Through the
# CMS the number was free: extra workers only queued.  Now every worker really
# does start an ffmpeg (~3.6 cores, ~2.5 s), so 16 would ask for ~57 cores and
# only ~38 are free — it would starve the recorders instead of the CMS queue.
# 10 costs ~36 at peak and still yields ~240 clips/min against ~169 produced,
# so the archive keeps up with headroom.  MIN_IDLE_CORES remains the backstop.
# 2026-09-16 — 10 → 14.  The core math above assumed every render was libx264
# (~3.6 cores each).  Renders now take the GPU lane first (NVENC ≈ 0.7 core, and
# GPU_WAIT_S makes them wait for it rather than spill), and a 20-user emulator
# measured the box at ~78% idle CPU while clips were still being cut on demand
# at click time.  14 buys backfill throughput without crowding the recorders;
# MIN_IDLE_CORES is still the hard backstop.
PARALLEL     = _int_env("CLIP_ARCHIVE_PARALLEL", 8, low=1)
# 2026-08-11 — LOAD CEILING.  The first run went at the backlog with 2 workers
# and pushed this box from ~35 to load 99: each render's libx264 takes ~8 cores,
# and the clip pre-warmer and 67 camera recorders are already competing for the
# same 64.  Speculative work must never crowd out the live system, so a round is
# skipped whenever the 1-minute load is already above this.  Missing a few
# clips is fine — they simply render on demand like before.
# 2026-08-12 — THROTTLE ON REAL CPU, NOT LOADAVG.  The ceiling used to compare
# os.getloadavg() against the core count, but loadavg counts processes stuck in
# uninterruptible I/O as well as ones actually running.  With 73 recorders
# streaming to a spinning disk this box sits at load ~50 while only ~25 cores
# are truly busy — so the worker kept pausing itself with ~39 cores idle and
# coverage stalled around 30%.  Measured directly from /proc/stat instead:
# pause only when genuinely little CPU is left.
# 2026-09-16 — 8 → 5.  Measured during the 20-user emulator: 78% of the 64
# cores idle, GPU ~20%, yet clips were still being cut at click time.  The
# gate was pausing speculative work while the box had ample headroom; 5 keeps
# a real reserve for the recorders without stalling the archive.
MIN_IDLE_CORES = float(os.environ.get("CLIP_ARCHIVE_MIN_IDLE_CORES", "8") or 8)
LOAD_CEILING = float(os.environ.get("CLIP_ARCHIVE_LOAD_CEILING", "0") or 0)  # 0 = off
# Deprecated 2026-08-12: no longer read anywhere.  Pacing between chunks only
# existed to soften the lockstep rounds; _drain() feeds continuously and the
# load ceiling is the throttle, so an artificial sleep would just lose
# throughput.  Kept only so an existing CLIP_ARCHIVE_PACE in the environment
# does not read as a setting that still works.
PACE_S       = 0.0
RETAIN_DAYS  = _int_env("CLIP_ARCHIVE_RETAIN_DAYS", 30, low=1)
# Stay clear of the ~50 min .ts window; past this a render would just 404.
WINDOW_MIN   = _int_env("CLIP_ARCHIVE_WINDOW_MIN", 42, low=5)
BATCH        = _int_env("CLIP_ARCHIVE_BATCH", 120, low=1)
# 2026-08-11 — operator: archive EVERY cycle, not just the over-target/Alarm
# ones, so every dot opens instantly.  Kept as a switch because it is the
# expensive mode: ~175k cycles/day is ~312 GB and ~13 CPU-cores of transcode a
# day, against ~79 GB and ~3.7 cores for the interesting subset.  The load
# ceiling below is what keeps that affordable — it simply archives less on a
# busy box instead of fighting the live system for cores.
# 2026-08-12 — back to the interesting subset by measurement, not preference.
# The plant produces ~205 cycles/min; archiving ALL of them needs ~40 cores
# sustained, which do not exist next to 73 camera recorders — so most cycles
# aged out of the 50-minute .ts window unarchived anyway and the result was
# unpredictable (some dots instant, most not).  Alarm + over-target is ~70/min,
# which this worker CAN keep up with, and it is exactly the set operators open.
# Ordinary green cycles keep rendering on demand, as they always did.
#
# 2026-08-12 (later) — ON again, because that measurement was taken through the
# lockstep barrier now fixed in _drain(): the worker was managing ~51 clips/min
# with 40 of 64 cores idle, so "not enough CPU" was really "not enough clips in
# flight".  Operators open ordinary green dots too, and every one of those was
# a 4-8 s wait.  Degradation stays graceful — _pending() orders NG first, then
# over-target, then ordinary, so if the box ever cannot keep up it is the green
# cycles that go unarchived, exactly as in the subset mode.
ARCHIVE_ALL  = os.environ.get("CLIP_ARCHIVE_ALL", "1") != "0"
# Idle gap between rounds.  Was 20 s, which was pure dead time — a round of 40
# clips takes ~19 s, so the worker was asleep for half its life and throughput
# halved.  The load ceiling is the throttle; this only stops a hot spin when
# there is nothing to archive.
SLEEP_S      = _int_env("CLIP_ARCHIVE_SLEEP", 1, low=1)
# Dedicated fast lane for the newest dot per machine (see _newest_loop).
# 2026-09-16 — 8 → 20 workers, poll every 1 s instead of 2.  THIS is the lane
# that decides what the operator experiences: they almost always click the
# newest dot, and a 20-user emulator showed only 5% of opens finding a
# pre-rendered clip — 77% were still being cut on demand (4-10 s) because the
# newest cycle had not been archived yet when it was clicked.  Widening the
# fast lane and halving its poll gets the clip written within seconds of the
# cycle closing, which is what turns a click into a sub-second file serve.
# 2026-09-17 — 20 → 12.  Sizing the two lanes independently was the mistake:
# NEWEST(20) + PARALLEL(14) = 34 possible concurrent renders against only 20
# GPU slots, so 14 of them spilled to the libx264 CPU lane at ~5 cores each
# and drove this 64-core box to load 70 (measured: 21 libx264 alive, archive
# counters cpu=4681 vs gpu=2596).  NEWEST(12) + PARALLEL(8) = 20 now matches
# GPU_PARALLEL exactly, so renders stay on the cheap GPU lane.
NEWEST_PARALLEL = _int_env("CLIP_ARCHIVE_NEWEST_PARALLEL", 12, low=1)
NEWEST_SLEEP    = _int_env("CLIP_ARCHIVE_NEWEST_SLEEP", 1, low=1)
TIMEOUT      = _int_env("CLIP_ARCHIVE_TIMEOUT", 90, low=10)
SELF_BASE    = os.environ.get("MES_SELF_BASE", "http://127.0.0.1:8080").rstrip("/")

def _idle_cores(sample: float = 0.25) -> float:
    """Cores genuinely idle right now, from /proc/stat.

    loadavg is the wrong signal here (it includes I/O wait); this is the actual
    unused CPU, which is what a transcode needs.
    """
    def snap():
        with open("/proc/stat") as fh:
            p = fh.readline().split()[1:]
        v = [int(x) for x in p[:8]]
        return sum(v), v[3] + v[4]          # total, idle+iowait
    t0, i0 = snap()
    time.sleep(sample)
    t1, i1 = snap()
    dt = max(1, t1 - t0)
    return (i1 - i0) / dt * (os.cpu_count() or 1)


# 2026-09-22 — AVERAGED idle.  The feeder used a 0.1 s /proc/stat sample, and
# one libx264 clip bursts across many cores for a moment, so the sample kept
# dipping under the ceiling and every round stopped after its first PARALLEL
# clips (measured: rounds of rows=118 ok=8) while the box averaged ~47 idle
# cores.  A background sampler keeps a ~2 s average instead; processes that do
# not run the sampler (request workers) fall back to the direct probe.
_IDLE = {"v": None, "t": 0.0}


def _idle_sampler() -> None:
    hist = []
    ncpu = os.cpu_count() or 1
    while True:
        try:
            with open("/proc/stat") as fh:
                p = fh.readline().split()[1:]
            v = [int(x) for x in p[:8]]
            now = time.time()
            hist.append((now, sum(v), v[3] + v[4]))
            while len(hist) > 2 and now - hist[1][0] >= 2.0:
                hist.pop(0)
            t0, tot0, idl0 = hist[0]
            if now - t0 >= 1.0:
                _IDLE["v"] = (v[3] + v[4] - idl0) / max(1, sum(v) - tot0) * ncpu
                _IDLE["t"] = now
        except Exception:
            pass
        time.sleep(0.25)


def _idle_avg() -> float:
    if _IDLE["v"] is not None and time.time() - _IDLE["t"] < 5.0:
        return _IDLE["v"]
    return _idle_cores()


_MIN_BYTES = 40 * 1024          # smaller than this is a frameless stub, not a clip

# ── DIRECT RENDER — cut the clip here, not through the CMS ────────────────
# 2026-08-12 — WHY THIS EXISTS, measured rather than guessed.
#
# Every archive job used to be an HTTP GET to this app's own clip endpoint,
# which proxied to the CMS, which ran ffmpeg.  The CMS caps concurrent renders
# at CLIP_RENDER_PARALLEL (16 here) — so 16 archive workers occupied ALL of it,
# and an operator's click had to queue behind them.  Measured during B shift:
# a direct CMS call for a settled 3-15 min old cycle took 33-44 s, and even
# clips already ON DISK came back in 22-33 s because the request still had to
# traverse the same saturated path.  The box meanwhile sat with 38 of 64 cores
# idle, the disk at 5% and ffprobe at 0.14 s: nothing was actually busy.  The
# archive was not competing for CPU, it was competing for the CMS's queue slots
# — with the very operators it exists to serve.
#
# So the bulk archiver stops asking anyone.  It reads the same .ts the CMS
# would have read and runs the same ffmpeg, in this process, against the idle
# cores.  The CMS's 16 slots then belong entirely to interactive clicks.
#
# The window maths below is the CMS's, deliberately copied rather than
# approximated (api_server.py, "CONTENT-ANCHORED .ts TIMELINE"): a recording's
# filename holds the time the RECORDER started, not the time of its first
# frame, and a struggling camera drifts 37-46 s behind wall-clock.  Anchoring
# at the end — content_start = mtime - probed_duration — is exact at the tail,
# which is where live cycles live.  Get this wrong and clips are silently
# offset, so it must stay in step with the CMS.
VIDEO_ROOT = os.environ.get(
    "CLIP_ARCHIVE_VIDEO_ROOT",
    "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos")
FFMPEG_BIN  = os.environ.get("CLIP_ARCHIVE_FFMPEG",  "/usr/bin/ffmpeg")
FFPROBE_BIN = os.environ.get("CLIP_ARCHIVE_FFPROBE", "/usr/bin/ffprobe")
DIRECT_RENDER = os.environ.get("CLIP_ARCHIVE_DIRECT", "1") != "0"
# Same clamp the clip endpoint applies, so a direct render and an on-demand one
# produce the same clip for a very long cycle instead of two different lengths.
_CLIP_MAX_SECONDS = float(os.environ.get("CLIP_MAX_SECONDS", "120") or 120)

# 2026-11-13 — MAIN-LINE CLIP SHIFT (operator: "YNC seat slider pe 2 cycle ki 1
# clip kat rhi h").  A main-line log row is the PLC's OK pulse, and the clip was
# the cycle-time window that ENDS on that pulse.  On YNC-SS Final Inspection
# (line 2, L108) the pulse fires when the guard door CLOSES, i.e. at the START
# of the inspection.  Measured on the camera, 13-Nov 15:33-16:03, 132 cycles:
# the door closes 0.36 s after L108 (130 of 132 within 1 s) and opens ~5 s
# after it, and the part is in the box by ~+8 s.  So every clip showed the
# PREVIOUS part's inspection and ended on the next part being loaded (0 of 102
# clips held their own part's inspection).  For the lines listed here the OK
# window keeps its length (= the cycle time) but moves later by this many
# seconds (8 s -> 81 % hold their own part's complete inspection; replaced for
# OK clips on 18-Nov by the next-door-close end, see DOOR_PRE_S).  An Alarm
# clip keeps its start (the NG pulse fires at the END of the inspection) and
# its run-on to the next cycle ends where that cycle's own clip ends.
# Format "line_id:seconds,..."; an empty value switches the shift off.
def _parse_main_shift(raw):
    out = {}
    for tok in (raw or "").split(","):
        if ":" not in tok:
            continue
        k, v = tok.split(":", 1)
        try:
            lid, sec = int(k.strip()), float(v.strip())
        except ValueError:
            continue
        if 0 < sec <= 30:
            out[lid] = sec
    return out


# 2026-12-21 (operator: "YNC seat slider pe video cutting ka logic bhi baki lines jaisa kar de, video clip gadbad aa rahi
# hai"): no line is shifted any more -> YNC-SS (line 2) clips = [count - CT - 1 s, count] like every other line.
# Was "2:8" (13-Nov .. 21-Dec); set CLIP_MAIN_SHIFT_S="2:8" to bring the door-close window back.
MAIN_CLIP_SHIFT = _parse_main_shift(os.environ.get("CLIP_MAIN_SHIFT_S", ""))
# 2026-11-18 10:50 — the START below was replaced: an OK clip starts at the
# 13-Nov start (ts - ct - 1 + shift) so its length matches the cycle time
# again (a 62.81 s cycle had a 13 s video); only the END rule stays.
# 2026-11-18 — DOUBLE CYCLE (operator: "ync slider par double cycle ki video
# clip cut ho rahi hai").  The fixed +8 s end cut off every long inspection:
# when the Final runs its test twice the guard door stays shut 8-24 s instead
# of 3-5 s (measured on the camera: 29-70 % of parts per 20 min; 1 of 81 such
# clips showed the part come out).  So on the lines above an OK clip now runs
# from DOOR_PRE_S before its own L108 (the part being loaded) to the NEXT part's
# L108, i.e. the next door close, whatever the inspection length; at most
# DOOR_MAX_S after its own L108 (the line stopped).  Measured on three 20-min
# blocks (08:40, 21:20, 02:20): own part complete 99-100 % (was 18-75 %),
# double cycles 80 of 81 (was 1), the previous part coming out at the start
# 0-3 % (was 32-84 %).  The Alarm clip is unchanged.
DOOR_PRE_S = float(os.environ.get("CLIP_DOOR_PRE_S", "3") or 3)
# 25 s (was 40 at 09:21): the run-on only has to reach the end of a double
# cycle (98-100 % of parts within 25 s); more just repeats a stop that the
# NEXT cycle's clip already shows.
DOOR_MAX_S = float(os.environ.get("CLIP_DOOR_MAX_S", "25") or 25)
# A "next" pulse closer than this is not the next part (none seen: min 5.7 s).
_DOOR_MIN_NEXT_S = 2.0


def door_next_ok(rows, ts):
    """ts of the next OK row (the next part's door close) after `ts`, or None.
    `rows` = dicts with ts / is_ng, any order."""
    if not ts:
        return None
    lo = ts + timedelta(seconds=_DOOR_MIN_NEXT_S)
    return min((x["ts"] for x in rows
                if x.get("ts") and not x.get("is_ng") and x["ts"] > lo),
               default=None)


# 2026-12-07 — PREVIOUS PART STILL INSIDE (operator, YNC-SS Final cycle 146:
# "isme double hai jo ki nahi hona chahiye").  An OK clip starts 7 s after the
# previous door close (ts - ct - 1 + shift), which assumes the previous part's
# inspection took the normal ~5 s.  When it ran long (door shut 8-24 s, a double
# test) that start lands inside it: the clip shows the previous part being
# tested and taken out as well as its own, and the previous clip (whose END runs
# to this door close since 18-Nov) shows the same thing again.  Cycle 146 on
# 07-12 09:15: previous door shut 09:15:31 -> 09:15:43 (12 s), clip from 09:15:39.
# So on a door-close line the start is now ALSO at least DOOR_OPEN_LEAD_S after
# the previous part's door OPENED, read from the camera (brightness of the
# guard-door area: closed = bright, the 13-Nov / 18-Nov method), and never later
# than DOOR_PRE_S before its own L108.  A normal cycle is unchanged (the door
# opens ~5 s after closing, so "close + 7 s" = "open + 2 s").  If the door
# change cannot be read (no footage, too little contrast, no clear close -> open
# step) the old start is kept.
# ROI = guard-door area as fractions of the frame (x, y, w, h), so it survives a
# resolution change (same crop as 200:220:600:380 on the 1280x1048 recording).
# Env CLIP_DOOR_ROI "line:x:y:w:h,..."; an empty value switches it off.
def _parse_door_roi(raw):
    out = {}
    for tok in (raw or "").split(","):
        parts = tok.split(":")
        if len(parts) != 5:
            continue
        try:
            lid = int(parts[0].strip())
            x, y, w, h = (float(v) for v in parts[1:])
        except ValueError:
            continue
        if 0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1:
            out[lid] = (x, y, w, h)
    return out


# 2026-12-21: off with the shift above (was "2:0.46875:0.36260:0.15625:0.20992", line 2's guard door)
DOOR_ROI = _parse_door_roi(os.environ.get("CLIP_DOOR_ROI", ""))
DOOR_OPEN_LEAD_S = float(os.environ.get("CLIP_DOOR_OPEN_LEAD_S", "2") or 2)
# Only a previous door that opened within DOOR_MAX_S of its close moves the
# start: the previous clip already runs DOOR_MAX_S past its L108, so it shows
# that whole test and the opening.  A door shut longer than that is a stop (07-12
# 08:39 cycle 5: operator away ~20 s with the part inside, CT 40 s) — then the
# old start stays, so the clip still shows what made this cycle time long.
_DOOR_SCAN_MAX_S = DOOR_MAX_S + 1.0
_DOOR_MIN_CONTRAST = 6.0     # closed vs open brightness (measured ~12-20)
_DOOR_FPS = 5
_DOOR_CACHE: dict = {}
_DOOR_CACHE_LOCK = threading.Lock()


def door_open_ts(camera_id, prev_ts, ts, roi):
    """Wall time (naive) the guard door last OPENED between the previous L108
    (`prev_ts`, its close) and this one, read from the recording; or None."""
    a = _naive(prev_ts) + timedelta(seconds=0.5)
    b = min(_naive(ts) - timedelta(seconds=1.2),
            a + timedelta(seconds=_DOOR_SCAN_MAX_S))
    if (b - a).total_seconds() < 3.0:
        return None
    key = (str(camera_id), round(a.timestamp(), 1), round(b.timestamp(), 1))
    with _DOOR_CACHE_LOCK:
        if key in _DOOR_CACHE:
            return _DOOR_CACHE[key]
    pick = _pick_ts(camera_id, a, b)
    if not pick:
        return None
    ts_file, content_start, span = pick
    src, cat, cat_lst, out_f = ts_file, [], None, None
    res = None
    try:
        import tempfile
        if span:
            fd, cat_lst = tempfile.mkstemp(prefix="_doorcat_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                for _cs, _ce, _p in span:
                    fh.write("file '%s'\n" % _p.replace("'", "'\\''"))
            src, cat = cat_lst, ["-f", "concat", "-safe", "0"]
            content_start = span[0][0]
        off = (a - content_start).total_seconds()
        dur = (b - a).total_seconds()
        if off < 0:                      # window began before this file did
            dur += off
            off = 0.0
        if dur < 3.0:
            return None
        fd, out_f = tempfile.mkstemp(prefix="_door_", suffix=".txt")
        os.close(fd)
        x, y, w, h = roi
        vf = (f"fps={_DOOR_FPS},crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},signalstats,"
              f"metadata=print:key=lavfi.signalstats.YAVG:file={out_f}")
        subprocess.run(["nice", "-n", "10", FFMPEG_BIN, "-nostdin", "-v", "error",
                        "-threads", "1", *cat, "-ss", f"{off:.3f}", "-i", src,
                        "-t", f"{dur:.3f}", "-an", "-vf", vf, "-f", "null", "-"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=30)
        vals, t = [], None
        with open(out_f, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if "pts_time:" in line:
                    try:
                        t = float(line.rsplit("pts_time:", 1)[1].split()[0])
                    except (ValueError, IndexError):
                        t = None
                elif "YAVG=" in line and t is not None:
                    try:
                        vals.append((t, float(line.rsplit("=", 1)[1])))
                    except ValueError:
                        pass
                    t = None
        res = _door_open_from(vals)
        if res is not None:
            res = content_start + timedelta(seconds=off + res)
    except Exception as exc:
        _stats["last_error"] = f"door: {type(exc).__name__}: {exc}"
        res = None
    finally:
        for f in (cat_lst, out_f):
            if f:
                try:
                    os.remove(f)
                except OSError:
                    pass
    with _DOOR_CACHE_LOCK:
        if len(_DOOR_CACHE) > 2000:
            _DOOR_CACHE.clear()
        _DOOR_CACHE[key] = res
    return res


def _door_open_from(vals):
    """Seconds into `vals` [(t, brightness)] where the door last opened, or None.

    The window starts just after the previous door CLOSE (the glass still
    settling reads near the threshold for ~1 s, so the first samples are not
    required to be closed).  Levels come from the window itself (lighting
    changes over the day); the opening is the last closed -> open step with the
    door closed >= 1.4 s before it and open >= 0.8 s after it."""
    if len(vals) < 15:
        return None
    ys = sorted(v for _, v in vals)
    lo, hi = ys[int(len(ys) * 0.15)], ys[int(len(ys) * 0.85)]
    if hi - lo < _DOOR_MIN_CONTRAST:
        return None
    thr = (hi + lo) / 2.0
    sm = []
    for i in range(len(vals)):                      # 3-point median
        win = sorted(v for _, v in vals[max(0, i - 1):i + 2])
        sm.append(win[len(win) // 2])
    closed = [v >= thr for v in sm]
    before = max(1, int(round(1.4 * _DOOR_FPS)))
    after = max(1, int(round(0.8 * _DOOR_FPS)))
    found = None
    for i in range(before, len(closed) - after + 1):
        if (not closed[i] and all(closed[i - before:i])
                and not any(closed[i:i + after])):
            found = i
    return vals[found][0] if found is not None else None


def door_start(line_id, camera_id, ts, ct_value, start):
    """Clip start for an OK cycle on a door-close line: not before
    DOOR_OPEN_LEAD_S after the previous part's door opened (see DOOR_ROI).
    Returns `start` unchanged when the line has no ROI or the door is unread."""
    try:
        roi = DOOR_ROI.get(int(line_id))
        ct = float(ct_value or 0)
    except (TypeError, ValueError):
        return start
    if not roi or not camera_id or not ts or not start or ct <= 0:
        return start
    tsn = _naive(ts)
    try:
        op = door_open_ts(str(camera_id).strip(), tsn - timedelta(seconds=ct),
                          tsn, roi)
    except Exception:
        op = None
    prev = tsn - timedelta(seconds=ct)
    if op is None or (op - prev).total_seconds() > DOOR_MAX_S:
        return start
    want = min(op + timedelta(seconds=DOOR_OPEN_LEAD_S),
               tsn - timedelta(seconds=DOOR_PRE_S))
    if want <= _naive(start):
        return start
    tz = getattr(start, "tzinfo", None)
    return want.replace(tzinfo=tz) if tz else want


# Footage this close to "now" may still be in the recorder's buffer, not on disk.
_LIVE_EDGE_S = 4.0
# An Alarm clip runs on to the next cycle; while that cycle has not happened yet
# the clip is held back, unless the line has been quiet this long.
_NG_WAIT_NEXT_S = 600.0


def main_clip_shift(line_id) -> float:
    """Seconds to move a main-line clip window later (0 for most lines)."""
    try:
        return MAIN_CLIP_SHIFT.get(int(line_id), 0.0)
    except (TypeError, ValueError):
        return 0.0


def main_clip_window(line_id, ts, ct_value, is_ng, next_ts, next_ok_ts=None):
    """(ts_start, ts_end) of a main-line cycle clip.

    The log keeps only the cycle END (`ts`), so the start comes from ct_value
    (+1 s pre-roll).  An Alarm clip runs on to `next_ts`, the NEXT row's time,
    so the alarm and its recovery are one video.  On a door-close line
    (MAIN_CLIP_SHIFT) an OK clip is [ts - DOOR_PRE_S, next_ok_ts] instead (see
    DOOR_PRE_S); with no next OK row yet it ends DOOR_MAX_S after ts.  Same
    arithmetic as the /cycle-video route in routers/lines.py.
    """
    sh = main_clip_shift(line_id)
    end = ts
    dur = max(3.0, (float(ct_value or 0) or 10.0) + 1.0)
    if is_ng:
        if next_ts and next_ts > end:
            dur += (next_ts - end).total_seconds() + sh
            end = next_ts + timedelta(seconds=sh)
    elif sh:
        # 18-Nov 10:50 (operator: "62.81 sec cycle time ... video 13 sec") —
        # the clip covers the CYCLE TIME again: it starts where the 13-Nov
        # window started (ts - ct - 1 + shift, i.e. 7 s after the previous
        # door close) and never later than DOOR_PRE_S before this L108; it ends
        # at the next door close, so a double cycle still is not cut off.
        lead = max(dur - sh, DOOR_PRE_S)
        end = ts + timedelta(seconds=DOOR_MAX_S)
        if next_ok_ts and next_ok_ts > ts:
            end = min(end, next_ok_ts - timedelta(seconds=0.3))
        dur = (end - ts).total_seconds() + lead
    if _CLIP_MAX_SECONDS > 0 and dur > _CLIP_MAX_SECONDS:
        # 2026-12-10 (operator: "sirf 30 min", CLIP_MAX_SECONDS=1800) — an Alarm clip that ran on to a next
        # row long after (the line stopped after the alarm) keeps its START: the alarm and what followed.
        # Any other long clip keeps its end (the cycle's own work is just before its pulse).
        if is_ng and next_ts and next_ts > ts:
            st = end - timedelta(seconds=dur)
            return st, st + timedelta(seconds=_CLIP_MAX_SECONDS)
        dur = _CLIP_MAX_SECONDS
    return end - timedelta(seconds=dur), end


# 2026-12-23 (P3) — ALARM RUN-ON RE-CUT.  An Alarm clip runs on to the NEXT row; with no next row after
# _NG_WAIT_NEXT_S (the line stopped after the alarm) it is cut with the cycle only, and was never revisited
# (YCA-L5 B #1 23-12: 112 s instead of 904 s; 2UA A #271: 7 s instead of 1,722 s).  Now, when the next row
# arrives within NG_RECUT_MAX_S of the alarm, that clip is cut again with its run-on and REPLACES the short
# one atomically (written aside, then os.replace: a player holds the old file to its end).  A clip is
# "short" exactly when it was written before the next part ended (a full one needs that footage), so no
# state is kept and a restart loses nothing.  At most NG_RECUT_TRIES tries a clip, NG_RECUT_RETRY_S apart.
_T_TOK_RE = re.compile(r"_t\d{6}(?:_ng)?\.mp4$")
NG_RECUT_MAX_S = 1800.0
NG_RECUT_TRIES = 3
NG_RECUT_RETRY_S = 300.0
_RECUT_FAIL: dict = {}          # path -> (tries, last try)


def _ng_recut_path(r, path, rows) -> Optional[str]:
    """The Alarm row r has a clip at `path`: return it when it lacks the run-on and the next row is now
    known (within NG_RECUT_MAX_S), else None."""
    try:
        if not (r.get("is_ng") and path and r.get("ts")):
            return None
        nx = min((x["ts"] for x in rows if x.get("ts") and x["ts"] > r["ts"]), default=None)
        if nx is None or (_naive(nx) - _naive(r["ts"])).total_seconds() > NG_RECUT_MAX_S:
            return None
        if os.path.getmtime(path) >= _epoch(nx):
            return None                      # written after the next part ended: has its run-on
        f = _RECUT_FAIL.get(path)
        if f and (f[0] >= NG_RECUT_TRIES or time.time() - f[1] < NG_RECUT_RETRY_S):
            return None
        return path
    except (OSError, TypeError, ValueError):
        return None


def _main_row_ready(line_id, r, next_ts, end) -> bool:
    """False while a main-line clip cannot be cut complete yet."""
    now = datetime.now()
    try:
        if _naive(end) > now - timedelta(seconds=_LIVE_EDGE_S):
            return False                 # (shifted) window still being recorded
        if r["is_ng"] and not next_ts:
            # The run-on needs the next cycle.  2026-11-13: these used to be
            # archived without it, and the archive never revisits a clip.
            return _naive(r["ts"]) < now - timedelta(seconds=_NG_WAIT_NEXT_S)
    except Exception:
        return True
    return True
# Main-line clips still go through the app/CMS (their window is derived there),
# so they keep a SMALL allowance — enough to make progress, never enough to
# refill the queue that operators are waiting in.
HTTP_PARALLEL = _int_env("CLIP_ARCHIVE_HTTP_PARALLEL", 3, low=1)
_HTTP_SEM = threading.Semaphore(HTTP_PARALLEL)
# NVENC slots.  4 was sized for CLIP LATENCY: the A2000 has ONE encode engine
# and saturates almost at once (measured: 4 streams 36x realtime, 16 streams
# 41x), so extra lanes only make each individual clip slower.
# 2026-08-14 — raised to 12, sized for CPU COST instead, because that is the
# constraint that actually bites here.  Measured on live footage with 77
# recorders up: one libx264 clip costs 5.3 cores (peak 7), the SAME clip on
# NVENC costs 0.7 — ~7.5x.  At 4 slots the lane sat permanently pegged (4 on
# the GPU, every other render spilling to libx264 at ~5 cores each) while the
# encode engine still had headroom.  12 trades a slower individual clip for
# cores the 77 camera recorders need more.  Set to 0 to disable the lane.
# 2026-09-16 — 12 → 20.  With the fast lane widened to 20 there must be enough
# GPU slots for those renders to actually land on NVENC; otherwise they wait
# GPU_WAIT_S and then spill to the 5-core CPU lane, which is what used to peg
# the box.  The A2000 sat ~20% busy with 17 encoder sessions during the test,
# so it has room for these.
GPU_PARALLEL = _int_env("CLIP_ARCHIVE_GPU_PARALLEL", 20, low=0)
_GPU_SEM = threading.Semaphore(GPU_PARALLEL) if GPU_PARALLEL > 0 else None
# How long a render waits for a GPU slot before giving up and burning cores.
# This is what produced "CPU pegged while the GPU sits idle": the acquire below
# used to be non-blocking, so a job that arrived a moment before a slot freed
# went straight to a 5-core libx264 encode and held those cores for seconds,
# while the 0.7-core NVENC slot it just missed went unused.  A short wait costs
# at most this many seconds, and only when every slot is genuinely busy.
# 0 restores the old instant-fallback behaviour.  MIN_IDLE_CORES stays the hard
# backstop — this only decides WHICH lane a render uses, never whether it runs.
# 2026-09-16 — default 2.0 → 5.0.  Post-wedge/backlog bursts briefly queue more
# than GPU_PARALLEL renders at once; at 2 s a queued render gave up and spilled to
# the 5-core libx264 lane (measured libx264 up to ~11 → load ~48) even though the
# A2000 sat ~20 % idle.  5 s lets a render wait out the burst for the cheap GPU
# lane instead of pegging the CPU; archive renders are background (not the
# latency-critical click), so the extra wait is free.  Raised in code (not just
# env) so it PERSISTS across restarts — the env resets to the default every boot.
GPU_WAIT_S = float(os.environ.get("CLIP_ARCHIVE_GPU_WAIT_S", "5.0") or 5.0)

# 2026-09-22 — CONTROLLED CPU LANE (operator-approved).  Measured: the A2000's
# single encode engine is 99-100 % busy, mostly with CMS work (15 live
# transcodes + per-cycle Final Inspection extracts), so an archive clip on NVENC
# took 6.6 s against 1.0 s on libx264 while ~47 cores sat idle.  The CPU lane is
# now used FIRST while at least CPU_MIN_IDLE cores are idle (averaged), with a
# hard cap of CPU_PARALLEL concurrent libx264 renders of CPU_THREADS encoder
# threads each; otherwise the GPU lane as before.  A render that finds neither
# lane free waits for a CPU slot — it no longer spills to an unlimited number of
# libx264 processes, which is what pegged the box in August/September.
CPU_PARALLEL = _int_env("CLIP_ARCHIVE_CPU_PARALLEL", 6, low=0)
CPU_THREADS  = _int_env("CLIP_ARCHIVE_CPU_THREADS", 4, low=1)
CPU_MIN_IDLE = float(os.environ.get("CLIP_ARCHIVE_CPU_MIN_IDLE", "16") or 16)
_CPU_SEM = threading.Semaphore(CPU_PARALLEL) if CPU_PARALLEL > 0 else None

_TS_META: dict = {}                 # path -> (size, mtime, duration, probed_at)
_TS_META_LOCK = threading.Lock()
_TS_META_TTL = 20.0                 # a growing file is re-probed at most this often


def _ts_window(path: str):
    """(content_start, content_end, duration) for a .ts, or None.

    Cached: a rotated file never changes (size+mtime match => reuse forever);
    a growing one is re-probed at most every _TS_META_TTL seconds.
    """
    try:
        st = os.stat(path)
    except Exception:
        return None
    now = time.time()
    with _TS_META_LOCK:
        c = _TS_META.get(path)
    if c:
        c_size, c_mtime, c_dur, c_at = c
        settled = (c_size == st.st_size and abs(c_mtime - st.st_mtime) < 0.001)
        if settled or (now - c_at) < _TS_META_TTL:
            return (datetime.fromtimestamp(c_mtime - c_dur),
                    datetime.fromtimestamp(st.st_mtime), c_dur)
    try:
        r = subprocess.run(
            [FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
        dur = float((r.stdout or b"").decode("utf-8", "ignore").strip() or 0)
    except Exception:
        return None
    if dur <= 0:
        return None
    with _TS_META_LOCK:
        _TS_META[path] = (st.st_size, st.st_mtime, dur, now)
        if len(_TS_META) > 4096:
            _TS_META.clear()
    return (datetime.fromtimestamp(st.st_mtime - dur),
            datetime.fromtimestamp(st.st_mtime), dur)


def _naive(dt):
    """Drop the tz, keeping the wall-clock reading.

    The cycle log hands back aware timestamps while file mtimes are naive local
    time.  The CMS does exactly this (`ts_start.replace(tzinfo=None)`) on the
    same values, so matching it keeps both paths on one clock — mixing them
    would offset every clip by the UTC difference.
    """
    return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) else dt


# 2026-12-08 — ONE folder listing shared by every clip.  _pick_ts used to os.listdir the ~20,000-file
# recordings folder for EVERY clip: ~25 ms alone, ~190 ms with 12 copies at once (measured), most of it
# under the GIL — a serial cap on the copy loop.  The listing is now grouped per camera and re-read at most
# every _TS_LIST_TTL s (rows are >= 5 s old, so a listing <= 3 s old already holds every file a cycle can
# be in); a pick whose files do not reach the cycle end re-reads the folder once anyway.
_TS_LIST_TTL = 3.0
_TS_LIST = {"at": 0.0, "by_cam": {}}
_TS_LIST_LOCK = threading.Lock()


def _ts_names(camera_id: str, fresh: bool = False):
    """This camera's .ts file names (unsorted) from the shared listing; raises OSError if unreadable."""
    with _TS_LIST_LOCK:
        if fresh or time.time() - _TS_LIST["at"] > _TS_LIST_TTL:
            by = {}
            for n in os.listdir(VIDEO_ROOT):
                if n.endswith(".ts"):
                    m = _TS_NAME_RE.match(n)
                    if m:
                        by.setdefault(m.group(1), []).append(n)
            _TS_LIST["by_cam"] = by
            _TS_LIST["at"] = time.time()
        return list(_TS_LIST["by_cam"].get(str(camera_id), ()))


def _pick_ts(camera_id: str, ts_start: datetime, ts_end: datetime, _fresh: bool = False):
    """The rotated .ts that overlaps this cycle most, and its content start.

    Overlap-scored rather than "the newest file": a cycle from earlier in the
    shift lives in a file the recorder has since rotated away from.
    """
    best, best_overlap = None, 0.0
    try:
        names = _ts_names(camera_id, fresh=_fresh)
    except Exception:
        return None
    list_at = _TS_LIST["at"]
    a, b = ts_start.timestamp(), ts_end.timestamp()
    hits = []
    for name in names:
        p = os.path.join(VIDEO_ROOT, name)
        # 2026-10-07 — cheap bounds before the ffprobe.  With 30-min segments a
        # camera has ~100 files in the 48 h hold; the name is never after the
        # first frame and the mtime is the last write, so a file outside them
        # cannot overlap this cycle and is not worth a probe.
        m = _TS_NAME_RE.match(name)
        if m:
            try:
                if int(m.group(2)) / 1000.0 > b + 60 or os.path.getmtime(p) < a - 60:
                    continue
            except OSError:
                continue
        w = _ts_window(p)
        if not w:
            continue
        cs, ce, _dur = w
        overlap = (min(ts_end, ce) - max(ts_start, cs)).total_seconds()
        if overlap > 0:
            hits.append((cs, ce, p))
        if overlap > best_overlap:
            best_overlap, best = overlap, (p, cs)
    # 2026-12-08 — listing older than the cycle end and no file reaching it: a segment may have started
    # after the listing was taken; read the folder once more (never loops: _fresh=True the second time).
    if not _fresh and time.time() - list_at > 1.0 and (not hits or max(h[1] for h in hits) < ts_end):
        return _pick_ts(camera_id, ts_start, ts_end, _fresh=True)
    if not best:
        return None
    return best + (_contiguous_span(hits, ts_start, ts_end),)


_SPAN_GAP_S = 3.0   # files of one recorder session follow on within this


def _contiguous_span(hits, ts_start, ts_end):
    """Files to stitch when a cycle runs across a segment roll, else None.

    Only files that follow on without a gap (one recorder session, segment
    mode): their concat timeline is wall-clock from the first file's start.
    Rotated files from different sessions always have a gap (respawn hold), so
    for them this returns None and the single best file is used as before."""
    if len(hits) < 2:
        return None
    hits = sorted(hits)
    first = max((i for i, h in enumerate(hits) if h[0] <= ts_start), default=0)
    span = [hits[first]]
    for cs, ce, p in hits[first + 1:]:
        if span[-1][1] >= ts_end:
            break
        if (cs - span[-1][1]).total_seconds() > _SPAN_GAP_S:
            break
        span.append((cs, ce, p))
    return span if len(span) > 1 else None


def _copy_span(camera_id: str, span, w_start: datetime, want: float, dest: str) -> bool:
    """2026-12-08 — copy-mode clip whose window runs across a 30-min segment roll: copy each file's part
    (no re-encode), then join the parts (concat of the MP4 parts, -c copy).  The re-encode these used to get
    ran on the GPU the CMS keeps ~99 % busy and timed out (90 s, measured) — such cycles got no clip.  The
    one-step concat copy of the .ts files ignored -t (679 MB, 7-Dec), so each part is cut on its own.
    True only when dest is written and its length is within 1.5 s of `want`."""
    pid_tid = f"{os.getpid()}_{threading.get_ident()}"
    in_ram = False
    try:
        in_ram = bool(COPY_TMP_DIR) and want <= COPY_TMP_MAX_S and \
            shutil.disk_usage(COPY_TMP_DIR).free >= COPY_TMP_MIN_FREE_GB * 1024 ** 3
    except OSError:
        in_ram = False
    base = os.path.join(COPY_TMP_DIR, f"s{pid_tid}") if in_ram else f"{dest}.s{pid_tid}"
    made, parts = [], []
    avail = 0.0                  # seconds of footage the window really has (segment rolls can lose ~2 s)
    w_end = w_start + timedelta(seconds=want)
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tag = ["-tag:v", "hvc1"] if _cam_codec(camera_id, span[0][2]) == "hevc" else []
        t = w_start
        for cs, ce, p in span:
            if ce <= t:
                continue
            if cs >= w_end:
                break
            a = max(t, cs)
            seg = (min(w_end, ce) - a).total_seconds()
            t = ce
            if seg <= 0.05:
                continue
            avail += seg
            off = (a - cs).total_seconds()
            try:
                _w = _ts_window(p)
                bps = os.path.getsize(p) / max(1.0, _w[2]) if _w else 1_000_000
            except OSError:
                bps = 1_000_000
            part = f"{base}_p{len(parts)}.mp4"
            made.append(part)
            # -use_editlist 0: the part keeps its lead-in from the keyframe before `off` as real frames, so
            # the join adds up (with an edit list the concat lost ~1.5 s in test)
            subprocess.run(["nice", "-n", "5", FFMPEG_BIN, "-y", "-fflags", "+genpts+discardcorrupt",
                            "-ss", f"{off:.3f}", "-t", f"{seg:.3f}", "-i", p,
                            "-map", "0:v:0", "-c", "copy", *tag, "-avoid_negative_ts", "make_zero",
                            "-fs", str(int(max(8_000_000, bps * (seg + 2.0) * 1.5))),
                            "-use_editlist", "0", "-movflags", "+faststart", "-f", "mp4", part],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            if not os.path.exists(part) or os.path.getsize(part) < 1024:
                if seg < 1.5:            # a sliver at the very end / start of a file: nothing to cut there
                    avail -= seg
                    continue
                return False
            parts.append(part)
        if not parts:
            return False
        if len(parts) == 1:
            out = parts[0]
        else:
            lst = f"{base}.txt"
            made.append(lst)
            with open(lst, "w", encoding="utf-8") as fh:
                for q in parts:
                    fh.write("file '%s'\n" % q.replace("'", "'\\''"))
            out = f"{base}.mp4"
            made.append(out)
            subprocess.run(["nice", "-n", "5", FFMPEG_BIN, "-y", "-f", "concat", "-safe", "0", "-i", lst,
                            "-map", "0:v:0", "-c", "copy", *tag, "-movflags", "+faststart", "-f", "mp4", out],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if not os.path.exists(out) or os.path.getsize(out) < _MIN_BYTES:
            return False
        pr = subprocess.run([FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        got = float((pr.stdout or b"").decode("utf-8", "ignore").strip() or 0)
        # judged against the footage that exists (a roll can drop ~2 s; _contiguous_span allows <= 3 s)
        need = min(want, avail)
        _stats["copy_span_last"] = f"want {want:.1f} avail {avail:.1f} got {got:.1f}"
        if not ((need - 1.5 if need > 3 else 0.5) <= got <= want + 1.5):
            return False
        wtmp = f"{dest}.w{pid_tid}"
        made.append(wtmp)
        if in_ram:
            shutil.copyfile(out, wtmp)
            os.replace(wtmp, dest)
        else:
            os.replace(out, dest)
        return True
    except Exception as exc:
        _stats["last_error"] = f"copy span: {type(exc).__name__}: {exc}"
        return False
    finally:
        for x in made:
            try:
                os.remove(x)
            except OSError:
                pass


class _NeedsReencode(Exception):
    """2026-12-08 — raised by _render_direct(copy_only=True) when a copy-mode clip cannot be copied (window
    across a segment roll, keyframes too far apart, copy failed its length check): the copy loop hands the
    row to its slow lane (_copy_slow_submit) instead of re-encoding on a copy worker."""


# 2026-12-24 (P5) — LENGTH CHECK.  The re-encode kept any file of 40 KB or more; a clip cut short was never
# retried (audit 23-12: 15 short clips — 12 real recording holes, 3 cut while the recording had not
# reached the window yet: re-cut later = full).  Now every cut is measured (ffprobe) against the window:
#   full                       -> kept;
#   short, but it holds all the recording has for the window -> kept, marked "footage gap" in the clip
#                                index (table short) — Video Coverage lists it;
#   short of its own recording -> not kept, retried (SHORT_TRIES), then kept as "short cut".
SHORT_TOL_S = 1.5
SHORT_TRIES = 2
_SHORT_TRY: dict = {}          # dest -> tries
_SHORT_PATHS: set = set()      # dests with a short record (cleared when a full clip replaces one)


_RENDER_NOTE = threading.local()      # why the last _render_direct of this thread returned False


class _ShortRetry(Exception):
    """The cut came out shorter than its own recording: not kept, try again later."""


def _overlap_s(a0, a1, b0, b1) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def _content_covered(camera_id, ts_start, ts_end) -> float:
    """Seconds of the window inside this camera's recordings (content windows, all files)."""
    tot, iv = 0.0, []
    a, b = ts_start.timestamp(), ts_end.timestamp()
    try:
        names = _ts_names(camera_id)
    except Exception:
        return 0.0
    for n in names:
        m = _TS_NAME_RE.match(n)
        p = os.path.join(VIDEO_ROOT, n)
        try:
            if m and (int(m.group(2)) / 1000.0 > b + 60 or os.path.getmtime(p) < a - 60):
                continue
        except OSError:
            continue
        w = _ts_window(p)
        if w and w[0] < ts_end and w[1] > ts_start:
            iv.append((max(w[0], ts_start), min(w[1], ts_end)))
    end = ts_start
    for x0, x1 in sorted(iv):
        x0 = max(x0, end)
        if x1 > x0:
            tot += (x1 - x0).total_seconds()
            end = x1
    return tot


def _probe_len(path) -> Optional[float]:
    try:
        pr = subprocess.run([FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration",
                             "-of", "csv=p=0", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        return float((pr.stdout or b"").decode("utf-8", "ignore").strip() or 0)
    except Exception:
        return None


def _short_db():
    c = _copy_db()
    c.execute("CREATE TABLE IF NOT EXISTS short (path TEXT PRIMARY KEY, want REAL, got REAL, have REAL, "
              "reason TEXT, at REAL)")
    return c


def _short_record(path, want, got, have, reason) -> None:
    """Remember a kept short clip (clip index, table short).  Rare: real holes only."""
    if not COPY_ROOT or not os.path.isdir(COPY_ROOT):
        return
    try:
        with _COPY_DB_LOCK:
            c = _short_db()
            try:
                c.execute("INSERT OR REPLACE INTO short VALUES (?,?,?,?,?,?)",
                          (path, round(want, 2), round(got, 2), round(have, 2), reason, time.time()))
                c.commit()
            finally:
                c.close()
        _SHORT_PATHS.add(path)
        _stats["short_" + reason] = _stats.get("short_" + reason, 0) + 1
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] short record skipped: {exc}", flush=True)


_SHORT_LOADED = [False]


def _short_clear(path) -> None:
    if not _SHORT_LOADED[0]:
        _SHORT_LOADED[0] = True
        short_index()                    # once per process: the marks kept before a restart
    if path not in _SHORT_PATHS:
        return
    _SHORT_PATHS.discard(path)
    try:
        with _COPY_DB_LOCK:
            c = _short_db()
            try:
                c.execute("DELETE FROM short WHERE path = ?", (path,))
                c.commit()
            finally:
                c.close()
    except Exception:
        pass


def short_index(days: float = 8.0) -> dict:
    """path -> (want, got, have, reason) of kept short clips (for Video Coverage).  One query."""
    if not COPY_ROOT or not os.path.isdir(COPY_ROOT):
        return {}
    try:
        with _COPY_DB_LOCK:
            c = _short_db()
            try:
                rows = c.execute("SELECT path, want, got, have, reason FROM short WHERE at > ?",
                                 (time.time() - days * 86400,)).fetchall()
            finally:
                c.close()
        _SHORT_PATHS.update(r[0] for r in rows)
        return {r[0]: (r[1], r[2], r[3], r[4]) for r in rows}
    except Exception:
        return {}


def _length_verdict(got, full, src_have) -> str:
    """'ok' | 'gap' (holds all its recording has) | 'short' (shorter than its own recording) |
    'unknown' (length not readable: kept as before, not marked)."""
    if got is None:
        return "unknown"
    if got >= full - SHORT_TOL_S:
        return "ok"
    if got >= src_have - SHORT_TOL_S:
        return "gap"
    return "short"


def _render_direct(camera_id: str, ts_start: datetime, ts_end: datetime,
                   dest: str, copy_only: bool = False) -> bool:
    """Cut one clip straight out of the .ts.  True only on a real, sized file."""
    if not (camera_id and ts_start and ts_end):
        return False
    ts_start, ts_end = _naive(ts_start), _naive(ts_end)
    pick = _pick_ts(camera_id, ts_start, ts_end)
    if not pick:
        _RENDER_NOTE.v = "nopick"         # no recording content under the window at all
        return False
    ts_file, content_start, span = pick
    # 2026-10-07 — a cycle across a segment roll: cut from the joined files,
    # positioned from the first file's start (see _contiguous_span).
    src, cat, cat_lst = ts_file, [], None
    if span:
        try:
            import tempfile
            fd, cat_lst = tempfile.mkstemp(prefix="_arccat_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                for _cs, _ce, _p in span:
                    fh.write("file '%s'\n" % _p.replace("'", "'\\''"))
            src, cat = cat_lst, ["-f", "concat", "-safe", "0"]
            content_start = span[0][0]
        except OSError:
            src, cat, cat_lst = ts_file, [], None

    off = (ts_start - content_start).total_seconds()
    dur = (ts_end - ts_start).total_seconds()
    # P5: the length the clip should have, and how much of it the source we cut from holds
    full = min(dur, float(_CLIP_MAX_SECONDS)) if _CLIP_MAX_SECONDS > 0 else dur
    try:
        if span:
            src_have = sum(_overlap_s(_cs, _ce, ts_start, ts_end) for _cs, _ce, _p in span)
        else:
            _w0 = _ts_window(ts_file)
            src_have = _overlap_s(_w0[0], _w0[1], ts_start, ts_end) if _w0 else full
    except Exception:
        src_have = full
    src_have = min(src_have, full)
    if off < 0:                       # cycle began before this file did
        dur += off
        off = 0.0
    if dur <= 0:
        if cat_lst:
            try:
                os.remove(cat_lst)
            except OSError:
                pass
        return False
    if _CLIP_MAX_SECONDS > 0 and dur > _CLIP_MAX_SECONDS:
        off += dur - _CLIP_MAX_SECONDS      # keep the END of a long cycle
        dur = float(_CLIP_MAX_SECONDS)
    # 2026-12-07 — copy mode (see COPY_ROOT): no decode, no encode, no CPU/GPU slot.
    # 12:00 fix: a copy across a segment roll (concat input) ignored the length and wrote the whole 30-min
    # file (679 MB), and one single-file copy ran to 681 s — so a window across a roll is re-encoded as
    # before, every copy is capped in bytes (1.5 x the camera's bitrate x the window) and its length is
    # checked: off by more than 3 s -> thrown away and re-encoded.
    if _is_copy_dest(dest) and not cat and copy_cam_ok(camera_id):
        ctmp = f"{dest}.c{os.getpid()}_{threading.get_ident()}"
        # 2026-12-08 — built in RAM (/dev/shm): ffmpeg's +faststart rewrites the whole file and the length
        # check reads it again; on the busy sdd that was 2-3 passes of small writes per clip.  Now sdd gets
        # one sequential write.  Long windows (> COPY_TMP_MAX_S) and a short /dev/shm keep the old place.
        _in_ram = False
        try:
            if (COPY_TMP_DIR and dur + COPY_TAIL_S <= COPY_TMP_MAX_S
                    and shutil.disk_usage(COPY_TMP_DIR).free >= COPY_TMP_MIN_FREE_GB * 1024 ** 3):
                ctmp = os.path.join(COPY_TMP_DIR, f"c{os.getpid()}_{threading.get_ident()}.mp4")
                _in_ram = True
        except OSError:
            _in_ram = False
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            want = dur + COPY_TAIL_S
            try:
                _w = _ts_window(ts_file)
                bps = os.path.getsize(ts_file) / max(1.0, _w[2]) if _w else 1_000_000
            except OSError:
                bps = 1_000_000
            cap = int(max(8_000_000, bps * (want + 2.0) * 1.5))
            # 18:xx — an H.265 copy is tagged hvc1 (ffmpeg's default hev1 is refused by more players)
            _tag = ["-tag:v", "hvc1"] if _cam_codec(camera_id, src) == "hevc" else []
            subprocess.run(["nice", "-n", "5", FFMPEG_BIN, "-y", "-fflags", "+genpts+discardcorrupt",
                            "-ss", f"{off:.3f}", "-t", f"{want:.3f}", "-i", src, "-t", f"{want:.3f}",
                            "-map", "0:v:0", "-c", "copy", *_tag, "-avoid_negative_ts", "make_zero",
                            "-fs", str(cap), "-movflags", "+faststart", "-f", "mp4", ctmp],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            got = None
            if os.path.getsize(ctmp) >= _MIN_BYTES:
                try:
                    pr = subprocess.run([FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration",
                                         "-of", "csv=p=0", ctmp], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, timeout=15)
                    got = float((pr.stdout or b"").decode("utf-8", "ignore").strip() or 0)
                except Exception:
                    got = None
            # 13:15 — with keyframes <= 1.5 s apart a good copy is within ~1.5 s (was 3 s)
            _ok_len = got is not None and (want - 1.5 if want > 3 else 0.5) <= got <= want + 1.5
            # P5: shorter, but holding all its recording has (a hole): keep the copy, mark it — the re-encode
            # this used to fall back to cut the same hole again at ~5 cores
            _gap = (not _ok_len and got is not None and 0.5 <= got <= want + 1.5
                    and _length_verdict(got, full, src_have) == "gap")
            if _ok_len or _gap:
                if _in_ram:
                    _wtmp = f"{dest}.w{os.getpid()}_{threading.get_ident()}"
                    try:
                        shutil.copyfile(ctmp, _wtmp)
                        os.replace(_wtmp, dest)      # atomic: a reader never sees a half file
                    finally:
                        for _x in (_wtmp, ctmp):
                            try:
                                os.remove(_x)
                            except OSError:
                                pass
                else:
                    os.replace(ctmp, dest)
                _stats["copy"] = _stats.get("copy", 0) + 1
                if got is not None and got < full - SHORT_TOL_S:
                    _have = _content_covered(camera_id, ts_start, ts_end)
                    _short_record(dest, full, got, _have,
                                  "footage_gap" if _have <= got + SHORT_TOL_S else "split")
                else:
                    _short_clear(dest)
                if cat_lst:
                    try:
                        os.remove(cat_lst)
                    except OSError:
                        pass
                return True
        except Exception as exc:
            _stats["last_error"] = f"copy: {type(exc).__name__}: {exc}"
        try:
            if os.path.exists(ctmp):
                os.remove(ctmp)
        except OSError:
            pass
        _stats["copy_fallback"] = _stats.get("copy_fallback", 0) + 1   # re-encode below, same place
    elif _is_copy_dest(dest) and cat and span and copy_cam_ok(camera_id) and \
            _copy_span(camera_id, span, content_start + timedelta(seconds=off), dur + COPY_TAIL_S, dest):
        _stats["copy_span"] = _stats.get("copy_span", 0) + 1           # 2026-12-08 — across a roll, copied
        if cat_lst:
            try:
                os.remove(cat_lst)
            except OSError:
                pass
        return True
    elif _is_copy_dest(dest) and cat:
        _stats["copy_roll"] = _stats.get("copy_roll", 0) + 1           # across a roll: re-encode
    elif _is_copy_dest(dest):
        _stats["copy_gop"] = _stats.get("copy_gop", 0) + 1             # keyframes too far apart: re-encode
    if copy_only and _is_copy_dest(dest):
        # 2026-12-08 — the copy loop does not re-encode (one roll re-encode held a copy worker 80 s in test)
        if cat_lst:
            try:
                os.remove(cat_lst)
            except OSError:
                pass
        raise _NeedsReencode()
    trim = max(1.0, float(math.ceil(dur)))
    # Input seek lands on a keyframe BEFORE the cycle; the output seek trims
    # back to the exact start.  1.5 s of slack is the CMS's value.
    in_ss  = max(0.0, off - 1.5)
    out_ss = max(0.0, off - in_ss)

    tmp = f"{dest}.d{os.getpid()}_{threading.get_ident()}"

    # The GPU is a SECOND lane, not a replacement.  Measured on this box: at
    # 8-way concurrency the CPU does 0.19 s/clip against NVENC's 0.63 s, because
    # 64 cores beat one encode engine — so swapping CPU for GPU made clips
    # slower and was reverted.  But the two run on different silicon, and NVENC
    # sustains ~41x realtime that the cores are not using.  A few slots here add
    # that capacity on top of the CPU lane instead of competing with it.
    #
    # 2026-08-14 — PREFER the GPU lane rather than merely trying it.  This used
    # to be acquire(blocking=False), which is why the box could sit with libx264
    # eating 5 cores a clip while NVENC idled: slots free constantly, and a
    # non-blocking miss threw the job onto the expensive lane for the next
    # several seconds regardless.  Waiting GPU_WAIT_S first costs at most that
    # long and only when all GPU_PARALLEL slots are truly busy; the CPU lane is
    # still there as the fallback, so nothing stalls, it just stops paying 7.5x
    # for a clip when the cheap lane was about to open.
    cpu_slot = bool(_CPU_SEM and _idle_avg() >= CPU_MIN_IDLE
                    and _CPU_SEM.acquire(blocking=False))
    on_gpu = (not cpu_slot) and GPU_PARALLEL > 0 and (
        _GPU_SEM.acquire(timeout=GPU_WAIT_S) if GPU_WAIT_S > 0
        else _GPU_SEM.acquire(blocking=False))
    if not on_gpu and not cpu_slot and _CPU_SEM:
        _CPU_SEM.acquire()             # wait for a capped CPU slot, never spill
        cpu_slot = True
    if on_gpu:
        cmd = [
            FFMPEG_BIN, "-y",
            "-fflags", "+genpts+discardcorrupt", "-err_detect", "ignore_err",
            "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
            *cat, "-ss", f"{in_ss:.3f}", "-i", src,
            "-ss", f"{out_ss:.3f}", "-t", f"{trim:.3f}",
            "-vf", "scale_cuda=w='min(iw,854)':h=-2",
            "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "26",
            "-maxrate", "900k", "-bufsize", "1800k", "-an",
            "-vsync", "cfr", "-r", "25",
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart", "-f", "mp4", tmp,
        ]
    else:
        # nice 10: a background archive clip always yields the CPU to the camera
        # recorders, the collectors and the API.
        cmd = [
            "nice", "-n", "10", FFMPEG_BIN, "-y",
            "-fflags", "+genpts+discardcorrupt", "-err_detect", "ignore_err",
            "-ec", "favor_inter",
            "-threads", "2",
            *cat, "-ss", f"{in_ss:.3f}", "-i", src,
            "-ss", f"{out_ss:.3f}", "-t", f"{trim:.3f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27",
            "-threads", str(CPU_THREADS),
            "-vf", "scale='min(iw,854)':'-2':flags=bicubic,format=yuv420p",
            "-color_range", "tv", "-level", "4.0",
            "-maxrate", "900k", "-bufsize", "1800k", "-an",
            "-vsync", "cfr", "-r", "25",
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart", "-f", "mp4", tmp,
        ]
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=TIMEOUT)
        if os.path.getsize(tmp) < _MIN_BYTES:
            os.remove(tmp)
            # A GPU miss is not a verdict on the footage — the CPU lane may well
            # manage it — so say nothing here and let the next round retry.
            return False
        got = _probe_len(tmp)
        verdict = _length_verdict(got, full, src_have)
        if verdict == "short" and _SHORT_TRY.get(dest, 0) < SHORT_TRIES:
            _SHORT_TRY[dest] = _SHORT_TRY.get(dest, 0) + 1
            if len(_SHORT_TRY) > 20000:
                _SHORT_TRY.clear()
            os.remove(tmp)
            _stats["short_retry"] = _stats.get("short_retry", 0) + 1
            raise _ShortRetry()
        os.replace(tmp, dest)         # atomic: a reader never sees a half file
        _SHORT_TRY.pop(dest, None)
        _stats["gpu" if on_gpu else "cpu"] = _stats.get("gpu" if on_gpu else "cpu", 0) + 1
        if verdict == "ok":
            _short_clear(dest)
        elif verdict != "unknown":
            _have = _content_covered(camera_id, ts_start, ts_end)
            _short_record(dest, full, got or 0.0, _have,
                          "short_cut" if verdict == "short" else
                          ("footage_gap" if _have <= (got or 0.0) + SHORT_TOL_S else "split"))
        return True
    except _ShortRetry:
        raise
    except Exception as exc:
        _stats["last_error"] = f"direct: {type(exc).__name__}: {exc}"
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False
    finally:
        if on_gpu:
            _GPU_SEM.release()
        if cpu_slot:
            _CPU_SEM.release()
        if cat_lst:
            try:
                os.remove(cat_lst)
            except OSError:
                pass
_started   = False
_start_lock = threading.Lock()
_stats = {"archived": 0, "failed": 0, "skipped": 0, "last_run": None, "last_error": ""}


# ── paths ────────────────────────────────────────────────────────────────
def _safe(part) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part))


def _shift_tok(shift) -> str:
    """Filename-safe shift token.  None/'' -> 'NA' so a row that carries no
    shift still gets a stable, collision-free name."""
    s = ("" if shift is None else str(shift)).strip()
    return _safe(s) if s else "NA"


_COPY_LOCK = threading.Lock()
_COPY_STATE = {"zones": frozenset(), "zones_mtime": None, "zones_t": 0.0,
               "lines": {}, "lines_t": 0.0, "ok": False, "ok_t": 0.0, "why": "", "free_gb": None}


def _copy_zones() -> frozenset:
    """Zones in copy mode, from COPY_ZONES_FILE ({"zones": ["YWD", ...]}); re-read when it changes."""
    now = time.time()
    with _COPY_LOCK:
        if now - _COPY_STATE["zones_t"] < 60:
            return _COPY_STATE["zones"]
        _COPY_STATE["zones_t"] = now
    try:
        mt = os.path.getmtime(COPY_ZONES_FILE)
    except OSError:
        with _COPY_LOCK:
            _COPY_STATE.update(zones=frozenset(), zones_mtime=None)
        return frozenset()
    if mt != _COPY_STATE["zones_mtime"]:
        try:
            import json as _json
            with open(COPY_ZONES_FILE, encoding="utf-8") as fh:
                z = _json.load(fh).get("zones") or []
            zs = frozenset(str(x).strip().upper().replace(" ", "_").replace("-", "_") for x in z if str(x).strip())
            with _COPY_LOCK:
                if zs != _COPY_STATE["zones"]:
                    print(f"[CLIP-ARCHIVE] copy mode zones: {sorted(zs) or 'none'}", flush=True)
                _COPY_STATE.update(zones=zs, zones_mtime=mt)
        except Exception as exc:
            print(f"[CLIP-ARCHIVE] copy zones file not read ({exc}) — keeping {sorted(_COPY_STATE['zones'])}")
    return _COPY_STATE["zones"]


def _line_info() -> dict:
    """line_id -> (zone, ideal CT), refreshed every 5 min."""
    now = time.time()
    if now - _COPY_STATE["lines_t"] < 300 and _COPY_STATE["lines"]:
        return _COPY_STATE["lines"]
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT l.id, z.zone_name, l.ideal_cycle_time FROM mes_lines l "
                        "LEFT JOIN mes_zones z ON z.id = l.zone_id")
            m = {int(r["id"]): (str(r["zone_name"] or "").strip().upper().replace(" ", "_").replace("-", "_"),
                                float(r["ideal_cycle_time"]) if r["ideal_cycle_time"] is not None else None)
                 for r in cur.fetchall()}
        with _COPY_LOCK:
            _COPY_STATE.update(lines=m, lines_t=now)
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] line zones not read ({exc})")
        _COPY_STATE["lines_t"] = now - 240          # retry in a minute
    return _COPY_STATE["lines"]


def _mount_of(path: str) -> str:
    p = os.path.abspath(path)
    while p != "/" and not os.path.ismount(p):
        p = os.path.dirname(p)
    return p


def _copy_disk_ok() -> bool:
    """COPY_ROOT's own disk is mounted (never the RAM-backed /run underneath) and has room."""
    now = time.time()
    if now - _COPY_STATE["ok_t"] < 60:
        return _COPY_STATE["ok"]
    ok, why, free = False, "", None
    try:
        mnt = _mount_of(COPY_ROOT)
        if mnt in ("/", "/run", "/run/media", "/run/media/server") or not mnt.startswith("/run/media/server/"):
            why = f"disk not mounted ({mnt})"
        else:
            st = shutil.disk_usage(mnt)
            free = st.free / 1024 ** 3
            if free < COPY_MIN_FREE_GB:
                why = f"only {free:.0f} GB free (< {COPY_MIN_FREE_GB:.0f})"
            else:
                os.makedirs(COPY_ROOT, exist_ok=True)
                ok = True
    except Exception as exc:
        why = f"{type(exc).__name__}: {exc}"
    with _COPY_LOCK:
        if ok != _COPY_STATE["ok"] or (why and why != _COPY_STATE["why"]):
            print(f"[CLIP-ARCHIVE] copy disk {'OK' if ok else 'NOT usable: ' + why} "
                  f"({COPY_ROOT}) — {'copy mode' if ok else 're-encode on the video disk'}", flush=True)
        _COPY_STATE.update(ok=ok, ok_t=now, why=why, free_gb=free)
    return ok


COPY_BATCH = _int_env("CLIP_COPY_BATCH", 240, low=10)   # copy-mode sub rows per round, on top of `limit`


def _copy_lines() -> set:
    """Line ids whose clips are cut in copy mode right now."""
    try:
        zones = _copy_zones()
        if not zones or not _copy_disk_ok():
            return set()
        return {lid for lid, (z, _i) in _line_info().items() if z and z in zones}
    except Exception:
        return set()


# 2026-12-07 13:15 — PER-CAMERA KEYFRAME CHECK.  A copy can only start on a keyframe.  The Loop Pipe /
# YWD / most Recliner + Seat Slider cameras send one every 1 s, but 21 of 23 Sub-Assembly cameras (and
# 7 Recliner, 5 Seat Slider) send one every 4-10 s: their copies came out up to ~4 s off (one 2.4 s short,
# missing the cycle start).  So a camera is copied only when its keyframes are at most COPY_MAX_GOP_S
# apart (measured on its newest complete recording, re-checked every 6 h); any other camera is re-encoded
# exactly as before and is NOT given the copy share (no extra re-encode load).
COPY_MAX_GOP_S = float(os.environ.get("CLIP_COPY_MAX_GOP_S", "1.5") or 1.5)
_GOP_CACHE: dict = {}
_GOP_LOCK = threading.Lock()


_GOP_PENDING: set = set()
_GOP_POOL = None


def _cam_gop(camera_id) -> Optional[float]:
    """Longest keyframe gap (s) of the camera; None while unknown.

    2026-12-07 18:5x — never measured inside a query any more: a camera seen for the first time (Seat
    Slider: 54 at once) cost 2-4 s of ffprobe EACH inside _pending, so a round stalled for minutes.  Now
    the measurement runs in the background (2 at a time); until it is known the camera counts as not
    copy-safe (its clips are re-encoded exactly as before), and an expired value is used while it is
    re-measured, so a known camera never drops out of copy mode for the measurement."""
    global _GOP_POOL
    cam = str(camera_id or "").strip()
    if not cam:
        return None
    now = time.time()
    with _GOP_LOCK:
        c = _GOP_CACHE.get(cam)
        # 2026-12-08 — unknown: 5 min; too far apart: 15 min (a camera fixed on site gets copy mode within
        # ~15 min, no restart); copy-safe: 1 h (was 6 h for both)
        if c and now - c[1] < (300 if c[0] is None else 900 if c[0] > COPY_MAX_GOP_S else 3600):
            return c[0]
        if cam not in _GOP_PENDING:
            _GOP_PENDING.add(cam)
            if _GOP_POOL is None:
                from concurrent.futures import ThreadPoolExecutor
                _GOP_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="clipgop")
            _GOP_POOL.submit(_gop_measure, cam)
        return c[0] if c else None


def _gop_measure(cam: str) -> Optional[float]:
    """Measure one camera's keyframe gap on its newest complete .ts (background) and cache it."""
    now = time.time()
    gap = None
    try:
        # 2026-12-08 — the LAST minute of the newest recording that has >= 70 s (was 40 s at 60 s into the
        # second-newest file: with 30-min segments a camera fixed on site kept reading 4 s for up to an hour,
        # and a restarting recorder's short second-newest file gave no answer at all).
        files = sorted(_ts_names(cam), key=lambda n: (_TS_NAME_RE.match(n).group(2), n))
        src, start_at = None, 0.0
        for n in reversed(files[-3:]):
            p = os.path.join(VIDEO_ROOT, n)
            pr = subprocess.run([FFPROBE_BIN, "-v", "error", "-show_entries", "format=start_time,duration",
                                 "-of", "default=nw=1", p], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=20)
            kv = dict(x.split("=", 1) for x in (pr.stdout or b"").decode("utf-8", "ignore").split() if "=" in x)
            try:
                st, du = float(kv.get("start_time") or 0), float(kv.get("duration") or 0)
            except ValueError:
                continue
            if du >= 70:
                src, start_at = p, st + du - 60
                break
        if src:
            r = subprocess.run([FFPROBE_BIN, "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
                                "-show_entries", "frame=pts_time", "-of", "csv=p=0",
                                "-read_intervals", f"{start_at:.3f}%+50", src],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
            ts = []
            for line in (r.stdout or b"").decode("utf-8", "ignore").split():
                try:
                    ts.append(float(line.strip(",")))
                except ValueError:
                    pass
            if len(ts) >= 3:
                gap = max(b - a for a, b in zip(ts, ts[1:]))
    except Exception:
        gap = None
    with _GOP_LOCK:
        _GOP_CACHE[cam] = (gap, now)
        _GOP_PENDING.discard(cam)
    return gap


def copy_cam_ok(camera_id) -> bool:
    g = _cam_gop(camera_id)
    return g is not None and 0 < g <= COPY_MAX_GOP_S


_CAM_CODEC: dict = {}


def _cam_codec(camera_id, src: str) -> str:
    """The camera's video codec ('hevc' / 'h264'), read from a recording once and kept 6 h."""
    cam = str(camera_id or "").strip()
    c = _CAM_CODEC.get(cam)
    if c and time.time() - c[1] < 6 * 3600:
        return c[0]
    try:
        r = subprocess.run([FFPROBE_BIN, "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=codec_name", "-of", "csv=p=0", src],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
        codec = ((r.stdout or b"").decode("utf-8", "ignore").strip().splitlines() or [""])[0].split(",")[0].strip()
    except Exception:
        codec = ""
    if codec:
        _CAM_CODEC[cam] = (codec, time.time())
    return codec


def copy_line(line_id) -> bool:
    """True when this line's clips are cut in copy mode onto COPY_ROOT right now."""
    try:
        zones = _copy_zones()
        if not zones or line_id is None:
            return False
        z = _line_info().get(int(line_id), ("", None))[0]
        return bool(z) and z in zones and _copy_disk_ok()
    except Exception:
        return False


def _is_copy_dest(path: str) -> bool:
    return bool(COPY_ROOT) and os.path.abspath(path).startswith(os.path.abspath(COPY_ROOT) + os.sep)


# 2026-12-23 — ONE NAME PER PART.  cycle_seq is not unique inside (date, shift): the GAP rows restart at 1
# twice a day (night GAP 03:15-08:30 and evening GAP 17:15-18:30 share the date), a Recliner B shift
# restarts its numbers at the OT window (~1,000 pairs a night on YMC-L5 / YSD-L2-REC), and YNC-L6 writes
# cycle_seq 1 for every GAP part.  All those parts opened ONE file.  Such a part's clip now carries its
# cycle END time: cycle_<seq>_t<HHMMSS>[_ng].mp4 — a GAP part, and any part whose (date, shift, seq, Alarm)
# has more than one row when it is cut.  Every other clip keeps the classic name.  A classic file belongs
# to the LAST part of its group that ended before the file was written (see _owned): so the clips cut
# before this change still play for the part they show, and never for the other parts.
def _t_tok(ts) -> str:
    """'HHMMSS' of a cycle's end in plant time ('' when unknown)."""
    if not ts:
        return ""
    try:
        return _naive(ts).strftime("%H%M%S")
    except Exception:
        return ""


def _is_gap(shift) -> bool:
    return str(shift or "").strip().upper().startswith("GAP")


_OWN_SLACK_S = 2.0


def _epoch(ts) -> Optional[float]:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        return float(ts)
    try:
        return _naive(ts).timestamp()
    except (ValueError, OverflowError, AttributeError):
        return None


def _owned(path: str, ts, next_ts=None) -> bool:
    """A classic-name clip belongs to the cycle that ended at `ts` only if it was written after that cycle
    ended (a clip cannot be cut before its cycle; an older file is an EARLIER part's) and before the NEXT
    part with the same (date, shift, seq, Alarm) ended (`next_ts`, if any: a later file is that part's or
    a later one's).  ts None = unknown: trusted, as before."""
    if not ts:
        return True
    try:
        m = os.path.getmtime(path)
        if m < _epoch(ts) - _OWN_SLACK_S:
            return False
        nx = _epoch(next_ts)
        return nx is None or m < nx - _OWN_SLACK_S
    except (OSError, ValueError, OverflowError, TypeError):
        return False


# The other parts of a part's (date, shift, seq, Alarm) group, as the cutter last read them from the log:
# (kind, owner, date, shift, seq, ng) -> ([cycle end epochs, sorted, one per cycle], read at).
_TWIN_TS: dict = {}
_TWIN_MAX = 200_000
_TWIN_TTL = 6 * 3600
_TWIN_SAME_S = 0.5          # two rows this close are one cycle written twice


def _twin_key(kind, owner, rd, shift, seq, ng) -> tuple:
    return (kind, int(owner), str(rd), str(shift or ""), int(seq), bool(ng))


def _twins_put(key, tss) -> None:
    eps = sorted(e for e in (_epoch(t) for t in (tss or [])) if e is not None)
    out = []
    for e in eps:
        if not out or e - out[-1] > _TWIN_SAME_S:
            out.append(e)
    now = time.time()
    if len(_TWIN_TS) > _TWIN_MAX:
        for k, (_v, at) in list(_TWIN_TS.items()):
            if now - at >= _TWIN_TTL:
                _TWIN_TS.pop(k, None)
        if len(_TWIN_TS) > _TWIN_MAX:
            _TWIN_TS.clear()
    _TWIN_TS[key] = (out, now)


def _next_of(eps, ts) -> Optional[float]:
    e = _epoch(ts)
    if e is None or not eps:
        return None
    i = bisect.bisect_right(eps, e + _TWIN_SAME_S)
    return eps[i] if i < len(eps) else None


def _next_twin(kind, owner, rd, shift, seq, ng, ts) -> Optional[float]:
    """The next part's cycle end in this part's group, from what the cutter last read (None = unknown / none)."""
    try:
        ent = _TWIN_TS.get(_twin_key(kind, owner, rd, shift, seq, ng))
    except (TypeError, ValueError):
        return None
    return _next_of(ent[0], ts) if ent else None


def _next_twin_db(kind, owner, rd, shift, seq, ng, ts, cur=None) -> Optional[float]:
    """Same, read from the log now (one indexed query) — for the serving routes.  2026-12-24: a route that
    holds a connection passes its cursor (`cur`): the query runs in a SAVEPOINT on it instead of taking a
    second pooled connection per click."""
    if not ts:
        return None
    if cur is not None:
        try:
            cur.execute("SAVEPOINT ca_twin")
        except Exception:
            return _next_twin_db(kind, owner, rd, shift, seq, ng, ts)
        try:
            v = _next_twin_q(cur, kind, owner, rd, shift, seq, ng, ts)
            cur.execute("RELEASE SAVEPOINT ca_twin")
            return v
        except Exception:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT ca_twin")
            except Exception:
                pass
            return None
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            v = _next_twin_q(cur, kind, owner, rd, shift, seq, ng, ts)
            conn.rollback()
            return v
    except Exception:
        return None


def _next_twin_q(cur, kind, owner, rd, shift, seq, ng, ts) -> Optional[float]:
    if True:
        if True:
            if kind == "line":
                cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s", (owner,))
                t = cur.fetchone()
                tbl = f'{(t or {}).get("db_table_name") or ""}_ct_log'
                if not re.match(r"^[a-z0-9_]+_ct_log$", tbl):
                    return None
                cur.execute(f"""SELECT min(ts) AS nx FROM {tbl}
                                 WHERE record_date = %s AND shift_name = %s AND cycle_seq = %s
                                   AND COALESCE(is_ng, FALSE) = %s
                                   AND ts > %s::timestamp + interval '0.5 second'""",
                            (rd, shift or "", seq, bool(ng), _naive(ts)))
            else:
                cur.execute("""SELECT min(ts_end) AS nx FROM mes_submachine_ct_log
                                WHERE sub_plc_id = %s AND record_date = %s AND shift_name = %s
                                  AND cycle_seq = %s AND COALESCE(is_ng, FALSE) = %s
                                  AND ts_end > %s::timestamptz + interval '0.5 second'""",
                            (owner, rd, shift or "", seq, bool(ng),
                             ts if getattr(ts, "tzinfo", None) else _naive(ts).astimezone()))
            r = cur.fetchone()
            return _epoch(r["nx"]) if r and r.get("nx") else None


def classic_owned(kind, owner, rd, shift, seq, ng, ts, path, cur=None) -> bool:
    """For the readers: does the classic-name file at `path` show the part that ended at `ts`?"""
    if not ts:
        return True
    return _owned(path, ts, _next_twin_db(kind, owner, rd, shift, seq, ng, ts, cur=cur))


def _clip_rel(kind, owner_id, record_date, cycle_seq, ng, shift=None, line_id=None, t=None) -> str:
    d = record_date.isoformat() if hasattr(record_date, "isoformat") else str(record_date)
    ln = line_id if line_id is not None else (owner_id if kind == "line" else "unknown")
    machine_folder = "main" if kind == "line" else f"sub_{_safe(owner_id)}"
    leaf = f"cycle_{_safe(cycle_seq)}{('_t' + _safe(t)) if t else ''}{'_ng' if ng else ''}.mp4"
    return os.path.join(_safe(d), f"line_{_safe(ln)}", _shift_tok(shift), machine_folder, leaf)


def clip_paths(kind: str, owner_id, record_date, cycle_seq, ng: bool,
               shift=None, line_id=None, t=None) -> list:
    """Every place this cycle's clip can be: the copy disk first, then the video disk.
    t = the time token of a part whose cycle_seq repeats (see _t_tok); None = the classic name."""
    rel = _clip_rel(kind, owner_id, record_date, cycle_seq, ng, shift, line_id, t)
    out = [os.path.join(COPY_ROOT, rel)] if COPY_ROOT else []
    out.append(os.path.join(ARCHIVE_ROOT, rel))
    return out


def clip_path(kind: str, owner_id, record_date, cycle_seq, ng: bool,
              shift=None, line_id=None, t=None) -> str:
    """Where a NEW clip for this cycle is written (readers use clip_paths / find).
    2026-12-07: on COPY_ROOT for a line in copy mode, else on ARCHIVE_ROOT as before.

    Deterministic location for one cycle's clip.

    Layout (operator asked for a browseable tree, 2026-08-13):

        {ARCHIVE_ROOT}/{date}/line_{line}/{shift}/{machine}/cycle_{seq}[_ng].mp4

    date first, then LINE, then SHIFT, then MACHINE, then the clip — so the
    folder is navigable instead of one flat date directory with every line,
    shift and machine mixed together.  `date` stays the TOP level so the
    retention sweep is still a single directory removal.

      * line    — the production line; a "line" clip IS its own line, a "sub"
                  clip sits under its parent line (mes_plc_configs.line_id).
      * shift   — cycle_seq RESTARTS at 1 every shift while the date is shared,
                  so the shift MUST be in the path or A-shift and B-shift clips
                  collide (the "B shift shows A shift's video" bug).
      * machine — "main" for the line's own Final-Inspection clip, "sub_<id>"
                  for each sub-machine.
      * ng is in the leaf because an Alarm and an OK row can share a cycle_seq
        and their clips differ (the Alarm one runs on through the next cycle).
    """
    ln = line_id if line_id is not None else (owner_id if kind == "line" else None)
    root = COPY_ROOT if (COPY_ROOT and copy_line(ln)) else ARCHIVE_ROOT
    return os.path.join(root, _clip_rel(kind, owner_id, record_date, cycle_seq, ng, shift, line_id, t))


# 2026-12-24 — the cutter re-checks every row of its 42-min window each 10-s round (~2,300 rows); with the
# time-named + ownership checks that was up to 5 stat() calls a row (+0.2 s a copy pass, measured).  A row
# found done stays done (a clip is only replaced in place, P3), so the cutter remembers it: 0 stat()s.
_DONE: dict = {}
_DONE_TTL_S = 3 * 3600.0
_DONE_MAX = 300_000


def _done_key(kind, owner_id, record_date, cycle_seq, ng, shift, ts):
    return (kind, str(owner_id), str(record_date), str(shift or ""), int(cycle_seq), bool(ng),
            round(_epoch(ts), 1) if ts else None)


def _clip_state(kind: str, owner_id, record_date, cycle_seq, ng: bool, shift, line_id=None, ts=None,
                next_ts=None, cache=False):
    """('done', path) | ('foreign', None) | ('none', None) for one cycle.  Filesystem + the cutter's
    twin cache (no query).  'foreign' = only a classic-name file is there and it shows another part.
    cache=True (the cutter's passes): a row found done before is answered from memory."""
    if cache:
        try:
            dk = _done_key(kind, owner_id, record_date, cycle_seq, ng, shift, ts)
            hit = _DONE.get(dk)
            if hit and time.time() - hit[1] < _DONE_TTL_S:
                return "done", hit[0]
        except (TypeError, ValueError):
            cache = False
        st, p = _clip_state(kind, owner_id, record_date, cycle_seq, ng, shift, line_id, ts, next_ts)
        if st == "done":
            if len(_DONE) >= _DONE_MAX:
                _DONE.clear()
            _DONE[dk] = (p, time.time())
        return st, p
    foreign = False
    try:
        t = _t_tok(ts)
        if t:
            for p in clip_paths(kind, owner_id, record_date, cycle_seq, ng, shift, line_id, t):
                if os.path.exists(p) and os.path.getsize(p) >= _MIN_BYTES:
                    return "done", p
        if ts is not None and next_ts is None:
            next_ts = _next_twin(kind, owner_id, record_date, shift, cycle_seq, ng, ts)
        for p in clip_paths(kind, owner_id, record_date, cycle_seq, ng, shift, line_id):
            if os.path.exists(p) and os.path.getsize(p) >= _MIN_BYTES:
                if _owned(p, ts, next_ts):
                    return "done", p
                foreign = True
    except Exception:
        pass
    return ("foreign" if foreign else "none"), None


def _archived_path(kind: str, owner_id, record_date, cycle_seq, ng: bool,
                   shift, line_id=None, ts=None) -> Optional[str]:
    """On-disk clip for this EXACT (…, shift, line[, cycle end ts]), or None.  Pure filesystem —
    the archiver uses it for dedup because it already knows each row's shift and
    parent line.  With ts: the part's time-named clip first, then a classic-name clip
    cut for it (never one cut for an earlier part with the same cycle_seq)."""
    st, p = _clip_state(kind, owner_id, record_date, cycle_seq, ng, shift, line_id, ts)
    return p if st == "done" else None


def _resolve_ctx(kind: str, owner_id, record_date, cycle_seq, ng: bool):
    """The (shift, line_id) that (owner, date, cycle_seq, ng) refers to.

    cycle_seq is unique only WITHIN a shift, so this picks the same row the
    serving route would — the newest one for this cycle — and returns its
    shift plus parent line.  Because the archived clip is keyed by that shift
    (and foldered under that line), a hit always matches what an on-demand
    render of the very same click would produce.

    Returns (shift_name_or_'', line_id_or_None), or None when there is no such
    row — the caller then reports a miss and renders on demand.
    """
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            if kind == "line":
                cur.execute("SELECT db_table_name FROM mes_lines WHERE id = %s",
                            (owner_id,))
                t = cur.fetchone()
                if not t or not t.get("db_table_name"):
                    return None
                tbl = f'{t["db_table_name"]}_ct_log'
                cur.execute(
                    f"SELECT shift_name, ts FROM {tbl} "
                    f"WHERE record_date = %s AND cycle_seq = %s "
                    f"  AND COALESCE(is_ng, FALSE) = %s "
                    f"ORDER BY ts DESC LIMIT 1",
                    (record_date, cycle_seq, bool(ng)))
                r = cur.fetchone()
                if not r:
                    return None
                return (r.get("shift_name") or "", owner_id, r.get("ts"))  # a line IS its own line
            cur.execute(
                "SELECT l.shift_name, p.line_id, l.ts_end "
                "FROM mes_submachine_ct_log l "
                "JOIN mes_plc_configs p ON p.id = l.sub_plc_id "
                "WHERE l.sub_plc_id = %s AND l.record_date = %s "
                "  AND l.cycle_seq = %s AND COALESCE(l.is_ng, FALSE) = %s "
                "ORDER BY l.ts_end DESC LIMIT 1",
                (owner_id, record_date, cycle_seq, bool(ng)))
            r = cur.fetchone()
            if not r:
                return None
            return (r.get("shift_name") or "", r.get("line_id"), r.get("ts_end"))
    except Exception:
        return None


def find(kind: str, owner_id, record_date, cycle_seq, ng: bool, shift=None, ts=None,
         line_id=None, cur=None) -> Optional[str]:
    """Archived clip for this cycle, or None.  Never raises.

    The old 5-argument call still works: the shift, parent line and cycle end are resolved here (the
    newest row for this cycle_seq, see _resolve_ctx).  2026-12-23: a route that already holds the exact
    row passes its shift + ts (+ line_id for a sub) — needed when the cycle_seq repeats in that shift.
    """
    if not ENABLED:
        return None
    try:
        if shift is None or ts is None or (kind == "sub" and line_id is None):
            ctx = _resolve_ctx(kind, owner_id, record_date, cycle_seq, ng)
            if ctx is None:
                return None
            if shift is None or ts is None:
                shift, line_id, ts = ctx
            else:
                line_id = ctx[1]
        elif kind == "line":
            line_id = owner_id
        t = _t_tok(ts)
        if t:
            for p in clip_paths(kind, owner_id, record_date, cycle_seq, ng, shift, line_id, t):
                if os.path.exists(p) and os.path.getsize(p) >= _MIN_BYTES:
                    return p
        for p in clip_paths(kind, owner_id, record_date, cycle_seq, ng, shift, line_id):
            if os.path.exists(p) and os.path.getsize(p) >= _MIN_BYTES:
                return p if classic_owned(kind, owner_id, record_date, shift, cycle_seq, ng, ts, p, cur=cur) else None
        return None
    except Exception:
        return None


# ── serving (Range-aware; Starlette 0.36 FileResponse is not) ────────────
# 2026-12-07 — H.264 FALLBACK FOR H.265 CLIPS.  Copy-mode clips keep the camera's own format, and 108 of
# 135 cameras record H.265.  A browser without H.265 support (many PCs; see the 25-Sep 6 Sigma case) shows
# an error instead of the clip.  The frontend (utils/clipCodec.js) asks for `h264=1` on such a device; then
# an H.265 clip is converted once (libx264 on the CPU, <= 1280 px wide, a few seconds for a cycle), kept in
# CLIP_H264_CACHE for CLIP_H264_CACHE_H hours and served instead.  An H.264 clip, or any failure, serves
# the original unchanged.  Devices that play H.265 never send h264=1 and cost nothing.
H264_CACHE = os.environ.get("CLIP_H264_CACHE",
                            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                         "cache", "clip_h264"))
H264_CACHE_H = float(os.environ.get("CLIP_H264_CACHE_H", "24") or 24)
_H264_SEM = threading.BoundedSemaphore(max(1, int(os.environ.get("CLIP_H264_PARALLEL", "3") or 3)))
_H264_KEYLOCKS: dict = {}
_H264_KL = threading.Lock()
_H264_PRUNED = [0.0]
_FILE_CODEC: dict = {}


def _file_codec(path: str) -> str:
    """Video codec of a file ('hevc', 'h264', '' = unknown), cached by path + mtime + size."""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    k = (path, st.st_mtime, st.st_size)
    c = _FILE_CODEC.get(k)
    if c is None:
        try:
            r = subprocess.run([FFPROBE_BIN, "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=codec_name", "-of", "csv=p=0", path],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
            c = ((r.stdout or b"").decode("utf-8", "ignore").strip().splitlines() or [""])[0].split(",")[0].strip()
        except Exception:
            c = ""
        if len(_FILE_CODEC) > 20000:
            _FILE_CODEC.clear()
        _FILE_CODEC[k] = c
    return c


def _h264_prune() -> None:
    now = time.time()
    if now - _H264_PRUNED[0] < 3600:
        return
    _H264_PRUNED[0] = now
    try:
        for dp, _dn, names in os.walk(H264_CACHE):
            for n in names:
                p = os.path.join(dp, n)
                try:
                    if now - os.path.getmtime(p) > H264_CACHE_H * 3600:
                        os.remove(p)
                except OSError:
                    pass
    except Exception:
        pass


def h264_version(path: str) -> Optional[str]:
    """Path of an H.264 copy of this H.265 clip (made once, cached); None = serve the original."""
    if _file_codec(path) != "hevc":
        return None
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_mtime}|{st.st_size}".encode()).hexdigest()
    out = os.path.join(H264_CACHE, key[:2], key + ".mp4")
    if os.path.exists(out):
        return out
    with _H264_KL:
        lk = _H264_KEYLOCKS.setdefault(key, threading.Lock())
    try:
        with lk:                                   # a double tap converts once
            if os.path.exists(out):
                return out
            os.makedirs(os.path.dirname(out), exist_ok=True)
            tmp = f"{out}.t{os.getpid()}_{threading.get_ident()}"
            t0 = time.time()
            with _H264_SEM:
                try:
                    subprocess.run(["nice", "-n", "5", FFMPEG_BIN, "-y", "-v", "error", "-i", path,
                                    "-map", "0:v:0", "-vf", "scale='min(1280,iw)':-2:out_range=tv,format=yuv420p",
                                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                                    "-profile:v", "main", "-pix_fmt", "yuv420p", "-threads", "4",
                                    "-movflags", "+faststart", "-f", "mp4", tmp],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900)
                    if os.path.exists(tmp) and os.path.getsize(tmp) >= _MIN_BYTES:
                        os.replace(tmp, out)
                        _stats["h264_fallback"] = _stats.get("h264_fallback", 0) + 1
                        print(f"[CLIP-ARCHIVE] h264 fallback made in {time.time() - t0:.1f}s: "
                              f"{os.path.basename(path)}", flush=True)
                except Exception as exc:
                    print(f"[CLIP-ARCHIVE] h264 fallback failed ({os.path.basename(path)}): {exc}", flush=True)
                finally:
                    try:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    except OSError:
                        pass
    finally:
        with _H264_KL:
            _H264_KEYLOCKS.pop(key, None)
    _h264_prune()
    return out if os.path.exists(out) else None


def serve(path: str, request: Optional[Request]):
    """Stream an archived clip, honouring a byte-range request.

    Without 206 support the player cannot seek and the scrub bar is dead, so
    the Range parsing is explicit here.
    """
    src_kind = "archive"
    if request is not None and request.query_params.get("h264") == "1":
        try:
            alt = h264_version(path)
            if alt:
                path, src_kind = alt, "archive-h264"
        except Exception as exc:
            print(f"[CLIP-ARCHIVE] h264 fallback skipped: {exc}", flush=True)
    # 2026-12-23 (P3) — ONE open file for the whole response: a clip can be replaced (Alarm run-on re-cut,
    # os.replace) while it is being sent; the open handle keeps the old file whole, so a response is never
    # half one file and half the other.  ETag + If-Range: a player that resumes with the old ETag gets the
    # new file from byte 0 (200) instead of a range of a different file.
    fh0 = open(path, "rb")
    try:
        st = os.fstat(fh0.fileno())
    except OSError:
        fh0.close()
        raise
    size = st.st_size
    etag = f'"{st.st_ino:x}-{size:x}-{int(st.st_mtime_ns // 1_000_000):x}"'
    rng = (request.headers.get("range") if request is not None else None) or ""
    if rng and request is not None:
        ir = (request.headers.get("if-range") or "").strip()
        if ir and ir != etag:
            rng = ""
    start, end = 0, size - 1
    partial = False

    m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
    if m:
        s, e = m.group(1), m.group(2)
        if s:
            start = int(s)
            if e:
                end = min(int(e), size - 1)
        elif e:                        # suffix form: last N bytes
            start = max(0, size - int(e))
        if start > end or start >= size:
            fh0.close()
            return Response(status_code=416,
                            headers={"Content-Range": f"bytes */{size}", "ETag": etag})
        partial = True

    length = end - start + 1

    def _body(chunk=256 * 1024):
        with fh0 as fh:
            fh.seek(start)
            left = length
            while left > 0:
                buf = fh.read(min(chunk, left))
                if not buf:
                    break
                left -= len(buf)
                yield buf

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        # 2026-08-18 — NO browser cache.  The clip URL is keyed only by
        # cycle_seq, but cycle_seq REPEATS across days (esp. register-mirror
        # machines like Semi-Auto whose counter resets) — so max-age=86400 made
        # the browser serve a PREVIOUS day's clip for TODAY's dot ("purani video
        # aa rahi hai").  The on-demand path already sends no-cache for exactly
        # this reason (see routers/submachines.py); match it.  The server still
        # serves the archived file fast off disk — only the stale browser copy
        # was the bug.
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "X-Clip-Source": src_kind,
        "ETag": etag,
    }
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(_body(), status_code=206 if partial else 200,
                             media_type="video/mp4", headers=headers)


# ── "there is no footage for this one" memory ────────────────────────────
# 2026-08-12 — THE OTHER HALF OF THE THROUGHPUT BUG.  _fetch_and_store already
# documented that a 404/416 means the camera simply has no footage for that
# window and should not be retried — but nothing ever recorded the fact, so
# every failing cycle came back in the very next round, forever.  Measured on a
# live sample: 24 of 24 candidates failed (15 main-line 404, 5 gateway 502, 4
# sub 416), which is why the worker managed 42 clips/min with 42 cores idle and
# a single ffmpeg running.  It was not rendering — it was re-failing.
#
# The main-line lane suffered worst: it gets a reserved third of every round,
# and lines with no camera mapped occupied that share permanently.
#
# Entries expire after the .ts window, by which time the cycle has aged out of
# _pending() anyway; the TTL only matters if a camera comes back.
_NO_FOOTAGE: dict = {}             # key -> (parked_at, ttl_seconds)
_NO_FOOTAGE_TTL = WINDOW_MIN * 60  # a 404/416: no footage, and there never will be
# 2026-08-12 — TWO TTLs, learned the hard way.  Originally every failure parked
# a cycle for the full window.  Then the CMS got saturated (by this archiver,
# see DIRECT RENDER above) and thousands of perfectly recorded cycles timed out
# — so they were parked for 42 minutes each, _pending() ran dry, and coverage
# sat at 33% while the box was idle.  A timeout says the SYSTEM was busy; it
# says nothing about the footage, so it may only ever park briefly.
_NO_FOOTAGE_SOFT_TTL = _int_env("CLIP_ARCHIVE_SOFT_PARK_S", 180, low=10)
_NO_FOOTAGE_MAX = 200_000          # bounded so a long uptime cannot leak
_SOFT_FAIL_LIMIT = 3
_soft_fails: dict = {}


def _nf_key(kind: str, owner, seq, ng, rd=None, shift=None, ts=None) -> str:
    # 2026-12-23 — + date, shift and cycle end: the same cycle_seq in another shift / GAP is another part,
    # and parking one used to block the other.
    return f"{kind}:{owner}:{seq}:{1 if ng else 0}:{rd or ''}:{shift or ''}:{_t_tok(ts)}"


def _nf_blocked(kind: str, owner, seq, ng, rd=None, shift=None, ts=None) -> bool:
    ent = _NO_FOOTAGE.get(_nf_key(kind, owner, seq, ng, rd, shift, ts))
    if not ent:
        return False
    at, ttl = ent
    return (time.time() - at) < ttl


def _nf_mark(kind: str, owner, seq, ng, hard: bool = True, rd=None, shift=None, ts=None) -> None:
    """Park a candidate.  hard=True for 404/416, else after _SOFT_FAIL_LIMIT."""
    k = _nf_key(kind, owner, seq, ng, rd, shift, ts)
    if not hard:
        n = _soft_fails.get(k, 0) + 1
        _soft_fails[k] = n
        if n < _SOFT_FAIL_LIMIT:
            return
        _soft_fails.pop(k, None)
    if len(_NO_FOOTAGE) >= _NO_FOOTAGE_MAX:
        now = time.time()
        for kk, (at, ttl) in list(_NO_FOOTAGE.items()):
            if now - at >= ttl:
                _NO_FOOTAGE.pop(kk, None)
        if len(_NO_FOOTAGE) >= _NO_FOOTAGE_MAX:
            _NO_FOOTAGE.clear()        # pathological: start over rather than grow
    _NO_FOOTAGE[k] = (time.time(),
                      _NO_FOOTAGE_TTL if hard else _NO_FOOTAGE_SOFT_TTL)


# ── background worker ────────────────────────────────────────────────────
# ── fair share + dead-camera skip (2026-09-19) ───────────────────────────
# Both lanes used to walk mes_lines in TABLE order and stop the moment the
# budget filled, so a line's share depended on where its row happened to sit
# in the heap.  Y17-SS sat last (#31) and lost 32 of its last 60 cycles while
# lines near the top lost none; lines at the top whose camera has no footage
# (YRA-SA-4WAY: no camera bound; 2UA RECLINER: bound but not recording) spent
# the budget failing every round.  Now every source gets its newest cycle in
# before any source gets a second, and a cycle is only queued if its camera
# actually has a recording file spanning that moment.
_TS_NAME_RE = re.compile(r"^cam_(.+)_(\d{13})\.ts$")


_FIDX = {"t": 0.0, "idx": None}
_FIDX_LOCK = threading.Lock()
FOOTAGE_INDEX_TTL_S = 15.0     # 2026-12-08 — the copy loop asks every few seconds (a listdir + ~20k stats each)


def _footage_index():
    """Cached for FOOTAGE_INDEX_TTL_S (a camera's newest file may be missing for up to that long: its cycles
    are skipped one round and come back the next)."""
    with _FIDX_LOCK:
        if _FIDX["idx"] is not None and time.time() - _FIDX["t"] < FOOTAGE_INDEX_TTL_S:
            return _FIDX["idx"]
    idx = _footage_index_build()
    with _FIDX_LOCK:
        _FIDX.update(t=time.time(), idx=idx)
    return idx


def _footage_index_build():
    """camera_id -> [(file_start, last_write)] epoch spans of its .ts files.

    Cheap on purpose (a listdir and a stat per file, no ffprobe): the file name
    carries the recorder's start time and the mtime is its last write.  None
    when the folder cannot be read — callers then skip nothing.
    """
    idx = {}
    try:
        names = os.listdir(VIDEO_ROOT)
    except Exception:
        return None
    for name in names:
        m = _TS_NAME_RE.match(name)
        if not m:
            continue
        try:
            mt = os.path.getmtime(os.path.join(VIDEO_ROOT, name))
        except OSError:
            continue
        idx.setdefault(m.group(1), []).append((int(m.group(2)) / 1000.0, mt))
    return idx


def _footage_covered(idx, camera_id, ts_start, ts_end) -> Optional[float]:
    """Seconds of [ts_start, ts_end] inside this camera's files (name start .. last write, no slack);
    None = unknown.  2026-12-24 — for late rows: _has_footage's 30 s slack let windows that sit in a
    recorder-restart hole through (22-12 night, line 36: ~70 files an hour, 2.5-min holes), and each was
    tried 8 times for nothing."""
    if idx is None or not camera_id or not ts_start or not ts_end:
        return None
    spans = idx.get(str(camera_id).strip())
    if not spans:
        return 0.0
    try:
        a, b = _naive(ts_start).timestamp(), _naive(ts_end).timestamp()
    except Exception:
        return None
    iv = sorted((max(a, s0), min(b, s1)) for s0, s1 in spans if s0 < b and s1 > a)
    tot, end = 0.0, a
    for x0, x1 in iv:
        x0 = max(x0, end)
        if x1 > x0:
            tot += x1 - x0
            end = x1
    return tot


def _late_footage_ok(idx, camera_id, ts_start, ts_end) -> bool:
    cov = _footage_covered(idx, camera_id, ts_start, ts_end)
    if cov is None:
        return True
    try:
        win = (_naive(ts_end) - _naive(ts_start)).total_seconds()
    except Exception:
        return True
    return cov >= min(2.0, 0.5 * max(win, 0.0))


def _has_footage(idx, camera_id, ts_start, ts_end) -> bool:
    """False only when we KNOW no file of this camera covers the cycle."""
    if idx is None or not camera_id or not ts_start or not ts_end:
        return True
    spans = idx.get(str(camera_id).strip())
    if not spans:
        return False
    try:
        a = _naive(ts_start).timestamp() - 30     # 30 s slack: recorder start-up
        b = _naive(ts_end).timestamp() + 30
    except Exception:
        return True
    return any(s0 <= b and s1 >= a for s0, s1 in spans)


def _fair_merge(per_source, limit):
    """Interleave candidate lists: every source's 1st, then every 2nd, ...

    Within a pass the sources with the most waiting go first, so when the
    budget ends mid-pass it is the most-behind lines that got the slots.
    """
    if limit <= 0:
        return []
    queues = sorted((q for q in per_source if q), key=len, reverse=True)
    out, depth = [], 0
    while len(out) < limit:
        added = False
        for q in queues:
            if depth < len(q):
                out.append(q[depth])
                added = True
                if len(out) >= limit:
                    break
        if not added:
            break
        depth += 1
    return out


# ── Clip priority (Admin → Production → Clip Priority) — 2026-09-21 ─────────
# The GPU cuts ~110k clips/day against ~217k cycles, so sub-machine clips go in
# the admin's order: NG on every zone first (P1), then every cycle of the top
# `p2_zones` zones by zone rank → machine-type rank → newest (P2).  The other
# zones' OK cycles are left for on-click cutting from the 48 h footage (P3).
# Inert until the admin SAVES the page: with nothing saved, or if the config
# cannot be read, everything behaves exactly as before (newest first, all).
import re as _re_prio
_PRIO = {"t": 0.0, "cfg": None, "zone_of_line": {}}
_PRIO_LOCK = threading.Lock()
_MT_RULES = [
    ("Final Inspection", r"final[\s_]*insp"),      # [\s_]: master names use _ (16-Nov)
    ("Welding (MAG / PJW / projection)", r"weld|pjw|projection|(?<![a-z])mag(?![a-z])"),
    ("Checking (bolt strength, inspection)", r"check|strength|inspect|test"),
    ("Insert / press (ball guide, lock bar, hinge pin)",
     r"insert|press|ball[\s_]*guide|lock[\s_]*bar|hinge|(?<![a-z])pin(?![a-z])|stak|caulk|rivet|assy|assembl"),
    ("Greasing / bending / supply", r"greas|bend|supply|karakuri|squeez|slit|cut"),
]


def _machine_type(name) -> str:
    n = str(name or "").lower()
    for label, rx in _MT_RULES:
        if _re_prio.search(rx, n):
            return label
    return "Other"


def _prio():
    """The saved clip-priority config + line→zone map, refreshed every 60 s.
    None = nothing saved / unreadable → old behaviour."""
    with _PRIO_LOCK:
        if time.time() - _PRIO["t"] < 60:
            return _PRIO if _PRIO["cfg"] else None
    cfg, zmap = None, {}
    try:
        from routers.clip_priority import _merged
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("SELECT to_regclass('mes_clip_priority') AS t")
            if (cur.fetchone() or {}).get("t"):
                cur.execute("SELECT config FROM mes_clip_priority WHERE id = 1")
                row = cur.fetchone()
                if row and row["config"]:
                    cur.execute("SELECT zone_name FROM mes_zones WHERE COALESCE(is_active, TRUE) "
                                "AND COALESCE(zone_name,'') <> '' ORDER BY zone_name")
                    cfg = _merged(row["config"], [r["zone_name"] for r in cur.fetchall()])
                    cur.execute("SELECT l.id, z.zone_name FROM mes_lines l "
                                "LEFT JOIN mes_zones z ON z.id = l.zone_id")
                    zmap = {r["id"]: r["zone_name"] for r in cur.fetchall()}
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] clip priority not read ({exc}) — archiving as before")
        cfg = None
    with _PRIO_LOCK:
        _PRIO.update(t=time.time(), cfg=cfg, zone_of_line=zmap)
        return _PRIO if cfg else None


def _sub_rank(line_id, machine_name, is_ng):
    """Sort key for a sub-machine cycle, or None when it is P3 (on click only).
    With no saved priority every cycle ranks equal (old newest-first order)."""
    p = _prio()
    if not p:
        return (0, 0, 0)
    cfg = p["cfg"]
    zones = cfg.get("zone_order") or []
    z = p["zone_of_line"].get(line_id)
    zr = zones.index(z) if z in zones else len(zones)
    mo = cfg.get("machine_order") or []
    mt = _machine_type(machine_name)
    mr = mo.index(mt) if mt in mo else len(mo)
    if is_ng and (cfg.get("p1") or {}).get("ng_cycles", True):
        return (0, zr, mr)
    if zr < int(cfg.get("p2_zones") or 0):
        return (1, zr, mr)
    _stats["priority_p3_skip"] = _stats.get("priority_p3_skip", 0) + 1
    return None


# ── 2026-12-23: per-part clip names + late rows ───────────────────────────
def _row_ts(r):
    """The cycle END a row's clip name is keyed on: the main row's own ts (its clip window may be shifted),
    the sub-machine row's ts_end."""
    if r.get("own_ts"):
        return r["own_ts"]
    if r.get("kind", "sub") == "line":
        return r.get("cyc_ts")
    return r.get("ts_end")


def _sub_open(r) -> bool:
    """A sub-machine row still needs its clip (and is not parked).  Tags it for _name_subs."""
    ts = r.get("ts_end")
    st, _ = _clip_state("sub", r["sub_plc_id"], r["record_date"], r["cycle_seq"], r["is_ng"],
                        r.get("shift_name"), r.get("line_id"), ts, cache=True)
    if st == "done":
        return False
    if _nf_blocked("sub", r["sub_plc_id"], r["cycle_seq"], r["is_ng"],
                   r["record_date"], r.get("shift_name"), ts):
        return False
    r["own_ts"], r["_foreign"] = ts, st == "foreign"
    return True


# A row's name never changes once picked (a twin that comes later gets its own time-named clip; the earlier
# part keeps the classic one), so each row is looked up once and remembered here for a few hours.
_NAME_CACHE: dict = {}
_NAME_CACHE_MAX = 300_000
_NAME_CACHE_TTL = 4 * 3600


def _name_key(r) -> tuple:
    kind = r.get("kind", "sub")
    return (kind, r.get("line_id") if kind == "line" else r.get("sub_plc_id"), str(r.get("record_date")),
            str(r.get("shift_name") or ""), int(r["cycle_seq"]), bool(r.get("is_ng")), _t_tok(_row_ts(r)))


def _name_cached(rows) -> list:
    """Rows still to be looked up; the others get their remembered clip_t."""
    now, rest = time.time(), []
    for r in rows:
        ent = _NAME_CACHE.get(_name_key(r))
        if ent and now - ent[1] < _NAME_CACHE_TTL:
            r["clip_t"] = ent[0]
        else:
            rest.append(r)
    return rest


def _name_remember(rows) -> None:
    now = time.time()
    if len(_NAME_CACHE) > _NAME_CACHE_MAX:
        for k, (_t, at) in list(_NAME_CACHE.items()):
            if now - at >= _NAME_CACHE_TTL:
                _NAME_CACHE.pop(k, None)
        if len(_NAME_CACHE) > _NAME_CACHE_MAX:
            _NAME_CACHE.clear()
    for r in rows:
        _NAME_CACHE[_name_key(r)] = (r.get("clip_t") or "", now)


def _name_main(conn, cur, tbl, rows) -> None:
    """Pick the clip name of main-line rows about to be cut (row['clip_t'], '' = classic): time-named for a
    GAP part, for a part whose classic name holds an earlier part's clip, and for a LATER part whose
    cycle_seq repeats in its (date, shift).  One indexed query per line, only for rows not cut yet."""
    rest = []
    for r in rows:
        if "clip_t" in r:
            continue
        if r.get("_foreign") or _is_gap(r.get("shift_name")):
            r["clip_t"] = _t_tok(_row_ts(r))
        else:
            rest.append(r)
    rest = _name_cached(rest)
    if not rest:
        return
    for r in rest:
        r["clip_t"] = ""
    tw = _twins_main(conn, cur, tbl, rest)
    if tw is None:
        return
    for r in rest:
        if tw.get((r["record_date"], str(r.get("shift_name") or ""), int(r["cycle_seq"]), bool(r["is_ng"]))):
            r["clip_t"] = _t_tok(_row_ts(r))
            _stats["twin_named"] = _stats.get("twin_named", 0) + 1
    _name_remember(rest)


def _twins_main(conn, cur, tbl, rows) -> Optional[dict]:
    """{(date, shift, seq, ng): True} for the rows' groups that hold more than one cycle, and the cycle ends
    of those groups into _TWIN_TS.  One indexed query; None on a DB error."""
    if not rows:
        return {}
    lid = rows[0]["line_id"]
    try:
        cur.execute(f"""SELECT record_date, shift_name::text AS sh, cycle_seq,
                               COALESCE(is_ng, FALSE) AS ng, array_agg(ts ORDER BY ts) AS tss
                          FROM {tbl}
                         WHERE record_date = ANY(%s::date[]) AND shift_name = ANY(%s::text[])
                           AND cycle_seq = ANY(%s::int[])
                         GROUP BY 1, 2, 3, 4 HAVING count(*) > 1""",
                    (sorted({r["record_date"] for r in rows}),
                     sorted({str(r.get("shift_name") or "") for r in rows}),
                     sorted({int(r["cycle_seq"]) for r in rows})))
        got = cur.fetchall()
    except Exception:
        conn.rollback()
        return None
    out = {}
    for x in got:
        key = _twin_key("line", lid, x["record_date"], x["sh"], x["cycle_seq"], x["ng"])
        _twins_put(key, x["tss"])
        if len(_TWIN_TS[key][0]) > 1:
            out[(x["record_date"], x["sh"], int(x["cycle_seq"]), bool(x["ng"]))] = True
    return out


def _name_subs(rows) -> None:
    """Same for sub-machine rows (the GAP rule is not applied: sub GAP numbers keep counting)."""
    rest = []
    for r in rows:
        if "clip_t" in r:
            continue
        if r.get("_foreign"):
            r["clip_t"] = _t_tok(_row_ts(r))
        else:
            rest.append(r)
    rest = _name_cached(rest)
    if not rest:
        return
    for r in rest:
        r["clip_t"] = ""
    keys = sorted({(int(r["sub_plc_id"]), r["record_date"], str(r.get("shift_name") or ""), int(r["cycle_seq"]))
                   for r in rest})
    try:
        with get_conn() as conn:
            cur = dict_cursor(conn)
            cur.execute("""SELECT l.sub_plc_id, l.record_date, l.shift_name::text AS sh, l.cycle_seq,
                                  COALESCE(l.is_ng, FALSE) AS ng, array_agg(l.ts_end ORDER BY l.ts_end) AS tss
                             FROM mes_submachine_ct_log l
                             JOIN unnest(%s::int[], %s::date[], %s::text[], %s::int[]) AS k(s, d, h, q)
                               ON l.sub_plc_id = k.s AND l.record_date = k.d
                              AND l.shift_name = k.h AND l.cycle_seq = k.q
                            WHERE l.record_date = ANY(%s::date[])
                            GROUP BY 1, 2, 3, 4, 5 HAVING count(*) > 1""",
                        ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys], [k[3] for k in keys],
                         sorted({k[1] for k in keys})))
            got = cur.fetchall()
            conn.rollback()
    except Exception:
        return
    tw = {}
    for x in got:
        key = _twin_key("sub", x["sub_plc_id"], x["record_date"], x["sh"], x["cycle_seq"], x["ng"])
        _twins_put(key, x["tss"])
        if len(_TWIN_TS[key][0]) > 1:
            tw[(int(x["sub_plc_id"]), x["record_date"], x["sh"], int(x["cycle_seq"]), bool(x["ng"]))] = True
    for r in rest:
        if tw.get((int(r["sub_plc_id"]), r["record_date"], str(r.get("shift_name") or ""),
                   int(r["cycle_seq"]), bool(r["is_ng"]))):
            r["clip_t"] = _t_tok(_row_ts(r))
            _stats["twin_named"] = _stats.get("twin_named", 0) + 1
    _name_remember(rest)


# LATE ROWS (Problem 1, 23-Dec-2026).  The collector keeps a GAP part's ct_log row in memory and writes it
# only when the next shift starts (collector_engine._write_dashboard returns before _flush_ct_log in a GAP),
# so the night GAP (03:15-08:30) lands at ~08:30 and the evening GAP at the B start: hours after the part,
# past the 42-min scan above.  Those parts never got a clip (23-12: 6,841 GAP Final cycles, 94 clips).
# This pass follows each line's ct_log by id (insert order) and queues a row that arrived >= LATE_MIN_AGE_S
# after its cycle ended; it is cut while its recording still exists.  The work waits LATE_HOLD_S (a late
# batch arrives AT a shift start), then goes a few rows a round, oldest first, and in the copy loop only
# while the loop is caught up.  The read position is kept in LATE_STATE across restarts.
LATE_SCAN_S = 60.0
LATE_SCAN_ROWS = 3000
LATE_MIN_AGE_S = 300.0
LATE_MAX_AGE_H = 47.0
LATE_HOLD_S = 900.0
LATE_PER_COPY_ROUND = 6       # copy loop: every 10 s
LATE_PER_ROUND = 2             # re-encode round (every ~2 s on an idle box) ...
LATE_REENC_PER_MIN = 30        # ... at most this many re-encodes a minute
LATE_MAX_TRIES = 8
LATE_Q_MAX = 40000
LATE_DISK_MAX = 0.85           # ... and only while the recordings disk and the clip disks are below 85 % busy
LATE_STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cache",
                          "clip_late_hwm.json")
_LATE = {"hwm": None, "q": {}, "scan_at": 0.0, "saved_at": 0.0, "found": 0, "done": 0}
_LATE_LOCK = threading.Lock()
_COPY_BEHIND = [False]


_DISK = {"devs": None, "at": 0.0, "ticks": {}, "util": {}}
_DISKSTATS = "/proc/diskstats"
_DISK_SAMPLE_S = 10.0


def _disk_busy() -> bool:
    """True while a disk the clips are read from / written to (VIDEO_ROOT, COPY_ROOT, ARCHIVE_ROOT) is
    LATE_DISK_MAX busy or more, measured from /proc/diskstats between two calls (one small file read).
    The recordings disk runs at 100 % for hours on a busy shift; a recorder that cannot write is
    stall-killed and its footage lost — the backlog must never add to that."""
    try:
        now = time.time()
        with _LATE_LOCK:
            if _DISK["devs"] is None:
                devs = set()
                for root in (VIDEO_ROOT, COPY_ROOT, ARCHIVE_ROOT):
                    try:
                        st = os.stat(os.path.realpath(root))
                        devs.add((os.major(st.st_dev), os.minor(st.st_dev)))
                    except OSError:
                        pass
                _DISK["devs"] = devs
            if now - _DISK["at"] >= _DISK_SAMPLE_S:
                ticks = {}
                with open(_DISKSTATS, encoding="ascii") as fh:
                    for ln in fh:
                        f = ln.split()
                        if len(f) > 12 and (int(f[0]), int(f[1])) in _DISK["devs"]:
                            ticks[(int(f[0]), int(f[1]))] = int(f[12])
                if _DISK["at"]:
                    dt_ms = (now - _DISK["at"]) * 1000.0
                    _DISK["util"] = {d: (t - _DISK["ticks"].get(d, t)) / dt_ms for d, t in ticks.items()}
                _DISK["ticks"], _DISK["at"] = ticks, now
            util = dict(_DISK["util"])
        if not util:
            return True                 # first call: no measurement yet
        return max(util.values()) >= LATE_DISK_MAX
    except Exception:
        return True


def _late_load() -> dict:
    try:
        with open(LATE_STATE, encoding="utf-8") as fh:
            d = json.load(fh)
        return {int(k): int(v) for k, v in (d.get("hwm") or {}).items()}
    except Exception:
        return {}


def _late_save(force: bool = False) -> None:
    now = time.time()
    with _LATE_LOCK:
        if not force and now - _LATE["saved_at"] < 60:
            return
        hwm = dict(_LATE["hwm"] or {})
        for row in _LATE["q"].values():          # a queued row is read again after a restart
            lid = row["line_id"]
            hwm[lid] = min(hwm.get(lid, row["_late_id"]), row["_late_id"] - 1)
        _LATE["saved_at"] = now
    try:
        os.makedirs(os.path.dirname(LATE_STATE), exist_ok=True)
        tmp = LATE_STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"hwm": {str(k): v for k, v in hwm.items()}, "saved": datetime.now().isoformat()}, fh)
        os.replace(tmp, LATE_STATE)
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] late-row state not saved: {exc}", flush=True)


def _late_scan(conn, cur, lines, fidx) -> None:
    """Queue main-line rows the collector wrote late (see LATE ROWS).  At most every LATE_SCAN_S."""
    now = time.time()
    with _LATE_LOCK:
        if now - _LATE["scan_at"] < LATE_SCAN_S:
            return
        _LATE["scan_at"] = now
        hwm = _LATE["hwm"]
    if hwm is None:
        hwm = _late_load()
    hwm = dict(hwm)
    dnow, found = datetime.now(), 0
    for ln in lines:
        cam = (ln.get("cam") or "").strip()
        if not cam:
            continue
        lid, tbl = int(ln["id"]), f'{ln["db_table_name"]}_ct_log'
        try:
            if lid not in hwm:                    # first sight: from now on (no backfill)
                cur.execute(f"SELECT COALESCE(max(id), 0) AS m FROM {tbl}")
                hwm[lid] = int(cur.fetchone()["m"])
                continue
            cur.execute(f"""SELECT id, cycle_seq, record_date, ts, ct_value, shift_name,
                                   COALESCE(is_ng, FALSE) AS is_ng
                              FROM {tbl} WHERE id > %s ORDER BY id LIMIT %s""", (hwm[lid], LATE_SCAN_ROWS))
            rows = cur.fetchall()
        except Exception:
            conn.rollback()
            continue
        if not rows:
            continue
        hwm[lid] = max(int(r["id"]) for r in rows)
        late = [r for r in rows if r.get("ts")
                and LATE_MIN_AGE_S <= (dnow - _naive(r["ts"])).total_seconds() <= LATE_MAX_AGE_H * 3600]
        if not late:
            continue
        # neighbours, for the windows: the next row (Alarm run-on) and the next OK (door-close lines)
        a = min(r["ts"] for r in late)
        b = max(r["ts"] for r in late) + timedelta(seconds=max(_CLIP_MAX_SECONDS, DOOR_MAX_S) + 5)
        try:
            cur.execute(f"SELECT ts, COALESCE(is_ng, FALSE) AS is_ng FROM {tbl} "
                        f"WHERE ts > %s AND ts <= %s ORDER BY ts LIMIT 60000", (a, b))
            nb = cur.fetchall()
        except Exception:
            conn.rollback()
            nb = []
        nts = [x["ts"] for x in nb]
        for k in range(0, len(late), 500):          # the groups of these parts first (see _owned)
            _twins_main(conn, cur, tbl, [dict(r, line_id=lid) for r in late[k:k + 500]])
        cand = []
        for r in late:
            st0, _ = _clip_state("line", lid, r["record_date"], r["cycle_seq"], r["is_ng"],
                                 r.get("shift_name"), lid, r["ts"], cache=True)
            if st0 == "done":
                continue
            i = bisect.bisect_right(nts, r["ts"])
            _nx = nts[i] if i < len(nts) else None
            lo = r["ts"] + timedelta(seconds=_DOOR_MIN_NEXT_S)
            _nok = next((x["ts"] for x in nb[i:i + 400] if not x["is_ng"] and x["ts"] > lo), None)
            _st, _end = main_clip_window(lid, r["ts"], r["ct_value"], r["is_ng"], _nx, _nok)
            if not _late_footage_ok(fidx, cam, _st, _end):
                continue
            cand.append({"kind": "line", "line_id": lid, "cycle_seq": r["cycle_seq"],
                         "record_date": r["record_date"], "is_ng": r["is_ng"],
                         "shift_name": r.get("shift_name"), "nf2_camera_id": cam,
                         "ts_start": _st, "ts_end": _end, "cyc_ts": r["ts"], "cyc_ct": r["ct_value"],
                         "own_ts": r["ts"], "_foreign": st0 == "foreign",
                         "_late_id": int(r["id"]), "_late_at": now, "_tries": 0})
        _name_main(conn, cur, tbl, cand)
        with _LATE_LOCK:
            q = _LATE["q"]
            for row in cand:
                if len(q) >= LATE_Q_MAX:
                    break
                if q.setdefault(_row_key(row), row) is row:
                    found += 1
    with _LATE_LOCK:
        _LATE["hwm"] = hwm
        _LATE["found"] += found
        qn = len(_LATE["q"])
    if found:
        print(f"[CLIP-ARCHIVE] late rows: {found} queued (queue {qn})", flush=True)
    _late_save()


def _late_offer(only_lines, n) -> list:
    """Up to n queued late rows for this round: the copy loop gets copy-mode rows (only while it is caught
    up), the re-encode round the others.  Oldest first; at most half of a round from one line."""
    if n <= 0 or (only_lines is not None and _COPY_BEHIND[0]):
        return []
    with _LATE_LOCK:
        if not _LATE["q"]:
            return []
    if _disk_busy():
        _LATE["disk_wait"] = _LATE.get("disk_wait", 0) + 1
        return []
    if only_lines is None:                       # re-encode lane: only on an idle box, rate-capped
        try:
            if _idle_avg() < MIN_IDLE_CORES:
                return []
        except Exception:
            return []
        with _LATE_LOCK:
            t = time.time()
            _LATE.setdefault("reenc", [])
            _LATE["reenc"] = [x for x in _LATE["reenc"] if t - x < 60]
            n = min(n, LATE_REENC_PER_MIN - len(_LATE["reenc"]))
        if n <= 0:
            return []
    with _LATE_LOCK:
        items = list(_LATE["q"].items())
    if not items:
        return []
    now, dnow = time.time(), datetime.now()
    items.sort(key=lambda kv: _naive(kv[1]["own_ts"]))
    out, drop, per_line = [], [], {}
    fidx = _footage_index()
    for k, row in items:
        if (dnow - _naive(row["own_ts"])).total_seconds() > LATE_MAX_AGE_H * 3600 \
                or row["_tries"] >= LATE_MAX_TRIES:
            drop.append(k)
            continue
        if now - row["_late_at"] < LATE_HOLD_S:
            continue
        lid = row["line_id"]
        if per_line.get(lid, 0) >= max(1, n // 2):
            continue
        if not _late_footage_ok(fidx, row["nf2_camera_id"], row.get("ts_start"), row.get("ts_end")):
            drop.append(k)                             # footage gone or never recorded: never comes back
            _LATE["no_footage"] = _LATE.get("no_footage", 0) + 1
            continue
        copy_ok = bool(copy_line(lid) and copy_cam_ok(row["nf2_camera_id"]))
        if only_lines is not None:
            if lid not in only_lines or not copy_ok:
                continue
        elif copy_ok and _copy_loop_active():
            continue                                   # the copy loop's
        st0, _ = _clip_state("line", lid, row["record_date"], row["cycle_seq"], row["is_ng"],
                             row.get("shift_name"), lid, row["own_ts"], cache=True)
        if st0 == "done":
            drop.append(k)
            continue
        if _nf_blocked("line", lid, row["cycle_seq"], row["is_ng"], row["record_date"],
                       row.get("shift_name"), row["own_ts"]):
            continue
        row["_tries"] += 1
        per_line[lid] = per_line.get(lid, 0) + 1
        out.append(dict(row))
        _LATE["offered"] = _LATE.get("offered", 0) + 1
        if only_lines is None:
            with _LATE_LOCK:
                _LATE["reenc"].append(now)
        if len(out) >= n:
            break
    if drop:
        with _LATE_LOCK:
            for k in drop:
                if _LATE["q"].pop(k, None) is not None:
                    _LATE["done"] += 1
    return out


def _late_drop(row) -> None:
    with _LATE_LOCK:
        if _LATE["q"].pop(_row_key(row), None) is not None:
            _LATE["done"] += 1
            _LATE["no_footage"] = _LATE.get("no_footage", 0) + 1


def late_stats() -> dict:
    with _LATE_LOCK:
        return {"queued": len(_LATE["q"]), "found": _LATE["found"], "closed": _LATE["done"],
                "no_footage": _LATE.get("no_footage", 0),
                "offered": _LATE.get("offered", 0), "disk_wait": _LATE.get("disk_wait", 0),
                "disk_util": {f"{a}:{b}": round(u, 2) for (a, b), u in _DISK["util"].items()}}


def _pending(limit: int, only_lines: Optional[set] = None, deep: bool = True):
    """Newest over-target / Alarm cycles that are not archived yet.

    2026-12-07 — only_lines (the copy-mode lines, from _copy_loop): main-line rows of those lines and their
    copy-mode sub-machine rows only; the zone-ranked sub-machine pass is skipped.

    Newest first: everything here is racing the .ts window, and a cycle that
    ages out is lost, so the freshest ones must win.
    """
    out = []
    cutoff_min = WINDOW_MIN
    with get_conn() as conn:
        cur = dict_cursor(conn)
        # PRIORITY, then recency.  Under the load ceiling the worker may only
        # get through part of a round, so the clips people actually open
        # (Alarms, then over-target) must be the ones that get done — the
        # ordinary green cycles fill in with whatever headroom is left.
        interesting_only = "" if ARCHIVE_ALL else """
              AND (COALESCE(l.is_ng, FALSE)
                   OR (p.ideal_cycle_time IS NOT NULL
                       AND l.ct_seconds > p.ideal_cycle_time))"""

        # MAIN LINE FIRST.  The sub-machine pass below always has candidates
        # and would fill the whole round on its own, so Final Inspection — the
        # one machine the Management dashboard shows — never got a slot and
        # stayed slow.  Give it a reserved share of each round.
        # 2026-08-12 — MAIN LINE IS THE SLOW LANE NOW.  Its window is derived in
        # the clip endpoint, so these rows still go out over HTTP to the CMS —
        # ~20 s each, through _HTTP_SEM's few slots.  At limit//3 (40 rows of a
        # 120 round) they filled every _drain worker and the direct lane, which
        # is ~2 s a clip, never got to run: measured 3 clips/min with the box
        # idle.  Give the slow lane exactly the width it can actually use.
        # 2026-09-16 — limit//4 → limit//2.  The quarter-share above was set when
        # every Final-Inspection clip had to go through the slow CMS HTTP lane
        # (~20 s each) and would fill every worker.  Main-line rows that carry a
        # camera + window now render on the DIRECT lane (~2 s), and main line is
        # what the dashboard video modal actually opens — a 20-user emulator
        # measured main-line archive coverage at ~7% while sub-machines were fully
        # covered.  Half the round keeps sub-machines progressing while letting
        # the main line actually catch up.
        main_budget = max(8, limit // 2)
        # Sub-machines whose camera binding is missing from mes_plc_configs are
        # in the same boat — resolvable only by the endpoint, via plc_ip.  Let a
        # couple through per round so they still progress, never enough to stall
        # the round.
        nocam_budget = 2 if DIRECT_RENDER else limit
        nocam_taken = 0

        # 2026-08-12 — THE SUPPLY BUG.  This query fetches limit*6 rows and the
        # already-archived ones are then filtered out in Python.  Ordered by
        # PRIORITY that is fatal when archiving everything: the NG and
        # over-target rows in a 42-minute window number in the thousands, so the
        # fetch never reached an ordinary green cycle — and since those priority
        # rows were long since archived, the round came back with 2-9 candidates
        # while tens of thousands of green cycles sat unarchived.  Measured:
        # rounds finishing in 2 s with 46 cores idle and coverage stuck at 33%.
        #
        # When ARCHIVE_ALL is on, everything is wanted, so newest-first is both
        # simpler and correct — it races the .ts window, which is the only
        # deadline here.  Priority ordering still applies in subset mode, where
        # it is doing real work: choosing WHICH cycles are worth a slot.
        order_by = ("ORDER BY l.ts_end DESC" if ARCHIVE_ALL
                    else "ORDER BY prio ASC, l.ts_end DESC")

        # 2026-08-12 — MAIN-LINE cycles too.  Final Inspection is what the
        # Management dashboard shows, so leaving it out meant that screen never
        # got the archive at all.  Its cycles live in one table per line
        # (mes_lines.db_table_name + '_ct_log') rather than the shared
        # sub-machine log, so they need their own pass.
        try:
            # 2026-08-12 — resolve each line's OWN main camera here, exactly as
            # routers/lines.py does when it builds the upstream request.  With
            # it the main-line clip can be cut locally like a sub-machine one;
            # without it every Final Inspection clip had to go to the CMS, and
            # once the CMS clogged (875 threads) they all 502'd at the 30 s
            # proxy timeout while sub-machine clips served from disk in 0.02 s.
            cur.execute("""
                SELECT l.id, l.db_table_name, l.ideal_cycle_time,
                       (SELECT NULLIF(TRIM(pc.nf2_camera_id), '')
                          FROM mes_plc_configs pc
                         WHERE pc.line_id = l.id
                           AND ((l.dashboard_plc_id IS NOT NULL
                                 AND pc.id = l.dashboard_plc_id)
                             OR (l.dashboard_plc_id IS NULL
                                 AND pc.parent_plc_id IS NULL))
                         ORDER BY (pc.parent_plc_id IS NULL) DESC
                         LIMIT 1) AS cam
                FROM mes_lines l
                WHERE l.is_active AND l.db_table_name IS NOT NULL
            """)
            _lines_all = cur.fetchall()
            if only_lines is not None:
                _lines_all = [x for x in _lines_all if x["id"] in only_lines]
            _fidx = _footage_index()
            _per_line, _nocam_per_line = [], []
            for ln in _lines_all:
                _cand, _nocam = [], []
                tbl = f'{ln["db_table_name"]}_ct_log'
                try:
                    _main_filter = ("" if ARCHIVE_ALL else """
                          AND (COALESCE(is_ng, FALSE)
                               OR (%(ict)s IS NOT NULL AND ct_value > %(ict)s))""")
                    cur.execute(f"""
                        SELECT cycle_seq, record_date, ts, ct_value, shift_name,
                               COALESCE(is_ng, FALSE) AS is_ng
                        FROM {tbl}
                        WHERE ts > now() - interval '{cutoff_min} minutes'
                          AND ts < now() - interval '5 seconds'
                          {_main_filter}
                        ORDER BY ts DESC
                        LIMIT 60
                    """, {"ict": ln["ideal_cycle_time"]})
                except Exception:
                    # A few lines have no _ct_log table at all (never
                    # provisioned).  psycopg2 aborts the whole transaction on a
                    # failed statement, so without this rollback the FIRST
                    # missing table silently killed every line after it — which
                    # is why the main line never got archived at all.
                    conn.rollback()
                    continue
                _main_rows = cur.fetchall()
                for r in _main_rows:
                    _st0, _p0 = _clip_state("line", ln["id"], r["record_date"], r["cycle_seq"], r["is_ng"],
                                            r.get("shift_name"), ln["id"], r.get("ts"), cache=True)
                    _rc = None
                    if _st0 == "done":
                        _rc = _ng_recut_path(r, _p0, _main_rows) if ln["cam"] else None
                        if not _rc:
                            continue
                    if _nf_blocked("line", ln["id"], r["cycle_seq"], r["is_ng"],
                                   r["record_date"], r.get("shift_name"), r.get("ts")):
                        continue       # already answered "no footage" — don't burn the slot
                    row = {"kind": "line", "line_id": ln["id"],
                           "cycle_seq": r["cycle_seq"],
                           "record_date": r["record_date"],
                           "is_ng": r["is_ng"],
                           "shift_name": r.get("shift_name"),
                           "own_ts": r.get("ts"), "_foreign": _st0 == "foreign"}
                    if _rc:
                        row["_recut"] = _rc
                    # Same window arithmetic as routers/lines.py: this log holds
                    # only the cycle END, so the start is derived from ct_value,
                    # and an Alarm clip runs on to the NEXT row so the operator
                    # sees the alarm and its recovery as one video.
                    if ln["cam"] and r.get("ts"):
                        # 2026-11-13 — the NEXT row is the nearest later one.
                        # _main_rows is newest-first, so next() here used to
                        # return the NEWEST row of the batch: Alarm clips ran on
                        # for minutes (70 of 378 in two days, up to 5,603 s).
                        _nx = min((x["ts"] for x in _main_rows
                                   if x["ts"] and x["ts"] > r["ts"]), default=None)
                        _st, _end = main_clip_window(ln["id"], r["ts"], r["ct_value"],
                                                     r["is_ng"], _nx,
                                                     door_next_ok(_main_rows, r["ts"]))
                        if not _main_row_ready(ln["id"], r, _nx, _end):
                            continue
                        row["nf2_camera_id"] = ln["cam"]
                        row["ts_end"]   = _end
                        row["ts_start"] = _st
                        row["cyc_ts"], row["cyc_ct"] = r["ts"], r["ct_value"]
                    if row.get("nf2_camera_id"):
                        if not _has_footage(_fidx, row["nf2_camera_id"],
                                            row.get("ts_start"), row.get("ts_end")):
                            _stats["nofootage_skip"] = _stats.get("nofootage_skip", 0) + 1
                            continue
                        _cand.append(row)
                    else:
                        _nocam.append(row)      # window derived in the endpoint (HTTP)
                _name_main(conn, cur, tbl, _cand + _nocam)
                if _cand:
                    _per_line.append(_cand)
                if _nocam:
                    _nocam_per_line.append(_nocam)
            # No-camera rows can only go the slow HTTP way and mostly come back
            # 404; like the sub-machine pass, let only a couple through a round.
            out.extend(_fair_merge(_nocam_per_line, min(nocam_budget, main_budget)))
            out.extend(_fair_merge(_per_line, main_budget - len(out)))
            _late_scan(conn, cur, _lines_all, _fidx)        # 2026-12-23: rows the collector wrote late
        except Exception as exc:
            print(f"[CLIP-ARCHIVE] main-line scan skipped: {exc}")

        _sub_sql = f"""
            SELECT l.sub_plc_id, l.cycle_seq, l.record_date,
                   COALESCE(l.is_ng, FALSE) AS is_ng,
                   l.ts_start, l.ts_end, l.shift_name, p.line_id, p.nf2_camera_id,
                   p.machine_name,
                   CASE WHEN COALESCE(l.is_ng, FALSE) THEN 0
                        WHEN p.ideal_cycle_time IS NOT NULL
                             AND l.ct_seconds > p.ideal_cycle_time THEN 1
                        ELSE 2 END AS prio
            FROM mes_submachine_ct_log l
            JOIN mes_plc_configs p ON p.id = l.sub_plc_id
            WHERE l.ts_end > now() - interval '{cutoff_min} minutes'
              AND l.ts_end < now() - interval '5 seconds'
              {interesting_only} {{extra}}
            {order_by}
            LIMIT %s
        """
        # 2026-12-07 — COPY-MODE ZONES GET THEIR OWN SHARE.  The re-encode round ranks sub-machines by
        # zone (Seat Slider first) and stops at `limit`, so with the Seat Slider backlog Loop Pipe's
        # sub-machines were never reached (no clip after 12:21).  A copy costs ~0.3 s and no CPU/GPU, so
        # the copy-mode lines are fetched by their own query and added on top of the round (capped).
        _cl = _copy_lines()
        if only_lines is not None:
            _cl = _cl & set(only_lines)
        _copy_subs = []
        if _cl:
            try:
                cur.execute(_sub_sql.replace("{extra}", "AND p.line_id = ANY(%s)"),
                            (list(_cl), (COPY_LOOP_SCAN if deep else COPY_LOOP_SCAN_FRESH)
                                        if only_lines is not None else COPY_BATCH))
                _copy_subs = cur.fetchall()
            except Exception as exc:
                conn.rollback()
                print(f"[CLIP-ARCHIVE] copy-mode sub scan skipped: {exc}")
        _fidx_sub = _footage_index()
        _subs = []
        if only_lines is None:
            cur.execute(_sub_sql.replace("{extra}", ""), (limit * (10 if _prio() else 6),))
        for r in (cur.fetchall() if only_lines is None else []):
            rk = _sub_rank(r.get("line_id"), r.get("machine_name"), r["is_ng"])
            if rk is not None:
                _subs.append((rk, r))
        # stable sort: rank first, the SQL's newest-first order within a rank
        _subs.sort(key=lambda x: x[0])
        for _rk, r in _subs:
            if not _sub_open(r):
                continue
            if not (r.get("nf2_camera_id") or "").strip():
                if nocam_taken >= nocam_budget:
                    continue
                nocam_taken += 1
            elif not _has_footage(_fidx_sub, r["nf2_camera_id"], r.get("ts_start"), r.get("ts_end")):
                _stats["nofootage_skip"] = _stats.get("nofootage_skip", 0) + 1
                continue
            r["kind"] = "sub"
            out.append(r)
            if len(out) >= limit:
                break
    # copy-mode sub rows (see above): on top of the round, newest first, not ranked against Seat Slider.
    # Outside the DB block on purpose: copy_cam_ok() may run ffprobe (first sight of a camera), and an
    # open transaction left idle that long is closed by the server (seen in test, 13:2x).
    _seen = {("sub", x.get("sub_plc_id"), x.get("cycle_seq"), bool(x.get("is_ng"))) for x in out}
    _added = 0
    for r in _copy_subs:
        if _added >= (COPY_LOOP_SUB_BATCH if only_lines is not None else COPY_BATCH):
            break
        if ("sub", r["sub_plc_id"], r["cycle_seq"], bool(r["is_ng"])) in _seen:
            continue
        if not (r.get("nf2_camera_id") or "").strip() or not copy_cam_ok(r["nf2_camera_id"]):
            continue
        if not _sub_open(r):
            continue
        if not _has_footage(_fidx_sub, r["nf2_camera_id"], r.get("ts_start"), r.get("ts_end")):
            continue
        r["kind"] = "sub"
        out.append(r)
        _added += 1

    out.extend(_late_offer(only_lines, LATE_PER_COPY_ROUND if only_lines is not None else LATE_PER_ROUND))
    _name_subs([r for r in out if r.get("kind") == "sub"])
    return out


def _pending_newest_main(limit: int):
    """The newest MAIN-LINE cycles — the Final-Inspection dot the operator opens
    from the Management / Supervisor dashboard.

    2026-09-16 — THE COVERAGE BUG.  `_pending_newest` (the fast lane whose whole
    purpose is "the dot an operator actually clicks") only ever queried
    mes_submachine_ct_log and tagged every row kind="sub".  Main-line cycles were
    therefore left to the slow backfill round, and the numbers showed it:
    measured over 10 minutes the archive wrote 1055 sub clips but only 45 main
    ones, against ~62 main cycles/min produced — roughly 7% coverage.  A 20-user
    emulator then found only 5% of video opens hitting a pre-rendered clip while
    77% were cut on demand at click time (4-10 s).  The fast lane was
    pre-rendering the wrong thing.  This adds the main line to it.
    """
    out = []
    with get_conn() as conn:
        cur = dict_cursor(conn)
        try:
            cur.execute("""
                SELECT l.id, l.db_table_name,
                       (SELECT NULLIF(TRIM(pc.nf2_camera_id), '')
                          FROM mes_plc_configs pc
                         WHERE pc.line_id = l.id
                           AND ((l.dashboard_plc_id IS NOT NULL
                                 AND pc.id = l.dashboard_plc_id)
                             OR (l.dashboard_plc_id IS NULL
                                 AND pc.parent_plc_id IS NULL))
                         ORDER BY (pc.parent_plc_id IS NULL) DESC
                         LIMIT 1) AS cam
                FROM mes_lines l
                WHERE l.is_active AND l.db_table_name IS NOT NULL
                  AND l.db_table_name <> ''
            """)
            lines = cur.fetchall()
        except Exception as exc:
            conn.rollback()
            print(f"[CLIP-ARCHIVE] newest-main scan skipped: {exc}")
            return out

        _fidx = _footage_index()
        _per_line = []
        for ln in lines:
            _cand = []
            cam = (ln.get("cam") or "").strip()
            if not cam:
                continue            # no camera bound → no footage to cut
            tbl = f'{ln["db_table_name"]}_ct_log'
            try:
                cur.execute(f"""
                    SELECT cycle_seq, record_date, ts, ct_value, shift_name,
                           COALESCE(is_ng, FALSE) AS is_ng
                      FROM {tbl}
                     WHERE ts > now() - interval '6 minutes'
                       AND ts < now() - interval '4 seconds'
                     ORDER BY ts DESC
                     LIMIT 4
                """)
                rows = cur.fetchall()
            except Exception:
                conn.rollback()     # line never provisioned a ct_log
                continue
            for r in rows:
                _st0, _p0 = _clip_state("line", ln["id"], r["record_date"], r["cycle_seq"], r["is_ng"],
                                        r.get("shift_name"), ln["id"], r.get("ts"), cache=True)
                _rc = None
                if _st0 == "done":
                    _rc = _ng_recut_path(r, _p0, rows)
                    if not _rc:
                        continue
                if _nf_blocked("line", ln["id"], r["cycle_seq"], r["is_ng"],
                               r["record_date"], r.get("shift_name"), r.get("ts")):
                    continue
                row = {"kind": "line", "line_id": ln["id"],
                       "cycle_seq": r["cycle_seq"],
                       "record_date": r["record_date"],
                       "is_ng": r["is_ng"],
                       "shift_name": r.get("shift_name"),
                       "nf2_camera_id": cam,
                       "own_ts": r.get("ts"), "_foreign": _st0 == "foreign"}
                if _rc:
                    row["_recut"] = _rc
                # Same window arithmetic as _pending()/routers/lines.py: the log
                # stores only the cycle END, so derive the start from ct_value,
                # and an Alarm clip runs on into the NEXT cycle.
                if r.get("ts"):
                    # Nearest later row (rows are newest-first; see _pending).
                    _nx = min((x["ts"] for x in rows
                               if x["ts"] and x["ts"] > r["ts"]), default=None)
                    _st, _end = main_clip_window(ln["id"], r["ts"], r["ct_value"],
                                                 r["is_ng"], _nx,
                                                 door_next_ok(rows, r["ts"]))
                    if not _main_row_ready(ln["id"], r, _nx, _end):
                        continue
                    row["ts_end"]   = _end
                    row["ts_start"] = _st
                    row["cyc_ts"], row["cyc_ct"] = r["ts"], r["ct_value"]
                if not _has_footage(_fidx, cam, row.get("ts_start"), row.get("ts_end")):
                    _stats["nofootage_skip"] = _stats.get("nofootage_skip", 0) + 1
                    continue
                _cand.append(row)
            _name_main(conn, cur, tbl, _cand)
            if _cand:
                _per_line.append(_cand)
    out.extend(_fair_merge(_per_line, limit))
    return out


def _pending_newest(limit: int):
    """The newest cycle on each machine — the dot an operator actually clicks.

    Kept OUT of the main round on purpose.  That round walks up to 120 older
    candidates and takes ~20 s, so a cycle that finished 15 s ago was still
    queued behind it when the operator clicked — measured 2-5 s on a dot that
    should have been ready.  This list is tiny (one per machine) and its own
    loop re-runs every couple of seconds, so a fresh clip is on disk within a
    few seconds of the cycle closing.

    Not filtered to over-target/Alarm: the newest dot is worth having whatever
    its cycle time was.

    2026-09-16 — MAIN LINE FIRST.  This lane used to fetch sub-machine rows only,
    so the Final-Inspection clip the dashboard actually opens was never in it.
    Main now gets the larger share of the budget and sub-machines fill the rest,
    so neither starves.
    """
    main_budget = max(1, int(limit * 0.6))
    out = _pending_newest_main(main_budget)
    if len(out) >= limit:
        return out
    with get_conn() as conn:
        cur = dict_cursor(conn)
        try:
            cur.execute(f"""
                SELECT DISTINCT ON (l.sub_plc_id)
                       l.sub_plc_id, l.cycle_seq, l.record_date,
                       COALESCE(l.is_ng, FALSE) AS is_ng,
                       l.ts_start, l.ts_end, l.shift_name, p.line_id, p.nf2_camera_id,
                       p.machine_name,
                       CASE WHEN COALESCE(l.is_ng, FALSE) THEN 0
                            WHEN p.ideal_cycle_time IS NOT NULL
                                 AND l.ct_seconds > p.ideal_cycle_time THEN 1
                            ELSE 2 END AS prio
                FROM mes_submachine_ct_log l
                JOIN mes_plc_configs p ON p.id = l.sub_plc_id
                WHERE l.ts_end > now() - interval '6 minutes'
                  AND l.ts_end < now() - interval '4 seconds'
                ORDER BY l.sub_plc_id, l.ts_end DESC
            """)
            rows = cur.fetchall()
        except Exception as exc:
            conn.rollback()
            print(f"[CLIP-ARCHIVE] newest scan skipped: {exc}")
            return out
    # Newest first.  This used to sort by cycle_seq ACROSS machines, which is
    # meaningless between machines and let the ones whose counters never reset
    # (29,000-43,000 on the SA-4WAY / Semi-Auto machines) take every slot.
    rows.sort(key=lambda r: r["ts_end"], reverse=True)
    ranked = []
    for r in rows:
        rk = _sub_rank(r.get("line_id"), r.get("machine_name"), r["is_ng"])
        if rk is not None:
            ranked.append((rk, r))
    ranked.sort(key=lambda x: x[0])        # stable: newest first within a rank
    rows = [r for _rk, r in ranked]
    _fidx_sub = _footage_index()
    for r in rows:
        if len(out) >= limit:
            break
        if (r.get("nf2_camera_id") or "").strip() and not _has_footage(
                _fidx_sub, r["nf2_camera_id"], r.get("ts_start"), r.get("ts_end")):
            _stats["nofootage_skip"] = _stats.get("nofootage_skip", 0) + 1
            continue
        if not _sub_open(r):
            continue
        r["kind"] = "sub"
        out.append(r)
    _name_subs([r for r in out if r.get("kind") == "sub"])
    return out


_http_inflight = 0
_http_guard = threading.Lock()


def _http_sem_try() -> bool:
    """Claim a slow-lane slot, or report that the lane is full."""
    global _http_inflight
    with _http_guard:
        if _http_inflight >= HTTP_PARALLEL:
            return False
        _http_inflight += 1
        return True


def _http_worker(row) -> None:
    """Run one slow row and free its slot.  Nobody waits on the result."""
    global _http_inflight
    try:
        if _fetch_and_store(row, allow_http=True):
            _stats["archived"] += 1
        else:
            _stats["failed"] += 1
    except Exception as exc:
        _stats["last_error"] = f"slow lane: {type(exc).__name__}: {exc}"
    finally:
        with _http_guard:
            _http_inflight -= 1


def _drain(pool, rows, workers: int, load_aware: bool = True, stop_at: Optional[float] = None,
           keep: Optional[dict] = None, copy_only: bool = False):
    """Push `rows` through `pool`, keeping `workers` renders in flight at all times.

    2026-08-12 — THE THROUGHPUT BUG.  Both loops used to run in lockstep:
    submit N, wait for ALL N to finish, submit the next N.  Clip cost is wildly
    uneven — one seeking near the live edge of a 1 GB .ts takes 12 s while its
    neighbours take 1 s — so every chunk ran at the speed of its slowest member
    and the other threads sat idle.  Measured: 8 configured workers, but only
    ~2 ffmpegs actually running and 40 of 64 cores idle, i.e. a quarter of the
    intended rate.  That, not CPU and not the encoder, is why coverage stalled.

    Here a slot is refilled the moment it frees, so the pool stays saturated and
    a slow clip costs one thread instead of all of them.
    """
    from concurrent.futures import wait, FIRST_COMPLETED

    ok = failed = 0
    it = iter(rows)
    inflight = set()
    feeding = True

    fut_row = {}

    def _feed(n: int) -> None:
        nonlocal feeding
        for _ in range(n):
            if not feeding:
                return
            try:
                _r = next(it)
                _f = pool.submit(_fetch_and_store, _r, False, copy_only)
                inflight.add(_f)
                fut_row[_f] = _r
            except StopIteration:
                feeding = False
                return

    _feed(workers)
    next_check = 0.0
    while inflight:
        # 2026-12-08 — copy loop: a round no longer waits on its stragglers (a re-encode across a segment
        # roll held a round 80 s in test).  COPY_ROUND_GRACE_S after stop_at they are handed to `keep`
        # (key -> (future, row)); the copy loop counts them later and leaves their rows out meanwhile.
        if stop_at is not None and feeding and time.time() >= stop_at:
            feeding = False
        if keep is not None and stop_at is not None and not feeding:
            _left_s = stop_at + COPY_ROUND_GRACE_S - time.time()
            if _left_s <= 0:
                for _f in inflight:
                    keep[_row_key(fut_row[_f])] = (_f, fut_row[_f])
                return ok, failed
            done, pending = wait(inflight, timeout=_left_s, return_when=FIRST_COMPLETED)
        elif stop_at is not None and feeding:
            # wake at stop_at even when every worker is busy on a slow clip
            done, pending = wait(inflight, timeout=max(0.05, stop_at - time.time()),
                                 return_when=FIRST_COMPLETED)
        else:
            done, pending = wait(inflight, return_when=FIRST_COMPLETED)
        inflight = set(pending)
        for fut in done:
            try:
                _res = fut.result()
                if _res:
                    ok += 1
                elif _res is None and copy_only:
                    pass                 # handed to the copy loop's slow lane
                else:
                    failed += 1
            except Exception:
                failed += 1
        # Re-check the load ceiling at most once a second.  The probe costs real
        # wall time, so running it per completion would throttle the feeder
        # itself — the very stall this function exists to remove.  On overshoot
        # stop feeding but let what is in flight finish, so nothing is wasted.
        if stop_at is not None and feeding and time.time() >= stop_at:
            feeding = False          # 2026-12-08 — copy loop round cap (COPY_ROUND_S); the rest comes back
        if load_aware and feeding and time.time() >= next_check:
            next_check = time.time() + 1.0
            try:
                if _idle_avg() < MIN_IDLE_CORES * 0.6:
                    feeding = False
            except Exception:
                pass
        _feed(len(done))
    return ok, failed


def _newest_loop():
    """Tight loop for the freshest clips.  Small batches, runs constantly."""
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=NEWEST_PARALLEL,
                              thread_name_prefix="clipnew")
    while True:
        try:
            if _idle_avg() < MIN_IDLE_CORES and _copy_zones() and not _copy_loop_active():
                # 2026-12-07 — box busy: copy-mode clips only (they need no CPU/GPU); every 3 s
                time.sleep(2)
                rows = [r for r in _pending_newest(NEWEST_PARALLEL * 3) if _is_copy_row(r)]
                if rows:
                    _drain(pool, rows, NEWEST_PARALLEL, load_aware=False)
            elif _idle_avg() >= MIN_IDLE_CORES:
                rows = _pending_newest(NEWEST_PARALLEL * 3)
                if rows and _copy_loop_active():              # copy rows belong to the copy loop
                    rows = [r for r in rows if not _is_copy_row(r)]
                if rows:
                    # This lane is the latency-critical one and its batch is
                    # small, so it feeds straight through without re-probing
                    # load mid-batch; the check above already gated it.
                    _drain(pool, rows, NEWEST_PARALLEL, load_aware=False)
        except Exception as exc:
            print(f"[CLIP-ARCHIVE] newest loop: {exc}")
        time.sleep(NEWEST_SLEEP)


def _needs_http(row) -> bool:
    """True when this row can only be done the slow way (via the clip endpoint).

    Main-line rows carry no camera or window — those are derived in the
    endpoint — and a handful of sub-machines have no camera binding, so they
    are resolved there by plc_ip.  Everything else is cut locally.
    """
    if not DIRECT_RENDER:
        return True
    return not ((row.get("nf2_camera_id") or "").strip() and row.get("ts_start"))


def _fetch_and_store(row, allow_http: bool = True, copy_only: bool = False):
    """Render one clip and save it.  Best-effort.

    2026-12-08 — copy_only (the copy loop): a clip that needs a re-encode goes to the copy loop's slow lane
    and this returns None (neither done nor failed).

    allow_http=False keeps a worker in the fast lane: a direct miss returns
    immediately instead of falling back to a ~20-90 s round trip.  That
    fallback is what made rounds take 130-152 s for work worth ~15 s — the
    handful of slow rows held every worker while ~97 finished clips waited on
    them.  The slow rows now run in their own pool (see _loop).
    """
    kind = row.get("kind", "sub")
    seq  = row["cycle_seq"]
    ng   = bool(row["is_ng"])
    owner = row["line_id"] if kind == "line" else row["sub_plc_id"]
    rd, sh, own_ts = row["record_date"], row.get("shift_name"), _row_ts(row)
    dest = clip_path(kind, owner, rd, seq, ng, sh, row.get("line_id"), row.get("clip_t") or None)
    recut = row.get("_recut")
    if recut:
        dest = recut                   # P3: the short Alarm clip is replaced in place (atomically)
        try:
            if os.path.getmtime(dest) >= _epoch(row.get("ts_end")) and os.path.getsize(dest) >= _MIN_BYTES:
                return True            # another lane already re-cut it
        except (OSError, TypeError):
            pass
        # A classic-name clip is matched to its part by its write time (_owned): when a later part with the
        # same number has already ended, a re-written file would pass to that part — keep the short clip.
        if not _T_TOK_RE.search(os.path.basename(dest)) and \
                _next_twin_db(kind, owner, rd, sh, seq, ng, own_ts) is not None:
            _RECUT_FAIL[dest] = (NG_RECUT_TRIES, time.time())
            return True
    else:
        # 2026-12-07 — the copy loop and the re-encode round can both pick a fresh copy-mode row; whichever
        # comes second finds the clip already written and stops here (no double work).
        try:
            if os.path.getsize(dest) >= _MIN_BYTES:
                return True
        except OSError:
            pass

    # Sub-machine clips are cut here, against the idle cores, so the CMS's
    # render queue stays free for the operator who is waiting on a click.
    # Main-line rows have no camera/window in this row, so they still go the
    # long way — but under _HTTP_SEM, which keeps that traffic to a trickle.
    if DIRECT_RENDER and (row.get("nf2_camera_id") or "").strip() and row.get("ts_start"):
        _row0 = dict(row) if copy_only else None
        # 2026-12-07 — door-close line: start after the previous part's door
        # opened (a long previous inspection no longer shows in this clip).
        if kind == "line" and not ng and row.get("cyc_ts"):
            row["ts_start"] = door_start(row["line_id"], row["nf2_camera_id"],
                                         row["cyc_ts"], row.get("cyc_ct"),
                                         row["ts_start"])
        _RENDER_NOTE.v = ""
        try:
            _direct_ok = _render_direct(str(row["nf2_camera_id"]).strip(),
                                        row.get("ts_start"), row.get("ts_end"), dest, copy_only=copy_only)
        except _NeedsReencode:
            _copy_slow_submit(_row0 or row)
            return None
        except _ShortRetry:
            _nf_mark(kind, owner, seq, ng, hard=False, rd=rd, shift=sh, ts=own_ts)
            return False
        if _direct_ok:
            if _is_copy_dest(dest):
                _copy_record(dest, _copy_kind(row))
            if recut:
                _RECUT_FAIL.pop(dest, None)
                _stats["ng_recut"] = _stats.get("ng_recut", 0) + 1
                print(f"[CLIP-ARCHIVE] Alarm run-on re-cut: {os.path.basename(dest)} "
                      f"{(_naive(row['ts_end']) - _naive(row['ts_start'])).total_seconds():.0f}s "
                      f"line {row.get('line_id')} {row.get('shift_name')}", flush=True)
            return True
        if recut:
            # the short clip stays; the route's HTTP cut would only hand back that same file
            f = _RECUT_FAIL.get(dest, (0, 0.0))
            _RECUT_FAIL[dest] = (f[0] + 1, time.time())
            if len(_RECUT_FAIL) > 5000:
                _RECUT_FAIL.clear()
            return False
        if (row.get("_late_id") and getattr(_RENDER_NOTE, "v", "") == "nopick"
                and (datetime.now() - _naive(own_ts)).total_seconds() > 3600):
            # 2026-12-24 — a backlog row whose window has no recording content: footage only ever goes
            # away, so it never comes back — out of the queue at once (was 8 tries).
            _late_drop(row)
        if not allow_http:
            # No overlapping .ts — usually the camera was down for that window.
            # Park briefly rather than pay for a round trip that would almost
            # certainly 404 too; if the file shows up, the retry will find it.
            _nf_mark(kind, owner, seq, ng, hard=False, rd=rd, shift=sh, ts=own_ts)
            return False
        # Fall through: the app path knows tricks this does not — the
        # multi-file stitch and the live-edge wait — so give it one chance.

    tmp = dest + f".part{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        # 2026-12-23 — name the exact row (date + shift + cycle end): with only cycle_seq the route took the
        # newest row of the last 2 days, i.e. another part's clip when the cycle_seq repeats.
        _q = f"?cycle_seq={seq}&ng={1 if ng else 0}&date={rd}"
        if sh:
            _q += f"&shift={requests.utils.quote(str(sh))}"
        if own_ts:
            _q += f"&ts={requests.utils.quote(_naive(own_ts).isoformat())}"
        if kind == "line":
            url = f"{SELF_BASE}/api/lines/{owner}/cycle-video{_q}"
        else:
            url = f"{SELF_BASE}/api/submachines/{owner}/cycle-video{_q}"
        _HTTP_SEM.acquire()
        try:
            r = requests.get(url, timeout=TIMEOUT, stream=True)
        finally:
            # Released as soon as the upstream has answered: the body is a
            # local read, and holding the slot through it would throttle the
            # archive without protecting anyone.
            _HTTP_SEM.release()
        try:
            if r.status_code != 200:
                # 404/416 = the camera has no footage for this window.  That is
                # a real answer, so park it: without this the same doomed rows
                # came back every round and crowded out ones that would have
                # succeeded.  Anything else (502/504/...) is the CMS having a
                # bad moment, so allow a few tries before parking.
                _nf_mark(kind, owner, seq, ng,
                         hard=r.status_code in (404, 416), rd=rd, shift=sh, ts=own_ts)
                return False
            n = 0
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(256 * 1024):
                    if chunk:
                        fh.write(chunk)
                        n += len(chunk)
        finally:
            r.close()
        if n < _MIN_BYTES:
            os.remove(tmp)
            # A 200 that is too small to be a clip means the same thing as a
            # 404 here — there was nothing to render.  Park it too, or it comes
            # straight back next round.
            _nf_mark(kind, owner, seq, ng, rd=rd, shift=sh, ts=own_ts)
            return False
        os.replace(tmp, dest)          # atomic: a reader never sees a half file
        return True
    except Exception as exc:
        _stats["last_error"] = f"{type(exc).__name__}: {exc}"
        # A timeout burns the full TIMEOUT seconds of a worker slot, so a row
        # that keeps timing out is the most expensive thing here — park it after
        # a few attempts rather than paying for it every round.
        _nf_mark(kind, owner, seq, ng, hard=False, rd=rd, shift=sh, ts=own_ts)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


_COPY_DB_LOCK = threading.Lock()


def _copy_db():
    import sqlite3
    c = sqlite3.connect(os.path.join(COPY_ROOT, "clip_index.sqlite"), timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS clips (path TEXT PRIMARY KEY, kind TEXT NOT NULL, saved REAL NOT NULL)")
    c.execute("CREATE INDEX IF NOT EXISTS clips_kind_saved ON clips(kind, saved)")
    return c


def _copy_kind(row) -> str:
    """ok / over / ng — the CMS's clip kinds, for the per-kind retention days."""
    if row.get("is_ng"):
        return "ng"
    try:
        if row.get("kind") == "line":
            ict = _line_info().get(int(row["line_id"]), ("", None))[1]
            if ict and row.get("cyc_ct") is not None and float(row["cyc_ct"]) > float(ict):
                return "over"
        elif row.get("prio") == 1:
            return "over"
    except Exception:
        pass
    return "ok"


# 2026-12-08 — one commit every few seconds instead of one per clip (each commit = journal + fsync on the
# busy sdd).  The index only drives the per-kind retention sweep; entries still in the buffer when the API
# stops are covered by the sweep's date-folder safety net.
_COPY_IDX_BUF: list = []
_COPY_IDX_BUF_LOCK = threading.Lock()
_COPY_IDX_AT = [time.time()]
COPY_IDX_FLUSH_S = 5.0


def _copy_idx_flush() -> None:
    with _COPY_IDX_BUF_LOCK:
        batch = _COPY_IDX_BUF[:]
        del _COPY_IDX_BUF[:]
        _COPY_IDX_AT[0] = time.time()
    if not batch:
        return
    try:
        with _COPY_DB_LOCK:
            c = _copy_db()
            try:
                c.executemany("INSERT OR REPLACE INTO clips VALUES (?,?,?)", batch)
                c.commit()
            finally:
                c.close()
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] copy index: {exc} ({len(batch)} entries not indexed)")


def _copy_record(path: str, kind: str) -> None:
    with _COPY_IDX_BUF_LOCK:
        _COPY_IDX_BUF.append((os.path.abspath(path), kind, time.time()))
        due = len(_COPY_IDX_BUF) >= 500 or time.time() - _COPY_IDX_AT[0] >= COPY_IDX_FLUSH_S
    if due:
        _copy_idx_flush()


def _copy_retention() -> dict:
    """Days per kind from the CMS setting (Admin -> Storage & Retention -> Clip retention by type)."""
    out = dict(COPY_RETAIN_DEFAULTS)
    try:
        import json as _json
        with open(CMS_VIDEO_CFG, encoding="utf-8") as fh:
            cr = (_json.load(fh) or {}).get("clip_retention") or {}
        for k in out:
            v = cr.get(k)
            if v is not None and 1 <= int(v) <= 365:
                out[k] = int(v)
    except Exception:
        pass
    return out


def _sweep_copy():
    """Delete copy-mode clips past their kind's days; then empty date folders older than the longest."""
    if not COPY_ROOT or not os.path.isdir(COPY_ROOT):
        return
    days = _copy_retention()
    now = time.time()
    gone = 0
    _copy_idx_flush()            # 2026-12-08 — index batched; write what is buffered first (outside the lock)
    try:
        with _COPY_DB_LOCK:
            c = _copy_db()
            try:
                for k, dd in days.items():
                    rows = c.execute("SELECT path FROM clips WHERE kind = ? AND saved < ? LIMIT 200000",
                                     (k, now - dd * 86400)).fetchall()
                    for (p,) in rows:
                        if not _is_copy_dest(p):
                            continue
                        try:
                            os.remove(p)
                            gone += 1
                        except FileNotFoundError:
                            pass
                        except OSError:
                            continue
                        c.execute("DELETE FROM clips WHERE path = ?", (p,))
                    c.commit()
                try:                     # P5: short-clip marks are read for 8 days; kept 10
                    c.execute("DELETE FROM short WHERE at < ?", (now - 10 * 86400,))
                    c.commit()
                except Exception:
                    pass                 # table not made yet (no short clip so far)
            finally:
                c.close()
        # safety net: a date folder older than the longest kind (e.g. clips the index never saw)
        keep_from = date.today() - timedelta(days=max(days.values()) + 1)
        for name in os.listdir(COPY_ROOT):
            pth = os.path.join(COPY_ROOT, name)
            try:
                d = datetime.strptime(name, "%Y-%m-%d").date()
            except ValueError:
                continue
            if os.path.isdir(pth) and d < keep_from:
                shutil.rmtree(pth, ignore_errors=True)
                print(f"[CLIP-ARCHIVE] copy retention: dropped {name}")
        if gone:
            print(f"[CLIP-ARCHIVE] copy retention {days}: deleted {gone} clip(s)", flush=True)
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] copy sweep failed: {exc}")


_BUSY_COPY_AT = [0.0]

# 2026-12-07 18:xx — SEPARATE COPY LOOP (operator: Seat Slider in copy mode today).  Copy clips used to be cut
# only at the start of each re-encode round, and a slow round (2 min on a busy box) made them wait, so the
# copy-mode lines reached ~65 % coverage.  This loop serves the copy-mode lines alone, every CLIP_COPY_LOOP_S (10 s),
# with its own small pool and a light query (_pending(only_lines=...)).  While it runs, the busy-box copy round
# and the fast lane leave copy rows to it; the normal re-encode round still cuts the copy rows it meets (older
# backlog), and _fetch_and_store skips a clip already written, so nothing is done twice.  No CPU / GPU gate.
COPY_LOOP_S = float(os.environ.get("CLIP_COPY_LOOP_S", "10") or 10)   # 18:5x: 10 s (a round ~1.7 s with Seat Slider)
COPY_PARALLEL = _int_env("CLIP_COPY_PARALLEL", 12, low=1)   # 19:5x: 6 kept ~48 % of Seat Slider (1.5 s a copy on a busy box)
COPY_LOOP_BATCH = _int_env("CLIP_COPY_LOOP_BATCH", 60, low=8)          # main-line rows per copy-loop round
COPY_LOOP_SUB_BATCH = _int_env("CLIP_COPY_LOOP_SUB_BATCH", 800, low=50)  # sub-machine rows per copy-loop round
# 2026-12-08 — THE COPY SUPPLY BUG.  The copy loop's SQL took the newest 800 rows (= the last ~2 min) and
# only then dropped the ones already clipped, so a cycle not reached within ~2 min was never seen again:
# 42 % coverage at full production (measured 8-Dec: newest 1.8 min 9 % clipped, 42 min 42 %).  The scan now
# covers the whole WINDOW_MIN (~18k rows, ~0.4 s) and keeps the newest COPY_LOOP_SUB_BATCH without a clip.
COPY_LOOP_SCAN = _int_env("CLIP_COPY_LOOP_SCAN", 30000, low=800)
# A round stops taking new rows after this long, so the next round starts again from the freshest cycles:
# a cycle < ~90 s old is still in the RAM cache (copy 0.2-0.4 s), a few minutes later it is read back from
# the busy recordings disk (0.7-7 s).  800-row rounds took ~4 min and left everything they reached late.
COPY_ROUND_S = float(os.environ.get("CLIP_COPY_ROUND_S", "20") or 20)
# 2026-12-08 v6.1 — the whole-window scan (~18k rows, 2.5-4.6 s of the API leader's time) runs every COPY_DEEP_S;
# the rounds between scan the newest COPY_LOOP_SCAN_FRESH rows (~4 min of production), which is all a caught-up
# loop needs.
COPY_LOOP_SCAN_FRESH = _int_env("CLIP_COPY_LOOP_SCAN_FRESH", 2000, low=200)
COPY_DEEP_S = float(os.environ.get("CLIP_COPY_DEEP_S", "60") or 60)
_COPY_DEEP_AT = [0.0]
COPY_ROUND_GRACE_S = 5.0     # then the round's stragglers finish in the background (_COPY_INFLIGHT)
_COPY_INFLIGHT: dict = {}


def _row_key(r) -> tuple:
    kind = r.get("kind", "sub")
    return (kind, r.get("line_id") if kind == "line" else r.get("sub_plc_id"), r.get("cycle_seq"),
            bool(r.get("is_ng")), str(r.get("shift_name") or ""), str(r.get("record_date") or ""),
            _t_tok(_row_ts(r)))      # 2026-12-23: two parts can share a cycle_seq


# 2026-12-08 — COPY LOOP SLOW LANE.  A copy-mode clip that cannot be copied (window across a 30-min segment
# roll ~2 %, copy off by > 1.5 s ~0.2 %) must be re-encoded; on a copy worker that held the slot for up to
# ~80 s (test) and starved the copies.  Those rows go to this small pool instead (normal path: copy, then
# re-encode under the shared CPU / GPU slots); the copy loop leaves their rows out while they wait here.
COPY_SLOW_PARALLEL = _int_env("CLIP_COPY_SLOW_PARALLEL", 2, low=1)
COPY_SLOW_MAX = 60                     # queued + running; beyond that a row is skipped for COPY_SKIP_S
COPY_SKIP_S = 120.0
_COPY_SLOW_KEYS: set = set()
_COPY_SLOW_LOCK = threading.Lock()
_COPY_SLOW_POOL = [None]
_COPY_SKIP: dict = {}


def _copy_slow_submit(row) -> None:
    k = _row_key(row)
    with _COPY_SLOW_LOCK:
        if k in _COPY_SLOW_KEYS:
            return
        if len(_COPY_SLOW_KEYS) >= COPY_SLOW_MAX:
            _COPY_SKIP[k] = time.time() + COPY_SKIP_S
            _stats["copy_slow_full"] = _stats.get("copy_slow_full", 0) + 1
            return
        _COPY_SLOW_KEYS.add(k)
        if _COPY_SLOW_POOL[0] is None:
            from concurrent.futures import ThreadPoolExecutor
            _COPY_SLOW_POOL[0] = ThreadPoolExecutor(max_workers=COPY_SLOW_PARALLEL,
                                                    thread_name_prefix="clipcopyslow")
        pool = _COPY_SLOW_POOL[0]

    def _run():
        try:
            good = bool(_fetch_and_store(row, False))
            _stats["archived" if good else "failed"] += 1
            _stats["copy_slow_ok" if good else "copy_slow_fail"] = \
                _stats.get("copy_slow_ok" if good else "copy_slow_fail", 0) + 1
        except Exception as exc:
            _stats["last_error"] = f"copy slow lane: {type(exc).__name__}: {exc}"
        finally:
            with _COPY_SLOW_LOCK:
                _COPY_SLOW_KEYS.discard(k)

    pool.submit(_run)


_COPY_LOOP_ON = [False]


def _copy_loop_active() -> bool:
    return _COPY_LOOP_ON[0] and bool(_copy_zones())


def _copy_loop():
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=COPY_PARALLEL, thread_name_prefix="clipcopy")
    _COPY_LOOP_ON[0] = True
    acc = {"rows": 0, "ok": 0, "fail": 0, "q_ms": 0.0, "rounds": 0, "left": 0}
    last_log = time.time()
    while True:
        t0 = time.time()
        try:
            cl = _copy_lines() if _copy_zones() else set()
            if cl:
                _deep = time.time() - _COPY_DEEP_AT[0] >= COPY_DEEP_S
                if _deep:
                    _COPY_DEEP_AT[0] = time.time()
                    acc["deep"] = acc.get("deep", 0) + 1
                rows = [r for r in _pending(COPY_LOOP_BATCH, only_lines=cl, deep=_deep) if _is_copy_row(r)]
                acc["q_ms"] += (time.time() - t0) * 1000
                acc["rounds"] += 1
                # stragglers of earlier rounds (see _drain keep=): count the finished ones, skip the rest
                for _k, (_f, _r) in list(_COPY_INFLIGHT.items()):
                    if _f.done():
                        del _COPY_INFLIGHT[_k]
                        try:
                            _good = bool(_f.result())
                        except Exception:
                            _good = False
                        _stats["archived" if _good else "failed"] += 1
                        acc["ok" if _good else "fail"] += 1
                        acc["rows"] += 1
                free = COPY_PARALLEL - len(_COPY_INFLIGHT)
                _now = time.time()
                for _k in [k for k, u in _COPY_SKIP.items() if u < _now]:
                    _COPY_SKIP.pop(_k, None)
                with _COPY_SLOW_LOCK:
                    _slow = set(_COPY_SLOW_KEYS)
                rows = [r for r in rows if (_rk := _row_key(r)) not in _COPY_INFLIGHT
                        and _rk not in _slow and _rk not in _COPY_SKIP]
                acc["late"] = max(acc.get("late", 0), len(_COPY_INFLIGHT))
                acc["slow"] = max(acc.get("slow", 0), len(_slow))
                if rows and free > 0:
                    # freshest first (cheap: still in the RAM cache), round capped at COPY_ROUND_S
                    rows.sort(key=lambda r: _naive(r.get("ts_end") or r.get("ts_start") or datetime.min),
                              reverse=True)
                    ok, failed = _drain(pool, rows, free, load_aware=False,
                                        stop_at=time.time() + COPY_ROUND_S, keep=_COPY_INFLIGHT,
                                        copy_only=True)
                    _stats["archived"] += ok
                    _stats["failed"] += failed
                    acc["rows"] += ok + failed; acc["ok"] += ok; acc["fail"] += failed
                    acc["left"] += max(0, len(rows) - ok - failed)
                    _COPY_BEHIND[0] = (len(rows) - ok - failed > 2
                                       or len(_COPY_INFLIGHT) >= COPY_PARALLEL)
                else:
                    _COPY_BEHIND[0] = len(_COPY_INFLIGHT) >= COPY_PARALLEL
            _stats["copy_loop_last"] = time.strftime("%H:%M:%S")
        except Exception as exc:
            _stats["last_error"] = f"copy loop: {type(exc).__name__}: {exc}"
            print(f"[CLIP-ARCHIVE] copy loop error: {exc}", flush=True)
        if time.time() - last_log >= 60:              # one summary line a minute, not one per round
            if acc["rounds"]:
                print(f"[CLIP-ARCHIVE] copy loop 60s: rounds={acc['rounds']} rows={acc['rows']} ok={acc['ok']} "
                      f"fail={acc['fail']} left={acc['left']} late={acc.get('late', 0)} slow={acc.get('slow', 0)} "
                      f"slow_ok={_stats.get('copy_slow_ok', 0)} slow_fail={_stats.get('copy_slow_fail', 0)} deep={acc.get('deep', 0)} "
                      f"avg query={acc['q_ms'] / acc['rounds']:.0f}ms "
                      f"copy={_stats.get('copy', 0)} gop={_stats.get('copy_gop', 0)} "
                      f"roll={_stats.get('copy_roll', 0)} fallback={_stats.get('copy_fallback', 0)} "
                      f"backlog={len(_LATE['q'])} backlog_offered={_LATE.get('offered', 0)} "
                      f"backlog_nofootage={_LATE.get('no_footage', 0)} "
                      f"disk_wait={_LATE.get('disk_wait', 0)}", flush=True)
            acc = {"rows": 0, "ok": 0, "fail": 0, "q_ms": 0.0, "rounds": 0, "left": 0}
            last_log = time.time()
        time.sleep(max(1.0, COPY_LOOP_S - (time.time() - t0)))


def _is_copy_row(row) -> bool:
    return bool((row.get("nf2_camera_id") or "").strip() and row.get("ts_start")
                and copy_line(row.get("line_id")) and copy_cam_ok(row.get("nf2_camera_id")))


def _sweep():
    """Drop whole date folders past the retention window."""
    try:
        keep_from = date.today() - timedelta(days=RETAIN_DAYS)
        for name in os.listdir(ARCHIVE_ROOT):
            p = os.path.join(ARCHIVE_ROOT, name)
            if not os.path.isdir(p):
                continue
            try:
                d = datetime.strptime(name, "%Y-%m-%d").date()
            except ValueError:
                continue               # not a date folder — leave it alone
            if d < keep_from:
                shutil.rmtree(p, ignore_errors=True)
                print(f"[CLIP-ARCHIVE] retention: dropped {name}")
    except FileNotFoundError:
        pass
    except Exception as exc:
        print(f"[CLIP-ARCHIVE] sweep failed: {exc}")


def _loop():
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="cliparch")
    # Separate pool for rows that must go through the clip endpoint, so their
    # latency never becomes the round's latency.
    http_pool = ThreadPoolExecutor(max_workers=HTTP_PARALLEL,
                                   thread_name_prefix="clipslow")
    last_sweep = 0.0
    while True:
        try:
            try:
                idle = _idle_avg()
            except Exception:
                idle = 999.0
            if idle < MIN_IDLE_CORES:
                _stats["skipped"] += 1
                _stats["last_run"] = f"{time.strftime('%H:%M:%S')} (idle {idle:.0f} cores, paused)"
                # 2026-12-07 — copy-mode clips cost ~0.2 core: they keep going on a busy box
                # (at most one such round every 5 s, so the scan query does not run every second).
                if _copy_zones() and not _copy_loop_active() and time.time() - _BUSY_COPY_AT[0] >= 5:
                    _BUSY_COPY_AT[0] = time.time()
                    crow = [r for r in _pending(BATCH) if _is_copy_row(r)]
                    if crow:
                        ok, failed = _drain(pool, crow, PARALLEL, load_aware=False)
                        _stats["archived"] += ok
                        _stats["failed"] += failed
                        print(f"[CLIP-ARCHIVE] copy round (box busy) rows={len(crow)} ok={ok} fail={failed} "
                              f"copy={_stats.get('copy', 0)} idle={idle:.0f}", flush=True)
                time.sleep(SLEEP_S)
                continue
            _t_q = time.time()
            rows = _pending(BATCH)
            _q_ms = (time.time() - _t_q) * 1000
            # copy-mode rows first and never load-gated (they need no CPU/GPU)
            crow = [r for r in rows if _is_copy_row(r)] if _copy_zones() else []
            if crow:
                _cok, _cfail = _drain(pool, crow, PARALLEL, load_aware=False)
                _stats["archived"] += _cok
                _stats["failed"] += _cfail
                _cids = {id(r) for r in crow}
                rows = [r for r in rows if id(r) not in _cids]

            # Slow rows leave the round here.  They are dispatched to their own
            # small pool and nobody waits for them, so one 90-second upstream
            # can no longer hold ~97 finished clips hostage.  Submitted only
            # while that pool has a free slot; anything skipped simply comes
            # back next round.
            slow = [r for r in rows if _needs_http(r)]
            rows = [r for r in rows if not _needs_http(r)]
            for r in slow:
                if not _http_sem_try():
                    break
                http_pool.submit(_http_worker, r)

            if rows:
                # Concurrent and still load-aware, but no longer in lockstep —
                # see _drain().  The ceiling is re-checked while the round runs,
                # so a busy box stops feeding instead of ploughing on.
                _t0 = time.time()
                ok, failed = _drain(pool, rows, PARALLEL)
                _stats["archived"] += ok
                _stats["failed"] += failed
                # One line per round.  Without it "the archive is slow" is a
                # guess: this says whether the round was short of CANDIDATES,
                # short of TIME, or just failing — three very different faults
                # that all look identical from the clip count alone.
                _el = time.time() - _t0
                print(f"[CLIP-ARCHIVE] round rows={len(rows)} ok={ok} fail={failed} "
                      f"in {_el:.1f}s ({ok / max(_el, .001) * 60:.0f}/min) "
                      f"query={_q_ms:.0f}ms parked={len(_NO_FOOTAGE)} "
                      f"cpu={_stats.get('cpu',0)} gpu={_stats.get('gpu',0)} copy={_stats.get('copy',0)} "
                      f"nofootage={_stats.get('nofootage_skip',0)} "
                      f"idle={_idle_avg():.0f}",
                      flush=True)
            _stats["last_run"] = time.strftime("%H:%M:%S")
            if time.time() - last_sweep > 3600:
                _sweep()
                _sweep_copy()
                last_sweep = time.time()
        except Exception as exc:
            _stats["last_error"] = f"{type(exc).__name__}: {exc}"
            print(f"[CLIP-ARCHIVE] loop error: {exc}")
        time.sleep(SLEEP_S)


def start() -> None:
    """Start the worker once.  Safe to call repeatedly."""
    global _started
    if not ENABLED or _started:
        return
    with _start_lock:
        if _started:
            return
        try:
            os.makedirs(ARCHIVE_ROOT, exist_ok=True)
        except Exception as exc:
            print(f"[CLIP-ARCHIVE] disabled — cannot create {ARCHIVE_ROOT}: {exc}")
            return
        threading.Thread(target=_idle_sampler, daemon=True, name="clip-idle").start()
        threading.Thread(target=_loop, daemon=True, name="clip-archive").start()
        threading.Thread(target=_newest_loop, daemon=True,
                         name="clip-archive-newest").start()
        if COPY_ROOT:
            if COPY_TMP_DIR:
                try:
                    os.makedirs(COPY_TMP_DIR, exist_ok=True)
                    for _n in os.listdir(COPY_TMP_DIR):
                        _p = os.path.join(COPY_TMP_DIR, _n)
                        if _n.startswith("c") and _n.endswith(".mp4") and os.path.isfile(_p):
                            os.remove(_p)
                except OSError as exc:
                    print(f"[CLIP-ARCHIVE] copy tmp {COPY_TMP_DIR}: {exc} (copies built on disk)")
            threading.Thread(target=_copy_loop, daemon=True, name="clip-archive-copy").start()
        _started = True
        print(f"[CLIP-ARCHIVE] copy mode: root={COPY_ROOT} zones file={COPY_ZONES_FILE} "
              f"zones={sorted(_copy_zones()) or 'none'} disk ok={_copy_disk_ok()} "
              f"min free={COPY_MIN_FREE_GB:.0f} GB retention={_copy_retention()} "
              f"copy loop every {COPY_LOOP_S:.0f}s x{COPY_PARALLEL} round<={COPY_ROUND_S:.0f}s "
              f"scan={COPY_LOOP_SCAN} tmp={COPY_TMP_DIR}", flush=True)
        print(f"[CLIP-ARCHIVE] on — root={ARCHIVE_ROOT} parallel={PARALLEL} "
              f"retain={RETAIN_DAYS}d window={WINDOW_MIN}min "
              f"cpu_lane={CPU_PARALLEL}x{CPU_THREADS}t min_idle={CPU_MIN_IDLE:.0f}")


def stats() -> dict:
    d = dict(_stats)
    d.update({"enabled": ENABLED, "root": ARCHIVE_ROOT,
              "retain_days": RETAIN_DAYS, "started": _started,
              "copy_root": COPY_ROOT, "copy_zones": sorted(_copy_zones()), "copy_disk_ok": _copy_disk_ok(),
              "copy_free_gb": round(_COPY_STATE.get("free_gb") or 0), "copy_why": _COPY_STATE.get("why"),
              "copy_retention_days": _copy_retention()})
    try:
        total = files = 0
        for dirpath, _, names in os.walk(ARCHIVE_ROOT):
            for n in names:
                if n.endswith(".mp4"):
                    files += 1
                    total += os.path.getsize(os.path.join(dirpath, n))
        d["files"] = files
        d["bytes"] = total
    except Exception:
        pass
    return d

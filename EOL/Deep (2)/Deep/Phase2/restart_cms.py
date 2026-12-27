#!/usr/bin/env python3
# ───────────────────────────────────────────────────────────────────────
# restart_cms.py — restart ONLY the CMS-API (:5555).
#
# The CMS-API is the parent of every camera-capture + clip-encoder ffmpeg.
# When the clip queue backs up (e.g. after repeated MES-API restarts wedge
# the EDGE-WEBHOOK queue), clips spill from the GPU (NVENC) lane to libx264
# (CPU) and pile up — 15-20 encoders at ~5 cores each peg the box and the
# whole system (dashboards, API) goes slow. Restarting the CMS-API kills the
# stuck encoders + its children and relaunches the pipeline clean (cameras
# come back, clips go back to NVENC).
#
#   Run:   python3 Phase2/restart_cms.py
# ───────────────────────────────────────────────────────────────────────
import os, re, time, signal, subprocess

PORT    = 5555
BACKEND = ("/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/"
           "D DRIVE/EOL/EOL/New folder (2)/New folder (2)/backend")
VENV_PY = os.path.join(BACKEND, ".venv-linux", "bin", "python")
SCRIPT  = "api_server.py"
LOG     = ("/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/"
           "D DRIVE/EOL/EOL/Deep (2)/Deep/logs/CMS-API.log")


def pid_on_port(port):
    try:
        out = subprocess.check_output(["ss", "-ltnp"], text=True)
        for line in out.splitlines():
            if f":{port} " in line and "pid=" in line:
                m = re.search(r"pid=(\d+)", line)
                if m:
                    return int(m.group(1))
    except Exception:
        pass
    return None


def children_of(pid):
    try:
        return [int(x) for x in subprocess.check_output(
            ["pgrep", "-P", str(pid)], text=True).split()]
    except Exception:
        return []


pid = pid_on_port(PORT)
env = dict(os.environ)
if pid:
    print(f"Found CMS-API pid {pid} on :{PORT}")
    # carry the running process's env (DB creds, RTSP settings, etc.)
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            for kv in f.read().split(b"\0"):
                if b"=" in kv:
                    k, v = kv.split(b"=", 1)
                    env[k.decode(errors="ignore")] = v.decode(errors="ignore")
        print("  carried env from running process")
    except Exception as e:
        print(f"  env carry skipped: {e}")
    # 2026-10-08 — a value given on the command line must WIN over the carried
    # one.  Before this, `TS_SEGMENT_MIN=30 python3 restart_cms.py` relaunched
    # with the running process's TS_SEGMENT_MIN=0 — silently.  Only these
    # recorder/clip settings are taken from the shell (same idea as
    # restart_api.py), so a stray shell variable cannot change DB creds etc.
    for _k, _v in os.environ.items():
        if _k.startswith(("TS_", "VIDEO_", "CAM_", "CLIP_")) and env.get(_k) != _v:
            env[_k] = _v
            print(f"  shell override: {_k}={_v}")

    kids = children_of(pid)
    # 2026-10-08 — stop recorders GRACEFULLY first.  SIGINT makes ffmpeg close
    # the RTSP session (TEARDOWN) and finish the file; SIGKILL drops the TCP
    # connection mid-stream, and these single-session cameras then keep a ghost
    # session (see the hung-camera notes).  Whatever is still alive after 10 s
    # is killed as before.
    print(f"  stopping {len(kids)} child ffmpeg (cameras + clip encoders) gracefully…")
    for c in kids:
        try: os.kill(c, signal.SIGINT)
        except Exception: pass
    for _ in range(20):
        time.sleep(0.5)
        if not [c for c in kids if os.path.exists(f"/proc/{c}")]:
            break
    _left = [c for c in kids if os.path.exists(f"/proc/{c}")]
    if _left:
        print(f"  {len(_left)} did not exit in 10 s — SIGKILL")
    for c in _left:
        try: os.kill(c, signal.SIGKILL)
        except Exception: pass
    try: os.kill(pid, signal.SIGTERM)
    except Exception: pass
    for _ in range(12):
        time.sleep(1)
        if pid_on_port(PORT) is None:
            break
    if pid_on_port(PORT) is not None:
        try: os.kill(pid, signal.SIGKILL); print("  SIGKILL CMS-API")
        except Exception: pass
    # sweep any leftover ffmpeg it orphaned
    time.sleep(2)
    for c in children_of(pid):
        try: os.kill(c, signal.SIGKILL)
        except Exception: pass

    # 2026-09-24 — SWEEP ORPHANED CAMERA RECORDERS TOO.
    # children_of() is `pgrep -P <cms pid>`: DIRECT children only.  A recorder
    # left behind by an EARLIER CMS generation has been reparented (ppid 1 /
    # systemd --user), so a restart never killed it — and because these cameras
    # allow ONE RTSP session, that stale ffmpeg keeps the camera hostage: the new
    # CMS cannot connect, the camera answers ping and refuses every TCP port, and
    # it reads exactly like a firmware hang.  That is what kept cameras "hung"
    # after a restart_cms on 24-Sep, while a full start_everything (which kills
    # every process) brought them straight back.  The CMS is going down anyway,
    # so every camera recorder must die with it, child or not.
    try:
        _out = subprocess.check_output(["ps", "-eo", "pid,args"], text=True)
        _orph = 0
        for _ln in _out.splitlines():
            _parts = _ln.strip().split(None, 1)
            if len(_parts) != 2 or not _parts[0].isdigit():
                continue
            _p, _args = int(_parts[0]), _parts[1]
            if "ffmpeg" not in _args or "rtsp://" not in _args:
                continue
            #  2026-10-12 -- not the CMS's: BinVision (Bin-Filling) records its
            #  own camera with -f segment too, and every CMS restart was
            #  SIGKILLing it (09:29:35 and 09:46:28): a cut-off segment and a
            #  few seconds of bin footage lost each time.
            if "/Bin-Filling/" in _args:
                continue
            if ("-f mpegts" not in _args and "-f segment" not in _args
                    and not _args.rstrip().endswith(".ts")):
                continue                      # not a continuous TS recorder
            try:
                os.kill(_p, signal.SIGKILL)
                _orph += 1
            except Exception:
                pass
        if _orph:
            print(f"  swept {_orph} camera recorder(s) — including any orphan "
                  f"holding a camera's single RTSP session")
    except Exception as _e:
        print(f"  recorder sweep skipped: {_e}")
else:
    print(f"No CMS-API on :{PORT} — launching fresh")

# Sweep ORPHANED libx264 clip encoders from a prior runaway. When the CMS was
# killed/restarted earlier, its clip ffmpeg children were reparented to
# `systemd --user` (not killed) and kept burning CPU — a CMS restart alone can't
# reach them because they are no longer its children. Kill any libx264 running
# >120s (a healthy clip finishes in seconds; RTSP camera captures don't use
# libx264, so this only hits stuck clip encoders).
# Kill ALL libx264 clip encoders (not just old ones): the CMS is being
# restarted so every in-flight clip dies anyway, and a clean slate (zero CPU
# encoders) lets the NVENC probe at startup run on a free CPU and PASS —
# otherwise 20+ libx264 contend with the probe, it times out, and the CMS caches
# libx264 for its whole life (the vicious cycle that kept the box pegged).
# RTSP camera captures do NOT use libx264, so this only hits clip encoders.
try:
    _out = subprocess.check_output(["ps", "-eo", "pid,args"], text=True)
    _n = 0
    for _ln in _out.splitlines():
        # 2026-10-12 — never the breakdown clipper's encoder (its own service,
        # not a CMS child; its output path always holds "_breakdown_video/").
        if "libx264" in _ln and "grep" not in _ln and "_breakdown_video/" not in _ln:
            _p = _ln.split(None, 1)
            if _p and _p[0].isdigit():
                try:
                    os.kill(int(_p[0]), signal.SIGKILL); _n += 1
                except Exception:
                    pass
    print(f"  swept {_n} libx264 clip encoder(s) — clean slate for the NVENC probe")
except Exception as _e:
    print(f"  libx264 sweep skipped: {_e}")
time.sleep(2)   # let the CPU settle so the startup NVENC probe passes

# 2026-09-12 — SAFE QUIET WINDOW (opt-in via CMS_QUIET_SECONDS).
# The plant cameras accept only ONE RTSP session on :554.  After we SIGKILL a
# recorder the camera keeps that (now dead) session until its own timeout; an
# immediate relaunch then hits "connection refused" and records NOTHING until it
# gives up and retries — the 70→35 camera storm.  Waiting quiet (no recorder
# running) lets every camera drop its ghost session before we reconnect, so the
# fresh recorders bind first try.  Default 0 keeps the old rapid behaviour;
# a safe restart runs with CMS_QUIET_SECONDS=90.
_quiet = int(os.environ.get("CMS_QUIET_SECONDS", "0") or 0)
if _quiet > 0:
    print(f"  quiet window: waiting {_quiet}s for single-session cameras to "
          f"release their RTSP sessions before reconnecting…", flush=True)
    time.sleep(_quiet)

# 2026-09-12 — clip render parallelism = 8.  History: 16 flooded the box when
# clips AND the ~18 live MAIN transcodes were BOTH on libx264 (load 68); capping
# to 4 helped then.  Now the live recorders run on NVENC (h264_nvenc, GPU) so the
# 64-core CPU sits 40-70% idle, and on-click clips render on libx264 there at
# ~1.5 s each even 6-concurrent (GPU is the contended lane now — 23 recorders keep
# NVENC ~87%).  At 4 slots the panels' ~2 clip-req/s queued behind slow renders =
# 30 s buffering; 8 slots on the free CPU drain the queue (8 × 1/1.5s ≈ 5 req/s
# throughput) without CPU saturation.  Raise further only if clicks still queue.
# 2026-09-16 — raised 8 → 24.  The 8 was tuned when on-click clips re-encoded on
# libx264 (~5 cores each).  They now serve as `-c copy` (recent windows, near-zero
# cost) or NVENC (GPU), and the CPU sits ~78% idle, so 8 was throttling throughput:
# under the plant's clip-request volume the 8-slot gate queued requests past the
# MES-API 15 s upstream timeout → 502 → panels retried → the retry storm piled up
# CMS threads until it wedged.  24 lets the gate drain the queue on the free CPU so
# requests finish well under 15 s, MES-API stops 502-ing, and the retry storm (the
# real thread-pileup driver) never starts.  Override with CLIP_RENDER_PARALLEL=N.
env["CLIP_RENDER_PARALLEL"] = os.environ.get("CLIP_RENDER_PARALLEL") or "24"
print(f"  set CLIP_RENDER_PARALLEL={env['CLIP_RENDER_PARALLEL']} — wider gate so clips finish under the 15s upstream timeout (no 502 retry-storm)")

# 2026-09-16 — DETERMINISTIC GPU FOR THE LIVE RECORDERS.  _pick_live_encoder()
# otherwise PROBES NVENC lazily on the first transcode-needed camera; if the box
# is loaded at that instant (e.g. right after a power-cut reboot, or while clips
# are draining) the probe times out and libx264 gets cached for the WHOLE process
# life — pinning ~19 live transcodes on the CPU (load ~46+) until someone
# restarts again.  That is the recurring "after a restart it goes to CPU and I
# have to fix it every time" problem.  NVENC is proven-good on this A2000 (the
# recorders + clip pipeline run on it), so force it here and skip the flaky probe.
# An invocation-time value still wins, so if the GPU/driver ever breaks you can
# recover with:  VIDEO_LIVE_ENCODER=libx264 python3 Phase2/restart_cms.py
env["VIDEO_LIVE_ENCODER"] = os.environ.get("VIDEO_LIVE_ENCODER") or env.get("VIDEO_LIVE_ENCODER") or "h264_nvenc"
print(f"  set VIDEO_LIVE_ENCODER={env['VIDEO_LIVE_ENCODER']} — recorders forced to GPU across restarts (no flaky probe)")

# 2026-12-01 — cap glibc's per-thread malloc pools.  On 64 cores the default is 512;
# the CMS's short-lived video threads filled 502 of them and kept ~25 GiB of freed
# memory (21 GiB RAM + 4 GiB swap).  8 pools keep the CMS to a few GiB.
env["MALLOC_ARENA_MAX"] = os.environ.get("MALLOC_ARENA_MAX") or env.get("MALLOC_ARENA_MAX") or "8"
print(f"  set MALLOC_ARENA_MAX={env['MALLOC_ARENA_MAX']} — caps per-thread memory pools")

# relaunch detached
logf = open(LOG, "ab")
# 2026-10-09 — never relaunch with the shell's default 1024 open-file limit
def _raise_nofile():
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = 65536 if hard == resource.RLIM_INFINITY else min(65536, hard)
    if soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
p = subprocess.Popen([VENV_PY, SCRIPT], cwd=BACKEND, env=env, preexec_fn=_raise_nofile,
                     stdout=logf, stderr=logf, stdin=subprocess.DEVNULL,
                     start_new_session=True)
print(f"Relaunched CMS-API pid {p.pid}")
print("Waiting for :5555 to come up…")
for _ in range(30):
    time.sleep(1)
    if pid_on_port(PORT) is not None:
        print("✓ CMS-API up on :5555 — cameras + clip pipeline restarting clean")
        break
else:
    print("⚠ :5555 not up yet — check logs/CMS-API.log")

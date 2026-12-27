# SWCT night study — pilot (set up 11-12-2026)

Purpose: time-study operator stations from the CMS recordings at night (04:00–08:00), when the CPU is free,
instead of live monitoring. Read-only on the recordings; CPU only (never the GPU); stops itself at 07:55.

Pilot stations (stations.json) — chosen for one operator in view, a PLC link and a process in the Seat Slider
SWCT sheet (Control_Board_Docs/9_swct.html):
- YJC-SS, YSD-SS, YFG-SS Seat Track (p3) — 2 cameras each (Rail Assy M/c 01 + 02, subs 55/56, 39/40, 66/67)
- YFG-SS and YCA-SS Upper Rail Greasing & Lock Mech (p1) — 1 camera each (subs 63, 49)
Sample: 11-12-2026 10:30–11:30 (A shift; 119–131 Seat Track parts per machine).

Files
- pose_run.py   pose (yolo11n-pose) for one camera + window -> pose/<date>/<key>.jsonl
- run_night.py  runs all cameras, WORKERS at a time, kills everything at STOP_AT
- logs/         night_<date>.log + one log per camera

Run: transient user timer `swct-night-pilot.timer`, 12-12-2026 04:00 (Nice 19, SCHED_IDLE, best-effort IO 7,
MemoryMax 8G, RuntimeMaxSec 4h, 4 workers x 2 threads ≈ 10 cores).
Cancel: systemctl --user stop swct-night-pilot.timer swct-night-pilot.service
Next (by day): set zones + step rules per station from the pose data, match to PLC cycle ends, check on video,
then a time-study report per station vs the SWCT sheet.

## Every night, all operator-view cameras (from 13-12-2026)

The pilot (run_night.py, stations.json) is kept as it was. The nightly rotation is separate:
- `cameras.json` — 86 cameras: the 89 operator-view cameras of the 09-12-2026 survey, minus the 3 with live SWCT
  (YNC-SS ST-1, ST-2, Final). Each has its line and PLC sub-machine ids. Rebuild with `make_cameras.py` after cameras
  change (reads mes_plc_configs, read-only).
- `run_rotation.py` — the night driver. Round 1 samples A shift 10:30–11:00, round 2 B shift 21:30–22:00, and so on.
  Sample day = the last working day still on disk (Sundays / holidays skipped by the plant's PLC part count). A camera
  runs only if its machines made parts in the window, and only if it can finish before 07:55. Done = a person in
  ≥ 20 % of the frames. Results: `pose/<date>/<key>_<HHMM>.jsonl` and one line per camera in `pose/index.jsonl`;
  progress in `state.json`; logs in `logs/rotation_<date>.log`. Dry run: `DRY=1 STOP_AT=23:59 <venv python> -I run_rotation.py`.
- About 18 cameras a night (6 at a time × 2 threads, Nice 19, SCHED_IDLE), so one round takes about 4–5 working nights.
- User units `swct-night.service` + `swct-night.timer` (04:00 daily, enabled, linger).
  Pause: `systemctl --user disable --now swct-night.timer`. Stop tonight's run: `systemctl --user stop swct-night.service`.
- Not done yet: zones and step rules per station, matching to PLC cycle ends, the time-study report vs the SWCT sheet.
  Cameras with 2–4 people in view need the operator picked out first.

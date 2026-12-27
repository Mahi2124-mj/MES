#!/bin/bash
# EMS daily consumption -> "Electric DB" utility.daily_consumption. Run by the user unit ems-daily.service (timer ems-daily, 08:40).
# By hand:  /home/server/ems_daily_run.sh            (missing days + last 3)
#           /home/server/ems_daily_run.sh --date 2026-12-18
#           /home/server/ems_daily_run.sh --all
# after a power cut the timer catches up at boot: wait up to 10 min for the data disk (eol_boot.sh mounts it)
for i in $(seq 60); do [ -d "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/ems_daily" ] && break; sleep 10; done
cd "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/ems_daily" || exit 1
exec "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/Deep (2)/Deep/Phase2/.venv-linux/bin/python" -u ems_daily_consumption.py "$@"

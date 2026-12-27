#!/bin/bash
# Robot Teach Log (Recliner) - started by the user unit teach-log.service. Read-only on the PLCs and on maintenance_db.
cd "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/teach_log"
exec "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/Deep (2)/Deep/Phase2/.venv-linux/bin/python" -u teach_logger.py

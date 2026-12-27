#!/usr/bin/env bash
# ============================================================
#   SYNC LOCAL DB  ->  .210   (run as the normal 'server' user — NO sudo)
#       ./sync_local_to_210.sh
#
#   The app now runs on THIS box's local PostgreSQL (127.0.0.1) — see
#   switch_to_local_db.sh.  .210 is the OFF-BOX BACKUP.  This script keeps
#   .210 current: whenever .210 is reachable it pushes a full copy of the
#   local energydb up to it.
#
#   2026-11-18 — the LOCAL dump is now taken on EVERY run, even when .210 is
#   off or refuses the login, so a backup always exists on this box.  The
#   copy to .210 is attempted after it and only logged if it fails.  Old local
#   dumps are NOT pruned (KEEP_DUMPS=0) until the operator sets a retention.
#   .210 password: put it alone in $HOME/.config/eol-backup/dst_pass (mode 600);
#   without that file the local password below is used for .210 as well.
#
#   Direction is LOCAL -> .210 (opposite of refresh_local_backup.sh, which
#   is .210 -> local and was only used during the initial cut-over).  Local
#   is a SUPERSET of .210 (it was seeded from .210 then kept collecting), so
#   overwriting .210 loses nothing.
#
#   Safety: the local dump is taken and size-checked BEFORE .210 is touched;
#   if the dump fails, .210 is left exactly as-is.
#
#   Schedule (user crontab, NO sudo) — every 30 min:
#     crontab -e
#     */30 * * * *  "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/Deep (2)/Deep/sync_local_to_210.sh" >/dev/null 2>&1
# ============================================================
set -uo pipefail

# 2026-07-28 — PREVENT OVERLAPPING RUNS.  Over the degraded WiFi-failover link a full
# dump+restore of the 1.8 GB energydb takes LONGER than the 30-min cron interval, so
# runs STACKED: several concurrent pg_dumps held ACCESS-SHARE locks on the LOCAL
# energydb and starved the collectors' schema-ensure (CREATE/ALTER needs ACCESS
# EXCLUSIVE) -> "canceling statement due to lock timeout" -> collectors crashed and
# stopped collecting.  Serialise with a non-blocking flock: a new cron tick SKIPS
# cleanly while a prior sync is still in progress, instead of piling on.
exec 9>"/tmp/sync_local_to_main.lock"
if ! flock -n 9; then
  echo "[$(date '+%F %T')] [SKIP] a previous sync is still running — exiting (no overlap)"
  exit 0
fi

SRC_HOST="127.0.0.1"          # local = source of truth now
DST_HOST="192.168.30.10"     # off-box backup
DB="energydb"
PGUSER="postgres"
export PGPASSWORD="tbdi@123"

BK_DIR="/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/database"
KEEP_DUMPS=0                  # 0 = keep every local dump (no pruning) — operator to set retention
LOG="$BK_DIR/sync_local_to_210.log"
mkdir -p "$BK_DIR"
log(){ echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

STAMP="$(date '+%Y%m%d_%H%M%S')"
DUMP="$BK_DIR/local_push_${STAMP}.dump"

log "=== sync start (local -> .210) ==="

# 0. .210 reachable?  Only decides whether to try the copy — the local dump always runs.
DST_PASS_FILE="$HOME/.config/eol-backup/dst_pass"
if [[ -s "$DST_PASS_FILE" ]]; then DST_PASS="$(head -n1 "$DST_PASS_FILE")"; else DST_PASS="$PGPASSWORD"; fi
REACH=0
if timeout 5 bash -c "</dev/tcp/$DST_HOST/5432" 2>/dev/null; then REACH=1; fi

# 1. dump LOCAL first (do NOT touch .210 until this succeeds) -----
log "[1/3] dumping local $DB -> $(basename "$DUMP")"
if ! pg_dump -h "$SRC_HOST" -U "$PGUSER" -Fc -d "$DB" -f "$DUMP" 2>>"$LOG"; then
  log "[FATAL] local pg_dump failed — .210 left untouched"; rm -f "$DUMP"; exit 1
fi
DSZ=$(stat -c %s "$DUMP" 2>/dev/null || echo 0)
if [[ "$DSZ" -lt 1000000 ]]; then
  log "[FATAL] local dump suspiciously small (${DSZ}B) — .210 left untouched"; rm -f "$DUMP"; exit 1
fi
log "      dump ok ($(du -h "$DUMP" | cut -f1))"

# 2. push into .210 (drop + recreate energydb, restore) -----------
PUSHED=0
if [[ $REACH -eq 0 ]]; then
  log "[2/3] .210 not reachable — copy skipped, local dump kept"
elif ! PGPASSWORD="$DST_PASS" PGCONNECT_TIMEOUT=10 psql -h "$DST_HOST" -U "$PGUSER" -d postgres -tAc "SELECT 1" >/dev/null 2>>"$LOG"; then
  log "[2/3] .210 refused the login — copy skipped, local dump kept"
else
  log "[2/3] restoring into $DST_HOST/$DB"
  PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -U "$PGUSER" -d postgres -v ON_ERROR_STOP=1 >>"$LOG" 2>&1 <<SQL
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
  WHERE datname='$DB' AND pid <> pg_backend_pid();
DROP DATABASE IF EXISTS $DB;
CREATE DATABASE $DB OWNER $PGUSER;
SQL
  if [[ $? -ne 0 ]]; then
    log "[WARN] could not recreate $DB on .210 — copy skipped, local dump kept"
  else
    PGPASSWORD="$DST_PASS" pg_restore --no-owner --no-privileges -h "$DST_HOST" -U "$PGUSER" -j 4 -d "$DB" "$DUMP" 2>>"$LOG"
    log "      restore rc=$?"
    PUSHED=1
  fi
fi

# 3. verify + prune ----------------------------------------------
if [[ $PUSHED -eq 1 ]]; then
  TBLS=$(PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -U "$PGUSER" -d "$DB" -tAc \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'" 2>/dev/null)
  log "[3/3] .210 backup now has ${TBLS:-?} tables"
fi
if (( KEEP_DUMPS > 0 )); then
  ls -1t "$BK_DIR"/local_push_*.dump 2>/dev/null | tail -n +$((KEEP_DUMPS+1)) | while read -r old; do
    log "      pruning old push dump: $(basename "$old")"; rm -f "$old"
  done
fi
# 2026-11-19 — dump retention, set in Admin Panel → Admin → DB Backup Retention
# (table mes_db_dump_retention).  OFF by default: dump_retention.py then only logs
# "off" and deletes nothing.  When ON it removes local_push dumps older than the
# set days (counted back from the latest dump's day); the newest 5 are always
# kept, at most 400 files per run, at idle disk priority.
PH2="$(cd "$(dirname "$0")" && pwd)/Phase2"
if [[ -x "$PH2/.venv-linux/bin/python" && -f "$PH2/dump_retention.py" ]]; then
  ( cd "$PH2" && ionice -c3 nice -n 10 timeout 900 .venv-linux/bin/python dump_retention.py run 2>&1 ) \
    | while IFS= read -r line; do log "$line"; done
  [[ ${PIPESTATUS[0]} -eq 0 ]] || log "[WARN] dump retention step failed — no dump deleted by it"
fi
log "=== sync done (local dump kept: $(basename "$DUMP")) ==="

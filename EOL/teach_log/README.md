# Robot Teach Log — Recliner (12-12-2026)

Who put a Recliner robot into teach mode. Page: **http://192.168.100.15:7495** (LAN).

## How it works
- Each robot cell's PLC counts every entry into teach mode (operator, 12-12-2026):
  - 1 station (OK/NG in D6001/D6002) → **D6003**
  - 2 stations, RC-01 (D6001–D6004 or D7001–D7004) → **D6005 / D7005**
  - The PLC resets it with **L110** at shift end (YMC: MES pulses L150).
- Each teach entry comes with a biometric punch on that machine's eSSL terminal (hard-wired to the PLC), never before it.
- `teach_logger.py` reads ONLY that register, every 3 s, on its own MC4E connection, and **never writes** to a PLC.
  - An increase, confirmed by a second read, is saved as a teach entry in `teach_log.db` (SQLite, this folder).
  - A drop is the L110 reset.
- Teaching person = the first punch on the SAME machine's terminal up to 5 min after the count (on 14-12-2026 the punch came 1–2 min after it). 30 s before is allowed only as slack for the 3-s read and the terminal clock.
  - Punches come from maintenance_db `essl_punch` (read-only).
  - Each terminal's clock offset is corrected (YSD_RC_02 is about 30 min behind).
  - Names come from the user list on the same terminal: the ID is the terminal's own number, so ID 1 on two terminals can be two people.
- Nothing in MES, its collectors or Maintenance_DX is changed.

## Files
- `machines.json` — machine, PLC IP, register, eSSL serial. Edit it, then `systemctl --user restart teach-log`.
- `teach_logger.py` — PLC readers, matching and the web page/API.
  - Settings via env: TEACH_PORT 7495, TEACH_POLL_S 3, TEACH_MATCH_BEFORE_S 30, TEACH_MATCH_AFTER_S 300.
- `page.html` — the page.
  - The day runs 08:30 → 08:30.
  - Shows teach entries with the person, punch time and gap.
  - Chips show the live count per machine.
- `teach-log.service` — the user unit: a copy is in `~/.config/systemd/user/`, it is enabled, and linger is on, so it comes back after a reboot. It runs `run.sh` through `/home/server/teach_log_run.sh`.
- API:
  - `/api/events?date=YYYY-MM-DD` (production date)
  - `/api/status`

## Commands

```bash
systemctl --user status teach-log
journalctl --user -u teach-log -f
systemctl --user disable --now teach-log
```

`disable --now` switches it off; nothing else depends on it.

## Limits
- A count that rises while the service is down is not logged; it restarts from the current value.
- A terminal that does not send its punches to the Maintenance server (:8892) gives "no punch received". On 12-12-2026 that was YRA_RC_01, YRA_RC_02 and YSD_RC_04.

# EMS daily consumption

Saves one row per production day (08:30 → 08:30 IST) to **`utility.daily_consumption`** in the Postgres database
**"Electric DB"** on 192.168.30.15. That is the database the Utility EMS on 192.168.30.14:5500 uses. Asked for on 21-12-2026.

| Columns | Meters (`utility.energy_meters.id`) |
|---|---|
| `total_kwh` | VCB-1 import + DG-1..3 + Solar 50 kW + Solar 360 kW − VCB-1 export (the EMS formula) |
| `vcb1..4_import_kwh`, `vcb1..4_export_kwh` | 51, 52, 53, 54 |
| `dg1..3_kwh`, `dg_total_kwh` | 38, 39, 40 |
| `solar_50kw_kwh`, `solar_360kw_kwh`, `solar_total_kwh` | 24, 25 |
| `mltp1..3_kwh`, `mltp_total_kwh` | 35, 36, 37 |
| `readings_min`, `bad_readings`, `note` | data quality for the day |

- Per meter, the job takes the `fwd_kwh` counter (export uses `rev_kwh`) from the first good reading at or after 08:30 to the first good reading at or after 08:30 the next day.
- Bad readings are skipped: a 0, a dip below the last good reading, or an impossible jump.
- The figures match the EMS page, except on days with a dip. There the EMS loses the real energy around the dip; this table keeps it.
- Days the EMS logged nothing for stay empty, with a note: 19-07, 24-07 to 03-08, 06-08, 04-09, 02-10 to 05-10-2026.

**Runs:** user timer `ems-daily.timer`, daily at 08:40. It also catches up at boot (Persistent).
- It runs `/home/server/ems_daily_run.sh` → `ems_daily_consumption.py`, with the MES venv and the MES DB login.
- Each run saves the days not saved yet, and re-saves the last 3 days.
- It reads `utility.line_ems_readings` only and writes only `utility.daily_consumption`.

```
/home/server/ems_daily_run.sh                    # missing days + last 3
/home/server/ems_daily_run.sh --date 2026-12-18  # one day
/home/server/ems_daily_run.sh --all              # every day from 16-06-2026
journalctl --user -u ems-daily -n 20             # last runs
```
Unit files: `ems-daily.service` and `ems-daily.timer` (copies in `~/.config/systemd/user/`).

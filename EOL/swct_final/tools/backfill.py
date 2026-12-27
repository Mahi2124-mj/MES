"""Store Final cycles timed offline (pose files from the recordings) into data/final.sqlite.

    python tools/backfill.py <until HH:MM:SS> pose1.jsonl [pose2.jsonl ...]

Pose files: one JSON per line {"t": epoch, "p": [{"b": box, "k": 17 keypoints}]} (same as the live pose log).
Only cycles that END before <until> (today) are written, so the live service keeps the newer ones. Read-only towards energydb.
"""
import datetime as dt, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import final_engine as E
import final_live as F
import psycopg2
from contextlib import closing

until = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(sys.argv[1])).timestamp()
fr = []
for fn in sys.argv[2:]:
    for ln in open(fn):
        r = json.loads(ln); fr.append((r["t"], r["p"]))
fr.sort(key=lambda x: x[0])
c = psycopg2.connect(**F.DB_CFG); c.set_session(readonly=True, autocommit=True)
cur = c.cursor()
cur.execute(f"SELECT ts, record_date, shift_name, ct_value, part_code FROM {F.PLC_TABLE} WHERE ts BETWEEN %s AND %s ORDER BY ts",
            (dt.datetime.fromtimestamp(fr[0][0] - 120), dt.datetime.fromtimestamp(fr[-1][0] + 120)))
plc = [(r[0].timestamp(), str(r[1]), r[2], r[3], r[4]) for r in cur.fetchall()]
ends = [p[0] for p in plc]
# split at gaps in the frames (separate pieces of video) so no loop spans missing video
pieces, cur_p = [], [fr[0]]
for a, b in zip(fr, fr[1:]):
    if b[0] - a[0] > 3:
        pieces.append(cur_p); cur_p = []
    cur_p.append(b)
pieces.append(cur_p)
n = 0
with closing(F.sdb()) as db:
    for pc in pieces:
        for l in F.time_loops(pc, ends):
            if l["n0"] >= until:
                continue
            ref = l.get("plc") or l["n0"]
            near = min(plc, key=lambda p: abs(p[0] - ref))
            rd, sh = (near[1], near[2]) if abs(near[0] - ref) < 60 else (F.prod_day(l["g0"]), None)
            if abs(near[0] - ref) < 60:
                l["part_code"] = near[4]
            db.execute("DELETE FROM loops WHERE g0 BETWEEN ? AND ?", (l["g0"] - 1.5, l["g0"] + 1.5))
            db.execute("INSERT INTO loops VALUES (?,?,?,?,?,?,?)", (l["g0"], l["n0"], rd, sh, l["complete"], json.dumps(l), dt.datetime.now().timestamp()))
            n += 1
    db.commit()
print(f"stored {n} cycles from {len(pieces)} video pieces ({len(fr)} frames)")

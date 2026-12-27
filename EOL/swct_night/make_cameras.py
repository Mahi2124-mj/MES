"""Builds cameras.json for the nightly SWCT study: every CMS camera that shows an operator work area (the 09-12-2026
survey, 89 cameras), minus the 3 that already have live SWCT (YNC-SS Seat Track ST-1 / ST-2 and Final).
Each camera gets its line and the PLC sub-machine ids of the machines it is bound to (mes_plc_configs, read-only), so
the night run can skip a camera whose line did not run in the sample window.
Run again after cameras are added or re-bound:  <Bin-Filling venv python> -I make_cameras.py"""
import os, re, json, ast
import psycopg2

D = os.path.dirname(os.path.abspath(__file__))
EOL = os.path.dirname(D)
SURVEY = os.path.join(EOL, "Camera_Frame_Check", "SWCT_Load_All_Machines_09-12-2026", "scripts", "survey_classified.json")
LIVE = {"cam_ball_guide_machine_04_1784269309", "cam_ball_guide_machine_05_1784269398", "cam_final_inspection_1784645338"}


def db_cfg():
    """The read-only login SWCT Live uses, taken from its source (no second copy of it here)."""
    cfg = {}
    for n in ast.parse(open(os.path.join(EOL, "swct_live", "swct_live.py")).read()).body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DB_CFG":
            cfg = eval(compile(ast.Expression(n.value), "cfg", "eval"), {"os": os, "int": int, "dict": dict})
    cfg.update(connect_timeout=5, application_name="swct_night (read-only)",
               options="-c default_transaction_read_only=on -c statement_timeout=20000")
    return cfg


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:28] or "cam"


def main():
    survey = [c for c in json.load(open(SURVEY)) if c.get("view") == "operator" and c["id"] not in LIVE]
    pilot = {c["cam"]: (c["key"], c["sub"]) for s in json.load(open(os.path.join(D, "stations.json")))["stations"]
             for c in s["cams"]}
    con = psycopg2.connect(**db_cfg())
    cur = con.cursor()
    cur.execute("select machine_no, id from mes_plc_configs where machine_no is not null")
    sub_of = {m.upper(): i for m, i in cur.fetchall()}
    cur.execute("select distinct line_name from mes_submachine_ct_log where ts_end > now() - interval '7 days'")
    known_lines = {r[0] for r in cur.fetchall() if r[0]}
    con.close()

    out, used = [], set()
    for c in survey:
        lines, subs = [], []
        for m in c.get("machines", []):
            line, _, mach = m.partition("/")
            line = line.strip().upper().replace("-", "_")
            if line and line not in lines:
                lines.append(line)
            mm = re.match(r"\s*([A-Z0-9]+(?:_[A-Z0-9]+)*_\d+)\b", mach.upper())
            if mm and mm.group(1) in sub_of and sub_of[mm.group(1)] not in subs:
                subs.append(sub_of[mm.group(1)])
        if c["id"] in pilot:
            key = pilot[c["id"]][0]
        else:
            key = f"{lines[0] if lines else 'NA'}-{slug(c.get('name', ''))}"
            k, i = key, 2
            while k in used:
                k, i = f"{key}-{i}", i + 1
            key = k
        used.add(key)
        out.append({"key": key, "cam": c["id"], "name": c.get("name", ""), "lines": lines,
                    "check_lines": [l for l in lines if l in known_lines], "subs": subs,
                    "machines": c.get("machines", []), "w": c.get("w"), "h": c.get("h"), "codec": c.get("codec"),
                    "crop": [0, 0, c.get("w") or 704, c.get("h") or 576], "pilot": c["id"] in pilot})
    out.sort(key=lambda r: (r["lines"][0] if r["lines"] else "ZZ", r["key"]))
    json.dump({"note": "Operator-view cameras for the nightly SWCT study (09-12-2026 survey), without the 3 live SWCT "
                       "cameras. Made by make_cameras.py.", "cameras": out},
              open(os.path.join(D, "cameras.json"), "w"), indent=1)
    print(len(out), "cameras;", sum(1 for r in out if r["subs"]), "with PLC subs;",
          sum(1 for r in out if not r["subs"] and r["check_lines"]), "line check only;",
          sum(1 for r in out if not r["subs"] and not r["check_lines"]), "no PLC check;",
          sum(1 for r in out if r["pilot"]), "pilot")


if __name__ == "__main__":
    main()

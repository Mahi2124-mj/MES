"""Red Bin Entry (16-Dec-2026): store the MES login of the Red Bin portal for MES-API.

Run it yourself in a terminal (the password is typed at a hidden prompt, never shown or logged):
    cd ".../Deep (2)/Deep/Phase2" && .venv-linux/bin/python set_redbin_entry_login.py
It signs in to the portal once to check the password, then writes .secrets/redbin_entry.json (0600).
MES-API reads the file on its next Red Bin call: no restart needed.
"""
import getpass
import json
import os
import sys

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, ".secrets", "redbin_entry.json")
RB_URL = os.environ.get("REDBIN_ENTRY_URL", "http://127.0.0.1:5760").rstrip("/")

user = input("Red Bin username for MES [mes.entry]: ").strip() or "mes.entry"
pw = getpass.getpass(f"Red Bin password of {user} (hidden): ")
if not pw:
    sys.exit("No password typed — nothing changed.")
try:
    r = httpx.post(RB_URL + "/api/auth/login", timeout=15, headers={"User-Agent": "MES Red Bin Entry (setup)"},
                   json={"username": user, "password": pw, "employeeName": "MES SETUP", "employeeCode": "SETUP", "workZoneId": "ALL"})
except httpx.HTTPError as e:
    sys.exit(f"Red Bin is not answering on {RB_URL}: {e.__class__.__name__} — nothing changed.")
if r.status_code != 200:
    try:
        msg = r.json().get("error")
    except Exception:
        msg = ""
    sys.exit(f"Red Bin refused the sign-in ({r.status_code} {msg or ''}) — nothing changed.")
role = (r.json() or {}).get("role")
os.makedirs(os.path.dirname(OUT), exist_ok=True)
tmp = OUT + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump({"username": user, "password": pw}, f)
os.replace(tmp, OUT)
os.chmod(OUT, 0o600)
print(f"OK — Red Bin accepted {user} (role {role}). Saved for MES-API; the Red Bin Entry page can save now.")

"""Reset a forgotten MES login password from the server.

Run it yourself in a terminal on the server, from this folder:
    .venv-linux/bin/python reset_admin_password.py            # the built-in admin
    .venv-linux/bin/python reset_admin_password.py 334        # any other login

The new password is typed twice and hidden; it is never shown on screen or written to a log.
Same effect as Admin Panel -> Users -> edit -> password: the login hash is replaced and the
Admin Panel's readable copy is updated.  Devices already logged in stay logged in.
An audit row PASSWORD_RESET is written (without the password).
"""
import getpass
import os
import sys

import bcrypt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from database import get_conn  # noqa: E402

user = sys.argv[1] if len(sys.argv) > 1 else "admin"
p1 = getpass.getpass(f"New password for '{user}': ")
p2 = getpass.getpass("Type it again: ")
if not p1:
    sys.exit("Empty password - nothing changed.")
if p1 != p2:
    sys.exit("The two entries are different - nothing changed.")
if len(p1.encode("utf-8")) > 72:
    sys.exit("Too long (over 72 bytes) - nothing changed.")

h = bcrypt.hashpw(p1.encode("utf-8")[:72], bcrypt.gensalt()).decode("utf-8")
with get_conn() as conn:
    cur = conn.cursor()
    cur.execute("UPDATE mes_admin SET password_hash = %s, password_plain = %s WHERE username = %s RETURNING id",
                (h, p1, user))
    row = cur.fetchone()
    if not row:
        sys.exit(f"No login named '{user}' - nothing changed.")
    cur.execute("""INSERT INTO mes_audit_log (action, entity_type, entity_id, details, user_id, username)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                ("PASSWORD_RESET", "user", row[0], "reset from the server (reset_admin_password.py)", row[0], user))

with get_conn() as conn:
    cur = conn.cursor()
    cur.execute("SELECT password_hash FROM mes_admin WHERE username = %s", (user,))
    ok = bcrypt.checkpw(p1.encode("utf-8")[:72], cur.fetchone()[0].encode("utf-8"))
print(f"Done: '{user}' can log in with the new password now." if ok else "Saved, but the check failed - tell Claude.")

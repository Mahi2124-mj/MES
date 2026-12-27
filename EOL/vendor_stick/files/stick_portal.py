#!/usr/bin/env python3
"""Vendor stick portal on 127.0.0.1:8090, behind nginx: PIN page, status and Wi-Fi setup.

nginx asks GET /stick/auth before every request: 204 = let it through, 401 = send the browser to /stick/login.
A PIN is set when /etc/vendor-stick/pin.hash exists (salted PBKDF2, never the PIN itself). With no PIN, all
requests pass and the MES login is the only gate.

    stick_portal.py                       run the portal
    stick_portal.py --set-pin             ask for a new PIN on the terminal
    stick_portal.py --set-pin-from FILE   take the PIN from the first line of FILE (setup.sh uses bootfs/pin.txt)
"""
import getpass
import hashlib
import hmac
import html
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ETC = os.environ.get("VS_ETC", "/etc/vendor-stick")
CONF = os.environ.get("VS_CONF", "/opt/vendor-stick/stick.conf")
PORT = int(os.environ.get("VS_PORT", "8090"))
COOKIE = "stick_s"
SESSION_S = 12 * 3600            # PIN asked again after 12 h
MAX_FAILS, LOCK_S = 5, 300       # 5 wrong PINs = locked for 5 min


def read_conf():
    out = {}
    try:
        with open(CONF, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.split("#", 1)[0].strip()
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        pass
    return out


CFG = read_conf()
TARGET = CFG.get("TARGET", "")


def etc_read(name):
    try:
        with open(os.path.join(ETC, name), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


SECRET = bytes.fromhex(etc_read("secret") or os.urandom(32).hex())


# ── PIN + session cookie ──
def hash_pin(pin, salt=None):
    salt = salt or os.urandom(16)
    return salt.hex() + ":" + hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 100_000).hex()


def pin_set():
    return ":" in etc_read("pin.hash")


def check_pin(pin):
    rec = etc_read("pin.hash")
    if ":" not in rec or not pin:
        return False
    salt, want = rec.split(":", 1)
    return hmac.compare_digest(hash_pin(pin, bytes.fromhex(salt)).split(":", 1)[1], want)


def make_token():
    exp = str(int(time.time()) + SESSION_S)
    return exp + "." + hmac.new(SECRET, exp.encode(), "sha256").hexdigest()


def token_ok(tok):
    exp, _, sig = (tok or "").partition(".")
    if not exp.isdigit() or int(exp) < time.time():
        return False
    return hmac.compare_digest(sig, hmac.new(SECRET, exp.encode(), "sha256").hexdigest())


def cookie_token(headers):
    for part in (headers.get("Cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return ""


FAILS = {}                       # ip -> (wrong count, locked until)
FAIL_LOCK = threading.Lock()


# ── status + Wi-Fi (nmcli, tailscale) ──
def run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


_status = {"t": 0.0, "v": {}}


def status():
    if time.time() - _status["t"] < 5:
        return _status["v"]
    rc, wifi = run(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", "wlan0"], 5)
    wifi = wifi.strip() if rc == 0 else ""
    rc, out = run(["tailscale", "status", "--json"], 5)
    try:
        link = json.loads(out).get("BackendState", "") if rc == 0 else ""
    except ValueError:
        link = ""
    try:
        urllib.request.urlopen("http://%s/" % TARGET, timeout=4).close()
        server = True
    except urllib.error.HTTPError:
        server = True                                  # it answered, so it is reachable
    except Exception:
        server = False
    v = {"wifi": wifi or "Not connected", "link": link or "Not running", "server": server,
         "at": time.strftime("%d-%m-%Y %H:%M:%S")}
    _status.update(t=time.time(), v=v)
    return v


def split_terse(line):
    """nmcli -t line -> fields (':' separates, '\\:' is a literal colon)."""
    out, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur += ch
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def scan():
    rc, out = run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "auto"], 20)
    nets = {}
    if rc == 0:
        for ln in out.splitlines():
            f = split_terse(ln)
            if len(f) >= 3 and f[0]:
                sig = int(f[1]) if f[1].isdigit() else 0
                if f[0] not in nets or sig > nets[f[0]][0]:
                    nets[f[0]] = (sig, f[2])
    return sorted(nets.items(), key=lambda kv: -kv[1][0])[:15]


def connect(ssid, password):
    cmd = ["nmcli", "--wait", "30", "device", "wifi", "connect", ssid, "ifname", "wlan0"]
    if password:
        cmd += ["password", password]
    rc, out = run(cmd, 45)
    _status["t"] = 0.0
    last = out.strip().splitlines()[-1] if out.strip() else ""
    return rc == 0, last


# ── pages ──
CSS = """body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;max-width:520px;margin:40px auto;padding:0 16px;
color:#1f2328;background:#fff;line-height:1.6}h1{font-size:20px;font-weight:600;margin:0 0 6px}h2{font-size:16px;
font-weight:600;margin:28px 0 8px}p{margin:6px 0}a{color:#0b5cad}input,select,button{font:inherit;padding:8px 10px;
border:1px solid #d0d7de;border-radius:6px;width:100%;box-sizing:border-box;margin:4px 0 10px;background:#fff;color:inherit}
button{background:#0b5cad;color:#fff;border:0;cursor:pointer}table{border-collapse:collapse;width:100%}
td{padding:6px 0;border-bottom:1px solid #eaeef2}td:last-child{text-align:right}.ok{color:#1a7f37}.bad{color:#c30010}
.msg{border-radius:6px;padding:8px 12px;margin:12px 0;background:#f6f8fa}.muted{color:#656d76;font-size:14px}
@media (prefers-color-scheme:dark){body{background:#0d1117;color:#e6edf3}input,select{background:#161b22;border-color:#30363d}
td{border-color:#21262d}.msg{background:#161b22}a{color:#58a6ff}.ok{color:#3fb950}.bad{color:#ff7b72}.muted{color:#8b949e}}"""


def shell(title, body):
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body>{body}</body></html>")


def page_login(err=""):
    e = f"<p class='msg bad'>{html.escape(err)}</p>" if err else ""
    return shell("Live access", f"""<h1>Live access</h1><p>Enter the PIN to open the live page.</p>{e}
<form method=post action=/stick/login><input name=pin type=password inputmode=numeric autocomplete=current-password
autofocus required aria-label=PIN><button>Open</button></form>""")


def page_status(nets, msg="", ok=True):
    s = status()
    yes = lambda good, text: f"<span class={'ok' if good else 'bad'}>{html.escape(text)}</span>"
    rows = (f"<tr><td>Wi-Fi (stick's internet)</td><td>{yes(s['wifi'] != 'Not connected', s['wifi'])}</td></tr>"
            f"<tr><td>Private link</td><td>{yes(s['link'] == 'Running', 'Connected' if s['link'] == 'Running' else s['link'])}</td></tr>"
            f"<tr><td>Plant server</td><td>{yes(s['server'], 'Reachable' if s['server'] else 'Not reachable')}</td></tr>")
    m = f"<p class='msg {'ok' if ok else 'bad'}'>{html.escape(msg)}</p>" if msg else ""
    opts = "".join(f"<option value='{html.escape(n, True)}'>{html.escape(n)} ({sig}%{', open' if not sec else ''})</option>"
                   for n, (sig, sec) in nets) or "<option value=''>No networks found</option>"
    lock = "<p><a href=/stick/logout>Lock (ask for the PIN again)</a></p>" if pin_set() else ""
    return shell("Stick settings", f"""<h1>Stick settings</h1><p><a href="/">Open the live page</a></p>{m}
<table>{rows}</table><p class=muted>Checked {s['at']}</p>
<h2>Connect the stick to Wi-Fi</h2>
<p class=muted>The stick uses Wi-Fi only for its own internet. Your laptop's connection is not changed.</p>
<form method=post action=/stick/wifi><select name=ssid aria-label='Wi-Fi network'>{opts}</select>
<input name=other placeholder='Or type a hidden network name' aria-label='Hidden network name'>
<input name=password type=password placeholder='Wi-Fi password (blank for open networks)' aria-label='Wi-Fi password'
autocomplete=off><button>Connect</button></form>{lock}""")


class Handler(BaseHTTPRequestHandler):
    server_version = "stick"

    def log_message(self, *args):          # no request log: keeps SD writes down and form values out of logs
        pass

    def client_ip(self):
        return self.headers.get("X-Real-IP") or self.client_address[0]

    def authed(self):
        return (not pin_set()) or token_ok(cookie_token(self.headers))

    def reply(self, code, body="", headers=()):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def go(self, to, headers=()):
        self.reply(303, "", (("Location", to),) + tuple(headers))

    def form(self):
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        raw = self.rfile.read(n).decode("utf-8", "replace")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/stick/auth":
            return self.reply(204 if self.authed() else 401)
        if path == "/stick/login":
            return self.go("/") if not pin_set() else self.reply(200, page_login())
        if path == "/stick/logout":
            return self.go("/stick/login", (("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"),))
        if path in ("/stick", "/stick/"):
            return self.reply(200, page_status(scan())) if self.authed() else self.go("/stick/login")
        return self.reply(404, shell("Not found", "<h1>Not found</h1><p><a href='/'>Open the live page</a></p>"))

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        f = self.form()
        if path == "/stick/login":
            ip = self.client_ip()
            with FAIL_LOCK:
                count, until = FAILS.get(ip, (0, 0.0))
            if until > time.time():
                return self.reply(429, page_login("Too many wrong PINs. Try again in 5 minutes."))
            if pin_set() and check_pin(f.get("pin", "").strip()):
                with FAIL_LOCK:
                    FAILS.pop(ip, None)
                cookie = f"{COOKIE}={make_token()}; Path=/; Max-Age={SESSION_S}; HttpOnly; SameSite=Lax"
                return self.go("/", (("Set-Cookie", cookie),))
            count += 1
            with FAIL_LOCK:
                FAILS[ip] = (0, time.time() + LOCK_S) if count >= MAX_FAILS else (count, 0.0)
            time.sleep(1)
            return self.reply(401, page_login("Wrong PIN."))
        if path == "/stick/wifi":
            if not self.authed():
                return self.go("/stick/login")
            ssid = (f.get("other") or f.get("ssid") or "").strip()
            if not ssid:
                return self.reply(400, page_status(scan(), "Choose a Wi-Fi network first.", False))
            ok, detail = connect(ssid, f.get("password", ""))
            msg = f"Connected to {ssid}." if ok else f"Could not connect to {ssid}. {detail}"
            return self.reply(200, page_status(scan(), msg, ok))
        return self.reply(404, "")


def save_pin(pin):
    pin = pin.strip()
    if len(pin) < 4:
        sys.exit("PIN must be at least 4 characters.")
    os.makedirs(ETC, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(ETC, "pin.hash"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(hash_pin(pin))
    print("PIN saved.")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--set-pin-from"] and len(sys.argv) == 3:
        with open(sys.argv[2], encoding="utf-8-sig") as fh:
            save_pin((fh.read().strip().splitlines() or [""])[0])
    elif sys.argv[1:] == ["--set-pin"]:
        a, b = getpass.getpass("New PIN: "), getpass.getpass("Again: ")
        save_pin(a) if a == b else sys.exit("The two PINs do not match.")
    else:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

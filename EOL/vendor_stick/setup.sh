#!/bin/bash
# Vendor stick: one-time setup. Runs ON the Raspberry Pi as root (install_from_server.sh calls it). Safe to re-run.
# Reads optional files the operator put on the SD card's boot drive: pin.txt, tailscale-authkey.txt (both deleted after use).
set -euo pipefail
SRC=$(cd "$(dirname "$0")" && pwd)
. "$SRC/stick.conf"
USB_NET=${USB_IP%.*}
BOOT=/boot/firmware
[ -f "$BOOT/config.txt" ] || BOOT=/boot
OPT=/opt/vendor-stick
say() { echo "[stick] $*"; }
[ "$(id -u)" -eq 0 ] || { echo "Run as root (sudo)."; exit 1; }

say "1/9 packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q nginx dnsmasq nftables curl python3 >/dev/null
if ! command -v tailscale >/dev/null; then
  . /etc/os-release
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/${VERSION_CODENAME}.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/${VERSION_CODENAME}.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -q
  apt-get install -y -q tailscale >/dev/null
fi

say "2/9 files"
install -d -m 755 "$OPT" "$OPT/www"
install -m 644 "$SRC/stick.conf" "$OPT/stick.conf"
install -m 755 "$SRC/files/usb-gadget.sh" "$SRC/files/stick-led.sh" "$OPT/"
install -m 644 "$SRC/files/stick_portal.py" "$OPT/"
install -m 644 "$SRC/files/offline.html" "$OPT/www/stick-offline.html"
install -m 644 "$SRC"/files/vendor-stick-*.service /etc/systemd/system/

say "3/9 USB network mode (the laptop sees a network card, no driver install)"
if ! grep -q '^# vendor-stick' "$BOOT/config.txt"; then
  printf '\n[all]\n# vendor-stick\ndtoverlay=dwc2,dr_mode=peripheral\ndtoverlay=disable-bt\n' >> "$BOOT/config.txt"
fi
echo libcomposite > /etc/modules-load.d/vendor-stick.conf
mkdir -p /etc/NetworkManager/conf.d
printf '[keyfile]\nunmanaged-devices=interface-name:usb0\n' > /etc/NetworkManager/conf.d/vendor-stick-usb0.conf
printf 'net.ipv4.ip_nonlocal_bind=1\nnet.ipv4.ip_forward=0\nnet.ipv6.conf.all.forwarding=0\n' > /etc/sysctl.d/90-vendor-stick.conf
sysctl -q -p /etc/sysctl.d/90-vendor-stick.conf

say "4/9 address for the laptop (no gateway, no DNS: the laptop's own internet is untouched)"
cat > /etc/dnsmasq.d/vendor-stick.conf <<EOF
port=0
interface=usb0
bind-dynamic
dhcp-authoritative
dhcp-range=${USB_NET}.10,${USB_NET}.40,255.255.255.0,12h
dhcp-option=3
dhcp-option=6
EOF

say "5/9 web front: PIN, then only $TARGET"
sed -e "s#@TARGET@#${TARGET}#g" -e "s#@USB_IP@#${USB_IP}#g" -e "s#@USB_NET@#${USB_NET}#g" \
    "$SRC/files/nginx-site.conf" > /etc/nginx/sites-available/vendor-stick
ln -sf /etc/nginx/sites-available/vendor-stick /etc/nginx/sites-enabled/vendor-stick
rm -f /etc/nginx/sites-enabled/default
install -d -m 700 /etc/vendor-stick
[ -s /etc/vendor-stick/secret ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > /etc/vendor-stick/secret
chmod 600 /etc/vendor-stick/secret
if [ -s "$BOOT/pin.txt" ]; then
  python3 "$OPT/stick_portal.py" --set-pin-from "$BOOT/pin.txt"
  shred -u "$BOOT/pin.txt" 2>/dev/null || rm -f "$BOOT/pin.txt"
fi
if [ -s /etc/vendor-stick/pin.hash ]; then say "PIN is set"; else say "NOTE: no PIN set; the MES login is the only gate"; fi
systemctl stop nginx 2>/dev/null || true   # Debian starts it on *:80 at install; the test below binds @USB_IP:80
nginx -t -q

say "6/9 firewall (only the USB side can open the page; nothing is routed)"
install -m 644 "$SRC/files/nftables.conf" /etc/nftables.conf
nft -c -f /etc/nftables.conf

say "7/9 SSH keys only, logs in RAM (fewer SD writes)"
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n' > /etc/ssh/sshd_config.d/90-vendor-stick.conf
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=20M\n' > /etc/systemd/journald.conf.d/90-vendor-stick.conf

say "8/9 services"
systemctl daemon-reload
systemctl enable -q vendor-stick-gadget vendor-stick-portal vendor-stick-led nginx dnsmasq nftables tailscaled
systemctl enable -q --now tailscaled

say "9/9 Tailscale (private link to the plant server)"
TS=(--hostname="$STICK_NAME" --advertise-tags="$TS_TAG" --accept-dns=false --accept-routes=false --reset)
if [ "$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("BackendState",""))' 2>/dev/null)" = "Running" ]; then
  say "already on Tailscale"
elif [ -s "$BOOT/tailscale-authkey.txt" ]; then
  tailscale up "${TS[@]}" --auth-key="file:$BOOT/tailscale-authkey.txt"
  shred -u "$BOOT/tailscale-authkey.txt" 2>/dev/null || rm -f "$BOOT/tailscale-authkey.txt"
else
  say ">>> Open the login link below in a browser and approve the stick (waits up to 15 min) <<<"
  tailscale up "${TS[@]}" --timeout=15m
fi
tailscale set --auto-update=true 2>/dev/null || true
if curl -s -o /dev/null -m 8 "http://$TARGET/"; then
  say "plant server $TARGET reachable: OK"
else
  say "WARNING: $TARGET not reachable yet (server logged in to Tailscale? access rule saved?)"
fi

# The stick no longer announces itself on the Wi-Fi it joins
systemctl disable -q --now avahi-daemon.socket avahi-daemon 2>/dev/null || true
systemctl disable -q hciuart bluetooth 2>/dev/null || true

say "Done. Rebooting in 5 s. Then plug it into a laptop and open http://$USB_IP"
systemd-run --quiet --on-active=5s /bin/systemctl reboot

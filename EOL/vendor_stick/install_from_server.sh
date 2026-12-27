#!/bin/bash
# Copy the kit to the stick and run setup.sh there (from this server, over SSH with the kit's own key).
#   bash install_from_server.sh                    first time: the stick is on the office Wi-Fi as vendor-stick-1.local
#   bash install_from_server.sh vendor-stick-1     later: over Tailscale (or give its IP)
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
HOST=${1:-vendor-stick-1.local}
KEY="$HERE/keys/stick_admin"
[ -f "$KEY" ] || { echo "Missing $KEY"; exit 1; }
SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new
     -o UserKnownHostsFile="$HERE/keys/known_hosts" -o ConnectTimeout=10 -o ServerAliveInterval=15)

echo "[install] copying kit to stick@$HOST"
"${SSH[@]}" "stick@$HOST" 'rm -rf /tmp/vendor_stick && mkdir -p /tmp/vendor_stick'
tar -C "$HERE" -cf - stick.conf setup.sh files | "${SSH[@]}" "stick@$HOST" 'tar -C /tmp/vendor_stick -xf -'
echo "[install] running setup on the stick"
"${SSH[@]}" "stick@$HOST" 'sudo bash /tmp/vendor_stick/setup.sh'

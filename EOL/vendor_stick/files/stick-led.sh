#!/bin/bash
# Vendor stick light: steady = plant server reachable, blinking = no connection (check Wi-Fi at http://USB_IP/stick/).
. /opt/vendor-stick/stick.conf
LED=/sys/class/leds/ACT
[ -d "$LED" ] || LED=/sys/class/leds/led0
set_led() {
  [ -w "$LED/trigger" ] || return 0
  grep -q "\[$1\]" "$LED/trigger" || echo "$1" > "$LED/trigger"
}
while :; do
  if curl -s -o /dev/null -m 6 "http://$TARGET/"; then set_led default-on; else set_led heartbeat; fi
  sleep 10
done

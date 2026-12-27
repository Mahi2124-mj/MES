#!/bin/bash
# Vendor stick: show up on the laptop as a USB network card (RNDIS; Windows and Linux have the driver built in).
# Usage: usb-gadget.sh start|stop. The laptop gets its address from dnsmasq; the stick side is $USB_IP.
set -euo pipefail
. /opt/vendor-stick/stick.conf
G=/sys/kernel/config/usb_gadget/vstick

if [ "${1:-start}" = "stop" ]; then
  [ -d "$G" ] || exit 0
  echo "" > "$G/UDC" 2>/dev/null || true
  rm -f "$G/os_desc/c.1" "$G/configs/c.1/rndis.usb0"
  rmdir "$G/configs/c.1/strings/0x409" "$G/configs/c.1" "$G/functions/rndis.usb0" "$G/strings/0x409" "$G" 2>/dev/null || true
  exit 0
fi

modprobe libcomposite
if [ ! -d "$G" ]; then
  SER=$( (tr -d '\0' </proc/device-tree/serial-number 2>/dev/null || cat /etc/machine-id) | tr -d ' \n')
  H=$(printf '%s' "$SER" | md5sum)
  mac() { echo "$1:${H:0:2}:${H:2:2}:${H:4:2}:${H:6:2}:${H:8:2}"; }   # fixed per stick, so Windows keeps one network
  mkdir -p "$G"
  cd "$G"
  echo 0x1d6b > idVendor          # Linux Foundation
  echo 0x0104 > idProduct         # composite gadget
  echo 0x0100 > bcdDevice
  echo 0x0200 > bcdUSB
  echo 0xEF > bDeviceClass
  echo 0x02 > bDeviceSubClass
  echo 0x01 > bDeviceProtocol
  mkdir -p strings/0x409
  echo "$SER" > strings/0x409/serialnumber
  echo "Plant" > strings/0x409/manufacturer
  echo "Live access stick" > strings/0x409/product
  mkdir -p configs/c.1/strings/0x409
  echo "RNDIS network" > configs/c.1/strings/0x409/configuration
  echo 250 > configs/c.1/MaxPower   # x2 mA = 500 mA
  # Microsoft OS descriptors: Windows picks its built-in RNDIS driver by itself (no driver install)
  echo 1 > os_desc/use
  echo 0xcd > os_desc/b_vendor_code
  echo MSFT100 > os_desc/qw_sign
  mkdir -p functions/rndis.usb0
  mac 02 > functions/rndis.usb0/dev_addr
  mac 06 > functions/rndis.usb0/host_addr
  echo RNDIS > functions/rndis.usb0/os_desc/interface.rndis/compatible_id
  echo 5162001 > functions/rndis.usb0/os_desc/interface.rndis/sub_compatible_id
  ln -s functions/rndis.usb0 configs/c.1/
  ln -s configs/c.1 os_desc/
fi
[ -n "$(cat "$G/UDC")" ] || ls /sys/class/udc | head -n1 > "$G/UDC"

for _ in $(seq 1 20); do [ -e /sys/class/net/usb0 ] && break; sleep 0.5; done
ip addr replace "$USB_IP/24" dev usb0
ip link set usb0 up

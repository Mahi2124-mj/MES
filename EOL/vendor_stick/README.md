# Vendor stick: live MES on a vendor's laptop

A Raspberry Pi Zero 2 W built into a USB stick. The vendor plugs it into a laptop, opens
`http://10.55.0.1`, enters the PIN and sees the live MES. No domain, no hosting and nothing
installed on their laptop.

```
vendor laptop ──USB──▶ stick ──Wi-Fi / internet──▶ Tailscale (private, encrypted) ──▶ plant server :5656 (MES)
```

## Security

| Layer | What it does |
|---|---|
| Tailscale access rule | The stick can reach **only** the MES port on the plant server. Nothing else on the plant network. |
| Stick firewall | Only the laptop on the USB cable can open the page. Nothing on the vendor's Wi-Fi can reach the stick, and nothing is routed through it. |
| PIN | Asked once every 12 hours. 5 wrong PINs lock it for 5 minutes. Stored as a salted hash, never as the PIN itself. |
| MES login | The vendor's own view-only MES account. |
| Kill switch | Tailscale admin page > Machines > `vendor-stick-1` > **Remove**. The stick is dead at once. |

The stick stores no plant data. The vendor's own internet stays untouched (the stick gives the
laptop no gateway and no DNS).

## Parts (about ₹3,000)

- Raspberry Pi Zero 2 W
- USB dongle board with case for Pi Zero; check that it lists "Zero 2 W"
- 32 GB microSD card
- Optional: pocket 4G hotspot with a data SIM, so the stick doesn't need the vendor's Wi-Fi

## Steps

### A. Once, on the plant side (operator)

1. Log the server back in to Tailscale (it was removed from the tailnet on 08-12-2026 at 09:59):
   ```bash
   sudo tailscale login
   ```
   Then, in the Tailscale admin page, turn on **Disable key expiry** for the server. Check its
   100.x address: if it is no longer 100.121.68.19, update `TARGET` in `stick.conf` and the
   address in `tailscale-policy-snippet.hujson`.
2. Tailscale admin > **Access controls**: show the current policy to Claude, who will merge in
   `tailscale-policy-snippet.hujson`. Don't paste the snippet over the whole policy.
3. MES: create a view-only account for the vendor.

### B. Prepare the SD card (operator, any PC, 10 min)

1. Install **Raspberry Pi Imager**. Choose device *Raspberry Pi Zero 2 W*, OS *Raspberry Pi OS Lite (64-bit)*, and the SD card.
2. **Edit settings**:
   - Hostname `vendor-stick-1`
   - Username `stick`, with a password of your choice (keep it safe; it isn't needed day to day)
   - Wi-Fi: the office Wi-Fi, so the stick has internet for the install
   - Time zone Asia/Kolkata
   - Services: enable SSH > **Allow public-key authentication only** > paste the line from `keys/stick_admin.pub`
3. Write the card. When it finishes, open the SD card's **bootfs** drive and create `pin.txt`
   containing the vendor PIN (4–8 digits). The stick turns it into a hash and deletes the file.

### C. Install (Claude, from the server, about 10 min)

Put the card in the Pi, power it from any phone charger, wait 3 minutes, then run:

```bash
bash vendor_stick/install_from_server.sh
```

It prints a Tailscale login link. Open it and approve the stick. The stick then reboots.

### D. Test, then hand over

1. Plug the stick into a Windows laptop and wait about 40 seconds.
2. Open `http://10.55.0.1`, enter the PIN, log in to MES.
3. **Light:** steady = connected. Blinking = no internet. Then open `http://10.55.0.1/stick/`
   and connect the stick to the vendor's Wi-Fi or a phone hotspot.

## Limits

- Windows and Linux laptops only. macOS doesn't have the USB network driver this uses.
- A company PC that blocks new USB devices won't work. Test once on the vendor's laptop.
- The laptop's USB port must give about 0.5 A (almost all do).
- Live data depends on the plant server's internet link.

## Changing things later

- **What the stick opens:** edit `stick.conf` (`TARGET`), then re-run the install over Tailscale:
  `bash vendor_stick/install_from_server.sh vendor-stick-1`
- **New PIN:** run `sudo python3 /opt/vendor-stick/stick_portal.py --set-pin` on the stick over SSH.
- **More sticks:** flash another card with hostname `vendor-stick-2`, set `STICK_NAME` to match, and install.

## Files

| File | Runs on | Purpose |
|---|---|---|
| `stick.conf` | stick | Name, target, USB address |
| `setup.sh` | stick | One-time setup (packages, USB mode, firewall, Tailscale) |
| `install_from_server.sh` | server | Copies the kit to the stick and runs `setup.sh` |
| `files/usb-gadget.sh` | stick | Makes the stick a USB network card (RNDIS, Windows driver built in) |
| `files/stick_portal.py` | stick | PIN page, status, Wi-Fi setup (127.0.0.1:8090) |
| `files/nginx-site.conf` | stick | Web front: PIN check, then proxy to `TARGET` only |
| `files/nftables.conf` | stick | Firewall |
| `files/stick-led.sh` | stick | Status light |
| `tailscale-policy-snippet.hujson` | Tailscale admin | Access rule: stick → MES port only |
| `keys/` | server | Admin SSH key for the stick (not in git) |

// Ported from the Red Bin portal (src/lib/rescan-window.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
const RESCAN_ALLOWED_UNTIL = /* @__PURE__ */ new Date("2026-11-06T00:00:00+05:30");
const rescanAllowed = (now = /* @__PURE__ */ new Date()) => now < RESCAN_ALLOWED_UNTIL;
export {
  RESCAN_ALLOWED_UNTIL,
  rescanAllowed
};

// Ported from the Red Bin portal (src/lib/zone-key.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
const ALIASES = {
  "sub assembly": "sub assy",
  "sub-assembly": "sub assy",
  "loop pipe/handle": "loop pipe",
  "loop pipe / handle": "loop pipe"
};
function zoneKey(s) {
  const n = String(s ?? "").replace(/^zone\s*\d+\s*-\s*/i, "").replace(/\s+/g, " ").trim().toLowerCase();
  return ALIASES[n] ?? n;
}
function isThinReclinerZone(name) {
  return /thin\s*recliner/i.test(String(name ?? ""));
}
function isReclinerZone(name) {
  return /recliner/i.test(String(name ?? "")) && !isThinReclinerZone(name);
}
function defectGroupOf(bareZoneName) {
  const n = String(bareZoneName ?? "").trim();
  if (!n) return void 0;
  return isThinReclinerZone(n) ? "Recliner" : n;
}
function zoneShortLabel(name) {
  const m = /^(zone\s*\d+)\s*-/i.exec(name);
  return m ? m[1] : name;
}
function zoneBareName(name) {
  return name.replace(/^zone\s*\d+\s*-\s*/i, "").trim();
}
export {
  defectGroupOf,
  isReclinerZone,
  isThinReclinerZone,
  zoneBareName,
  zoneKey,
  zoneShortLabel
};

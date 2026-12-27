// Ported from the Red Bin portal (src/lib/line-order.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
const rank = (name) => /^line[\s-]*\d+/i.test(name) ? 0 : /^\d/.test(name.trim()) ? 2 : 1;
function compareLineNames(a, b) {
  return rank(a) - rank(b) || a.localeCompare(b, void 0, { numeric: true, sensitivity: "base" });
}
function sortLines(lines) {
  return [...lines].sort((a, b) => compareLineNames(a.name, b.name));
}
export {
  compareLineNames,
  sortLines
};

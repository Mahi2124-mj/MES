// Ported from the Red Bin portal (src/lib/erp-name-keys.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
function erpCodeKey(s) {
  return String(s ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}
function erpNameKey(s) {
  return String(s ?? "").toLowerCase().replace(/~.*$/, "").replace(/\botr\b/g, "outer").replace(/\binr\b/g, "inner").replace(/[^a-z0-9]+/g, " ").trim();
}
function erpKeys(raw) {
  const s = String(raw ?? "").trim();
  if (!s) return [];
  const out = [];
  const n = erpNameKey(s);
  if (n) out.push("N:" + n);
  if (/\d/.test(s) && !/\s{2,}/.test(s)) {
    const c = erpCodeKey(s);
    if (c) out.push("C:" + c);
  }
  return out;
}
function findErp(map, name, code) {
  if (!map) return null;
  if (code) {
    const e = map["C:" + erpCodeKey(code)];
    if (e) return e;
  }
  for (const k of erpKeys(String(name ?? ""))) {
    const e = map[k];
    if (e) return e;
  }
  return null;
}
function sameAsErp(name, erpName) {
  return erpNameKey(name) === erpNameKey(erpName);
}
export {
  erpCodeKey,
  erpKeys,
  erpNameKey,
  findErp,
  sameAsErp
};

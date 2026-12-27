// Ported from the Red Bin portal (src/lib/defect-group.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
function defectKey(name) {
  return (name ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").replace(/\s+ng$/, "").trim();
}
function defectLabel(names) {
  const clean = (n) => n.replace(/\s+NG\s*$/i, "").trim();
  const sorted = [...names].sort((a, b) => Number(a === a.toUpperCase()) - Number(b === b.toUpperCase()) || a.length - b.length);
  return clean(sorted[0] ?? "Unspecified");
}
function groupDefects(rows, nameOf, qtyOf) {
  const g = /* @__PURE__ */ new Map();
  for (const r of rows) {
    const n = nameOf(r) ?? "Unspecified";
    const k = defectKey(n) || n;
    const e = g.get(k) ?? { qty: 0, names: /* @__PURE__ */ new Set() };
    e.qty += qtyOf(r);
    e.names.add(n);
    g.set(k, e);
  }
  return [...g.values()].map((e) => ({ name: defectLabel([...e.names]), qty: e.qty, names: [...e.names] }));
}
function near(a, b) {
  if (a === b) return true;
  const max = a.length <= 4 ? 1 : 2;
  if (Math.abs(a.length - b.length) > max) return false;
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    prev = cur;
  }
  return prev[b.length] <= max;
}
function defectScore(typed, name) {
  const q = defectKey(typed), n = defectKey(name);
  if (!q || !n) return 0;
  if (q === n) return 100;
  if (n.startsWith(q)) return 80;
  const qw = q.split(" ").filter(Boolean), nw = n.split(" ").filter(Boolean);
  if (qw.every((w) => nw.some((x) => x.startsWith(w)))) return 60;
  if (n.includes(q)) return 45;
  const hit = qw.filter((w) => nw.some((x) => x.startsWith(w) || w.length >= 3 && (near(w, x) || x.length > w.length && near(w, x.slice(0, w.length))))).length;
  return qw.length && hit / qw.length >= 0.6 ? 30 : 0;
}
function similarDefects(typed, list, limit = 8) {
  return list.map((d) => ({ d, s: defectScore(typed, d.name) })).filter((x) => x.s > 0).sort((a, b) => b.s - a.s || a.d.name.length - b.d.name.length).slice(0, limit).map((x) => x.d);
}
export {
  defectKey,
  defectLabel,
  defectScore,
  groupDefects,
  similarDefects
};

/**
 * ZONE / LINE filter state for ZoneLineChips (components/ZoneLineChips.jsx), 2026-11-26.
 * Built from the listed items themselves; names compared in one form (capitals, "_" for
 * spaces and dashes) because MES and maintenance spell some names differently.
 *   const f = useZoneLine(items, zoneOf, lineOf);   // zoneOf / lineOf: stable (module-level) functions
 *   <ZoneLineChips f={f} />;  items.filter(f.match)
 */
import { useCallback, useMemo, useState } from "react";

export const zlKey = (s) => String(s || "").trim().toUpperCase().replace(/[\s-]+/g, "_") || "—";

export function useZoneLine(items, zoneOf, lineOf) {
  const [zoneSel, setZoneSel] = useState("");
  const [lineSel, setLineSel] = useState("");
  const groups = useMemo(() => {
    const zs = new Map();
    for (const r of items || []) {
      const z = zlKey(zoneOf(r)), l = zlKey(lineOf(r));
      if (!zs.has(z)) zs.set(z, { name: z, count: 0, lines: new Map() });
      const g = zs.get(z);
      g.count += 1;
      g.lines.set(l, (g.lines.get(l) || 0) + 1);
    }
    return [...zs.values()].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
      .map(g => ({ ...g, lines: [...g.lines.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])) }));
  }, [items, zoneOf, lineOf]);
  // a refresh can empty the picked zone / line: then it counts as "all" (worked out, no effect)
  const zone = groups.some(g => g.name === zoneSel) ? zoneSel : "";
  const g = groups.find(x => x.name === zone);
  // all zones: a line listed under two zones (YWD_SS: Hourly Sheet says YWD, the weekly sign
  // SEAT_SLIDER) is one chip with both counts — never two chips with the same key
  const lineChoices = useMemo(() => {
    if (g) return g.lines;
    const m = new Map();
    groups.forEach(x => x.lines.forEach(([l, n]) => m.set(l, (m.get(l) || 0) + n)));
    return [...m.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [g, groups]);
  const line = lineChoices.some(([l]) => l === lineSel) ? lineSel : "";
  const match = useCallback(r => (!zone || zlKey(zoneOf(r)) === zone) && (!line || zlKey(lineOf(r)) === line),
                            [zone, line, zoneOf, lineOf]);
  const pickZone = useCallback((z) => { setZoneSel(z); setLineSel(""); }, []);
  const pickLine = useCallback((l) => setLineSel(l), []);
  const pick = useCallback((z, l) => { setZoneSel(z ? zlKey(z) : ""); setLineSel(l ? zlKey(l) : ""); }, []);
  return { zone, line, groups, lineChoices, total: (items || []).length, zoneCount: g ? g.count : (items || []).length,
           match, pickZone, pickLine, pick };
}

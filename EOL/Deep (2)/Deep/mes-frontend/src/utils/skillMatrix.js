// ───────────────────────────────────────────────────────────────────────
// utils/skillMatrix.js   2026-12-12
// The Skill Matrix's process stations of a line, shared by the Control Board sheet (ControlBoard.jsx → "sm" in cb-data)
// and Standard Data → Skill Matrix, so both show the same names.
//
// Stations = the line's ACTIVE Machine Master processes (mes_processes, incl. manual ones like Oiling) in line order; the
// processes Shift Allocation links (one operator runs them, mes_process_links) are ONE station.  Inside a station: line
// order, then machine id (YRA_RC: Projection before Round Rec at the same order).  Name = the machine name's (…) part,
// "_" → space, capitals ("YRA_RC_01 (ROUND_REC_MAG_WELDING) ST#1" → "ROUND REC MAG WELDING"); ST#1 / ST#2 and 01 / 02 of
// one station shown once.  The sheet has 6 blocks of 2 name columns: more stations → the first five and the last.
// Standard Data mapping (per process name): process number, nature (A / I), min. desired skill (1-4); a block's process
// number = its processes' numbers joined by "/" (40/50), nature = the first one set, min. skill = the highest set.
// ───────────────────────────────────────────────────────────────────────
export const SM_BLOCKS = 6;
const smLabel = (n) => { const m = /\(([^)]+)\)/.exec(n || "");
  return String(m ? m[1] : (n || "")).replace(/_/g, " ").replace(/\s+/g, " ").trim().toUpperCase(); };
const smBase = (t) => t.replace(/\s+(ST\s*#?\s*)?0*\d{1,2}$/i, "").trim();

/** [[name, name…], …] — every station of the line in order. */
export function smStations(procs, links) {
  const ord = (p) => Number(p.display_order) || 0;
  const act = (Array.isArray(procs) ? procs : []).filter(p => p && p.is_active !== false && p.process_name)
    .sort((a, b) => ord(a) - ord(b) || a.id - b.id);
  const st = [], at = {};
  for (const p of act) {
    const g = (links || {})[String(p.id)];
    if (g != null && at[g] != null) st[at[g]].push(p);
    else { if (g != null) at[g] = st.length; st.push([p]); }
  }
  return st.map(ms => {
    const m2 = ms.slice().sort((a, b) => ord(a) - ord(b) || ((a.plc_config_id ?? 1e9) - (b.plc_config_id ?? 1e9)) || a.id - b.id);
    const labels = m2.map(p => smLabel(p.process_name)), bases = labels.map(smBase), out = [];
    labels.forEach((l, i) => {
      const nm = bases.filter(b => b === bases[i]).length > 1 ? bases[i] : l;
      if (nm && !out.includes(nm)) out.push(nm);
    });
    return out;
  }).filter(n => n.length);
}

/** The stations that get a block on the sheet ({kept, skipped}): the first five and the last when there are more than 6. */
export function smKeep(stations) {
  if (stations.length <= SM_BLOCKS) return { kept: stations, skipped: [] };
  return { kept: [...stations.slice(0, SM_BLOCKS - 1), stations[stations.length - 1]],
           skipped: stations.slice(SM_BLOCKS - 1, -1) };
}

/** {NAME: {process_no, nature, min_skill}} from GET /api/standard-data/skill-matrix rows. */
export function smMapOf(rows) {
  const m = {};
  (Array.isArray(rows) ? rows : []).forEach(r => { if (r && r.process_name) m[String(r.process_name).toUpperCase()] = r; });
  return m;
}

export function smBuild(lineId, procs, links, ops, lines, mapRows) {
  const stations = smStations(procs, links), { kept, skipped } = smKeep(stations), map = smMapOf(mapRows);
  const pad = (a, v) => { while (a.length < SM_BLOCKS) a.push(v); return a; };
  const blocks = pad(kept.map(n => [n[0] || "", n.slice(1).join(" / ")]), ["", ""]);
  const nums = pad(kept.map(n => n.map(x => (map[x] || {}).process_no).filter(Boolean).join("/")), "");
  const natures = pad(kept.map(n => (n.map(x => (map[x] || {}).nature).find(Boolean)) || ""), "");
  const mins = pad(kept.map(n => { const v = n.map(x => Number((map[x] || {}).min_skill) || 0).filter(Boolean);
                                     return v.length ? Math.max(...v) : null; }), null);
  const ln = (Array.isArray(lines) ? lines : []).find(l => String(l.id) === String(lineId)) || {};
  const zone = ln.zone_id != null ? Number(ln.zone_id) : null;
  const opl = (Array.isArray(ops) ? ops : []).filter(o => o && o.is_active !== false && o.full_name)
    .map(o => ({ n: String(o.full_name).trim(), c: o.employee_id || o.badge_code || "",
                 z: o.zone_id != null ? Number(o.zone_id) : null, s: o.skill_level ?? null, zn: o.zone_name || "" }))
    .sort((a, b) => a.n.localeCompare(b.n));
  const zn = ln.zone_name || (opl.find(o => o.z === zone) || {}).zn || "";
  return { line_id: Number(lineId), line_name: ln.line_name || "", zone, zone_name: zn,
           blocks: stations.length ? blocks : null, nums, natures, mins,
           skipped: skipped.map(n => n.join(" + ")), ops: opl };
}

// useZoneLineMachine.js — 16-Nov-2026 (operator: "zone select par line, line
// select par machine_no aana chahiye" — every filter page except the main
// dashboard).
//
// One source for cascading Zone → Line → Machine filters.  Lists come from the
// MES structure that follows the maintenance machine master:
//   /api/lines/                 every line the user may see, with zone_id / zone_name
//   /api/lines/{id}/machines    the line's machines, with machine_no
// Both are cached for 5 minutes and shared by every page.
//
//   const { zones, lines, machines, lineOf } = useZoneLineMachine(token, { zone, line });
//     zone  — the selected zone: id or name ("" / 0 = all)
//     line  — the selected line: id or name ("" / 0 = none)
//   zones    [{ id, name }]                          sorted by name
//   lines    [{ id, name, zone_id, zone_name }]      only the selected zone's active lines (server order)
//   machines [{ id, machine_no, machine_name, label, is_main }]
//            the selected line's machines, sorted by machine_no ([] with no line)
//   lineOf(idOrName) → the line object (zone lookup for name-keyed pages)
//   sameName(a, b)   → names equal with separators ignored ("YNC SS" = "YNC_SS")
import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";

const TTL = 300000;
let linesCache = null;
const machCache = new Map();

function loadLines(token) {
  if (linesCache && Date.now() - linesCache.at < TTL) return linesCache.promise;
  const promise = api.get("/api/lines/", token)
    .then(r => (Array.isArray(r) ? r : (r?.data || r?.lines || [])))
    .catch(() => { linesCache = null; return []; });
  linesCache = { at: Date.now(), promise };
  return promise;
}

function loadMachines(lineId, token) {
  const hit = machCache.get(lineId);
  if (hit && Date.now() - hit.at < TTL) return hit.promise;
  const promise = api.get(`/api/lines/${lineId}/machines`, token)
    .then(r => (Array.isArray(r) ? r : []))
    .catch(() => { machCache.delete(lineId); return []; });
  machCache.set(lineId, { at: Date.now(), promise });
  return promise;
}

export const sameName = (a, b) =>
  String(a ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "") ===
  String(b ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "");

const isSet = v => v !== undefined && v !== null && v !== "" && String(v) !== "0";

export default function useZoneLineMachine(token, { zone = "", line = "" } = {}) {
  const [allLines, setAllLines] = useState([]);
  const [machRows, setMachRows] = useState([]);

  useEffect(() => {
    let on = true;
    loadLines(token).then(r => { if (on) setAllLines(r); });
    return () => { on = false; };
  }, [token]);

  const zones = useMemo(() => {
    const m = new Map();
    for (const l of allLines) {
      if (l.zone_id != null && !m.has(l.zone_id)) m.set(l.zone_id, { id: l.zone_id, name: l.zone_name || `Zone ${l.zone_id}` });
    }
    return [...m.values()].sort((a, b) => String(a.name).localeCompare(String(b.name)));
  }, [allLines]);

  const inZone = useMemo(() => (l) =>
    !isSet(zone) || String(l.zone_id) === String(zone) || sameName(l.zone_name, zone), [zone]);

  const lines = useMemo(() => allLines
    .filter(l => l.is_active !== false && inZone(l))
    .map(l => ({ id: l.id, name: l.line_name, zone_id: l.zone_id, zone_name: l.zone_name })),
  [allLines, inZone]);

  const lineOf = useMemo(() => (v) => {
    if (!isSet(v)) return null;
    return allLines.find(l => String(l.id) === String(v)) || allLines.find(l => sameName(l.line_name, v)) || null;
  }, [allLines]);

  const lineObj = lineOf(line);
  const lineId = lineObj ? lineObj.id : null;

  useEffect(() => {
    if (!lineId) { setMachRows([]); return undefined; }
    let on = true;
    loadMachines(lineId, token).then(r => { if (on) setMachRows(r); });
    return () => { on = false; };
  }, [lineId, token]);

  const machines = useMemo(() => machRows
    .filter(m => m.is_active !== false && (m.machine_no || m.machine_name))
    .map(m => ({
      id: m.id,
      machine_no: m.machine_no || "",
      machine_name: m.machine_name || "",
      label: m.machine_name || m.machine_no || `Machine ${m.id}`,
      is_main: !m.parent_plc_id,
    }))
    .sort((a, b) => String(a.machine_no || a.label).localeCompare(String(b.machine_no || b.label), undefined, { numeric: true })),
  [machRows]);

  return { zones, lines, machines, lineOf, allLines, sameName };
}

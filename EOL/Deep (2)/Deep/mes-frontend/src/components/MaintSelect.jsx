// MaintSelect.jsx — 16-Nov-2026 (operator: "maintenance panel me sabse upar
// zone, line, machine_no aur machine name — zone select par line, line par
// machine_no, phir machine name automatic"; every tab follows it).
//
// One Zone → Line → Machine No selection at the top of the Maintenance Panel.
// The shell (AdminShell) holds it and passes it down through MaintSelContext;
// each tab applies it to its OWN pickers once per change (useApplyOnce), so a
// tab's own pickers keep working and are never fought over.
//   sel = { zoneId, lineId, plcId, machineNo, machineName } (ids as strings, "" = none)
import { createContext, useContext, useEffect, useRef } from "react";
import useZoneLineMachine from "../hooks/useZoneLineMachine";
import ZoneSelect from "./ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

export const EMPTY_SEL = { zoneId: "", lineId: "", plcId: "", machineNo: "", machineName: "" };
const KEY = "mes_maint_sel";

export function loadMaintSel() {
  try {
    const v = JSON.parse(sessionStorage.getItem(KEY) || "null");
    return v && typeof v === "object" ? { ...EMPTY_SEL, ...v } : { ...EMPTY_SEL };
  } catch { return { ...EMPTY_SEL }; }
}
export function saveMaintSel(sel) {
  try { sessionStorage.setItem(KEY, JSON.stringify(sel)); } catch { /* private mode */ }
}

export const MaintSelContext = createContext(null);
/** The panel's selection, or null outside the Maintenance Panel. */
export function useMaintSel() { return useContext(MaintSelContext); }

/** Run fn() once each time `key` changes to a non-empty value and `ready` is
 *  true (the tab's list has loaded and holds the item). */
export function useApplyOnce(key, ready, fn) {
  const last = useRef(null);
  useEffect(() => {
    if (key == null || key === "") { last.current = null; return; }
    if (!ready || last.current === key) return;
    last.current = key;
    fn();
  });
}

/** The machine name without its "NO (…)" wrapper: "YNC_SS_08 (FINAL_INSPECTION)" → "FINAL_INSPECTION". */
export function masterName(full, no) {
  const s = String(full || "");
  const m = s.match(/\(([^)]+)\)/);
  if (m) return m[1];
  return no && s.startsWith(no) ? s.slice(no.length).trim() || s : s;
}

const box = { padding: "7px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 13,
              background: "#fff", color: "#0f172a", minWidth: 150, height: 36,
              boxSizing: "border-box" };   // same height for text boxes and dropdowns
const lab = { display: "grid", gap: 3, fontSize: 10.5, fontWeight: 700, color: "#64748b",
              letterSpacing: ".06em", textTransform: "uppercase" };

export function MaintSelectorBar({ token, sel, onChange }) {
  const { zones, lines, machines } = useZoneLineMachine(token, { zone: sel.zoneId, line: sel.lineId });
  const set = (patch) => { const next = { ...sel, ...patch }; onChange(next); };
  const pickMachine = (no) => {
    const m = machines.find(x => x.machine_no === no);
    set({ machineNo: no, plcId: m ? String(m.id) : "", machineName: m ? masterName(m.machine_name, m.machine_no) : "" });
  };
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-end",
                  padding: "12px 24px", background: "#f8fafc", borderBottom: "1px solid #e2e8f0" }}>
      <label style={lab}>Zone
        <ZoneSelect style={box} value={sel.zoneId}
                onChange={e => set({ zoneId: e.target.value, lineId: "", plcId: "", machineNo: "", machineName: "" })}>
          <option value="">— Select zone —</option>
          {zones.map(z => <option key={z.id} value={String(z.id)}>{z.name}</option>)}
        </ZoneSelect>
      </label>
      <label style={lab}>Line
        <select style={box} value={sel.lineId} disabled={!sel.zoneId}
                onChange={e => set({ lineId: e.target.value, plcId: "", machineNo: "", machineName: "" })}>
          <option value="">{sel.zoneId ? "— Select line —" : "— Pick a zone first —"}</option>
          {lines.map(l => <option key={l.id} value={String(l.id)}>{l.name}</option>)}
        </select>
      </label>
      <label style={lab}>Machine No
        <select style={box} value={sel.machineNo} disabled={!sel.lineId} onChange={e => pickMachine(e.target.value)}>
          <option value="">{sel.lineId ? "— Select machine no —" : "— Pick a line first —"}</option>
          {machines.filter(m => m.machine_no).map(m => (
            <option key={m.id} value={m.machine_no}>{m.machine_no}</option>))}
        </select>
      </label>
      <label style={lab}>Machine Name
        <input style={{ ...box, minWidth: 220, background: "#f1f5f9", color: "#334155" }} readOnly
               value={sel.machineName} placeholder="follows the machine no." />
      </label>
      {(sel.zoneId || sel.lineId || sel.machineNo) && (
        <button type="button" onClick={() => onChange({ ...EMPTY_SEL })}
                style={{ height: 36, padding: "0 14px", borderRadius: 8, border: "1px solid #cbd5e1",
                         background: "#fff", color: "#475569", fontSize: 12, fontWeight: 700, cursor: "pointer" }}>
          Clear
        </button>
      )}
    </div>
  );
}

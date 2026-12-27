// PokaYokeMasterTab.jsx — Maintenance Panel → Poka Yoke Master (16-Nov-2026).
//
// Operator: "Model Master ke paas tab bana Poka Yoke Master ke naam se — us line
// ke jo model hain aur unki value ke hisab se poka yoke define karenge: D-bit
// output ka number, phir us D-bit ki value, uska naam; zone, line, machine_no
// to aa hi jayenge.  Model define ke baad jo model value dalenge uske liye."
//
// Zone → Line → Machine No (zone first; follows the panel's top bar; the
// machine starts on the line's main machine) → pick a model of that line from
// Model Master → its poka-yokes: PY name · D-bit output · D-bit value.
// Saved to mes_poka_yoke_master via /api/poka-yoke-master.
import { useEffect, useMemo, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../api/client";
import useZoneLineMachine from "../hooks/useZoneLineMachine";
import { useMaintSel, useApplyOnce, masterName } from "../components/MaintSelect";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const lab = { display: "grid", gap: 4, fontSize: 11, fontWeight: 700, color: "#64748b",
              letterSpacing: ".05em", textTransform: "uppercase" };
const box = { padding: "8px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 13,
              background: "#fff", color: "#0f172a", minWidth: 170, height: 38, boxSizing: "border-box" };
const ro = { ...box, background: "#f1f5f9", color: "#334155", fontWeight: 700, minWidth: 0, width: "auto" };
const fit = (text, min) => ({ size: Math.max(min, String(text || "").length + 2) });
const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18, marginBottom: 16 };
const th = { textAlign: "left", padding: "9px 10px", fontSize: 11, color: "#64748b", fontWeight: 700,
             letterSpacing: ".05em", textTransform: "uppercase", borderBottom: "1px solid #e2e8f0" };
const td = { padding: "6px 10px", borderBottom: "1px solid #f1f5f9" };
const btn = (bg, dis) => ({ height: 36, padding: "0 16px", borderRadius: 8, border: "none", background: bg,
                            color: "#fff", fontWeight: 700, fontSize: 13, cursor: dis ? "default" : "pointer",
                            opacity: dis ? 0.5 : 1 });
const chip = (on) => ({ padding: "7px 12px", borderRadius: 999, cursor: "pointer", fontSize: 13, fontWeight: 700,
                        border: `1.5px solid ${on ? "#1e40af" : "#cbd5e1"}`, background: on ? "#eff6ff" : "#fff",
                        color: on ? "#1e40af" : "#334155" });

const key = r => [String(r.sensor_input || "").trim().toUpperCase(), String(r.sensor_no || "").trim(), String(r.sensor_no_2 || "").trim(), r.py_name.trim(), r.d_bit.trim().toUpperCase(), String(r.d_bit_value).trim()];
const same = (a, b) => JSON.stringify(a.map(key)) === JSON.stringify(b.map(key));

export default function PokaYokeMasterTab({ toast, readOnly = false }) {
  const { token } = useAuth() || {};
  const [zoneId, setZoneId] = useState("");
  const [lineId, setLineId] = useState("");
  const [machineNo, setMachineNo] = useState("");
  const [modelValue, setModelValue] = useState("");
  const { zones, lines } = useZoneLineMachine(token, { zone: zoneId, line: lineId });
  const [data, setData] = useState(null);     // { line…, machines, models, rows }
  const [edit, setEdit] = useState([]);       // the chosen machine + model's rows being edited
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  // follow the Maintenance Panel's top Zone → Line → Machine No selection
  const msel = useMaintSel();
  useApplyOnce(msel?.zoneId, zones.some(z => String(z.id) === msel?.zoneId),
               () => { setZoneId(msel.zoneId); setLineId(""); });
  useApplyOnce(msel?.lineId && `${msel.zoneId}|${msel.lineId}`,
               String(zoneId) === msel?.zoneId && lines.some(l => String(l.id) === msel?.lineId),
               () => setLineId(msel.lineId));
  useApplyOnce(msel?.machineNo && `${msel.lineId}|${msel.machineNo}`,
               String(data?.line_id || "") === msel?.lineId && (data?.machines || []).some(m => m.machine_no === msel?.machineNo),
               () => setMachineNo(msel.machineNo));

  const load = (lid, keepMachine) => {
    setErr("");
    return api.get(`/api/poka-yoke-master/line/${lid}`, token)
      .then(d => {
        setData(d);
        if (!keepMachine) {
          const main = (d.machines || []).find(m => m.is_main) || (d.machines || [])[0];
          setMachineNo(main ? main.machine_no : "");
          setModelValue((d.models || [])[0] ? String(d.models[0].model_value) : "");
        }
      })
      .catch(e => { setData(null); setErr(e?.message || "Could not load the line"); });
  };
  useEffect(() => {
    setData(null); setMachineNo(""); setModelValue(""); setEdit([]);
    if (lineId) load(lineId, false);
  }, [lineId, token]);   // eslint-disable-line react-hooks/exhaustive-deps

  const machine = (data?.machines || []).find(m => m.machine_no === machineNo) || null;
  const model = (data?.models || []).find(m => String(m.model_value) === String(modelValue)) || null;
  const saved = useMemo(() => (data?.rows || [])
    .filter(r => r.machine_no === machineNo && String(r.model_value) === String(modelValue))
    .map(r => ({ sensor_input: r.sensor_input || "", sensor_no: r.sensor_no || "", sensor_no_2: r.sensor_no_2 || "", py_name: r.py_name, d_bit: r.d_bit, d_bit_value: String(r.d_bit_value) })),
  [data, machineNo, modelValue]);
  useEffect(() => { setEdit(saved); }, [saved]);
  const dirty = !same(edit, saved);
  const countFor = (mv) => (data?.rows || []).filter(r => r.machine_no === machineNo && String(r.model_value) === String(mv)).length;

  const setRow = (i, k, v) => setEdit(rs => rs.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  const addRow = () => setEdit(rs => [...rs, { sensor_input: "X", sensor_no: "", sensor_no_2: "", py_name: "", d_bit: "", d_bit_value: "" }]);
  const delRow = (i) => setEdit(rs => rs.filter((_r, j) => j !== i));

  const check = () => {
    const seen = new Set();
    for (const r of edit) {
      const d = r.d_bit.replace(/\s+/g, "").toUpperCase();
      if (!r.py_name.trim()) return `${d || "A row"}: PY name is empty`;
      if (!/^[A-Z]{1,2}[0-9A-F]+(\.[0-9A-F]{1,2})?$/.test(d)) return `"${r.d_bit}" is not a D-bit output number (e.g. D424)`;
      if (!/^\d+$/.test(String(r.d_bit_value).trim())) return `${d}: value must be a whole number (0 or more)`;
      if (seen.has(d)) return `${d} is entered twice for this model`;
      seen.add(d);
    }
    return "";
  };
  const save = async () => {
    const problem = check();
    if (problem) { toast && toast(problem, "err"); return; }
    setBusy(true);
    try {
      const body = edit.map(r => ({ sensor_input: String(r.sensor_input || "").replace(/\s+/g, "").toUpperCase() || null,
                                    sensor_no: String(r.sensor_no || "").trim() || null,
                                    sensor_no_2: String(r.sensor_no_2 || "").trim() || null,
                                    py_name: r.py_name.trim().toUpperCase(), d_bit: r.d_bit.replace(/\s+/g, "").toUpperCase(),
                                    d_bit_value: Number(String(r.d_bit_value).trim()) }));
      const d = await api.put(`/api/poka-yoke-master/line/${lineId}/model/${modelValue}?machine_no=${encodeURIComponent(machineNo)}`,
                              body, token);
      setData(d);
      toast && toast(`Poka Yoke Master saved — ${body.length} PY for model ${modelValue}`, "ok");
    } catch (e) {
      toast && toast(e?.message || "Save failed", "err");
    } finally { setBusy(false); }
  };

  return (
    <div style={{ padding: "4px 0" }}>
      <div style={card}>
        <div style={{ display: "flex", gap: 14, flexWrap: "wrap", alignItems: "flex-end" }}>
          <label style={lab}>Zone
            <ZoneSelect style={box} value={zoneId} onChange={e => { setZoneId(e.target.value); setLineId(""); }}>
              <option value="">— Select zone —</option>
              {zones.map(z => <option key={z.id} value={String(z.id)}>{z.name}</option>)}
            </ZoneSelect>
          </label>
          <label style={lab}>Line
            <select style={box} value={lineId} disabled={!zoneId} onChange={e => setLineId(e.target.value)}>
              <option value="">{zoneId ? "— Select line —" : "— Pick a zone first —"}</option>
              {lines.map(l => <option key={l.id} value={String(l.id)}>{l.name}</option>)}
            </select>
          </label>
          <label style={lab}>Machine no.
            <select style={box} value={machineNo} disabled={!lineId || !data} onChange={e => setMachineNo(e.target.value)}>
              {!lineId && <option value="">— Pick a line first —</option>}
              {(data?.machines || []).map(m => (
                <option key={m.plc_id} value={m.machine_no}>{m.machine_no}{m.is_main ? " (main)" : ""}</option>))}
            </select>
          </label>
          <label style={lab}>Machine name
            <input style={ro} readOnly placeholder="—" value={machine ? masterName(machine.machine_name, machine.machine_no) : ""}
                   {...fit(machine ? masterName(machine.machine_name, machine.machine_no) : "", 18)} />
          </label>
        </div>
        {err && <div style={{ color: "#b91c1c", fontSize: 13, marginTop: 10 }}>{err}</div>}
      </div>

      {!lineId ? (
        <div style={{ ...card, color: "#64748b", fontSize: 14, textAlign: "center", padding: 30 }}>
          Pick a zone, then a line — its models from Model Master appear here.
        </div>
      ) : data && !(data.models || []).length ? (
        <div style={{ ...card, color: "#b45309", fontSize: 14 }}>
          No models for {data.line_name} yet. Define them first in <b>Model Master</b> (value + model name), then
          come back here to add their poka-yokes.
        </div>
      ) : data && (
        <>
          <div style={card}>
            <div style={{ fontSize: 12, fontWeight: 700, color: "#64748b", letterSpacing: ".05em",
                          textTransform: "uppercase", marginBottom: 10 }}>Model (from Model Master)</div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {data.models.map(m => (
                <button key={m.model_value} type="button" style={chip(String(m.model_value) === String(modelValue))}
                        onClick={() => { if (!dirty || window.confirm("Discard unsaved changes for this model?")) setModelValue(String(m.model_value)); }}>
                  {m.model_value} · {m.model_name}{m.model_no ? ` · No. ${m.model_no}` : ""}
                  <span style={{ marginLeft: 6, color: "#64748b", fontWeight: 600 }}>({countFor(m.model_value)} PY)</span>
                </button>
              ))}
            </div>
          </div>

          {model && (
            <div style={card}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10,
                            marginBottom: 12, flexWrap: "wrap" }}>
                <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>
                  Poka yokes — {data.line_name} · {machineNo} · model {model.model_value} ({model.model_name})
                  <span style={{ color: "#64748b", fontWeight: 600 }}> ({edit.length})</span>
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  {!readOnly && <button type="button" style={btn("#475569", false)} onClick={addRow}>+ Add poka yoke</button>}
                  {!readOnly && dirty && <button type="button" style={btn("#94a3b8", false)} onClick={() => setEdit(saved)}>Undo changes</button>}
                  {!readOnly && <button type="button" style={btn("#15803d", busy || !dirty)} disabled={busy || !dirty}
                                        onClick={save}>{busy ? "Saving…" : "Save"}</button>}
                </div>
              </div>
              {edit.length === 0 ? (
                <div style={{ color: "#64748b", fontSize: 13, padding: "18px 4px" }}>
                  No poka yokes for this model yet{readOnly ? "." : " — click “+ Add poka yoke”."}
                </div>
              ) : (
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                  <thead><tr>
                    <th style={{ ...th, width: 50 }}>#</th>
                    <th style={{ ...th, width: 100 }}>Sensor input</th>
                    <th style={{ ...th, width: 100 }}>Sensor 1 no.</th>
                    <th style={{ ...th, width: 100 }}>Sensor 2 no.</th>
                    <th style={th}>Poka yoke name</th>
                    <th style={{ ...th, width: 170 }}>D-bit output no.</th>
                    <th style={{ ...th, width: 150 }}>D-bit value</th>
                    {!readOnly && <th style={{ ...th, width: 60 }} />}
                  </tr></thead>
                  <tbody>
                    {edit.map((r, i) => (
                      <tr key={i}>
                        <td style={{ ...td, color: "#94a3b8" }}>{i + 1}</td>
                        <td style={td}>
                          <input style={{ ...box, minWidth: 0, width: 70, fontFamily: "monospace", fontWeight: 700, textAlign: "center" }}
                                 value={r.sensor_input || ""} readOnly={readOnly} placeholder="X" maxLength={3}
                                 onChange={e => setRow(i, "sensor_input", e.target.value.toUpperCase())} />
                        </td>
                        <td style={td}>
                          <input style={{ ...box, minWidth: 0, width: 84, fontFamily: "monospace", fontWeight: 700, textAlign: "center" }}
                                 value={r.sensor_no || ""} readOnly={readOnly} placeholder="18"
                                 onChange={e => setRow(i, "sensor_no", e.target.value.toUpperCase().replace(/[^0-9A-F]/g, ""))} />
                        </td>
                        <td style={td}>
                          <input style={{ ...box, minWidth: 0, width: 84, fontFamily: "monospace", fontWeight: 700, textAlign: "center" }}
                                 value={r.sensor_no_2 || ""} readOnly={readOnly} placeholder="—"
                                 onChange={e => setRow(i, "sensor_no_2", e.target.value.toUpperCase().replace(/[^0-9A-F]/g, ""))} />
                        </td>
                        <td style={td}>
                          <input style={{ ...box, width: "100%", minWidth: 280 }} value={r.py_name} readOnly={readOnly}
                                 placeholder="e.g. UPPER RAIL HOLE DETECTION"
                                 onChange={e => setRow(i, "py_name", e.target.value.toUpperCase())} />
                        </td>
                        <td style={td}>
                          <input style={{ ...box, minWidth: 0, width: 140, fontFamily: "monospace", fontWeight: 700 }}
                                 value={r.d_bit} readOnly={readOnly} placeholder="D424"
                                 onChange={e => setRow(i, "d_bit", e.target.value.toUpperCase())} />
                        </td>
                        <td style={td}>
                          <input style={{ ...box, minWidth: 0, width: 110, fontFamily: "monospace", fontWeight: 700, textAlign: "center" }}
                                 value={r.d_bit_value} readOnly={readOnly} inputMode="numeric" placeholder="0"
                                 onChange={e => setRow(i, "d_bit_value", e.target.value.replace(/[^\d]/g, ""))} />
                        </td>
                        {!readOnly && (
                          <td style={td}>
                            <button type="button" data-delete title="Remove" onClick={() => delRow(i)}
                                    style={{ border: "1px solid #fecaca", background: "#fef2f2", color: "#b91c1c",
                                             borderRadius: 6, width: 32, height: 32, cursor: "pointer", fontWeight: 800 }}>×</button>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

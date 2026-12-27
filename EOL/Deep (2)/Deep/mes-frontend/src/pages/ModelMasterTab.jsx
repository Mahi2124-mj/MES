// ModelMasterTab.jsx — Maintenance Panel → Model Master (16-Nov-2026).
//
// Operator: "zone, line select hogi to us line ki main machine automatic aa
// jayegi aur usme jo bit (model address) define hai vo apne aap — yahan se
// change nahi kar sakte — bas uske aage value aur model ka naam likh kar save;
// alag table me, Model Master ke naam se."
//
// Zone → Line (zone first).  The line's main machine (Dashboard PLC) and its
// Model Address come from the machine set-up and are read-only here; the rows
// are "value the PLC writes in that register → model name", saved to
// mes_model_master via /api/model-master/line/{id}.  Follows the panel's top
// Zone → Line selection.
// 1-Dec-2026 (operator): "Product No. (Part Code)" column right of Model name; the value goes to the
// Hourly Sheet's PRODUCT NO. column for that model (capitals, 40 characters at most).
import { useEffect, useMemo, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../api/client";
import useZoneLineMachine from "../hooks/useZoneLineMachine";
import { useMaintSel, useApplyOnce, masterName } from "../components/MaintSelect";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const lab = { display: "grid", gap: 4, fontSize: 11, fontWeight: 700, color: "#64748b",
              letterSpacing: ".05em", textTransform: "uppercase" };
const box = { padding: "8px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 13,
              background: "#fff", color: "#0f172a", minWidth: 170, height: 38,
              boxSizing: "border-box" };   // same height for text boxes and dropdowns
const ro = { ...box, background: "#f1f5f9", color: "#334155", fontFamily: "monospace", fontWeight: 700 };
// read-only boxes size themselves to their text (no cut-off names, no wide empty boxes)
const fit = (text, min) => ({ size: Math.max(min, String(text || "").length + 2) });
const roFit = { ...ro, minWidth: 0, width: "auto" };
const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18, marginBottom: 16 };
const th = { textAlign: "left", padding: "9px 10px", fontSize: 11, color: "#64748b", fontWeight: 700,
             letterSpacing: ".05em", textTransform: "uppercase", borderBottom: "1px solid #e2e8f0" };
const td = { padding: "6px 10px", borderBottom: "1px solid #f1f5f9" };
const btn = (bg, dis) => ({ height: 36, padding: "0 16px", borderRadius: 8, border: "none", background: bg,
                            color: "#fff", fontWeight: 700, fontSize: 13, cursor: dis ? "default" : "pointer",
                            opacity: dis ? 0.5 : 1 });

const key = r => [String(r.model_value), r.model_name.trim(), String(r.model_no || "").trim(),
                   String(r.ideal_ct ?? "").trim(), String(r.product_no || "").trim()];
const sameRows = (a, b) => JSON.stringify(a.map(key)) === JSON.stringify(b.map(key));
const toRow = x => ({ model_value: String(x.model_value), model_name: x.model_name || "", model_no: x.model_no || "",
                      ideal_ct: x.ideal_ct != null ? String(x.ideal_ct) : "", product_no: x.product_no || "" });
const PNO_MAX = 40;
// 16-Nov-2026 — operator: model names in UPPER CASE with "_" between words
const toName = v => v.toUpperCase().replace(/[^A-Z0-9_]+/g, "_").replace(/_+/g, "_");
const cleanName = v => toName(v).replace(/^_+|_+$/g, "");

export default function ModelMasterTab({ toast, readOnly = false }) {
  const { token } = useAuth() || {};
  const [zoneId, setZoneId] = useState("");
  const [lineId, setLineId] = useState("");
  const { zones, lines } = useZoneLineMachine(token, { zone: zoneId, line: lineId });
  const [info, setInfo] = useState(null);      // line + main machine + model address
  const [saved, setSaved] = useState([]);      // rows as stored
  const [rows, setRows] = useState([]);        // rows being edited
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  // follow the Maintenance Panel's top Zone → Line selection
  const msel = useMaintSel();
  useApplyOnce(msel?.zoneId, zones.some(z => String(z.id) === msel?.zoneId),
               () => { setZoneId(msel.zoneId); setLineId(""); });
  useApplyOnce(msel?.lineId && `${msel.zoneId}|${msel.lineId}`,
               String(zoneId) === msel?.zoneId && lines.some(l => String(l.id) === msel?.lineId),
               () => setLineId(msel.lineId));

  useEffect(() => {
    setInfo(null); setSaved([]); setRows([]); setErr("");
    if (!lineId) return undefined;
    let alive = true;
    api.get(`/api/model-master/line/${lineId}`, token)
      .then(d => {
        if (!alive) return;
        const r = (d?.rows || []).map(toRow);
        setInfo(d); setSaved(r); setRows(r);
      })
      .catch(e => { if (alive) setErr(e?.message || "Could not load the line"); });
    return () => { alive = false; };
  }, [lineId, token]);

  const dirty = useMemo(() => !sameRows(rows, saved), [rows, saved]);
  const setRow = (i, k, v) => setRows(rs => rs.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  const addRow = () => {
    const next = rows.length ? Math.max(...rows.map(r => Number(r.model_value) || 0)) + 1 : 1;
    setRows(rs => [...rs, { model_value: String(next), model_name: "", model_no: "", ideal_ct: "", product_no: "" }]);
  };
  const delRow = (i) => setRows(rs => rs.filter((_r, j) => j !== i));

  const check = () => {
    const seen = new Set();
    for (const r of rows) {
      const v = String(r.model_value).trim();
      if (!/^\d+$/.test(v)) return `Value "${r.model_value}" must be a whole number (0 or more)`;
      if (seen.has(Number(v))) return `Value ${v} is entered twice`;
      seen.add(Number(v));
      if (!cleanName(r.model_name)) return `Value ${v}: model name is empty`;
      const ct = String(r.ideal_ct || "").trim();
      if (ct) {
        if (!info?.ct_supported) return `Value ${v}: per-model CT is used only on Loop Pipe, Sub-Assembly and YWD_SS lines`;
        const n = Number(ct);
        if (!(n > 0 && n <= 600)) return `Value ${v}: ideal CT must be between 0 and 600 s`;
      }
    }
    return "";
  };

  const save = async () => {
    const problem = check();
    if (problem) { toast && toast(problem, "err"); return; }
    setBusy(true);
    try {
      const body = rows.map(r => ({ model_value: Number(String(r.model_value).trim()), model_name: cleanName(r.model_name),
                                    model_no: String(r.model_no || "").trim() || null,
                                    product_no: String(r.product_no || "").replace(/\s+/g, " ").trim().toUpperCase() || null,
                                    ideal_ct: String(r.ideal_ct || "").trim() ? Number(String(r.ideal_ct).trim()) : null }));
      const d = await api.put(`/api/model-master/line/${lineId}`, body, token);
      const r = (d?.rows || []).map(toRow);
      setInfo(d); setSaved(r); setRows(r);
      toast && toast(`Model Master saved — ${r.length} model${r.length === 1 ? "" : "s"}`, "ok");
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
          <label style={lab}>Main machine no.
            <input style={roFit} readOnly value={info?.machine_no || ""} placeholder="—"
                   {...fit(info?.machine_no, 12)} />
          </label>
          <label style={lab}>Machine name
            <input style={{ ...roFit, fontFamily: "inherit" }} readOnly placeholder="—"
                   value={info ? masterName(info.machine_name, info.machine_no) : ""}
                   title={info?.machine_name || ""}
                   {...fit(info ? masterName(info.machine_name, info.machine_no) : "", 18)} />
          </label>
          <label style={lab}>Model address (bit)
            <input style={roFit} readOnly value={info?.model_address || ""} placeholder="—"
                   {...fit(info?.model_address, 8)}
                   title="From Admin → Production → Machines (Status / Model Registers); not changed here" />
          </label>
        </div>
        {info && (
          <div style={{ fontSize: 12, color: "#64748b", marginTop: 10 }}>
            🔒 Main machine and model address come from the machine set-up (Admin → Production → Machines) and
            can't be changed here. Enter the value the PLC writes in <b>{info.model_address || "the model register"}</b> and the
            model's name{info.ct_supported ? ", and its ideal cycle time if it differs by model" : ""}.
            {!info.ct_supported && <> Per-model CT is used only on Loop Pipe, Sub-Assembly and YWD_SS lines — this line runs on its line CT.</>}
          </div>
        )}
        {err && <div style={{ color: "#b91c1c", fontSize: 13, marginTop: 10 }}>{err}</div>}
      </div>

      {!lineId ? (
        <div style={{ ...card, color: "#64748b", fontSize: 14, textAlign: "center", padding: 30 }}>
          Pick a zone, then a line — its main machine and model address appear here.
        </div>
      ) : info && !info.plc_id ? (
        <div style={{ ...card, color: "#b45309", fontSize: 14 }}>
          This line has no main machine set (Admin → Lines → Dashboard PLC), so models can't be saved for it.
        </div>
      ) : info && (
        <div style={card}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10,
                        marginBottom: 12, flexWrap: "wrap" }}>
            <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>
              Models — {info.line_name} <span style={{ color: "#64748b", fontWeight: 600 }}>({rows.length})</span>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              {!readOnly && <button type="button" style={btn("#475569", false)} onClick={addRow}>+ Add model</button>}
              {!readOnly && dirty && <button type="button" style={btn("#94a3b8", false)} onClick={() => setRows(saved)}>Undo changes</button>}
              {!readOnly && <button type="button" style={btn("#15803d", busy || !dirty)} disabled={busy || !dirty}
                                    onClick={save}>{busy ? "Saving…" : "Save"}</button>}
            </div>
          </div>
          {rows.length === 0 ? (
            <div style={{ color: "#64748b", fontSize: 13, padding: "18px 4px" }}>
              No models yet{readOnly ? "." : " — click “+ Add model”."}
            </div>
          ) : (
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
              <thead><tr>
                <th style={{ ...th, width: 50 }}>#</th>
                <th style={{ ...th, width: 170, whiteSpace: "nowrap" }}>Value in {info.model_address || "model register"}</th>
                <th style={th}>Model name</th>
                <th style={{ ...th, width: 190, whiteSpace: "nowrap" }}
                    title="Shown in the Hourly Sheet's PRODUCT NO. column for this model">Product No. (Part Code)</th>
                <th style={{ ...th, width: 170 }}>Model no.</th>
                <th style={{ ...th, width: 130, whiteSpace: "nowrap" }}
                    title={info.ct_supported ? "Per-model ideal cycle time in seconds; empty = the line CT"
                                             : "Per-model CT is used only on Loop Pipe, Sub-Assembly and YWD_SS lines"}>
                  Ideal CT (s)
                </th>
                {!readOnly && <th style={{ ...th, width: 60 }} />}
              </tr></thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i}>
                    <td style={{ ...td, color: "#94a3b8" }}>{i + 1}</td>
                    <td style={td}>
                      <input style={{ ...box, minWidth: 0, width: 110, fontFamily: "monospace", fontWeight: 700, textAlign: "center" }}
                             value={r.model_value} readOnly={readOnly} inputMode="numeric"
                             onChange={e => setRow(i, "model_value", e.target.value.replace(/[^\d]/g, ""))} />
                    </td>
                    <td style={td}>
                      <input style={{ ...box, width: "100%", minWidth: 320, boxSizing: "border-box" }} value={r.model_name} readOnly={readOnly}
                             placeholder="e.g. YHB_4_WAY_INR_LH"
                             onChange={e => setRow(i, "model_name", toName(e.target.value))} />
                    </td>
                    <td style={td}>
                      <input style={{ ...box, minWidth: 0, width: 170, fontFamily: "monospace", fontWeight: 700 }}
                             value={r.product_no || ""} readOnly={readOnly} placeholder="part code" maxLength={PNO_MAX}
                             data-mm-pno title="Shown in the Hourly Sheet's PRODUCT NO. column"
                             onChange={e => setRow(i, "product_no", e.target.value.toUpperCase())} />
                    </td>
                    <td style={td}>
                      <input style={{ ...box, minWidth: 0, width: 150, fontFamily: "monospace", fontWeight: 700 }}
                             value={r.model_no || ""} readOnly={readOnly} placeholder="model no."
                             onChange={e => setRow(i, "model_no", e.target.value)} />
                    </td>
                    <td style={td}>
                      <input style={{ ...box, minWidth: 0, width: 100, fontFamily: "monospace", fontWeight: 700, textAlign: "center",
                                      ...(info.ct_supported ? {} : { background: "#f1f5f9", color: "#94a3b8" }) }}
                             value={info.ct_supported ? (r.ideal_ct || "") : ""} inputMode="decimal"
                             readOnly={readOnly || !info.ct_supported}
                             placeholder={info.ct_supported ? "line CT" : "—"}
                             title={info.ct_supported ? "Seconds; empty = the line CT"
                                                      : "Per-model CT is used only on Loop Pipe, Sub-Assembly and YWD_SS lines"}
                             onChange={e => setRow(i, "ideal_ct", e.target.value.replace(/[^\d.]/g, "").replace(/(\..*)\./g, "$1"))} />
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
    </div>
  );
}

// StandardDataPage.jsx — Admin → Production → Standard Data.  2026-11-05.
//
// Per-line standard values for the Control Board sheets (replaces the PEFF
// Details tab here).  First set: Track Record — the cycle time and target the
// Track Record Sheet prints for each line.  One row per line: Cycle Time,
// Target, then Edit and Save.  Saved to /api/standard-data/track-record.
// 19-Nov-2026: second set, Work Centre (/api/standard-data/work-center).
// 25-Nov-2026: third set, Retro — retro-check parameters per machine (/api/standard-data/retro).
// 25-Nov-2026 (night): fourth set, Format No. — one format number per Control Board sheet and the
// Hourly Sheet (/api/standard-data/format-no); the input starts with "FORMAT NO.:-".
// 25-Nov-2026 (later): Track Record — Loop Pipe lines (rows with pairs = 2) keep two cycle
// times + two targets; every row gets Delete (clears the values; delete password).
// 1-Dec-2026: Track Record — a Remark per target (Loop Pipe: two), shown in a small box at the right end
// of the target's red line on the Track Record Sheet.
// 1-Dec-2026: Line Groups — a zone's lines in groups for the Change Information Note rule
// (/api/standard-data/line-groups).
// 2-Dec-2026: 4M Sheet — the Production Head's name, shown in the 4M Change Sheet's 'Deptt Head -
// Production' Name box (/api/standard-data/4m-sheet; dated: past months keep their name).
// 24-Dec-2026: Line Layout — layouts uploaded as Excel files + layout groups of lines; shown on the Control Board
// and the Management dashboard (/api/standard-data/line-layouts, routers/line_layouts.py).
// 24-Dec-2026: SWCT — SWCTs read from Excel (or typed) + SWCT groups of lines; each makes the Monitoring + Daily check
// sheets on the Control Board and the Management dashboard, every line with its own ticks (/api/standard-data/swct).
import { Fragment, lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, setPathHeader } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { RichEditor, RichView } from "../components/RichText";
import { fmtDateTime } from "../utils/dateFmt";
import { usePanelFit } from "../utils/panelFit";
import { retroNumSpec } from "../components/RetroSheet";
import { smStations, smMapOf } from "../utils/skillMatrix";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed
// 2026-11-27: the OJT details are written at the OJT sheet's own width and letters (Arial 18 px, 1005 px a
// line, components/OjtRecords.jsx), so a picture placed here sits at the same place on the CIN's OJT.
const OJT_SHEET_TEXT_W = 1005;

const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18, marginBottom: 16 };
const th = { padding: "9px 12px", textAlign: "left", fontSize: 11, fontWeight: 800, color: "#475569",
             textTransform: "uppercase", letterSpacing: ".05em", background: "#f8fafc",
             borderBottom: "1px solid #e2e8f0", whiteSpace: "nowrap" };
const td = { padding: "8px 12px", borderBottom: "1px solid #f1f5f9", fontSize: 13, color: "#0f172a", verticalAlign: "middle" };
const inp = (on) => ({ width: 110, padding: "6px 8px", borderRadius: 6, fontSize: 13, fontFamily: "inherit",
                       border: `1px solid ${on ? "#2563eb" : "#e2e8f0"}`, background: on ? "#fff" : "#f8fafc",
                       color: "#0f172a", textAlign: "right" });
const btn = (kind, disabled) => ({
  padding: "6px 14px", borderRadius: 6, fontSize: 12, fontWeight: 700, fontFamily: "inherit",
  cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.5 : 1, marginLeft: 6,
  ...(kind === "primary" ? { background: "#16a34a", color: "#fff", border: "1px solid #16a34a" }
                         : { background: "#fff", color: "#334155", border: "1px solid #cbd5e1" }),
});
const str = (v) => (v == null ? "" : String(v));
const fmtTime = (iso) => {                       // 1-Dec-2026: DD-MM-YYYY HH:MM, like every date in MES
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? "" : fmtDateTime(d);
};

const TR_FIELDS = ["cycle_time", "target", "cycle_time2", "target2"];
const TR_REMARKS = ["remark", "remark2"];            // 2026-12-01: text, one per target
const TR_ALL = [...TR_FIELDS, ...TR_REMARKS];
const TR_REMARK_MAX = 60;
const TR_LABEL = { cycle_time: "Cycle time", target: "Target", cycle_time2: "Cycle time 2", target2: "Target 2",
                   remark: "Remark", remark2: "Remark 2" };
const trHas = (r) => TR_ALL.some(f => r[f] != null && r[f] !== "");

function TrackRecordTable({ token, readOnly, say }) {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState("");
  const [edit, setEdit] = useState({});          // line_id -> { cycle_time, target, cycle_time2, target2, remark, remark2 } while editing
  const [busy, setBusy] = useState({});

  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/track-record", token);
      setRows(Array.isArray(r) ? r : []); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message))
        ? "This page becomes active after the next MES-API restart."
        : "Could not load the line list.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);   // eslint-disable-line react-hooks/set-state-in-effect

  const groups = useMemo(() => {
    const g = new Map();
    (rows || []).forEach(r => {
      const z = r.zone_name || "No zone";
      if (!g.has(z)) g.set(z, []);
      g.get(z).push(r);
    });
    return [...g.entries()];
  }, [rows]);

  const startEdit = (r) => setEdit(e => ({ ...e, [r.line_id]: Object.fromEntries(TR_ALL.map(f => [f, str(r[f])])) }));
  const cancel = (id) => setEdit(e => { const n = { ...e }; delete n[id]; return n; });
  const change = (id, k, v) => setEdit(e => ({ ...e, [id]: { ...e[id], [k]: v } }));

  const save = async (r) => {
    const e = edit[r.line_id];
    if (!e) return;
    const num = (v) => (String(v == null ? "" : v).trim() === "" ? null : Number(v));
    const fields = r.pairs === 2 ? TR_FIELDS : TR_FIELDS.slice(0, 2);
    const body = Object.fromEntries(fields.map(f => [f, num(e[f])]));
    for (const [k, v] of Object.entries(body)) {
      if (v != null && (!isFinite(v) || v < 0)) { say(`${TR_LABEL[k]} must be a number of seconds`, "error"); return; }
    }
    (r.pairs === 2 ? TR_REMARKS : TR_REMARKS.slice(0, 1)).forEach(f => {
      body[f] = String(e[f] || "").replace(/\s+/g, " ").trim() || null; });
    setBusy(b => ({ ...b, [r.line_id]: true }));
    try {
      const res = await api.put(`/api/standard-data/track-record/${r.line_id}`, body, token);
      setRows(rs => rs.map(x => (x.line_id === r.line_id
        ? { ...x, ...Object.fromEntries(TR_ALL.map(f => [f, res[f] ?? null])), updated_by: res.updated_by, updated_at: res.updated_at }
        : x)));
      cancel(r.line_id);
      say(`${r.line_name}: saved`);
    } catch (ex) {
      say(String((ex && ex.message) || "Save failed"), "error");
    } finally {
      setBusy(b => ({ ...b, [r.line_id]: false }));
    }
  };
  // 25-Nov-2026: Delete clears the line's values (the line stays).  DELETE /api/... asks the
  // delete password; the server keeps the old values (backup + dated history).
  const remove = async (r) => {
    if (!window.confirm(`Delete the cycle time${r.pairs === 2 ? "s" : ""}, target${r.pairs === 2 ? "s" : ""} and remark${r.pairs === 2 ? "s" : ""} of ${r.line_name}?\n`
      + "Past months keep the values they had.")) return;
    setBusy(b => ({ ...b, [r.line_id]: true }));
    try {
      const res = await api.delete(`/api/standard-data/track-record/${r.line_id}`, token);
      setRows(rs => rs.map(x => (x.line_id === r.line_id
        ? { ...x, ...Object.fromEntries(TR_ALL.map(f => [f, null])),
            updated_by: res && res.updated_by, updated_at: res && res.updated_at }
        : x)));
      say(`${r.line_name}: cycle time and target deleted`);
    } catch (ex) {
      say(String((ex && ex.message) || "Delete failed"), "error");
    } finally {
      setBusy(b => ({ ...b, [r.line_id]: false }));
    }
  };

  if (err) return <div style={{ ...card, color: "#b45309", background: "#fffbeb", borderColor: "#fde68a" }}>{err}</div>;
  if (!rows) return <div style={{ ...card, color: "#64748b" }}>Loading lines…</div>;
  // one input; Loop Pipe rows get two, labelled 1 and 2
  const numIn = (r, e, f) => (
    <input type="number" min="0" step="0.01" disabled={!e} placeholder="—" aria-label={`${r.line_name} ${TR_LABEL[f]}`}
           value={e ? e[f] : str(r[f])} onChange={ev => change(r.line_id, f, ev.target.value)} style={inp(!!e)} />
  );
  const pairCell = (r, e, f1, f2) => (r.pairs === 2
    ? (
      <div style={{ display: "inline-flex", flexDirection: "column", gap: 4, alignItems: "flex-end" }}>
        {[f1, f2].map((f, i) => (
          <label key={f} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11, fontWeight: 800, color: "#64748b" }}>
            {r.pair_labels ? r.pair_labels[i] : i + 1}{numIn(r, e, f)}
          </label>
        ))}
      </div>
    )
    : numIn(r, e, f1));
  // 2026-12-01: the remark beside each target (shown at the right end of its red line on the sheet)
  const remIn = (r, e, f) => (
    <input type="text" maxLength={TR_REMARK_MAX} disabled={!e} placeholder="—" aria-label={`${r.line_name} ${TR_LABEL[f]}`}
           title="Shown in a small box at the right end of the red target line on the Track Record Sheet"
           value={e ? e[f] : str(r[f])} onChange={ev => change(r.line_id, f, ev.target.value)}
           style={{ ...inp(!!e), width: 220, textAlign: "left" }} data-tr-remark={f} />
  );
  const remCell = (r, e) => (r.pairs === 2
    ? (
      <div style={{ display: "inline-flex", flexDirection: "column", gap: 4 }}>
        {TR_REMARKS.map((f, i) => (
          <label key={f} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11, fontWeight: 800, color: "#64748b" }}>
            {r.pair_labels ? r.pair_labels[i] : i + 1}{remIn(r, e, f)}
          </label>
        ))}
      </div>
    )
    : remIn(r, e, "remark"));

  return (
    <div style={{ ...card, padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0" }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>Track Record</div>
        <div style={{ fontSize: 12, color: "#64748b" }}>
          Cycle time and target (seconds) for each line, as printed on the Track Record Sheet.
          Loop Pipe lines have two of each (1 and 2). YWD_SS has OTR and INR, one Track Record Sheet each
          (the INR cycle time gives the INR sheet's working time). A remark shows in a small box at the right end of
          its target's red line on the sheet. A change or a delete applies from the moment it is saved:
          past months keep the values they had.
        </div>
      </div>
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr>
              <th style={th}>Line</th>
              <th style={{ ...th, textAlign: "right" }}>Cycle Time (sec.)</th>
              <th style={{ ...th, textAlign: "right" }}>Target (sec.)</th>
              <th style={th}>Remark</th>
              <th style={th}>Last updated</th>
              {!readOnly && <th style={{ ...th, textAlign: "right" }}>Action</th>}
            </tr>
          </thead>
          <tbody>
            {groups.map(([zone, list]) => [
              <tr key={`z-${zone}`}>
                <td colSpan={readOnly ? 5 : 6} style={{ ...td, background: "#eff6ff", color: "#1e40af", fontWeight: 800,
                                                        fontSize: 12, letterSpacing: ".04em", textTransform: "uppercase" }}>
                  {zone} <span style={{ color: "#64748b", fontWeight: 600 }}>· {list.length}</span>
                  {list.some(x => x.pairs === 2 && !x.pair_labels) && (
                    <span style={{ color: "#64748b", fontWeight: 600, textTransform: "none", letterSpacing: 0 }}>
                      {" "}· 2 cycle times and 2 targets per line</span>
                  )}
                  {list.some(x => x.pair_labels) && (
                    <span style={{ color: "#64748b", fontWeight: 600, textTransform: "none", letterSpacing: 0 }}>
                      {" "}· {list.filter(x => x.pair_labels).map(x => x.line_name).join(", ")}: OTR and INR</span>
                  )}
                </td>
              </tr>,
              ...list.map(r => {
                const e = edit[r.line_id];
                const on = !!e;
                const dirty = on && TR_ALL.some(f => e[f] !== str(r[f]));
                return (
                  <tr key={r.line_id}>
                    <td style={{ ...td, fontWeight: 700 }}>{r.line_name}</td>
                    <td style={{ ...td, textAlign: "right" }}>{pairCell(r, e, "cycle_time", "cycle_time2")}</td>
                    <td style={{ ...td, textAlign: "right" }}>{pairCell(r, e, "target", "target2")}</td>
                    <td style={td}>{remCell(r, e)}</td>
                    <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                      {r.updated_at ? `${fmtTime(r.updated_at)}${r.updated_by ? ` · ${r.updated_by}` : ""}` : "—"}
                    </td>
                    {!readOnly && (
                      <td style={{ ...td, textAlign: "right", whiteSpace: "nowrap" }}>
                        {on
                          ? <button onClick={() => cancel(r.line_id)} style={btn("ghost", busy[r.line_id])}
                                    disabled={busy[r.line_id]}>Cancel</button>
                          : <button onClick={() => startEdit(r)} style={btn("ghost", false)}>Edit</button>}
                        <button onClick={() => save(r)} style={btn("primary", !dirty || busy[r.line_id])}
                                disabled={!dirty || busy[r.line_id]}>{busy[r.line_id] ? "Saving…" : "Save"}</button>
                        <button data-delete onClick={() => remove(r)} disabled={on || busy[r.line_id] || !trHas(r)}
                                title={trHas(r) ? "Delete this line's cycle time, target and remark" : "Nothing to delete"}
                                style={{ ...btn("ghost", on || busy[r.line_id] || !trHas(r)), color: "#b91c1c", borderColor: "#fecaca" }}>
                          Delete</button>
                      </td>
                    )}
                  </tr>
                );
              }),
            ])}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Work Centre (19-Nov-2026) ────────────────────────────────────────────
// One work-centre code per line, the same value the PEFF "Work Center" page
// sets and the PEFF sheet prints (A / B added per shift).  Rows = the lines
// that have a code; "Add line" picks a line without one.  Edit changes the
// code, Delete removes it from the line (the line itself stays).
const WC_RE = /^[A-Z0-9][A-Z0-9_-]{1,15}$/;
const wcInp = (on) => ({ ...inp(on), width: 150, textAlign: "left", fontFamily: "monospace", textTransform: "uppercase" });

function WorkCenterTable({ token, readOnly, say }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [edit, setEdit] = useState({});          // line_id -> code while editing
  const [busy, setBusy] = useState({});
  const [adding, setAdding] = useState(null);    // { line_id, work_center } while adding
  const [q, setQ] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/work-center", token);
      setData(r && Array.isArray(r.rows) ? r : { rows: [], lines_free: [], choices: [] }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message))
        ? "This page becomes active after the next MES-API restart."
        : "Could not load the work centres.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);   // eslint-disable-line react-hooks/set-state-in-effect

  const rows = data ? data.rows : [];
  const ql = q.trim().toLowerCase();
  const shown = ql ? rows.filter(r => [r.line_name, r.zone_name, r.work_center].some(v => String(v || "").toLowerCase().includes(ql))) : rows;
  const groups = useMemo(() => {
    const g = new Map();
    shown.forEach(r => { const z = r.zone_name || "No zone"; if (!g.has(z)) g.set(z, []); g.get(z).push(r); });
    return [...g.entries()];
  }, [shown]);
  const freeGroups = useMemo(() => {
    const g = new Map();
    ((data && data.lines_free) || []).forEach(r => { const z = r.zone_name || "No zone"; if (!g.has(z)) g.set(z, []); g.get(z).push(r); });
    return [...g.entries()];
  }, [data]);

  const check = (code) => {
    const c = String(code || "").trim().toUpperCase();
    if (!WC_RE.test(c)) { say("Work centre code: 2-16 letters / digits, e.g. Q31S01", "error"); return null; }
    return c;
  };
  const put = async (lineId, code, label) => {
    setBusy(b => ({ ...b, [lineId]: true }));
    try {
      await api.put(`/api/standard-data/work-center/${lineId}`, { work_center: code }, token);
      say(`${label}: ${code} saved`);
      return true;
    } catch (ex) { say(String((ex && ex.message) || "Save failed"), "error"); return false; }
    finally { setBusy(b => ({ ...b, [lineId]: false })); }
  };
  const save = async (r) => {
    const c = check(edit[r.line_id]); if (!c) return;
    if (await put(r.line_id, c, r.line_name)) { setEdit(e => { const n = { ...e }; delete n[r.line_id]; return n; }); load(); }
  };
  const remove = async (r) => {
    if (!window.confirm(`Remove work centre ${r.work_center} from ${r.line_name}?\nThe PEFF sheet of this line will show no work centre until one is set again.`)) return;
    setBusy(b => ({ ...b, [r.line_id]: true }));
    try {
      await api.delete(`/api/standard-data/work-center/${r.line_id}`, token);
      say(`${r.line_name}: work centre removed`); load();
    } catch (ex) { say(String((ex && ex.message) || "Delete failed"), "error"); }
    finally { setBusy(b => ({ ...b, [r.line_id]: false })); }
  };
  const addSave = async () => {
    if (!adding || !adding.line_id) { say("Select the line", "error"); return; }
    const c = check(adding.work_center); if (!c) return;
    const ln = ((data && data.lines_free) || []).find(x => String(x.line_id) === String(adding.line_id));
    if (await put(Number(adding.line_id), c, ln ? ln.line_name : "Line")) { setAdding(null); load(); }
  };

  if (err) return <div style={{ ...card, color: "#b45309", background: "#fffbeb", borderColor: "#fde68a" }}>{err}</div>;
  if (!data) return <div style={{ ...card, color: "#64748b" }}>Loading work centres…</div>;
  const cols = readOnly ? 3 : 4;

  return (
    <div style={{ ...card, padding: 0, overflow: "hidden" }}>
      <datalist id="std-wc-choices">{(data.choices || []).map(c => <option key={c} value={c} />)}</datalist>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0", display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div style={{ flex: "1 1 260px" }}>
          <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>Work Centre</div>
          <div style={{ fontSize: 12, color: "#64748b" }}>
            Work-centre code of each line. The PEFF sheet prints it with the shift letter (A / B); the PEFF Work Center page shows the same value.
            A change applies from the moment it is saved: shifts that already ended keep the code they had.
          </div>
        </div>
        <input value={q} onChange={e => setQ(e.target.value)} placeholder="Search line / zone / code…"
               style={{ padding: "7px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 13, width: 220, maxWidth: "100%" }} />
        <span style={{ fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
          {rows.length} line{rows.length === 1 ? "" : "s"} · {(data.lines_free || []).length} without
        </span>
        {!readOnly && (
          <button onClick={() => setAdding(a => (a ? null : { line_id: "", work_center: "" }))}
                  style={{ ...btn("primary", false), background: "#2563eb", borderColor: "#2563eb", marginLeft: 0 }}>
            {adding ? "Close" : "+ Add line"}
          </button>
        )}
      </div>
      {adding && !readOnly && (
        <div style={{ padding: "12px 18px", borderBottom: "1px solid #e2e8f0", background: "#f8fafc",
                      display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <select value={adding.line_id} onChange={e => setAdding(a => ({ ...a, line_id: e.target.value }))}
                  style={{ padding: "7px 10px", border: "1px solid #cbd5e1", borderRadius: 6, fontSize: 13, minWidth: 220 }}>
            <option value="">Select line…</option>
            {freeGroups.map(([z, list]) => (
              <optgroup key={z} label={z}>
                {list.map(l => <option key={l.line_id} value={l.line_id}>{l.line_name}</option>)}
              </optgroup>
            ))}
          </select>
          <input list="std-wc-choices" value={adding.work_center} placeholder="e.g. Q31S01"
                 onChange={e => setAdding(a => ({ ...a, work_center: e.target.value.toUpperCase() }))}
                 onKeyDown={e => { if (e.key === "Enter") addSave(); }} style={wcInp(true)} />
          <button onClick={addSave} disabled={busy[adding.line_id]}
                  style={btn("primary", busy[adding.line_id])}>{busy[adding.line_id] ? "Saving…" : "Save"}</button>
          <button onClick={() => setAdding(null)} style={btn("ghost", false)}>Cancel</button>
          {(data.lines_free || []).length === 0 && <span style={{ fontSize: 12, color: "#64748b" }}>Every line already has a work centre.</span>}
        </div>
      )}
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr>
              <th style={th}>Line</th>
              <th style={th}>Work Centre</th>
              <th style={th}>Last updated</th>
              {!readOnly && <th style={{ ...th, textAlign: "right" }}>Action</th>}
            </tr>
          </thead>
          <tbody>
            {groups.length === 0 && (
              <tr><td colSpan={cols} style={{ ...td, color: "#64748b", textAlign: "center", padding: 20 }}>
                {ql ? "No line matches the search." : "No work centre set yet — use + Add line."}
              </td></tr>
            )}
            {groups.map(([zone, list]) => [
              <tr key={`z-${zone}`}>
                <td colSpan={cols} style={{ ...td, background: "#eff6ff", color: "#1e40af", fontWeight: 800,
                                            fontSize: 12, letterSpacing: ".04em", textTransform: "uppercase" }}>
                  {zone} <span style={{ color: "#64748b", fontWeight: 600 }}>· {list.length}</span>
                </td>
              </tr>,
              ...list.map(r => {
                const on = edit[r.line_id] !== undefined;
                const dirty = on && String(edit[r.line_id]).trim().toUpperCase() !== r.work_center;
                return (
                  <tr key={r.line_id}>
                    <td style={{ ...td, fontWeight: 700 }}>{r.line_name}</td>
                    <td style={td}>
                      <input list="std-wc-choices" disabled={!on} value={on ? edit[r.line_id] : r.work_center}
                             onChange={ev => { const v = ev.target.value.toUpperCase(); setEdit(e => ({ ...e, [r.line_id]: v })); }}
                             onKeyDown={ev => { if (ev.key === "Enter" && dirty) save(r); }} style={wcInp(on)} />
                    </td>
                    <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                      {r.updated_at ? `${fmtTime(r.updated_at)}${r.updated_by ? ` · ${r.updated_by}` : ""}` : "—"}
                    </td>
                    {!readOnly && (
                      <td style={{ ...td, textAlign: "right", whiteSpace: "nowrap" }}>
                        {on
                          ? <button onClick={() => setEdit(e => { const n = { ...e }; delete n[r.line_id]; return n; })}
                                    style={btn("ghost", busy[r.line_id])} disabled={busy[r.line_id]}>Cancel</button>
                          : <button onClick={() => setEdit(e => ({ ...e, [r.line_id]: r.work_center }))} style={btn("ghost", false)}>Edit</button>}
                        {on
                          ? <button onClick={() => save(r)} style={btn("primary", !dirty || busy[r.line_id])}
                                    disabled={!dirty || busy[r.line_id]}>{busy[r.line_id] ? "Saving…" : "Save"}</button>
                          : <button data-delete onClick={() => remove(r)} disabled={busy[r.line_id]}
                                    style={{ ...btn("ghost", busy[r.line_id]), color: "#b91c1c", borderColor: "#fecaca" }}>Delete</button>}
                      </td>
                    )}
                  </tr>
                );
              }),
            ])}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Retro (25-Nov-2026) ──────────────────────────────────────────────────
// Retro-check parameters of each machine: M/C No. | M/C Name | Parameter |
// Specification.  The machine is picked from the maintenance master (zone →
// line → machine no.) and its name comes from there.  A machine can have any
// number of parameters ("+ Add parameter").  Edit / Delete per parameter;
// Delete goes through the delete password (DELETE /api/...).  Everything in
// CAPITALS (the Specification as typed, 19-Dec); the breakdown slip's Retro check sheet fills its SPEC rows from here
// for the slip's machine (first RETRO_SHEET_ROWS parameters).
const RETRO_SHEET_ROWS = 11;
const UP = (v) => String(v || "").toUpperCase();
// 19-Dec-2026 (operator: "Specifications me lower case font bhi allow kar de"): the Specification is kept
// as typed (0.30 ~ 0.35 MPa), on the retro sheet too; the Parameter stays in CAPITALS.
const SP = (v) => String(v || "").replace(/\s+/g, " ").trim();
const lab = { display: "flex", flexDirection: "column", gap: 4, fontSize: 11, fontWeight: 800, color: "#475569",
              textTransform: "uppercase", letterSpacing: ".04em" };
const sel = { padding: "7px 10px", border: "1px solid #cbd5e1", borderRadius: 6, fontSize: 13, fontFamily: "inherit",
              minWidth: 180, background: "#fff", color: "#0f172a", textTransform: "none", letterSpacing: 0, fontWeight: 500 };
const tInp = (on, w) => ({ ...inp(on), width: w || "100%", minWidth: 140, textAlign: "left", textTransform: "uppercase" });
const sInp = (on, w) => ({ ...tInp(on, w), textTransform: "none" });   // Specification: as typed
// 19-Dec-2026: a box inside the Retro table may shrink with its column, so Save never goes off the right edge
const cellInp = (s) => ({ ...s, minWidth: 0, boxSizing: "border-box" });
// 25-Nov (operator): a new row's Specification starts with "±" (the user may delete it);
// a Specification that is only "±" counts as empty
const SPEC_START = "±";
const blank = () => ({ parameter: "", specification: SPEC_START });
const specEmpty = (v) => !UP(v).replace(/±/g, "").trim();
// 25-Nov (operator): many lines now (every seat-slider line) → one line at a time,
// picked from a chip bar; the last pick is remembered in this browser.
const ALL_LINES = "__all__";
const LINE_KEY = "std-retro-line";
// 25-Dec-2026 (operator: "sub assy zone me 4 way ync and 6 way yra ke liye otr and inr ke liye alag se bana de"): on
// SA_4W_YNC / SA_6W_YRA each machine has an OTR and an INR set (r.variant); each set is its own line chip
// ("SA_4W_YNC · OTR") and the breakdown slip's retro sheet takes the set of the slip's model.
const lineOf = (r) => (r.line_name ? (r.variant ? `${r.line_name} · ${r.variant}` : r.line_name) : "No line");
const mcTag = (mno, v) => (v ? `${mno} (${v})` : mno);
const BOTH = "BOTH";
const chip = (on, dim) => ({
  display: "inline-flex", alignItems: "center", gap: 6, padding: "5px 12px", borderRadius: 999,
  fontSize: 12.5, fontWeight: 700, cursor: "pointer", fontFamily: "inherit", whiteSpace: "nowrap",
  border: `1.5px solid ${on ? "#2563eb" : "#e2e8f0"}`, background: on ? "#eff6ff" : "#fff",
  color: on ? "#1e40af" : "#0f172a", opacity: dim && !on ? 0.45 : 1,
});

// 5-Dec-2026 (operator): per parameter, how the retro sheet's OBSERVATION boxes are filled.
// BEFORE: "-" = the three boxes start with "-" (then typed like AFTER / END) | OK / NG = picked |
// Number = numbers only, no "-" (5-Dec evening).
// AFTER / END: Number = numbers only | Text = any text | OK / NG = AFTER picked, END typed.
// Auto (nothing set) = from the specification, as the sheet did until now (RetroSheet retroNumSpec).
const B_LABEL = { dash: "– (dash)", okng: "OK / NG", number: "Number" };
const V_LABEL = { number: "Number", text: "Text", okng: "OK / NG" };
const autoMode = (r) => {
  const num = retroNumSpec(`${r.parameter} : ${r.specification}`);
  return { b: num ? "dash" : "okng", v: num ? "number" : "okng" };
};
const modeSel = (set) => ({ padding: "4px 6px", borderRadius: 6, fontSize: 12, fontFamily: "inherit", cursor: "pointer",
                            border: `1.5px solid ${set ? "#2563eb" : "#cbd5e1"}`, background: set ? "#eff6ff" : "#fff",
                            color: set ? "#1e40af" : "#475569", fontWeight: set ? 700 : 500, maxWidth: 130 });

function RetroItems({ items, onChange, onEnter }) {
  const set = (i, k, v) => onChange(items.map((x, j) => (j === i ? { ...x, [k]: v } : x)));
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 10 }}>
      {items.map((it, i) => (
        <div key={i} style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ width: 22, fontSize: 12, color: "#64748b", textAlign: "right" }}>{i + 1}.</span>
          <input value={it.parameter} placeholder="Parameter" maxLength={200} onChange={e => set(i, "parameter", UP(e.target.value))}
                 onKeyDown={e => { if (e.key === "Enter") onEnter(); }} style={tInp(true, 260)} />
          <input value={it.specification} placeholder="Specification" maxLength={200} onChange={e => set(i, "specification", e.target.value)}
                 onKeyDown={e => { if (e.key === "Enter") onEnter(); }} style={sInp(true, 260)} data-spec-input="" />
          {items.length > 1 && (
            <button type="button" data-delete title="Remove this row" onClick={() => onChange(items.filter((_x, j) => j !== i))}
                    style={{ ...btn("ghost", false), marginLeft: 0, padding: "5px 10px", color: "#b91c1c", borderColor: "#fecaca" }}>✕</button>
          )}
        </div>
      ))}
    </div>
  );
}

function RetroTable({ token, readOnly, say }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [q, setQ] = useState("");
  const [edit, setEdit] = useState({});          // id -> { parameter, specification } while editing
  const [busy, setBusy] = useState({});
  const [more, setMore] = useState(null);        // { machine_no, parameter, specification }: "+ Add parameter" on a listed machine
  const [adding, setAdding] = useState(null);    // { zone, line, machine_no, items }: "+ Add machine"
  const [zones, setZones] = useState(null);
  const [lineMap, setLineMap] = useState({});    // zone -> master lines
  const [mcMap, setMcMap] = useState({});        // line -> master machines
  const [pick, setPick] = useState(() => { try { return localStorage.getItem(LINE_KEY) || ""; } catch { return ""; } });
  const choose = (k) => { setPick(k); try { localStorage.setItem(LINE_KEY, k); } catch { /* storage blocked: pick lasts this visit */ } };

  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/retro", token);
      setData(r && Array.isArray(r.rows) ? r : { rows: [] }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message))
        ? "This page becomes active after the next MES-API restart."
        : "Could not load the retro parameters.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);

  // maintenance master lists, fetched once each while "+ Add machine" is open
  const zone = adding ? adding.zone : "", line = adding ? adding.line : "";
  useEffect(() => {
    if (!adding || zones) return;
    api.get("/api/machines/master/zones", token).then(z => setZones(Array.isArray(z) ? z : [])).catch(() => setZones([]));
  }, [adding, zones, token]);
  useEffect(() => {
    if (!zone || lineMap[zone]) return;
    api.get(`/api/machines/master/lines?zone=${encodeURIComponent(zone)}`, token)
      .then(l => setLineMap(m => ({ ...m, [zone]: Array.isArray(l) ? l : [] }))).catch(() => setLineMap(m => ({ ...m, [zone]: [] })));
  }, [zone, lineMap, token]);
  useEffect(() => {
    if (!line || mcMap[line]) return;
    api.get(`/api/machines/master/machines?line=${encodeURIComponent(line)}`, token)
      .then(l => setMcMap(m => ({ ...m, [line]: Array.isArray(l) ? l : [] }))).catch(() => setMcMap(m => ({ ...m, [line]: [] })));
  }, [line, mcMap, token]);
  const lines = (zone && lineMap[zone]) || [];
  const machines = (line && mcMap[line]) || [];
  const picked = adding ? machines.find(m => m.machine_no === adding.machine_no) : null;

  const rows = useMemo(() => (data ? data.rows : []), [data]);
  const ql = q.trim().toLowerCase();
  const matches = useMemo(() => (ql
    ? rows.filter(r => [r.machine_no, r.machine_name, r.line_name, r.zone_name, r.parameter, r.specification]
        .some(v => String(v || "").toLowerCase().includes(ql)))
    : rows), [rows, ql]);
  const lineList = useMemo(() => {           // lines in the server's zone → line order, with counts
    const m = new Map();
    rows.forEach(r => {
      const k = lineOf(r);
      if (!m.has(k)) m.set(k, { line: k, zone: r.zone_name || "No zone", raw: r, mcs: new Set(), n: 0, hit: 0 });
      const x = m.get(k); x.mcs.add(r.machine_no); x.n += 1;
    });
    matches.forEach(r => { const x = m.get(lineOf(r)); if (x) x.hit += 1; });
    return [...m.values()];
  }, [rows, matches]);
  const zoneList = useMemo(() => {
    const z = new Map();
    lineList.forEach(l => { if (!z.has(l.zone)) z.set(l.zone, []); z.get(l.zone).push(l); });
    return [...z.entries()];
  }, [lineList]);
  const curLine = pick === ALL_LINES || lineList.some(l => l.line === pick)
    ? pick : (lineList.length ? lineList[0].line : ALL_LINES);
  const curInfo = lineList.find(l => l.line === curLine);
  const shown = useMemo(() => (curLine === ALL_LINES ? matches : matches.filter(r => lineOf(r) === curLine)),
    [matches, curLine]);
  const groups = useMemo(() => {            // zone · line → machine → parameters
    const g = new Map();
    shown.forEach(r => {
      const k = `${r.zone_name || "No zone"} · ${lineOf(r)}`;
      if (!g.has(k)) g.set(k, new Map());
      const mm = g.get(k);
      if (!mm.has(r.machine_no)) mm.set(r.machine_no, []);
      mm.get(r.machine_no).push(r);
    });
    return [...g.entries()].map(([k, mm]) => [k, [...mm.entries()]]);
  }, [shown]);
  const nMc = useMemo(() => new Set(rows.map(r => r.machine_no)).size, [rows]);
  const vLines = (data && data.variant_lines) || {};
  const setsOf = (ln) => vLines[UP(ln)] || null;          // ["OTR", "INR"] on a split line
  const have = (mno, v) => rows.filter(r => r.machine_no === mno && (!v || v === BOTH || (r.variant || "") === v)).length;

  // 25-Dec: variant = the model set (OTR / INR) on a split line; "BOTH" saves the same rows in each set
  const post = async (mno, items, key, variant) => {
    const clean = items.map(i => ({ parameter: UP(i.parameter).trim(), specification: SP(i.specification) }));
    const bad = clean.findIndex(i => !i.parameter || specEmpty(i.specification));
    if (bad >= 0) { say(`Row ${bad + 1}: fill both Parameter and Specification`, "error"); return false; }
    setBusy(b => ({ ...b, [key]: true }));
    const sets = variant === BOTH ? (setsOf(adding && adding.line) || []) : [variant || null];
    const done = [];
    try {
      for (const v of sets) {
        const r = await api.post("/api/standard-data/retro", { machine_no: mno, items: clean, ...(v ? { variant: v } : {}) }, token);
        done.push(`${mcTag(mno, v)}: ${(r && r.rows && r.rows.length) || clean.length} parameter${clean.length === 1 ? "" : "s"} saved`);
      }
      say(done.join(" · ")); load(); return true;
    } catch (ex) {
      say((done.length ? done.join(" · ") + " · " : "") + String((ex && ex.message) || "Save failed"), "error");
      if (done.length) load();
      return false;
    }
    finally { setBusy(b => ({ ...b, [key]: false })); }
  };
  const saveAdd = async () => {
    if (!adding || !adding.machine_no) { say("Select the machine (zone → line → M/C No.)", "error"); return; }
    const sets = setsOf(adding.line);
    if (sets && !adding.variant) { say(`${adding.line}: pick the model set (${sets.join(" / ")})`, "error"); return; }
    const v = sets ? adding.variant : null;
    if (await post(adding.machine_no, adding.items, "add", v)) {
      // show the line (and set) just added to
      if (adding.line && curLine !== ALL_LINES) choose(v && v !== BOTH ? `${adding.line} · ${v}` : (sets ? `${adding.line} · ${sets[0]}` : adding.line));
      setAdding(null);
    }
  };
  const saveMore = async () => {
    if (more && await post(more.machine_no, [more], `more-${more.machine_no}|${more.variant || ""}`, more.variant)) setMore(null);
  };
  const saveEdit = async (r) => {
    const e = edit[r.id]; if (!e) return;
    const body = { parameter: UP(e.parameter).trim(), specification: SP(e.specification) };
    if (!body.parameter || specEmpty(body.specification)) { say("Fill both Parameter and Specification", "error"); return; }
    setBusy(b => ({ ...b, [r.id]: true }));
    try {
      await api.put(`/api/standard-data/retro/${r.id}`, body, token);
      setEdit(x => { const n = { ...x }; delete n[r.id]; return n; });
      say(`${mcTag(r.machine_no, r.variant)}: ${body.parameter} saved`); load();
    } catch (ex) { say(String((ex && ex.message) || "Save failed"), "error"); }
    finally { setBusy(b => ({ ...b, [r.id]: false })); }
  };
  const setMode = async (r, k, val) => {
    const b = k === "b" ? val : (r.before_mode || "auto");
    const v = k === "v" ? val : (r.value_mode || "auto");
    const key = `m${r.id}`;
    const nb = b === "auto" ? null : b, nv = v === "auto" ? null : v;
    setData(d => ({ ...d, rows: d.rows.map(x => (x.id === r.id ? { ...x, before_mode: nb, value_mode: nv } : x)) }));
    setBusy(x => ({ ...x, [key]: true }));
    try {
      await api.put(`/api/standard-data/retro/${r.id}/mode`, { before: b, value: v }, token);
      const a = autoMode(r);
      say(`${mcTag(r.machine_no, r.variant)}: ${r.parameter} · Before ${B_LABEL[nb || a.b]}${nb ? "" : " (auto)"} · After / End ${V_LABEL[nv || a.v]}${nv ? "" : " (auto)"}`);
    } catch (ex) { say(String((ex && ex.message) || "Save failed"), "error"); }
    finally { setBusy(x => ({ ...x, [key]: false })); load(); }
  };
  // 2026-12-07 (operator: "parameter ko move karne ka option … sequence change kar sakoon") — one place up /
  // down within the machine; the retro sheet's SPEC rows follow this order (sheets already saved keep theirs).
  const move = async (r, list, i, dir) => {
    const j = dir === "up" ? i - 1 : i + 1;
    if (j < 0 || j >= list.length) return;
    const other = list[j], key = `mv${r.machine_no}|${r.variant || ""}`;
    setData(d => {
      const rs = [...d.rows];
      const a = rs.findIndex(x => x.id === r.id), b = rs.findIndex(x => x.id === other.id);
      if (a < 0 || b < 0) return d;
      [rs[a], rs[b]] = [rs[b], rs[a]];
      return { ...d, rows: rs };
    });
    setBusy(x => ({ ...x, [key]: true }));
    try {
      await api.put(`/api/standard-data/retro/${r.id}/move`, { dir }, token);
      say(`${mcTag(r.machine_no, r.variant)}: ${r.parameter} moved ${dir} (now no. ${j + 1})`);
    } catch (ex) { say(String((ex && ex.message) || "Move failed"), "error"); }
    finally { setBusy(x => ({ ...x, [key]: false })); load(); }
  };
  const remove = async (r) => {
    if (!window.confirm(`Delete parameter "${r.parameter}" (${r.specification}) of ${mcTag(r.machine_no, r.variant)}?`)) return;
    setBusy(b => ({ ...b, [r.id]: true }));
    try {
      await api.delete(`/api/standard-data/retro/${r.id}`, token);
      say(`${mcTag(r.machine_no, r.variant)}: ${r.parameter} deleted`); load();
    } catch (ex) { say(String((ex && ex.message) || "Delete failed"), "error"); }
    finally { setBusy(b => ({ ...b, [r.id]: false })); }
  };

  if (err) return <div style={{ ...card, color: "#b45309", background: "#fffbeb", borderColor: "#fde68a" }}>{err}</div>;
  if (!data) return <div style={{ ...card, color: "#64748b" }}>Loading retro parameters…</div>;
  const cols = readOnly ? 7 : 8;

  return (
    <div style={{ ...card, padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0", display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div style={{ flex: "1 1 260px" }}>
          <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>Retro</div>
          <div style={{ fontSize: 12, color: "#64748b" }}>
            Retro-check parameters and their specification for each machine. The machine is picked from the maintenance
            master; its name fills in by itself. The breakdown slip&apos;s Retro check sheet fills its SPEC. (PROCESS &amp; PRODUCT)
            rows from here for the slip&apos;s machine (first {RETRO_SHEET_ROWS}; a sheet already started keeps its rows).
          </div>
          <div style={{ fontSize: 12, color: "#64748b", marginTop: 4 }}>
            <b>Before</b> and <b>After / End</b> set how each parameter&apos;s boxes are filled on the retro sheet: – starts the
            BEFORE boxes with &quot;-&quot;; OK / NG is picked; Number takes numbers only (in Before: no &quot;-&quot;); Text takes any text (with OK / NG,
            END stays typed). Auto follows the specification: a measured value gets – and Number, anything else OK / NG.
          </div>
          {Object.keys(vLines).length > 0 && (
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 4 }}>
              <b>{Object.keys(vLines).join(" and ")}</b> keep a separate set per model ({[...new Set(Object.values(vLines).flat())].join(" / ")}):
              the retro sheet takes the set of the breakdown slip&apos;s model.
            </div>
          )}
        </div>
        <input value={q} onChange={e => setQ(e.target.value)} placeholder="Search machine / parameter…"
               style={{ padding: "7px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 13, width: 220, maxWidth: "100%" }} />
        <span style={{ fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
          {lineList.length > 1 ? `${lineList.length} lines · ` : ""}{nMc} machine{nMc === 1 ? "" : "s"} · {rows.length} parameter{rows.length === 1 ? "" : "s"}
        </span>
        {!readOnly && (
          <button onClick={() => setAdding(a => (a ? null : {
                    zone: (curInfo && curInfo.raw.zone_name) || "", line: (curInfo && curInfo.raw.line_name) || "",
                    variant: (curInfo && curInfo.raw.variant) || "", machine_no: "", items: [blank()] }))}
                  style={{ ...btn("primary", false), background: "#2563eb", borderColor: "#2563eb", marginLeft: 0 }}>
            {adding ? "Close" : "+ Add machine"}
          </button>
        )}
      </div>
      {lineList.length > 1 && (
        <div style={{ padding: "10px 18px", borderBottom: "1px solid #e2e8f0", display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <button onClick={() => choose(ALL_LINES)} style={chip(curLine === ALL_LINES, false)}
                  title={`All ${lineList.length} lines, ${rows.length} parameters`}>
            All lines
            <span style={{ fontSize: 11, fontWeight: 600, color: "#64748b" }}>{ql ? `${matches.length} found` : rows.length}</span>
          </button>
          {zoneList.map(([zn, ls]) => [
            <span key={`z-${zn}`} style={{ fontSize: 11, fontWeight: 800, color: "#64748b", letterSpacing: ".04em",
                                         textTransform: "uppercase", margin: "0 2px 0 10px" }}>{zn}</span>,
            ...ls.map(l => (
              <button key={l.line} onClick={() => choose(l.line)} style={chip(curLine === l.line, ql && !l.hit)}
                      title={`${l.line}: ${l.mcs.size} machine${l.mcs.size === 1 ? "" : "s"}, ${l.n} parameter${l.n === 1 ? "" : "s"}`}>
                {l.line}
                <span style={{ fontSize: 11, fontWeight: 600, color: curLine === l.line ? "#2563eb" : "#64748b" }}>
                  {ql ? `${l.hit} found` : l.n}
                </span>
              </button>
            )),
          ])}
        </div>
      )}
      {data.master_ok === false && (
        <div style={{ padding: "8px 18px", fontSize: 12, color: "#b45309", background: "#fffbeb", borderBottom: "1px solid #fde68a" }}>
          The maintenance master could not be read just now: machine names are shown as last saved.
        </div>
      )}
      {adding && !readOnly && (
        <div style={{ padding: "12px 18px", borderBottom: "1px solid #e2e8f0", background: "#f8fafc" }}>
          <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
            <label style={lab}>Zone
              <ZoneSelect value={adding.zone} style={sel}
                      onChange={e => setAdding(a => ({ ...a, zone: e.target.value, line: "", variant: "", machine_no: "" }))}>
                <option value="">{zones ? "Select zone…" : "Loading…"}</option>
                {(zones || []).map(z => <option key={z.zone_name} value={z.zone_name}>{z.zone_name}</option>)}
              </ZoneSelect>
            </label>
            <label style={lab}>Line
              <select value={adding.line} disabled={!adding.zone} style={sel}
                      onChange={e => setAdding(a => ({ ...a, line: e.target.value, machine_no: "",
                                                        variant: (setsOf(e.target.value) || []).includes(a.variant) ? a.variant : "" }))}>
                <option value="">{adding.zone ? "Select line…" : "Pick the zone first"}</option>
                {lines.map(l => <option key={l.line_name} value={l.line_name}>{l.line_name}</option>)}
              </select>
            </label>
            <label style={lab}>M/C No.
              <select value={adding.machine_no} disabled={!adding.line} style={sel}
                      onChange={e => setAdding(a => ({ ...a, machine_no: e.target.value }))}>
                <option value="">{adding.line ? "Select machine…" : "Pick the line first"}</option>
                {machines.map(m => (
                  <option key={m.machine_no} value={m.machine_no}>
                    {m.machine_no} — {m.master_name}{have(m.machine_no, adding.variant) ? ` · ${have(m.machine_no, adding.variant)} set` : ""}
                  </option>
                ))}
              </select>
            </label>
            <label style={lab}>M/C Name
              <input readOnly value={picked ? picked.master_name : ""} placeholder="Fills in from the M/C No."
                     style={{ ...tInp(false, 240), background: "#f1f5f9" }} />
            </label>
            {setsOf(adding.line) && (
              <label style={lab}>Model
                <select value={adding.variant || ""} style={{ ...sel, minWidth: 150 }}
                        onChange={e => setAdding(a => ({ ...a, variant: e.target.value }))}>
                  <option value="">Select model…</option>
                  {setsOf(adding.line).map(v => <option key={v} value={v}>{v}</option>)}
                  <option value={BOTH}>Both ({setsOf(adding.line).join(" + ")})</option>
                </select>
              </label>
            )}
          </div>
          {adding.machine_no && have(adding.machine_no, setsOf(adding.line) ? adding.variant || BOTH : "") > 0 && (() => {
            const v = setsOf(adding.line) ? adding.variant : "";
            const n = have(adding.machine_no, v || BOTH);
            return (
              <div style={{ fontSize: 12, color: "#1e40af", marginTop: 8 }}>
                {v && v !== BOTH ? mcTag(adding.machine_no, v) : adding.machine_no} already has {n} parameter{n === 1 ? "" : "s"}
                {setsOf(adding.line) && (!v || v === BOTH) ? ` (${setsOf(adding.line).map(x => `${x} ${have(adding.machine_no, x)}`).join(", ")})` : ""}; these are added to {n === 1 ? "it" : "them"}.
              </div>
            );
          })()}
          <RetroItems items={adding.items} onChange={items => setAdding(a => ({ ...a, items }))} onEnter={saveAdd} />
          <div style={{ marginTop: 10, display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button onClick={() => setAdding(a => ({ ...a, items: [...a.items, blank()] }))}
                    style={{ ...btn("ghost", false), marginLeft: 0 }}>+ Add parameter</button>
            <button onClick={saveAdd} disabled={busy.add} style={btn("primary", busy.add)}>{busy.add ? "Saving…" : "Save"}</button>
            <button onClick={() => setAdding(null)} style={btn("ghost", false)}>Cancel</button>
          </div>
        </div>
      )}
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr>
              <th style={th}>M/C No.</th>
              <th style={th}>M/C Name</th>
              <th style={th}>Parameter</th>
              <th style={th}>Specification</th>
              <th style={th} title="How the retro sheet's three BEFORE boxes are filled">Before</th>
              <th style={th} title="How the retro sheet's AFTER and END boxes are filled">After / End</th>
              <th style={th}>Last updated</th>
              {!readOnly && <th style={{ ...th, textAlign: "right" }}>Action</th>}
            </tr>
          </thead>
          <tbody>
            {groups.length === 0 && (
              <tr><td colSpan={cols} style={{ ...td, color: "#64748b", textAlign: "center", padding: 20 }}>
                {ql && matches.length
                  ? `Nothing in ${curLine} matches the search: ${matches.length} found in other lines (see the counts above).`
                  : ql ? "Nothing matches the search." : readOnly ? "No retro parameters yet." : "No retro parameters yet — use + Add machine."}
              </td></tr>
            )}
            {groups.map(([gk, mcs]) => [
              <tr key={`g-${gk}`}>
                <td colSpan={cols} style={{ ...td, background: "#eff6ff", color: "#1e40af", fontWeight: 800,
                                            fontSize: 12, letterSpacing: ".04em", textTransform: "uppercase" }}>
                  {gk} <span style={{ color: "#64748b", fontWeight: 600 }}>· {mcs.length} machine{mcs.length === 1 ? "" : "s"}</span>
                </td>
              </tr>,
              ...mcs.flatMap(([mno, list]) => {
                const mv = list[0].variant || "";            // 25-Dec: this block's model set ("" = every model)
                const open = more && more.machine_no === mno && (more.variant || "") === mv;
                const span = list.length + (open ? 1 : 0);
                const mcCells = (
                  [<td key="no" rowSpan={span} style={{ ...td, fontWeight: 700, fontFamily: "monospace", whiteSpace: "nowrap", verticalAlign: "top",
                                                       borderRight: "1px solid #f1f5f9" }}>{mno}</td>,
                   <td key="nm" rowSpan={span} style={{ ...td, verticalAlign: "top", borderRight: "1px solid #f1f5f9" }}>
                     <div style={{ fontWeight: 600 }}>{list[0].machine_name || "—"}</div>
                     {list[0].in_master === false && <div style={{ fontSize: 11, color: "#b45309" }}>not in the maintenance master now</div>}
                     {list.length > RETRO_SHEET_ROWS && (
                       <div style={{ fontSize: 11, color: "#b45309" }}>The retro sheet has {RETRO_SHEET_ROWS} rows: only the first {RETRO_SHEET_ROWS} are filled</div>
                     )}
                     {!readOnly && !open && (
                       <button onClick={() => setMore({ machine_no: mno, variant: mv || null, ...blank() })}
                               style={{ ...btn("ghost", false), marginLeft: 0, marginTop: 6, padding: "3px 10px", fontSize: 11 }}>+ Add parameter</button>
                     )}
                   </td>]
                );
                const out = list.map((r, i) => {
                  const e = edit[r.id]; const on = !!e;
                  const dirty = on && (UP(e.parameter).trim() !== r.parameter || SP(e.specification) !== r.specification);
                  return (
                    <tr key={r.id}>
                      {i === 0 && mcCells}
                      <td style={td}>{on
                        ? <input value={e.parameter} maxLength={200} onChange={ev => setEdit(x => ({ ...x, [r.id]: { ...x[r.id], parameter: UP(ev.target.value) } }))}
                                 onKeyDown={ev => { if (ev.key === "Enter" && dirty) saveEdit(r); }} style={cellInp(tInp(true))} />
                        : readOnly ? r.parameter : (
                          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                            <span style={{ display: "inline-flex", flexDirection: "column", gap: 2, flexShrink: 0 }}>
                              {[["up", i === 0], ["down", i === list.length - 1]].map(([dir, end]) => {
                                const off = end || !!ql || !!busy[`mv${r.machine_no}|${r.variant || ""}`];
                                return (
                                  <button key={dir} type="button" disabled={off} onClick={() => move(r, list, i, dir)}
                                          aria-label={dir === "up" ? "Move up" : "Move down"}
                                          title={ql ? "Clear the search to change the order" : end ? (dir === "up" ? "Already first" : "Already last")
                                                 : `Move ${dir} (retro sheet row order)`}
                                          style={{ width: 22, height: 15, padding: 0, display: "flex", alignItems: "center", justifyContent: "center",
                                                   border: "1px solid #cbd5e1", borderRadius: 4, background: "#fff", color: "#334155",
                                                   cursor: off ? "default" : "pointer", opacity: off ? 0.3 : 1 }}>
                                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
                                      <path d={dir === "up" ? "M1.5 7 L5 3 L8.5 7" : "M1.5 3 L5 7 L8.5 3"} fill="none" stroke="currentColor"
                                            strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                                    </svg>
                                  </button>
                                );
                              })}
                            </span>
                            <span>{r.parameter}</span>
                          </div>
                        )}</td>
                      <td style={td}>{on
                        ? <input value={e.specification} maxLength={200} onChange={ev => setEdit(x => ({ ...x, [r.id]: { ...x[r.id], specification: ev.target.value } }))}
                                 onKeyDown={ev => { if (ev.key === "Enter" && dirty) saveEdit(r); }} style={cellInp(sInp(true))} data-spec-input="" />
                        : r.specification}</td>
                      {(() => {
                        const a = autoMode(r);
                        const cell = (k, cur, lbl) => (
                          <td style={{ ...td, whiteSpace: "nowrap" }}>
                            {readOnly
                              ? <span style={{ fontSize: 12, color: cur ? "#1e40af" : "#64748b", fontWeight: cur ? 700 : 500 }}>
                                  {cur ? lbl[cur] : `Auto · ${lbl[a[k]]}`}</span>
                              : <select value={cur || "auto"} disabled={!!busy[`m${r.id}`]} style={modeSel(!!cur)}
                                        onChange={ev => setMode(r, k, ev.target.value)}
                                        title={cur ? "Set for this parameter" : "Auto: from the specification"}>
                                  <option value="auto">Auto · {lbl[a[k]]}</option>
                                  {Object.entries(lbl).map(([v, t]) => <option key={v} value={v}>{t}</option>)}
                                </select>}
                          </td>
                        );
                        return [<Fragment key="b">{cell("b", r.before_mode, B_LABEL)}</Fragment>,
                                <Fragment key="v">{cell("v", r.value_mode, V_LABEL)}</Fragment>];
                      })()}
                      <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                        {r.updated_at ? fmtTime(r.updated_at) : "—"}
                      </td>
                      {!readOnly && (
                        <td style={{ ...td, textAlign: "right", whiteSpace: "nowrap" }}>
                          {on
                            ? <button onClick={() => setEdit(x => { const n = { ...x }; delete n[r.id]; return n; })}
                                      style={btn("ghost", busy[r.id])} disabled={busy[r.id]}>Cancel</button>
                            : <button onClick={() => setEdit(x => ({ ...x, [r.id]: { parameter: r.parameter, specification: r.specification } }))}
                                      style={btn("ghost", false)}>Edit</button>}
                          {on
                            ? <button onClick={() => saveEdit(r)} style={btn("primary", !dirty || busy[r.id])}
                                      disabled={!dirty || busy[r.id]}>{busy[r.id] ? "Saving…" : "Save"}</button>
                            : <button data-delete onClick={() => remove(r)} disabled={busy[r.id]}
                                      style={{ ...btn("ghost", busy[r.id]), color: "#b91c1c", borderColor: "#fecaca" }}>Delete</button>}
                        </td>
                      )}
                    </tr>
                  );
                });
                if (open) {
                  const k = `more-${mno}|${mv}`;
                  out.push(
                    <tr key={k} style={{ background: "#f8fafc" }}>
                      <td style={td}><input value={more.parameter} placeholder="Parameter" maxLength={200} autoFocus
                                            onChange={ev => setMore(m => ({ ...m, parameter: UP(ev.target.value) }))}
                                            onKeyDown={ev => { if (ev.key === "Enter") saveMore(); }} style={cellInp(tInp(true))} /></td>
                      <td style={td}><input value={more.specification} placeholder="Specification" maxLength={200}
                                            onChange={ev => setMore(m => ({ ...m, specification: ev.target.value }))}
                                            onKeyDown={ev => { if (ev.key === "Enter") saveMore(); }} style={cellInp(sInp(true))} data-spec-input="" /></td>
                      <td style={{ ...td, fontSize: 12, color: "#64748b" }}>Auto</td>
                      <td style={{ ...td, fontSize: 12, color: "#64748b" }}>Auto</td>
                      <td style={{ ...td, fontSize: 12, color: "#64748b" }}>new</td>
                      <td style={{ ...td, textAlign: "right", whiteSpace: "nowrap" }}>
                        <button onClick={() => setMore(null)} style={btn("ghost", busy[k])} disabled={busy[k]}>Cancel</button>
                        <button onClick={saveMore} style={btn("primary", busy[k])} disabled={busy[k]}>{busy[k] ? "Saving…" : "Save"}</button>
                      </td>
                    </tr>
                  );
                }
                return out;
              }),
            ])}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Format No. (25-Nov-2026) ─────────────────────────────────────────────
// Every Control Board sheet (Front 01-11, Back 12-14, one row per format) + the Change
// Information Note + the Hourly Sheet, each with its format number: Edit → Save, Delete
// (delete password).  The input starts with "FORMAT NO.:-" (operator); the user types
// after it (or deletes it).  A value that is only the prefix counts as empty.
const FORMAT_PREFIX = "FORMAT NO.:-";
const fmtEmpty = (v) => {
  let t = String(v || "").replace(/\s+/g, " ").trim();
  if (t.toUpperCase().startsWith(FORMAT_PREFIX)) t = t.slice(FORMAT_PREFIX.length);
  return !t.replace(/^[\s:-]+|[\s:-]+$/g, "");
};

// 2026-12-05 (operator): "is page par jitne bhi sheets hai inke format attach kar de, jinke format nahi hai
// unko chhod dena — document ke name par click karu toh uska format open ho jaye".  A sheet with a format
// opens it BLANK in a pop-up: the Control Board formats (ControlBoard.jsx DOCS, no line data, nothing
// saved), the Change Information Note, the OJT form and the Hourly Sheet.  DWM JKK Leader, Allocation of
// Manpower and OITS have no format in MES yet: plain text.  11-Dec: Skill Matrix format added.
const FMT_DOCS = new Set(["cb:layout-yamazumi", "cb:4m-change", "cb:operator-visual", "cb:track-sheet",
  "cb:annual-safety", "cb:defect-recording", "cb:q-chart", "cb:abnormal-handling",
  "cb:5s-daily", "cb:std-work-monitor", "cb:std-work-monitor:swct-daily", "cb:change-info-note", "cb:skill-matrix", "cb:oits", "ojt", "hourly-sheet"]);   // 23-Dec: + OITS
// a Control Board format through the Control Board's own sheet frame, with only the drawing fields of
// each variant (no line / month data, no saving, no weekly sign)
const CbFormat = lazy(() => import("./ControlBoard").then(m => ({
  default: function CbFormat({ fmtKey, label, token, panelFit, onClose }) {
    const plain = (v) => ({ label: v.label, file: v.file, width: v.width, fluid: v.fluid, view: v.view, fmtKey: v.fmtKey });
    let sheet, variants;
    if (fmtKey === "cb:change-info-note") {
      sheet = m.CIN_SHEET; variants = m.CIN_VARIANTS.map(plain);
    } else {
      const base = fmtKey.split(":")[1];
      const seen = new Set();
      sheet = m.ALL.find(x => x.key === base) || { key: base, label };
      variants = (m.DOCS[base] || []).filter(v => (v.fmtKey || `cb:${base}`) === fmtKey)
        .filter(v => (seen.has(v.file) ? false : (seen.add(v.file), true))).map(plain);
    }
    if (!variants.length) return <div style={{ ...card, color: "#64748b" }}>No format for {label}.</div>;
    return <m.SheetDoc sheet={sheet} n={0} variants={variants} token={token} panelFit={panelFit} onClose={onClose} />;
  },
})));
const OjtFormat = lazy(() => import("../components/OjtRecords").then(m => ({ default: m.OjtFormat })));

function FormatModal({ row, token, onClose }) {
  const panelFit = usePanelFit();
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const bar = (
    <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
      <div style={{ flex: 1, fontSize: 16, fontWeight: 800, color: "#0f172a" }}>
        {row.label} <span style={{ fontSize: 12, fontWeight: 600, color: "#64748b" }}>· format</span></div>
      <button type="button" onClick={onClose} aria-label="Close" title="Close"
              style={{ ...btn("ghost", false), fontSize: 15, padding: "5px 12px" }}>✕</button>
    </div>
  );
  return (
    <div role="dialog" aria-label={`${row.label} format`} data-fmt-modal={row.key}
         style={{ position: "fixed", inset: 0, zIndex: 10500, background: "rgba(15,23,42,.55)", overflowY: "auto",
                  padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 16px) 12px 16px" }}>
      <div style={{ maxWidth: row.key === "ojt" ? 1180 : 1800, margin: "0 auto" }}>
        <Suspense fallback={<div style={{ ...card, color: "#64748b" }}>Loading the format…</div>}>
          {row.key === "ojt" ? (
            <div style={{ background: "#fff", borderRadius: 12, padding: 14 }}>{bar}<OjtFormat token={token} /></div>
          ) : row.key === "hourly-sheet" ? (
            <div style={{ background: "#fff", borderRadius: 12, padding: 12 }}>{bar}
              {/* the saved-copy mode of a day with no copy: the empty sheet, nothing typed, nothing saved */}
              <iframe title="Hourly Sheet format" src="/peff-sheet.html?hist=1&line_id=0&date=2000-01-01&shift=A"
                      onLoad={(e) => {           // no copy for that day: hide the sheet's "data error" line and its date
                        try {
                          const d = e.currentTarget.contentDocument;
                          if (!d || !d.head) return;
                          const st = d.createElement("style");
                          st.textContent = "#peffMsg,#dateInput{visibility:hidden!important}";
                          d.head.appendChild(st);
                        } catch { /* not readable */ }
                      }}
                      style={{ width: "100%", height: "calc(100vh - 120px)", minHeight: 480, border: "1px solid #e2e8f0", borderRadius: 8 }} />
            </div>
          ) : (
            <CbFormat fmtKey={row.key} label={row.label} token={token} panelFit={panelFit} onClose={onClose} />
          )}
        </Suspense>
      </div>
    </div>
  );
}

function FormatNoTable({ token, readOnly, say }) {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState("");
  const [edit, setEdit] = useState({});          // key -> text while editing
  const [busy, setBusy] = useState({});
  const [view, setView] = useState(null);         // 2026-12-05: the row whose format is open

  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/format-no", token);
      setRows(r && Array.isArray(r.rows) ? r.rows : []); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message))
        ? "This page becomes active after the next MES-API restart."
        : "Could not load the sheet list.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);

  const groups = useMemo(() => {
    const g = new Map();
    (rows || []).forEach(r => { if (!g.has(r.group)) g.set(r.group, []); g.get(r.group).push(r); });
    return [...g.entries()];
  }, [rows]);
  const nSet = (rows || []).filter(r => r.format_no).length;

  const cancel = (k) => setEdit(e => { const n = { ...e }; delete n[k]; return n; });
  const put = (k, rs) => setRows(list => list.map(x => (x.key === k ? { ...x, ...rs } : x)));
  const save = async (r) => {
    const v = String(edit[r.key] || "").replace(/\s+/g, " ").trim();
    if (fmtEmpty(v)) { say(`Type the format number after ${FORMAT_PREFIX}`, "error"); return; }
    setBusy(b => ({ ...b, [r.key]: true }));
    try {
      const res = await api.put(`/api/standard-data/format-no/${encodeURIComponent(r.key)}`, { format_no: v }, token);
      put(r.key, { format_no: res.format_no, updated_by: res.updated_by, updated_at: res.updated_at });
      cancel(r.key);
      say(`${r.label}: saved`);
    } catch (ex) { say(String((ex && ex.message) || "Save failed"), "error"); }
    finally { setBusy(b => ({ ...b, [r.key]: false })); }
  };
  const remove = async (r) => {
    if (!window.confirm(`Delete the format number of ${r.label}?\n${r.format_no}`)) return;
    setBusy(b => ({ ...b, [r.key]: true }));
    try {
      await api.delete(`/api/standard-data/format-no/${encodeURIComponent(r.key)}`, token);
      put(r.key, { format_no: null, updated_by: null, updated_at: null });
      say(`${r.label}: format number deleted`);
    } catch (ex) { say(String((ex && ex.message) || "Delete failed"), "error"); }
    finally { setBusy(b => ({ ...b, [r.key]: false })); }
  };

  if (err) return <div style={{ ...card, color: "#b45309", background: "#fffbeb", borderColor: "#fde68a" }}>{err}</div>;
  if (!rows) return <div style={{ ...card, color: "#64748b" }}>Loading sheets…</div>;
  const cols = readOnly ? 4 : 5;

  return (
    <div style={{ ...card, padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0", display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div style={{ flex: "1 1 260px" }}>
          <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>Format No.</div>
          <div style={{ fontSize: 12, color: "#64748b" }}>
            The format number of every Control Board sheet and the Hourly Sheet. Type it after {FORMAT_PREFIX}
          </div>
        </div>
        <span style={{ fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>{nSet} of {rows.length} set</span>
      </div>
      <div style={{ overflowX: "auto" }}>
        {/* 2026-12-05 (operator): the format numbers were cut off while the Sheet column stood half empty —
            fixed widths for Sheet No. / Sheet / Last updated / Action, the rest for the format number */}
        <table style={{ width: "100%", minWidth: readOnly ? 860 : 1060, borderCollapse: "collapse", tableLayout: "fixed" }}>
          <colgroup>
            <col style={{ width: 72 }} />
            <col style={{ width: 262 }} />
            <col />
            <col style={{ width: 162 }} />
            {!readOnly && <col style={{ width: 208 }} />}
          </colgroup>
          <thead>
            <tr>
              <th style={th}>Sheet No.</th>
              <th style={th}>Sheet</th>
              <th style={th}>Format No.</th>
              <th style={th}>Last updated</th>
              {!readOnly && <th style={{ ...th, textAlign: "right" }}>Action</th>}
            </tr>
          </thead>
          <tbody>
            {groups.map(([group, list]) => [
              <tr key={`g-${group}`}>
                <td colSpan={cols} style={{ ...td, background: "#eff6ff", color: "#1e40af", fontWeight: 800,
                                            fontSize: 12, letterSpacing: ".04em", textTransform: "uppercase" }}>
                  {group} <span style={{ color: "#64748b", fontWeight: 600 }}>· {list.length}</span>
                </td>
              </tr>,
              ...list.map(r => {
                const on = r.key in edit;
                const v = on ? edit[r.key] : (r.format_no || FORMAT_PREFIX);
                const dirty = on && String(edit[r.key]).replace(/\s+/g, " ").trim() !== (r.format_no || "") && !fmtEmpty(edit[r.key]);
                const off = busy[r.key];
                return (
                  <tr key={r.key}>
                    <td style={{ ...td, fontWeight: 700, color: "#475569", fontFamily: "monospace" }}>{r.sheet_no || "—"}</td>
                    <td style={{ ...td, fontWeight: 700 }}>
                      {FMT_DOCS.has(r.key)
                        ? <button type="button" data-fmt-open={r.key} onClick={() => setView(r)} title={`Open the ${r.label} format`}
                                  style={{ border: "none", background: "none", padding: 0, margin: 0, cursor: "pointer", font: "inherit",
                                           fontWeight: 700, color: "#1d4ed8", textAlign: "left", textDecoration: "underline",
                                           textDecorationColor: "#93c5fd", textUnderlineOffset: 3 }}>
                            <span aria-hidden="true" style={{ marginRight: 6, textDecoration: "none", display: "inline-block" }}>📄</span>{r.label}
                          </button>
                        : <span title="No format in MES for this sheet">{r.label}</span>}
                    </td>
                    <td style={td}>
                      {on
                        ? <input value={v} maxLength={100} aria-label={`${r.label} format number`}
                                 onFocus={ev => { const n = ev.target.value.length; ev.target.setSelectionRange(n, n); }}
                                 onChange={ev => setEdit(x => ({ ...x, [r.key]: ev.target.value }))}
                                 onKeyDown={ev => { if (ev.key === "Enter" && dirty) save(r); if (ev.key === "Escape") cancel(r.key); }}
                                 style={{ ...inp(on), width: "100%", minWidth: 0, boxSizing: "border-box", textAlign: "left", color: "#0f172a" }} />
                        : <div aria-label={`${r.label} format number`} data-fmt-text={r.key}
                               style={{ ...inp(false), width: "100%", minWidth: 0, boxSizing: "border-box", textAlign: "left",
                                        whiteSpace: "normal", overflowWrap: "anywhere", lineHeight: 1.4,
                                        color: r.format_no ? "#0f172a" : "#94a3b8" }}>{r.format_no || FORMAT_PREFIX}</div>}
                    </td>
                    <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                      {r.format_no && r.updated_at ? `${fmtTime(r.updated_at)}${r.updated_by ? ` · ${r.updated_by}` : ""}` : "—"}
                    </td>
                    {!readOnly && (
                      <td style={{ ...td, textAlign: "right", whiteSpace: "nowrap" }}>
                        {on
                          ? <button onClick={() => cancel(r.key)} style={btn("ghost", off)} disabled={off}>Cancel</button>
                          : <button onClick={() => {
                                      setEdit(x => ({ ...x, [r.key]: r.format_no || FORMAT_PREFIX }));
                                      // the cursor goes to the end, after "FORMAT NO.:-", ready to type
                                      setTimeout(() => {
                                        const el = document.querySelector(`input[aria-label="${CSS.escape(`${r.label} format number`)}"]`);
                                        if (el) el.focus();
                                      }, 0);
                                    }}
                                    style={btn("ghost", false)}>Edit</button>}
                        <button onClick={() => save(r)} style={btn("primary", !dirty || off)} disabled={!dirty || off}>
                          {off && on ? "Saving…" : "Save"}</button>
                        <button data-delete onClick={() => remove(r)} disabled={on || off || !r.format_no}
                                title={r.format_no ? "Delete this format number" : "Nothing to delete"}
                                style={{ ...btn("ghost", on || off || !r.format_no), color: "#b91c1c", borderColor: "#fecaca" }}>
                          Delete</button>
                      </td>
                    )}
                  </tr>
                );
              }),
            ])}
          </tbody>
        </table>
      </div>
      {view && <FormatModal row={view} token={token} onClose={() => setView(null)} />}
    </div>
  );
}

// ── 2026-12-02 (operator): "standard data me ek tab bana de 4M sheet ke name se, usme ek input
// production head — jo bhi name hoga wo 4M sheet ke Name me dikhega" ─────────────────────────────
function FourMSheetTable({ token, readOnly, say }) {
  const [cur, setCur] = useState(null);
  const [err, setErr] = useState("");
  const [edit, setEdit] = useState(null);         // text while editing, null = not editing
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/4m-sheet", token);
      setCur(r || { production_head: "" }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message))
        ? "This page becomes active after the next MES-API restart."
        : "Could not load the 4M Sheet data.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const clean = (v) => String(v || "").replace(/\s+/g, " ").trim().toUpperCase();
  const on = edit !== null;
  const dirty = on && clean(edit) !== (cur && cur.production_head || "");
  const save = async () => {
    setBusy(true);
    try {
      const r = await api.put("/api/standard-data/4m-sheet", { production_head: clean(edit) }, token);
      setCur(r); setEdit(null);
      say(r && r.production_head ? `Production Head: ${r.production_head}` : "Production Head cleared");
    } catch (ex) { say(String((ex && ex.message) || "Save failed"), "error"); }
    finally { setBusy(false); }
  };
  if (err) return <div style={{ ...card, color: "#b45309", background: "#fffbeb", borderColor: "#fde68a" }}>{err}</div>;
  if (!cur) return <div style={{ ...card, color: "#64748b" }}>Loading…</div>;
  return (
    <div style={{ ...card, padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0" }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>4M Sheet</div>
        <div style={{ fontSize: 12, color: "#64748b" }}>
          Shown on the 4M Change Control Sheet in the "Deptt Head - Production" Name box (every line).
        </div>
      </div>
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr>
              <th style={th}>Field</th>
              <th style={th}>Name</th>
              <th style={th}>Last updated</th>
              {!readOnly && <th style={{ ...th, textAlign: "right" }}>Action</th>}
            </tr>
          </thead>
          <tbody>
            <tr>
              <td style={{ ...td, fontWeight: 700, whiteSpace: "nowrap" }}>Production Head</td>
              <td style={td}>
                <input value={on ? edit : (cur.production_head || "")} disabled={!on} maxLength={60}
                       aria-label="Production Head name" placeholder={on ? "Name of the Production Head" : "Not set"}
                       onChange={ev => setEdit(ev.target.value)}
                       onKeyDown={ev => { if (ev.key === "Enter" && dirty && !busy) save(); if (ev.key === "Escape") setEdit(null); }}
                       style={{ ...inp(on), width: "100%", minWidth: 220, maxWidth: 420, textAlign: "left",
                                textTransform: "uppercase" }} />
              </td>
              <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                {cur.updated_at ? `${fmtDateTime(cur.updated_at)}${cur.updated_by ? ` · ${cur.updated_by}` : ""}` : "—"}
              </td>
              {!readOnly && (
                <td style={{ ...td, textAlign: "right", whiteSpace: "nowrap" }}>
                  {on
                    ? <button onClick={() => setEdit(null)} style={btn("ghost", busy)} disabled={busy}>Cancel</button>
                    : <button onClick={() => {
                                setEdit(cur.production_head || "");
                                setTimeout(() => { const el = document.querySelector('input[aria-label="Production Head name"]'); if (el) el.focus(); }, 0);
                              }} style={btn("ghost", false)}>Edit</button>}
                  <button onClick={save} style={btn("primary", !dirty || busy)} disabled={!dirty || busy}>
                    {busy ? "Saving…" : "Save"}</button>
                </td>
              )}
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── 2026-11-26 (operator): "Standard data tab me enter hone ke liye password laga
// de aur setting me uska password option rakh dena" ─────────────────────────────
// While a Standard Data password is set (Settings → Standard Data Password), the
// tab asks for it every time it is opened, for every login.  The right password
// gives an unlock token (routers/page_lock.py) that goes with this page's saves
// and deletes (X-Page-Unlock); the server refuses them without it.
const LOCK_KEY = "standard-data";
const LOCK_PREFIX = "/api/standard-data/";
const LOCKED_RE = /is locked - open it again/;

// ── 2026-11-26 (operator): OJT per zone ─────────────────────────────────────
// "Standard data me ek aur tab OJT ke name se, jisme alag alag zone ki OJT rahegi … process wise
// … OJT me do process merge hote hai (projection welding + round rec mag welding ek hi OJT me),
// training subject me dono process ka name".  One OJT = a zone + its process group (Shift
// Allocation process names) + the details of the training as typed (Hindi as written).  It applies
// to those processes on every line of the zone; a Change Information Note for an operator put on
// one of them gets this OJT attached (the CIN & OJT page).
// 2026-11-27 (operator): "OJT tab me YRA line ka option alag se chahiye kyonki wo baki line se
// different hai, toh uske process alag se merge karne padenge … slider zone ki OJT me images bhi hai
// toh image bhi insert honi chahiye … kuch font/heading bold hai toh bold and colour change ka option".
// A line can have its OWN OJTs (YRA_SS from the start; another line once it gets its first one):
// its chip sits after its zone's, its groups use its own processes, and its processes leave the
// zone list.  A process the line has no OJT for keeps the zone's OJT.  The details take bold,
// underline, colours and pictures (components/RichText.jsx).
const OJT_ZONE_KEY = "std-ojt-zone";
function OjtStdTable({ token, readOnly, say }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  // "z:<zone>" | "l:<line id>"  (older saved value: a zone name)
  const [scope, setScope] = useState(() => { try { const v = localStorage.getItem(OJT_ZONE_KEY) || ""; return /^[zl]:/.test(v) ? v : (v ? `z:${v}` : ""); } catch { return ""; } });
  const [extra, setExtra] = useState([]);         // lines picked for their own OJTs (none saved yet)
  const [form, setForm] = useState(null);        // { id|null, processes:[], duration, details }
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/ojt", token);
      setData(r && r.catalog ? { ...r, lines: r.lines || [] } : { rows: [], catalog: {}, lines: [] }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "This page becomes active after the next MES-API restart."
        : "Could not load the OJTs.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const zones = useMemo(() => Object.keys((data && data.catalog) || {}), [data]);
  const lines = (data && data.lines) || [];
  const ownLines = lines.filter(l => l.own || extra.includes(l.line_id));
  const line = scope.startsWith("l:") ? ownLines.find(l => `l:${l.line_id}` === scope) || null : null;
  const zone = line ? line.zone_name : (zones.includes(scope.slice(2)) ? scope.slice(2) : (zones[0] || ""));
  const where = line ? line.line_name : zone;
  const pick = (v) => { setScope(v); setForm(null); try { localStorage.setItem(OJT_ZONE_KEY, v); } catch { /* this visit only */ } };
  const allRows = (data && data.rows) || [];
  const inScope = (r) => (line ? r.line_id === line.line_id : (r.zone_name === zone && !r.line_id));
  const rows = allRows.filter(inScope);
  const procs = line ? line.processes : ((data && data.catalog && data.catalog[zone]) || []);
  const usedBy = {};                              // process -> the OJT it is in (this zone / this line)
  rows.forEach(r => r.processes.forEach(p => { usedBy[p.toUpperCase()] = r.id; }));
  const missing = procs.filter(p => !usedBy[p.toUpperCase()]);
  const canOwn = lines.filter(l => l.zone_name === zone && !ownLines.includes(l));
  const save = async () => {
    if (!form) return;
    setBusy(true);
    const body = { zone_name: zone, line_id: line ? line.line_id : null, processes: form.processes, duration: form.duration, details: form.details,
                   title: (form.title || "").trim() };
    try {
      if (form.id) await api.put(`/api/standard-data/ojt/${form.id}`, body, token);
      else await api.post("/api/standard-data/ojt", body, token);
      say(form.id ? "OJT updated" : "OJT added"); setForm(null); load();
    } catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const remove = async (r) => {
    if (!window.confirm(`Delete the ${where} OJT ${r.title || `for ${r.processes.join(", ")}`}?\n\nNotes that already have this OJT keep it. A copy is kept in a backup.`)) return;
    setBusy(true);
    try { await api.delete(`/api/standard-data/ojt/${r.id}`, token); say("OJT deleted"); load(); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) say(m, "error"); }
    finally { setBusy(false); }
  };
  const addImage = async (dataUrl) => {
    const r = await api.post("/api/standard-data/ojt-image", { data: dataUrl }, token);
    return r && r.url;
  };
  const toggle = (p) => setForm(f => ({ ...f, processes: f.processes.includes(p) ? f.processes.filter(x => x !== p) : [...f.processes, p] }));
  const count = (pred) => allRows.filter(pred).length;
  return (
    <div style={card}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>🎓 OJT (On Job Training)</div>
        <div style={{ fontSize: 12, color: "#64748b", flex: "1 1 320px" }}>
          One OJT per process group of a zone (e.g. PROJECTION_WELDING + ROUND_REC_MAG_WELDING). It applies to those processes on
          every line of the zone. A line with its own OJTs (YRA_SS) groups its own processes. When MES raises a Change Information
          Note for an operator put on one of them, this OJT is attached to the note with the process names as the training subject.
        </div>
      </div>
      {err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }}>{err}</div>}
      {!data && !err && <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>}
      {data && (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }} data-ojt-scopes>
            {zones.map(z => (
              <span key={z} style={{ display: "contents" }}>
                <button type="button" onClick={() => pick(`z:${z}`)} style={chip(!line && z === zone)} data-ojt-zone={z}>
                  {z} <span style={{ fontWeight: 600, color: "#64748b" }}>{count(r => r.zone_name === z && !r.line_id)}</span></button>
                {ownLines.filter(l => l.zone_name === z).map(l => (
                  <button key={l.line_id} type="button" onClick={() => pick(`l:${l.line_id}`)} data-ojt-line={l.line_name}
                          title={`${l.line_name}: its own OJTs (its processes are grouped separately from ${z})`}
                          style={{ ...chip(line && line.line_id === l.line_id), borderStyle: "dashed" }}>
                    ↳ {l.line_name} <span style={{ fontWeight: 600, color: "#64748b" }}>{count(r => r.line_id === l.line_id)}</span></button>
                ))}
              </span>
            ))}
            {!readOnly && canOwn.length > 0 && (
              <select value="" title="Give a line of this zone its own OJTs" data-ojt-ownpick
                      onChange={e => { const id = +e.target.value; if (!id) return; setExtra(x => (x.includes(id) ? x : [...x, id])); pick(`l:${id}`); }}
                      style={{ ...inp(true), width: "auto", fontSize: 12, padding: "6px 8px" }}>
                <option value="">+ Own OJT for a line of {zone}…</option>
                {canOwn.map(l => <option key={l.line_id} value={l.line_id}>{l.line_name}</option>)}
              </select>
            )}
          </div>
          {line && (
            <div style={{ fontSize: 12, color: "#1e40af", background: "#eff6ff", border: "1px solid #bfdbfe", borderRadius: 8,
                          padding: "6px 10px", marginBottom: 10 }}>
              {line.line_name} has its own OJTs: group its processes here. A process of {line.line_name} without an OJT here
              keeps the {zone} OJT.
            </div>
          )}
          {missing.length > 0 && (
            <div style={{ fontSize: 12, color: "#b45309", marginBottom: 10 }}>
              No OJT yet in {where} for: {missing.join(", ")}
            </div>
          )}
          {rows.length === 0 && !form && <div style={{ fontSize: 13, color: "#94a3b8", padding: "8px 0" }}>No OJT in {where} yet.</div>}
          <div style={{ display: "grid", gap: 10 }}>
            {rows.map(r => (
              <div key={r.id} data-ojt-std={r.id} style={{ border: "1px solid #e2e8f0", borderLeft: "4px solid #1e40af", borderRadius: 10, padding: "10px 12px" }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  {r.title && <span data-ojt-title style={{ fontSize: 14, fontWeight: 800, color: "#0f172a", marginRight: 4 }}>{r.title}</span>}
                  {r.processes.map(p => <span key={p} style={{ ...chip(true), cursor: "default" }}>{p}</span>)}
                  {r.duration && <span style={{ fontSize: 12, color: "#475569", marginLeft: 6 }}>Duration: <b>{r.duration}</b></span>}
                  <span style={{ flex: 1 }} />
                  <span style={{ fontSize: 11, color: "#94a3b8" }}>{r.updated_by ? `${r.updated_by} · ${fmtTime(r.updated_at)}` : ""}</span>
                  {!readOnly && <button type="button" style={btn("ghost", busy)} disabled={busy}
                    onClick={() => setForm({ id: r.id, processes: [...r.processes], title: r.title || "", duration: r.duration, details: r.details })}>Edit</button>}
                  {!readOnly && <button type="button" data-delete style={btn("ghost", busy)} disabled={busy} onClick={() => remove(r)}>Delete</button>}
                </div>
                <RichView value={r.details} style={{ marginTop: 8, fontSize: 13, color: "#0f172a" }} />
              </div>
            ))}
          </div>
          {!readOnly && !form && (
            <button type="button" style={{ ...btn("primary", busy), marginLeft: 0, marginTop: 12 }} disabled={busy || !zone}
                    onClick={() => setForm({ id: null, processes: [], title: "", duration: "", details: "" })}>+ Add OJT{line ? ` for ${line.line_name}` : ""}</button>
          )}
          {form && (
            <div style={{ marginTop: 12, border: "1.5px solid #2563eb", borderRadius: 10, padding: 12, background: "#f8fafc" }}>
              <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 8 }}>{form.id ? "Edit OJT" : "New OJT"} · {line ? `${zone} · ${line.line_name}` : zone}</div>
              <div style={{ fontSize: 11, fontWeight: 800, color: "#475569", textTransform: "uppercase", letterSpacing: ".04em", marginBottom: 6 }}>
                Processes (one or more trained together)</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
                {procs.map(p => {
                  const other = usedBy[p.toUpperCase()] && usedBy[p.toUpperCase()] !== form.id;
                  const on = form.processes.includes(p);
                  return (
                    <button key={p} type="button" disabled={other} title={other ? `Already in another OJT of ${where}` : ""}
                            onClick={() => toggle(p)} style={{ ...chip(on, other), cursor: other ? "not-allowed" : "pointer" }}>
                      {on ? "✓ " : ""}{p}</button>
                  );
                })}
              </div>
              {/* 2026-12-07 (operator): an OJT can have its own name (e.g. 4 WAY / 6 WAY FINAL INSPECTION) — the OJT form's
                  training subject; empty = the process names */}
              <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10, fontSize: 12, fontWeight: 700, color: "#475569", flexWrap: "wrap" }}>
                NAME
                <input value={form.title || ""} maxLength={120} data-ojt-title-input
                       onChange={e => setForm(f => ({ ...f, title: e.target.value.toUpperCase() }))}
                       placeholder="optional, e.g. 4 WAY FINAL INSPECTION" style={{ ...inp(true), width: 320 }} />
                <span style={{ fontWeight: 500, color: "#94a3b8" }}>Training subject on the OJT form; empty = the process names</span>
              </label>
              <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10, fontSize: 12, fontWeight: 700, color: "#475569" }}>
                DURATION
                <input value={form.duration} onChange={e => setForm(f => ({ ...f, duration: e.target.value }))}
                       placeholder="e.g. 2 days" style={{ ...inp(true), width: 160 }} />
              </label>
              <div style={{ fontSize: 11, fontWeight: 800, color: "#475569", textTransform: "uppercase", letterSpacing: ".04em", marginBottom: 6 }}>
                Detail of training given</div>
              <div data-ojt-details>
                <RichEditor value={form.details} onChange={v => setForm(f => ({ ...f, details: v }))} onImage={addImage} lineWidth={OJT_SHEET_TEXT_W}
                            placeholder={"1. …  (select words, then B or a colour; 🖼 Picture adds a photo)"}
                            style={{ minHeight: 200, border: "1px solid #94a3b8", borderRadius: 6, padding: "8px 10px", background: "#fff",
                                     fontSize: 18, lineHeight: 1.55, color: "#0f172a", fontFamily: "Arial, Helvetica, sans-serif",
                                     boxSizing: "content-box", maxWidth: OJT_SHEET_TEXT_W }} />
              </div>
              <div style={{ marginTop: 10, display: "flex", justifyContent: "flex-end", gap: 6 }}>
                <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setForm(null)}>Cancel</button>
                <button type="button" style={btn("primary", busy || !form.processes.length || !form.details.trim())}
                        disabled={busy || !form.processes.length || !form.details.trim()} onClick={save}>
                  {busy ? "Saving…" : "Save"}</button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ── 2026-12-01 (operator): Line Groups ──────────────────────────────────────
// "ek zone me jo line hai unme se mai kuchh select karunga aur unke group banaunga … us group ki
// kisi bhi line par assign hote hai toh CIN form fill nahi hoga, dusre group ki kisi bhi line me
// … CIN fill karna padega, dusre zone me bhi CIN compulsory … group me line minimum ek".
// The rule itself is in routers/control_board_cin.py (_alloc_triggers); a save counts from the
// production day it is made (A shift included), earlier days keep the groups they had.
const LG_ZONE_KEY = "std-lg-zone";
function LineGroupsTable({ token, readOnly, say }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [zoneId, setZoneId] = useState(() => { try { return Number(localStorage.getItem(LG_ZONE_KEY)) || 0; } catch { return 0; } });
  const [form, setForm] = useState(null);        // { id|null, name, line_ids:[] }
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/standard-data/line-groups", token);
      setData(r && r.zones ? r : { zones: [], groups: [] }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "This page becomes active after the next MES-API restart."
        : "Could not load the line groups.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const zones = (data && data.zones) || [];
  const zone = zones.find(z => z.zone_id === zoneId) || zones[0] || null;
  const pick = (id) => { setZoneId(id); setForm(null); try { localStorage.setItem(LG_ZONE_KEY, String(id)); } catch { /* this visit only */ } };
  const allGroups = (data && data.groups) || [];
  const groups = zone ? allGroups.filter(g => g.zone_id === zone.zone_id) : [];
  const lineName = {};
  zones.forEach(z => z.lines.forEach(l => { lineName[l.line_id] = l.line_name + (l.active ? "" : " (off)"); }));
  const groupOf = {};                             // line -> its group (this zone)
  groups.forEach(g => g.line_ids.forEach(id => { groupOf[id] = g; }));
  const loose = zone ? zone.lines.filter(l => !groupOf[l.line_id]) : [];
  const save = async () => {
    if (!form || !zone) return;
    setBusy(true);
    const body = { zone_id: zone.zone_id, name: form.name, line_ids: form.line_ids };
    try {
      if (form.id) await api.put(`/api/standard-data/line-groups/${form.id}`, body, token);
      else await api.post("/api/standard-data/line-groups", body, token);
      say(form.id ? "Group updated" : "Group added"); setForm(null); load();
    } catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const remove = async (g) => {
    if (!window.confirm(`Delete ${g.name} of ${zone.zone_name} (${g.line_ids.map(id => lineName[id] || id).join(", ")})?\n\n`
      + "From today each of its lines counts as a group of its own. Earlier days keep this group. A copy is kept in a backup.")) return;
    setBusy(true);
    try { await api.delete(`/api/standard-data/line-groups/${g.id}`, token); say("Group deleted"); setForm(null); load(); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) say(m, "error"); }
    finally { setBusy(false); }
  };
  const toggle = (id) => setForm(f => ({ ...f, line_ids: f.line_ids.includes(id) ? f.line_ids.filter(x => x !== id) : [...f.line_ids, id] }));
  const lineChip = { ...chip(true), cursor: "default" };
  return (
    <div style={card} data-lg>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>🔗 Line Groups</div>
        <div style={{ fontSize: 12, color: "#64748b", flex: "1 1 320px", lineHeight: 1.5 }}>
          Change Information Note rule. An operator put on a line of their own group needs no note; a line of another group or
          another zone needs one. Their own group is the group they worked most in the last 30 days (Shift Allocation). A line in no
          group counts as a group of its own. A change applies from the start of the production day it is saved (A shift,
          08:30); earlier days keep the groups they had.
        </div>
      </div>
      {err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }}>{err}</div>}
      {!data && !err && <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>}
      {data && zone && (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }} data-lg-zones>
            {zones.map(z => (
              <button key={z.zone_id} type="button" onClick={() => pick(z.zone_id)} style={chip(z.zone_id === zone.zone_id)} data-lg-zone={z.zone_name}>
                {z.zone_name} <span style={{ fontWeight: 600, color: "#64748b" }}>{allGroups.filter(g => g.zone_id === z.zone_id).length}</span>
              </button>
            ))}
          </div>
          {groups.length === 0 && !form && (
            <div style={{ fontSize: 13, color: "#94a3b8", padding: "4px 0 8px" }}>
              No group in {zone.zone_name} yet: an operator moved to any other line needs a note.</div>
          )}
          <div style={{ display: "grid", gap: 10 }}>
            {groups.map(g => (
              <div key={g.id} data-lg-group={g.name} style={{ border: "1px solid #e2e8f0", borderLeft: "4px solid #0f766e", borderRadius: 10, padding: "10px 12px" }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", marginRight: 4 }}>{g.name}</span>
                  {g.line_ids.map(id => <span key={id} style={lineChip}>{lineName[id] || `Line ${id}`}</span>)}
                  <span style={{ flex: 1 }} />
                  <span style={{ fontSize: 11, color: "#94a3b8" }}>{g.updated_by ? `${g.updated_by} · ${fmtTime(g.updated_at)}` : ""}</span>
                  {!readOnly && <button type="button" style={btn("ghost", busy)} disabled={busy}
                    onClick={() => setForm({ id: g.id, name: g.name, line_ids: [...g.line_ids] })}>Edit</button>}
                  {!readOnly && <button type="button" data-delete style={btn("ghost", busy)} disabled={busy} onClick={() => remove(g)}>Delete</button>}
                </div>
              </div>
            ))}
          </div>
          {groups.length > 0 && loose.length > 0 && (
            <div style={{ fontSize: 12, color: "#475569", marginTop: 10 }} data-lg-loose>
              Not in a group (each counts as a group of its own): <b>{loose.map(l => lineName[l.line_id]).join(", ")}</b>
            </div>
          )}
          {!readOnly && !form && (
            <button type="button" style={{ ...btn("primary", busy), marginLeft: 0, marginTop: 12 }} disabled={busy}
                    onClick={() => setForm({ id: null, name: "", line_ids: [] })}>+ New group in {zone.zone_name}</button>
          )}
          {form && (
            <div style={{ marginTop: 12, border: "1.5px solid #2563eb", borderRadius: 10, padding: 12, background: "#f8fafc" }} data-lg-form>
              <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 10 }}>{form.id ? "Edit group" : "New group"} · {zone.zone_name}</div>
              <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10, fontSize: 12, fontWeight: 700, color: "#475569", flexWrap: "wrap" }}>
                NAME
                <input value={form.name} maxLength={40} onChange={e => setForm(f => ({ ...f, name: e.target.value.toUpperCase() }))}
                       placeholder={`GROUP ${groups.length + 1}`} style={{ ...inp(true), width: 200, textAlign: "left" }} data-lg-name />
                <span style={{ fontWeight: 500, color: "#94a3b8" }}>Blank: the next group number</span>
              </label>
              <div style={{ fontSize: 11, fontWeight: 800, color: "#475569", textTransform: "uppercase", letterSpacing: ".04em", marginBottom: 6 }}>
                Lines (one or more)</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }} data-no-slide>
                {zone.lines.map(l => {
                  const other = groupOf[l.line_id] && groupOf[l.line_id].id !== form.id ? groupOf[l.line_id] : null;
                  const on = form.line_ids.includes(l.line_id);
                  return (
                    <button key={l.line_id} type="button" disabled={!!other} data-lg-line={l.line_name}
                            title={other ? `In ${other.name}: remove it there first` : ""}
                            onClick={() => toggle(l.line_id)} style={{ ...chip(on, !!other), cursor: other ? "not-allowed" : "pointer" }}>
                      {on ? "✓ " : ""}{lineName[l.line_id]}{other ? ` · ${other.name}` : ""}</button>
                  );
                })}
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 6 }}>
                <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setForm(null)}>Cancel</button>
                <button type="button" style={btn("primary", busy || !form.line_ids.length)} data-lg-save
                        disabled={busy || !form.line_ids.length} onClick={save}>{busy ? "Saving…" : "Save"}</button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ── 2026-12-24 (operator): Line Layout ──────────────────────────────────────
// "Standard data page me ek aur tab bana de line layout ke name se usme mai excel sheet me layout upload karunga aur
// management dashboard par reflect hoga and line grouping ka option bhi add kar dena jisse us group ki line me same
// layout reflect ho aur jo layout tere pas hai unko assign bhi kar dena baki mai baad me upload kar dunga".
// routers/line_layouts.py: the picked sheet's drawing of an uploaded workbook becomes a layout page; every line of a
// layout group shows the group's layouts on the Control Board (Layout / Yamazumi Chart) and the Management dashboard.
// Layout groups are not the Line Groups tab (that one is the CIN rule).
const LL = "/api/standard-data/line-layouts";
const LL_MAX = 20 * 1024 * 1024;
// a preview is the page itself: its own Save PDF / Print row is left out (as in the sheet frame, #cbh=1)
const llNoBar = (html) => String(html || "").replace(/<div class="toolbar">[\s\S]*?<\/button><\/div><\/div>/, "");
const llPage = (l) => (l.src || `/control-board-docs/${l.file}`);
const readB64 = (file) => new Promise((res, rej) => {
  const r = new FileReader();
  r.onload = () => res(String(r.result || "").replace(/^data:[^,]*,/, ""));
  r.onerror = () => rej(new Error("The file could not be read"));
  r.readAsDataURL(file);
});
const llFrame = { width: "100%", border: "1px solid #e2e8f0", borderRadius: 8, background: "#e9ecef", display: "block" };

function LayoutView({ layout, onClose }) {
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 10000, background: "rgba(15,23,42,.55)",
                                    display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }} data-ll-view>
      <div onClick={e => e.stopPropagation()} style={{ background: "#fff", borderRadius: 12, width: "min(1500px, 96vw)",
                                                       height: "92vh", display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "10px 14px", borderBottom: "1px solid #e2e8f0" }}>
          <span style={{ fontSize: 14, fontWeight: 800, color: "#0f172a", flex: 1 }}>📐 {layout.name}</span>
          <button type="button" onClick={onClose} title="Close" style={{ border: "1px solid #fca5a5", background: "#fee2e2",
            color: "#b91c1c", borderRadius: 8, padding: "4px 11px", fontSize: 14, fontWeight: 800, cursor: "pointer" }}>✕</button>
        </div>
        <iframe title={layout.name} sandbox="allow-scripts" src={`${llPage(layout)}#cbh=1`}
                style={{ ...llFrame, flex: 1, border: "none", borderRadius: 0 }} />
      </div>
    </div>
  );
}

// 26-12-2026 (operator: "yahan edit ka option bhi de" -> the texts in the drawing + "boxes move karne ka option bhi de"):
// the layout's own page in edit mode (#lledit=1, line-layout.js): drag a box, arrow keys, double-click a text.  The page
// posts every change ("ll-edits"); Save sends them (PUT …/{id}/edits).  The Excel drawing itself never changes.
function LayoutEditor({ layout, token, onClose, onSaved }) {
  const ref = useRef(null);
  const [st, setSt] = useState({ edits: null, n: 0, undo: 0, ready: false, start: null });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    const onMsg = (e) => {
      const f = ref.current, d = e.data;
      if (!f || e.source !== f.contentWindow || !d || d.type !== "ll-edits") return;
      setSt(o => ({ edits: d.edits || null, n: Number(d.n) || 0, undo: Number(d.undo) || 0, ready: true,
                    start: o.start == null ? JSON.stringify(d.edits || {}) : o.start }));
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, []);
  const dirty = st.ready && JSON.stringify(st.edits || {}) !== st.start;
  const post = (m) => { try { ref.current.contentWindow.postMessage(m, "*"); } catch { /* frame gone */ } };
  const close = () => { if (dirty && !window.confirm("Close without saving the changes?")) return; onClose(); };
  const save = async () => {
    setBusy(true); setErr("");
    try { const r = await api.put(`${LL}/${layout.id}/edits`, { edits: st.n ? st.edits : null }, token); onSaved(r); }
    catch (e) { setErr((e && e.message) || "Not saved"); setBusy(false); }
  };
  const tb = { ...btn("ghost", false), marginLeft: 0 };
  return (
    <div style={{ position: "fixed", inset: 0, zIndex: 10000, background: "rgba(15,23,42,.55)", display: "flex",
                  alignItems: "center", justifyContent: "center", padding: 16 }} data-ll-editor>
      <div style={{ background: "#fff", borderRadius: 12, width: "min(1500px, 96vw)", height: "92vh", display: "flex",
                    flexDirection: "column", overflow: "hidden" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "10px 14px", borderBottom: "1px solid #e2e8f0", flexWrap: "wrap" }}>
          <span style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>✏️ Edit · {layout.name}</span>
          <span style={{ fontSize: 12, color: "#64748b", flex: "1 1 300px", lineHeight: 1.4 }}>
            Drag a box to move it (arrow keys move the picked box; Shift = 10×). Double-click a text to change it, then click
            outside it. The Excel drawing is kept: Reset to Excel brings it back.</span>
          {err && <span style={{ fontSize: 12, color: "#b91c1c", fontWeight: 700 }}>{err}</span>}
          <span style={{ fontSize: 12, color: "#475569", fontWeight: 700 }} data-ll-edcount>{st.n ? `${st.n} change${st.n > 1 ? "s" : ""}` : "No change"}</span>
          <button type="button" style={btn("ghost", busy || !st.undo)} disabled={busy || !st.undo} onClick={() => post({ type: "ll-undo" })} data-ll-undo>↶ Undo</button>
          <button type="button" style={btn("ghost", busy || !st.n)} disabled={busy || !st.n} data-ll-reset
                  onClick={() => { if (window.confirm("Put every box and text back as in the Excel file?")) post({ type: "ll-reset" }); }}>Reset to Excel</button>
          <button type="button" style={tb} disabled={busy} onClick={close}>Cancel</button>
          <button type="button" style={btn("primary", busy || !dirty)} disabled={busy || !dirty} onClick={save} data-ll-edsave>
            {busy ? "Saving…" : "Save"}</button>
        </div>
        <iframe ref={ref} title={`Edit ${layout.name}`} sandbox="allow-scripts" src={`${layout.src}#cbh=1&lledit=1`}
                style={{ ...llFrame, flex: 1, border: "none", borderRadius: 0 }} data-ll-edframe />
      </div>
    </div>
  );
}

function LineLayoutTable({ token, readOnly, say }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [up, setUp] = useState(null);       // upload: { id|null (new version of), name, fileName, b64, sheets, sheet, html, busy, err }
  const [ren, setRen] = useState(null);     // rename: { id, name }
  const [view, setView] = useState(null);   // a layout shown full size
  const [edl, setEdl] = useState(null);     // 26-12-2026: a layout in the Edit window
  const [form, setForm] = useState(null);   // group: { id|null, name, layout_ids, line_ids }
  // 26-12-2026 (operator: "edit button pe click karne se kuchh bhi nahi ho raha"): the group form opened at the end of the
  // card, below every group, so out of sight.  Edit now opens it in the group's own place; both forms scroll into view.
  const gformRef = useRef(null);
  const formKey = form ? String(form.id || "new") : "";
  useEffect(() => {
    if (!formKey) return;
    const t = setTimeout(() => { const el = gformRef.current; if (el && el.scrollIntoView) el.scrollIntoView({ behavior: "smooth", block: "nearest" }); }, 30);
    return () => clearTimeout(t);
  }, [formKey]);
  const load = useCallback(async () => {
    try {
      const r = await api.get(LL, token);
      setData(r && Array.isArray(r.layouts) ? r : { layouts: [], groups: [], zones: [] }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "This page becomes active after the next MES-API restart."
        : "Could not load the line layouts.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const took = (r) => { if (r && Array.isArray(r.layouts)) setData(r); else load(); };
  const layouts = (data && data.layouts) || [];
  const groups = (data && data.groups) || [];
  const zones = (data && data.zones) || [];
  const lname = {};
  zones.forEach(z => z.lines.forEach(l => { lname[l.line_id] = l.line_name + (l.active ? "" : " (off)"); }));
  const byId = Object.fromEntries(layouts.map(l => [l.id, l]));
  const groupOf = {};
  groups.forEach(g => g.line_ids.forEach(id => { groupOf[id] = g; }));
  const usedIn = (id) => groups.filter(g => g.layout_ids.includes(id));

  // ── upload / new version ──
  const draw = async (u, sheet) => {
    setUp({ ...u, busy: true, err: "" });
    try {
      const r = await api.post(`${LL}/preview`, { file_name: u.fileName, file_b64: u.b64, sheet: sheet || null,
                                                 name: u.name || (u.id && byId[u.id] ? byId[u.id].name : "") }, token);
      setUp({ ...u, sheets: r.sheets || [], sheet: r.sheet, html: r.html, shapes: r.shapes, busy: false, err: "" });
    } catch (e) { setUp({ ...u, html: null, sheets: u.sheets || [], busy: false, err: (e && e.message) || "Could not draw the file" }); }
  };
  const pickFile = async (f) => {
    if (!f) return;
    if (!/\.(xlsx|xlsm)$/i.test(f.name)) { setUp(u => ({ ...u, err: "Pick an Excel file (.xlsx or .xlsm). An old .xls file: save it as .xlsx first." })); return; }
    if (f.size > LL_MAX) { setUp(u => ({ ...u, err: "The file is larger than 20 MB." })); return; }
    try {
      const b64 = await readB64(f);
      draw({ ...up, fileName: f.name, b64, sheets: [], sheet: null, html: null }, null);
    } catch (e) { setUp(u => ({ ...u, err: (e && e.message) || "The file could not be read" })); }
  };
  const saveUpload = async () => {
    if (!up || !up.b64 || !up.html) return;
    setUp(u => ({ ...u, busy: true, err: "" }));
    try {
      const body = { file_name: up.fileName, file_b64: up.b64, sheet: up.sheet };
      const r = up.id ? await api.post(`${LL}/${up.id}/version`, body, token)
                      : await api.post(LL, { ...body, name: up.name }, token);
      say(up.id ? "New version saved" : "Layout saved"); setUp(null); took(r);
    } catch (e) { setUp(u => ({ ...u, busy: false, err: (e && e.message) || "Not saved" })); }
  };
  const saveName = async () => {
    if (!ren) return;
    setBusy(true);
    try { const r = await api.put(`${LL}/${ren.id}`, { name: ren.name }, token); say("Layout renamed"); setRen(null); took(r); }
    catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const removeLayout = async (l) => {
    const gs = usedIn(l.id);
    if (!window.confirm(`Delete the layout ${l.name}?\n\n`
      + (gs.length ? `It is taken out of ${gs.map(g => g.name).join(", ")}: their lines then show the group's other layouts, or "Layout not uploaded yet".\n\n` : "")
      + "A copy is kept in a backup.")) return;
    setBusy(true);
    try { const r = await api.delete(`${LL}/${l.id}`, token); say("Layout deleted"); took(r); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) say(m, "error"); }
    finally { setBusy(false); }
  };

  // ── layout groups ──
  const saveGroup = async () => {
    if (!form) return;
    setBusy(true);
    const body = { name: form.name, layout_ids: form.layout_ids, line_ids: form.line_ids };
    try {
      const r = form.id ? await api.put(`${LL}/groups/${form.id}`, body, token) : await api.post(`${LL}/groups`, body, token);
      say(form.id ? "Group updated" : "Group added"); setForm(null); took(r);
    } catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const removeGroup = async (g) => {
    if (!window.confirm(`Delete the layout group ${g.name}?\n\nIts lines (${g.line_ids.map(id => lname[id] || id).join(", ")}) then show `
      + `"Layout not uploaded yet" until they are put in another group. A copy is kept in a backup.`)) return;
    setBusy(true);
    try { const r = await api.delete(`${LL}/groups/${g.id}`, token); say("Group deleted"); setForm(null); took(r); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) say(m, "error"); }
    finally { setBusy(false); }
  };
  const tog = (key, id) => setForm(f => ({ ...f, [key]: f[key].includes(id) ? f[key].filter(x => x !== id) : [...f[key], id] }));
  const loose = zones.map(z => ({ z, lines: z.lines.filter(l => l.active && !groupOf[l.line_id]) })).filter(x => x.lines.length);
  const fixedChip = { ...chip(true), cursor: "default" };
  const sub = { fontSize: 11, fontWeight: 800, color: "#475569", textTransform: "uppercase", letterSpacing: ".04em", margin: "14px 0 8px" };
  const gForm = (atEnd) => (
            <div ref={gformRef} style={{ marginTop: atEnd ? 12 : 0, border: "1.5px solid #2563eb", borderRadius: 10, padding: 12, background: "#f8fafc", scrollMarginTop: 12 }} data-ll-gform>
              <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 10 }}>{form.id ? `Edit layout group · ${(groups.find(g => g.id === form.id) || {}).name || form.name}` : "New layout group"}</div>
              <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6, fontSize: 12, fontWeight: 700, color: "#475569" }}>
                NAME
                <input value={form.name} maxLength={60} onChange={e => setForm(f => ({ ...f, name: e.target.value.toUpperCase() }))}
                       placeholder="e.g. LOOP PIPE" style={{ ...inp(true), width: 220, textAlign: "left" }} data-ll-gname />
              </label>
              <div style={sub}>Layouts (one or more; shown in the order picked)</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }} data-no-slide>
                {layouts.map(l => {
                  const at = form.layout_ids.indexOf(l.id);
                  return (
                    <button key={l.id} type="button" onClick={() => tog("layout_ids", l.id)} style={chip(at >= 0)} data-ll-glayout={l.name}>
                      {at >= 0 ? `${at + 1}. ` : ""}{l.name}</button>
                  );
                })}
              </div>
              <div style={sub}>Lines (one or more)</div>
              <div style={{ display: "grid", gap: 8 }} data-no-slide>
                {zones.map(z => (
                  <div key={z.zone_name} style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <span style={{ fontSize: 11, fontWeight: 800, color: "#64748b", minWidth: 110 }}>{z.zone_name}</span>
                    {z.lines.map(l => {
                      const other = groupOf[l.line_id] && groupOf[l.line_id].id !== form.id ? groupOf[l.line_id] : null;
                      const on = form.line_ids.includes(l.line_id);
                      return (
                        <button key={l.line_id} type="button" onClick={() => tog("line_ids", l.line_id)} data-ll-gline={l.line_name}
                                title={other ? `In ${other.name}: saving moves it to this group` : ""} style={chip(on, !l.active)}>
                          {on ? "✓ " : ""}{lname[l.line_id]}{other ? ` · ${other.name}` : ""}</button>
                      );
                    })}
                  </div>
                ))}
              </div>
              {form.line_ids.some(id => groupOf[id] && groupOf[id].id !== form.id) && (
                <div style={{ fontSize: 12, color: "#b45309", marginTop: 8 }}>
                  A line is in one layout group only: {form.line_ids.filter(id => groupOf[id] && groupOf[id].id !== form.id)
                    .map(id => `${lname[id]} (now ${groupOf[id].name})`).join(", ")} moves to this group.</div>
              )}
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 10 }}>
                <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setForm(null)}>Cancel</button>
                <button type="button" data-ll-gsave style={btn("primary", busy || !form.name.trim() || !form.layout_ids.length || !form.line_ids.length)}
                        disabled={busy || !form.name.trim() || !form.layout_ids.length || !form.line_ids.length} onClick={saveGroup}>
                  {busy ? "Saving…" : "Save"}</button>
              </div>
            </div>
  );

  return (
    <div style={card} data-ll>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>📐 Line Layout</div>
        <div style={{ fontSize: 12, color: "#64748b", flex: "1 1 320px", lineHeight: 1.5 }}>
          Upload a line layout as an Excel file: the layout drawn with Excel shapes or pictures, one layout per sheet. Put lines in a
          layout group: every line of the group shows the group's layouts on the Control Board (Layout / Yamazumi Chart) and on the
          Management dashboard. A line in no group shows "Layout not uploaded yet".
        </div>
      </div>
      {err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }}>{err}</div>}
      {!data && !err && <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>}
      {data && (
        <>
          <div style={{ ...sub, marginTop: 4 }}>Layouts ({layouts.length})</div>
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse" }} data-ll-layouts>
              <thead><tr>
                <th style={th}>Name</th><th style={th}>From</th><th style={th}>Layout groups</th><th style={th}>Updated</th><th style={th}></th>
              </tr></thead>
              <tbody>
                {layouts.length === 0 && <tr><td style={{ ...td, color: "#94a3b8" }} colSpan={5}>No layout yet.</td></tr>}
                {layouts.map(l => (
                  <tr key={l.id} data-ll-layout={l.name}>
                    <td style={{ ...td, fontWeight: 700 }}>
                      {ren && ren.id === l.id
                        ? <input value={ren.name} maxLength={60} autoFocus onChange={e => setRen({ ...ren, name: e.target.value })}
                                 onKeyDown={e => { if (e.key === "Enter") saveName(); if (e.key === "Escape") setRen(null); }}
                                 style={{ ...inp(true), width: 240, textAlign: "left" }} data-ll-rename />
                        : l.name}
                    </td>
                    <td style={{ ...td, color: "#475569" }}>
                      {l.builtin ? "Built-in" : `${l.src_name || "Excel file"} · ${l.src_sheet || ""}`}
                      {!l.builtin && l.version > 1 ? <span style={{ color: "#94a3b8" }}> · version {l.version}</span> : null}
                      {l.edited ? <span style={{ color: "#b45309" }} data-ll-edited> · edited{l.edited_by ? ` by ${l.edited_by}` : ""}{l.edited_at ? ` · ${fmtTime(l.edited_at)}` : ""}</span> : null}
                    </td>
                    <td style={td}>{usedIn(l.id).map(g => g.name).join(", ") || <span style={{ color: "#94a3b8" }}>Not used</span>}</td>
                    <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                      {l.builtin && l.version === 1 ? "" : `${l.uploaded_by || ""} · ${fmtTime(l.uploaded_at)}`}</td>
                    <td style={{ ...td, whiteSpace: "nowrap", textAlign: "right" }}>
                      <button type="button" style={btn("ghost", false)} onClick={() => setView(l)} data-ll-viewbtn>View</button>
                      {!readOnly && (ren && ren.id === l.id
                        ? <>
                            <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setRen(null)}>Cancel</button>
                            <button type="button" style={btn("primary", busy || !ren.name.trim())} disabled={busy || !ren.name.trim()} onClick={saveName}>Save</button>
                          </>
                        : <>
                            {l.src && <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setEdl(l)} data-ll-edit>Edit</button>}
                            <button type="button" style={btn("ghost", busy)} disabled={busy}
                                    onClick={() => setUp({ id: l.id, name: "", fileName: "", b64: "", sheets: [], sheet: null, html: null, busy: false, err: "" })}
                                    data-ll-version>New version</button>
                            <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setRen({ id: l.id, name: l.name })}>Rename</button>
                            <button type="button" data-delete style={btn("ghost", busy)} disabled={busy} onClick={() => removeLayout(l)}>Delete</button>
                          </>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!readOnly && !up && (
            <button type="button" style={{ ...btn("primary", busy), marginLeft: 0, marginTop: 12 }} disabled={busy} data-ll-upload
                    onClick={() => setUp({ id: null, name: "", fileName: "", b64: "", sheets: [], sheet: null, html: null, busy: false, err: "" })}>
              + Upload layout</button>
          )}
          {up && (
            <div style={{ marginTop: 12, border: "1.5px solid #2563eb", borderRadius: 10, padding: 12, background: "#f8fafc" }} data-ll-form>
              <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 10 }}>
                {up.id ? `New version of ${byId[up.id] ? byId[up.id].name : "the layout"}` : "Upload layout"}</div>
              <div style={{ display: "flex", gap: 14, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
                {!up.id && (
                  <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, fontWeight: 700, color: "#475569" }}>
                    NAME
                    <input value={up.name} maxLength={60} placeholder="e.g. Loop Pipe" onChange={e => setUp({ ...up, name: e.target.value })}
                           style={{ ...inp(true), width: 220, textAlign: "left" }} data-ll-name />
                  </label>
                )}
                <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, fontWeight: 700, color: "#475569" }}>
                  EXCEL FILE
                  <input type="file" accept=".xlsx,.xlsm" disabled={up.busy} onChange={e => pickFile(e.target.files && e.target.files[0])}
                         style={{ fontSize: 12 }} data-ll-file />
                </label>
                {up.sheets.length > 1 && (
                  <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, fontWeight: 700, color: "#475569" }}>
                    SHEET
                    <select value={up.sheet || ""} disabled={up.busy} onChange={e => draw(up, e.target.value)}
                            style={{ ...inp(true), width: 200, textAlign: "left" }} data-ll-sheet>
                      {up.sheets.map(s => <option key={s.name} value={s.name}>{s.name}</option>)}
                    </select>
                  </label>
                )}
              </div>
              {up.id && byId[up.id] && byId[up.id].edited && (
                <div style={{ fontSize: 12, color: "#b45309", marginBottom: 8 }} data-ll-vnote>
                  This layout was changed with Edit: the new drawing replaces those changes (moved boxes, changed texts).</div>
              )}
              {up.busy && <div style={{ fontSize: 13, color: "#64748b", marginBottom: 8 }}>Drawing the layout…</div>}
              {up.err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }} data-ll-err>{up.err}</div>}
              {up.html && (
                <>
                  <div style={{ fontSize: 12, color: "#475569", marginBottom: 6 }}>
                    Preview of sheet <b>{up.sheet}</b> ({up.shapes} drawn items). Check it, then save.</div>
                  <iframe title="Layout preview" sandbox="allow-scripts" srcDoc={llNoBar(up.html)} style={{ ...llFrame, height: 520 }} data-ll-preview />
                </>
              )}
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 10 }}>
                <button type="button" style={btn("ghost", up.busy)} disabled={up.busy} onClick={() => setUp(null)}>Cancel</button>
                <button type="button" data-ll-save style={btn("primary", up.busy || !up.html || (!up.id && !up.name.trim()))}
                        disabled={up.busy || !up.html || (!up.id && !up.name.trim())} onClick={saveUpload}>
                  {up.busy ? "Saving…" : up.id ? "Save new version" : "Save layout"}</button>
              </div>
            </div>
          )}

          <div style={sub}>Layout groups ({groups.length})</div>
          <div style={{ display: "grid", gap: 10 }}>
            {groups.length === 0 && !form && <div style={{ fontSize: 13, color: "#94a3b8" }}>No layout group yet.</div>}
            {groups.map(g => form && form.id === g.id ? <div key={g.id} data-ll-group={g.name}>{gForm(false)}</div> : (
              <div key={g.id} data-ll-group={g.name} style={{ border: "1px solid #e2e8f0", borderLeft: "4px solid #2563eb", borderRadius: 10, padding: "10px 12px" }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", marginRight: 4 }}>{g.name}</span>
                  <span style={{ flex: 1 }} />
                  <span style={{ fontSize: 11, color: "#94a3b8" }}>{g.updated_by ? `${g.updated_by} · ${fmtTime(g.updated_at)}` : ""}</span>
                  {!readOnly && <button type="button" style={btn("ghost", busy)} disabled={busy}
                    onClick={() => setForm({ id: g.id, name: g.name, layout_ids: [...g.layout_ids], line_ids: [...g.line_ids] })}>Edit</button>}
                  {!readOnly && <button type="button" data-delete style={btn("ghost", busy)} disabled={busy} onClick={() => removeGroup(g)}>Delete</button>}
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
                  <span style={{ fontSize: 11, fontWeight: 800, color: "#64748b", width: 60 }}>LAYOUTS</span>
                  {g.layout_ids.length === 0 && <span style={{ fontSize: 12, color: "#b45309" }}>None: its lines show "Layout not uploaded yet"</span>}
                  {g.layout_ids.map((id, i) => byId[id] && (
                    <button key={id} type="button" style={{ ...chip(false), color: "#1e40af" }} onClick={() => setView(byId[id])}
                            title="View">{g.layout_ids.length > 1 ? `${i + 1}. ` : ""}{byId[id].name}</button>
                  ))}
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", marginTop: 6 }}>
                  <span style={{ fontSize: 11, fontWeight: 800, color: "#64748b", width: 60 }}>LINES</span>
                  {g.line_ids.map(id => <span key={id} style={fixedChip}>{lname[id] || `Line ${id}`}</span>)}
                </div>
              </div>
            ))}
          </div>
          {loose.length > 0 && (
            <div style={{ fontSize: 12, color: "#475569", marginTop: 10, lineHeight: 1.6 }} data-ll-loose>
              No layout (shows "Layout not uploaded yet"):{" "}
              {loose.map(x => <span key={x.z.zone_name}><b>{x.z.zone_name}</b> {x.lines.map(l => l.line_name).join(", ")}; </span>)}
            </div>
          )}
          {!readOnly && !form && (
            <button type="button" style={{ ...btn("primary", busy || !layouts.length), marginLeft: 0, marginTop: 12 }} disabled={busy || !layouts.length}
                    onClick={() => setForm({ id: null, name: "", layout_ids: [], line_ids: [] })} data-ll-newgroup>+ New layout group</button>
          )}
          {form && !form.id && gForm(true)}
        </>
      )}
      {view && <LayoutView layout={view} onClose={() => setView(null)} />}
      {edl && <LayoutEditor layout={edl} token={token} onClose={() => setEdl(null)}
                            onSaved={(r) => { say("Layout saved"); setEdl(null); took(r); }} />}
    </div>
  );
}

// ── 2026-12-24 (operator): SWCT ─────────────────────────────────────────────
// "Same tab SWCT ka bhi bana de okay jo kaam usme bole the same isme bhi kar dena" + "sheet each line ki fill hogi na
// ki ek fill kar di toh us poore group ki auto fill ho jaye SWCT bahut sari line ki same ho sakti hai lekin fill har
// line ki alg alg hi hogi".  routers/swct_std.py: an SWCT (processes + work steps + Manual / Auto / Walk, read from an
// Excel file or typed) makes the Monitoring + Daily check sheets; every line of an SWCT group shows that SWCT's sheets
// on the Control Board and the Management dashboard, each line with its own ticks.
const SW = "/api/standard-data/swct";
const SW_MAX = 20 * 1024 * 1024;
const swPage = (s, kind) => (s.files ? `/control-board-docs/${s.files[kind]}` : s.src[kind]);
const swNum = (v) => { const m = /^\s*(-?\d+(?:[.,]\d+)?)/.exec(String(v || "")); return m ? parseFloat(m[1].replace(",", ".")) : null; };
const swSum = (tasks, k) => {
  const v = tasks.map(t => swNum(t[k])).filter(x => x !== null);
  return v.length ? String(Math.round(v.reduce((a, b) => a + b, 0) * 100) / 100) : "";
};
const swNewProc = (n) => ({ title: "", totals: { manual: "", auto: "", walk: "" }, tasks: [{ no: String(n || 1), desc: "", m: "", a: "", w: "" }] });
const swNewTask = (tasks) => ({ no: String(tasks.length + 1), desc: "", m: "", a: "", w: "" });

function SwctView({ title, pages, onClose }) {
  const [at, setAt] = useState(0);
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const pg = pages[at] || pages[0];
  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 10000, background: "rgba(15,23,42,.55)",
                                    display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }} data-sw-view>
      <div onClick={e => e.stopPropagation()} style={{ background: "#fff", borderRadius: 12, width: "min(1500px, 96vw)",
                                                       height: "92vh", display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "10px 14px", borderBottom: "1px solid #e2e8f0" }}>
          <span style={{ fontSize: 14, fontWeight: 800, color: "#0f172a", marginRight: 6 }}>⏱ {title}</span>
          {pages.map((p, i) => (
            <button key={p.label} type="button" onClick={() => setAt(i)} style={chip(i === at)} data-sw-viewtab={p.label}>{p.label}</button>
          ))}
          <span style={{ flex: 1 }} />
          <button type="button" onClick={onClose} title="Close" style={{ border: "1px solid #fca5a5", background: "#fee2e2",
            color: "#b91c1c", borderRadius: 8, padding: "4px 11px", fontSize: 14, fontWeight: 800, cursor: "pointer" }}>✕</button>
        </div>
        {pg && (pg.html
          ? <iframe key={pg.label} title={pg.label} sandbox="allow-scripts" srcDoc={pg.html}
                    style={{ ...llFrame, flex: 1, border: "none", borderRadius: 0 }} />
          : <iframe key={pg.label} title={pg.label} sandbox="allow-scripts" src={`${pg.src}#cbh=1`}
                    style={{ ...llFrame, flex: 1, border: "none", borderRadius: 0 }} />)}
      </div>
    </div>
  );
}

function SwctTable({ token, readOnly, say }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [ed, setEd] = useState(null);       // editor: { id|null, name, fileName, b64, data: {processes, stations}, warnings, busy, err }
  const [ren, setRen] = useState(null);     // rename: { id, name }
  const [view, setView] = useState(null);   // { title, pages: [{label, src|html}] }
  const [form, setForm] = useState(null);   // group: { id|null, name, swct_id, line_ids }
  const load = useCallback(async () => {
    try {
      const r = await api.get(`${SW}?full=1`, token);
      setData(r && Array.isArray(r.swcts) ? r : { swcts: [], groups: [], zones: [] }); setErr("");
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "This page becomes active after the next MES-API restart."
        : "Could not load the SWCTs.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const took = (r) => { if (r && Array.isArray(r.swcts) && r.zones) setData(r); else load(); };
  const swcts = (data && data.swcts) || [];
  const groups = (data && data.groups) || [];
  const zones = (data && data.zones) || [];
  const lname = {};
  zones.forEach(z => z.lines.forEach(l => { lname[l.line_id] = l.line_name + (l.active ? "" : " (off)"); }));
  const byId = Object.fromEntries(swcts.map(s => [s.id, s]));
  const groupOf = {};
  groups.forEach(g => g.line_ids.forEach(id => { groupOf[id] = g; }));
  const usedIn = (id) => groups.filter(g => g.swct_id === id);
  // 25-Dec-2026 (operator: "Jo process hai unko master se pick kar jisse operator name auto add ho jaye ... aise hi baki zone
  // me bhi"): each SWCT process is linked to its master processes (Shift Allocation columns, one per name: ST#1 + ST#2 = one);
  // the Daily sheet then names it from the master and shows the allocated operator + the line leader's sign by itself.
  const masters = (data && data.masters) || {};
  const mLabel = {};
  Object.values(masters).forEach(l => l.forEach(m => { if (!mLabel[m.key]) mLabel[m.key] = m.label; }));
  const mOpts = (sid) => {
    const used = new Set(sid ? usedIn(sid).flatMap(g => g.line_ids) : []);
    const out = [];
    zones.forEach(z => {
      const items = [];
      z.lines.filter(l => (used.size ? used.has(l.line_id) : l.active)).forEach(l => (masters[String(l.line_id)] || [])
        .forEach(m => { if (!items.some(x => x.key === m.key)) items.push(m); }));
      if (items.length) out.push({ zone: String(z.zone_name || "").replace(/_/g, " "), items });
    });
    return out;
  };
  const viewSaved = (s) => setView({ title: s.name, pages: [{ label: "Monitoring Check Sheet", src: swPage(s, "monitor") },
                                                           { label: "SWCT Daily Check Sheet", src: swPage(s, "daily") }] });

  // ── the editor (upload / type / edit) ──
  const upd = (fn) => setEd(e => ({ ...e, data: fn(e.data) }));
  const setProc = (i, fn) => upd(d => ({ ...d, processes: d.processes.map((p, j) => (j === i ? fn(p) : p)) }));
  const setTask = (i, r, patch) => setProc(i, p => ({ ...p, tasks: p.tasks.map((t, k) => (k === r ? { ...t, ...patch } : t)) }));
  const moveProc = (i, dir) => upd(d => {
    const a = [...d.processes], j = i + dir;
    if (j < 0 || j >= a.length) return d;
    [a[i], a[j]] = [a[j], a[i]];
    return { ...d, processes: a };
  });
  const openNew = () => setEd({ id: null, name: "", fileName: "", b64: "", data: { processes: [swNewProc(1)], stations: [] },
                                warnings: [], busy: false, err: "" });
  const openEdit = (s) => setEd({ id: s.id, name: s.name, fileName: "", b64: "",
                                  data: JSON.parse(JSON.stringify(s.data || { processes: [], stations: [] })), warnings: [], busy: false, err: "" });
  const pickFile = async (f) => {
    if (!f) return;
    if (!/\.(xlsx|xlsm)$/i.test(f.name)) { setEd(e => ({ ...e, err: "Pick an Excel file (.xlsx or .xlsm). An old .xls file: save it as .xlsx first." })); return; }
    if (f.size > SW_MAX) { setEd(e => ({ ...e, err: "The file is larger than 20 MB." })); return; }
    setEd(e => ({ ...e, busy: true, err: "" }));
    try {
      const b64 = await readB64(f);
      const r = await api.post(`${SW}/parse`, { file_name: f.name, file_b64: b64 }, token);
      setEd(e => ({ ...e, fileName: f.name, b64, data: { processes: r.processes || [], stations: r.stations || [] },
                    warnings: r.warnings || [], busy: false, err: "" }));
    } catch (e) { setEd(x => ({ ...x, busy: false, err: (e && e.message) || "The file could not be read" })); }
  };
  const edOk = ed && (ed.id || ed.name.trim()) && ed.data.processes.some(p => p.title.trim());
  const preview = async () => {
    setEd(e => ({ ...e, busy: true, err: "" }));
    try {
      const r = await api.post(`${SW}/preview`, { data: ed.data }, token);
      setEd(e => ({ ...e, busy: false }));
      setView({ title: `${ed.name || (byId[ed.id] && byId[ed.id].name) || "SWCT"} · preview (not saved)`,
                pages: [{ label: "Monitoring Check Sheet", html: r.monitor }, { label: "SWCT Daily Check Sheet", html: r.daily }] });
    } catch (e) { setEd(x => ({ ...x, busy: false, err: (e && e.message) || "Could not make the sheets" })); }
  };
  const saveEd = async () => {
    if (!edOk) return;
    setEd(e => ({ ...e, busy: true, err: "" }));
    try {
      const body = { name: ed.id ? (byId[ed.id] ? byId[ed.id].name : ed.name) : ed.name, data: ed.data,
                     ...(ed.b64 ? { file_name: ed.fileName, file_b64: ed.b64 } : {}) };
      const r = ed.id ? await api.put(`${SW}/${ed.id}`, body, token) : await api.post(SW, body, token);
      say(ed.id ? "SWCT updated" : "SWCT saved"); setEd(null); took(r);
    } catch (e) { setEd(x => ({ ...x, busy: false, err: (e && e.message) || "Not saved" })); }
  };
  const saveName = async () => {
    if (!ren) return;
    setBusy(true);
    try { const r = await api.put(`${SW}/${ren.id}`, { name: ren.name }, token); say("SWCT renamed"); setRen(null); took(r); }
    catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const removeSwct = async (s) => {
    const gs = usedIn(s.id);
    if (gs.length) { say(`${s.name} is used by ${gs.map(g => g.name).join(", ")}: give that group another SWCT or delete it first.`, "error"); return; }
    if (!window.confirm(`Delete the SWCT ${s.name}?\n\nA copy is kept in a backup. Entries already made on its sheets stay saved.`)) return;
    setBusy(true);
    try { const r = await api.delete(`${SW}/${s.id}`, token); say("SWCT deleted"); took(r); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) say(m, "error"); }
    finally { setBusy(false); }
  };

  // ── SWCT groups ──
  const saveGroup = async () => {
    if (!form) return;
    setBusy(true);
    const body = { name: form.name, swct_id: form.swct_id, line_ids: form.line_ids };
    try {
      const r = form.id ? await api.put(`${SW}/groups/${form.id}`, body, token) : await api.post(`${SW}/groups`, body, token);
      say(form.id ? "Group updated" : "Group added"); setForm(null); took(r);
    } catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const removeGroup = async (g) => {
    if (!window.confirm(`Delete the SWCT group ${g.name}?\n\nIts lines (${g.line_ids.map(id => lname[id] || id).join(", ")}) then show `
      + `"SWCT not uploaded yet" until they are put in another group. Their entries stay saved. A copy is kept in a backup.`)) return;
    setBusy(true);
    try { const r = await api.delete(`${SW}/groups/${g.id}`, token); say("Group deleted"); setForm(null); took(r); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) say(m, "error"); }
    finally { setBusy(false); }
  };
  const togLine = (id) => setForm(f => ({ ...f, line_ids: f.line_ids.includes(id) ? f.line_ids.filter(x => x !== id) : [...f.line_ids, id] }));
  const loose = zones.map(z => ({ z, lines: z.lines.filter(l => l.active && !groupOf[l.line_id]) })).filter(x => x.lines.length);
  const fixedChip = { ...chip(true), cursor: "default" };
  const sub = { fontSize: 11, fontWeight: 800, color: "#475569", textTransform: "uppercase", letterSpacing: ".04em", margin: "14px 0 8px" };
  const lab = { display: "flex", alignItems: "center", gap: 8, fontSize: 12, fontWeight: 700, color: "#475569" };
  const cellInp = (w, left) => ({ ...inp(true), width: w, minWidth: w, textAlign: left ? "left" : "center", padding: "4px 6px", fontSize: 12 });

  return (
    <div style={card} data-sw>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>⏱ SWCT</div>
        <div style={{ fontSize: 12, color: "#64748b", flex: "1 1 320px", lineHeight: 1.5 }}>
          Upload the SWCT as an Excel file (each process: a table with No., Work element and Manual / Auto / Walk columns), check
          or correct what was read, then save. It makes the Monitoring and Daily check sheets. Put lines in an SWCT group: every line
          of the group shows that SWCT on the Control Board and the Management dashboard, and each line ticks its own sheets.
          A line in no group shows "SWCT not uploaded yet".
        </div>
      </div>
      {err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }}>{err}</div>}
      {!data && !err && <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>}
      {data && (
        <>
          <div style={{ ...sub, marginTop: 4 }}>SWCTs ({swcts.length})</div>
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse" }} data-sw-list>
              <thead><tr>
                <th style={th}>Name</th><th style={th}>From</th><th style={th}>Processes</th><th style={th}>SWCT groups</th>
                <th style={th}>Updated</th><th style={th}></th>
              </tr></thead>
              <tbody>
                {swcts.length === 0 && <tr><td style={{ ...td, color: "#94a3b8" }} colSpan={6}>No SWCT yet.</td></tr>}
                {swcts.map(s => (
                  <tr key={s.id} data-sw-row={s.name}>
                    <td style={{ ...td, fontWeight: 700 }}>
                      {ren && ren.id === s.id
                        ? <input value={ren.name} maxLength={60} autoFocus onChange={e => setRen({ ...ren, name: e.target.value })}
                                 onKeyDown={e => { if (e.key === "Enter") saveName(); if (e.key === "Escape") setRen(null); }}
                                 style={{ ...inp(true), width: 240, textAlign: "left" }} data-sw-rename />
                        : s.name}
                    </td>
                    <td style={{ ...td, color: "#475569" }}>
                      {s.builtin && s.static ? "Built-in" : s.src_name ? s.src_name : s.builtin ? "Built-in, edited" : "Typed in"}
                      {s.version > 1 ? <span style={{ color: "#94a3b8" }}> · version {s.version}</span> : null}
                    </td>
                    <td style={td}>{s.processes} <span style={{ color: "#94a3b8" }}>(Monitoring: {s.stations})</span></td>
                    <td style={td}>{usedIn(s.id).map(g => g.name).join(", ") || <span style={{ color: "#94a3b8" }}>Not used</span>}</td>
                    <td style={{ ...td, fontSize: 12, color: "#64748b", whiteSpace: "nowrap" }}>
                      {s.builtin && s.version === 1 ? "" : `${s.updated_by || ""} · ${fmtTime(s.updated_at)}`}</td>
                    <td style={{ ...td, whiteSpace: "nowrap", textAlign: "right" }}>
                      <button type="button" style={btn("ghost", false)} onClick={() => viewSaved(s)} data-sw-viewbtn>View</button>
                      {!readOnly && (ren && ren.id === s.id
                        ? <>
                            <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setRen(null)}>Cancel</button>
                            <button type="button" style={btn("primary", busy || !ren.name.trim())} disabled={busy || !ren.name.trim()} onClick={saveName}>Save</button>
                          </>
                        : <>
                            <button type="button" style={btn("ghost", busy || !!ed)} disabled={busy || !!ed} onClick={() => openEdit(s)} data-sw-edit>Edit</button>
                            <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setRen({ id: s.id, name: s.name })}>Rename</button>
                            <button type="button" data-delete style={btn("ghost", busy)} disabled={busy} onClick={() => removeSwct(s)}>Delete</button>
                          </>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!readOnly && !ed && (
            <button type="button" style={{ ...btn("primary", busy), marginLeft: 0, marginTop: 12 }} disabled={busy} data-sw-new
                    onClick={openNew}>+ New SWCT (Excel or typed)</button>
          )}
          {ed && (
            <div style={{ marginTop: 12, border: "1.5px solid #2563eb", borderRadius: 10, padding: 12, background: "#f8fafc" }} data-sw-form>
              <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 10 }}>
                {ed.id ? `Edit ${byId[ed.id] ? byId[ed.id].name : "the SWCT"} (changed steps = a new version; master links only = same version)` : "New SWCT"}</div>
              <div style={{ display: "flex", gap: 14, flexWrap: "wrap", alignItems: "center", marginBottom: 8 }}>
                {!ed.id && (
                  <label style={lab}>NAME
                    <input value={ed.name} maxLength={60} placeholder="e.g. Loop Pipe" onChange={e => setEd({ ...ed, name: e.target.value })}
                           style={{ ...inp(true), width: 220, textAlign: "left" }} data-sw-name />
                  </label>
                )}
                <label style={lab}>{ed.id ? "READ AGAIN FROM EXCEL" : "EXCEL FILE"}
                  <input type="file" accept=".xlsx,.xlsm" disabled={ed.busy} onChange={e => pickFile(e.target.files && e.target.files[0])}
                         style={{ fontSize: 12 }} data-sw-file />
                </label>
                {ed.fileName && <span style={{ fontSize: 12, color: "#475569" }}>Read from <b>{ed.fileName}</b></span>}
              </div>
              {ed.busy && <div style={{ fontSize: 13, color: "#64748b", marginBottom: 8 }}>Working…</div>}
              {ed.err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }} data-sw-err>{ed.err}</div>}
              {ed.warnings.length > 0 && (
                <div style={{ fontSize: 12, color: "#b45309", marginBottom: 8 }} data-sw-warn>{ed.warnings.join(" · ")}</div>
              )}
              <div style={sub}>Processes ({ed.data.processes.length}) — Daily check sheet</div>
              <div style={{ display: "grid", gap: 8 }} data-no-slide>
                {ed.data.processes.map((p, i) => (
                  <details key={i} open={ed.data.processes.length <= 2 || i === 0} data-sw-proc={i}
                           style={{ border: "1px solid #e2e8f0", borderRadius: 8, background: "#fff", padding: "6px 10px" }}>
                    <summary style={{ cursor: "pointer", fontSize: 13, fontWeight: 700, color: "#0f172a", padding: "2px 0" }}>
                      {i + 1}. {p.title || <span style={{ color: "#b91c1c" }}>(no name)</span>}
                      <span style={{ fontWeight: 500, color: "#64748b" }}> · {p.tasks.length} steps · M {p.totals.manual || "–"} / A {p.totals.auto || "–"} / W {p.totals.walk || "–"}</span>
                      {(p.masters || []).length > 0 && (
                        <span style={{ fontWeight: 600, color: "#0b3d91" }} data-sw-msum={i}> · Master: {p.masters.map(k => mLabel[k] || k).join(" + ")}</span>
                      )}
                    </summary>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", margin: "8px 0" }}>
                      <label style={lab}>PROCESS
                        <input value={p.title} maxLength={160} onChange={e => { const v = e.target.value; setProc(i, x => ({ ...x, title: v, label: undefined })); }}
                               style={{ ...inp(true), width: 420, textAlign: "left" }} data-sw-ptitle={i} />
                      </label>
                      <span style={{ flex: 1 }} />
                      <button type="button" style={btn("ghost", i === 0)} disabled={i === 0} onClick={() => moveProc(i, -1)} title="Move up">↑</button>
                      <button type="button" style={btn("ghost", i === ed.data.processes.length - 1)} disabled={i === ed.data.processes.length - 1}
                              onClick={() => moveProc(i, 1)} title="Move down">↓</button>
                      <button type="button" data-delete style={btn("ghost", ed.data.processes.length < 2)} disabled={ed.data.processes.length < 2}
                              onClick={() => { if (window.confirm(`Remove the process ${p.title || i + 1} from this SWCT?`)) upd(d => ({ ...d, processes: d.processes.filter((_x, j) => j !== i) })); }}>
                        Remove process</button>
                    </div>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", margin: "0 0 8px" }} data-sw-masters={i}>
                      <span style={{ fontSize: 11, fontWeight: 800, color: "#475569" }}>MASTER PROCESS</span>
                      {(p.masters || []).map(k => (
                        <span key={k} data-sw-master={k}
                              style={{ ...chip(true), cursor: "default", display: "inline-flex", alignItems: "center", gap: 6 }}>
                          {mLabel[k] || k}
                          <button type="button" title="Unlink this master process" aria-label={`Unlink ${mLabel[k] || k}`}
                                  onClick={() => setProc(i, x => ({ ...x, masters: (x.masters || []).filter(y => y !== k) }))}
                                  style={{ border: 0, background: "transparent", cursor: "pointer", color: "#475569", fontWeight: 800, padding: 0, fontSize: 12 }}>✕</button>
                        </span>
                      ))}
                      <select value="" data-sw-master-pick={i}
                              onChange={e => { const v = e.target.value; if (v) setProc(i, x => ({ ...x, masters: [...(x.masters || []).filter(y => y !== v), v] })); }}
                              style={{ ...inp(true), width: 250, textAlign: "left" }}>
                        <option value="">+ Link a master process…</option>
                        {mOpts(ed.id).map(g => (
                          <optgroup key={g.zone} label={g.zone}>
                            {g.items.filter(it => !(p.masters || []).includes(it.key)).map(it => <option key={it.key} value={it.key}>{it.label}</option>)}
                          </optgroup>
                        ))}
                      </select>
                      <span style={{ fontSize: 11, color: "#64748b" }}>
                        {(p.masters || []).length ? "Daily sheet: operator name (Shift Allocation) + line leader sign filled by MES"
                          : "Not linked: operator name typed by hand"}</span>
                    </div>
                    <div style={{ overflowX: "auto" }}>
                      <table style={{ borderCollapse: "collapse", width: "100%" }}>
                        <thead><tr>
                          <th style={th}>No.</th><th style={th}>Work element</th><th style={th}>Manual</th><th style={th}>Auto</th><th style={th}>Walk</th><th style={th}></th>
                        </tr></thead>
                        <tbody>
                          {p.tasks.map((t, r) => (
                            <tr key={r}>
                              <td style={td}><input value={t.no} maxLength={10} onChange={e => setTask(i, r, { no: e.target.value })} style={cellInp(48)} /></td>
                              <td style={{ ...td, width: "100%" }}>
                                <input value={t.desc} maxLength={400} onChange={e => setTask(i, r, { desc: e.target.value })}
                                       style={{ ...cellInp(320, true), width: "100%" }} data-sw-desc={`${i}-${r}`} /></td>
                              {["m", "a", "w"].map(k => (
                                <td key={k} style={td}><input value={t[k]} maxLength={12} onChange={e => setTask(i, r, { [k]: e.target.value })}
                                                              style={cellInp(62)} data-sw-t={`${i}-${r}-${k}`} /></td>
                              ))}
                              <td style={td}>
                                <button type="button" title="Remove this step" data-delete style={{ ...btn("ghost", false), padding: "2px 8px" }}
                                        onClick={() => setProc(i, x => ({ ...x, tasks: x.tasks.filter((_y, k) => k !== r) }))}>✕</button>
                              </td>
                            </tr>
                          ))}
                          <tr>
                            <td style={{ ...td, fontWeight: 800 }} colSpan={2}>
                              TOTAL
                              <button type="button" style={{ ...btn("ghost", false), marginLeft: 10, padding: "2px 8px", fontSize: 11 }}
                                      onClick={() => setProc(i, x => ({ ...x, totals: { manual: swSum(x.tasks, "m"), auto: swSum(x.tasks, "a"), walk: swSum(x.tasks, "w") } }))}
                                      data-sw-sum={i}>= sum of the steps</button>
                            </td>
                            {[["manual", "m"], ["auto", "a"], ["walk", "w"]].map(([k]) => (
                              <td key={k} style={td}><input value={p.totals[k] || ""} maxLength={12}
                                                            onChange={e => { const v = e.target.value; setProc(i, x => ({ ...x, totals: { ...x.totals, [k]: v } })); }}
                                                            style={{ ...cellInp(62), fontWeight: 700 }} data-sw-tot={`${i}-${k}`} /></td>
                            ))}
                            <td style={td} />
                          </tr>
                        </tbody>
                      </table>
                    </div>
                    <button type="button" style={{ ...btn("ghost", false), marginLeft: 0, marginTop: 6 }}
                            onClick={() => setProc(i, x => ({ ...x, tasks: [...x.tasks, swNewTask(x.tasks)] }))} data-sw-addstep={i}>+ Add step</button>
                  </details>
                ))}
              </div>
              <button type="button" style={{ ...btn("ghost", false), marginLeft: 0, marginTop: 8 }} data-sw-addproc
                      onClick={() => upd(d => ({ ...d, processes: [...d.processes, swNewProc(1)] }))}>+ Add process</button>
              <div style={sub}>Monitoring check sheet — process rows ({(ed.data.stations || []).length || ed.data.processes.length})</div>
              <div style={{ fontSize: 12, color: "#64748b", marginBottom: 6 }}>
                Empty = the process names above. 5 blank rows are always added on the sheet for extra processes.</div>
              <div style={{ display: "grid", gap: 6 }} data-no-slide>
                {(ed.data.stations || []).map((st, i) => (
                  <div key={i} style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <span style={{ fontSize: 12, color: "#64748b", width: 22, textAlign: "right" }}>{i + 1}.</span>
                    <input value={st} maxLength={160} onChange={e => { const v = e.target.value; upd(d => ({ ...d, stations: d.stations.map((x, j) => (j === i ? v : x)) })); }}
                           style={{ ...inp(true), width: 460, textAlign: "left" }} data-sw-station={i} />
                    <button type="button" data-delete style={{ ...btn("ghost", false), padding: "2px 8px" }} title="Remove"
                            onClick={() => upd(d => ({ ...d, stations: d.stations.filter((_x, j) => j !== i) }))}>✕</button>
                  </div>
                ))}
              </div>
              <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                <button type="button" style={{ ...btn("ghost", false), marginLeft: 0 }}
                        onClick={() => upd(d => ({ ...d, stations: [...(d.stations || []), ""] }))}>+ Add row</button>
                <button type="button" style={btn("ghost", false)} data-sw-st-names
                        onClick={() => upd(d => ({ ...d, stations: d.processes.map(p => p.title).filter(Boolean) }))}>Use the process names</button>
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 12 }}>
                <button type="button" style={btn("ghost", ed.busy)} disabled={ed.busy} onClick={() => setEd(null)}>Cancel</button>
                <button type="button" style={btn("ghost", ed.busy || !edOk)} disabled={ed.busy || !edOk} onClick={preview} data-sw-preview>Preview sheets</button>
                <button type="button" data-sw-save style={btn("primary", ed.busy || !edOk)} disabled={ed.busy || !edOk} onClick={saveEd}>
                  {ed.busy ? "Saving…" : ed.id ? "Save new version" : "Save SWCT"}</button>
              </div>
            </div>
          )}

          <div style={sub}>SWCT groups ({groups.length})</div>
          <div style={{ display: "grid", gap: 10 }}>
            {groups.length === 0 && !form && <div style={{ fontSize: 13, color: "#94a3b8" }}>No SWCT group yet.</div>}
            {groups.map(g => (
              <div key={g.id} data-sw-group={g.name} style={{ border: "1px solid #e2e8f0", borderLeft: "4px solid #2563eb", borderRadius: 10, padding: "10px 12px" }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", marginRight: 4 }}>{g.name}</span>
                  <span style={{ flex: 1 }} />
                  <span style={{ fontSize: 11, color: "#94a3b8" }}>{g.updated_by ? `${g.updated_by} · ${fmtTime(g.updated_at)}` : ""}</span>
                  {!readOnly && <button type="button" style={btn("ghost", busy)} disabled={busy}
                    onClick={() => setForm({ id: g.id, name: g.name, swct_id: g.swct_id, line_ids: [...g.line_ids] })}>Edit</button>}
                  {!readOnly && <button type="button" data-delete style={btn("ghost", busy)} disabled={busy} onClick={() => removeGroup(g)}>Delete</button>}
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
                  <span style={{ fontSize: 11, fontWeight: 800, color: "#64748b", width: 60 }}>SWCT</span>
                  {g.swct_id && byId[g.swct_id]
                    ? <button type="button" style={{ ...chip(false), color: "#1e40af" }} onClick={() => viewSaved(byId[g.swct_id])} title="View">{byId[g.swct_id].name}</button>
                    : <span style={{ fontSize: 12, color: "#b45309" }}>None</span>}
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", marginTop: 6 }}>
                  <span style={{ fontSize: 11, fontWeight: 800, color: "#64748b", width: 60 }}>LINES</span>
                  {g.line_ids.map(id => <span key={id} style={fixedChip}>{lname[id] || `Line ${id}`}</span>)}
                </div>
              </div>
            ))}
          </div>
          {loose.length > 0 && (
            <div style={{ fontSize: 12, color: "#475569", marginTop: 10, lineHeight: 1.6 }} data-sw-loose>
              No SWCT (shows "SWCT not uploaded yet"):{" "}
              {loose.map(x => <span key={x.z.zone_name}><b>{x.z.zone_name}</b> {x.lines.map(l => l.line_name).join(", ")}; </span>)}
            </div>
          )}
          {!readOnly && !form && (
            <button type="button" style={{ ...btn("primary", busy || !swcts.length), marginLeft: 0, marginTop: 12 }} disabled={busy || !swcts.length}
                    onClick={() => setForm({ id: null, name: "", swct_id: null, line_ids: [] })} data-sw-newgroup>+ New SWCT group</button>
          )}
          {form && (
            <div style={{ marginTop: 12, border: "1.5px solid #2563eb", borderRadius: 10, padding: 12, background: "#f8fafc" }} data-sw-gform>
              <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 10 }}>{form.id ? "Edit SWCT group" : "New SWCT group"}</div>
              <label style={{ ...lab, marginBottom: 6 }}>NAME
                <input value={form.name} maxLength={60} onChange={e => setForm(f => ({ ...f, name: e.target.value.toUpperCase() }))}
                       placeholder="e.g. LOOP PIPE" style={{ ...inp(true), width: 220, textAlign: "left" }} data-sw-gname />
              </label>
              <div style={sub}>SWCT (one)</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }} data-no-slide>
                {swcts.map(s => (
                  <button key={s.id} type="button" onClick={() => setForm(f => ({ ...f, swct_id: s.id }))} style={chip(form.swct_id === s.id)}
                          data-sw-gswct={s.name}>{form.swct_id === s.id ? "✓ " : ""}{s.name}</button>
                ))}
              </div>
              <div style={sub}>Lines (one or more)</div>
              <div style={{ display: "grid", gap: 8 }} data-no-slide>
                {zones.map(z => (
                  <div key={z.zone_name} style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <span style={{ fontSize: 11, fontWeight: 800, color: "#64748b", minWidth: 110 }}>{z.zone_name}</span>
                    {z.lines.map(l => {
                      const other = groupOf[l.line_id] && groupOf[l.line_id].id !== form.id ? groupOf[l.line_id] : null;
                      const on = form.line_ids.includes(l.line_id);
                      return (
                        <button key={l.line_id} type="button" onClick={() => togLine(l.line_id)} data-sw-gline={l.line_name}
                                title={other ? `In ${other.name}: saving moves it to this group` : ""} style={chip(on, !l.active)}>
                          {on ? "✓ " : ""}{lname[l.line_id]}{other ? ` · ${other.name}` : ""}</button>
                      );
                    })}
                  </div>
                ))}
              </div>
              {form.line_ids.some(id => groupOf[id] && groupOf[id].id !== form.id) && (
                <div style={{ fontSize: 12, color: "#b45309", marginTop: 8 }}>
                  A line is in one SWCT group only: {form.line_ids.filter(id => groupOf[id] && groupOf[id].id !== form.id)
                    .map(id => `${lname[id]} (now ${groupOf[id].name})`).join(", ")} moves to this group. Its entries made so far stay saved.</div>
              )}
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 10 }}>
                <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setForm(null)}>Cancel</button>
                <button type="button" data-sw-gsave style={btn("primary", busy || !form.name.trim() || !form.swct_id || !form.line_ids.length)}
                        disabled={busy || !form.name.trim() || !form.swct_id || !form.line_ids.length} onClick={saveGroup}>
                  {busy ? "Saving…" : "Save"}</button>
              </div>
            </div>
          )}
        </>
      )}
      {view && <SwctView title={view.title} pages={view.pages} onClose={() => setView(null)} />}
    </div>
  );
}

// ════════════════════════════════════════════════════════════════════
//  Skill Matrix (2026-12-12, operator: "Standard data me ek naya tab skill Matrix … process number process name ke sath")
//  Per zone (12-Dec; YRA_SS its own): the Skill Matrix sheets' process names (Machine Master stations, utils/skillMatrix.js) with process number,
//  nature of process (A / I) and min. desired skill (L1-L4).  The Control Board sheet fills its PROCESS NUMBER (a block's
//  numbers joined by "/", e.g. 40/50), NATURE OF PROCESS and MIN. DESIRED SKILL LEVEL boxes from here.
// ════════════════════════════════════════════════════════════════════
const SMS_SCOPE_KEY = "std-sm-scope";
const SMS_EMPTY = { process_no: "", nature: "", min_skill: null };
function SkillMatrixStdTable({ token, readOnly, say }) {
  // 2026-12-12 (operator: "skill Matrix me line ki jagah zone kar de kyonki ek zone ke liye process number same hote hai bas
  // seat slider zone me yra line ka alag se") — one mapping per zone (YRA_SS its own): the process names of all its lines.
  const [scopes, setScopes] = useState(null);
  const [scopeKey, setScopeKey] = useState(() => { try { return localStorage.getItem(SMS_SCOPE_KEY) || ""; } catch { return ""; } });
  const [st, setSt] = useState(null);             // { key, names: [NAME], linesOf: {NAME: [line]}, nLines, rows: {NAME: row}, missing: [line] }
  const [form, setForm] = useState(null);         // {NAME: {process_no, nature, min_skill}} while editing
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    api.get("/api/standard-data/skill-matrix/scopes", token)
      .then(r => setScopes((r && Array.isArray(r.scopes)) ? r.scopes : []))
      .catch(e => { setScopes([]); setErr(/404|Not Found/i.test(String(e && e.message))
        ? "The zone mapping becomes active after the next MES-API restart." : "Could not load the zones."); });
  }, [token]);
  const scope = (scopes || []).find(x => x.key === scopeKey) || null;
  const pickScope = (k) => { setScopeKey(k); setForm(null); try { localStorage.setItem(SMS_SCOPE_KEY, k); } catch { /* this visit only */ } };
  const load = useCallback(async () => {
    if (!scope) return;
    setSt(null); setForm(null); setErr("");
    try {
      const per = await Promise.all(scope.lines.map(l => Promise.all([
        api.get(`/api/manpower/processes?line_id=${l.id}`, token).catch(() => null),
        api.get(`/api/manpower/process-links?line_id=${l.id}`, token).catch(() => ({ links: {} })),
      ]).then(([procs, links]) => ({ line: l, stations: procs ? smStations(procs, (links && links.links) || {}) : null }))));
      const std = await api.get(`/api/standard-data/skill-matrix?scope=${encodeURIComponent(scope.key)}`, token);
      const names = [], linesOf = {};
      per.forEach(({ line, stations }) => (stations || []).flat().forEach(n => {
        if (!linesOf[n]) { linesOf[n] = []; names.push(n); }
        if (!linesOf[n].includes(line.line_name)) linesOf[n].push(line.line_name);
      }));
      setSt({ key: scope.key, names, linesOf, nLines: scope.lines.length, rows: smMapOf(std && std.rows),
              missing: per.filter(x => !x.stations).map(x => x.line.line_name) });
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "The zone mapping becomes active after the next MES-API restart."
        : "Could not load the processes of this zone.");
    }
  }, [scope && scope.key, token]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  const names = st ? st.names : [];
  const orphans = st ? Object.keys(st.rows).filter(n => !names.includes(n)) : [];
  const val = (n) => (form ? form[n] : st.rows[n]) || SMS_EMPTY;
  const startEdit = () => {
    const f = {};
    [...names, ...orphans].forEach(n => { const r = st.rows[n] || SMS_EMPTY;
      f[n] = { process_no: r.process_no || "", nature: r.nature || "", min_skill: r.min_skill ?? null }; });
    setForm(f);
  };
  const setF = (n, k, v) => setForm(f => ({ ...f, [n]: { ...f[n], [k]: v } }));
  const save = async () => {
    if (!form || !st) return;
    setBusy(true);
    const items = Object.keys(form).map(n => ({ process_name: n, process_no: String(form[n].process_no || "").trim().toUpperCase() || null,
      nature: form[n].nature || null, min_skill: form[n].min_skill ?? null }));
    try {
      const r = await api.put(`/api/standard-data/skill-matrix/scope/${encodeURIComponent(st.key)}`, { items }, token);
      say(r && r.changed ? `Saved (${r.changed} process${r.changed === 1 ? "" : "es"} changed)` : "Nothing changed");
      setForm(null); load();
    } catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const th = { padding: "7px 8px", fontSize: 11, fontWeight: 800, color: "#475569", textAlign: "left", textTransform: "uppercase",
               letterSpacing: ".04em", borderBottom: "1.5px solid #e2e8f0", whiteSpace: "nowrap" };
  const td = { padding: "6px 8px", fontSize: 13, borderBottom: "1px solid #f1f5f9", verticalAlign: "middle" };
  const sel = { ...inp(true), width: 150, textAlign: "left" };
  const natTxt = (v) => (v === "A" ? "A · MARU-A" : v === "I" ? "I · Inspection" : "—");
  const onLines = (n) => { const ls = (st.linesOf[n] || []);
    return !ls.length ? <span style={{ color: "#b45309" }}>not on a line now</span>
      : ls.length === st.nLines && st.nLines > 1 ? "All lines" : ls.join(", "); };
  const rowFor = (n) => {
    const v = val(n);
    return (
      <tr key={n} data-sms-row={n}>
        <td style={{ ...td, fontWeight: 600 }}>{n}</td>
        <td style={{ ...td, fontSize: 11.5, color: "#64748b", maxWidth: 260 }} data-sms-lines={n}>{onLines(n)}</td>
        <td style={td}>{form
          ? <input value={v.process_no} maxLength={20} placeholder="e.g. 40" data-sms-no={n}
                   onChange={e => setF(n, "process_no", e.target.value.toUpperCase())} style={{ ...inp(true), width: 90 }} />
          : (v.process_no || <span style={{ color: "#cbd5e1" }}>—</span>)}</td>
        <td style={td}>{form
          ? <select value={v.nature || ""} onChange={e => setF(n, "nature", e.target.value)} style={sel} data-sms-nat={n}>
              <option value="">—</option><option value="A">A · MARU-A process</option><option value="I">I · Inspection process</option></select>
          : natTxt(v.nature)}</td>
        <td style={td}>{form
          ? <select value={v.min_skill ?? ""} onChange={e => setF(n, "min_skill", e.target.value ? Number(e.target.value) : null)} style={{ ...sel, width: 90 }} data-sms-min={n}>
              <option value="">—</option>{[1, 2, 3, 4].map(x => <option key={x} value={x}>L{x}</option>)}</select>
          : (v.min_skill ? `L${v.min_skill}` : <span style={{ color: "#cbd5e1" }}>—</span>)}</td>
        <td style={{ ...td, fontSize: 11, color: "#94a3b8", whiteSpace: "nowrap" }}>
          {!form && st.rows[n] && st.rows[n].updated_by ? `${st.rows[n].updated_by} · ${fmtTime(st.rows[n].updated_at)}` : ""}</td>
      </tr>
    );
  };
  return (
    <div style={card} data-sms>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>🧩 Skill Matrix</div>
        <div style={{ fontSize: 12, color: "#64748b", flex: "1 1 320px", lineHeight: 1.5 }}>
          One list per zone (YRA_SS has its own): the process names of the zone's lines (Machine Master). Every line's Skill
          Matrix sheet fills PROCESS NUMBER (a block of two shows e.g. 40/50), NATURE OF PROCESS and MIN. DESIRED SKILL LEVEL
          from here, and the PLAN / ACTUAL boxes offer these process numbers.
        </div>
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
        <label style={{ fontSize: 12, fontWeight: 700, color: "#475569" }}>ZONE&nbsp;
          <select value={scope ? scope.key : ""} onChange={e => pickScope(e.target.value)} disabled={!!form} data-sms-scope
                  style={{ ...inp(true), width: 300, textAlign: "left" }}>
            <option value="">Select a zone</option>
            {(scopes || []).map(x => <option key={x.key} value={x.key}>{x.label}</option>)}
          </select></label>
        {scope && <span style={{ fontSize: 11.5, color: "#64748b" }} data-sms-scope-lines>
          {scope.lines.length === 1 ? "Line" : "Lines"}: {scope.lines.map(l => l.line_name).join(", ")}</span>}
        <span style={{ flex: 1 }} />
        {st && !readOnly && !form && <button type="button" style={btn("primary", busy)} disabled={busy} onClick={startEdit} data-sms-edit>Edit</button>}
        {form && (
          <>
            <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setForm(null)}>Cancel</button>
            <button type="button" style={btn("primary", busy)} disabled={busy} onClick={save} data-sms-save>{busy ? "Saving…" : "Save"}</button>
          </>
        )}
      </div>
      {err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }}>{err}</div>}
      {scopes && !scope && !err && <div style={{ fontSize: 13, color: "#94a3b8" }}>Select a zone.</div>}
      {scope && !st && !err && <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>}
      {st && st.missing.length > 0 && <div style={{ fontSize: 12, color: "#b45309", marginBottom: 8 }}>
        Processes not read for: {st.missing.join(", ")}</div>}
      {st && names.length === 0 && orphans.length === 0 && <div style={{ fontSize: 13, color: "#94a3b8" }}>No active process in Machine Master for this zone.</div>}
      {st && (names.length > 0 || orphans.length > 0) && (
        <div style={{ overflowX: "auto", maxWidth: "100%" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 680 }}>
            <thead><tr><th style={th}>Process name</th><th style={th}>Lines</th><th style={th}>Process No.</th>
              <th style={th}>Nature of process</th><th style={th}>Min. skill</th><th style={th}>Last updated</th></tr></thead>
            <tbody>
              {names.map(rowFor)}
              {orphans.length > 0 && (
                <tr><td colSpan={6} style={{ ...td, fontSize: 11, fontWeight: 800, color: "#b45309", background: "#fffbeb" }}>
                  Saved for a process that is on no line of this zone now{form ? " (clear the values to remove it)" : ""}</td></tr>
              )}
              {orphans.map(rowFor)}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ════════════════════════════════════════════════════════════════════
//  Biometric PINs (2026-12-12, operator chose "PIN list in MES") — the name behind each PIN punched on the Recliner robot
//  terminals (Maintenance_DX eSSL), shown as the teaching person in the Robot Teach Log.  /api/standard-data/biometric-pins.
// ════════════════════════════════════════════════════════════════════
function BiometricPinsTable({ token, readOnly, say }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  const [form, setForm] = useState(null);       // {pin: name} while editing
  const [busy, setBusy] = useState(false);
  const [add, setAdd] = useState("");
  const load = useCallback(() => {
    setErr("");
    api.get("/api/standard-data/biometric-pins", token)
      .then(r => setD(r || { pins: [] }))
      .catch(e => setErr(/404|Not Found/i.test(String(e && e.message)) ? "The PIN list becomes active after the next MES-API restart."
        : String((e && e.message) || "Could not load the PINs.")));
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const pins = (d && d.pins) || [];
  const startEdit = () => { const f = {}; pins.forEach(p => { f[p.pin] = p.name || ""; }); setForm(f); setAdd(""); };
  const save = async () => {
    const before = {}; pins.forEach(p => { before[p.pin] = p.name || ""; });
    const items = Object.keys(form).filter(k => String(form[k] || "").trim().toUpperCase() !== String(before[k] || ""))
      .map(k => ({ pin: k, name: String(form[k] || "").trim() }));
    if (!items.length) { setForm(null); say("Nothing changed"); return; }
    setBusy(true);
    try {
      const r = await api.put("/api/standard-data/biometric-pins", { items }, token);
      say(`Saved (${(r && r.changed) || 0} PIN${r && r.changed === 1 ? "" : "s"} changed)`);
      setForm(null); load();
    } catch (e) { say((e && e.message) || "Not saved", "error"); }
    finally { setBusy(false); }
  };
  const addPin = () => {
    const p = add.trim();
    if (!/^[0-9A-Za-z]{1,20}$/.test(p)) { say("PIN: letters and digits only (up to 20)", "error"); return; }
    setForm(f => ({ ...f, [p]: f[p] || "" })); setAdd("");
  };
  const th = { padding: "7px 8px", fontSize: 11, fontWeight: 800, color: "#475569", textAlign: "left", textTransform: "uppercase",
               letterSpacing: ".04em", borderBottom: "1.5px solid #e2e8f0", whiteSpace: "nowrap" };
  const td = { padding: "6px 8px", fontSize: 13, borderBottom: "1px solid #f1f5f9", verticalAlign: "middle" };
  const extra = form ? Object.keys(form).filter(k => !pins.some(p => p.pin === k)) : [];
  return (
    <div style={card} data-bpins>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>🪪 Biometric PINs</div>
        <div style={{ fontSize: 12, color: "#64748b", flex: "1 1 320px", lineHeight: 1.5 }}>
          The person behind each PIN punched on the Recliner robot biometric terminals (last 120 days). The name shows as the
          teaching person in the Robot Teach Log. A PIN without a name here shows the name stored on the terminal, else the PIN.
        </div>
        {!readOnly && !form && d && <button type="button" style={btn("primary", busy)} onClick={startEdit} data-bpins-edit>Edit</button>}
        {form && <>
          <button type="button" style={btn("ghost", busy)} disabled={busy} onClick={() => setForm(null)}>Cancel</button>
          <button type="button" style={btn("primary", busy)} disabled={busy} onClick={save} data-bpins-save>{busy ? "Saving…" : "Save"}</button>
        </>}
      </div>
      {err && <div style={{ fontSize: 13, color: "#b91c1c", marginBottom: 8 }}>{err}</div>}
      {d && d.maint_db === false && <div style={{ fontSize: 12, color: "#b45309", marginBottom: 8 }}>The terminals' punches could not be read just now; saved names are shown.</div>}
      {!d && !err && <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>}
      {d && (
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 720 }}>
            <thead><tr><th style={th}>PIN</th><th style={th}>Name</th><th style={th}>Name on terminal</th><th style={th}>Punches</th>
              <th style={th}>Last punch</th><th style={th}>Machines</th><th style={th}>Last updated</th></tr></thead>
            <tbody>
              {[...pins, ...extra.map(k => ({ pin: k, name: "", terminal_name: "", punches: 0, machines: "" }))].map(p => (
                <tr key={p.pin} data-bpin={p.pin}>
                  <td style={{ ...td, fontWeight: 700 }}>{p.pin}</td>
                  <td style={td}>{form
                    ? <input value={form[p.pin] || ""} maxLength={60} placeholder="Name" data-bpin-name={p.pin}
                             onChange={e => { const v = e.target.value.toUpperCase(); setForm(f => ({ ...f, [p.pin]: v })); }}
                             style={{ ...inp(true), width: 220, textAlign: "left" }} />
                    : (p.name || <span style={{ color: "#cbd5e1" }}>—</span>)}</td>
                  <td style={{ ...td, color: "#64748b" }}>{p.terminal_name || "—"}</td>
                  <td style={td}>{p.punches}</td>
                  <td style={{ ...td, whiteSpace: "nowrap" }}>{p.last ? fmtTime(p.last) : "—"}</td>
                  <td style={{ ...td, fontSize: 12, color: "#475569", maxWidth: 280 }}>{p.machines || "—"}</td>
                  <td style={{ ...td, fontSize: 11, color: "#94a3b8", whiteSpace: "nowrap" }}>{p.updated_by ? `${p.updated_by} · ${fmtTime(p.updated_at)}` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {form && (
            <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10 }}>
              <input value={add} onChange={e => setAdd(e.target.value)} placeholder="Add a PIN" maxLength={20} style={{ ...inp(true), width: 140, textAlign: "left" }} data-bpins-add />
              <button type="button" style={btn("ghost", false)} onClick={addPin}>+ Add PIN</button>
            </div>
          )}
          {pins.length === 0 && !form && <div style={{ fontSize: 13, color: "#94a3b8", marginTop: 8 }}>No PIN punched on the Recliner terminals yet.</div>}
        </div>
      )}
    </div>
  );
}

function LockGate({ token, onUnlock }) {
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const submit = async (e) => {
    e.preventDefault();
    if (!pw || busy) return;
    setBusy(true); setErr("");
    try {
      const r = await api.post(`/api/page-lock/${LOCK_KEY}/unlock`, { password: pw }, token);
      onUnlock((r && r.token) || null);
    } catch (ex) {
      setErr(String((ex && ex.message) || "Could not open Standard Data"));
      setPw("");
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 10, maxWidth: 360 }}>
      <div style={{ fontSize: 13, color: "#334155" }}>
        <span aria-hidden="true">🔒</span> Standard Data is password-protected. Enter the Standard Data password to open it.
      </div>
      <div style={{ display: "flex", gap: 8 }}>
        <input type="password" value={pw} onChange={e => setPw(e.target.value)} autoFocus autoComplete="off"
               placeholder="Standard Data password" aria-label="Standard Data password" disabled={busy}
               style={{ flex: 1, minWidth: 0, padding: "9px 12px", borderRadius: 8, fontSize: 14, fontFamily: "inherit",
                        border: `1px solid ${err ? "#fca5a5" : "#cbd5e1"}`, background: "#fff", color: "#0f172a" }} />
        <button type="submit" disabled={!pw || busy}
                style={{ ...btn("primary", !pw || busy), marginLeft: 0, padding: "9px 18px", fontSize: 13 }}>
          {busy ? "Checking…" : "Open"}
        </button>
      </div>
      {err && <div role="alert" style={{ fontSize: 12, fontWeight: 600, color: "#b91c1c" }}>{err}</div>}
    </form>
  );
}

export default function StandardDataPage({ toast, readOnly = false }) {
  const { token } = useAuth();
  const [open, setOpen] = useState(null);         // which data set is shown below
  const [lock, setLock] = useState({ state: "checking" });   // checking | locked | open | error
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let alive = true;
    api.get(`/api/page-lock/${LOCK_KEY}/status`, token)
      .then(s => { if (alive) setLock({ state: s && s.enabled ? "locked" : "open" }); })
      .catch(ex => { if (alive) setLock({ state: "error", msg: String((ex && ex.message) || "") }); });
    return () => { alive = false; setPathHeader(LOCK_PREFIX); };
  }, [token, retry]);
  const onUnlock = useCallback((tok) => {
    if (tok) setPathHeader(LOCK_PREFIX, "X-Page-Unlock", tok);
    setLock({ state: "open" });
  }, []);
  const say = useCallback((m, t = "ok") => {
    if (t === "error" && LOCKED_RE.test(String(m))) {      // password changed meanwhile: ask again
      setPathHeader(LOCK_PREFIX); setOpen(null); setLock({ state: "locked" });
    }
    return toast ? toast(m, t) : alert(m);
  }, [toast]);
  const sets = [{ key: "track-record", label: "Track Record", icon: "📈" },
                { key: "work-center", label: "Work Centre", icon: "🏭" },
                { key: "retro", label: "Retro", icon: "🔁" },
                { key: "format-no", label: "Format Number", icon: "🔖" },
                { key: "ojt", label: "OJT", icon: "🎓" },           // 2026-11-26
                { key: "line-groups", label: "Line Groups", icon: "🔗" },    // 2026-12-01
                { key: "4m-sheet", label: "4M Sheet", icon: "🔁" },           // 2026-12-02
                { key: "skill-matrix", label: "Skill Matrix", icon: "🧩" },    // 2026-12-12
                { key: "biometric-pins", label: "Biometric PINs", icon: "🪪" },    // 2026-12-12
                { key: "line-layout", label: "Line Layout", icon: "📐" },           // 2026-12-24
                { key: "swct", label: "SWCT", icon: "⏱" }];                         // 2026-12-24

  return (
    <div>
      <div style={card}>
        <div style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", marginBottom: 4 }}>Standard Data</div>
        <div style={{ fontSize: 12, color: "#64748b", marginBottom: 12 }}>
          Standard values used by the Control Board sheets. Select a data set to view or edit it.
          Every change is dated: past data keeps the values that were in force at that time.
        </div>
        {lock.state === "checking" && <div style={{ fontSize: 13, color: "#64748b" }}>Checking…</div>}
        {lock.state === "error" && (
          <div style={{ fontSize: 13, color: "#b91c1c", display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            Could not check the Standard Data password{lock.msg ? ` (${lock.msg})` : ""}.
            <button onClick={() => { setLock({ state: "checking" }); setRetry(n => n + 1); }} style={{ ...btn("ghost", false), marginLeft: 0 }}>Try again</button>
          </div>
        )}
        {lock.state === "locked" && <LockGate token={token} onUnlock={onUnlock} />}
        {lock.state === "open" && <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
          {sets.map(s => (
            <button key={s.key} onClick={() => setOpen(o => (o === s.key ? null : s.key))} style={{
              display: "flex", alignItems: "center", gap: 8, padding: "10px 16px", borderRadius: 10,
              fontSize: 14, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
              border: `1.5px solid ${open === s.key ? "#2563eb" : "#e2e8f0"}`,
              background: open === s.key ? "#eff6ff" : "#fff", color: open === s.key ? "#1e40af" : "#0f172a",
            }}>
              <span>{s.icon}</span>{s.label}
            </button>
          ))}
        </div>}
      </div>
      {lock.state === "open" && open === "track-record" && <TrackRecordTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "work-center" && <WorkCenterTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "retro" && <RetroTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "format-no" && <FormatNoTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "ojt" && <OjtStdTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "line-groups" && <LineGroupsTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "4m-sheet" && <FourMSheetTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "skill-matrix" && <SkillMatrixStdTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "biometric-pins" && <BiometricPinsTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "line-layout" && <LineLayoutTable token={token} readOnly={readOnly} say={say} />}
      {lock.state === "open" && open === "swct" && <SwctTable token={token} readOnly={readOnly} say={say} />}
    </div>
  );
}

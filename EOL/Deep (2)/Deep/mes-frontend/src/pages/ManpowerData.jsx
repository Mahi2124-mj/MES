// ManpowerData.jsx — one editable list of every employee: staff (CE), FTE and
// contract workers (2026-11-14).
//
// Operator: "ye le mera asli data ise dalde system me or iski ek tabular form me
// sabki ek jagah list bhi rakhiyo jaha m ye sab edit kr sku jo hi m krna chahu
// add delete ya frr kuch bhi edit".  Imported from "ZONE DETAILS CE & FTE.xlsx"
// and "Zone wise data.xlsb" (Aadhaar numbers not kept).
//
// Click a cell to change it (Enter or click away saves, Esc cancels); + Add
// person; 🗑 deletes (the server keeps a copy in its change log).  Group by
// Zone / State / District / Department for the counts; click a group to list it.
// API: /api/manpower-data (routers/manpower_data.py).  Page key "manpower-data":
// admin edits, other logins by grant (Read = view only, Full = edit).
import TrashIcon from "../components/TrashIcon";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import { getApkInfo } from "../api/appVersion";
import DateInput from "../components/DateInput";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const TYPE_LABEL = { CE: "Staff (CE)", FTE: "FTE", CONTRACT: "Contract" };
const TYPE_ORDER = { CE: 0, FTE: 1, CONTRACT: 2 };
const TYPE_TABS = [{ k: "ALL", l: "All" }, { k: "CE", l: "Staff (CE)" }, { k: "FTE", l: "FTE" }, { k: "CONTRACT", l: "Contract" }];
// `only`: shown when that type is picked (All shows every column)
const COLS = [
  { k: "code", l: "Code", w: 84 },
  { k: "name", l: "Name", w: 190 },
  { k: "emp_type", l: "Type", w: 100, kind: "type" },
  { k: "status", l: "Status", w: 96, kind: "status" },
  { k: "designation", l: "Designation", w: 160, only: ["CE", "FTE"] },
  { k: "father_name", l: "Father Name", w: 180, only: ["CONTRACT"] },
  { k: "agency", l: "Agency", w: 130, only: ["CONTRACT"] },
  { k: "category", l: "Category", w: 90, only: ["CONTRACT"] },
  { k: "qualification", l: "Qualification", w: 110, only: ["CONTRACT"] },
  { k: "grade", l: "Grade", w: 100, only: ["CONTRACT"] },
  { k: "department", l: "Department", w: 150 },
  { k: "sub_department", l: "Sub Dept.", w: 150, only: ["CONTRACT"] },
  { k: "gender", l: "Gender", w: 84 },
  { k: "dob", l: "DOB", w: 104, kind: "date" },
  { k: "doj", l: "DOJ", w: 104, kind: "date" },
  { k: "portal_doj", l: "DOJ at Portal", w: 110, kind: "date", only: ["CONTRACT"] },
  { k: "joining_type", l: "Old / New", w: 90, only: ["CONTRACT"] },
  { k: "mobile", l: "Mobile No.", w: 116, only: ["CONTRACT"] },
  { k: "village", l: "Village", w: 150, only: ["CONTRACT"] },
  { k: "tehsil", l: "Tehsil", w: 130, only: ["CONTRACT"] },
  { k: "district", l: "District", w: 130 },
  { k: "state", l: "State", w: 130 },
  { k: "zone", l: "Zone", w: 170 },
  { k: "distance_km", l: "Approx. km", w: 90, only: ["CONTRACT"] },
  { k: "bus_stop", l: "Bus Stop", w: 120, only: ["CONTRACT"] },
  { k: "bus_route", l: "Bus Route", w: 120, only: ["CONTRACT"] },
  { k: "remarks", l: "Remarks", w: 190 },
];
const GROUPS = [{ k: "zone", l: "Zone" }, { k: "state", l: "State" }, { k: "district", l: "District" },
                { k: "department", l: "Department" }];
const SEARCH_KEYS = ["code", "name", "father_name", "mobile", "village", "district", "designation", "department",
                     "sub_department", "zone", "state", "agency"];

// the Android app's WebView cannot save a file the page makes: no Download there
const inApp = () => { try { getApkInfo(); return sessionStorage.getItem("tbdi_src") === "capacitor"; } catch { return false; } };
const dmy = (iso) => (iso ? `${iso.slice(8, 10)}-${iso.slice(5, 7)}-${iso.slice(0, 4)}` : "");
const norm = (s) => String(s || "").replace(/\s+/g, " ").trim().toUpperCase();
const shownValue = (col, v) => (col.kind === "date" ? dmy(v) : col.kind === "type" ? (TYPE_LABEL[v] || v || "")
  : col.kind === "status" ? (v === "LEFT" ? "Left" : v === "WORKING" ? "Working" : v || "") : (v ?? ""));

const C = { line: "#e2e8f0", head: "#f1f5f9", ink: "#0f172a", sub: "#475569", mut: "#94a3b8", blue: "#1e40af" };
const btn = { border: `1px solid #cbd5e1`, background: "#fff", color: "#334155", borderRadius: 8, padding: "7px 12px",
              fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit" };
const inp = { border: "1px solid #cbd5e1", borderRadius: 8, padding: "7px 10px", fontSize: 13, fontFamily: "inherit",
              background: "#fff", color: C.ink, minWidth: 0 };

// one cell: text until clicked, then an input; Enter / blur saves, Esc cancels
function Cell({ row, col, canEdit, onSave, sticky }) {
  const [ed, setEd] = useState(false);
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  const done = useRef(false);
  const val = row[col.k] ?? "";
  const start = () => { if (!canEdit || ed) return; done.current = false; setV(val); setEd(true); };
  const commit = async () => {
    if (done.current) return;
    if (String(v).trim() === String(val).trim()) { done.current = true; setEd(false); return; }
    done.current = true; setBusy(true);
    const ok = await onSave(row, col.k, v);
    setBusy(false);
    if (ok) setEd(false); else done.current = false;
  };
  const cancel = () => { done.current = true; setEd(false); };
  const left = row.status === "LEFT";
  const base = { boxSizing: "border-box", padding: ed ? 2 : "5px 8px", borderBottom: `1px solid ${C.line}`, borderRight: `1px solid ${C.line}`,
                 whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", maxWidth: col.w, minWidth: col.w,
                 width: col.w, cursor: canEdit ? "text" : "default", color: left ? C.mut : C.ink,
                 background: ed ? "#fff9c4" : sticky ? "#fff" : undefined,
                 ...(sticky ? { position: "sticky", left: sticky.left, zIndex: 1 } : {}),
                 fontWeight: col.k === "name" || col.k === "code" ? 700 : 400 };
  if (!ed) {
    const t = shownValue(col, val);
    return <td style={base} onClick={start} title={t ? String(t) : canEdit ? "Click to fill" : ""}>
      {col.kind === "status" && val ? <span style={{ fontSize: 11, fontWeight: 800, borderRadius: 999, padding: "2px 8px",
        background: left ? "#fee2e2" : "#dcfce7", color: left ? "#b91c1c" : "#15803d" }}>{t}</span> : t}
    </td>;
  }
  const keys = (e) => { if (e.key === "Enter") { e.preventDefault(); commit(); } else if (e.key === "Escape") cancel(); };
  const common = { autoFocus: true, disabled: busy, onBlur: commit, onKeyDown: keys,
                   style: { width: "100%", boxSizing: "border-box", border: `2px solid ${C.blue}`, borderRadius: 4,
                            padding: "3px 5px", fontSize: 13, fontFamily: "inherit", background: "#fff" } };
  return (
    <td style={base}>
      {col.kind === "type" ? (
        <select {...common} value={v} onChange={e => setV(e.target.value)}>
          {Object.entries(TYPE_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
      ) : col.kind === "status" ? (
        <select {...common} value={v} onChange={e => setV(e.target.value)}>
          <option value="WORKING">Working</option><option value="LEFT">Left</option>
        </select>
      ) : (
        col.kind === "date"
          ? <DateInput {...common} value={v} onChange={e => setV(e.target.value)} />
          : <input {...common} type="text" value={v} onChange={e => setV(e.target.value)} />
      )}
    </td>
  );
}

const Row = memo(function Row({ row, cols, canEdit, onSave, onDelete, n }) {
  return (
    <tr>
      <td style={{ boxSizing: "border-box", padding: "5px 6px", borderBottom: `1px solid ${C.line}`, borderRight: `1px solid ${C.line}`,
                   color: C.mut, fontSize: 11, textAlign: "right", position: "sticky", left: 0, background: "#fff",
                   zIndex: 1, minWidth: 40, width: 40 }}>{n}</td>
      {cols.map((c, i) => (
        <Cell key={c.k} row={row} col={c} canEdit={canEdit} onSave={onSave}
              sticky={i === 0 ? { left: 40 } : i === 1 ? { left: 40 + cols[0].w } : null} />
      ))}
      {canEdit && (
        <td style={{ borderBottom: `1px solid ${C.line}`, padding: "2px 6px", textAlign: "center" }}>
          <button data-delete="icon" onClick={() => onDelete(row)} title={`Delete ${row.name}`}
                  style={{ border: "none", background: "none", cursor: "pointer", fontSize: 14, padding: 4 }}><TrashIcon size={15} /></button>
        </td>
      )}
    </tr>
  );
});

function AddForm({ onClose, onAdded, token, defType }) {
  const [f, setF] = useState({ emp_type: defType || "CONTRACT", status: "WORKING", code: "", name: "" });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k, v) => setF(x => ({ ...x, [k]: v }));
  const fields = COLS.filter(c => !["emp_type", "status", "code", "name"].includes(c.k)
                                  && (!c.only || c.only.includes(f.emp_type)));
  const save = () => {
    if (!f.code.trim() || !f.name.trim()) { setErr("Code and Name are needed"); return; }
    setBusy(true); setErr("");
    const body = Object.fromEntries(Object.entries(f).filter(([, v]) => String(v ?? "").trim() !== ""));
    api.post("/api/manpower-data", body, token)
      .then(r => onAdded(r.row))
      .catch(e => { setErr(String(e.message || e)); setBusy(false); });
  };
  return (
    <div role="dialog" aria-modal="true" style={{ position: "fixed", inset: 0, zIndex: 9400, background: "rgba(2,6,23,.6)",
         overflowY: "auto", padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 20px) 14px 30px" }}>
      <div style={{ maxWidth: 820, margin: "0 auto", background: "#fff", borderRadius: 14, padding: 18 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 12 }}>
          <div style={{ fontSize: 17, fontWeight: 800, color: C.ink, flex: 1 }}>Add person</div>
          <button onClick={onClose} style={btn}>Close</button>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 10 }}>
          <label style={lab}>Type
            <select value={f.emp_type} onChange={e => set("emp_type", e.target.value)} style={inp}>
              {Object.entries(TYPE_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
          <label style={lab}>Code *<input value={f.code} onChange={e => set("code", e.target.value)} style={inp} autoFocus /></label>
          <label style={lab}>Name *<input value={f.name} onChange={e => set("name", e.target.value)} style={inp} /></label>
          <label style={lab}>Status
            <select value={f.status} onChange={e => set("status", e.target.value)} style={inp}>
              <option value="WORKING">Working</option><option value="LEFT">Left</option>
            </select>
          </label>
          {fields.map(c => (
            <label key={c.k} style={lab}>{c.l}
              {c.kind === "date"
                ? <DateInput value={f[c.k] || ""} onChange={e => set(c.k, e.target.value)} style={inp} />
                : <input type="text" value={f[c.k] || ""} onChange={e => set(c.k, e.target.value)} style={inp} />}
            </label>
          ))}
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 14 }}>
          <button onClick={save} disabled={busy} style={{ ...btn, background: C.blue, borderColor: C.blue, color: "#fff" }}>
            {busy ? "Saving…" : "Add"}
          </button>
          {err && <span style={{ color: "#b91c1c", fontSize: 13, fontWeight: 600 }}>{err}</span>}
        </div>
      </div>
    </div>
  );
}
const lab = { display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 700, color: C.sub };

function Stat({ label, value, sub }) {
  return (
    <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, padding: "10px 14px", minWidth: 96, flex: "1 1 96px" }}>
      <div style={{ fontSize: 12, fontWeight: 700, color: C.sub }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 900, color: C.ink, fontVariantNumeric: "tabular-nums" }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: C.mut }}>{sub}</div>}
    </div>
  );
}

export default function ManpowerData() {
  const { token } = useAuth();
  const [data, setData] = useState({ rows: [], canEdit: false, loading: true, error: "" });
  const [type, setType] = useState("ALL");
  const [status, setStatus] = useState("ALL");
  const [zone, setZone] = useState("");
  const [dept, setDept] = useState("");
  const [q, setQ] = useState("");
  const [view, setView] = useState("list");          // "list" | "group"
  const [groupBy, setGroupBy] = useState("zone");
  const [adding, setAdding] = useState(false);
  const [note, setNote] = useState({ text: "", err: false });
  const noteT = useRef(null);
  const say = (text, err = false) => {
    setNote({ text, err }); clearTimeout(noteT.current);
    noteT.current = setTimeout(() => setNote({ text: "", err: false }), err ? 7000 : 2500);
  };

  const load = useCallback(() => {
    setData(d => ({ ...d, loading: true, error: "" }));
    api.get("/api/manpower-data", token)
      .then(r => setData({ rows: r.rows || [], canEdit: !!r.can_edit, loading: false, error: "" }))
      .catch(e => setData(d => ({ ...d, loading: false,
        error: /404|Not Found/i.test(String(e.message)) ? "Manpower Data becomes available after the next MES-API restart."
             : String(e.message || "Could not load the list") })));
  }, [token]);
  useEffect(() => { load(); }, [load]);

  const onSave = useCallback(async (row, key, value) => {
    try {
      const r = await api.put(`/api/manpower-data/${row.id}`, { [key]: value }, token);
      setData(d => ({ ...d, rows: d.rows.map(x => (x.id === row.id ? r.row : x)) }));
      say("Saved");
      return true;
    } catch (e) { say("Not saved: " + (e.message || "error"), true); return false; }
  }, [token]);
  const onDelete = useCallback((row) => {
    if (!window.confirm(`Delete ${row.name} (${row.code}) from the list?\nA copy stays in the change log.`)) return;
    api.delete(`/api/manpower-data/${row.id}`, token)
      .then(() => { setData(d => ({ ...d, rows: d.rows.filter(x => x.id !== row.id) })); say(`${row.name} deleted`); })
      .catch(e => say("Not deleted: " + (e.message || "error"), true));
  }, [token]);

  const rows = data.rows;
  const zones = useMemo(() => [...new Set(rows.map(r => norm(r.zone)).filter(Boolean))].sort(), [rows]);
  const depts = useMemo(() => [...new Set(rows.map(r => norm(r.department)).filter(Boolean))].sort(), [rows]);
  const shown = useMemo(() => {
    const s = q.trim().toUpperCase();
    return rows.filter(r => (type === "ALL" || r.emp_type === type)
      && (status === "ALL" || r.status === status)
      && (!zone || norm(r.zone) === zone)
      && (!dept || norm(r.department) === dept)
      && (!s || SEARCH_KEYS.some(k => String(r[k] || "").toUpperCase().includes(s))))
      // Staff, FTE, Contract; codes in number order (10, 11, 102 …)
      .sort((a, b) => (TYPE_ORDER[a.emp_type] ?? 9) - (TYPE_ORDER[b.emp_type] ?? 9)
                      || String(a.code).localeCompare(String(b.code), undefined, { numeric: true }));
  }, [rows, type, status, zone, dept, q]);
  const cols = useMemo(() => COLS.filter(c => type === "ALL" || !c.only || c.only.includes(type)), [type]);

  const stats = useMemo(() => {
    const w = (t) => rows.filter(r => r.emp_type === t && r.status !== "LEFT").length;
    return { total: rows.filter(r => r.status !== "LEFT").length, ce: w("CE"), fte: w("FTE"), cw: w("CONTRACT"),
             left: rows.filter(r => r.status === "LEFT").length };
  }, [rows]);
  // counts per group (zone / state / …) of the rows passing the filters
  const groups = useMemo(() => {
    const m = new Map();
    shown.forEach(r => {
      const g = norm(r[groupBy]) || "(blank)";
      const x = m.get(g) || { g, CE: 0, FTE: 0, CONTRACT: 0, working: 0, left: 0 };
      x[r.emp_type] = (x[r.emp_type] || 0) + 1;
      if (r.status === "LEFT") x.left += 1; else x.working += 1;
      m.set(g, x);
    });
    return [...m.values()].sort((a, b) => (b.working + b.left) - (a.working + a.left) || a.g.localeCompare(b.g));
  }, [shown, groupBy]);

  const exportCsv = () => {
    const esc = (v) => { const s = String(v ?? ""); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    const head = cols.map(c => c.l).join(",");
    const body = shown.map(r => cols.map(c => esc(c.kind === "type" ? TYPE_LABEL[r[c.k]] || r[c.k]
      : c.kind === "status" ? shownValue(c, r[c.k]) : r[c.k])).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob(["﻿" + head + "\n" + body], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a");
    const d = new Date();
    a.href = url; a.download = `Manpower Data ${String(d.getDate()).padStart(2, "0")}-${String(d.getMonth() + 1).padStart(2, "0")}-${d.getFullYear()}.csv`;
    document.body.appendChild(a); a.click();
    setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 4000);
  };
  const clearFilters = () => { setType("ALL"); setStatus("ALL"); setZone(""); setDept(""); setQ(""); };
  const pickGroup = (g) => {
    if (groupBy === "zone") setZone(g === "(blank)" ? "" : g);
    else if (groupBy === "department") setDept(g === "(blank)" ? "" : g);
    else setQ(g === "(blank)" ? "" : g);
    setView("list");
  };
  const canEdit = data.canEdit;
  const app = inApp();

  return (
    <div style={{ padding: "18px 22px 60px", color: C.ink, minHeight: "100vh", background: "#f8fafc", fontFamily: "'Barlow',sans-serif" }}>
      <PageTopbar leading="Manpower" accent="Data" />

      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", margin: "16px 0 12px" }}>
        <Stat label="Working" value={stats.total} sub={`${rows.length} in the list`} />
        <Stat label="Staff (CE)" value={stats.ce} />
        <Stat label="FTE" value={stats.fte} />
        <Stat label="Contract" value={stats.cw} />
        <Stat label="Left" value={stats.left} />
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
        <div style={{ display: "flex", border: "1px solid #cbd5e1", borderRadius: 8, overflow: "hidden" }}>
          {TYPE_TABS.map(t => (
            <button key={t.k} onClick={() => setType(t.k)} style={{ border: "none", padding: "7px 12px", fontSize: 13,
              fontWeight: 700, cursor: "pointer", fontFamily: "inherit", background: type === t.k ? C.blue : "#fff",
              color: type === t.k ? "#fff" : "#334155" }}>{t.l}</button>
          ))}
        </div>
        <select value={status} onChange={e => setStatus(e.target.value)} style={inp} aria-label="Status">
          <option value="ALL">All status</option><option value="WORKING">Working</option><option value="LEFT">Left</option>
        </select>
        <ZoneSelect value={zone} onChange={e => setZone(e.target.value)} style={{ ...inp, maxWidth: 220 }} aria-label="Zone">
          <option value="">All zones</option>
          {zones.map(z => <option key={z} value={z}>{z}</option>)}
        </ZoneSelect>
        <select value={dept} onChange={e => setDept(e.target.value)} style={{ ...inp, maxWidth: 200 }} aria-label="Department">
          <option value="">All departments</option>
          {depts.map(z => <option key={z} value={z}>{z}</option>)}
        </select>
        <input value={q} onChange={e => setQ(e.target.value)} placeholder="Search name, code, mobile, village…"
               style={{ ...inp, flex: "1 1 220px" }} />
        <button onClick={clearFilters} style={btn}>Clear</button>
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
        <div style={{ display: "flex", border: "1px solid #cbd5e1", borderRadius: 8, overflow: "hidden" }}>
          {[["list", "List"], ["group", "Counts"]].map(([k, l]) => (
            <button key={k} onClick={() => setView(k)} style={{ border: "none", padding: "7px 12px", fontSize: 13,
              fontWeight: 700, cursor: "pointer", fontFamily: "inherit", background: view === k ? "#0f172a" : "#fff",
              color: view === k ? "#fff" : "#334155" }}>{l}</button>
          ))}
        </div>
        {view === "group" && (
          <select value={groupBy} onChange={e => setGroupBy(e.target.value)} style={inp} aria-label="Group by">
            {GROUPS.map(g => <option key={g.k} value={g.k}>By {g.l}</option>)}
          </select>
        )}
        <span style={{ fontSize: 13, color: C.sub, fontWeight: 600 }}>
          {data.loading ? "Loading…" : `${shown.length} of ${rows.length} people`}
          {canEdit ? " · click a cell to change it" : rows.length ? " · view only" : ""}
        </span>
        {note.text && <span style={{ fontSize: 13, fontWeight: 700, color: note.err ? "#b91c1c" : "#15803d" }}>{note.text}</span>}
        <span style={{ flex: 1 }} />
        {!app && <button data-export onClick={exportCsv} disabled={!shown.length} style={btn}>Download Excel</button>}
        {canEdit && <button onClick={() => setAdding(true)}
                            style={{ ...btn, background: C.blue, borderColor: C.blue, color: "#fff" }}>+ Add person</button>}
      </div>

      {data.error && <div style={{ background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", borderRadius: 10,
                                   padding: "10px 14px", fontWeight: 600, marginBottom: 10 }}>{data.error}</div>}

      {view === "list" ? (
        <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, overflow: "auto",
                      maxHeight: "calc(100vh - 290px)", minHeight: 300 }}>
          <table style={{ borderCollapse: "separate", borderSpacing: 0, fontSize: 13, tableLayout: "fixed" }}>
            <thead>
              <tr>
                <th style={{ ...th, left: 0, zIndex: 3, minWidth: 40, width: 40 }}>#</th>
                {cols.map((c, i) => (
                  <th key={c.k} style={{ ...th, minWidth: c.w, width: c.w,
                    ...(i < 2 ? { left: i === 0 ? 40 : 40 + cols[0].w, zIndex: 3 } : {}) }}>{c.l}</th>
                ))}
                {canEdit && <th style={{ ...th, minWidth: 44, width: 44 }} />}
              </tr>
            </thead>
            <tbody>
              {shown.map((r, i) => (
                <Row key={r.id} row={r} n={i + 1} cols={cols} canEdit={canEdit} onSave={onSave} onDelete={onDelete} />
              ))}
              {!shown.length && !data.loading && (
                <tr><td colSpan={cols.length + 2} style={{ padding: 20, color: C.sub }}>
                  {rows.length ? "Nobody matches these filters." : "The list is empty."}</td></tr>
              )}
            </tbody>
          </table>
        </div>
      ) : (
        <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, overflow: "auto", maxWidth: 900 }}>
          <table style={{ borderCollapse: "collapse", width: "100%", fontSize: 13 }}>
            <thead>
              <tr>
                {[GROUPS.find(g => g.k === groupBy).l, "Staff (CE)", "FTE", "Contract", "Working", "Left", "Total"].map((h, i) => (
                  <th key={h} style={{ ...th, position: "static", textAlign: i ? "right" : "left" }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {groups.map(x => (
                <tr key={x.g} onClick={() => pickGroup(x.g)} style={{ cursor: "pointer" }} title="Show these people">
                  <td style={{ ...td, fontWeight: 700 }}>{x.g}</td>
                  {[x.CE, x.FTE, x.CONTRACT, x.working, x.left, x.working + x.left].map((n, i) => (
                    <td key={i} style={{ ...td, textAlign: "right", fontVariantNumeric: "tabular-nums",
                                         fontWeight: i === 5 ? 800 : 400, color: n ? C.ink : C.mut }}>{n}</td>
                  ))}
                </tr>
              ))}
              {groups.length > 0 && (
                <tr style={{ background: C.head }}>
                  <td style={{ ...td, fontWeight: 800 }}>Total</td>
                  {["CE", "FTE", "CONTRACT", "working", "left"].map(k => (
                    <td key={k} style={{ ...td, textAlign: "right", fontWeight: 800 }}>{groups.reduce((s, x) => s + x[k], 0)}</td>
                  ))}
                  <td style={{ ...td, textAlign: "right", fontWeight: 900 }}>{shown.length}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {adding && <AddForm token={token} defType={type === "ALL" ? "CONTRACT" : type} onClose={() => setAdding(false)}
                          onAdded={(row) => { setData(d => ({ ...d, rows: [row, ...d.rows] })); setAdding(false);
                                              say(`${row.name} added`); }} />}
    </div>
  );
}
const th = { boxSizing: "border-box", position: "sticky", top: 0, zIndex: 2, background: C.head, color: C.sub, fontSize: 12, fontWeight: 800,
             textAlign: "left", padding: "8px 8px", borderBottom: `1px solid #cbd5e1`, borderRight: `1px solid ${C.line}`,
             whiteSpace: "nowrap" };
const td = { padding: "7px 10px", borderBottom: `1px solid ${C.line}` };

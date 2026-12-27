// ───────────────────────────────────────────────────────────────────────
// FaultHistory.jsx   (/fault-history)   2026-09-27
// ───────────────────────────────────────────────────────────────────────
// Every fault the collectors have recorded from the bits assigned in
// Maintenance → Fault Config.  Those 158 assigned bits were never read by
// anything until now; the line's own collector reads them (it holds the only
// PLC session) and writes one row per fault: rising edge opens it, falling
// edge closes it with a duration.
//
// The page is about HOW OFTEN, not how long (operator 27-Sep: "mujhe fault ki
// timing nhi chahiye blki frequency and occurance chahiye").  So every number
// here counts OCCURRENCES: the Pareto ranks faults by how many times they
// happened, and the frequency strips show occurrences per date and per shift.
// Duration is still recorded in the table, it is simply not what this page
// reports.
//
// Filters: date range, zone, line, machine, fault, shift, still-on/cleared.
// Pareto is computed over the SAME filter, so the table and the chart never
// disagree.  Excel carries three sheets: Occurrences, Pareto, Frequency.
// ───────────────────────────────────────────────────────────────────────
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../api/client";
import PageTopbar from "../components/PageTopbar";
import DateInput from "../components/DateInput";
import { fmtDate, fmtDateTime } from "../utils/dateFmt";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const dt = (v) => v ? new Date(v).toLocaleString("en-GB",
  { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—";
const todayStr = () => new Date().toISOString().slice(0, 10);
// 2026-12-10 (operator: "sab, category bna de ek hi page pe"; every occurrence still counts) — the category of a
// fault comes from its name (routers/faults.py CAT_RULES); the tiles filter the Pareto and the table.
const CATS = {
  machine: { label: "Machine fault",    c: "#1e40af" },
  quality: { label: "Quality / NG",     c: "#c2410c" },
  safety:  { label: "Safety sensor",    c: "#b91c1c" },
  message: { label: "Operator message", c: "#7c3aed" },
  air:     { label: "Air / utility",    c: "#0891b2" },
  other:   { label: "Other",            c: "#64748b" },
};
const catOf = (k) => CATS[k] || CATS.other;

function CatTile({ label, count, share, color, active, onClick }) {
  return (
    <button data-fault-cat={label} onClick={onClick}
            style={{ textAlign: "left", cursor: "pointer", background: active ? color : "#fff",
                     color: active ? "#fff" : "#0f172a", border: `1px solid ${active ? color : "#e2e8f0"}`,
                     borderLeft: `4px solid ${color}`, borderRadius: 9, padding: "8px 12px", minWidth: 128 }}>
      <div style={{ fontSize: 11, fontWeight: 700, opacity: active ? 0.9 : 1, color: active ? "#fff" : "#64748b" }}>{label}</div>
      <div style={{ fontSize: 20, fontWeight: 800, lineHeight: 1.15 }}>{count}
        {share != null && <span style={{ fontSize: 11, fontWeight: 600, marginLeft: 6, opacity: 0.8 }}>{share}%</span>}</div>
    </button>
  );
}

function Kpi({ label, value, tone }) {
  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderTop: `3px solid ${tone}`,
                  borderRadius: 10, padding: "12px 14px" }}>
      <div style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".05em",
                    color: "#64748b" }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 800, color: "#0f172a", marginTop: 2 }}>{value}</div>
    </div>
  );
}

function FaultHistoryTab({ tabs }) {
  const { token, canAccessModule } = useAuth();
  const canMod = (m) => (canAccessModule ? canAccessModule("fault-history", m) : true);
  const [f, setF] = useState({
    date_from: new Date(Date.now() - 6 * 864e5).toISOString().slice(0, 10),
    date_to: todayStr(), zone_id: "", line_id: "", machine_id: "",
    fault: "", shift: "", state: "", category: "",
  });
  const [d, setD] = useState(null);
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [auto, setAuto] = useState(false);
  const [qf, setQf] = useState(null);         // 18-Dec: the filter the shown Pareto was loaded with
  const [drill, setDrill] = useState(null);   // 18-Dec: fault name whose breakup is open

  const qs = useCallback((pg) => {
    const p = new URLSearchParams({ page: String(pg), page_size: "200" });
    Object.entries(f).forEach(([k, v]) => { if (v !== "" && v != null) p.set(k, v); });
    return p;
  }, [f]);

  const load = useCallback(async (pg = 1) => {
    setBusy(true); setErr("");
    try {
      setD(await api.get(`/api/faults/history?${qs(pg)}`, token));
      setQf({ ...f });
      setPage(pg);
    } catch (e) {
      setErr(String(e?.message || e).includes("404")
        ? "This page becomes active after the next MES-API restart."
        : (e?.message || "Could not load fault history."));
    }
    setBusy(false);
  }, [qs, token, f]);

  useEffect(() => { load(1); }, [token]);   // eslint-disable-line
  // 2026-12-10 — a category tile reloads at once with that category
  useEffect(() => { if (d) load(1); }, [f.category]);   // eslint-disable-line
  useEffect(() => {
    if (!auto) return;
    const t = setInterval(() => load(page), 20000);
    return () => clearInterval(t);
  }, [auto, page, load]);

  const download = async () => {
    const p = qs(1); p.delete("page"); p.delete("page_size");
    //  Same relative-URL + bearer pattern the other exports use.
    const jwt = token || sessionStorage.getItem("mes_token") || "";
    const r = await fetch(`/api/faults/history-excel?${p}`,
                          { headers: { Authorization: `Bearer ${jwt}` } });
    if (!r.ok) { setErr("Export failed."); return; }
    const b = await r.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(b);
    a.download = `fault_history_${f.date_from}_${f.date_to}.xlsx`;
    a.click(); URL.revokeObjectURL(a.href);
  };

  const set = (k) => (e) => setF(x => ({
    ...x, [k]: e.target.value,
    ...(k === "zone_id" ? { line_id: "", machine_id: "" } : {}),
    ...(k === "line_id" ? { machine_id: "" } : {}),
  }));

  const zones = useMemo(() => {
    const m = new Map();
    for (const l of (d?.lines || [])) if (l.zone_id) m.set(String(l.zone_id), l.zone_name);
    return [...m.entries()];
  }, [d]);
  const lines = useMemo(() => (d?.lines || [])
    .filter(l => !f.zone_id || String(l.zone_id) === f.zone_id), [d, f.zone_id]);
  // 16-Nov-2026 — with a zone picked and Line = All, Machine lists only that
  // zone's machines (it listed every machine).
  const machines = useMemo(() => {
    const zoneLines = new Set(lines.map(l => String(l.id)));
    return (d?.machines || []).filter(m => f.line_id
      ? String(m.line_id) === f.line_id
      : (!f.zone_id || zoneLines.has(String(m.line_id))));
  }, [d, f.line_id, f.zone_id, lines]);

  const k = d?.kpis || {};
  const pareto = d?.pareto || [];
  const maxHits = pareto.length ? pareto[0].hits || 1 : 1;
  const byDate = d?.by_date || [];
  const byShift = d?.by_shift || [];
  const maxDay = byDate.reduce((m, r) => Math.max(m, r.hits), 1);
  const pages = Math.max(1, Math.ceil((d?.total || 0) / 200));

  const inp = { padding: "6px 9px", border: "1px solid #cbd5e1", borderRadius: 7, fontSize: 12.5 };
  const lbl = { display: "grid", gap: 3, fontSize: 10.5, fontWeight: 700, color: "#64748b" };
  const th = { textAlign: "left", padding: "9px 10px", borderBottom: "1px solid #e2e8f0",
               fontSize: 11, textTransform: "uppercase", color: "#64748b", whiteSpace: "nowrap" };
  const td = { padding: "8px 10px", verticalAlign: "top" };

  return (
    <div style={{ padding: 16, maxWidth: 1360, margin: "0 auto" }}>
      <PageTopbar leading="Fault" accent="History" />
      {tabs}
      <div style={{ color: "#64748b", fontSize: 13, margin: "2px 0 14px" }}>
        Faults recorded from the bits assigned in Maintenance → Fault Config. A fault opens
        when its bit turns on and closes when it turns off, so the duration is the real time
        the machine held that fault.
      </div>

      {err && <div style={{ background: "#fee2e2", color: "#b91c1c", padding: "10px 14px",
                            borderRadius: 8, marginBottom: 12, fontSize: 13 }}>{err}</div>}

      <div style={{ display: "grid", gap: 10, marginBottom: 14,
                    gridTemplateColumns: "repeat(auto-fill,minmax(150px,1fr))" }}>
        <Kpi label="Occurrences" value={k.occurrences ?? "—"} tone="#1e40af" />
        <Kpi label="Per day" value={k.per_day ?? "—"} tone="#0891b2" />
        <Kpi label="Distinct faults" value={k.distinct_faults ?? "—"} tone="#7c3aed" />
        <Kpi label="Still on now" value={k.open ?? "—"} tone={k.open ? "#b91c1c" : "#15803d"} />
      </div>
      {/* 2026-12-07 (operator): count only real (HMI) faults — routers/faults.py FAULT_MIN_ON_S */}
      <div data-fault-rule style={{ fontSize: 12, color: "#64748b", margin: "-6px 0 12px" }}>
        A fault counts only when it stayed ON 5 s or more. A sensor that blinks during normal work (light curtain, area
        sensor) is not an HMI alarm. Time between shifts is not counted.
      </div>
      {(d?.categories || []).length > 0 && (() => {
        const all = d.categories.reduce((a, x) => a + x.count, 0);
        return (
          <div style={{ marginBottom: 14 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <CatTile label="All categories" count={all} color="#0f172a" active={!f.category}
                       onClick={() => setF(x => ({ ...x, category: "" }))} />
              {d.categories.filter(x => x.count > 0 || x.key !== "other").map(x => (
                <CatTile key={x.key} label={x.label} count={x.count} color={catOf(x.key).c}
                         share={all ? Math.round(100 * x.count / all) : 0} active={f.category === x.key}
                         onClick={() => setF(y => ({ ...y, category: y.category === x.key ? "" : x.key }))} />))}
            </div>
            <div style={{ fontSize: 11.5, color: "#94a3b8", marginTop: 5 }}>
              Every occurrence is counted. The category comes from the fault's name; tap one to see only that category.
            </div>
          </div>);
      })()}

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-end",
                    marginBottom: 14 }}>
        <label style={lbl}>FROM<DateInput value={f.date_from} max={f.date_to}
                                      onChange={set("date_from")} style={inp} /></label>
        <label style={lbl}>TO<DateInput value={f.date_to} min={f.date_from}
                                    onChange={set("date_to")} style={inp} /></label>
        <label style={lbl}>ZONE
          <ZoneSelect value={f.zone_id} onChange={set("zone_id")} style={{ ...inp, minWidth: 130 }}>
            <option value="">All zones</option>
            {zones.map(([id, nm]) => <option key={id} value={id}>{nm}</option>)}
          </ZoneSelect></label>
        <label style={lbl}>LINE
          <select value={f.line_id} onChange={set("line_id")} style={{ ...inp, minWidth: 150 }} disabled={!f.zone_id}>
            <option value="">{f.zone_id ? "All lines" : "All lines (pick a zone)"}</option>
            {lines.map(l => <option key={l.id} value={l.id}>{l.line_name}</option>)}
          </select></label>
        <label style={lbl}>MACHINE
          <select value={f.machine_id} onChange={set("machine_id")} style={{ ...inp, minWidth: 170 }} disabled={!f.line_id}>
            <option value="">{f.line_id ? "All machines" : "All (pick a line)"}</option>
            {machines.map(m => <option key={m.machine_id} value={m.machine_id}>{m.machine_name}</option>)}
          </select></label>
        <label style={lbl}>FAULT
          <select value={f.fault} onChange={set("fault")} style={{ ...inp, minWidth: 200 }}>
            <option value="">All faults</option>
            {(d?.faults || []).map(x => <option key={x} value={x}>{x}</option>)}
          </select></label>
        <label style={lbl}>SHIFT
          <select value={f.shift} onChange={set("shift")} style={inp}>
            <option value="">All</option><option value="A">A</option><option value="B">B</option>
          </select></label>
        <label style={lbl}>STATE
          <select value={f.state} onChange={set("state")} style={inp}>
            <option value="">All</option><option value="open">Still on</option>
            <option value="closed">Cleared</option>
          </select></label>
        <button onClick={() => load(1)} disabled={busy}
                style={{ background: "#1e40af", color: "#fff", border: "none", borderRadius: 7,
                         padding: "8px 18px", fontSize: 13, fontWeight: 700, cursor: "pointer" }}>
          {busy ? "Loading…" : "Load"}</button>
        <button data-export onClick={download} style={{ ...inp, cursor: "pointer", fontWeight: 600 }}>⬇ Excel</button>
        <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5,
                        color: "#64748b", paddingBottom: 6 }}>
          <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />
          Auto-refresh
        </label>
      </div>

      {canMod("pareto") && pareto.length > 0 && (
        <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10,
                      padding: 14, marginBottom: 14 }}>
          <div style={{ fontSize: 14, fontWeight: 700, marginBottom: 2 }}>
            Pareto — which faults happen most often</div>
          <div style={{ fontSize: 12, color: "#64748b", marginBottom: 10 }}>
            Same filter as the table below. <b>{pareto.findIndex(p => p.cum_pct >= 80) + 1 || pareto.length}</b>
            {" "}of {pareto.length} faults account for 80% of all occurrences.
            {" "}<b style={{ color: "#1e40af" }}>Tap a fault for its full breakup</b> (line, machine, day, hour, every occurrence).
          </div>
          {/* 27-Nov — phone: the columns keep their width and the table scrolls sideways in its card */}
          <div style={{ overflowX: "auto" }}><div style={{ minWidth: 620 }}>
          <div style={{ display: "flex", gap: 10, fontSize: 10.5, fontWeight: 700,
                        color: "#94a3b8", textTransform: "uppercase", marginBottom: 4 }}>
            <div style={{ width: 280 }}>Fault</div><div style={{ flex: 1 }} />
            <div style={{ width: 58, textAlign: "right" }}>Times</div>
            <div style={{ width: 52, textAlign: "right" }}>Share</div>
            <div style={{ width: 58, textAlign: "right" }}>Cum</div>
            <div style={{ width: 66, textAlign: "right" }}
                 title="Occurrences per shift, over the A/B shifts it occurred in. Hits in the gap between shifts are not counted here.">Per shift</div>
            <div style={{ width: 58, textAlign: "right" }}
                 title="Number of A/B shifts in which this fault occurred">Shifts</div>
            <div style={{ width: 14 }} />
          </div>
          {pareto.slice(0, 15).map(p => (
            <div key={p.fault_name} data-fd-open={p.fault_name} role="button" tabIndex={0}
                 onClick={() => setDrill(p.fault_name)}
                 onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setDrill(p.fault_name); } }}
                 title={`${p.fault_name}: tap for the full breakup`}
                 className="fd-par-row"
                 style={{ display: "flex", alignItems: "center", gap: 10, cursor: "pointer", borderRadius: 6,
                          margin: "0 -6px 2px", padding: "2px 6px", fontSize: 12.5 }}>
              <div style={{ width: 280, overflow: "hidden", textOverflow: "ellipsis",
                            whiteSpace: "nowrap" }} title={`${p.fault_name} · ${catOf(p.category).label}`}>
                <span style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, marginRight: 6,
                               background: catOf(p.category).c }} />{p.fault_name}</div>
              <div style={{ flex: 1, background: "#f1f5f9", borderRadius: 4, height: 16 }}>
                <div style={{ width: `${Math.max(2, 100 * p.hits / maxHits)}%`, height: "100%",
                              background: "#1e40af", borderRadius: 4 }} />
              </div>
              <div style={{ width: 58, textAlign: "right", fontWeight: 800 }}>{p.hits}</div>
              <div style={{ width: 52, textAlign: "right", color: "#64748b" }}>{p.pct}%</div>
              <div style={{ width: 58, textAlign: "right", color: "#94a3b8" }}>Σ {p.cum_pct}%</div>
              <div style={{ width: 66, textAlign: "right", color: "#0891b2", fontWeight: 700 }}>
                {p.per_shift_seen ?? "—"}</div>
              <div style={{ width: 58, textAlign: "right", color: "#64748b" }}>{p.on_shifts ?? "—"}</div>
              <div style={{ width: 14, color: "#1e40af", fontWeight: 800, fontSize: 15 }}>›</div>
            </div>))}
          </div></div>
          <style>{".fd-par-row:hover,.fd-par-row:focus-visible{background:#eff6ff;outline:none}"}</style>
        </div>)}
      {drill && <FaultDrill name={drill} filter={qf || f} lines={d?.lines || []} token={token} onClose={() => setDrill(null)} />}

      {canMod("pareto") && byDate.length > 0 && (
        <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10,
                      padding: 14, marginBottom: 14 }}>
          <div style={{ fontSize: 14, fontWeight: 700, marginBottom: 8 }}>
            How often — occurrences per day</div>
          <div style={{ display: "flex", gap: 3, alignItems: "flex-end", height: 90,
                        overflowX: "auto", paddingBottom: 4 }}>
            {byDate.map(r => (
              <div key={r.date} title={`${r.date} — ${r.hits}`}
                   style={{ minWidth: 26, display: "flex", flexDirection: "column",
                            alignItems: "center", gap: 3 }}>
                <div style={{ fontSize: 10.5, fontWeight: 700, color: "#0f172a" }}>{r.hits}</div>
                <div style={{ width: 20, height: `${Math.max(3, 62 * r.hits / maxDay)}px`,
                              background: "#1e40af", borderRadius: "3px 3px 0 0" }} />
                <div style={{ fontSize: 9.5, color: "#94a3b8" }}>{r.date.slice(5)}</div>
              </div>))}
          </div>
          {byShift.length > 0 && (
            <div style={{ marginTop: 10, display: "flex", gap: 14, flexWrap: "wrap",
                          fontSize: 12.5, color: "#64748b" }}>
              <b style={{ color: "#0f172a" }}>By shift:</b>
              {byShift.map(r => (
                <span key={r.shift}>shift {r.shift} — <b style={{ color: "#0f172a" }}>{r.hits}</b></span>))}
            </div>)}
        </div>)}

      {canMod("table") && (
      <div style={{ overflowX: "auto", border: "1px solid #e2e8f0", borderRadius: 10,
                    background: "#fff" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5, minWidth: 1160 }}>
          <thead><tr style={{ background: "#f8fafc" }}>
            {["Occurred at", "Zone / line", "Machine", "Fault", "Category", "Bit",
              "Date", "Shift", "State"].map(h => <th key={h} style={th}>{h}</th>)}
          </tr></thead>
          <tbody>
            {(d?.rows || []).length === 0 && !busy && (
              <tr><td colSpan={9} style={{ padding: 24, textAlign: "center", color: "#94a3b8" }}>
                No fault recorded in this range.
              </td></tr>)}
            {(d?.rows || []).map(r => (
              <tr key={r.id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                <td style={td}>{dt(r.started_at)}</td>
                <td style={td}><b>{r.line_name || r.line_id}</b>
                  <div style={{ color: "#94a3b8", fontSize: 11 }}>{r.zone_name}</div></td>
                <td style={td}>{r.machine_name || r.machine_id}</td>
                <td style={{ ...td, maxWidth: 300 }}>{r.fault_name}</td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>
                  <span style={{ fontSize: 11.5, fontWeight: 700, color: catOf(r.category).c, border: `1px solid ${catOf(r.category).c}55`,
                                 background: `${catOf(r.category).c}12`, borderRadius: 10, padding: "1px 8px" }}>
                    {catOf(r.category).label}</span></td>
                <td style={{ ...td, fontFamily: "monospace" }}>{r.address}</td>
                <td style={td}>{r.record_date || "—"}</td>
                <td style={td}>{r.shift_name || "—"}</td>
                <td style={td}>{r.ended_at
                  ? <span style={{ color: "#15803d" }}>cleared</span>
                  : <span style={{ color: "#b91c1c", fontWeight: 700 }}>STILL ON</span>}</td>
              </tr>))}
          </tbody>
        </table>
      </div>)}

      {pages > 1 && (
        <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10, fontSize: 12.5 }}>
          <button onClick={() => load(page - 1)} disabled={page <= 1 || busy}
                  style={{ ...inp, cursor: "pointer" }}>‹ Prev</button>
          <span style={{ color: "#64748b" }}>Page {page} of {pages} · {d?.total} occurrences</span>
          <button onClick={() => load(page + 1)} disabled={page >= pages || busy}
                  style={{ ...inp, cursor: "pointer" }}>Next ›</button>
        </div>)}
    </div>
  );
}


// ───────────────────────────────────────────────────────────────────────
// 2026-12-18 — "Final Fault Videos" tab (operator: "seat slider ki final machine par jo fault aa rhe h uski video clip
// chahiye ek alg tab me … only final machine seat sliders").  The 9 Seat Slider Final Inspection machines; the same
// counting rule as the Fault History tab (ON 5 s or more, no time between shifts).  The clip is cut from that Final's
// camera recording when ▶ is pressed: 10 s before the fault -> 10 s after it clears, at most 2 min.  The camera
// recordings are kept ~1.5-2 days, so an older fault has no video (routers/faults.py /final-videos).
// ───────────────────────────────────────────────────────────────────────
const TABS = [{ key: "history", label: "Fault History" }, { key: "videos", label: "Final Fault Videos · Seat Slider" }];

function FaultTabs({ tab, onTab }) {
  return (
    <div data-fault-tabs style={{ display: "flex", gap: 6, margin: "4px 0 12px", borderBottom: "1px solid #e2e8f0", flexWrap: "wrap" }}>
      {TABS.map(x => (
        <button key={x.key} data-fault-tab={x.key} onClick={() => onTab(x.key)}
                style={{ border: "none", background: "none", cursor: "pointer", fontFamily: "inherit", fontSize: 13.5,
                         fontWeight: 800, padding: "8px 14px", marginBottom: -1,
                         color: tab === x.key ? "#1e40af" : "#64748b",
                         borderBottom: `3px solid ${tab === x.key ? "#1e40af" : "transparent"}` }}>{x.label}</button>))}
    </div>
  );
}

export default function FaultHistory() {
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") === "videos" ? "videos" : "history";
  const onTab = (k) => setSp(p => { const n = new URLSearchParams(p); if (k === "videos") n.set("tab", "videos"); else n.delete("tab"); return n; },
                             { replace: true });
  const tabs = <FaultTabs tab={tab} onTab={onTab} />;
  return tab === "videos" ? <FinalFaultVideos tabs={tabs} /> : <FaultHistoryTab tabs={tabs} />;
}

const dayStr = (ms) => { const d = new Date(ms); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const fmtDur = (s) => {
  s = Math.round(Number(s) || 0);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
};
const hms = (iso) => (iso ? String(iso).slice(11, 19) : "");

function FinalFaultVideos({ tabs }) {
  const { token } = useAuth();
  const [f, setF] = useState(() => ({ date_from: dayStr(Date.now() - 864e5), date_to: dayStr(Date.now()),
                                     line_id: "", fault: "", shift: "", category: "" }));
  const [d, setD] = useState(null);
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [auto, setAuto] = useState(false);
  const [play, setPlay] = useState(null);

  const load = useCallback(async (pg = 1) => {
    setBusy(true); setErr("");
    const p = new URLSearchParams({ page: String(pg), page_size: "200" });
    Object.entries(f).forEach(([k, v]) => { if (v !== "" && v != null) p.set(k, v); });
    try {
      setD(await api.get(`/api/faults/final-videos?${p}`, token));
      setPage(pg);
    } catch (e) {
      setErr(String(e?.message || e).includes("404")
        ? "This tab becomes active after the next MES-API restart."
        : (e?.message || "Could not load the Final faults."));
    }
    setBusy(false);
  }, [f, token]);

  useEffect(() => { load(1); }, [token]);            // eslint-disable-line
  useEffect(() => { if (d) load(1); }, [f.category]); // eslint-disable-line
  useEffect(() => {
    if (!auto) return undefined;
    const t = setInterval(() => load(page), 20000);
    return () => clearInterval(t);
  }, [auto, page, load]);

  const set = (k) => (e) => setF(x => ({ ...x, [k]: e.target.value }));
  const rows = d?.rows || [];
  const withVideo = rows.filter(r => r.video).length;
  const pages = Math.max(1, Math.ceil((d?.total || 0) / 200));
  const inp = { padding: "6px 9px", border: "1px solid #cbd5e1", borderRadius: 7, fontSize: 12.5 };
  const lbl = { display: "grid", gap: 3, fontSize: 10.5, fontWeight: 700, color: "#64748b" };
  const th = { textAlign: "left", padding: "9px 10px", borderBottom: "1px solid #e2e8f0",
               fontSize: 11, textTransform: "uppercase", color: "#64748b", whiteSpace: "nowrap" };
  const td = { padding: "8px 10px", verticalAlign: "middle" };

  return (
    <div style={{ padding: 16, maxWidth: 1360, margin: "0 auto" }}>
      <PageTopbar leading="Fault" accent="History" />
      {tabs}
      <div data-fv-note style={{ color: "#64748b", fontSize: 13, margin: "2px 0 12px" }}>
        Faults of the 9 Seat Slider Final Inspection machines, with the camera clip of each one: from 10 s before the
        fault to 10 s after it clears (at most 2 min). Camera recordings are kept about 1.5–2 days, so older faults
        have no video. A fault counts when it stayed ON 5 s or more, as on the Fault History tab.
      </div>

      {err && <div style={{ background: "#fee2e2", color: "#b91c1c", padding: "10px 14px",
                            borderRadius: 8, marginBottom: 12, fontSize: 13 }}>{err}</div>}

      {(d?.categories || []).length > 0 && (() => {
        const all = d.categories.reduce((a, x) => a + x.count, 0);
        return (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
            <CatTile label="All categories" count={all} color="#0f172a" active={!f.category}
                     onClick={() => setF(x => ({ ...x, category: "" }))} />
            {d.categories.filter(x => x.count > 0 || x.key !== "other").map(x => (
              <CatTile key={x.key} label={x.label} count={x.count} color={catOf(x.key).c}
                       share={all ? Math.round(100 * x.count / all) : 0} active={f.category === x.key}
                       onClick={() => setF(y => ({ ...y, category: y.category === x.key ? "" : x.key }))} />))}
          </div>);
      })()}

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 14 }}>
        <label style={lbl}>FROM<DateInput value={f.date_from} max={f.date_to} onChange={set("date_from")} style={inp} /></label>
        <label style={lbl}>TO<DateInput value={f.date_to} min={f.date_from} onChange={set("date_to")} style={inp} /></label>
        <label style={lbl}>LINE
          <select data-fv-line value={f.line_id} onChange={set("line_id")} style={{ ...inp, minWidth: 150 }}>
            <option value="">All 9 Finals</option>
            {(d?.lines || []).map(l => <option key={l.id} value={l.id}>{l.line_name}</option>)}
          </select></label>
        <label style={lbl}>FAULT
          <select value={f.fault} onChange={set("fault")} style={{ ...inp, minWidth: 200, maxWidth: 320 }}>
            <option value="">All faults</option>
            {(d?.faults || []).map(x => <option key={x} value={x}>{x}</option>)}
          </select></label>
        <label style={lbl}>SHIFT
          <select value={f.shift} onChange={set("shift")} style={inp}>
            <option value="">All</option><option value="A">A</option><option value="B">B</option>
          </select></label>
        <button onClick={() => load(1)} disabled={busy}
                style={{ background: "#1e40af", color: "#fff", border: "none", borderRadius: 7,
                         padding: "8px 18px", fontSize: 13, fontWeight: 700, cursor: "pointer" }}>
          {busy ? "Loading…" : "Load"}</button>
        <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "#64748b", paddingBottom: 6 }}>
          <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />
          Auto-refresh
        </label>
        {d && <span data-fv-count style={{ fontSize: 12.5, color: "#64748b", paddingBottom: 7 }}>
          <b style={{ color: "#0f172a" }}>{d.total}</b> faults · <b style={{ color: "#15803d" }}>{withVideo}</b> of {rows.length} shown have video</span>}
      </div>

      <div style={{ overflowX: "auto", border: "1px solid #e2e8f0", borderRadius: 10, background: "#fff" }}>
        <table data-fv-table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5, minWidth: 980 }}>
          <thead><tr style={{ background: "#f8fafc" }}>
            {["Video", "Occurred at", "Line", "Fault", "Category", "On for", "Shift", "State"].map(h => <th key={h} style={th}>{h}</th>)}
          </tr></thead>
          <tbody>
            {rows.length === 0 && !busy && (
              <tr><td colSpan={8} style={{ padding: 24, textAlign: "center", color: "#94a3b8" }}>
                No Seat Slider Final fault in this range.</td></tr>)}
            {rows.map(r => (
              <tr key={r.id} data-fv-row={r.id} style={{ borderBottom: "1px solid #f1f5f9", background: play?.id === r.id ? "#eff6ff" : undefined }}>
                <td style={td}>
                  {r.video
                    ? <button data-fv-play={r.id} onClick={() => setPlay(r)} title={`Clip ${hms(r.clip_from)} → ${hms(r.clip_to)} (${Math.round(r.clip_s)} s)`}
                              style={{ border: "1px solid #bfd0e3", background: "#eaf1f8", color: "#1e3a5f", borderRadius: 7,
                                       padding: "4px 10px", fontSize: 12, fontWeight: 800, cursor: "pointer", fontFamily: "inherit",
                                       whiteSpace: "nowrap" }}>▶ Play</button>
                    : <span data-fv-novideo={r.id} title={r.video_why === "recording no longer kept"
                        ? "The camera recording of this time is no longer kept (about 1.5–2 days)." : (r.video_why || "")}
                            style={{ fontSize: 11.5, color: "#94a3b8", whiteSpace: "nowrap" }}>No video</span>}
                </td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>{fmtDateTime(r.started_at, { sec: true })}</td>
                <td style={td}><b>{r.line_name}</b></td>
                <td style={{ ...td, maxWidth: 320 }}>{r.fault_name}</td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>
                  <span style={{ fontSize: 11.5, fontWeight: 700, color: catOf(r.category).c, border: `1px solid ${catOf(r.category).c}55`,
                                 background: `${catOf(r.category).c}12`, borderRadius: 10, padding: "1px 8px" }}>
                    {catOf(r.category).label}</span></td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>{fmtDur(r.dur_s)}</td>
                <td style={td}>{r.shift_name || "—"}</td>
                <td style={td}>{r.ended_at
                  ? <span style={{ color: "#15803d" }}>cleared</span>
                  : <span style={{ color: "#b91c1c", fontWeight: 700 }}>STILL ON</span>}</td>
              </tr>))}
          </tbody>
        </table>
      </div>

      {pages > 1 && (
        <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10, fontSize: 12.5 }}>
          <button onClick={() => load(page - 1)} disabled={page <= 1 || busy} style={{ ...inp, cursor: "pointer" }}>‹ Prev</button>
          <span style={{ color: "#64748b" }}>Page {page} of {pages} · {d?.total} faults</span>
          <button onClick={() => load(page + 1)} disabled={page >= pages || busy} style={{ ...inp, cursor: "pointer" }}>Next ›</button>
        </div>)}

      {play && <FaultVideoPlayer row={play} token={token} onClose={() => setPlay(null)} />}
    </div>
  );
}

const V_ERRORS = {
  1: "The video was stopped.",
  2: "Network problem while loading the video. Check the connection and try again.",
  3: "This device could not decode the video.",
  4: "No video for this fault (the camera may have been off, or the recording is no longer kept).",
};

// The clip plays muted and by itself (the clips have no sound); the browser pulls it in pieces (HTTP Range).
// Closing drops the video source so the buffer is released at once.
function FaultVideoPlayer({ row, token, onClose }) {
  const vref = useRef(null);
  const [state, setState] = useState("load");   // load | play | paused | error
  const [err, setErr] = useState("");
  const jwt = token || sessionStorage.getItem("mes_token") || "";
  const src = `/api/faults/final-videos/${row.id}/video?token=${encodeURIComponent(jwt)}`;
  const lead = Math.max(0, Math.round((new Date(row.started_at) - new Date(row.clip_from)) / 1000));
  useLayoutEffect(() => () => {
    const v = vref.current;
    if (!v) return;
    try { v.pause(); v.removeAttribute("src"); v.load(); } catch { /* already gone */ }
  }, []);
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const start = () => {
    const v = vref.current;
    if (!v) return;
    const p = v.play();
    if (p && p.catch) p.catch(() => setState(s => (s === "error" ? s : "paused")));
  };
  const overlay = { position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
                    pointerEvents: "none", color: "#e2e8f0", fontSize: 13.5, fontWeight: 700, textAlign: "center", padding: 20 };
  return createPortal(
    <div data-fv-player onClick={onClose}
         style={{ position: "fixed", inset: 0, zIndex: 20000, background: "rgba(2,6,23,.82)", display: "flex",
                  alignItems: "center", justifyContent: "center", padding: 14 }}>
      <div onClick={(e) => e.stopPropagation()}
           style={{ width: "min(960px, 100%)", background: "#0f172a", borderRadius: 14, overflow: "hidden",
                    boxShadow: "0 24px 70px rgba(0,0,0,.6)", fontFamily: "'Barlow',system-ui,sans-serif" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "10px 14px", color: "#e2e8f0", flexWrap: "wrap" }}>
          <span style={{ fontSize: 14.5, fontWeight: 800 }}>▶ {row.line_name}</span>
          <span style={{ fontSize: 12.5, fontWeight: 700, color: "#cbd5e1", flex: 1, minWidth: 0, overflow: "hidden",
                         textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={row.fault_name}>{row.fault_name}</span>
          <span style={{ fontSize: 12, fontWeight: 600, color: "#94a3b8", whiteSpace: "nowrap" }}>
            {fmtDateTime(row.started_at, { sec: true })} · on for {fmtDur(row.dur_s)}</span>
          <button data-fv-close onClick={onClose} title="Close"
                  style={{ border: "none", background: "#1e293b", color: "#e2e8f0", borderRadius: 8, width: 32, height: 32,
                           fontSize: 18, cursor: "pointer", fontFamily: "inherit" }}>×</button>
        </div>
        <div style={{ position: "relative", background: "#000", minHeight: 220, display: "flex", alignItems: "center", justifyContent: "center" }}>
          <video ref={vref} src={src} controls controlsList="nodownload" disablePictureInPicture playsInline autoPlay muted preload="auto"
                 onLoadedMetadata={start}
                 onPlaying={() => setState("play")}
                 onWaiting={() => setState(s => (s === "play" ? "load" : s))}
                 onCanPlay={() => setState(s => (s === "load" && !vref.current?.paused ? "play" : s))}
                 onError={() => { setErr(V_ERRORS[vref.current?.error?.code] || "The video could not be loaded."); setState("error"); }}
                 style={{ width: "100%", maxHeight: "76vh", display: "block", background: "#000" }} />
          {state === "load" && <div style={overlay}>Cutting the clip from the camera recording…</div>}
          {state === "paused" && (
            <div style={{ ...overlay, pointerEvents: "auto" }}>
              <button onClick={start} title="Play"
                      style={{ border: "none", background: "rgba(37,99,235,.95)", color: "#fff", borderRadius: 99, width: 76, height: 76,
                               fontSize: 30, cursor: "pointer", fontFamily: "inherit", boxShadow: "0 8px 30px rgba(0,0,0,.5)" }}>▶</button>
            </div>)}
          {state === "error" && (
            <div data-fv-error style={{ ...overlay, background: "rgba(0,0,0,.75)", flexDirection: "column", gap: 6 }}>
              <div style={{ fontSize: 26 }}>⚠</div>{err}
            </div>)}
        </div>
        <div style={{ padding: "8px 14px", fontSize: 12, fontWeight: 600, color: "#94a3b8", background: "#111827" }}>
          Clip {hms(row.clip_from)} → {hms(row.clip_to)} ({Math.round(row.clip_s)} s). The fault starts at 0:{String(lead).padStart(2, "0")}
          {Number(row.dur_s) + 20 > 120 ? "; it lasted longer than the clip, so only its first part is shown." : "."}
        </div>
      </div>
    </div>,
    document.body
  );
}


// ───────────────────────────────────────────────────────────────────────
// 2026-12-18 — Pareto drill-down (operator, photo of the Pareto: "jaise area sensor ki frequency, un timing par click
// kr hi uski summary aa jaye full breakup end level tk line wise etc sb").  Tap a fault -> its full breakup over the
// SAME filter and counting rule: where (line / machine / bit), when (production day A / B, hour of the day, line x
// day), how long it stays ON, and every occurrence (Seat Slider Final ones with ▶ video while the recording is kept).
// Tap a line or machine row to narrow everything below to it.  No export (LAN rule).  routers/faults.py /history-detail
// ───────────────────────────────────────────────────────────────────────
const C_A = "#1e40af", C_B = "#d97706";          // shift A / shift B (blue / amber: told apart without colour vision too)
const fmtOn = (s) => {
  s = Math.round(Number(s) || 0);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s % 60 ? ` ${s % 60} s` : ""}`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
};
const ddmm = (iso) => (iso ? `${String(iso).slice(8, 10)}-${String(iso).slice(5, 7)}` : "");

function FdCard({ title, sub, children, style }) {
  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10, padding: 12, minWidth: 0, ...style }}>
      <div style={{ fontSize: 13, fontWeight: 800, color: "#0f172a" }}>{title}</div>
      {sub && <div style={{ fontSize: 11.5, color: "#64748b", margin: "1px 0 8px" }}>{sub}</div>}
      {children}
    </div>
  );
}

function FdKpi({ label, value, sub, tone }) {
  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 9, padding: "8px 12px", minWidth: 104, flex: "1 1 104px" }}>
      <div style={{ fontSize: 10.5, fontWeight: 700, color: "#64748b", textTransform: "uppercase" }}>{label}</div>
      <div style={{ fontSize: 19, fontWeight: 800, color: tone || "#0f172a", lineHeight: 1.2 }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: "#64748b" }}>{sub}</div>}
    </div>
  );
}

function FaultDrill({ name, filter, lines, token, onClose }) {
  const [sel, setSel] = useState({ line: null, machine: null });
  const [res, setRes] = useState({ q: null, d: null, err: "" });   // the answer and the query it belongs to
  const [show, setShow] = useState(100);
  const [play, setPlay] = useState(null);
  const q = useMemo(() => {
    const p = new URLSearchParams({ name, rows_limit: "1000" });
    ["date_from", "date_to", "zone_id", "line_id", "machine_id", "shift", "state", "category"].forEach(k => {
      const v = filter?.[k];
      if (v !== "" && v != null) p.set(k, v);
    });
    if (sel.line) p.set("drill_line", String(sel.line));
    if (sel.machine) p.set("drill_machine", String(sel.machine));
    return p.toString();
  }, [name, filter, sel]);
  useEffect(() => {
    let dead = false;
    api.get(`/api/faults/history-detail?${q}`, token)
      .then(x => { if (!dead) setRes({ q, d: x, err: "" }); })
      .catch(e => { if (!dead) setRes(r => ({ q, d: r.d, err: String(e?.message || e).includes("404")
        ? "The breakup becomes active after the next MES-API restart." : (e?.message || "Could not load the breakup.") })); });
    return () => { dead = true; };
  }, [q, token]);
  const d = res.d, busy = res.q !== q, err = res.q === q ? res.err : "";
  useEffect(() => {                                  // Esc closes the breakup (the video player closes itself first)
    if (play) return undefined;
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose, play]);
  useEffect(() => {                                  // the page behind does not scroll
    const o = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = o; };
  }, []);

  const k = d?.kpis || {};
  const where = useMemo(() => d?.where || [], [d]);
  // the machine rows grouped under their line, lines by their total
  const groups = useMemo(() => {
    const m = new Map();
    where.forEach(r => {
      const g = m.get(r.line_id) || { line_id: r.line_id, line_name: r.line_name, zone_name: r.zone_name, hits: 0, on_s: 0,
                                       open: 0, max_s: 0, last_at: null, rows: [] };
      g.hits += r.hits; g.on_s += r.on_s; g.open += r.open; g.max_s = Math.max(g.max_s, r.max_s);
      if (!g.last_at || r.last_at > g.last_at) g.last_at = r.last_at;
      g.rows.push(r); m.set(r.line_id, g);
    });
    return [...m.values()].sort((a, b) => b.hits - a.hits || String(a.line_name).localeCompare(String(b.line_name)));
  }, [where]);
  const allHits = d?.all_hits || 0;
  const selLine = groups.find(g => g.line_id === sel.line);
  const selMach = where.find(r => r.machine_id === sel.machine);
  const byDay = d?.by_day || [];
  const maxDay = Math.max(1, ...byDay.map(x => x.hits));
  const byHour = d?.by_hour || [];
  const maxHour = Math.max(1, ...byHour.map(x => x.hits));
  const durs = d?.durations || [];
  const maxDur = Math.max(1, ...durs.map(x => x.hits));
  const ld = d?.line_day || { lines: [], days: [], cells: {} };
  const ldMax = Math.max(1, ...Object.values(ld.cells || {}).flatMap(o => Object.values(o)));
  const rows = d?.rows || [];
  const zoneName = filter?.zone_id ? (lines.find(l => String(l.zone_id) === String(filter.zone_id)) || {}).zone_name : "";
  const lineName = filter?.line_id ? (lines.find(l => String(l.id) === String(filter.line_id)) || {}).line_name : "";
  const fText = [`${fmtDate(filter?.date_from)} → ${fmtDate(filter?.date_to)}`, zoneName || (filter?.zone_id ? "1 zone" : "all zones"),
                 lineName, filter?.shift ? `shift ${filter.shift}` : "both shifts",
                 filter?.state === "open" ? "still on only" : filter?.state === "closed" ? "cleared only" : ""].filter(Boolean).join(" · ");
  const th = { textAlign: "left", padding: "7px 8px", borderBottom: "1px solid #e2e8f0", fontSize: 10.5,
               textTransform: "uppercase", color: "#64748b", whiteSpace: "nowrap", background: "#f8fafc" };
  const td = { padding: "6px 8px", verticalAlign: "middle", whiteSpace: "nowrap" };
  const num = { ...td, textAlign: "right" };
  const heat = (n) => (n ? `rgba(30,64,175,${(0.12 + 0.78 * n / ldMax).toFixed(2)})` : "transparent");
  const pick = (line, machine) => {          // a new pick starts at the top of the list (a refresh keeps it)
    setShow(100);
    setSel(s => (s.line === line && s.machine === machine ? { line: null, machine: null } : { line, machine }));
  };

  return createPortal(
    <div data-fd onClick={onClose}
         style={{ position: "fixed", inset: 0, zIndex: 19000, background: "rgba(2,6,23,.55)", display: "flex",
                  alignItems: "flex-start", justifyContent: "center", padding: "2vh 10px", fontFamily: "'Barlow',system-ui,sans-serif" }}>
      <div onClick={(e) => e.stopPropagation()}
           style={{ width: "min(1240px, 100%)", maxHeight: "96vh", overflowY: "auto", background: "#f1f5f9", borderRadius: 14,
                    boxShadow: "0 24px 70px rgba(0,0,0,.45)" }}>
        <div style={{ position: "sticky", top: 0, zIndex: 2, background: "#fff", borderBottom: "1px solid #e2e8f0",
                      padding: "10px 14px", display: "flex", alignItems: "flex-start", gap: 10 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 11, fontWeight: 800, color: "#64748b", textTransform: "uppercase" }}>Fault breakup</div>
            <div data-fd-title style={{ fontSize: 18, fontWeight: 800, color: "#0f172a", wordBreak: "break-word" }}>
              {name}
              {d?.category && <span style={{ marginLeft: 8, verticalAlign: "middle", fontSize: 11.5, fontWeight: 700, color: catOf(d.category).c,
                                             border: `1px solid ${catOf(d.category).c}55`, background: `${catOf(d.category).c}12`,
                                             borderRadius: 10, padding: "1px 8px" }}>{catOf(d.category).label}</span>}
            </div>
            <div style={{ fontSize: 12, color: "#64748b" }}>{fText} · counted when ON {d?.min_on_s ?? 5} s or more, as on the Pareto
              {k.first_at && <> · first <b style={{ color: "#334155" }}>{fmtDateTime(k.first_at)}</b>, last <b style={{ color: "#334155" }}>{fmtDateTime(k.last_at)}</b></>}</div>
            <div data-fd-crumb style={{ marginTop: 6, display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", fontSize: 12.5 }}>
              <button onClick={() => { setShow(100); setSel({ line: null, machine: null }); }}
                      style={{ border: "1px solid #cbd5e1", background: sel.line ? "#fff" : "#1e40af", color: sel.line ? "#1e40af" : "#fff",
                               borderRadius: 14, padding: "2px 10px", fontWeight: 700, cursor: "pointer", fontFamily: "inherit" }}>
                All lines · {allHits}</button>
              {selLine && <><span style={{ color: "#94a3b8" }}>›</span>
                <button onClick={() => { setShow(100); setSel({ line: selLine.line_id, machine: null }); }}
                        style={{ border: "1px solid #cbd5e1", background: sel.machine ? "#fff" : "#1e40af", color: sel.machine ? "#1e40af" : "#fff",
                                 borderRadius: 14, padding: "2px 10px", fontWeight: 700, cursor: "pointer", fontFamily: "inherit" }}>
                  {selLine.line_name} · {selLine.hits}</button></>}
              {selMach && <><span style={{ color: "#94a3b8" }}>›</span>
                <span style={{ background: "#1e40af", color: "#fff", borderRadius: 14, padding: "2px 10px", fontWeight: 700 }}>
                  {selMach.machine_name} · {selMach.hits}</span></>}
              {!sel.line && where.length > 1 && <span style={{ color: "#64748b" }}>Tap a line or machine below to see only that one.</span>}
            </div>
          </div>
          <button data-fd-close onClick={onClose} title="Close"
                  style={{ border: "none", background: "#e2e8f0", color: "#0f172a", borderRadius: 8, width: 34, height: 34,
                           fontSize: 20, cursor: "pointer", fontFamily: "inherit", flex: "none" }}>×</button>
        </div>

        <div style={{ padding: 14, display: "grid", gap: 12 }}>
          {err && <div style={{ background: "#fee2e2", color: "#b91c1c", padding: "10px 14px", borderRadius: 8, fontSize: 13 }}>{err}</div>}
          {busy && !d && <div style={{ padding: 30, textAlign: "center", color: "#64748b" }}>Loading the breakup…</div>}
          {d && (<>
            <div data-fd-kpis style={{ display: "flex", gap: 8, flexWrap: "wrap", opacity: busy ? 0.6 : 1 }}>
              <FdKpi label="Times" value={k.hits} sub={sel.line ? `of ${allHits} on all lines` : `${k.days} day(s)`} tone="#1e40af" />
              <FdKpi label="Per shift" value={k.per_shift ?? "—"} sub={`in ${k.shifts} shift(s)`} tone="#0891b2" />
              <FdKpi label="Per day" value={k.per_day ?? "—"} sub={`${k.days} day(s) seen`} />
              <FdKpi label="Lines · machines" value={`${k.lines} · ${k.machines}`} />
              <FdKpi label="Total ON time" value={fmtOn(k.on_s)} />
              <FdKpi label="Average ON" value={fmtOn(k.avg_s)} sub={`median ${fmtOn(k.median_s)}`} />
              <FdKpi label="Longest" value={fmtOn(k.max_s)} />
              <FdKpi label="Still ON now" value={k.open} tone={k.open ? "#b91c1c" : "#15803d"} />
            </div>

            <FdCard title="Where it happens — line / machine / bit" sub="Over the whole filter. Tap a row to narrow everything below to it.">
              <div style={{ overflowX: "auto" }}>
                <table data-fd-where style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5, minWidth: 900 }}>
                  <thead><tr>{["Line / machine", "Bit", "Times", "Share", "Shifts", "Per shift", "Total ON", "Average", "Longest", "Last seen"]
                    .map(h => <th key={h} style={{ ...th, textAlign: ["Line / machine", "Bit", "Share"].includes(h) ? "left" : "right" }}>{h}</th>)}</tr></thead>
                  <tbody>
                    {groups.map(g => (
                      <FdLineRows key={g.line_id} g={g} ls={(d.line_shifts || {})[String(g.line_id)]} all={allHits} sel={sel} pick={pick} td={td} num={num} />))}
                  </tbody>
                </table>
              </div>
            </FdCard>

            <div style={{ display: "grid", gap: 12, gridTemplateColumns: "repeat(auto-fit, minmax(330px, 1fr))", opacity: busy ? 0.6 : 1 }}>
              <FdCard title="Per production day" sub={<span>08:30 → 08:30 ·{" "}
                <span style={{ color: C_A, fontWeight: 800 }}>■ A</span>{" "}<span style={{ color: C_B, fontWeight: 800 }}>■ B</span></span>}>
                <div data-fd-days style={{ display: "flex", gap: 4, alignItems: "flex-end", height: 130, overflowX: "auto", paddingBottom: 2 }}>
                  {byDay.map(x => (
                    <div key={x.date} title={`${fmtDate(x.date)}: ${x.hits} (A ${x.A}, B ${x.B}${x.other ? `, other ${x.other}` : ""})`}
                         style={{ minWidth: 30, flex: "1 0 30px", display: "flex", flexDirection: "column", alignItems: "center", gap: 2 }}>
                      <div style={{ fontSize: 10.5, fontWeight: 800 }}>{x.hits}</div>
                      <div style={{ width: 20, height: Math.max(3, 86 * x.hits / maxDay), display: "flex", flexDirection: "column-reverse",
                                    borderRadius: "3px 3px 0 0", overflow: "hidden", gap: x.A && x.B ? 2 : 0, background: "#fff" }}>
                        {x.A > 0 && <div style={{ flex: x.A, background: C_A }} />}
                        {x.B > 0 && <div style={{ flex: x.B, background: C_B }} />}
                        {x.other > 0 && <div style={{ flex: x.other, background: "#94a3b8" }} />}
                      </div>
                      <div style={{ fontSize: 9.5, color: "#64748b" }}>{ddmm(x.date)}</div>
                    </div>))}
                </div>
              </FdCard>
              <FdCard title="Hour of the day" sub="When it starts, 08 → 07 (production order)">
                <div data-fd-hours style={{ display: "flex", gap: 2, alignItems: "flex-end", height: 130 }}>
                  {byHour.map(x => (
                    <div key={x.h} title={`${String(x.h).padStart(2, "0")}:00–${String(x.h).padStart(2, "0")}:59: ${x.hits}`}
                         style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", alignItems: "center", gap: 2 }}>
                      <div style={{ fontSize: 9, fontWeight: 700, color: x.hits ? "#0f172a" : "transparent" }}>{x.hits}</div>
                      <div style={{ width: "78%", height: Math.max(x.hits ? 3 : 1, 86 * x.hits / maxHour), background: x.hits ? "#1e40af" : "#e2e8f0",
                                    borderRadius: "2px 2px 0 0" }} />
                      <div style={{ fontSize: 8.5, color: "#64748b" }}>{String(x.h).padStart(2, "0")}</div>
                    </div>))}
                </div>
              </FdCard>
              <FdCard title="Shift · how long it stays ON">
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
                  {(d.by_shift || []).map(x => (
                    <div key={x.shift} data-fd-shift={x.shift}
                         style={{ flex: "1 1 90px", border: `1.5px solid ${x.shift === "A" ? C_A : x.shift === "B" ? C_B : "#94a3b8"}`, borderRadius: 8, padding: "5px 9px" }}>
                      <div style={{ fontSize: 11, fontWeight: 800, color: x.shift === "A" ? C_A : x.shift === "B" ? C_B : "#64748b" }}>Shift {x.shift}</div>
                      <div style={{ fontSize: 17, fontWeight: 800 }}>{x.hits} <span style={{ fontSize: 11.5, color: "#64748b", fontWeight: 600 }}>
                        {k.hits ? Math.round(100 * x.hits / k.hits) : 0}% · ON {fmtOn(x.on_s)}</span></div>
                    </div>))}
                </div>
                <div data-fd-durs>
                  {durs.map(x => (
                    <div key={x.label} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, marginBottom: 3 }}>
                      <div style={{ width: 74, color: "#475569", fontWeight: 600 }}>{x.label}</div>
                      <div style={{ flex: 1, background: "#f1f5f9", borderRadius: 4, height: 13 }}>
                        <div style={{ width: `${x.hits ? Math.max(2, 100 * x.hits / maxDur) : 0}%`, height: "100%", background: "#0891b2", borderRadius: 4 }} />
                      </div>
                      <div style={{ width: 34, textAlign: "right", fontWeight: 800 }}>{x.hits}</div>
                    </div>))}
                </div>
              </FdCard>
            </div>

            {ld.days.length > 0 && (
              <FdCard title="Line × day" sub="Times per line on each production day">
                <div style={{ overflowX: "auto" }}>
                  <table data-fd-lineday style={{ borderCollapse: "collapse", fontSize: 12 }}>
                    <thead><tr>
                      <th style={{ ...th, position: "sticky", left: 0 }}>Line</th>
                      {ld.days.map(x => <th key={x} style={{ ...th, textAlign: "center" }}>{ddmm(x)}</th>)}
                      <th style={{ ...th, textAlign: "right" }}>Total</th>
                    </tr></thead>
                    <tbody>
                      {ld.lines.map(l => (
                        <tr key={l.line_id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                          <td style={{ ...td, fontWeight: 700, position: "sticky", left: 0, background: "#fff" }}>{l.line_name}</td>
                          {ld.days.map(x => { const n = (ld.cells[String(l.line_id)] || {})[x] || 0;
                            return <td key={x} style={{ ...td, textAlign: "center", minWidth: 38, background: heat(n),
                                                       color: n / ldMax > 0.55 ? "#fff" : "#0f172a", fontWeight: n ? 700 : 400 }}>{n || "·"}</td>; })}
                          <td style={{ ...num, fontWeight: 800 }}>{l.hits}</td>
                        </tr>))}
                    </tbody>
                  </table>
                </div>
              </FdCard>)}

            <FdCard title={`Every occurrence (${d.rows_total})`}
                    sub={d.rows_total > rows.length ? `The newest ${rows.length} are listed.` : "Newest first."}>
              <div style={{ overflowX: "auto" }}>
                <table data-fd-rows style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5, minWidth: 860 }}>
                  <thead><tr>{["Occurred at", "Line", "Machine", "Bit", "Shift", "ON for", "State", "Video"].map(h =>
                    <th key={h} style={th}>{h}</th>)}</tr></thead>
                  <tbody>
                    {rows.length === 0 && <tr><td colSpan={8} style={{ ...td, textAlign: "center", color: "#94a3b8", padding: 18 }}>No occurrence.</td></tr>}
                    {rows.slice(0, show).map(r => (
                      <tr key={r.id} data-fd-row={r.id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                        <td style={td}>{fmtDateTime(r.started_at, { sec: true })}</td>
                        <td style={{ ...td, fontWeight: 700 }}>{r.line_name}</td>
                        <td style={{ ...td, whiteSpace: "normal", minWidth: 180 }}>{r.machine_name}</td>
                        <td style={{ ...td, fontFamily: "monospace", color: "#475569" }}>{r.address || "—"}</td>
                        <td style={td}>{r.shift_name || "—"}</td>
                        <td style={td}>{fmtOn(r.dur_s)}</td>
                        <td style={td}>{r.ended_at ? <span style={{ color: "#15803d" }}>cleared</span>
                                                  : <span style={{ color: "#b91c1c", fontWeight: 700 }}>STILL ON</span>}</td>
                        <td style={td}>{r.video
                          ? <button data-fd-play={r.id} onClick={() => setPlay({ ...r, fault_name: name })}
                                    style={{ border: "1px solid #bfd0e3", background: "#eaf1f8", color: "#1e3a5f", borderRadius: 7,
                                             padding: "2px 9px", fontSize: 12, fontWeight: 800, cursor: "pointer", fontFamily: "inherit" }}>▶ Play</button>
                          : <span style={{ color: "#cbd5e1" }}>—</span>}</td>
                      </tr>))}
                  </tbody>
                </table>
              </div>
              {rows.length > show && (
                <button data-fd-more onClick={() => setShow(n => n + 100)}
                        style={{ marginTop: 8, border: "1px solid #cbd5e1", background: "#fff", borderRadius: 7, padding: "6px 14px",
                                 fontSize: 12.5, fontWeight: 700, cursor: "pointer", fontFamily: "inherit" }}>
                  Show 100 more ({rows.length - show} left)</button>)}
              <div style={{ fontSize: 11.5, color: "#64748b", marginTop: 6 }}>
                ▶ = a Seat Slider Final occurrence whose camera recording is still kept (about 1.5–2 days).</div>
            </FdCard>
          </>)}
        </div>
      </div>
      {play && <FaultVideoPlayer row={play} token={token} onClose={() => setPlay(null)} />}
    </div>,
    document.body
  );
}

function FdLineRows({ g, ls, all, sel, pick, td, num }) {
  const one = g.rows.length === 1;
  const on = sel.line === g.line_id && !sel.machine;
  const bar = (n) => (
    <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 120 }}>
      <div style={{ flex: 1, background: "#f1f5f9", borderRadius: 3, height: 10 }}>
        <div style={{ width: `${all ? Math.max(2, 100 * n / all) : 0}%`, height: "100%", background: "#1e40af", borderRadius: 3 }} />
      </div>
      <span style={{ fontSize: 11.5, color: "#64748b", width: 40, textAlign: "right" }}>{all ? (100 * n / all).toFixed(1) : 0}%</span>
    </div>);
  const row = (r, isLine) => {
    const active = isLine ? on : sel.machine === r.machine_id;
    return (
      <tr key={isLine ? `l${g.line_id}` : `m${r.machine_id}`} data-fd-where-line={isLine ? g.line_id : undefined}
          data-fd-where-machine={isLine ? undefined : r.machine_id}
          onClick={() => (isLine ? pick(g.line_id, null) : pick(g.line_id, r.machine_id))}
          style={{ cursor: "pointer", borderBottom: "1px solid #f1f5f9", background: active ? "#dbeafe" : isLine ? "#fbfdff" : undefined }}>
        <td style={{ ...td, whiteSpace: "normal", minWidth: 230, paddingLeft: isLine ? 8 : 26, fontWeight: isLine ? 800 : 500 }}>
          {isLine ? <>{g.line_name} <span style={{ color: "#94a3b8", fontWeight: 600, fontSize: 11 }}>{g.zone_name}</span>
                      {one && <div style={{ fontWeight: 500, fontSize: 12, color: "#334155" }}>{r.machine_name}</div>}</>
                  : r.machine_name}
        </td>
        <td style={{ ...td, fontFamily: "monospace", color: "#475569" }}>{isLine && !one ? "" : (r.address || "—")}</td>
        <td style={{ ...num, fontWeight: 800 }}>{isLine ? g.hits : r.hits}</td>
        <td style={td}>{bar(isLine ? g.hits : r.hits)}</td>
        <td style={num}>{isLine && !one ? (ls?.shifts ?? "") : r.shifts}</td>
        <td style={{ ...num, color: "#0891b2", fontWeight: isLine ? 800 : 700 }}>{isLine && !one ? (ls?.per_shift ?? "—") : (r.per_shift ?? "—")}</td>
        <td style={num}>{fmtOn(isLine ? g.on_s : r.on_s)}</td>
        <td style={num}>{isLine && !one ? fmtOn(g.hits ? g.on_s / g.hits : 0) : fmtOn(r.avg_s)}</td>
        <td style={num}>{fmtOn(isLine ? g.max_s : r.max_s)}</td>
        <td style={num}>{fmtDateTime(isLine ? g.last_at : r.last_at)}</td>
      </tr>);
  };
  return (<>
    {row(g.rows[0], true)}
    {!one && g.rows.map(r => row(r, false))}
  </>);
}

/**
 * Robot Teach Log  (12-Dec-2026)
 *
 * Operator: the Recliner MAG robot PLCs count teach-mode entries in a data register (D6003 / D7003; D6005 / D7005 on
 * the 2-station Round Rec; reset by L110); every entry needs a biometric punch (terminal wired to the PLC).  "Jb koi
 * count badhega to uss time ke aaspaas kiska biometric lga hai wo record hoga as teaching person."  Shown on
 * Historical Data (tab) and Maintenance → Robot Teach Log.
 *
 * Rows: /api/robot-teach/log (each rise of the count, newest first) with the teaching person = the last punch on that
 * machine's terminal from 10 min before to 1 min after the rise.  Names: Standard Data → Biometric PINs (else the name
 * stored on the terminal, else the PIN).  Machines strip: /api/robot-teach/machines (register, count now, terminal).
 * Read-only; refreshed every minute.
 */
import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import DateInput from "./DateInput";
import { fmtDateTime } from "../utils/dateFmt";
import TrashIcon from "./TrashIcon";

const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const gapTxt = (s) => {
  const a = Math.abs(Number(s) || 0), m = Math.floor(a / 60), x = a % 60;
  return `${m ? `${m} min ` : ""}${x} s ${Number(s) < 0 ? "after" : "before"}`;
};
const lbl = { fontSize: 12, color: "#475569", fontWeight: 600 };
const inp = { padding: "7px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 14, fontFamily: "inherit",
              background: "#fff", color: "#0f172a" };
const th = { padding: "8px 10px", fontSize: 11.5, fontWeight: 800, color: "#475569", textAlign: "left", textTransform: "uppercase",
             letterSpacing: ".04em", borderBottom: "1.5px solid #e2e8f0", whiteSpace: "nowrap", background: "#f8fafc" };
const td = { padding: "8px 10px", fontSize: 13, borderBottom: "1px solid #f1f5f9", verticalAlign: "top" };

export default function RobotTeachLog() {
  const { token, user } = useAuth();
  // 2026-12-14 (operator: Delete on every Historical tab): admin, the delete password; a backup is kept
  const canDel = (user && user.role) === "admin";
  const [delBusy, setDelBusy] = useState(null);
  const [from, setFrom] = useState(() => ymd(new Date(Date.now() - 6 * 864e5)));
  const [to, setTo] = useState(() => ymd(new Date()));
  const [lineId, setLineId] = useState("");
  const [mno, setMno] = useState("");
  const [tick, setTick] = useState(0);
  const [mach, setMach] = useState({ list: null, err: "" });
  const [res, setRes] = useState({ key: "", rows: null, err: "", ready: true });
  useEffect(() => { const t = setInterval(() => setTick(x => x + 1), 60000); return () => clearInterval(t); }, []);
  useEffect(() => {
    let alive = true;
    api.get("/api/robot-teach/machines", token)
      .then(r => { if (alive) setMach({ list: (r && r.machines) || [], err: r && r.ready === false ? "not-ready" : "" }); })
      .catch(e => { if (alive) setMach({ list: [], err: /404|Not Found/i.test(String(e && e.message)) ? "not-ready" : "Could not load the machines." }); });
    return () => { alive = false; };
  }, [token, tick]);
  const want = `${from}|${to}|${lineId}|${mno}`;
  useEffect(() => {
    if (!from || !to) return undefined;
    let alive = true;
    setRes(r => (r.key === want ? r : { ...r, key: want, rows: null, err: "" }));
    const qs = new URLSearchParams({ date_from: from, date_to: to, ...(lineId ? { line_id: lineId } : {}), ...(mno ? { machine_no: mno } : {}) });
    api.get(`/api/robot-teach/log?${qs}`, token)
      .then(r => { if (alive) setRes({ key: want, rows: (r && r.rows) || [], err: "", ready: !(r && r.ready === false), maint: r && r.maint_db !== false }); })
      .catch(e => {
        if (!alive) return;
        const m = String((e && e.message) || "");
        setRes({ key: want, rows: [], ready: !/404|Not Found/i.test(m), err: /404|Not Found/i.test(m) ? "" : (m || "Could not load the log.") });
      });
    return () => { alive = false; };
  }, [want, tick, token]);   // eslint-disable-line react-hooks/exhaustive-deps
  const delRow = (r) => {
    if (!window.confirm(`Delete the teach entry of ${r.machine_no || "this machine"} at ${fmtDateTime(r.ts, { sec: true })}?\n\n`
      + "It is kept in a backup and can be restored on request.")) return;
    setDelBusy(r.id);
    api.delete(`/api/robot-teach/log/${r.id}`, token)
      .then(() => setTick(x => x + 1))
      .catch(e => { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) window.alert("Delete failed: " + m); })
      .finally(() => setDelBusy(null));
  };
  const list = mach.list || [];
  const lines = useMemo(() => {
    const m = new Map();
    list.forEach(x => { if (!m.has(x.line_id)) m.set(x.line_id, x.line_name); });
    return [...m.entries()].sort((a, b) => String(a[1]).localeCompare(String(b[1])));
  }, [list]);
  const shownMach = list.filter(x => !lineId || String(x.line_id) === String(lineId));
  const rows = res.key === want ? res.rows : null;
  const nTeach = rows ? rows.length : 0, nWith = rows ? rows.filter(r => r.person).length : 0;
  if (mach.err === "not-ready" || res.ready === false) {
    return <div style={{ padding: 20, fontSize: 14, color: "#64748b", background: "#fff", border: "1.5px dashed #cbd5e1", borderRadius: 12 }}>
      The Robot Teach Log starts after the update is installed.</div>;
  }
  return (
    <div style={{ display: "grid", gap: 14 }} data-robot-teach>
      <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <label style={lbl}>From<br /><DateInput value={from} onChange={e => e.target.value && setFrom(e.target.value)} style={{ ...inp, width: 140 }} /></label>
        <label style={lbl}>To<br /><DateInput value={to} onChange={e => e.target.value && setTo(e.target.value)} style={{ ...inp, width: 140 }} /></label>
        <label style={lbl}>Line<br />
          <select value={lineId} onChange={e => { setLineId(e.target.value); setMno(""); }} style={{ ...inp, minWidth: 140 }} data-rt-line>
            <option value="">All lines</option>
            {lines.map(([id, nm]) => <option key={id} value={id}>{nm}</option>)}
          </select></label>
        <label style={lbl}>Machine<br />
          <select value={mno} onChange={e => setMno(e.target.value)} style={{ ...inp, minWidth: 160 }} data-rt-machine>
            <option value="">All robot cells</option>
            {shownMach.map(x => <option key={x.machine_no} value={x.machine_no}>{x.machine_no}</option>)}
          </select></label>
        {canDel && rows && rows.length > 0 && (
          <button type="button" data-delete="" data-rt-delall="" disabled={delBusy === "all"}
                  onClick={() => {
                    if (!window.confirm(`Delete all ${rows.length} teach entries shown?\n\nThey are kept in a backup and can be restored on request.`)) return;
                    setDelBusy("all");
                    api.delete(`/api/robot-teach/log?ids=${rows.map(r => r.id).join(",")}`, token)
                      .then(() => setTick(x => x + 1))
                      .catch(e => { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) window.alert("Delete failed: " + m); })
                      .finally(() => setDelBusy(null));
                  }}
                  style={{ ...inp, fontWeight: 700, cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 6 }}>
            <TrashIcon /> {delBusy === "all" ? "Deleting…" : `Delete all (${rows.length})`}</button>
        )}
        <div style={{ fontSize: 12, color: "#64748b", paddingBottom: 8, flex: "1 1 260px", lineHeight: 1.45 }}>
          Every rise of a robot's teach-mode count, with the biometric punch on that machine's terminal from 10 min before to
          1 min after it (the teaching person). Names: Standard Data → Biometric PINs.
        </div>
      </div>

      {shownMach.length > 0 && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }} data-rt-machines>
          {shownMach.map(x => (
            <button key={x.machine_no} type="button" onClick={() => setMno(m => (m === x.machine_no ? "" : x.machine_no))}
                    title={`${x.machine_name || x.machine_no} · teach count register ${x.register}${x.count_at ? ` · read ${fmtDateTime(x.count_at, { sec: true })}` : ""}`}
                    style={{ border: `1.5px solid ${mno === x.machine_no ? "#1d4ed8" : "#e2e8f0"}`, background: mno === x.machine_no ? "#eff6ff" : "#fff",
                             borderRadius: 10, padding: "7px 10px", textAlign: "left", cursor: "pointer", fontFamily: "inherit", minWidth: 150 }}>
              <div style={{ fontSize: 12.5, fontWeight: 800, color: "#0f172a" }}>{x.machine_no}</div>
              <div style={{ fontSize: 11.5, color: "#475569", marginTop: 2 }}>
                {x.register} · count {x.count == null ? "—" : x.count}
              </div>
              <div style={{ fontSize: 11, marginTop: 2, color: x.terminal ? (x.terminal_online ? "#15803d" : "#b91c1c") : "#94a3b8" }}>
                {x.terminal ? (x.terminal_online ? "● Biometric online" : "● Biometric offline") : "No biometric terminal"}
              </div>
            </button>
          ))}
        </div>
      )}

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", fontSize: 13 }} data-rt-summary>
        <span style={{ padding: "4px 12px", borderRadius: 999, background: "#f1f5f9", fontWeight: 700 }}>Teach entries {nTeach}</span>
        <span style={{ padding: "4px 12px", borderRadius: 999, background: "#f0fdf4", color: "#15803d", fontWeight: 700 }}>With biometric {nWith}</span>
        <span style={{ padding: "4px 12px", borderRadius: 999, background: "#fef2f2", color: "#b91c1c", fontWeight: 700 }}>No biometric found {nTeach - nWith}</span>
      </div>

      {res.err && <div style={{ fontSize: 13, color: "#b91c1c" }}>{res.err}</div>}
      {res.maint === false && <div style={{ fontSize: 12.5, color: "#b45309" }}>The biometric punches could not be read just now (Maintenance database).</div>}
      {!rows ? <div style={{ fontSize: 13, color: "#64748b" }}>Loading…</div>
        : rows.length === 0 ? <div style={{ padding: 18, fontSize: 13, color: "#64748b", background: "#fff", border: "1.5px dashed #cbd5e1", borderRadius: 12 }}>
            No teach-mode entry in this period.</div>
        : (
          <div style={{ overflowX: "auto", background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12 }}>
            <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }}>
              <thead><tr><th style={th}>Date &amp; time</th><th style={th}>Line</th><th style={th}>Machine</th><th style={th}>Teach count</th>
                <th style={th}>Teaching person</th><th style={th}>Biometric punch</th>{canDel && <th style={th} />}</tr></thead>
              <tbody>
                {rows.map(r => {
                  const p = r.person;
                  return (
                    <tr key={r.id} data-rt-row={r.id} style={{ background: p ? "#fff" : "#fff7f7" }}>
                      <td style={{ ...td, whiteSpace: "nowrap", fontWeight: 600 }}>{fmtDateTime(r.ts, { sec: true })}
                        {r.kind === "start" && <div style={{ fontSize: 11, color: "#b45309", fontWeight: 500 }}>found when the reading restarted (time approximate)</div>}</td>
                      <td style={td}>{r.line_name || "—"}</td>
                      <td style={td}>{r.machine_no || "—"}<div style={{ fontSize: 11, color: "#94a3b8" }}>{r.register}</div></td>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>{r.count_before} → <b>{r.count_after}</b>{r.delta > 1 ? <span style={{ color: "#b45309" }}> (+{r.delta})</span> : null}</td>
                      <td style={td} data-rt-person>{p ? (
                        <>
                          <b>{p.name || `PIN ${p.pin}`}</b>{p.name ? <span style={{ color: "#64748b" }}> (PIN {p.pin})</span> : null}
                          {!p.name && <div style={{ fontSize: 11, color: "#94a3b8" }}>name not set (Standard Data → Biometric PINs)</div>}
                        </>
                      ) : (
                        <span style={{ color: "#b91c1c", fontWeight: 700 }}>No biometric found
                          <div style={{ fontSize: 11, fontWeight: 500, color: "#991b1b" }}>
                            {!r.terminal ? "this machine has no terminal" : !r.terminal_online ? "terminal offline now — its punches may arrive later" : "no punch in the 10 min before"}</div>
                        </span>
                      )}</td>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>{p ? (
                        <>{fmtDateTime(p.punch_at, { sec: true })}
                          <div style={{ fontSize: 11, color: "#64748b" }}>{gapTxt(p.gap_s)}{p.clock_fixed ? " · terminal clock corrected" : ""}</div></>
                      ) : "—"}</td>
                      {canDel && (
                        <td style={{ ...td, width: 1 }}>
                          <button type="button" data-delete="icon" data-rt-del={r.id} disabled={delBusy === r.id}
                                  title="Delete this entry (admin; asks the delete password)" aria-label="Delete this entry"
                                  onClick={() => delRow(r)}
                                  style={{ background: "none", border: "none", padding: 4, cursor: "pointer", fontSize: 16 }}>
                            <TrashIcon /></button>
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
    </div>
  );
}

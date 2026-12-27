// HrmsAttendance.jsx — HRMS Attendance (2026-12-03).
//
// Operator, 3-Dec: show the HRMS attendance (In / Out, present / absent) in the
// MES, and also list the people whose data the HRMS API does not send.
//
// Attendance: one day of the Savvy HRMS attendance API (copied into the MES every
// 30 min by hrms_sync.py), matched with Manpower Data.  "Not sent by the API":
// working people in Manpower Data with no API row that day, with their HRMS
// master details (HRMS portal, 03-12-2026).
// API: /api/hrms-attendance (routers/hrms_attendance.py).  Page key
// "hrms-attendance": admin, or a grant (Read = view, Full = view + Fetch now).
// API login settings: admin / plant_head only.  No download buttons.
// Page password (operator, 3-Dec): Settings → HRMS Attendance Password (routers/page_lock.py).
// While it is set, the page asks for it every time it is opened, for every login; the
// unlock token goes with this page's calls (X-Page-Unlock) and is dropped on leaving.
// While it is not set, only admins can open the page (the server refuses the rest).
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, setPathHeader } from "../api/client";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import DateInput from "../components/DateInput";
import { fmtDate, fmtDateTime } from "../utils/dateFmt";

const C = { line: "#e2e8f0", head: "#f1f5f9", ink: "#0f172a", sub: "#475569", mut: "#94a3b8", blue: "#1e40af" };
const btn = { border: "1px solid #cbd5e1", background: "#fff", color: "#334155", borderRadius: 8, padding: "7px 12px",
              fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit", whiteSpace: "nowrap" };
const inp = { border: "1px solid #cbd5e1", borderRadius: 8, padding: "7px 10px", fontSize: 13, fontFamily: "inherit",
              background: "#fff", color: C.ink, minWidth: 0 };
const th = { boxSizing: "border-box", position: "sticky", top: 0, zIndex: 2, background: C.head, color: C.sub, fontSize: 12,
             fontWeight: 800, textAlign: "left", padding: "8px 8px", borderBottom: "1px solid #cbd5e1",
             borderRight: `1px solid ${C.line}`, whiteSpace: "nowrap" };
const td = { padding: "6px 8px", borderBottom: `1px solid ${C.line}`, borderRight: `1px solid ${C.line}`, whiteSpace: "nowrap",
             overflow: "hidden", textOverflow: "ellipsis" };

// summary groups (server sends row.group)
const GROUPS = [
  { k: "present", l: "Present", bg: "#dcfce7", fg: "#15803d" },
  { k: "half", l: "Half day", bg: "#fef3c7", fg: "#b45309" },
  { k: "absent", l: "Absent", bg: "#fee2e2", fg: "#b91c1c" },
  { k: "off", l: "Off / holiday", bg: "#e2e8f0", fg: "#334155" },
  { k: "leave", l: "Leave", bg: "#e0e7ff", fg: "#3730a3" },
  { k: "none", l: "No status", bg: "#f1f5f9", fg: "#64748b" },
  { k: "other", l: "Other", bg: "#f1f5f9", fg: "#64748b" },
];
const G = Object.fromEntries(GROUPS.map(g => [g.k, g]));
const COLS = [
  { k: "paycode", l: "Code", w: 74 }, { k: "name", l: "Name", w: 200 }, { k: "dept", l: "Department", w: 170 },
  { k: "designation", l: "Designation", w: 150 }, { k: "shift", l: "Shift", w: 62 }, { k: "in", l: "In", w: 62 },
  { k: "out", l: "Out", w: 62 }, { k: "hours", l: "Hours", w: 62 }, { k: "late", l: "Late", w: 62 },
  { k: "ot", l: "OT", w: 56 }, { k: "status", l: "Status", w: 190 }, { k: "mes", l: "MES list", w: 120 },
];
const MCOLS = [
  { k: "code", l: "Code", w: 74 }, { k: "name", l: "Name", w: 200 }, { k: "mes_type", l: "Type", w: 90 },
  { k: "department", l: "Department", w: 160 }, { k: "designation", l: "Designation", w: 160 },
  { k: "zone", l: "Zone", w: 140 }, { k: "in_hrms", l: "In HRMS", w: 80 }, { k: "hrms_grade", l: "HRMS grade", w: 150 },
  { k: "hrms_department", l: "HRMS department", w: 160 }, { k: "hrms_type", l: "HRMS type", w: 110 },
  { k: "reason", l: "Why no attendance", w: 230 },
];
const TYPE_LABEL = { CE: "Staff (CE)", FTE: "FTE", CONTRACT: "Contract" };
const norm = (s) => String(s || "").replace(/\s+/g, " ").trim().toUpperCase().replace(/\.$/, "");
const todayIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const shiftDay = (iso, n) => { const [y, m, d] = iso.split("-").map(Number); const x = new Date(y, m - 1, d + n);
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`; };
const byCode = (a, b, k) => String(a[k]).localeCompare(String(b[k]), undefined, { numeric: true });
const reason = (m) => (m.in_hrms === true ? "In HRMS, not sent by the API" : m.in_hrms === false ? "Code not found in HRMS"
  : "Not checked in HRMS");

function Stat({ label, value, sub, active, onClick, tone }) {
  return (
    <button onClick={onClick} style={{ textAlign: "left", background: active ? "#eff6ff" : "#fff", cursor: onClick ? "pointer" : "default",
      border: `1px solid ${active ? C.blue : C.line}`, borderRadius: 12, padding: "9px 13px", minWidth: 104, flex: "1 1 104px",
      fontFamily: "inherit" }}>
      <div style={{ fontSize: 12, fontWeight: 700, color: C.sub, display: "flex", alignItems: "center", gap: 6 }}>
        {tone && <span style={{ width: 9, height: 9, borderRadius: 3, background: tone.fg, flex: "none" }} />}{label}</div>
      <div style={{ fontSize: 24, fontWeight: 900, color: C.ink, fontVariantNumeric: "tabular-nums" }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: C.mut }}>{sub}</div>}
    </button>
  );
}

function Badge({ row }) {
  const g = G[row.group] || G.other;
  return <span style={{ fontSize: 11, fontWeight: 800, borderRadius: 999, padding: "2px 8px", background: g.bg, color: g.fg }}>
    {row.status ? `${row.status} · ${row.status_label}` : row.status_label}{row.manual ? " · manual" : ""}</span>;
}

function Settings({ token, onSaved }) {
  const [s, setS] = useState(null);
  const [f, setF] = useState({ url: "", user: "", password: "", mode: "test" });
  const [msg, setMsg] = useState({ t: "", err: false });
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    api.get("/api/hrms-attendance/settings", token).then(r => {
      setS(r); setF({ url: r.settings.url, user: r.settings.user, password: "", mode: r.settings.mode });
    }).catch(e => setMsg({ t: String(e.message || e), err: true }));
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const save = () => {
    setBusy(true); setMsg({ t: "", err: false });
    api.put("/api/hrms-attendance/settings", f, token)
      .then(() => { setMsg({ t: "Saved", err: false }); load(); onSaved && onSaved(); })
      .catch(e => setMsg({ t: "Not saved: " + (e.message || "error"), err: true }))
      .finally(() => setBusy(false));
  };
  const lab = { display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 700, color: C.sub, minWidth: 0 };
  return (
    <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, padding: 14, marginTop: 12 }}>
      <div style={{ fontSize: 15, fontWeight: 800, marginBottom: 4 }}>HRMS API login</div>
      <div style={{ fontSize: 12, color: C.sub, marginBottom: 10 }}>
        Kept on the server only; the password is never shown again. The MES fetches the last 3 days every 30 minutes.</div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, 220px), 1fr))", gap: 10 }}>
        <label style={{ ...lab, gridColumn: "1 / -1" }}>API address
          <input value={f.url} onChange={e => setF({ ...f, url: e.target.value })} style={inp} /></label>
        <label style={lab}>User name
          <input value={f.user} onChange={e => setF({ ...f, user: e.target.value })} style={inp} autoComplete="off" /></label>
        <label style={lab}>Password
          <input type="password" value={f.password} onChange={e => setF({ ...f, password: e.target.value })} style={inp}
                 autoComplete="new-password" placeholder={s?.settings?.password_saved ? "Saved (leave blank to keep)" : ""} /></label>
        <label style={lab}>Login type
          <select value={f.mode} onChange={e => setF({ ...f, mode: e.target.value })} style={inp}>
            <option value="test">Test (trial data)</option><option value="live">Live</option>
          </select></label>
      </div>
      <div style={{ display: "flex", gap: 10, alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
        <button onClick={save} disabled={busy} style={{ ...btn, background: C.blue, borderColor: C.blue, color: "#fff" }}>
          {busy ? "Saving…" : "Save"}</button>
        {msg.t && <span style={{ fontSize: 13, fontWeight: 700, color: msg.err ? "#b91c1c" : "#15803d" }}>{msg.t}</span>}
        {s?.settings?.updated_at && <span style={{ fontSize: 12, color: C.mut }}>
          Last changed {fmtDateTime(s.settings.updated_at)} by {s.settings.updated_by}</span>}
      </div>
      {!!s?.syncs?.length && (
        <div style={{ overflowX: "auto", marginTop: 12 }}>
          <table style={{ borderCollapse: "collapse", fontSize: 12, minWidth: 640, width: "100%" }}>
            <thead><tr>{["Started", "By", "Days", "Result", "Rows", "New", "Changed", "Seconds"].map(h =>
              <th key={h} style={{ ...th, position: "static" }}>{h}</th>)}</tr></thead>
            <tbody>{s.syncs.map(x => (
              <tr key={x.id}>
                <td style={td}>{fmtDateTime(x.started_at)}</td><td style={td}>{x.by_user}</td>
                <td style={td}>{fmtDate(x.from_date)} – {fmtDate(x.to_date)}</td>
                <td style={{ ...td, color: x.ok ? "#15803d" : x.ok === false ? "#b91c1c" : C.sub, fontWeight: 700, maxWidth: 280 }}
                    title={x.note || ""}>{x.ok ? "OK" : x.ok === false ? `Failed: ${x.note || ""}` : "Running…"}</td>
                <td style={td}>{x.rows_got ?? ""}</td><td style={td}>{x.rows_new ?? ""}</td>
                <td style={td}>{x.rows_changed ?? ""}</td><td style={td}>{x.seconds ?? ""}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const LOCK_KEY = "hrms-attendance";
const LOCK_PREFIX = "/api/hrms-attendance";
const LOCKED_RE = /is locked - open it again/;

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
      setErr(String((ex && ex.message) || "Could not open HRMS Attendance"));
      setPw(""); setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 10, maxWidth: 380 }}>
      <div style={{ fontSize: 14, color: "#334155" }}>
        <span aria-hidden="true">🔒</span> HRMS Attendance is password-protected. Enter the page password to open it.
      </div>
      <div style={{ display: "flex", gap: 8 }}>
        <input type="password" value={pw} onChange={e => setPw(e.target.value)} autoFocus autoComplete="off"
               placeholder="Page password" aria-label="HRMS Attendance password" disabled={busy}
               style={{ ...inp, flex: 1, padding: "9px 12px", fontSize: 14, borderColor: err ? "#fca5a5" : "#cbd5e1" }} />
        <button type="submit" disabled={!pw || busy}
                style={{ ...btn, background: C.blue, borderColor: C.blue, color: "#fff", opacity: !pw || busy ? 0.6 : 1 }}>
          {busy ? "Checking…" : "Open"}</button>
      </div>
      {err && <div role="alert" style={{ fontSize: 12, fontWeight: 600, color: "#b91c1c" }}>{err}</div>}
    </form>
  );
}

export default function HrmsAttendance() {
  const { token } = useAuth();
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
  const [day, setDay] = useState(todayIso());
  const [data, setData] = useState({ loading: true, error: "", d: null });
  const [view, setView] = useState("att");             // att | missing
  const [grp, setGrp] = useState("");                   // status group filter
  const [late, setLate] = useState(false);
  const [notMes, setNotMes] = useState(false);
  const [dept, setDept] = useState("");
  const [q, setQ] = useState("");
  const [mType, setMType] = useState("");
  const [showSet, setShowSet] = useState(false);
  const [note, setNote] = useState({ t: "", err: false });
  const req = useRef(0);
  const timers = useRef([]);

  const load = useCallback((quiet) => {
    const id = ++req.current;
    if (!quiet) setData(x => ({ ...x, loading: true, error: "" }));
    api.get(`/api/hrms-attendance?date=${day}`, token)
      .then(r => { if (id === req.current) setData({ loading: false, error: "", d: r }); })
      .catch(e => {
        if (id !== req.current) return;
        if (LOCKED_RE.test(String(e.message))) {            // password changed meanwhile: ask again
          setPathHeader(LOCK_PREFIX); setData({ loading: false, error: "", d: null }); setLock({ state: "locked" }); return;
        }
        setData(x => ({ ...x, loading: false,
          error: /404|Not Found/i.test(String(e.message)) ? "HRMS Attendance becomes available after the next MES-API restart."
            : String(e.message || "Could not load") }));
      });
  }, [day, token]);
  const open = lock.state === "open";
  useEffect(() => { if (open) load(); }, [load, open]);
  useEffect(() => {
    if (!open) return undefined;
    const t = setInterval(() => load(true), 5 * 60 * 1000); return () => clearInterval(t);
  }, [load, open]);
  useEffect(() => () => timers.current.forEach(clearTimeout), []);

  const d = data.d;
  const rows = useMemo(() => d?.rows || [], [d]);
  const missing = useMemo(() => d?.missing || [], [d]);
  const depts = useMemo(() => [...new Set((view === "att" ? rows.map(r => norm(r.dept)) : missing.map(r => norm(r.department)))
    .filter(Boolean))].sort(), [rows, missing, view]);
  const counts = useMemo(() => {
    const c = Object.fromEntries(GROUPS.map(g => [g.k, 0]));
    rows.forEach(r => { c[r.group] = (c[r.group] || 0) + 1; });
    return { ...c, late: rows.filter(r => r.late_min > 0).length, notMes: rows.filter(r => !r.in_mes).length };
  }, [rows]);
  const s = q.trim().toUpperCase();
  const shown = useMemo(() => rows.filter(r => (!grp || r.group === grp) && (!late || r.late_min > 0) && (!notMes || !r.in_mes)
      && (!dept || norm(r.dept) === dept)
      && (!s || [r.paycode, r.name, r.dept, r.designation].some(v => String(v || "").toUpperCase().includes(s))))
    .sort((a, b) => byCode(a, b, "paycode")), [rows, grp, late, notMes, dept, s]);
  const mShown = useMemo(() => missing.filter(r => (!mType || r.mes_type === mType) && (!dept || norm(r.department) === dept)
      && (!s || [r.code, r.name, r.department, r.designation, r.hrms_grade].some(v => String(v || "").toUpperCase().includes(s))))
    .sort((a, b) => (a.mes_type || "").localeCompare(b.mes_type || "") || byCode(a, b, "code")), [missing, mType, dept, s]);
  const mCounts = useMemo(() => ({
    hrms: missing.filter(m => m.in_hrms === true).length, notHrms: missing.filter(m => m.in_hrms === false).length,
    ce: missing.filter(m => m.mes_type === "CE").length, cw: missing.filter(m => m.mes_type === "CONTRACT").length,
    fte: missing.filter(m => m.mes_type === "FTE").length }), [missing]);

  const pickGroup = (k) => { setView("att"); setLate(false); setNotMes(false); setGrp(g => (g === k ? "" : k)); };
  const clear = () => { setGrp(""); setLate(false); setNotMes(false); setDept(""); setQ(""); setMType(""); };
  const fetchNow = () => {
    setNote({ t: "Fetching from HRMS…", err: false });
    api.post("/api/hrms-attendance/sync", {}, token)
      .then(r => {
        setNote({ t: r.started ? "Fetching from HRMS… the list refreshes by itself" : (r.note || "Not started"), err: !r.started });
        timers.current.push(setTimeout(() => load(true), 8000), setTimeout(() => load(true), 25000),
                            setTimeout(() => { load(true); setNote({ t: "", err: false }); }, 60000));
      })
      .catch(e => setNote({ t: "Not started: " + (e.message || "error"), err: true }));
  };

  const last = d?.last_sync;
  const lastOk = d?.last_ok;
  const canFetch = d?.level === "full";
  const latest = d?.days?.[0]?.date;
  const test = d?.source?.mode !== "live";

  if (!open) return (
    <div style={{ padding: "18px 22px 60px", color: C.ink, minHeight: "100vh", background: "#f8fafc", fontFamily: "'Barlow',sans-serif",
                  boxSizing: "border-box" }}>
      <PageTopbar leading="HRMS" accent="Attendance" />
      <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, padding: 18, marginTop: 16, maxWidth: 520 }}>
        {lock.state === "checking" && <div style={{ fontSize: 13, color: C.sub }}>Checking…</div>}
        {lock.state === "error" && (
          <div style={{ fontSize: 13, color: "#b91c1c", display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            Could not check the page password{lock.msg ? ` (${lock.msg})` : ""}.
            <button onClick={() => { setLock({ state: "checking" }); setRetry(n => n + 1); }} style={btn}>Try again</button>
          </div>
        )}
        {lock.state === "locked" && <LockGate token={token} onUnlock={onUnlock} />}
      </div>
    </div>
  );

  return (
    <div style={{ padding: "18px 22px 60px", color: C.ink, minHeight: "100vh", background: "#f8fafc", fontFamily: "'Barlow',sans-serif",
                  boxSizing: "border-box", maxWidth: "100%", overflowX: "hidden" }}>
      <PageTopbar leading="HRMS" accent="Attendance" />

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", margin: "16px 0 10px" }}>
        <button onClick={() => setDay(x => shiftDay(x, -1))} style={btn} aria-label="Previous day">◀</button>
        <DateInput value={day} onChange={e => e.target.value && setDay(e.target.value)} style={{ ...inp, width: 150 }} />
        <button onClick={() => setDay(x => shiftDay(x, 1))} style={btn} aria-label="Next day">▶</button>
        <button onClick={() => setDay(todayIso())} style={btn}>Today</button>
        <span style={{ fontSize: 11, fontWeight: 800, borderRadius: 999, padding: "3px 10px",
                       background: test ? "#fef3c7" : "#dcfce7", color: test ? "#b45309" : "#15803d" }}>
          {test ? "Test API · trial data" : "Live API"}</span>
        <span style={{ fontSize: 12, color: C.sub }}>
          {lastOk ? `Last fetch ${fmtDateTime(lastOk.finished_at || lastOk.started_at)}` : d?.ready ? "Not fetched yet" : ""}
          {last && last.ok === false ? <b style={{ color: "#b91c1c" }}> · last try failed {fmtDateTime(last.started_at)}</b> : null}
        </span>
        <span style={{ flex: 1 }} />
        {note.t && <span style={{ fontSize: 13, fontWeight: 700, color: note.err ? "#b91c1c" : "#15803d" }}>{note.t}</span>}
        <button onClick={() => load()} style={btn}>Refresh</button>
        {canFetch && d?.source?.configured && <button onClick={fetchNow} style={{ ...btn, background: C.blue, borderColor: C.blue, color: "#fff" }}>Fetch now</button>}
        {d?.is_admin && <button onClick={() => setShowSet(v => !v)} style={btn}>{showSet ? "Hide API login" : "API login"}</button>}
      </div>

      {d?.is_admin && d && !d.password_set && (
        <div style={{ background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", borderRadius: 10, padding: "9px 14px",
                      fontSize: 13, fontWeight: 600, marginBottom: 10 }}>
          No page password yet: set it in Settings → HRMS Attendance Password. Until then only admins can open this page.</div>
      )}
      {d?.is_admin && d?.ready && !d?.source?.configured && !showSet && (
        <div style={{ background: "#fffbeb", border: "1px solid #fde68a", color: "#92400e", borderRadius: 10, padding: "9px 14px",
                      fontSize: 13, fontWeight: 600, marginBottom: 10 }}>
          The HRMS API login is not saved yet, so the MES does not fetch by itself. Open “API login” to save it.
          Shown now: the reply fetched by hand on 03-12-2026 (01–03 Dec).</div>
      )}
      {showSet && d?.is_admin && <Settings token={token} onSaved={() => load(true)} />}

      {data.error && <div style={{ background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", borderRadius: 10,
                                   padding: "10px 14px", fontWeight: 600, margin: "10px 0" }}>{data.error}</div>}

      {d?.ready && !rows.length && !data.loading && (
        <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, padding: "16px 18px", margin: "10px 0",
                      fontSize: 14, color: C.sub }}>
          No HRMS data for {fmtDate(day)}.
          {latest && latest !== day && <> Latest day with data: <button onClick={() => setDay(latest)}
            style={{ ...btn, padding: "3px 10px", marginLeft: 6 }}>{fmtDate(latest)}</button></>}
        </div>
      )}

      {!!rows.length && (<>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "12px 0" }}>
          <Stat label="Sent by the API" value={rows.length} sub="people this day" active={view === "att" && !grp && !late && !notMes}
                onClick={() => { setView("att"); setGrp(""); setLate(false); setNotMes(false); }} />
          {GROUPS.filter(g => g.k !== "other" || counts.other).map(g => (
            <Stat key={g.k} label={g.l} value={counts[g.k] || 0} tone={g} active={view === "att" && grp === g.k}
                  onClick={() => pickGroup(g.k)} />))}
          <Stat label="Late" value={counts.late} active={view === "att" && late}
                onClick={() => { setView("att"); setGrp(""); setNotMes(false); setLate(v => !v); }} />
          <Stat label="Not sent by the API" value={missing.length} sub="working in Manpower Data"
                active={view === "missing"} onClick={() => setView("missing")}
                tone={{ fg: "#b91c1c" }} />
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
          <div style={{ display: "flex", border: "1px solid #cbd5e1", borderRadius: 8, overflow: "hidden" }}>
            {[["att", `Attendance (${rows.length})`], ["missing", `Not sent by the API (${missing.length})`]].map(([k, l]) => (
              <button key={k} onClick={() => setView(k)} style={{ border: "none", padding: "7px 12px", fontSize: 13, fontWeight: 700,
                cursor: "pointer", fontFamily: "inherit", background: view === k ? C.blue : "#fff",
                color: view === k ? "#fff" : "#334155", whiteSpace: "nowrap" }}>{l}</button>))}
          </div>
          {view === "att" ? (
            <select value={grp} onChange={e => setGrp(e.target.value)} style={inp} aria-label="Status">
              <option value="">All status</option>
              {GROUPS.map(g => <option key={g.k} value={g.k}>{g.l}</option>)}
            </select>
          ) : (
            <select value={mType} onChange={e => setMType(e.target.value)} style={inp} aria-label="Type">
              <option value="">All types</option>
              {Object.entries(TYPE_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          )}
          <select value={dept} onChange={e => setDept(e.target.value)} style={{ ...inp, maxWidth: 220 }} aria-label="Department">
            <option value="">All departments</option>
            {depts.map(x => <option key={x} value={x}>{x}</option>)}
          </select>
          {view === "att" && (
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, fontWeight: 600, color: C.sub }}>
              <input type="checkbox" checked={notMes} onChange={e => setNotMes(e.target.checked)} />
              Not in Manpower Data ({counts.notMes})</label>
          )}
          <input value={q} onChange={e => setQ(e.target.value)} placeholder="Search code, name, department…"
                 style={{ ...inp, flex: "1 1 200px" }} />
          <button onClick={clear} style={btn}>Clear</button>
          <span style={{ fontSize: 13, color: C.sub, fontWeight: 600 }}>
            {data.loading ? "Loading…" : view === "att" ? `${shown.length} of ${rows.length}` : `${mShown.length} of ${missing.length}`}</span>
        </div>

        {view === "missing" && (
          <div style={{ background: "#fff7ed", border: "1px solid #fed7aa", color: "#9a3412", borderRadius: 10, padding: "9px 14px",
                        fontSize: 13, marginBottom: 10, lineHeight: 1.45 }}>
            <b>{missing.length} working people</b> in Manpower Data have no HRMS API row for {fmtDate(day)}:
            Staff (CE) {mCounts.ce} · Contract {mCounts.cw}{mCounts.fte ? ` · FTE ${mCounts.fte}` : ""}.
            {" "}{mCounts.hrms} are in HRMS but the API login does not send them (scope of the API user);
            {" "}{mCounts.notHrms} codes are not in HRMS at all. HRMS details: HRMS portal, 03-12-2026.
          </div>
        )}

        <div style={{ background: "#fff", border: `1px solid ${C.line}`, borderRadius: 12, overflow: "auto",
                      maxHeight: "calc(100vh - 300px)", minHeight: 280 }}>
          {view === "att" ? (
            <table style={{ borderCollapse: "separate", borderSpacing: 0, fontSize: 13, tableLayout: "fixed" }}>
              <thead><tr>
                <th style={{ ...th, left: 0, zIndex: 3, width: 40, minWidth: 40 }}>#</th>
                {COLS.map((c, i) => <th key={c.k} style={{ ...th, width: c.w, minWidth: c.w,
                  ...(i < 2 ? { left: i ? 40 + COLS[0].w : 40, zIndex: 3 } : {}) }}>{c.l}</th>)}
              </tr></thead>
              <tbody>
                {shown.map((r, n) => (
                  <tr key={r.paycode}>
                    <td style={{ ...td, position: "sticky", left: 0, background: "#fff", zIndex: 1, color: C.mut, fontSize: 11,
                                 textAlign: "right" }}>{n + 1}</td>
                    {COLS.map((c, i) => {
                      const st = { ...td, maxWidth: c.w, ...(i < 2 ? { position: "sticky", left: i ? 40 + COLS[0].w : 40, background: "#fff",
                        zIndex: 1, fontWeight: 700 } : {}) };
                      if (c.k === "status") return <td key={c.k} style={st}><Badge row={r} /></td>;
                      if (c.k === "mes") return <td key={c.k} style={{ ...st, color: r.in_mes ? C.sub : "#b45309", fontWeight: r.in_mes ? 400 : 700 }}>
                        {r.in_mes ? (TYPE_LABEL[r.mes_type] || r.mes_type) + (r.mes_status === "LEFT" ? " · left" : "") : "Not in list"}</td>;
                      if (c.k === "late") return <td key={c.k} style={{ ...st, color: r.late_min ? "#b91c1c" : C.mut, fontWeight: r.late_min ? 700 : 400 }}>{r.late}</td>;
                      return <td key={c.k} style={st} title={String(r[c.k] || "")}>{r[c.k]}</td>;
                    })}
                  </tr>))}
                {!shown.length && <tr><td colSpan={COLS.length + 1} style={{ ...td, padding: 18, color: C.sub }}>Nobody matches these filters.</td></tr>}
              </tbody>
            </table>
          ) : (
            <table style={{ borderCollapse: "separate", borderSpacing: 0, fontSize: 13, tableLayout: "fixed" }}>
              <thead><tr>
                <th style={{ ...th, left: 0, zIndex: 3, width: 40, minWidth: 40 }}>#</th>
                {MCOLS.map((c, i) => <th key={c.k} style={{ ...th, width: c.w, minWidth: c.w,
                  ...(i < 2 ? { left: i ? 40 + MCOLS[0].w : 40, zIndex: 3 } : {}) }}>{c.l}</th>)}
              </tr></thead>
              <tbody>
                {mShown.map((r, n) => (
                  <tr key={r.code + r.mes_type}>
                    <td style={{ ...td, position: "sticky", left: 0, background: "#fff", zIndex: 1, color: C.mut, fontSize: 11,
                                 textAlign: "right" }}>{n + 1}</td>
                    {MCOLS.map((c, i) => {
                      const st = { ...td, maxWidth: c.w, ...(i < 2 ? { position: "sticky", left: i ? 40 + MCOLS[0].w : 40, background: "#fff",
                        zIndex: 1, fontWeight: 700 } : {}) };
                      if (c.k === "mes_type") return <td key={c.k} style={st}>{TYPE_LABEL[r.mes_type] || r.mes_type}</td>;
                      if (c.k === "in_hrms") return <td key={c.k} style={{ ...st, fontWeight: 700,
                        color: r.in_hrms ? "#15803d" : r.in_hrms === false ? "#b91c1c" : C.mut }}>
                        {r.in_hrms ? "Yes" : r.in_hrms === false ? "No" : "—"}</td>;
                      if (c.k === "reason") return <td key={c.k} style={{ ...st, color: "#9a3412" }}>{reason(r)}</td>;
                      return <td key={c.k} style={st} title={String(r[c.k] || "")}>{r[c.k]}</td>;
                    })}
                  </tr>))}
                {!mShown.length && <tr><td colSpan={MCOLS.length + 1} style={{ ...td, padding: 18, color: C.sub }}>
                  {missing.length ? "Nobody matches these filters." : "Everyone in Manpower Data was sent by the API."}</td></tr>}
              </tbody>
            </table>
          )}
        </div>
        <div style={{ fontSize: 12, color: C.mut, marginTop: 8 }}>
          Source: Savvy HRMS attendance API{test ? " (test login)" : ""}, matched with Manpower Data by employee code.
          Status as HRMS reports it; “No status” = HRMS has not processed the day yet.
        </div>
      </>)}
    </div>
  );
}

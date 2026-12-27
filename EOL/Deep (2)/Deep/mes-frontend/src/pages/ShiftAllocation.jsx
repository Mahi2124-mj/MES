/* ════════════════════════════════════════════════════════════════════
 *  ShiftAllocation.jsx
 *  ────────────────────────────────────────────────────────────────────
 *  Daily skill-based manpower allocation — Kanban + Apple Watch rings.
 *
 *  Workflow:
 *    1. Section Incharge has predefined per-process required skill
 *       (Admin → Production → Processes / Skill, derived from
 *       Machine Master).
 *    2. Operators punch via badge (Dashboard widget) OR supervisor
 *       manually adds them via the "+ Add" button on this page.
 *    3. Supervisor drags operator chips from Pool → Process columns.
 *       Same operator can sit on multiple processes (one expert covers
 *       2 machines).  Empty processes shake with red border on save.
 *    4. Skill mismatches fire instant email + Quality / Section
 *       Incharge dashboard banners.
 *    5. Locked once shift end_time passes.
 * ════════════════════════════════════════════════════════════════════ */

import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../api/client";
import AIAssistant from "../components/AIAssistant";
import PageTopbar from "../components/PageTopbar";
import DateInput from "../components/DateInput";
import { fmtDate, fmtDateTime } from "../utils/dateFmt";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

// 2026-10-30 — operator: four levels L1..L4 plus OJT below L1 (stored as 0); L5 removed.
const SKILL_LABELS = {
  0: "OJT", 1: "Trainee", 2: "Basic", 3: "Skilled", 4: "Multi-skilled",
};
const SKILL_COLOR = (l) =>
  l >= 4 ? "#16a34a" : l >= 3 ? "#2563eb" : l >= 2 ? "#d97706" : l === 0 ? "#dc2626" : "#94a3b8";
const skillOf = (l) => (l === null || l === undefined || l === "" ? 1 : Number(l));   // 0 (OJT) stays 0
const skillTag = (l) => (skillOf(l) === 0 ? "OJT" : `L${skillOf(l)}`);
// 2026-12-01 — operator: zone name after the department in Add Operator to Pool,
// one colour per zone (solid pill, so it never reads as a skill tag).
const ZONE_TAG_COLOR = {
  SEAT_SLIDER: "#0369a1", RECLINER: "#6d28d9", YWD: "#0f766e", LOOP_PIPE: "#9a3412", SUB_ASSEMBLY: "#be185d",
};
const zoneTagColor = (z) => ZONE_TAG_COLOR[String(z || "").trim().toUpperCase().replace(/[\s-]+/g, "_")] || "#64748b";
function ZoneTag({ zone }) {
  return (
    <span data-sa-zone={zone || ""} style={{
      fontSize: 9, fontWeight: 800, padding: "1px 7px", borderRadius: 99, whiteSpace: "nowrap",
      background: zoneTagColor(zone), color: "#fff", letterSpacing: ".04em", fontFamily: "inherit",
    }}>{zone || "NO ZONE"}</span>
  );
}
// 2026-10-30 — operator: on YHB Recliner (line 27) and YSD Recliner (line 29) the
// Oiling process may be left without an operator and the crew still saves.
// 2026-12-21 — operator: SA_6W_YNC (line 38) MAG_WELDING_02 is not compulsory: with an operator it counts
// (Track Record / Hourly Sheet manpower = the allocated operators), empty the crew of 2 still saves.
const OPTIONAL_PROCS = { 27: /^\s*oiling\s*$/i, 29: /^\s*oiling\s*$/i, 38: /^\s*mag[\s_-]*welding[\s_-]*0?2\s*$/i };
const isOptionalProc = (lineId, p) => {
  const re = OPTIONAL_PROCS[Number(lineId)];
  return !!(re && re.test(String((p && p.process_name) || "")));
};
// 2026-12-05 — operator: on YWD-SS (line 6) the three Tape processes are not all
// compulsory: the crew saves once any 2 of Tape-1 / Tape-2 / Tape-3 have an operator.
const PROC_GROUPS = { 6: { re: /^\s*tape[\s_-]*\d+\s*$/i, min: 2 } };
const procGroup = (lineId, p) => {
  const g = PROC_GROUPS[Number(lineId)];
  return g && g.re.test(String((p && p.process_name) || "")) ? g : null;
};

/* ── Reusable: Apple Watch style ring ─────────────────────────────── */
function Ring({ value, max = 100, size = 110, stroke = 12, color, label, suffix = "%" }) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(1, max ? value / max : 0));
  const dash = c * pct;
  const display = max === 100 ? Math.round(value) : `${value}/${max}`;
  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
      <div style={{ position: "relative", width: size, height: size }}>
        <svg width={size} height={size} style={{ transform: "rotate(-90deg)" }}>
          <circle cx={size/2} cy={size/2} r={r}
                  stroke="#e2e8f0" strokeWidth={stroke} fill="none"/>
          <circle cx={size/2} cy={size/2} r={r}
                  stroke={color} strokeWidth={stroke} fill="none"
                  strokeDasharray={`${dash} ${c}`} strokeLinecap="round"
                  style={{ transition: "stroke-dasharray .6s cubic-bezier(.4,0,.2,1)" }}/>
        </svg>
        <div style={{
          position: "absolute", inset: 0, display: "flex",
          alignItems: "center", justifyContent: "center", flexDirection: "column",
        }}>
          <div style={{ fontSize: 22, fontWeight: 800, color: "#0f172a", fontFamily: "'Barlow Condensed',sans-serif", lineHeight: 1 }}>
            {display}{max === 100 ? suffix : ""}
          </div>
        </div>
      </div>
      <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".12em", textTransform: "uppercase", color: "#64748b" }}>{label}</div>
    </div>
  );
}

/* ── Operator avatar (initials + skill ring) ──────────────────────── */
function Avatar({ op, size = 36, ring = true }) {
  const initials = (op.full_name || "?")
    .split(/\s+/).map(s => s[0] || "").join("").slice(0, 2).toUpperCase();
  const color = SKILL_COLOR(skillOf(op.skill_level));
  const bgPalette = ["#0ea5e9","#8b5cf6","#ec4899","#f97316","#14b8a6","#eab308","#22c55e","#ef4444","#6366f1"];
  const bg = bgPalette[(op.id || 0) % bgPalette.length];
  return (
    <div style={{
      position: "relative", width: size, height: size,
      display: "flex", alignItems: "center", justifyContent: "center",
      flexShrink: 0,
    }}>
      {ring && (
        <div style={{
          position: "absolute", inset: 0, borderRadius: "50%",
          padding: 2,
          background: `conic-gradient(${color} ${Math.max(skillOf(op.skill_level), 0.25)*90}deg, #e2e8f0 0deg)`,
        }} />
      )}
      <div style={{
        position: "relative", width: size - (ring ? 4 : 0), height: size - (ring ? 4 : 0),
        borderRadius: "50%", background: bg,
        color: "#fff", fontSize: size * 0.36, fontWeight: 800,
        display: "flex", alignItems: "center", justifyContent: "center",
        fontFamily: "'Barlow Condensed',sans-serif", letterSpacing: ".02em",
      }}>{initials}</div>
    </div>
  );
}

/* ── Draggable operator card ──────────────────────────────────────── */
function OperatorCard({ op, count = 0, dragging, onDragStart, onDragEnd, compact, locked, onTap, picked }) {
  const c = SKILL_COLOR(skillOf(op.skill_level));
  return (
    <div
      draggable={!locked}
      onDragStart={(e) => onDragStart(e, op.id)}
      onDragEnd={onDragEnd}
      onClick={onTap ? (e) => { e.stopPropagation(); onTap(); } : undefined}
      data-sa-op={op.id}
      style={{
        display: "flex", alignItems: "center", gap: 10,
        padding: compact ? "6px 8px" : "8px 10px",
        marginBottom: 6,
        background: "#fff",
        border: `1px solid ${count > 0 ? `${c}77` : "#e2e8f0"}`,
        borderRadius: 10,
        cursor: locked ? "default" : "grab",
        opacity: dragging ? 0.4 : 1,
        ...(picked ? { outline: "3px solid #2563eb", outlineOffset: 1 } : {}),
        transition: "transform .15s, box-shadow .15s, border-color .15s",
        boxShadow: count > 0 ? `0 0 0 1px ${c}22, 0 2px 8px ${c}22` : "0 1px 2px rgba(0,0,0,.04)",
        userSelect: "none",
      }}
      onMouseDown={(e) => e.currentTarget.style.cursor = locked ? "default" : "grabbing"}
      onMouseUp={(e) => e.currentTarget.style.cursor = locked ? "default" : "grab"}
    >
      <Avatar op={op} size={compact ? 32 : 38} />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: "#0f172a", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          {op.full_name}
        </div>
        <div style={{ fontSize: 10, color: "#64748b", fontFamily: "monospace", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          {op.badge_code}
        </div>
      </div>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "end", gap: 2 }}>
        <span style={{
          fontSize: 9, fontWeight: 800, padding: "1px 6px", borderRadius: 99,
          background: `${c}1a`, color: c, letterSpacing: ".05em",
        }}>{skillTag(op.skill_level)}</span>
        {count > 0 && (
          <span title={`Assigned to ${count}`} style={{
            fontSize: 9, fontWeight: 800, padding: "1px 6px", borderRadius: 99,
            background: "#16a34a", color: "#fff",
          }}>×{count}</span>
        )}
      </div>
    </div>
  );
}

/* ── Toast ────────────────────────────────────────────────────────── */
// 2026-10-12 — identity of a crew ({process_id: [op_id|null,…]}): order-free,
// empty slots ignored, so "is what's on screen what was saved?" is one compare.
function crewSig(crew) {
  return JSON.stringify(Object.keys(crew || {}).sort().map(pid =>
    [pid, (crew[pid] || []).filter(Boolean).map(String).sort()]));
}

function _fmtSaved(at) {
  if (!at) return "";
  const d = new Date(at);
  if (isNaN(d)) return "";
  const hm = d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false });
  const sameDay = d.toDateString() === new Date().toDateString();
  return sameDay ? hm : `${d.toLocaleDateString("en-IN", { day: "2-digit", month: "short" })} ${hm}`;
}

// Save status beside the Save button: saved (green tick) / unsaved edits /
// not allocated yet.
function SaveStatus({ info, dirty, justSavedAt, saving }) {
  if (saving) return null;
  const base = { display: "inline-flex", alignItems: "center", gap: 6, padding: "7px 12px",
                 borderRadius: 999, fontSize: 12.5, fontWeight: 700, whiteSpace: "nowrap" };
  if (!info || !info.saved) {
    return (
      <span style={{ ...base, background: "#fef2f2", color: "#b91c1c", border: "1px solid #fecaca" }}
            title="No crew has been saved for this line, date and shift">
        ⚠ Shift allocation not done yet
      </span>
    );
  }
  if (dirty) {
    return (
      <span style={{ ...base, background: "#fffbeb", color: "#b45309", border: "1px solid #fde68a" }}
            title="The crew on screen differs from the saved allocation">
        ● Unsaved changes — click Save
      </span>
    );
  }
  const when = justSavedAt ? _fmtSaved(justSavedAt) : _fmtSaved(info.at);
  return (
    <span style={{ ...base, background: "#f0fdf4", color: "#15803d", border: "1px solid #bbf7d0" }}
          title={info.by ? `Saved by ${info.by}` : "Saved"}>
      <span style={{ display: "inline-flex", width: 18, height: 18, borderRadius: "50%",
                     background: "#16a34a", color: "#fff", alignItems: "center",
                     justifyContent: "center", fontSize: 12 }}>✓</span>
      {justSavedAt ? "Data saved" : "Saved"}{when ? ` · ${when}` : ""}
      {!justSavedAt && info.by ? <span style={{ fontWeight: 500, opacity: 0.8 }}>· {info.by}</span> : null}
    </span>
  );
}

function Toast({ msg, kind }) {
  if (!msg) return null;
  const c = kind === "err" ? "#dc2626" : "#16a34a";
  return (
    <div style={{
      position: "fixed", bottom: 28, right: 28, zIndex: 10000,
      background: "#fff",
      border: `1px solid ${c}`, color: "#0f172a",
      padding: "12px 18px", borderRadius: 12, fontSize: 13, fontWeight: 600,
      boxShadow: "0 10px 40px rgba(0,0,0,.12)",
      maxWidth: 400,
    }}>
      <span style={{ color: c, marginRight: 8 }}>{kind === "err" ? "✗" : "✓"}</span>
      {msg}
    </div>
  );
}

/* ════════════════════════════════════════════════════════════════════
 *  Main page
 * ════════════════════════════════════════════════════════════════════ */
// Monday (ISO week start) of a YYYY-MM-DD date, plus/minus `days` — plain calendar maths, no time zone.
function weekStartIso(iso, days = 0) {
  const [y, m, d] = String(iso).split("-").map(Number);
  const t = new Date(Date.UTC(y, m - 1, d));
  t.setUTCDate(t.getUTCDate() - ((t.getUTCDay() + 6) % 7) + days);
  return t.toISOString().slice(0, 10);
}

export default function ShiftAllocation() {
  const { token, user, canWrite } = useAuth();
  const writable = canWrite ? canWrite("shift-allocation") : true;
  // 2026-11-20 — operator: admin may edit all data, past days included.
  const isAdm = user?.role === "admin" || user?.role === "plant_head";
  const [pastAdmin, setPastAdmin] = useState(false);

  const [lines,     setLines]     = useState([]);
  const [lineId,    setLineId]    = useState("");
  // 2026-10-08 — Zone filter in front of Line.  null = follow the selected
  // line's zone (so the remembered line opens with its own zone picked).
  const [zoneSel,   setZoneSel]   = useState(null);
  const [date,      setDate]      = useState(() => new Date().toISOString().slice(0, 10));
  const [shift,     setShift]     = useState("A");
  const [processes, setProcesses] = useState([]);
  const [pool,      setPool]      = useState([]);
  // 2026-10-23 — pool edits are staged and only written by Save Allocation.
  const [poolAdds,    setPoolAdds]    = useState(new Set());  // operator ids added on screen
  const [poolRemoves, setPoolRemoves] = useState(new Set());  // operator ids removed on screen
  const [history,   setHistory]   = useState([]);
  const [config,    setConfig]    = useState(null);
  const [locked,    setLocked]    = useState(false);
  // 2026-12-07 (operator): only the RUNNING shift can be allocated (opens at its start) — server says which
  const [sstate,    setSState]    = useState(null);    // /api/manpower/shift-state for this date + shift
  // 2026-12-07 (operator): linked processes ("same operator") — {process_id: group}
  const [links,     setLinks]     = useState({});
  const [poolCarriedFrom, setPoolCarriedFrom] = useState(null);
  const [poolCarriedShift, setPoolCarriedShift] = useState(null);   // set when carried from the OTHER shift
  // the line whose running shift has been put in date / shift (the first load waits for it, so the default
  // A of today is never loaded and shown under the running shift — see refresh's stale guard too)
  const [shiftReady, setShiftReady] = useState(null);
  const loadSeq = useRef(0);
  // 2026-10-30 — one correction after the first save (operator: "single time
  // edit … sirf ek baar hi edit ho barbar nahi").  editStatus comes from
  // /allocations/edit-status; a saved shift is view-only until "Edit once".
  const [editStatus, setEditStatus] = useState(null);
  const [editMode,   setEditMode]   = useState(false);
  const [loading,   setLoading]   = useState(false);
  const [saving,    setSaving]    = useState(false);
  const [toastV,    setToastV]    = useState(null);
  const [pending,   setPending]   = useState({});      // {process_id: [op_id|null,...]}
  const [shakeIds,  setShakeIds]  = useState(new Set()); // process ids that should shake
  const [historyOpen, setHistoryOpen] = useState(false);

  // Drag state
  const [dragOp, setDragOp]       = useState(null);    // {op_id, fromProcessId|null, slotIdx|null}
  const [dropHover, setDropHover] = useState(null);    // process_id or 'pool'
  // 2026-11-27 — touch screens (the Android app, phones, the touch panels): the WebView starts an
  // HTML5 drag on a long press but never delivers the drop (tested on the emulator), so there an
  // operator is placed by TAP — tap the operator, then tap the process (or the pool to take them
  // off).  Mouse drag-and-drop on a PC is unchanged.
  const touchUI = useMemo(() => {
    try { return window.matchMedia("(pointer: coarse)").matches || (navigator.maxTouchPoints || 0) > 0; }
    catch { return false; }
  }, []);
  const [pick, setPick] = useState(null);              // {opId, fromProcessId|null, slotIdx|null}
  useEffect(() => { setPick(null); }, [lineId, date, shift]);
  const [carriedFrom, setCarriedFrom] = useState(null); // date this shift's crew was carried from (unsaved suggestion)
  // 2026-10-12 — save status beside the Save button (operator: "save hone ke baad
  // pata nahi chalta … green tick … aur allocation nahi hua toh bhi dikha de").
  // saved/at/by come from the server rows; sig = the saved crew, so any edit
  // after it reads as "Unsaved changes"; justSavedAt = a save made on this page.
  const [saveInfo, setSaveInfo]       = useState({ saved: false, at: null, by: null, sig: null });
  const [justSavedAt, setJustSavedAt] = useState(null);

  // 2026-09-13 — LINE LEADER for this shift (like manpower): which leader runs
  // this line for the date+shift.
  // 2026-09-21 — the Line Leader dropdown is shown to EVERY user (operator:
  // "sabhi user id par show hona chahiye"); it is enabled only for users who can
  // edit this page (`writable`).
  const showLead = true;
  const [leaders, setLeaders]         = useState([]);
  const [shiftLeader, setShiftLeader] = useState("");
  // 2026-11-12: a saved leader of an ended shift is locked (server rule; shift
  // incharge and above may still change it) — null or the shift end "YYYY-MM-DDTHH:MM"
  const [leaderLock, setLeaderLock] = useState(null);
  const [leaderBusy, setLeaderBusy]   = useState(false);
  // 2026-09-25 — NOBODY saves a crew without a leader on it (operator: "jab tak
  // leader assign na ho tab tak save nahi hona chahiye").  It used to be gated
  // on canLead, so every other role could save a shift that nobody owned, and
  // everything that later asks who ran this line — cycle comments, Shift
  // Compile, escalation — had no name.  The backend refuses it as well, so an
  // old page or another client cannot slip past this.
  const needLeader = !shiftLeader;
  // 2026-09-21 — the full list mixed every zone, and similar names in different
  // zones ("Jatin" in Seat Slider, "Jatin Khurana" in Recliner) were picked by
  // mistake.  Default to the selected line's zone and show the employee code;
  // other zones stay one tick away so a cross-zone cover is still possible.
  const [allZoneLeaders, setAllZoneLeaders] = useState(false);
  useEffect(() => {
    if (!showLead) return;
    api.get("/api/leaders", token).then(r => setLeaders(r.leaders || [])).catch(() => setLeaders([]));
  }, [showLead, token]);
  useEffect(() => {
    setLeaderLock(null);
    if (!showLead || !lineId || !date || !shift) { setShiftLeader(""); return; }
    api.get(`/api/leaders/shift-alloc?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token)
      .then(r => { setShiftLeader(r.leader_id ? String(r.leader_id) : ""); setLeaderLock(r.locked ? (r.shift_end || "ended") : null); })
      .catch(() => setShiftLeader(""));
  }, [showLead, lineId, date, shift, token]);
  const saveLeader = async (lid) => {
    const prev = shiftLeader;
    setShiftLeader(lid);
    setLeaderBusy(true);
    try {
      await api.post("/api/leaders/shift-alloc",
        { line_id: Number(lineId), shift_date: date, shift_name: shift,
          leader_id: lid ? Number(lid) : null }, token);
      showToast(lid ? "Line leader assigned ✓" : "Line leader cleared");
    } catch (e) {
      setShiftLeader(prev);                       // refused (e.g. locked): back to the saved leader
      showToast((e && e.message) || "Leader save failed", "err");
    }
    finally { setLeaderBusy(false); }
  };

  const showToast = (msg, kind = "ok") => {
    setToastV({ msg, kind });
    setTimeout(() => setToastV(null), 3500);
  };

  // ── Initial load ─────────────────────────────────────────────────
  useEffect(() => {
    (async () => {
      try {
        const [ls] = await Promise.all([api.get("/api/lines/", token)]);
        setLines(ls || []);
        if (!lineId && ls?.length) {
          // Restore the last line the user worked on (survives reload); the
          // list is already scoped to the user's assigned lines by the API.
          let saved = null;
          try { saved = localStorage.getItem("mes_sa_last_line"); } catch {}
          const found = saved && ls.find(l => String(l.id) === String(saved));
          setLineId(found ? found.id : ls[0].id);
        }
      } catch (e) { showToast(`Init failed: ${e.message}`, "err"); }
    })();
  }, [token]);

  // 2026-12-07: opening a line shows its running shift (between shifts: the next one, which opens at its start)
  useEffect(() => {
    if (!lineId) return;
    let alive = true;
    setShiftReady(null);
    api.get(`/api/manpower/shift-state?line_id=${lineId}`, token)
      .then(r => { const t = (r && (r.current || r.next)) || null; if (alive && t) { setDate(t.date); setShift(t.shift); } })
      .catch(() => {})
      .finally(() => { if (alive) setShiftReady(lineId); });
    return () => { alive = false; };
  }, [lineId, token]);

  // Remember the selected line across reloads.
  useEffect(() => {
    if (lineId) { try { localStorage.setItem("mes_sa_last_line", String(lineId)); } catch {} }
  }, [lineId]);

  useEffect(() => {
    if (!lineId) return;
    api.get("/api/manpower/config", token)
      .then(cfgs => setConfig((cfgs || []).find(c => c.line_id === Number(lineId)) || null))
      .catch(() => {});
  }, [lineId, token]);

  const refresh = useCallback(async () => {
    if (!lineId || !date || !shift) return;
    if (shiftReady !== lineId) return;        // 2026-12-07: the running shift is being looked up
    const my = ++loadSeq.current;             // 2026-12-07: a slower, older load never overwrites a newer one
    const stale = () => my !== loadSeq.current;
    setLoading(true);
    try {
      const [procs, punches, allocs, hist, es, ss, lk] = await Promise.all([
        api.get(`/api/manpower/processes?line_id=${lineId}`, token),
        api.get(`/api/manpower/punches?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token),
        api.get(`/api/manpower/allocations?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token),
        api.get(`/api/manpower/allocations?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}&include_history=true`, token),
        api.get(`/api/manpower/allocations/edit-status?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token).catch(() => null),
        api.get(`/api/manpower/shift-state?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token).catch(() => null),
        api.get(`/api/manpower/process-links?line_id=${lineId}`, token).catch(() => null),
      ]);
      if (stale()) return;
      setSState(ss && ss.state ? ss : null);
      setLinks((lk && lk.links) || {});
      setEditStatus(es);
      setEditMode(false);
      setProcesses((procs || []).filter(p => p.is_active));
      setHistory(hist || []);
      const today = new Date().toISOString().slice(0, 10);
      const st = ss && ss.state;              // 2026-12-07: "open" / "future" / "past" from the server
      if (st) {
        setLocked(isAdm ? st === "future" : st !== "open");
        setPastAdmin(isAdm && st === "past");
      } else if (isAdm) {
        // admin / plant_head: any earlier shift is editable, never a future date
        const n = new Date();
        const localToday = `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, "0")}-${String(n.getDate()).padStart(2, "0")}`;
        setLocked(date > localToday);
        setPastAdmin(date < localToday);
      } else {
        setLocked(date < today);
        setPastAdmin(false);
      }

      const next = {};
      (procs || []).forEach(p => { next[p.id] = Array(p.required_manpower_count).fill(null); });
      (allocs || []).forEach(a => {
        const slot = next[a.process_id];
        if (slot) { const i = slot.findIndex(x => x === null); if (i >= 0) slot[i] = a.operator_id; }
      });

      // Carry-forward: a day with no allocation yet gets the crew from the most
      // recent same-shift day earlier THIS week ("same person until changed"),
      // pre-filled as a suggestion. Carried operators are merged into the pool
      // so their chips render. 2026-10-23 — never auto-saved any more (it was
      // auto-committed for TODAY, so every refresh — including the one after a
      // pool edit — wrote allocations the user had not saved). Only the Save
      // Allocation button writes.
      let carried = null;          // date the suggestion was carried from
      let poolNext = punches || [];
      let savedAt = null, savedBy = null;
      (allocs || []).forEach(a => {
        if (a.allocated_at && (!savedAt || String(a.allocated_at) > String(savedAt))) {
          savedAt = a.allocated_at; savedBy = a.allocated_by || null;
        }
      });
      if ((allocs || []).length && !savedAt) savedAt = date;   // rows without a timestamp
      let poolStage = [];          // carried pool / crew operators not punched yet: saved with Save Allocation
      let poolFrom = null, poolFromShift = null;
      const openNow = st ? st === "open" : !(date < today);
      if (!(allocs && allocs.length) && openNow) {
        // 2026-12-07 (operator: "pool me hi save rakh … operator rarely change hote hai"): the line + shift's
        // pool from its last day comes back as additions, saved with Save Allocation
        try {
          let pc = await api.get(`/api/manpower/punches/carry?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token);
          // 2026-12-22 (operator): crews swap day / night every Monday, so on the first day of a week this shift's
          // last pool belongs to the OTHER crew.  Then the pool comes from the other shift's last day of the week
          // before (the crew's own operators).  Kept as before when the line had no other shift last week.
          const other = { A: "B", B: "A" }[shift], wk = weekStartIso(date);
          if (other && !(pc && pc.carried_from && pc.carried_from >= wk)) {
            try {
              const po = await api.get(`/api/manpower/punches/carry?line_id=${lineId}&date=${wk}&shift=${other}`, token);
              if (po && po.items && po.items.length && po.carried_from >= weekStartIso(date, -7)) { pc = po; poolFromShift = other; }
            } catch { /* keep the same-shift pool */ }
          }
          if (pc && pc.items && pc.items.length) {
            const have = new Set(poolNext.map(p => p.id));
            const merged = [...poolNext];
            pc.items.forEach(it => { if (!have.has(it.id)) { have.add(it.id); merged.push(it); poolStage.push(it.id); } });
            poolNext = merged;
            poolFrom = pc.carried_from || null;
          }
        } catch { /* pool carry is best-effort */ }
        try {
          const c = await api.get(`/api/manpower/allocations/carry?line_id=${lineId}&date=${date}&shift=${encodeURIComponent(shift)}`, token);
          if (c && c.items && c.items.length) {
            const have = new Set(poolNext.map(p => p.id));
            const merged = [...poolNext];
            c.items.forEach(it => { if (!have.has(it.id)) { have.add(it.id); merged.push(it); poolStage.push(it.id); } });
            poolNext = merged;
            c.items.forEach(a => { const slot = next[a.process_id]; if (slot) { const i = slot.findIndex(x => x === null); if (i >= 0) slot[i] = a.id; } });
            carried = c.carried_from || null;                    // suggestion — Save to commit
          }
        } catch (e) { /* carry is best-effort */ }
      }
      if (stale()) return;
      setPool(poolNext);
      setPoolAdds(new Set(poolStage));
      setPoolCarriedFrom(poolStage.length ? poolFrom : null);
      setPoolCarriedShift(poolStage.length && poolFrom ? poolFromShift : null);
      setPoolRemoves(new Set());
      setCarriedFrom(carried);
      setSaveInfo({ saved: !!savedAt, at: savedAt, by: savedBy, sig: savedAt ? crewSig(next) : null });
      setPending(next);
      setShakeIds(new Set());
    } catch (e) { if (!stale()) showToast(`Refresh failed: ${e.message}`, "err"); }
    finally { if (!stale()) setLoading(false); }
  }, [lineId, date, shift, token, shiftReady]);

  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => { setJustSavedAt(null); }, [lineId, date, shift]);

  // ── Derived stats ────────────────────────────────────────────────
  const assignmentCount = useMemo(() => {
    const m = new Map();
    Object.values(pending).forEach(arr => arr.forEach(id => {
      if (!id) return;
      m.set(id, (m.get(id) || 0) + 1);
    }));
    return m;
  }, [pending]);

  const stats = useMemo(() => {
    let needed = 0, filled = 0, mismatch = 0, covered = 0;
    processes.forEach(p => {
      needed += p.required_manpower_count;
      const ops = pending[p.id] || [];
      let processFilled = 0;
      ops.forEach(opId => {
        if (!opId) return;
        processFilled += 1;
        filled += 1;
        const op = pool.find(x => x.id === opId);
        if (op && op.skill_level < p.required_skill_level) mismatch += 1;
      });
      if (processFilled > 0) covered += 1;
    });
    return {
      needed, filled, mismatch, covered,
      totalProcs: processes.length,
      filledPct:  needed ? (filled / needed) * 100 : 0,
      matchPct:   filled ? ((filled - mismatch) / filled) * 100 : 100,
      coveredPct: processes.length ? (covered / processes.length) * 100 : 0,
    };
  }, [processes, pending, pool]);

  // ── Drag handlers ────────────────────────────────────────────────
  const onCardDragStart = (e, opId, fromProcessId = null, slotIdx = null) => {
    if (ro) return;
    setDragOp({ opId, fromProcessId, slotIdx });
    e.dataTransfer.effectAllowed = "move";
    try { e.dataTransfer.setData("text/plain", String(opId)); } catch {}
  };

  const onCardDragEnd = () => { setDragOp(null); setDropHover(null); };

  const onSlotDragOver = (e) => {
    if (!dragOp) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  };

  // 2026-12-07 (operator): linked processes — one operator runs the whole group ("projection welding, round
  // rec mag welding par same operator … ek par assign karun toh baki linked process par auto assign"; taking
  // him off one takes him off the group).  A linked process that is full with someone else is left alone.
  const linkedOf = (pid) => {
    const g = links[String(pid)];
    if (g == null) return [];
    return Object.keys(links).filter(k => links[k] === g && k !== String(pid)).map(Number);
  };
  const dropFromLinked = (next, opId, pid, keep = []) => {
    linkedOf(pid).forEach(q => {
      if (keep.includes(q) || !next[q]) return;
      if (next[q].includes(opId)) next[q] = next[q].map(x => (x === opId ? null : x));
    });
  };
  const fillLinked = (next, opId, pid, displaced = null) => {
    linkedOf(pid).forEach(q => {
      const arr = next[q];
      if (!arr || arr.includes(opId)) return;
      // the operator he replaced on `pid` is replaced here too; else the first empty slot
      let i = displaced != null ? arr.indexOf(displaced) : -1;
      if (i < 0) i = arr.findIndex(x => x === null);
      if (i >= 0) { const a = [...arr]; a[i] = opId; next[q] = a; }
    });
  };

  // Move an operator (src = {opId, fromProcessId, slotIdx}) into a process — drag or tap.
  const placeOp = (src, processId) => {
    const { opId, fromProcessId, slotIdx } = src;
    setPending(prev => {
      const next = { ...prev };
      // leaving a linked group (not for a move inside the same group)
      if (fromProcessId != null && fromProcessId !== processId) {
        const tgtGroup = [processId, ...linkedOf(processId)];
        if (!tgtGroup.includes(fromProcessId)) dropFromLinked(next, opId, fromProcessId, tgtGroup);
      }
      // Remove from source slot
      if (fromProcessId != null && slotIdx != null) {
        const src = [...next[fromProcessId]];
        src[slotIdx] = null;
        next[fromProcessId] = src;
      }
      // Add to target process — first empty slot, else replace last
      const tgt = [...(next[processId] || [])];
      let displaced = null;
      // Prevent duplicate in same process
      const existingIdx = tgt.findIndex(x => x === opId);
      if (existingIdx >= 0) {
        // already there — just move within process (clear other slot)
        const emptyIdx = tgt.findIndex((x, i) => x === null && i !== existingIdx);
        if (emptyIdx >= 0) { /* no-op, already in this proc */ }
      } else {
        const emptyIdx = tgt.findIndex(x => x === null);
        if (emptyIdx >= 0) tgt[emptyIdx] = opId;
        else { displaced = tgt[tgt.length - 1]; tgt[tgt.length - 1] = opId; }  // replace last if full
      }
      next[processId] = tgt;
      fillLinked(next, opId, processId, displaced);
      return next;
    });
  };

  // Take an operator out of a process slot (back to the pool) — drag or tap.
  const unplaceOp = (src) => {
    const { fromProcessId, slotIdx } = src;
    if (fromProcessId != null && slotIdx != null) {
      setPending(prev => {
        const arr = [...prev[fromProcessId]];
        const opId = arr[slotIdx];
        arr[slotIdx] = null;
        const next = { ...prev, [fromProcessId]: arr };
        if (opId != null) dropFromLinked(next, opId, fromProcessId);
        return next;
      });
    }
  };

  const dropOnProcess = (e, processId) => {
    e.preventDefault();
    if (!dragOp) return;
    placeOp(dragOp, processId);
    setDragOp(null);
    setDropHover(null);
  };

  const dropOnPool = (e) => {
    e.preventDefault();
    if (!dragOp) return;
    unplaceOp(dragOp);
    setDragOp(null);
    setDropHover(null);
  };

  const tapCard = (opId, fromProcessId = null, slotIdx = null) => {
    if (ro) return;
    const same = pick && pick.opId === opId && pick.fromProcessId === fromProcessId && pick.slotIdx === slotIdx;
    if (same) { setPick(null); return; }
    // someone is already picked: a card inside a process stands for that process
    if (pick && fromProcessId != null) { placeOp(pick, fromProcessId); setPick(null); return; }
    setPick({ opId, fromProcessId, slotIdx });
  };
  const tapProcess = (processId) => { if (!pick || ro) return; placeOp(pick, processId); setPick(null); };
  const tapPool    = () => { if (!pick || ro) return; unplaceOp(pick); setPick(null); };

  const clearSlot = (processId, idx) => {
    setPending(prev => {
      const arr = [...(prev[processId] || [])];
      const opId = arr[idx];
      arr[idx] = null;
      const next = { ...prev, [processId]: arr };
      if (opId != null) dropFromLinked(next, opId, processId);
      return next;
    });
  };

  // Saved once → view-only until "Edit once"; corrected once → locked (admin may still edit).
  const savedOnce  = !!(editStatus && editStatus.saves >= 1);
  const editLocked = !!(editStatus && editStatus.locked);
  const adminEdit  = !!(editStatus && editStatus.admin_override) || isAdm;
  const frozen     = !locked && savedOnce && !editMode;
  const ro         = locked || !writable || frozen;
  const startEdit  = () => {
    const msg = isAdm
      ? "Admin edit: change this shift's allocation?\n(Admin changes do not use up the leader's one correction.)"
      : editLocked
      ? "Admin edit: this shift was already corrected once. Save your change?"
      : "This allocation can be corrected only ONCE.\nAfter the next Save it will be locked for this shift.\n\nContinue?";
    if (window.confirm(msg)) setEditMode(true);
  };

  // 2026-12-05: the line's process group (YWD-SS Tape-1/2/3) and whether its minimum is filled
  const tapeGrp = useMemo(() => {
    const members = processes.filter(p => procGroup(lineId, p));
    if (!members.length) return null;
    const g = procGroup(lineId, members[0]);
    const min = Math.min(g.min, members.length);
    const filled = members.filter(p => (pending[p.id] || []).some(id => !!id)).length;
    return { members, min, filled, met: filled >= min };
  }, [processes, pending, lineId]);

  // ── Save ─────────────────────────────────────────────────────────
  const save = async () => {
    if (locked) { showToast("Shift is locked — cannot save", "err"); return; }
    if (frozen) { showToast(editLocked ? "Already corrected once — locked" : "Click Edit once to correct this allocation", "err"); return; }
    if (needLeader) {
      showToast("Assign a Line Leader for this shift before saving", "err");
      return;
    }
    const isEmpty = (p) => !(pending[p.id] || []).some(id => !!id);
    const empty = processes.filter(p => !isOptionalProc(lineId, p) && !procGroup(lineId, p) && isEmpty(p));
    // a group (YWD-SS Tape-1/2/3) needs only its minimum filled; short of it, its empty members shake
    const grpMissing = tapeGrp && !tapeGrp.met ? tapeGrp.members.filter(isEmpty) : [];
    if (empty.length || grpMissing.length) {
      const ids = new Set([...empty, ...grpMissing].map(p => p.id));
      setShakeIds(ids);
      setTimeout(() => setShakeIds(new Set()), 800);
      const parts = [];
      if (empty.length) {
        const names = empty.slice(0, 3).map(p => p.process_name).join(", ");
        const tail  = empty.length > 3 ? `, +${empty.length - 3} more` : "";
        parts.push(`Minimum 1 operator on every process. Missing: ${names}${tail}`);
      }
      if (grpMissing.length) {
        parts.push(`Minimum ${tapeGrp.min} of ${tapeGrp.members.map(p => p.process_name).join(" / ")} need an operator`);
      }
      showToast(parts.join(" · "), "err");
      return;
    }
    setSaving(true);
    try {
      const rows = [];
      Object.entries(pending).forEach(([pid, ops]) => {
        ops.forEach(opId => {
          if (opId) rows.push({ process_id: Number(pid), operator_id: opId });
        });
      });
      const res = await api.post("/api/manpower/allocations", {
        line_id: Number(lineId), shift_date: date, shift_name: shift,
        rows, allocated_by: user?.username || "supervisor",
      }, token);
      // Pool edits made on screen are written only now, after the crew saved.
      const pq = `line_id=${Number(lineId)}&date=${date}&shift=${encodeURIComponent(shift)}`;
      for (const opId of poolRemoves) {
        await api.delete(`/api/manpower/punches?operator_id=${opId}&${pq}`, token);
      }
      for (const opId of poolAdds) {
        await api.post("/api/manpower/punches", {
          operator_id: opId, line_id: Number(lineId), shift_name: shift, shift_date: date,
        }, token);
      }
      const mismatches = res?.mismatches ?? 0;
      if (mismatches > 0) {
        showToast(`Saved · ${mismatches} skill mismatch${mismatches>1?"es":""} — Quality + Section Incharge notified`, "err");
      } else {
        showToast(`Allocation saved · ${res?.added ?? rows.length} new, ${res?.closed ?? 0} removed`);
      }
      setJustSavedAt(new Date());
      refresh();
    } catch (e) { showToast(e.message, "err"); }
    finally { setSaving(false); }
  };

  // ── Manual punch / Add operator ──────────────────────────────────
  const [addModal, setAddModal] = useState(false);
  const [allOperators, setAllOperators] = useState([]);
  const [pickOpId, setPickOpId] = useState("");
  const [pickSearch, setPickSearch] = useState("");

  const openAddOperator = async () => {
    setPickOpId(""); setPickSearch("");
    try {
      const ops = await api.get("/api/operators", token);
      setAllOperators((ops || []).filter(o => o.is_active));
      setAddModal(true);
    } catch (e) { showToast(`Failed to load operators: ${e.message}`, "err"); }
  };

  // 2026-10-23 — add / remove only change the screen; Save Allocation writes
  // the punches.  Removing used to delete the punch at once and then refresh,
  // and that refresh auto-saved the carried crew — data saved without Save.
  const manualPunch = () => {
    if (!pickOpId) { showToast("Pick an operator", "err"); return; }
    const op = allOperators.find(o => o.id === Number(pickOpId));
    if (!op) return;
    setPool(prev => prev.some(x => x.id === op.id) ? prev : [...prev, {
      id: op.id, badge_code: op.badge_code, full_name: op.full_name,
      employee_id: op.employee_id, department: op.department, skill_level: op.skill_level,
    }]);
    if (poolRemoves.has(op.id)) {
      const s = new Set(poolRemoves); s.delete(op.id); setPoolRemoves(s);
    } else {
      const s = new Set(poolAdds); s.add(op.id); setPoolAdds(s);
    }
    showToast(`${op.full_name || "Operator"} added — click Save Allocation to confirm`);
    // Keep the modal OPEN so several operators can be added in a row.
    setPickOpId(""); setPickSearch("");
  };

  // Remove an operator from the pool and from any process slot (on screen only).
  const removeFromPool = (opId) => {
    const op = pool.find(x => x.id === opId);
    setPool(prev => prev.filter(x => x.id !== opId));
    setPending(prev => {
      const next = {};
      Object.entries(prev).forEach(([pid, ops]) => { next[pid] = ops.map(id => (id === opId ? null : id)); });
      return next;
    });
    if (poolAdds.has(opId)) {
      const s = new Set(poolAdds); s.delete(opId); setPoolAdds(s);
    } else {
      const s = new Set(poolRemoves); s.add(opId); setPoolRemoves(s);
    }
    showToast(`${op?.full_name || "Operator"} removed — click Save Allocation to confirm`);
  };

  const poolDirty = poolAdds.size > 0 || poolRemoves.size > 0;
  const refreshClick = () => {
    if ((poolDirty || (saveInfo.saved && crewSig(pending) !== saveInfo.sig))
        && !window.confirm("Discard the unsaved changes on this page?")) return;
    refresh();
  };

  const poolIds = useMemo(() => new Set(pool.map(p => p.id)), [pool]);
  // 2026-12-01 — operator chose to keep every zone listed (operators are lent between
  // zones); the selected line's zone comes first and each row carries its zone tag.
  const lineZoneId = useMemo(() => {
    const l = lines.find(x => String(x.id) === String(lineId));
    return l && l.zone_id != null ? Number(l.zone_id) : null;
  }, [lines, lineId]);
  const addableOperators = useMemo(() => {
    const q = pickSearch.trim().toLowerCase();
    const hits = allOperators
      .filter(o => !poolIds.has(o.id))
      .filter(o => !q
        || (o.full_name||"").toLowerCase().includes(q)
        || (o.badge_code||"").toLowerCase().includes(q)
        || (o.employee_id||"").toLowerCase().includes(q));
    if (lineZoneId == null) return hits;
    const own = o => o.zone_id != null && Number(o.zone_id) === lineZoneId;
    return [...hits.filter(own), ...hits.filter(o => !own(o))];   // both halves stay sorted by name
  }, [allOperators, poolIds, pickSearch, lineZoneId]);

  // ── Render ───────────────────────────────────────────────────────
  return (
    <div style={{
      minHeight: "100vh",
      background: "#f8fafc",
      fontFamily: "'Barlow',sans-serif", paddingBottom: 60, color: "#0f172a",
    }}>
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600;700;800&family=Barlow+Condensed:wght@700;800&display=swap');
        @keyframes shake-x {
          0%, 100% { transform: translateX(0); }
          15% { transform: translateX(-8px); }
          30% { transform: translateX(8px); }
          45% { transform: translateX(-6px); }
          60% { transform: translateX(6px); }
          75% { transform: translateX(-3px); }
        }
        @keyframes pulse-red {
          0%, 100% { box-shadow: 0 0 0 0 rgba(220,38,38,.5); }
          50% { box-shadow: 0 0 0 8px rgba(220,38,38,0); }
        }
        .shake { animation: shake-x .6s ease-in-out; }
        .pulse-red { animation: pulse-red 1.4s ease-in-out infinite; }
        /* 2026-09-22 — the pool stays in view while the process grid scrolls,
           so an operator can be dragged onto any tile; off on phones, where the
           board is stacked and a sticky pool would cover the screen. */
        .sa-pool { position: sticky; top: 76px; align-self: flex-start; }
        @media (max-width: 600px) { .sa-pool { position: static; } }
        /* 2026-11-03 — LAN app, portrait panel (~800 px page width at the 90 %
           zoom): the filters were squeezed into a ~100 px column beside the
           rings, and the 48 px side gutters left the process grid 2 px short
           of two tiles, so every process sat alone in one long column.  Full
           width filters with the rings under them, 20 px gutters → the tiles
           wrap two or more per row beside the pool, as on the website. */
        @media (max-width: 1100px) {
          html.mes-lan .sa-hero { padding: 14px 20px 18px !important; }
          html.mes-lan .sa-hero-left { flex: 1 1 100% !important; }
          html.mes-lan .sa-hero-rings { margin: 0 auto; }
          html.mes-lan .sa-board { padding: 16px 20px !important; }
          html.mes-lan .sa-history { padding: 0 20px 32px !important; }
        }
        /* LAN app: the page bar now sticks below the status-bar band (index.html) */
        html.mes-lan.cap-android .sa-pool { top: calc(76px + var(--cap-sat, 28px) * var(--mes-zinv, 1)); }
        .col-scroll::-webkit-scrollbar { width: 6px; }
        .col-scroll::-webkit-scrollbar-thumb { background: #cbd5e1; border-radius: 3px; }
      `}</style>

      {/* 2026-05-13 — standardised topbar (matches Production Import/Export) */}
      <PageTopbar leading="Shift" accent="Allocation" />

      {/* ═══ HERO ─ filters + rings (title moved into PageTopbar) ════════ */}
      <div className="sa-hero" style={{
        padding: "16px 48px 22px",
        background: "#fff",
        borderBottom: "1px solid #e2e8f0",
      }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "start", gap: 24, flexWrap: "wrap" }}>
          {/* Left: title + filters */}
          <div className="sa-hero-left" style={{ flex: 1, minWidth: 0 }}>
            {/* Title moved to <PageTopbar> above for cross-page consistency */}
            <div style={{ fontSize: 12, color: "#64748b" }}>
              {touchUI ? "Tap an operator, then tap a process to place them" : "Drag operators from the pool onto process columns"} · same operator can cover multiple machines
            </div>

            <div style={{ display: "flex", gap: 12, alignItems: "end", marginTop: 18, flexWrap: "wrap" }}>
              {(() => {
                const zoneOf  = (l) => l?.zone_name || "No zone";
                const zones   = [...new Set(lines.map(zoneOf))].sort((a, b) => a.localeCompare(b));
                // 16-Nov-2026 zone first: no "All zones" — the zone is the chosen one, else the line's own
                const curZone = (zoneSel && zoneSel !== "__all") ? zoneSel : zoneOf(lines.find(l => String(l.id) === String(lineId)));
                const shown   = curZone === "__all" ? lines : lines.filter(l => zoneOf(l) === curZone);
                const pickZone = (z) => {
                  setZoneSel(z);
                  const inZone = z === "__all" ? lines : lines.filter(l => zoneOf(l) === z);
                  if (inZone.length && !inZone.some(l => String(l.id) === String(lineId)))
                    setLineId(inZone[0].id);
                };
                return (<>
                  <FilterCell label="Zone">
                    <ZoneSelect allValue="__all" value={curZone} onChange={e => pickZone(e.target.value)} style={glassSelect}>
                      {zones.map(z => <option key={z} value={z}>{z}</option>)}
                    </ZoneSelect>
                  </FilterCell>
                  <FilterCell label="Line">
                    <select value={lineId} onChange={e => setLineId(Number(e.target.value))} style={glassSelect}>
                      {shown.map(l => <option key={l.id} value={l.id}>{l.line_name}</option>)}
                    </select>
                  </FilterCell>
                </>);
              })()}
              <FilterCell label="Date">
                <DateInput value={date} onChange={e => setDate(e.target.value)} style={glassSelect} />
              </FilterCell>
              <FilterCell label="Shift">
                <select value={shift} onChange={e => setShift(e.target.value)} style={glassSelect}>
                  <option value="A">A</option><option value="B">B</option><option value="C">C</option>
                </select>
              </FilterCell>
              {showLead && (
                <FilterCell label="Line Leader">
                  {(() => {
                    const curLine  = lines.find(l => String(l.id) === String(lineId));
                    const zoneId   = curLine?.zone_id ?? null;
                    const zoneName = curLine?.zone_name || "Leaders";
                    const text = l => `${l.username}${l.employee_code ? ` · ${l.employee_code}` : ""}`
                      + `${l.label && l.label !== "No data" ? ` · ${l.label}` : ""}${l.trained ? " ✓" : ""}`;
                    const own    = zoneId == null ? leaders : leaders.filter(l => l.zone_id === zoneId);
                    const others = zoneId == null ? [] : leaders.filter(l => l.zone_id !== zoneId);
                    // A leader already saved from another zone must stay visible.
                    const shownOthers = allZoneLeaders ? others
                      : others.filter(l => String(l.id) === String(shiftLeader));
                    const byZone = {};
                    shownOthers.forEach(l => { const k = l.zone_name || "No zone"; (byZone[k] = byZone[k] || []).push(l); });
                    return (
                      <>
                        <select value={shiftLeader} disabled={leaderBusy || !writable || !!leaderLock || locked}
                                title={leaderLock ? `This shift ended at ${String(leaderLock).slice(11, 16)}: its line leader is locked. A shift incharge or above can change it.` : undefined}
                                onChange={e => saveLeader(e.target.value)} style={{ ...glassSelect, minWidth: 220 }}>
                          <option value="">— none —</option>
                          <optgroup label={zoneName}>
                            {own.map(l => <option key={l.id} value={l.id}>{text(l)}</option>)}
                          </optgroup>
                          {Object.entries(byZone).map(([zn, arr]) => (
                            <optgroup key={zn} label={`${zn} — other zone`}>
                              {arr.map(l => <option key={l.id} value={l.id}>{text(l)}</option>)}
                            </optgroup>
                          ))}
                        </select>
                        {leaderLock && (
                          <span style={{ fontSize: 10, color: "#b45309", fontWeight: 600 }}>
                            🔒 Locked: shift ended{String(leaderLock).length > 10 ? ` ${String(leaderLock).slice(11, 16)}` : ""}
                          </span>
                        )}
                        {others.length > 0 && !leaderLock && (
                          <label style={{ fontSize: 10, color: "#64748b", display: "flex", alignItems: "center",
                                          gap: 5, cursor: "pointer", userSelect: "none" }}>
                            <input type="checkbox" checked={allZoneLeaders}
                                   onChange={e => setAllZoneLeaders(e.target.checked)} />
                            Show leaders from other zones
                          </label>
                        )}
                      </>
                    );
                  })()}
                </FilterCell>
              )}
              <button onClick={refreshClick} disabled={loading} style={glassBtn}>↻ {loading ? "…" : "Refresh"}</button>
              {!locked && writable && frozen && (!editLocked || adminEdit) && (
                <button onClick={startEdit}
                        title={(editLocked || isAdm) ? "Admin: change this shift's allocation" : "Correct a wrong operator — allowed once"}
                        style={{ ...primaryBtn, background: (editLocked || isAdm) ? "#7c3aed" : "#d97706" }}>
                  {(editLocked || isAdm) ? "✎ Admin edit" : "✎ Edit once"}
                </button>
              )}
              {!locked && writable && editMode && (
                <button onClick={() => refresh()} style={glassBtn}>✕ Cancel edit</button>
              )}
              {!ro && (
                <button onClick={save}
                        disabled={saving || needLeader}
                        title={needLeader ? "Assign a Line Leader first" : ""}
                        style={{ ...primaryBtn, opacity: (saving || needLeader) ? 0.55 : 1,
                                 cursor: (saving || needLeader) ? "not-allowed" : "pointer" }}>
                  {saving ? "Saving…" : "💾 Save Allocation"}
                </button>
              )}
              {!loading && lineId && (
                <SaveStatus info={saveInfo} dirty={saveInfo.saved && (poolDirty || crewSig(pending) !== saveInfo.sig)}
                            justSavedAt={justSavedAt} saving={saving} />
              )}
            </div>
            {!ro && needLeader && (
              <div style={{ fontSize: 11.5, color: "#b91c1c", fontWeight: 600, marginTop: 6 }}>
                ⚠ Assign a <b>Line Leader</b> before saving.
              </div>
            )}

            {/* Status pills */}
            <div style={{ display: "flex", gap: 8, marginTop: 14, flexWrap: "wrap" }}>
              {locked && <Pill color="#dc2626">{(sstate && sstate.state === "future")
                ? `🔒 Not started — opens at ${String(sstate.start || "").slice(11, 16)} (only the running shift can be allocated)`
                : (isAdm ? "🔒 Future date — cannot be allocated yet" : "🔒 LOCKED — past shift")}</Pill>}
              {pastAdmin && <Pill color="#7c3aed">✎ Past shift — admin can correct it</Pill>}
              {frozen && !editLocked && !isAdm && <Pill color="#16a34a">✓ Saved · 1 correction allowed — use ✎ Edit once</Pill>}
              {!locked && editLocked && !editMode && (
                <Pill color="#dc2626">🔒 Corrected once — locked{editStatus?.edited_by ? ` · by ${editStatus.edited_by}` : ""}{editStatus?.edited_at ? ` · ${new Date(editStatus.edited_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}` : ""}</Pill>
              )}
              {editMode && (
                <Pill color={(editLocked || isAdm) ? "#7c3aed" : "#d97706"}>
                  {(editLocked || isAdm) ? "✎ Admin edit — Save to apply" : "✎ Correction mode — this is the one allowed edit; Save locks the shift"}
                </Pill>
              )}
              {!locked && config && (
                <Pill color="#2563eb">⏱ Deadline {config.allocation_deadline_minutes}m · Ack {config.ack_timeout_minutes}m</Pill>
              )}
              {!locked && !config && <Pill color="#d97706">⚠ No config — defaults apply</Pill>}
              {!locked && carriedFrom && <Pill color="#0891b2">↩ Same crew carried from {carriedFrom} — review & Save to confirm</Pill>}
              {!locked && poolCarriedFrom && <Pill color="#0891b2">↩ Pool carried from {fmtDate(poolCarriedFrom)}{poolCarriedShift ? ` (${poolCarriedShift} shift)` : ""} — add / remove, then Save</Pill>}
              {stats.mismatch > 0 && <Pill color="#dc2626">⚠ {stats.mismatch} skill-mismatch slot{stats.mismatch>1?"s":""}</Pill>}
            </div>
          </div>

          {/* Right: rings */}
          <div className="sa-hero-rings" style={{
            display: "flex", gap: 20, padding: "18px 24px",
            flexWrap: "wrap", justifyContent: "center", maxWidth: "100%", minWidth: 0,
            background: "#fff",
            border: "1px solid #e2e8f0", borderRadius: 18,
            boxShadow: "0 1px 3px rgba(0,0,0,.04)",
          }}>
            <Ring value={stats.filledPct}  color="#16a34a" label="Filled %"   />
            <Ring value={stats.matchPct}   color="#2563eb" label="Skill Match" />
            <Ring value={stats.coveredPct} color="#db2777" label="Coverage"   />
            <div style={{ display: "flex", flexDirection: "column", justifyContent: "center", gap: 10, paddingLeft: 12, borderLeft: "1px solid #e2e8f0" }}>
              <StatLine label="Pool"      value={pool.length} color="#64748b" />
              <StatLine label="Filled"    value={`${stats.filled}/${stats.needed}`} color="#16a34a" />
              <StatLine label="Mismatch"  value={stats.mismatch} color={stats.mismatch>0?"#dc2626":"#64748b"} />
              <StatLine label="Processes" value={`${stats.covered}/${stats.totalProcs}`} color="#2563eb" />
            </div>
          </div>
        </div>
      </div>

      {/* ═══ KANBAN BOARD ════════════════════════════════════════════ */}
      {/* .sa-board — Operator Pool on the left, processes in a wrapping grid.
         2026-09-22: it used to be one row of fixed 280px columns scrolled
         sideways — YRA-SS showed 5 of its 14 processes on a 1920 screen and
         fewer on the line panel, and every column stretched to full height
         around a single slot.  Now every process is on screen, tiles are as
         tall as their slots, and the page scrolls only vertically.  On the
         phone index.html still stacks the board into one column. */}
      <div className="sa-board" style={{
        display: "flex", gap: 14, padding: "20px 48px",
        alignItems: "flex-start",
      }}>
        {/* POOL COLUMN */}
        <div
          onDragOver={onSlotDragOver}
          onDragEnter={() => setDropHover("pool")}
          onDragLeave={(e) => { if (e.currentTarget === e.target) setDropHover(null); }}
          onDrop={dropOnPool}
          onClick={touchUI ? tapPool : undefined}
          className="sa-pool"
          style={{
            flexShrink: 0, width: 260,
            background: "#fff",
            border: `1px solid ${dropHover === "pool" ? "#2563eb" : "#e2e8f0"}`,
            borderRadius: 14, display: "flex", flexDirection: "column",
            boxShadow: dropHover === "pool" ? "0 0 0 3px rgba(37,99,235,.15)" : "0 1px 3px rgba(0,0,0,.04)",
            transition: "border-color .15s, box-shadow .15s",
          }}>
          <div style={{ padding: 14, borderBottom: "1px solid #e2e8f0", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <div>
              <div style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", letterSpacing: ".02em" }}>OPERATOR POOL</div>
              <div style={{ fontSize: 10, color: "#64748b", marginTop: 2 }}>
                {pool.length} punched-in
              </div>
            </div>
            {!ro && (
              <button onClick={openAddOperator} style={{
                padding: "6px 12px", fontSize: 11, fontWeight: 800,
                background: "linear-gradient(135deg, #3b82f6, #60a5fa)", color: "#fff",
                border: "none", borderRadius: 8, cursor: "pointer",
                boxShadow: "0 2px 8px rgba(59,130,246,.3)",
              }}>+ ADD</button>
            )}
          </div>
          <div className="col-scroll" style={{ padding: 10, flex: 1, overflowY: "auto", maxHeight: "calc(100vh - 170px)" }}>
            {pool.length === 0 ? (
              <div style={{ padding: 24, textAlign: "center", color: "#94a3b8", fontSize: 11 }}>
                Nobody punched in yet.<br/>
                {!ro && <span style={{ fontSize: 10, marginTop: 6, display: "inline-block" }}>Click <b style={{ color: "#2563eb" }}>+ ADD</b> to manually add.</span>}
              </div>
            ) : (
              pool.map(op => (
                <div key={op.id} style={{ position: "relative", display: "inline-block" }}>
                  <OperatorCard
                    op={op}
                    count={assignmentCount.get(op.id) || 0}
                    dragging={dragOp?.opId === op.id && dragOp?.fromProcessId == null}
                    onDragStart={(e, opId) => onCardDragStart(e, opId, null, null)}
                    onDragEnd={onCardDragEnd}
                    locked={ro}
                    onTap={touchUI && !ro ? () => tapCard(op.id, null, null) : undefined}
                    picked={!!pick && pick.opId === op.id && pick.fromProcessId == null}
                  />
                  {!ro && (
                    <button
                      onClick={(e) => { e.stopPropagation(); removeFromPool(op.id); }}
                      title="Remove from pool"
                      style={{
                        position: "absolute", top: -6, right: -6, width: 18, height: 18,
                        borderRadius: "50%", border: "2px solid #fff", background: "#c30010",
                        color: "#fff", fontSize: 11, lineHeight: "14px", cursor: "pointer",
                        padding: 0, zIndex: 3, boxShadow: "0 1px 2px rgba(0,0,0,.3)",
                      }}
                    >×</button>
                  )}
                </div>
              ))
            )}
          </div>
        </div>

        {/* PROCESS TILES — wrapping grid */}
        <div className="sa-procs" style={{
          flex: 1, minWidth: 0, display: "grid",
          gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))",
          gap: 12, alignItems: "start",
        }}>
        {processes.length === 0 ? (
          <div style={{
            gridColumn: "1 / -1", display: "flex", alignItems: "center", justifyContent: "center",
            background: "#fff", border: "1px dashed #e2e8f0", borderRadius: 14,
            color: "#64748b", fontSize: 13, textAlign: "center", padding: 30,
          }}>
            No machines on this line yet.<br/>
            <span style={{ fontSize: 11 }}>Add machines under Admin → Production → Machines. They will appear here automatically.</span>
          </div>
        ) : (
          processes.map(p => {
            const ops = pending[p.id] || Array(p.required_manpower_count).fill(null);
            const hasAny = ops.some(id => !!id);
            const inGrp = !!(tapeGrp && procGroup(lineId, p));
            const optional = isOptionalProc(lineId, p) || (inGrp && tapeGrp.met);
            const isShaking = shakeIds.has(p.id);
            const isHovering = dropHover === p.id;
            const reqC = SKILL_COLOR(p.required_skill_level);
            return (
              <div
                key={p.id}
                className={isShaking ? "shake" : ""}
                onDragOver={onSlotDragOver}
                onDragEnter={() => setDropHover(p.id)}
                onDragLeave={(e) => { if (e.currentTarget === e.target) setDropHover(null); }}
                onDrop={(e) => dropOnProcess(e, p.id)}
                onClick={touchUI ? () => tapProcess(p.id) : undefined}
                style={{
                  minWidth: 0,
                  background: (hasAny || optional) ? "#fff" : "#fef2f2",
                  border: `1px solid ${(isHovering || (touchUI && pick)) ? "#2563eb" : (hasAny || optional) ? "#e2e8f0" : "#fecaca"}`,
                  borderRadius: 14, display: "flex", flexDirection: "column",
                  boxShadow: isHovering ? "0 0 0 3px rgba(37,99,235,.15)" : "0 1px 3px rgba(0,0,0,.04)",
                  transition: "border-color .15s, box-shadow .15s, background .15s",
                }}>
                {/* Header */}
                <div style={{ padding: "10px 12px", borderBottom: "1px solid #e2e8f0" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "start", gap: 8 }}>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      {/* 21-Dec (operator): the process name on two lines, not cut after one */}
                      <div title={p.process_name} style={{ fontSize: 12, fontWeight: 800, color: "#0f172a", lineHeight: 1.25,
                                    display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical",
                                    overflow: "hidden", overflowWrap: "anywhere", wordBreak: "break-word" }}>
                        {p.process_name}
                      </div>
                      <div style={{ fontSize: 10, color: "#64748b", marginTop: 2, display: "flex", gap: 8 }}>
                        <span>{p.required_manpower_count} slot{p.required_manpower_count>1?"s":""}</span>
                        <span>·</span>
                        <span>{p.machines_covered} mc/op</span>
                        {linkedOf(p.id).length > 0 && (
                          <span data-sa-linked="1" title={"Linked (same operator): " + linkedOf(p.id).map(q => (processes.find(x => x.id === q) || {}).process_name).filter(Boolean).join(", ")}
                                style={{ color: "#0891b2", fontWeight: 800 }}>· 🔗 linked</span>
                        )}
                      </div>
                    </div>
                    <span style={{
                      fontSize: 9, fontWeight: 800, padding: "2px 8px", borderRadius: 99,
                      background: `${reqC}1a`, color: reqC, whiteSpace: "nowrap",
                      border: `1px solid ${reqC}44`,
                    }}>L{p.required_skill_level} {SKILL_LABELS[p.required_skill_level]}</span>
                  </div>
                  {!hasAny && optional && (
                    <div style={{
                      marginTop: 8, fontSize: 9, fontWeight: 800, padding: "3px 8px", borderRadius: 6,
                      background: "#f1f5f9", color: "#64748b", textAlign: "center", letterSpacing: ".08em",
                      border: "1px dashed #cbd5e1",
                    }}>{inGrp ? `OPTIONAL · ${tapeGrp.min} OF ${tapeGrp.members.length} TAPE FILLED` : "OPTIONAL · CAN BE LEFT EMPTY"}</div>
                  )}
                  {!hasAny && !optional && (
                    <div className="pulse-red" style={{
                      marginTop: 8, fontSize: 9, fontWeight: 800, padding: "3px 8px", borderRadius: 6,
                      background: "#dc2626", color: "#fff", textAlign: "center", letterSpacing: ".08em",
                    }}>{inGrp ? `⚠ ANY ${tapeGrp.min} OF ${tapeGrp.members.length} TAPE NEED AN OPERATOR` : "⚠ NEEDS ≥1 OPERATOR"}</div>
                  )}
                </div>

                {/* Slot cells */}
                <div style={{ padding: 8, display: "flex", flexDirection: "column", gap: 6 }}>
                  {ops.map((opId, idx) => {
                    const op = opId ? pool.find(x => x.id === opId) : null;
                    const match = !op || op.skill_level >= p.required_skill_level;
                    const slotBorder = !op ? "#e2e8f0" : match ? "#86efac" : "#fecaca";
                    const slotBg = !op ? "#f8fafc" : match ? "#f0fdf4" : "#fef2f2";
                    return (
                      <div key={idx} style={{
                        border: `1px dashed ${slotBorder}`, borderRadius: 10,
                        background: slotBg, minHeight: 54, padding: 5,
                        display: "flex", flexDirection: "column", justifyContent: "center",
                      }}>
                        {op ? (
                          <div style={{ position: "relative" }}>
                            <OperatorCard
                              op={op} compact
                              count={assignmentCount.get(op.id) || 0}
                              dragging={dragOp?.opId === op.id && dragOp?.fromProcessId === p.id && dragOp?.slotIdx === idx}
                              onDragStart={(e, oid) => onCardDragStart(e, oid, p.id, idx)}
                              onDragEnd={onCardDragEnd}
                              locked={ro}
                              onTap={touchUI && !ro ? () => tapCard(op.id, p.id, idx) : undefined}
                              picked={!!pick && pick.opId === op.id && pick.fromProcessId === p.id && pick.slotIdx === idx}
                            />
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "0 4px" }}>
                              {!match ? (
                                <span style={{ fontSize: 9, fontWeight: 700, color: "#dc2626" }}>
                                  ⚠ needs L{p.required_skill_level} (has {skillTag(op.skill_level)})
                                </span>
                              ) : <span/>}
                              {!ro && (
                                <button onClick={(e) => { e.stopPropagation(); clearSlot(p.id, idx); }} title="Remove"
                                        style={{
                                          background: "transparent", border: "none",
                                          color: "#94a3b8", cursor: "pointer", fontSize: 14,
                                          padding: 2, lineHeight: 1,
                                        }}>×</button>
                              )}
                            </div>
                          </div>
                        ) : (
                          <div style={{
                            textAlign: "center", color: "#94a3b8", fontSize: 10,
                            fontStyle: "italic", padding: "12px 4px",
                          }}>
                            Slot {idx + 1}<br/>
                            <span style={{ fontSize: 9 }}>drop operator here</span>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })
        )}
        </div>
      </div>

      {/* ═══ HISTORY ─ collapsible ════════════════════════════════════ */}
      <div className="sa-history" style={{ padding: "0 48px 32px" }}>
        <div style={{
          background: "#fff",
          border: "1px solid #e2e8f0", borderRadius: 14,
          boxShadow: "0 1px 3px rgba(0,0,0,.04)",
        }}>
          <div onClick={() => setHistoryOpen(o => !o)}
               style={{
                 padding: "14px 18px", display: "flex", justifyContent: "space-between",
                 alignItems: "center", cursor: "pointer",
               }}>
            <div>
              <div style={{ fontSize: 13, fontWeight: 800, color: "#0f172a" }}>ALLOCATION HISTORY</div>
              <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>
                Append-only audit log · {history.length} entr{history.length === 1 ? "y" : "ies"}
              </div>
            </div>
            <span style={{ fontSize: 18, color: "#64748b" }}>{historyOpen ? "▾" : "▸"}</span>
          </div>
          {historyOpen && (
            <div style={{ padding: "0 18px 18px", maxHeight: 380, overflowY: "auto" }}>
              {history.length === 0 ? (
                <div style={{ padding: 30, textAlign: "center", color: "#94a3b8", fontSize: 12 }}>
                  No allocations made yet for this shift
                </div>
              ) : (
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12, color: "#0f172a" }}>
                  <thead>
                    <tr style={{ textAlign: "left", background: "#f8fafc", borderBottom: "1px solid #e2e8f0" }}>
                      <th style={thStyle}>Process</th>
                      <th style={thStyle}>Operator</th>
                      <th style={thStyle}>Skill</th>
                      <th style={thStyle}>Allocated</th>
                      <th style={thStyle}>By</th>
                      <th style={thStyle}>Removed</th>
                      <th style={thStyle}>Match</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.map(h => {
                      const isActive = !h.removed_at;
                      const c = SKILL_COLOR(skillOf(h.op_skill));
                      return (
                        <tr key={h.id} style={{
                          borderBottom: "1px solid #f1f5f9",
                          opacity: isActive ? 1 : 0.55,
                        }}>
                          <td style={tdStyle}>{h.process_name}</td>
                          <td style={tdStyle}>{h.full_name}</td>
                          <td style={tdStyle}>
                            <span style={{ color: c, fontWeight: 700 }}>{skillTag(h.op_skill)}</span>
                            <span style={{ color: "#94a3b8", margin: "0 4px" }}>→</span>
                            <span style={{ color: SKILL_COLOR(h.required_skill_level), fontWeight: 700 }}>L{h.required_skill_level}</span>
                          </td>
                          <td style={{ ...tdStyle, fontFamily: "monospace", fontSize: 11, color: "#475569" }}>
                            {h.allocated_at ? fmtDateTime(h.allocated_at, { sec: true }) : "—"}
                          </td>
                          <td style={tdStyle}>{h.allocated_by || "—"}</td>
                          <td style={{ ...tdStyle, fontFamily: "monospace", fontSize: 11, color: "#475569" }}>
                            {h.removed_at ? fmtDateTime(h.removed_at, { sec: true }) : <em style={{ color: "#16a34a" }}>active</em>}
                          </td>
                          <td style={tdStyle}>
                            {h.skill_match_flag === false
                              ? <span style={{ color: "#dc2626", fontWeight: 800 }}>✗</span>
                              : <span style={{ color: "#16a34a", fontWeight: 800 }}>✓</span>}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>
      </div>

      {/* ═══ ADD OPERATOR MODAL ═════════════════════════════════════════ */}
      {addModal && (
        <div onClick={() => setAddModal(false)}
             style={{
               position: "fixed", inset: 0, background: "rgba(15,23,42,.4)",
               backdropFilter: "blur(4px)", zIndex: 1000,
               display: "flex", alignItems: "center", justifyContent: "center",
             }}>
          <div onClick={e => e.stopPropagation()}
               style={{
                 background: "#fff",
                 border: "1px solid #e2e8f0",
                 borderRadius: 18, padding: 28, width: 480, maxWidth: "90vw",
                 maxHeight: "85vh", display: "flex", flexDirection: "column",
                 boxShadow: "0 24px 80px rgba(0,0,0,.18)",
               }}>
            <div style={{ marginBottom: 18 }}>
              <div style={{ fontSize: 18, fontWeight: 800, color: "#0f172a", fontFamily: "'Barlow Condensed',sans-serif", letterSpacing: ".02em" }}>
                ADD OPERATOR TO POOL
              </div>
              <div style={{ fontSize: 11, color: "#64748b", marginTop: 4 }}>
                Manual punch for operators who didn't scan their badge.
              </div>
            </div>

            <input autoFocus placeholder="Search by name, badge, or employee id..."
                   value={pickSearch} onChange={e => setPickSearch(e.target.value)}
                   style={{
                     width: "100%", padding: "10px 14px", fontSize: 13,
                     background: "#f8fafc",
                     border: "1.5px solid #e2e8f0", borderRadius: 10,
                     color: "#0f172a", marginBottom: 12, outline: "none",
                   }} />

            <div className="col-scroll" style={{ flex: 1, overflowY: "auto", marginBottom: 14 }}>
              {addableOperators.length === 0 ? (
                <div style={{ padding: 28, textAlign: "center", color: "#94a3b8", fontSize: 12 }}>
                  {pickSearch ? "No operators match your search" : "All active operators are already in the pool"}
                </div>
              ) : (
                addableOperators.map(o => (
                  <div key={o.id} onClick={() => setPickOpId(String(o.id))}
                       style={{
                         display: "flex", alignItems: "center", gap: 10,
                         padding: "8px 10px", marginBottom: 6,
                         background: pickOpId === String(o.id) ? "#dbeafe" : "#f8fafc",
                         border: `1px solid ${pickOpId === String(o.id) ? "#2563eb" : "#e2e8f0"}`,
                         borderRadius: 10, cursor: "pointer",
                         transition: "background .12s",
                       }}>
                    <Avatar op={o} size={36} />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 12, fontWeight: 700, color: "#0f172a" }}>{o.full_name}</div>
                      <div style={{ fontSize: 10, color: "#64748b", fontFamily: "monospace", display: "flex", alignItems: "center", flexWrap: "wrap", gap: "2px 6px" }}>
                        <span>{o.badge_code}{o.employee_id ? ` · ${o.employee_id}` : ""}{o.department ? ` · ${o.department}` : ""}</span>
                        <ZoneTag zone={o.zone_name} />
                      </div>
                    </div>
                    <span style={{
                      fontSize: 9, fontWeight: 800, padding: "2px 8px", borderRadius: 99,
                      background: `${SKILL_COLOR(skillOf(o.skill_level))}1a`, color: SKILL_COLOR(skillOf(o.skill_level)),
                    }}>{skillTag(o.skill_level)}</span>
                  </div>
                ))
              )}
            </div>

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
              <span style={{ fontSize: 10, color: "#94a3b8" }}>
                Add as many as you need — the list stays open. Click Done when finished.
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button onClick={() => setAddModal(false)} style={primaryBtn}>Done</button>
                <button onClick={manualPunch} disabled={!pickOpId}
                        style={{ ...glassBtn, opacity: pickOpId ? 1 : 0.4, cursor: pickOpId ? "pointer" : "not-allowed" }}>
                  + Add to Pool
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 2026-11-27 — tap-to-place bar (touch screens): who is picked, where to tap, Cancel */}
      {touchUI && pick && !ro && (
        <div role="status" data-sa-pick style={{
          position: "fixed", left: 12, right: 84, bottom: 16, zIndex: 9000,
          display: "flex", alignItems: "center", gap: 10, padding: "10px 12px",
          background: "#1e40af", color: "#fff", borderRadius: 12,
          boxShadow: "0 8px 24px rgba(15,23,42,.35)", fontSize: 13, fontWeight: 700,
        }}>
          <span style={{ flex: 1, minWidth: 0 }}>
            {(pool.find(x => x.id === pick.opId) || {}).full_name || "Operator"} — tap a process to place
            {pick.fromProcessId != null ? ", or the pool to take off" : ""}
          </span>
          <button onClick={() => setPick(null)} style={{
            padding: "6px 12px", borderRadius: 8, border: "1px solid rgba(255,255,255,.5)",
            background: "transparent", color: "#fff", fontWeight: 800, fontSize: 12, cursor: "pointer",
          }}>Cancel</button>
        </div>
      )}

      {toastV && <Toast msg={toastV.msg} kind={toastV.kind} />}
      <AIAssistant />
    </div>
  );
}

/* ── Tiny helpers ──────────────────────────────────────────────────── */
function FilterCell({ label, children }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <label style={{ fontSize: 9, fontWeight: 700, color: "#64748b", letterSpacing: ".12em", textTransform: "uppercase" }}>{label}</label>
      {children}
    </div>
  );
}
function StatLine({ label, value, color }) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", gap: 14, alignItems: "baseline", minWidth: 130 }}>
      <span style={{ fontSize: 10, color: "#64748b", letterSpacing: ".1em", textTransform: "uppercase" }}>{label}</span>
      <span style={{ fontSize: 14, fontWeight: 800, color, fontFamily: "'Barlow Condensed',sans-serif" }}>{value}</span>
    </div>
  );
}
function Pill({ color, children }) {
  return (
    <span style={{
      display: "inline-flex", alignItems: "center", gap: 5,
      padding: "5px 12px", borderRadius: 99,
      background: `${color}1a`, color, border: `1px solid ${color}44`,
      fontSize: 11, fontWeight: 600,
    }}>{children}</span>
  );
}

/* ── Style tokens ──────────────────────────────────────────────────── */
const glassSelect = {
  padding: "8px 12px", fontSize: 13,
  background: "#f8fafc",
  border: "1.5px solid #e2e8f0", borderRadius: 10,
  color: "#0f172a", outline: "none", minWidth: 130,
  fontFamily: "'Barlow',sans-serif",
};
const glassBtn = {
  padding: "8px 16px", fontSize: 12, fontWeight: 700,
  background: "#f8fafc", color: "#334155",
  border: "1px solid #e2e8f0", borderRadius: 10,
  cursor: "pointer", fontFamily: "'Barlow',sans-serif",
};
const primaryBtn = {
  padding: "8px 18px", fontSize: 12, fontWeight: 800,
  background: "linear-gradient(135deg, #3b82f6, #8b5cf6)",
  color: "#fff", border: "none", borderRadius: 10,
  cursor: "pointer", letterSpacing: ".02em",
  boxShadow: "0 2px 8px rgba(59,130,246,.3)",
  fontFamily: "'Barlow',sans-serif",
};
const thStyle = { padding: "11px 10px", fontSize: 10, fontWeight: 700, letterSpacing: ".08em", textTransform: "uppercase", color: "#64748b" };
const tdStyle = { padding: "9px 10px", fontSize: 12, color: "#0f172a" };

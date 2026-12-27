// pages/AwaitingApproval.jsx — Awaiting Approval (main menu), 2026-11-23
//
// Operator: "Main menu me ek page bana Awaiting Approval ke name se jisme hourly
// sheet jayegi approval ke liye, zone wise — incharge seat slider ka hai toh uske
// pas only seat slider ki, recliner ka hai toh recliner ki."
//
// At every shift end the Hourly Sheet of a line goes to EVERY shift in-charge
// linked to that line (Admin → Users → Assign Lines), so a Seat Slider in-charge
// sees Seat Slider sheets, a Recliner in-charge Recliner ones
// (Phase2/routers/peff_approval.py, GET /api/peff-approval/pending).  Here they
// are listed zone by zone; "Open sheet" shows the Hourly Sheet itself, where the
// in-charge checks it and taps ✓ Approve — that puts their sign in CHECKED BY
// and the saved copy in Historical Data is updated.  admin / plant_head see
// every line, view only.
// 2026-11-25 — Retro check sheets too (the breakdown slip's back side): production
// signs (line leader) and sends it to the line's in-charges; here they open it,
// ✓ Approve (their sign in APPROVED BY) and then Send to Quality
// (/api/bd-retro/pending-incharge).
// 2026-11-26 (operator): "Control board ki jitni bhi sheets hai jinme weekly sign required
// hai unko section incharge ki id pe send kar de Awaiting Approval wale page me aur ... agar
// ek se jyada type ki sheets jati hai approval ke liye toh unko category wise sort kar dena
// tile banakar" — every Control Board sheet with a weekly manager sign comes here when its
// week ends (only if it has entries; Phase2/routers/cb_approval.py, /api/cb-approval/pending)
// for the line's SECTION in-charges; ✓ Approve puts their sign in that week's box.  With more
// than one kind of sheet waiting, the page shows one tile per kind and lists the picked one.
// 2026-11-26 (operator): "Quality incharge wali ids pe bhi Awaiting Approval wale page me sheets
// send karni hai jin bhi sheet pe send to quality button click hoga aur category wise tile banakar
// alag alag kar dena" — for Quality logins (quality in-charge / Quality department; admin views)
// two more tiles: Change Information Note (Submit to Quality → Part B feedback; Send to Quality
// for closing → termination date) and Retro Check · Quality (an in-charge's Send to Quality →
// Quality signs or sends back).  Each opens the sheet itself, where Quality acts as before.
// 2026-11-28 (operator): "Jis bhi sheet pe approval ka button hai uspe reject ka bhi button de de
// and jab user reject kare toh reason input kare … reject hone ke baad us user ke pas wapas chali
// jayegi jahaan se aayi thi fir wo correction karke again approval ke liye send karega".  Every
// Approve has a ✕ Reject with a reason (RejectDialog).  A third tab, "Rejected · to correct", lists
// the sheets sent back: the line leader (Hourly Sheet, weekly sheets) or the production login that
// sent it (Retro check, Change Information Note) opens it, corrects it (that shift / week opens
// again) and sends it again.  Operator (same day): the zone panels are the initiators and never get
// this page — what comes back to them is in the Supervisor wall's Pending Tasks (Rejected tile).
// Here the Rejected tab shows the approvers what they sent back, until it comes again.
import { useCallback, useEffect, useMemo, useState } from "react";
import PageTopbar from "../components/PageTopbar";
import BreakdownSlipPaper from "../components/BreakdownSlipPaper";
import RejectDialog from "../components/RejectDialog";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { SheetDoc, DOCS, ALL, CIN_SHEET, CIN_VARIANTS, useSwct, swctVariants } from "./ControlBoard";
import { TR_INR, trKey } from "../utils/trackSplit";     // 2026-12-23: YWD_SS OTR / INR
import ZoneLineChips from "../components/ZoneLineChips";
import { useZoneLine } from "../utils/zoneLine";

// 2026-11-26 (operator): one ZONE / LINE filter over every list (the lists name them differently)
const anyZone = (r) => r.zone || r.zone_name, anyLine = (r) => r.line_name || r.line;
// 2026-12-03 (operator): SHIFT filter — "A" / "B" of an item, "" when it has none (weekly signs:
// those stay listed under every shift)
const shiftOf = (r) => { const s = String((r && (r.shift || r.shift_name)) || "").trim().toUpperCase().charAt(0);
                         return s === "A" || s === "B" ? s : ""; };
const inShift = (sel) => (r) => !sel || !shiftOf(r) || shiftOf(r) === sel;

// 2026-11-26 (operator): the zone name exactly as the machine master has it (SEAT_SLIDER), not rewritten
const zoneLabel = z => String(z || "—");
const dmy = iso => { const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/); return m ? `${m[3]}-${m[2]}-${m[1]}` : (iso || "—"); };
const dmyhm = iso => { const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/); return m ? `${m[3]}-${m[2]} ${m[4]}:${m[5]}` : "—"; };
const up = s => String(s || "").toUpperCase();
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const dmShort = iso => { const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/); return m ? `${+m[3]} ${MON[+m[2] - 1]}` : "—"; };
const weekText = r => `Week ${r.week} · ${dmShort(r.from)} – ${dmShort(r.to)} ${String(r.to || "").slice(0, 4)}`;

// the categories (tiles): Hourly Sheet, Retro check sheet, then each Control Board sheet
// with a weekly sign, in the Control Board's order.  cb: the Control Board sheet + its variant.
const CB_CATS = [
  { doc: "track-record", label: "Track Record Sheet", color: "#0f766e", icon: "📈", sheet: "track-sheet" },
  // 2026-12-23: the INR sheet of a two-model line (YWD_SS), its own weekly sign
  { doc: "track-record-inr", label: "Track Record Sheet (INR)", color: "#0f766e", icon: "📈", sheet: "track-sheet" },
  { doc: "operator", label: "Operator Visualization", color: "#7c3aed", icon: "👷", sheet: "operator-visual" },
  { doc: "4m", label: "4M Change Control", color: "#b45309", icon: "🔄", sheet: "4m-change" },
  { doc: "defect-std", label: "Defect Recording", color: "#0e7490", icon: "🧾", sheet: "defect-recording" },
  { doc: "defect-rec", label: "Defect Recording - Recliner", color: "#155e75", icon: "🧾", sheet: "defect-recording" },
  { doc: "5s-daily", label: "5S Daily Check", color: "#15803d", icon: "🧹", sheet: "5s-daily" },
  { doc: "swct-monitor", label: "SWCT Monitoring", color: "#4338ca", icon: "⏱", sheet: "std-work-monitor" },
];
const CB_BY_DOC = Object.fromEntries(CB_CATS.map(c => [c.doc, c]));

// One Control Board sheet (live, the line's month) with the week's ✓ Approve / ✕ Reject on top;
// 28-Nov: `fix` = a rejected week (its boxes are open again) with "↻ Send again for approval"
function WeekSheet({ item, canApprove, fix = false, token, onClose, onApproved }) {
  const cat = CB_BY_DOC[item.doc] || {};
  const sheet = ALL.find(s => s.key === cat.sheet);
  // 2026-12-12: zone variants (SWCT Monitoring: Seat Slider / Recliner) — the line's own, when its zone is known
  // 2026-12-24: SWCT Monitoring = the line's SWCT group (Standard Data → SWCT) once loaded
  const swData = useSwct(token);
  const swV = cat.sheet === "std-work-monitor" && item.line_id
    ? (swctVariants(swData, { lineId: item.line_id }) || []).filter(v => v.week === item.doc) : [];
  const variants = swV.length ? swV : (DOCS[cat.sheet] || []).filter(v => v.week === item.doc || (item.doc === "track-record-inr" && v.week === "track-record"))
    .filter(v => !v.match || !anyZone(item) || v.match({ zoneName: anyZone(item), hasLine: true, all: false, isYRASS: /^YRA[\s_-]?SS$/i.test(String(item.line_name || "").trim()) }));
  const n = sheet ? ALL.indexOf(sheet) + 1 : 0;
  const [tick, setTick] = useState(0);
  const [state, setState] = useState({ busy: false, done: !canApprove ? null : false, msg: "", err: "" });
  const [rejecting, setRejecting] = useState(false);
  const [resent, setResent] = useState(false);
  const body = { doc: item.doc, line_id: item.line_id, month: item.month, week: item.week };
  const reject = async (reason) => {
    await api.post("/api/cb-approval/reject", { ...body, reason }, token);
    setRejecting(false);
    setState({ busy: false, done: true, msg: "Rejected — it goes back to the line leader with your reason.", err: "", rejected: true });
    onApproved && onApproved();
  };
  const resend = async () => {
    setState(s => ({ ...s, busy: true, err: "" }));
    try {
      await api.post("/api/cb-approval/resend", body, token);
      setResent(true);
      setState({ busy: false, done: null, msg: "Sent again — the section in-charge(s) have it on Awaiting Approval.", err: "" });
      setTick(x => x + 1);
      onApproved && onApproved();
    } catch (e) {
      setState(s => ({ ...s, busy: false, err: (e && e.message) || "Could not send it again" }));
    }
  };
  // Track Record: the month's Standard Data + MES values, as on the Control Board
  const [tr, setTr] = useState(null);
  useEffect(() => {
    if (item.doc !== "track-record" && item.doc !== "track-record-inr") return undefined;
    let alive = true;
    Promise.all([api.get(`/api/standard-data/track-record?month=${item.month}`, token),
                 api.get(`/api/standard-data/track-record/sheet?line_id=${item.line_id}&month=${item.month}${item.doc === "track-record-inr" ? `&part=${TR_INR}` : ""}`, token)])
      .then(([std, sh]) => { if (alive) setTr({ std: Array.isArray(std) ? std : [], sheet: sh, error: null }); })
      .catch(() => { if (alive) setTr({ std: [], sheet: null, error: "Could not load MES data." }); });
    return () => { alive = false; };
  }, [item.doc, item.line_id, item.month, token]);
  const one = [{ line_id: item.line_id, line_name: item.line_name, zone_name: item.zone }];
  const std = tr && tr.std ? tr.std.find(r => String(r.line_id) === String(item.line_id)) : null;
  // 2026-12-23: a two-model line's sheets are "<line> (OTR)" / "<line> (INR)", each with its own cycle time / target
  const inr = item.doc === "track-record-inr", split = !!(std && Array.isArray(std.split));
  const docData = {
    "line-month": { lines: one, line_id: item.line_id, month: item.month },
    "track-record": {
      lines: one.map(o => (inr
        ? { ...o, line_id: trKey(o.line_id, TR_INR), line_name: `${o.line_name} (INR)`,
            cycle_time: std ? std.cycle_time2 ?? null : null, target: std ? std.target2 ?? null : null,
            cycle_time2: null, target2: null, remark: std ? std.remark2 ?? null : null }
        : split
        ? { ...o, line_name: `${o.line_name} (OTR)`, cycle_time: std.cycle_time ?? null, target: std.target ?? null,
            cycle_time2: null, target2: null, remark: std.remark ?? null }
        : { ...o, cycle_time: std ? std.cycle_time : null, target: std ? std.target : null,
            cycle_time2: std ? std.cycle_time2 ?? null : null, target2: std ? std.target2 ?? null : null })),
      line_id: inr ? trKey(item.line_id, TR_INR) : item.line_id, month: item.month, sheet: tr ? tr.sheet : null, loading: !tr, error: tr ? tr.error : null,
    },
  };
  const pageSel = { line_id: item.line_id, date: `${item.month}-01` };
  const approve = async () => {
    setState(s => ({ ...s, busy: true, err: "" }));
    try {
      await api.post("/api/cb-approval/approve", { doc: item.doc, line_id: item.line_id, month: item.month, week: item.week }, token);
      setState({ busy: false, done: true, msg: "Approved — your sign is in the week's box.", err: "" });
      setTick(x => x + 1);
      onApproved && onApproved();
    } catch (e) {
      setState(s => ({ ...s, busy: false, err: (e && e.message) || "Could not approve" }));
    }
  };
  const fileTag = `${item.line_name} - ${item.month}`;
  return (
    <div style={{ position: "fixed", inset: 0, zIndex: 10040, background: "#fff", display: "flex", flexDirection: "column" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", padding: "8px 12px",
                    borderBottom: "1px solid #e2e8f0", background: "#f8fafc" }}>
        <b style={{ fontSize: 14, color: "#0f172a" }}>{cat.label || item.label} · {item.line_name} · {weekText(item)}</b>
        {state.done === false && <span style={{ fontSize: 12, color: "#64748b" }}>Check the week on the sheet, then tap ✓ Approve or ✕ Reject.</span>}
        {fix && !resent && (
          <span data-rej-note style={{ fontSize: 12.5, color: "#b91c1c", fontWeight: 600 }}>
            Rejected by {up(item.rejected_by) || "—"}{item.rejected_at ? ` · ${dmyhm(item.rejected_at)}` : ""}: {item.reason}
            {item.can_resend ? <span style={{ color: "#64748b", fontWeight: 500 }}> — correct this week's boxes, then send it again.</span> : null}
          </span>
        )}
        {state.msg && <span style={{ fontSize: 12.5, fontWeight: 700, color: state.rejected ? "#b91c1c" : "#15803d" }}>{state.msg}</span>}
        {state.err && <span style={{ fontSize: 12.5, fontWeight: 700, color: "#b91c1c" }}>{state.err}</span>}
        <span style={{ flex: 1 }} />
        {state.done === false && (
          <button onClick={() => setRejecting(true)} disabled={state.busy} data-week-reject style={{
              padding: "8px 14px", borderRadius: 8, fontSize: 13.5, fontWeight: 800, cursor: state.busy ? "wait" : "pointer",
              fontFamily: "inherit", border: "1px solid #b91c1c", background: "#fff", color: "#b91c1c" }}>✕ Reject</button>
        )}
        {state.done === false && (
          <button onClick={approve} disabled={state.busy} style={{
              padding: "8px 16px", borderRadius: 8, fontSize: 13.5, fontWeight: 800, cursor: state.busy ? "wait" : "pointer",
              fontFamily: "inherit", border: "1px solid #15803d", background: "#16a34a", color: "#fff" }}>
            {state.busy ? "Approving…" : `✓ Approve week ${item.week}`}</button>
        )}
        {fix && item.can_resend && !resent && (
          <button onClick={resend} disabled={state.busy} data-week-resend style={{
              padding: "8px 16px", borderRadius: 8, fontSize: 13.5, fontWeight: 800, cursor: state.busy ? "wait" : "pointer",
              fontFamily: "inherit", border: "1px solid #1d4ed8", background: "#2563eb", color: "#fff" }}>
            {state.busy ? "Sending…" : "↻ Send again for approval"}</button>
        )}
        <button onClick={onClose} aria-label="Close" style={{ width: 34, height: 34, borderRadius: 8, border: "1px solid #cbd5e1",
            background: "#fff", fontSize: 16, cursor: "pointer" }}>✕</button>
      </div>
      <div style={{ flex: 1, minHeight: 0, overflow: "auto", padding: 10, background: "#f1f5f9" }}>
        {!sheet || !variants.length ? <div style={{ padding: 20, color: "#b91c1c" }}>This sheet is not available.</div>
          : variants.map(v => (
            <div key={`${v.file}:${v.ops || ""}`} style={{ marginBottom: 12 }}>
              <SheetDoc sheet={variants.length > 1 ? { ...sheet, label: `${sheet.label} — ${v.label}` } : sheet} n={n}
                        variants={[v]} zoneName={item.zone} fileTag={fileTag} token={token} docData={docData}
                        pageSel={pageSel} onDataSelect={() => {}} onClose={() => {}} noClose weekTick={tick} />
            </div>
          ))}
      </div>
      {rejecting && (
        <RejectDialog title={`Reject week ${item.week}`} what={`${cat.label || item.label} · ${item.line_name} · ${weekText(item)}`}
                      onCancel={() => setRejecting(false)} onSubmit={reject} />
      )}
    </div>
  );
}

export default function AwaitingApproval() {
  const { token, user } = useAuth();
  const role = (user && user.role) || "";
  const isQuality = role === "quality_incharge"
    || (role === "department" && String((user && user.departmentSlug) || "").toLowerCase() === "quality");
  const seesQuality = isQuality || role === "admin" || role === "plant_head";
  const [qcin, setQcin] = useState(null);          // 26-Nov: notes sent to Quality
  const [qrt, setQrt] = useState(null);            // 26-Nov: retro checks sent to Quality
  const [cinOpen, setCinOpen] = useState(null);
  const [qrtOpen, setQrtOpen] = useState(null);
  // 2026-12-16 (operator: "rejected wala toh awaiting approval me nahi hona chahiye wo pending task me show karna
  // chahiye"): no Rejected tab here any more — a sheet sent back is in the line's Pending Tasks (Rejected tile).
  // An old ?tab=rejected link opens the Waiting list.
  const SHOW_REJECTED = false;
  const [tab, setTab] = useState("waiting");
  const [rej, setRej] = useState(null);            // 28-Nov: the sheets sent back (all four kinds)
  const [cbFix, setCbFix] = useState(null);
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [tick, setTick] = useState(0);
  const [open, setOpen] = useState(null);          // the sheet shown full-screen
  const [toast, setToast] = useState("");
  const [rt, setRt] = useState(null);              // retro check sheets (bd-retro)
  const [rtOpen, setRtOpen] = useState(null);
  const [cb, setCb] = useState(null);              // 26-Nov: Control Board weekly signs (cb-approval)
  const [cbOpen, setCbOpen] = useState(null);
  const [cat, setCat] = useState("");              // the category tile picked
  const [shiftSel, setShiftSel] = useState("");    // 3-Dec: "" = all shifts

  // a Quality login gets only the sheets sent to Quality (below), not the line lists
  useEffect(() => {
    if (isQuality) return undefined;
    let alive = true;
    api.get("/api/peff-approval/pending?days=7", token)
      .then(r => { if (alive) { setData(r || { waiting: [], approved: [] }); setErr(""); } })
      .catch(e => { if (alive) setErr(/404/.test(String(e && e.message)) ? "Available after the next MES-API restart." : "Could not load the sheets."); });
    return () => { alive = false; };
  }, [token, tick, isQuality]);
  useEffect(() => {
    if (isQuality) return undefined;
    let alive = true;
    api.get("/api/bd-retro/pending-incharge?days=7", token)
      .then(r => { if (alive) setRt(r || { waiting: [], approved: [] }); })
      .catch(() => { if (alive) setRt({ waiting: [], approved: [], unavailable: true }); });
    return () => { alive = false; };
  }, [token, tick, isQuality]);
  useEffect(() => {
    if (isQuality) return undefined;
    let alive = true;
    api.get("/api/cb-approval/pending?days=7", token)
      .then(r => { if (alive) setCb(r || { waiting: [], approved: [] }); })
      .catch(() => { if (alive) setCb({ waiting: [], approved: [], unavailable: true }); });
    return () => { alive = false; };
  }, [token, tick, isQuality]);
  useEffect(() => {
    if (!seesQuality) return undefined;
    let alive = true;
    const d = new Date(Date.now() - 7 * 86400000), p2 = n => String(n).padStart(2, "0");
    const since7 = `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}T${p2(d.getHours())}:${p2(d.getMinutes())}`;
    api.get("/api/control-board/cin?status=all&days=60", token)
      .then(r => { if (alive) setQcin({ ...(r || { items: [] }), since: since7 }); })
      .catch(() => { if (alive) setQcin({ items: [], unavailable: true }); });
    Promise.all([api.get("/api/bd-retro/list?state=quality", token), api.get("/api/bd-retro/list?state=done", token)])
      .then(([w, d]) => { if (alive) setQrt({ waiting: (w && w.rows) || [], done: (d && d.rows) || [], can_sign: !!(w && w.can_sign) }); })
      .catch(() => { if (alive) setQrt({ waiting: [], done: [], unavailable: true }); });
    return () => { alive = false; };
  }, [token, tick, seesQuality]);
  // 2026-11-28: the rejected sheets of every kind (each source on its own: one failing never hides the rest)
  useEffect(() => {
    if (!SHOW_REJECTED) return undefined;                // 2026-12-16: the tab is gone, nothing is fetched
    let alive = true;
    const safe = (p, pick) => p.then(pick).catch(() => []);
    Promise.all([
      safe(api.get("/api/peff-approval/rejected", token), r => (r && r.rejected) || []),
      safe(api.get("/api/cb-approval/rejected", token), r => (r && r.rejected) || []),
      api.get("/api/bd-retro/list?state=production", token)
        .then(r => ({ rows: ((r && r.rows) || []).filter(x => x.retro_status === "returned"), can_fill: !!(r && r.can_fill) }))
        .catch(() => ({ rows: [], can_fill: false })),
      safe(api.get("/api/control-board/cin?status=all&days=60", token), r => ((r && r.items) || []).filter(x => x.rejected)),
    ]).then(([hourly, cbw, retro, cin]) => {
      if (alive) setRej({ hourly, cb: cbw, retro: retro.rows, retroFill: retro.can_fill, cin });
    });
    return () => { alive = false; };
  }, [token, tick]);
  useEffect(() => {                                  // new sheets come in at each shift end
    const t = setInterval(() => setTick(x => x + 1), 60000);
    return () => clearInterval(t);
  }, []);
  // the sheet (iframe) says when it was approved / rejected / sent again → refresh the list
  useEffect(() => {
    const TXT = { "peff-approved": "Approved — your sign is on the sheet and the saved copy is updated.",
                  "peff-rejected": "Rejected — the sheet goes back to the line leader with your reason.",
                  "peff-resent": "Sent again — the in-charges have it on Awaiting Approval." };
    const on = e => {
      if (e.origin !== window.location.origin || !e.data || !TXT[e.data.type]) return;
      setToast(TXT[e.data.type]);
      setTick(x => x + 1);
      setTimeout(() => setToast(""), 5000);
    };
    window.addEventListener("message", on);
    return () => window.removeEventListener("message", on);
  }, []);
  const close = useCallback(() => { setOpen(null); setTick(x => x + 1); }, []);
  useEffect(() => {
    if (!open) return undefined;
    const k = e => { if (e.key === "Escape") close(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [open, close]);

  const isRej = tab === "rejected";
  const rows0 = useMemo(() => (data && !isRej ? (tab === "waiting" ? data.waiting : data.approved) || [] : []), [data, tab, isRej]);
  const rtRows0 = useMemo(() => (rt && !isRej ? (tab === "waiting" ? rt.waiting : rt.approved) || [] : []), [rt, tab, isRej]);
  const cbRows0 = useMemo(() => (cb && !isRej ? (tab === "waiting" ? cb.waiting : cb.approved) || [] : []), [cb, tab, isRej]);
  // Quality: waiting = sent to Quality; approved tab = what Quality answered in the last 7 days
  const since = (qcin && qcin.since) || "9999";
  const cinRows0 = useMemo(() => {
    if (isRej) return [];
    const items = (qcin && qcin.items) || [];
    return tab === "waiting"
      ? items.filter(x => x.status === "QA_PENDING" || x.status === "END_PENDING")
      : items.filter(x => (x.part_b_at && x.part_b_at >= since) || (x.status === "CLOSED" && x.end_at && x.end_at >= since));
  }, [qcin, tab, since, isRej]);
  const rtqRows0 = useMemo(() => {
    if (!qrt || isRej) return [];
    return tab === "waiting" ? qrt.waiting
      : qrt.done.filter(r => String(r.qa_at || "").replace(" ", "T").slice(0, 16) >= since);
  }, [qrt, tab, since, isRej]);
  // 2026-11-28: the Rejected list, one card shape for the four kinds
  const rejItems = useMemo(() => {
    if (!rej) return [];
    const out = [];
    (rej.hourly || []).forEach(r => out.push({
      cat: "hourly", key: `h|${r.line_id}|${r.date}|${r.shift}`, zone: r.zone, line_name: r.line_name, shift: r.shift,
      title: r.line_name, sub: `${dmy(r.date)} · ${r.shift} shift${r.prepared_by ? ` · prepared by ${up(r.prepared_by)}` : ""}`,
      reason: r.reason, by: r.rejected_by, at: r.rejected_at, fix: !!r.can_resend, canOpen: r.can_open !== false,
      go: () => setOpen({ ...r, rejectedView: true }) }));
    (rej.cb || []).forEach(r => {
      const c = CB_BY_DOC[r.doc] || {};
      out.push({ cat: `cb:${r.doc}`, key: `w|${r.doc}|${r.line_id}|${r.month}|${r.week}`, zone: r.zone, line_name: r.line_name,
                 title: r.line_name, sub: `${c.label || r.label} · ${weekText(r)}`, reason: r.reason, by: r.rejected_by,
                 at: r.rejected_at, fix: !!r.can_resend, canOpen: r.can_open !== false, go: () => setCbFix(r) });
    });
    (rej.retro || []).forEach(r => out.push({
      cat: "retro", key: `r|${r.key}`, zone: r.zone, line_name: r.line, shift: r.shift,
      title: `${r.line} · slip #${r.id}`, sub: `${r.machine_no || "—"} · B/D ${dmy(r.bd_start_date || r.slip_date)}`,
      reason: r.return_note, by: r.return_by || "Quality", at: String(r.return_at || "").replace(" ", "T"),
      fix: !!rej.retroFill, go: () => setRtOpen(r) }));
    (rej.cin || []).forEach(x => out.push({
      cat: "cin", key: `c|${x.id}`, zone: x.zone_name, line_name: x.line_name, shift: x.shift,
      title: `${x.line_name} · ${x.no}`, sub: `${x.label}${x.who ? ` · ${x.who}` : ""} · ${x.rejected.stage === "end" ? "closing part" : "Part A"}`,
      reason: x.rejected.reason, by: x.rejected.by, at: x.rejected.at, fix: !isQuality, go: () => setCinOpen(x.id) }));
    return out;
  }, [rej, isQuality]);
  const allRows = useMemo(() => (isRej ? rejItems : [...rows0, ...rtRows0, ...cbRows0, ...cinRows0, ...rtqRows0]),
                          [isRej, rejItems, rows0, rtRows0, cbRows0, cinRows0, rtqRows0]);
  const zf = useZoneLine(allRows, anyZone, anyLine);
  // 2026-12-03: zone / line first, then the shift
  const sf = useMemo(() => { const m = inShift(shiftSel); return r => zf.match(r) && m(r); }, [zf.match, shiftSel]);
  const shiftChips = useMemo(() => {
    const zl = allRows.filter(zf.match);
    return { value: shiftSel, pick: setShiftSel,
             counts: { all: zl.length, A: zl.filter(inShift("A")).length, B: zl.filter(inShift("B")).length,
                       _any: zl.some(r => shiftOf(r)) } };
  }, [allRows, zf.match, shiftSel]);
  const rows = useMemo(() => rows0.filter(sf), [rows0, sf]);
  const rtRows = useMemo(() => rtRows0.filter(sf), [rtRows0, sf]);
  const cbRows = useMemo(() => cbRows0.filter(sf), [cbRows0, sf]);
  const cinRows = useMemo(() => cinRows0.filter(sf), [cinRows0, sf]);
  const rtqRows = useMemo(() => rtqRows0.filter(sf), [rtqRows0, sf]);
  const zones = useMemo(() => {
    const m = new Map();
    rows.forEach(r => { if (!m.has(r.zone)) m.set(r.zone, []); m.get(r.zone).push(r); });
    return [...m.entries()];
  }, [rows]);
  const qWait = ((qcin && qcin.items) || []).filter(x => x.status === "QA_PENDING" || x.status === "END_PENDING").length
    + (qrt ? qrt.waiting.length : 0);
  const qDone = tab === "waiting" ? null : cinRows0.length + rtqRows0.length;
  const nWait = (data ? (data.waiting || []).length : 0) + (rt ? (rt.waiting || []).length : 0) + (cb ? (cb.waiting || []).length : 0) + qWait;
  const nDone = (data ? (data.approved || []).length : 0) + (rt ? (rt.approved || []).length : 0) + (cb ? (cb.approved || []).length : 0)
    + (qDone == null ? 0 : qDone);
  const viewOnly = data && !data.can_approve && !(cb && cb.can_approve) && !isQuality;
  // 2026-11-26: one tile per kind of sheet when more than one kind is listed
  const cats = useMemo(() => {
    const out = [];
    if (rows.length) out.push({ key: "hourly", label: "Hourly Sheet", color: "#1d4ed8", icon: "🕐", count: rows.length });
    if (rtRows.length) out.push({ key: "retro", label: "Retro Check Sheet", color: "#db2777", icon: "🔧", count: rtRows.length });
    CB_CATS.forEach(c => {
      const k = cbRows.filter(r => r.doc === c.doc).length;
      if (k) out.push({ key: `cb:${c.doc}`, label: c.label, color: c.color, icon: c.icon, count: k });
    });
    if (cinRows.length) out.push({ key: "cin-q", label: "Change Information Note", color: "#a21caf", icon: "📝", count: cinRows.length });
    if (rtqRows.length) out.push({ key: "retro-q", label: "Retro Check · Quality", color: "#be185d", icon: "🔏", count: rtqRows.length });
    return out;
  }, [rows, rtRows, cbRows, cinRows, rtqRows]);
  // 2026-11-28: Rejected tab — its own tiles (same look) and cards
  const REJ_CATS = useMemo(() => [
    { key: "hourly", label: "Hourly Sheet", color: "#1d4ed8", icon: "🕐" },
    { key: "retro", label: "Retro Check Sheet", color: "#db2777", icon: "🔧" },
    ...CB_CATS.map(c => ({ key: `cb:${c.doc}`, label: c.label, color: c.color, icon: c.icon })),
    { key: "cin", label: "Change Information Note", color: "#a21caf", icon: "📝" },
  ], []);
  const rejShown0 = useMemo(() => rejItems.filter(sf), [rejItems, sf]);
  const rejCats = useMemo(() => REJ_CATS.map(c => ({ ...c, count: rejShown0.filter(x => x.cat === c.key).length }))
                                         .filter(c => c.count), [REJ_CATS, rejShown0]);
  const nRej = rejItems.length;
  const curCat = (isRej ? rejCats : cats).some(c => c.key === cat) ? cat : ((isRej ? rejCats : cats)[0] ? (isRej ? rejCats : cats)[0].key : "");
  const showCat = k => cats.length <= 1 || curCat === k;
  const rejShown = useMemo(() => rejShown0.filter(x => rejCats.length <= 1 || x.cat === curCat), [rejShown0, rejCats, curCat]);
  const cbShown = useMemo(() => {
    const list = cbRows.filter(r => cats.length <= 1 || `cb:${r.doc}` === curCat);
    const m = new Map();
    list.forEach(r => { if (!m.has(r.zone)) m.set(r.zone, []); m.get(r.zone).push(r); });
    return [...m.entries()];
  }, [cbRows, cats, curCat]);

  const pill = (id, label) => (
    <button onClick={() => setTab(id)} style={{
      padding: "7px 14px", borderRadius: 999, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
      border: `1px solid ${tab === id ? "#1d4ed8" : "#cbd5e1"}`, background: tab === id ? "#eff6ff" : "#fff",
      color: tab === id ? "#1d4ed8" : "#475569" }}>{label}</button>);

  return (
    <div style={{ minHeight: "100vh", background: "#f1f5f9" }}>
      <PageTopbar leading="Awaiting" accent="Approval" />
      <div style={{ maxWidth: 1100, margin: "0 auto", padding: "16px 16px 40px", boxSizing: "border-box" }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {pill("waiting", `Waiting (${nWait})`)}
          {pill("approved", `Approved · last 7 days (${nDone})`)}
          {SHOW_REJECTED && pill("rejected", `Rejected · to correct (${nRej})`)}
          <span style={{ flex: 1 }} />
          <span style={{ fontSize: 12.5, color: "#64748b" }}>
            {isRej ? "Sheets sent back with a reason. The line corrects them (Pending Tasks on the Supervisor wall) and sends them again." :
             viewOnly ? "View only: a shift / section in-charge of the line approves." :
              isQuality ? "Sheets sent to Quality arrive here: Change Information Notes (feedback / closing) and Retro check sheets. Open one and act on the sheet."
              : "Hourly Sheets (shift end), Retro check sheets and the Control Board sheets' weekly sign (week end) of your lines arrive here. Open one, check it and tap ✓ Approve."}
          </span>
        </div>
        {toast && <div style={{ marginTop: 12, padding: "9px 12px", borderRadius: 8, background: "#ecfdf5",
                                border: "1px solid #86efac", color: "#166534", fontSize: 13, fontWeight: 600 }}>{toast}</div>}
        {err && <div style={{ marginTop: 14, color: "#b91c1c", fontSize: 14 }}>{err}</div>}
        {!data && !err && !isQuality && !isRej && <div style={{ marginTop: 14, color: "#64748b", fontSize: 14 }}>Loading…</div>}
        {isRej && !rej && <div style={{ marginTop: 14, color: "#64748b", fontSize: 14 }}>Loading…</div>}
        {isRej && rej && !rejShown0.length && (
          <div style={{ marginTop: 18, padding: "28px 16px", textAlign: "center", color: "#64748b", fontSize: 14,
                        background: "#fff", border: "1px dashed #cbd5e1", borderRadius: 10 }}>Nothing rejected.</div>)}
        {!isRej && data && data.scope === "none" && (!cb || cb.scope === "none") && !seesQuality && (
          <div style={{ marginTop: 18, color: "#64748b", fontSize: 14 }}>
            No lines are linked to your login (Admin → Users → Assign Lines).</div>)}
        {!isRej && (data || isQuality) && (isQuality || data.scope !== "none" || (cb && cb.scope !== "none") || seesQuality) && !rows.length && !rtRows.length && !cbRows.length
          && !cinRows.length && !rtqRows.length && (
          <div style={{ marginTop: 18, padding: "28px 16px", textAlign: "center", color: "#64748b", fontSize: 14,
                        background: "#fff", border: "1px dashed #cbd5e1", borderRadius: 10 }}>
            {tab === "waiting" ? "Nothing waiting for approval." : "Nothing approved in the last 7 days."}</div>)}
        <ZoneLineChips f={zf} style={{ marginTop: 14 }} slide shift={shiftChips.counts._any ? shiftChips : null} />
        {isRej && rejCats.length > 1 && (
          <div style={{ marginTop: 16, display: "grid", gap: 10, gridTemplateColumns: "repeat(auto-fill, minmax(170px, 1fr))" }}>
            {rejCats.map(c => {
              const on = curCat === c.key;
              return (
                <button key={c.key} onClick={() => setCat(c.key)} aria-pressed={on} data-rej-tile={c.key} style={{
                    display: "flex", alignItems: "center", gap: 10, padding: "12px 12px", borderRadius: 12, textAlign: "left",
                    cursor: "pointer", fontFamily: "inherit", background: on ? "#fff" : "#f8fafc",
                    border: `1.5px solid ${on ? c.color : "#e2e8f0"}`, borderLeft: `5px solid ${c.color}`,
                    boxShadow: on ? "0 4px 14px rgba(15,23,42,.10)" : "0 1px 2px rgba(15,23,42,.04)" }}>
                  <span aria-hidden="true" style={{ fontSize: 20 }}>{c.icon}</span>
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span style={{ display: "block", fontSize: 13, fontWeight: 800, color: "#0f172a", lineHeight: 1.2 }}>{c.label}</span>
                    <span style={{ display: "block", fontSize: 11.5, color: "#64748b", marginTop: 2 }}>rejected</span>
                  </span>
                  <span style={{ fontSize: 22, fontWeight: 800, color: c.color }}>{c.count}</span>
                </button>
              );
            })}
          </div>
        )}
        {isRej && rejShown.length > 0 && (
          <div style={{ marginTop: 18, display: "grid", gap: 8 }}>
            {rejShown.map(x => {
              const c = REJ_CATS.find(k => k.key === x.cat) || { color: "#b91c1c", label: "" };
              return (
                <div key={x.key} data-rej-card={x.cat} style={{
                    display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", padding: "11px 14px",
                    background: "#fff", border: "1px solid #fecaca", borderLeft: `4px solid ${c.color}`, borderRadius: 10,
                    boxShadow: "0 1px 2px rgba(15,23,42,.04)" }}>
                  <div style={{ minWidth: 170 }}>
                    <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{x.title}</div>
                    <div style={{ fontSize: 12.5, color: "#475569" }}>{c.label}{x.sub ? ` · ${x.sub}` : ""}</div>
                  </div>
                  <div style={{ fontSize: 12.5, color: "#475569", flex: 1, minWidth: 200 }}>
                    <div>Rejected by <b style={{ color: "#b91c1c" }}>{up(x.by) || "—"}</b>{x.at ? ` · ${dmyhm(x.at)}` : ""}</div>
                    <div data-rej-reason style={{ color: "#b91c1c", fontWeight: 600, overflowWrap: "anywhere" }}>Reason: {x.reason || "—"}</div>
                  </div>
                  {x.canOpen === false ? (
                    // a leader login without this line (Assign Lines): it is corrected on the line's panel
                    <span style={{ fontSize: 12.5, fontWeight: 700, color: "#475569", maxWidth: 220 }}>
                      Correct it on the line's panel, then send it again from there</span>
                  ) : (
                  <button onClick={x.go} style={{
                      padding: "8px 14px", borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                      border: `1px solid ${x.fix ? "#1d4ed8" : "#cbd5e1"}`, background: x.fix ? "#2563eb" : "#fff",
                      color: x.fix ? "#fff" : "#1e293b" }}>
                    {x.fix ? "Open & correct" : "Open sheet"}
                  </button>)}
                </div>
              );
            })}
          </div>
        )}
        {!isRej && cats.length > 1 && (
          <div style={{ marginTop: 16, display: "grid", gap: 10, gridTemplateColumns: "repeat(auto-fill, minmax(170px, 1fr))" }}>
            {cats.map(c => {
              const on = curCat === c.key;
              return (
                <button key={c.key} onClick={() => setCat(c.key)} aria-pressed={on} style={{
                    display: "flex", alignItems: "center", gap: 10, padding: "12px 12px", borderRadius: 12, textAlign: "left",
                    cursor: "pointer", fontFamily: "inherit", background: on ? "#fff" : "#f8fafc",
                    border: `1.5px solid ${on ? c.color : "#e2e8f0"}`, borderLeft: `5px solid ${c.color}`,
                    boxShadow: on ? "0 4px 14px rgba(15,23,42,.10)" : "0 1px 2px rgba(15,23,42,.04)" }}>
                  <span aria-hidden="true" style={{ fontSize: 20 }}>{c.icon}</span>
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span style={{ display: "block", fontSize: 13, fontWeight: 800, color: "#0f172a", lineHeight: 1.2 }}>{c.label}</span>
                    <span style={{ display: "block", fontSize: 11.5, color: "#64748b", marginTop: 2 }}>
                      {tab === "waiting" ? "waiting" : "approved"}</span>
                  </span>
                  <span style={{ fontSize: 22, fontWeight: 800, color: c.color }}>{c.count}</span>
                </button>
              );
            })}
          </div>
        )}
        {showCat("hourly") && zones.map(([z, list]) => (
          <section key={z} style={{ marginTop: 18 }}>
            <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 8 }}>
              <span style={{ width: 4, height: 16, borderRadius: 2, background: "#1d4ed8", alignSelf: "center" }} />
              <span style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", letterSpacing: ".02em" }}>{zoneLabel(z)}</span>
              <span style={{ fontSize: 12.5, color: "#64748b" }}>{list.length} sheet{list.length === 1 ? "" : "s"}</span>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {list.map(r => (
                <div key={`${r.line_id}|${r.date}|${r.shift}`} style={{
                    display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", padding: "11px 14px",
                    background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10, boxShadow: "0 1px 2px rgba(15,23,42,.04)" }}>
                  <div style={{ minWidth: 130 }}>
                    <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{r.line_name}</div>
                    <div style={{ fontSize: 12.5, color: "#475569" }}>{dmy(r.date)} · {r.shift} shift</div>
                  </div>
                  <div style={{ fontSize: 12.5, color: "#475569", minWidth: 150 }}>
                    <div>Prepared by <b style={{ color: "#0f172a" }}>{r.prepared_by ? up(r.prepared_by) : "—"}</b></div>
                    <div>Sent {dmyhm(r.sent_at)}</div>
                  </div>
                  <div style={{ fontSize: 12.5, color: "#475569", flex: 1, minWidth: 160 }}>
                    {tab === "waiting"
                      ? <>To <b style={{ color: "#0f172a" }}>{(r.incharges || []).map(up).join(", ") || "— (no shift in-charge linked)"}</b></>
                      : <>Approved by <b style={{ color: "#15803d" }}>{up(r.approved_by)}</b> · {dmyhm(r.approved_at)}</>}
                  </div>
                  <button onClick={() => setOpen(r)} style={{
                      padding: "8px 14px", borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                      border: `1px solid ${tab === "waiting" && r.can_approve ? "#15803d" : "#cbd5e1"}`,
                      background: tab === "waiting" && r.can_approve ? "#16a34a" : "#fff",
                      color: tab === "waiting" && r.can_approve ? "#fff" : "#1e293b" }}>
                    {tab === "waiting" && r.can_approve ? "Open & approve" : "Open sheet"}
                  </button>
                </div>
              ))}
            </div>
          </section>
        ))}
        {showCat("retro") && rtRows.length > 0 && (
          <section style={{ marginTop: 22 }}>
            <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 8 }}>
              <span style={{ width: 4, height: 16, borderRadius: 2, background: "#db2777", alignSelf: "center" }} />
              <span style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", letterSpacing: ".02em" }}>Retro check sheets</span>
              <span style={{ fontSize: 12.5, color: "#64748b" }}>{rtRows.length} sheet{rtRows.length === 1 ? "" : "s"} · back side of the breakdown slip</span>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {rtRows.map(r => {
                const act = tab === "waiting" && (r.can_approve || r.can_send_quality);
                return (
                  <div key={r.key} style={{
                      display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", padding: "11px 14px",
                      background: "#fff", border: "1px solid #e2e8f0", borderLeft: "4px solid #db2777", borderRadius: 10,
                      boxShadow: "0 1px 2px rgba(15,23,42,.04)" }}>
                    <div style={{ minWidth: 150 }}>
                      <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{r.line} <span style={{ color: "#64748b", fontWeight: 600, fontSize: 13 }}>· slip #{r.id}</span></div>
                      <div style={{ fontSize: 12.5, color: "#475569" }}>{r.machine_no || "—"} · B/D {dmy(r.slip_date)}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", minWidth: 150 }}>
                      <div>Sent by <b style={{ color: "#0f172a" }}>{r.sent_by ? up(r.sent_by) : "—"}</b></div>
                      <div>{r.sent_at ? `Sent ${dmyhm(r.sent_at)}` : ""}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", flex: 1, minWidth: 160 }}>
                      {r.retro_status === "incharge"
                        ? <>To <b style={{ color: "#0f172a" }}>{(r.incharges || []).map(up).join(", ") || "—"}</b> · <b style={{ color: "#6d28d9" }}>to approve</b></>
                        : <>Approved by <b style={{ color: "#15803d" }}>{up(r.approved_by)}</b> · {dmyhm(r.approved_at)}
                            {r.retro_status === "approved" ? <> · <b style={{ color: "#0f766e" }}>send to Quality</b></> : " · with Quality"}</>}
                    </div>
                    <button onClick={() => setRtOpen(r)} style={{
                        padding: "8px 14px", borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                        border: `1px solid ${act ? (r.can_approve ? "#15803d" : "#1d4ed8") : "#cbd5e1"}`,
                        background: act ? (r.can_approve ? "#16a34a" : "#2563eb") : "#fff", color: act ? "#fff" : "#1e293b" }}>
                      {tab === "waiting" && r.can_approve ? "Open & approve" : tab === "waiting" && r.can_send_quality ? "Open & send to Quality" : "Open sheet"}
                    </button>
                  </div>
                );
              })}
            </div>
          </section>
        )}
        {cbShown.map(([z, list]) => (
          <section key={`cb:${z}`} style={{ marginTop: 18 }}>
            <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 8 }}>
              <span style={{ width: 4, height: 16, borderRadius: 2, background: "#0f766e", alignSelf: "center" }} />
              <span style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", letterSpacing: ".02em" }}>{zoneLabel(z)}</span>
              <span style={{ fontSize: 12.5, color: "#64748b" }}>{list.length} sheet{list.length === 1 ? "" : "s"} · weekly sign</span>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {list.map(r => {
                const c = CB_BY_DOC[r.doc] || { color: "#0f766e", label: r.label };
                const act = tab === "waiting" && r.can_approve;
                return (
                  <div key={`${r.doc}|${r.line_id}|${r.month}|${r.week}`} style={{
                      display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", padding: "11px 14px",
                      background: "#fff", border: "1px solid #e2e8f0", borderLeft: `4px solid ${c.color}`, borderRadius: 10,
                      boxShadow: "0 1px 2px rgba(15,23,42,.04)" }}>
                    <div style={{ minWidth: 150 }}>
                      <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{r.line_name}</div>
                      <div style={{ fontSize: 12.5, color: "#475569" }}>{c.label}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", minWidth: 170 }}>
                      <div><b style={{ color: "#0f172a" }}>{weekText(r)}</b></div>
                      <div>Sent {dmyhm(r.sent_at)}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", flex: 1, minWidth: 160 }}>
                      {tab === "waiting"
                        ? <>To <b style={{ color: "#0f172a" }}>{(r.incharges || []).map(up).join(", ") || "— (no section in-charge linked)"}</b></>
                        : <>Approved by <b style={{ color: "#15803d" }}>{up(r.approved_by)}</b> · {dmyhm(r.approved_at)}</>}
                    </div>
                    <button onClick={() => setCbOpen(r)} style={{
                        padding: "8px 14px", borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                        border: `1px solid ${act ? "#15803d" : "#cbd5e1"}`, background: act ? "#16a34a" : "#fff",
                        color: act ? "#fff" : "#1e293b" }}>
                      {act ? "Open & approve" : "Open sheet"}
                    </button>
                  </div>
                );
              })}
            </div>
          </section>
        ))}
        {showCat("cin-q") && cinRows.length > 0 && (
          <section style={{ marginTop: 18 }}>
            <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 8 }}>
              <span style={{ width: 4, height: 16, borderRadius: 2, background: "#a21caf", alignSelf: "center" }} />
              <span style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", letterSpacing: ".02em" }}>Change Information Note</span>
              <span style={{ fontSize: 12.5, color: "#64748b" }}>{cinRows.length} note{cinRows.length === 1 ? "" : "s"} · sent to Quality</span>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {cinRows.map(x => {
                const act = tab === "waiting" && !!(qcin && qcin.can_b);
                const closing = x.status === "END_PENDING";
                return (
                  <div key={`cin:${x.id}`} style={{
                      display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", padding: "11px 14px",
                      background: "#fff", border: "1px solid #e2e8f0", borderLeft: "4px solid #a21caf", borderRadius: 10,
                      boxShadow: "0 1px 2px rgba(15,23,42,.04)" }}>
                    <div style={{ minWidth: 150 }}>
                      <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{x.line_name} <span style={{ color: "#64748b", fontWeight: 600, fontSize: 13 }}>· {x.no}</span></div>
                      <div style={{ fontSize: 12.5, color: "#475569" }}>{x.label}{x.who ? ` · ${x.who}` : ""}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", minWidth: 170 }}>
                      <div>{closing ? <>Sent for closing by <b style={{ color: "#0f172a" }}>{up(x.end_by) || "—"}</b></>
                                    : <>Submitted by <b style={{ color: "#0f172a" }}>{up(x.part_a_by) || "—"}</b></>}</div>
                      <div>{closing ? (x.end_at ? `Sent ${dmyhm(x.end_at)}` : "") : (x.part_a_at ? `Sent ${dmyhm(x.part_a_at)}` : "")}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", flex: 1, minWidth: 160 }}>
                      {tab === "waiting"
                        ? <b style={{ color: closing ? "#0f766e" : "#6d28d9" }}>{closing ? "Write the comments, then Approve & Close" : "Check Part B, then ✓ Approve"}</b>
                        : <>{x.status_text}{x.part_b_by ? <> · Approved by <b style={{ color: "#15803d" }}>{up(x.part_b_by)}</b></> : null}</>}
                    </div>
                    <button onClick={() => setCinOpen(x.id)} style={{
                        padding: "8px 14px", borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                        border: `1px solid ${act ? "#15803d" : "#cbd5e1"}`, background: act ? "#16a34a" : "#fff", color: act ? "#fff" : "#1e293b" }}>
                      {act ? (closing ? "Open & close" : "Open & approve") : "Open note"}
                    </button>
                  </div>
                );
              })}
            </div>
          </section>
        )}
        {showCat("retro-q") && rtqRows.length > 0 && (
          <section style={{ marginTop: 18 }}>
            <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 8 }}>
              <span style={{ width: 4, height: 16, borderRadius: 2, background: "#be185d", alignSelf: "center" }} />
              <span style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", letterSpacing: ".02em" }}>Retro check sheets · Quality</span>
              <span style={{ fontSize: 12.5, color: "#64748b" }}>{rtqRows.length} sheet{rtqRows.length === 1 ? "" : "s"} · back side of the breakdown slip</span>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {rtqRows.map(r => {
                const act = tab === "waiting" && !!(qrt && qrt.can_sign);
                return (
                  <div key={`rq:${r.key}`} style={{
                      display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", padding: "11px 14px",
                      background: "#fff", border: "1px solid #e2e8f0", borderLeft: "4px solid #be185d", borderRadius: 10,
                      boxShadow: "0 1px 2px rgba(15,23,42,.04)" }}>
                    <div style={{ minWidth: 150 }}>
                      <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{r.line} <span style={{ color: "#64748b", fontWeight: 600, fontSize: 13 }}>· slip #{r.id}</span></div>
                      <div style={{ fontSize: 12.5, color: "#475569" }}>{r.machine_no || "—"} · B/D {dmy(r.bd_start_date || r.slip_date)}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", minWidth: 150 }}>
                      <div>Filled by <b style={{ color: "#0f172a" }}>{r.prod_by ? up(r.prod_by) : "—"}</b></div>
                      <div>{r.updated_at ? `Updated ${dmyhm(String(r.updated_at).replace(" ", "T"))}` : ""}</div>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#475569", flex: 1, minWidth: 160 }}>
                      {tab === "waiting" ? <b style={{ color: "#be185d" }}>Quality sign needed</b>
                        : <>Signed by <b style={{ color: "#15803d" }}>{up(r.qa_name)}</b> · {dmyhm(String(r.qa_at || "").replace(" ", "T"))}</>}
                    </div>
                    <button onClick={() => setQrtOpen(r)} style={{
                        padding: "8px 14px", borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                        border: `1px solid ${act ? "#15803d" : "#cbd5e1"}`, background: act ? "#16a34a" : "#fff", color: act ? "#fff" : "#1e293b" }}>
                      {act ? "Open & sign" : "Open sheet"}
                    </button>
                  </div>
                );
              })}
            </div>
          </section>
        )}
      </div>
      {qrtOpen && (
        <BreakdownSlipPaper row={qrtOpen} showRetro retroEdit startSide="back"
                            onRetroChange={() => setTick(x => x + 1)}
                            onClose={() => { setQrtOpen(null); setTick(x => x + 1); }} />
      )}
      {cinOpen && (
        <div role="dialog" aria-label="Change Information Note"
             style={{ position: "fixed", inset: 0, zIndex: 10500, background: "rgba(15,23,42,.55)",
                      backdropFilter: "blur(2px)", overflowY: "auto",
                      padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 16px) 12px 16px" }}>
          <div style={{ maxWidth: 1180, margin: "0 auto" }}>
            <SheetDoc key={cinOpen} sheet={CIN_SHEET} n={0} variants={CIN_VARIANTS} token={token} cinId={Number(cinOpen)}
                      onClose={() => { setCinOpen(null); setTick(x => x + 1); }}
                      onCinSaved={(r) => {
                        setTick(x => x + 1);
                        // 2026-11-26 (operator): "approve karte hi wapas chala jaye" — once approved
                        // (back to production) or closed, the note leaves this list and the pop-up closes
                        if (tab === "waiting" && r && (r.status === "OPEN" || r.status === "CLOSED" || r.status === "A_PENDING")) {
                          setTimeout(() => setCinOpen(null), 1500);
                        }
                        // 28-Nov: a rejected note sent to Quality again leaves the Rejected list
                        if (tab === "rejected" && r && (r.status === "QA_PENDING" || r.status === "END_PENDING")) {
                          setTimeout(() => setCinOpen(null), 1500);
                        }
                      }} />
          </div>
        </div>
      )}
      {cbOpen && (
        <WeekSheet item={cbOpen} canApprove={tab === "waiting" && !!cbOpen.can_approve} token={token}
                   onApproved={() => setTick(x => x + 1)}
                   onClose={() => { setCbOpen(null); setTick(x => x + 1); }} />
      )}
      {cbFix && (
        <WeekSheet item={cbFix} canApprove={false} fix token={token}
                   onApproved={() => setTick(x => x + 1)}
                   onClose={() => { setCbFix(null); setTick(x => x + 1); }} />
      )}
      {rtOpen && (
        <BreakdownSlipPaper row={rtOpen} showRetro retroEdit startSide="back"
                            onRetroChange={() => setTick(x => x + 1)}
                            onClose={() => { setRtOpen(null); setTick(x => x + 1); }} />
      )}
      {open && (
        <div style={{ position: "fixed", inset: 0, zIndex: 10040, background: "#fff", display: "flex", flexDirection: "column" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 12px", borderBottom: "1px solid #e2e8f0",
                        background: "#f8fafc" }}>
            <b style={{ fontSize: 14, color: "#0f172a" }}>Hourly Sheet · {open.line_name} · {dmy(open.date)} · {open.shift} shift</b>
            <span style={{ fontSize: 12, color: "#64748b" }}>
              {tab === "waiting" && open.can_approve ? "Check the sheet, then tap ✓ Approve or ✕ Reject (beside CHECKED BY; on a phone, at the bottom)."
                : open.rejectedView ? <span style={{ color: "#b91c1c", fontWeight: 600 }}>Rejected: {open.reason}
                    {open.can_resend ? <span style={{ color: "#64748b", fontWeight: 500 }}> — correct the typed entries, then tap ↻ Send again (beside CHECKED BY).</span> : null}</span>
                : ""}</span>
            <span style={{ flex: 1 }} />
            <button onClick={close} aria-label="Close" style={{ width: 34, height: 34, borderRadius: 8, border: "1px solid #cbd5e1",
                background: "#fff", fontSize: 16, cursor: "pointer" }}>✕</button>
          </div>
          <iframe title="Hourly Sheet" style={{ flex: 1, width: "100%", border: "none", minHeight: 0 }}
                  src={`/peff-sheet.html?line_id=${open.line_id}&date=${open.date}&shift=${open.shift}`} />
        </div>
      )}
    </div>
  );
}

/*
 * Historical → Old Breakdown Slip (22-Dec-2026).  Operator: "9965 pr jo website chl rh h usme maintenace document me
 * histroic data me ek old breakdown slip ke name se format add kiya h view ke liye tu usko same apne vala me add kr le
 * ... ye bs dekne ke liye use hoga baki sb phle jesa chlega or retro same rhegga".
 *
 * The same as Maintenance_DX (9965) Maintenance Document → Historical Data → "Old Breakdown Slip Format"
 * (pages/breakdown/OldSlipSheet.jsx there): the filled (closed) Maintenance slips — manual + auto maintenance + auto
 * tool room — newest first, each shown on the old paper Breakdown Slip (FORMAT NO. TBDI/MAINT./F/001, REV. 00,
 * 20/03/2024).  VIEW ONLY: no edit; Breakdown History and its slip / retro view are unchanged.
 * 22-Dec 10:50 (operator "Old slip me PDF download button bhi de de"): ⬇ PDF = this paper as drawn (utils/cbPdf.js
 * snapshot, as the Control Board sheets); data-export, so the LAN app hides it.
 * 22-Dec (operator "old me retro vala button bhi add kr de ... jse new me dekte h"): Retro button in the top bar = this
 * slip's retro check (/api/bd-retro/one, RetroSheet), read only as in Historical → Breakdown History.
 * Data: /api/breakdown-history (stage=closed) + /api/breakdown-history/slip (maintenance_db, read only).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import DateInput from "./DateInput";
import { fmtDate } from "../utils/dateFmt";
import { savePdfPages } from "../utils/cbPdf";
import RetroSheet from "./RetroSheet";
import { RT_LABEL } from "./BreakdownSlipPaper";
import ZoneSelect from "./ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const OLD_SRC = { MANUAL: "Manual", "AUTO-MAINT": "Auto · Maint", "AUTO-TOOLROOM": "Auto · Toolroom" };
const txt = (v) => (v == null ? "" : String(v).trim());
const nameOf = (v) => (v && typeof v === "object" ? v.name || "" : v || "");

/* MES slip (/api/breakdown-history/slip) -> the boxes of the old format; the one place that maps them */
function oldSlipFields(s, row) {
  const rel = txt(s.problem_related_to || (row?.dept === "Toolroom" ? "tool_room" : "")).toLowerCase();
  const mins = s.mc_down_time_minutes ?? row?.down_min;
  return {
    machine_name: txt(s.machine_name || row?.machine_name),
    machine_no: txt(s.machine_no || row?.machine_no),
    date: fmtDate(s.slip_date || row?.date),
    line_area: txt(s.line || row?.line),
    shift: txt(s.shift || row?.shift),
    line_leader: txt(s.line_leader_name),
    tool_no: txt(s.tool_jig_no),
    model_no: txt(s.model_no),
    operator: txt(s.machine_operator_name),
    category: txt(s.category).toUpperCase(),
    start_time: txt(s.bd_start_time),
    received_time: txt(s.bd_received_time),
    ok_time: txt(s.bd_ok_time),
    start_date: fmtDate(s.bd_start_date),
    end_date: fmtDate(s.bd_end_date),
    down_min: mins === "" || mins == null || isNaN(Number(mins)) ? txt(mins) : String(Math.round(Number(mins))),
    problem_production: txt(s.problem_reported_by_production || row?.problem),
    related: rel === "maintenance" || rel === "tool_room" ? rel : "",
    problem_maintenance: txt(s.problem_observed_by_maintenance),
    action: txt(s.action_taken_on_problem),
    spares: txt(s.spares_used),
    attended_by: txt(s.bd_attended_by),
    prepared_by: txt(s.prepared_by_name || nameOf(s.prepared_by)),
    received_by: txt(s.received_by_name || nameOf(s.received_by)),
    leader_operator: txt(s.line_leader_operator_name || nameOf(s.line_leader_operator)),
    quality: txt(s.quality_engineer_name || nameOf(s.quality_engineer)),
  };
}

const CATS = [
  ["A", "MACHINE OR LINE HAS STOPPED AND PRODUCTION LOSS DIRECTLY"],
  ["B", "MACHINE RUNNING WITH PRODUCTION LOSS ( PRODUCTION EFFECTED )"],
  ["C", "WORK DONE WHEN MACHINE IDEAL I.E - DURING LUNCH & AFTER SHIFT END TIME."],
];
const PAPER_W = 816;   // .osl-paper min-width + padding

export function OldSlipSheet({ row, onClose }) {
  const { token } = useAuth();
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    api.get(`/api/breakdown-history/slip?src=${encodeURIComponent(row.src)}&id=${row.id}&view=oldslip`, token)
      .then(setS).catch((e) => setErr(e?.message || "Could not load the slip"));
  }, [row.src, row.id, token]);
  // the back side: the retro check, read only (same data + sheet as the new slip view)
  const [side, setSide] = useState("slip");
  const [rt, setRt] = useState(null);
  const [rtErr, setRtErr] = useState("");
  useEffect(() => {
    api.get(`/api/bd-retro/one?src=${encodeURIComponent(row.src)}&id=${row.id}&view=oldslip`, token)
      .then(setRt).catch((e) => setRtErr(e?.message || "Could not load the retro check"));
  }, [row.src, row.id, token]);
  const rtStatus = rt?.retro?.status || "pending";
  const fmtTs = (v) => (v ? fmtDate(String(v).slice(0, 10)) + " " + String(v).slice(11, 16) : "");
  const onRetro = side === "retro";
  // Narrow screens: the paper is shrunk to fit ("Fit"); "100%" shows it full size with side scroll.
  const scrollRef = useRef(null);
  const [fit, setFit] = useState(true);
  const [zoom, setZoom] = useState(1);
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return undefined;
    const upd = () => setZoom(Math.min(1, el.clientWidth / PAPER_W));
    upd();
    const ro = new ResizeObserver(upd);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const narrow = zoom < 1;
  const paperRef = useRef(null);
  const [pdfBusy, setPdfBusy] = useState(false);
  const [pdfMsg, setPdfMsg] = useState(null);           // { ok, text }
  // 22-Dec (operator "only slip download ho rahi hai retro sheet download nahi ho rahi dono ek sath honi chahiye"):
  // page 1 = this slip, page 2 = its retro check when one is saved (as the Breakdown History PDF), both 297 mm wide
  const rtPdfRef = useRef(null);
  const rtSaved = !!(rt && rt.closed && rt.retro && rt.retro.status);
  const getPdf = async () => {
    if (!paperRef.current || pdfBusy) return;
    setPdfBusy(true); setPdfMsg(null);
    // the retro check must be loaded (and its sign pictures in) before it is drawn
    for (let i = 0; i < 40 && !rt && !rtErr; i++) await new Promise((r) => setTimeout(r, 150));
    for (let i = 0; i < 40 && rtPdfRef.current && rtPdfRef.current.querySelector(".rt-signv:empty"); i++)
      await new Promise((r) => setTimeout(r, 150));
    const node = paperRef.current.cloneNode(true);
    node.removeAttribute("style");                        // drop the phone "Fit" zoom: the PDF is always full size
    const page = (css, inner) => `<!doctype html><html><head><meta charset="utf-8"><style>${css}
      body { margin:0; background:#fff; } .sheet { width:1040px; box-sizing:border-box; }</style></head>
      <body><div class="sheet">${inner}</div></body></html>`;
    const htmls = [page(CSS, node.outerHTML)];
    if (rtSaved && rtPdfRef.current && rtPdfRef.current.firstElementChild) {
      htmls.push(page(".sheet { padding:18px; background:#fff; }", rtPdfRef.current.innerHTML));
    }
    const f = oldSlipFields(s || {}, row);
    try {
      setPdfMsg({ ok: true, text: await savePdfPages(htmls, `Breakdown Slip ${f.machine_no || f.line_area} ${f.date}`.trim(), token) });
    } catch (e) {
      setPdfMsg({ ok: false, text: `PDF: ${e?.message || "could not make the PDF"}` });
    }
    setPdfBusy(false);
  };
  const d = oldSlipFields(s || {}, row);
  const box = (on) => <span className="osl-box">{on ? "✓" : ""}</span>;
  return (
    <div className="osl-bg" onClick={onClose}>
      <style>{CSS}</style>
      <div className="osl-wrap" data-old-slip="" onClick={(e) => e.stopPropagation()}
           style={onRetro ? { maxWidth: 1240 } : undefined}>
        <div className="osl-bar">
          <span className="osl-t">{onRetro ? "Retro check · view only" : "Old Breakdown Slip Format · view only"}</span>
          <button className="osl-rt" data-old-slip-retro="" onClick={() => setSide(onRetro ? "slip" : "retro")}
                  title={onRetro ? "Back to the breakdown slip" : "Show the retro check of this slip"}>
            {onRetro ? "← Slip" : "Retro"}
            {!onRetro && rt?.closed && <span className={`osl-chip rt-${rtStatus}`}>{RT_LABEL[rtStatus] || rtStatus}</span>}
          </button>
          {s && (
            <button className="osl-pdf" data-export="" data-old-slip-pdf="" onClick={getPdf} disabled={pdfBusy}
                    title={rtSaved ? "Download this slip + its retro check as one PDF" : "Download this slip as a PDF"}>
              {pdfBusy ? "…" : "⬇ PDF"}</button>
          )}
          {narrow && !onRetro && (
            <button className="osl-fit" onClick={() => setFit((v) => !v)} title={fit ? "Show full size" : "Fit to screen"}>
              {fit ? "100%" : "Fit"}
            </button>
          )}
          <button className="osl-x" onClick={onClose} title="Close" aria-label="Close">✕</button>
        </div>
        {pdfMsg && <div className={pdfMsg.ok ? "osl-ok" : "osl-err"} onClick={() => setPdfMsg(null)}>{pdfMsg.text}</div>}
        {err && <div className="osl-err">{err}</div>}
        {!s && !err && !onRetro && <div className="osl-load">Loading the slip…</div>}
        {onRetro && (
          <div className="osl-rt-body" data-old-slip-retro-side="">
            {rtErr && <div className="osl-err">{rtErr}</div>}
            {!rt && !rtErr && <div className="osl-load">Loading the retro check…</div>}
            {rt && !rt.closed && <div className="osl-note">The retro check opens once maintenance / tool room have closed this slip.</div>}
            {rt && rt.closed && <>
              {rtStatus === "returned" && rt.retro?.return_note && (
                <div className="osl-note warn">Rejected by {String(rt.retro.return_by || "Quality").toUpperCase()}
                  {rt.retro.return_at ? ` · ${fmtTs(rt.retro.return_at)}` : ""}: {rt.retro.return_note}</div>
              )}
              {rtStatus === "incharge" && (
                <div className="osl-note" title={fmtTs(rt.retro?.prod_at)}>With the in-charge for approval · sent by {rt.retro?.prod_by || "production"}</div>
              )}
              {rtStatus === "approved" && (
                <div className="osl-note ok">Approved by {String((rt.data?.approved?.b || "").split(" · ")[0] || "the in-charge")} — the in-charge sends it to Quality.</div>
              )}
              {rtStatus === "submitted" && (
                <div className="osl-note" title={fmtTs(rt.retro?.prod_at)}>With Quality for sign · sent by {rt.retro?.prod_by || "production"}</div>
              )}
              {rtStatus === "signed" && <div className="osl-note ok">Signed by Quality: {rt.retro?.qa_name}</div>}
              {rtStatus === "pending" && <div className="osl-note">Not filled yet.</div>}
              <RetroSheet data={rt.data} readOnly qaSigned={rtStatus === "signed"} locked={rt.locked || []}
                          modes={rt.modes || null} onChange={() => {}} />
            </>}
          </div>
        )}
        {/* the retro check as drawn for the PDF (page 2): off screen, full size */}
        <div ref={rtPdfRef} aria-hidden="true" data-old-slip-retro-pdf=""
             style={{ position: "fixed", left: -30000, top: 0, width: 1004, pointerEvents: "none" }}>
          {rtSaved && <RetroSheet data={rt.data} readOnly qaSigned={rtStatus === "signed"} locked={rt.locked || []}
                                  modes={rt.modes || null} onChange={() => {}} />}
        </div>
        <div className="osl-scroll" ref={scrollRef} style={s && !onRetro ? undefined : { display: "none" }}>
          <div className="osl-paper" ref={paperRef} style={narrow && fit ? { zoom } : undefined}>
            <table className="osl">
              <colgroup>
                <col style={{ width: "13%" }} /><col style={{ width: "26%" }} /><col style={{ width: "11%" }} />
                <col style={{ width: "17%" }} /><col style={{ width: "12%" }} /><col style={{ width: "13%" }} />
                <col style={{ width: "8%" }} />
              </colgroup>
              <tbody>
                <tr>
                  <td rowSpan={2} className="osl-logo"><img src="/logo.jpg" alt="" /><div>TOYOTA BOSHOKU</div></td>
                  <td colSpan={6} className="osl-co">TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</td>
                </tr>
                <tr><td colSpan={6} className="osl-title">BREAK DOWN SLIP</td></tr>
                <tr>
                  <th>MACHINE NAME:-</th><td className="v">{d.machine_name}</td>
                  <th>MACHINE NO. :-</th><td className="v">{d.machine_no}</td>
                  <th>DATE :-</th><td colSpan={2} className="v">{d.date}</td>
                </tr>
                <tr>
                  <th>LINE / AREA</th><td className="v">{d.line_area}</td>
                  <th>SHIFT:-</th><td className="v">{d.shift}</td>
                  <th>LINE LEADER NAME:-</th><td colSpan={2} className="v">{d.line_leader}</td>
                </tr>
                <tr>
                  <th>TOOL /JIG / FIXTURE NO./ POP RIVET GUN NO. :-</th><td className="v">{d.tool_no}</td>
                  <th>MODEL NO. :-</th><td className="v">{d.model_no}</td>
                  <th>MACHINE OPERATOR NAME:-</th><td colSpan={2} className="v">{d.operator}</td>
                </tr>
                <tr>
                  <th colSpan={6} className="l">BREAK DOWN TYPE ( CATEGORY ) :-</th>
                  <th className="c">TICK DOWN (✓)</th>
                </tr>
                {CATS.map(([k, t]) => (
                  <tr key={k}>
                    <th>{k} CATEGORY B/D :-</th>
                    <td colSpan={5} className="l">{t}</td>
                    <td className="c tick">{d.category === k ? "✓" : ""}</td>
                  </tr>
                ))}
                <tr>
                  <th>B/D START TIME :-</th><td className="v">{d.start_time}</td>
                  <th>B/D RECEIVED TIME :-</th><td className="v">{d.received_time}</td>
                  <th>B/D OK TIME :-</th><td colSpan={2} className="v">{d.ok_time}</td>
                </tr>
                <tr>
                  <th>B/D START DATE :-</th><td className="v">{d.start_date}</td>
                  <th>B/D END DATE :-</th><td className="v">{d.end_date}</td>
                  <th>M/C DOWN TIME IN MINUTES :-</th><td colSpan={2} className="v">{d.down_min}</td>
                </tr>
                <tr className="tall">
                  <th className="c">PROBLEM REPORTED BY PRODUCTION</th><td colSpan={6} className="v l">{d.problem_production}</td>
                </tr>
                <tr><th colSpan={7} className="l">TO BE FILLED BY MAINTENANCE/TOOL ROOM:-</th></tr>
                <tr>
                  <th colSpan={2} className="l">PROBLEM RELATED TO ( PLEASE TICK ☑ )</th>
                  <td colSpan={2} className="c">MAINTENANCE {box(d.related === "maintenance")}</td>
                  <td colSpan={3} className="c">TOOL ROOM {box(d.related === "tool_room")}</td>
                </tr>
                <tr className="tall">
                  <th>ACTUAL PROBLEM OBSERVED BY MAINTENANCE / TOOL ROOM</th><td colSpan={6} className="v l">{d.problem_maintenance}</td>
                </tr>
                <tr className="mid"><th>ACTION TAKEN ON PROBLEM</th><td colSpan={6} className="v l">{d.action}</td></tr>
                <tr className="mid"><th>SPARES USED ( IF ANY )</th><td colSpan={6} className="v l">{d.spares}</td></tr>
                <tr className="mid"><th>B/D ATTENDED BY</th><td colSpan={6} className="v l">{d.attended_by}</td></tr>
                <tr className="shade">
                  <th colSpan={2} rowSpan={2} className="c">PREPARED BY :-</th>
                  <th colSpan={2} rowSpan={2} className="c">RECEIVED BY :-</th>
                  <th colSpan={3} className="c">HANDOVER TO :-</th>
                </tr>
                <tr className="shade">
                  <th className="c">LINE LEADER / OPERATOR</th>
                  <th colSpan={2} className="c">QUALITY ENGINEER</th>
                </tr>
                <tr>
                  <td colSpan={2} className="l">NAME:- <b>{d.prepared_by}</b></td>
                  <td colSpan={2} className="l">NAME:- <b>{d.received_by}</b></td>
                  <td className="l">NAME:- <b>{d.leader_operator}</b></td>
                  <td colSpan={2} className="l">NAME:- <b>{d.quality}</b></td>
                </tr>
                <tr className="sign">
                  <td colSpan={2} className="l">SIGN.:-</td><td colSpan={2} className="l">SIGN.:-</td>
                  <td className="l">SIGN.:-</td><td colSpan={2} className="l">SIGN.:-</td>
                </tr>
              </tbody>
            </table>
            <div className="osl-foot">FORMAT NO.:- TBDI / MAINT. / F / 001, REV. NO.:- 00, REV. DATE:- 20-03-2024</div>
          </div>
        </div>
      </div>
    </div>
  );
}

/* The tab: filled (closed) Maintenance slips, newest first; "View Slip" opens the old format */
export default function OldBreakdownSlipTab() {
  const [opts, setOpts]   = useState([]);
  const [fZone, setFZone] = useState("");
  const [fLine, setFLine] = useState("");
  const [fMach, setFMach] = useState("");
  const [fFrom, setFFrom] = useState("");
  const [fTo, setFTo]     = useState("");
  const [fq, setFq]       = useState("");
  const [rows, setRows]   = useState([]);
  const [warn, setWarn]   = useState("");
  const [loading, setLoading] = useState(true);
  const [view, setView]   = useState(null);
  const { token } = useAuth();
  const reload = () => {
    setLoading(true);
    // view=oldslip: a login with no line assigned (leaders) sees every line here (22-Dec, view only)
    const q = new URLSearchParams({ stage: "closed", view: "oldslip" });
    if (fZone) q.set("zone", fZone);
    if (fLine) q.set("line", fLine);
    if (fMach) q.set("machine_no", fMach);
    if (fFrom) q.set("date_from", fFrom);
    if (fTo) q.set("date_to", fTo);
    if (fq.trim()) q.set("q", fq.trim());
    api.get(`/api/breakdown-history?${q.toString()}`, token)
      .then((d) => { setRows((d?.rows || []).filter((r) => OLD_SRC[r.src])); setOpts(d?.options || []); setWarn(""); })
      .catch(() => { setRows([]); setWarn("Could not load the slips."); })
      .finally(() => setLoading(false));
  };
  useEffect(() => { reload(); /* eslint-disable-next-line */ }, [fZone, fLine, fMach, fFrom, fTo]);
  const list = useMemo(() => [...rows].sort((a, b) => String(b.date || "").localeCompare(String(a.date || ""))
                                                     || (Number(b.id) || 0) - (Number(a.id) || 0)), [rows]);
  const linesOfZone = (z) => (opts.find((o) => o.zone === z)?.lines || []);
  const machinesOfLine = (z, l) => ((opts.find((o) => o.zone === z)?.machines || {})[l] || []);
  return (
    <div className="result-card" data-old-slip-tab="">
      <div style={{ display: "flex", gap: 14, flexWrap: "wrap", marginBottom: 14, alignItems: "flex-end" }}>
        <div className="ff" style={{ minWidth: 150 }}>
          <label>Zone</label>
          <ZoneSelect value={fZone} onChange={(e) => { setFZone(e.target.value); setFLine(""); setFMach(""); }}>
            <option value="">All zones</option>
            {opts.map((o) => <option key={o.zone} value={o.zone}>{o.zone}</option>)}
          </ZoneSelect>
        </div>
        <div className="ff" style={{ minWidth: 150 }}>
          <label>Line</label>
          <select value={fLine} onChange={(e) => { setFLine(e.target.value); setFMach(""); }} disabled={!fZone}>
            <option value="">All lines</option>
            {linesOfZone(fZone).map((l) => <option key={l} value={l}>{l}</option>)}
          </select>
        </div>
        <div className="ff" style={{ minWidth: 170 }}>
          <label>Machine No.</label>
          <select value={fMach} onChange={(e) => setFMach(e.target.value)} disabled={!fLine}>
            <option value="">{fLine ? "All machines" : "All (pick a line)"}</option>
            {machinesOfLine(fZone, fLine).map((m) => <option key={m.no} value={m.no}>{m.no}{m.name ? ` · ${m.name}` : ""}</option>)}
          </select>
        </div>
        <div className="ff" style={{ minWidth: 140 }}>
          <label>From</label>
          <DateInput value={fFrom} onChange={(e) => setFFrom(e.target.value)} />
        </div>
        <div className="ff" style={{ minWidth: 140 }}>
          <label>To</label>
          <DateInput value={fTo} onChange={(e) => setFTo(e.target.value)} />
        </div>
        <div className="ff" style={{ flex: 1, minWidth: 170 }}>
          <label>Search</label>
          <input type="text" value={fq} placeholder="machine / problem / action / person…"
                 onChange={(e) => setFq(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") reload(); }} />
        </div>
        <button onClick={reload} style={{ padding: "11px 16px", borderRadius: 8, border: "1.5px solid #e2e8f0",
          background: "#fff", color: "#334155", fontWeight: 700, cursor: "pointer" }}>Search</button>
      </div>
      <div style={{ display: "flex", alignItems: "baseline", gap: 10, marginBottom: 10, fontSize: 13 }}>
        <b style={{ fontSize: 20, fontFamily: "monospace", color: "#334155" }}>{loading ? "…" : list.length}</b>
        <span style={{ color: "#64748b" }}>filled slips on the old paper format — view only</span>
      </div>
      {warn && <div style={{ background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", borderRadius: 10,
                             padding: "9px 12px", fontSize: 13, fontWeight: 600, marginBottom: 12 }}>{warn}</div>}
      <div style={{ overflowX: "auto" }}>
        <table className="slot-tbl" style={{ minWidth: 1000 }}>
          <thead><tr>
            {["#", "Date", "Shift", "Zone", "Line", "M/C No", "Machine", "Problem", "Type", "Slip"].map((h) =>
              <th key={h} style={h === "Slip" ? { textAlign: "center" } : undefined}>{h}</th>)}
          </tr></thead>
          <tbody>
            {loading
              ? <tr><td colSpan={10} style={{ padding: 24, textAlign: "center", color: "#94a3b8" }}>Loading…</td></tr>
              : list.length === 0
                ? <tr><td colSpan={10} style={{ padding: 24, textAlign: "center", color: "#94a3b8" }}>No filled slips for this filter.</td></tr>
                : list.map((r, i) => (
                  <tr key={r.key}>
                    <td>{i + 1}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtDate(r.date) || "—"}</td>
                    <td>{r.shift || "—"}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{r.zone || "—"}</td>
                    <td style={{ whiteSpace: "nowrap", fontWeight: 700 }}>{r.line || "—"}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{r.machine_no || "—"}</td>
                    <td>{r.machine_name || "—"}</td>
                    <td style={{ maxWidth: 280 }}>{r.problem || r.observed || "—"}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{OLD_SRC[r.src]}</td>
                    <td style={{ textAlign: "center" }}>
                      <button data-old-slip-view={r.key} onClick={() => setView(r)}
                              style={{ fontSize: 12, fontWeight: 700, padding: "5px 12px", borderRadius: 7, border: "none",
                                       background: "#334155", color: "#fff", cursor: "pointer", whiteSpace: "nowrap" }}>
                        View Slip</button>
                    </td>
                  </tr>))}
          </tbody>
        </table>
      </div>
      {view && <OldSlipSheet row={view} onClose={() => setView(null)} />}
    </div>
  );
}

const CSS = `
.osl-bg { position:fixed; inset:0; z-index:9000; background:rgba(15,23,42,.55); display:flex; align-items:flex-start;
  justify-content:center; padding:24px 12px; overflow:auto; }
.osl-wrap { width:100%; max-width:1080px; background:#fff; border-radius:12px; overflow:hidden;
  box-shadow:0 20px 50px rgba(0,0,0,.3); }
.osl-bar { display:flex; align-items:center; justify-content:space-between; gap:10px; background:#156082; color:#fff;
  padding:9px 12px 9px 16px; font-weight:800; font-size:14px; }
.osl-t { flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.osl-bar button { width:32px; height:32px; border-radius:8px; border:1.5px solid rgba(255,255,255,.7);
  background:transparent; color:#fff; font-size:15px; cursor:pointer; }
.osl-bar .osl-rt { width:auto; padding:0 10px; font-weight:800; font-size:12.5px; display:inline-flex; align-items:center; gap:6px;
  background:#fff; color:#156082; border-color:#fff; }
.osl-chip { font-size:10px; font-weight:800; padding:2px 8px; border-radius:99px; background:#e2e8f0; color:#334155; }
.osl-chip.rt-pending, .osl-chip.rt-draft { background:#fef3c7; color:#b45309; } .osl-chip.rt-returned { background:#fee2e2; color:#b91c1c; }
.osl-chip.rt-submitted { background:#dbeafe; color:#1d4ed8; } .osl-chip.rt-incharge { background:#ede9fe; color:#6d28d9; }
.osl-chip.rt-approved { background:#ccfbf1; color:#0f766e; } .osl-chip.rt-signed { background:#dcfce7; color:#15803d; }
.osl-rt-body { padding:14px 16px 18px; }
.osl-note { margin-bottom:10px; padding:9px 12px; border-radius:8px; background:#f1f5f9; color:#334155; font-weight:700; font-size:13px; }
.osl-note.ok { background:#f0fdf4; color:#15803d; } .osl-note.warn { background:#fef2f2; color:#b91c1c; }
.osl-bar .osl-fit, .osl-bar .osl-pdf { width:auto; padding:0 10px; font-weight:800; font-size:12.5px; }
.osl-bar .osl-pdf { background:#fff; color:#156082; border-color:#fff; } .osl-bar .osl-pdf:disabled { opacity:.6; cursor:wait; }
.osl-bar .osl-x { background:#dc2626; border-color:#dc2626; font-weight:900; }
.osl-ok { margin:10px 14px 0; padding:8px 12px; border-radius:8px; background:#f0fdf4; color:#15803d; font-weight:700; font-size:13px; cursor:pointer; }
.osl-err { margin:14px; padding:10px 12px; border-radius:8px; background:#fef2f2; color:#b91c1c; font-weight:700; font-size:13px; }
.osl-load { padding:30px; text-align:center; color:#94a3b8; font-size:13px; }
.osl-scroll { overflow-x:auto; -webkit-overflow-scrolling:touch; }
.osl-paper { min-width:780px; padding:18px 18px 12px; background:#fff; color:#111; font-family:Arial, Helvetica, sans-serif; }
table.osl { width:100%; border-collapse:collapse; table-layout:fixed; border:2px solid #111; }
table.osl th, table.osl td { border:1px solid #111; padding:4px 6px; font-size:11.5px; vertical-align:middle;
  text-align:left; overflow-wrap:anywhere; }
table.osl th { font-weight:700; background:#fff; color:#111; }
table.osl td.v { font-weight:600; color:#0b3d91; white-space:pre-line; }
table.osl .c { text-align:center; } table.osl .l { text-align:left; }
table.osl td.tick { font-size:16px; font-weight:800; color:#0b3d91; }
.osl-logo { text-align:center !important; } .osl-logo img { height:34px; display:block; margin:0 auto 2px; }
.osl-logo div { font-size:7.5px; font-weight:800; letter-spacing:.03em; }
.osl-co { text-align:center !important; font-size:17px !important; font-weight:800; }
.osl-title { text-align:center !important; font-size:12px !important; }
table.osl tr.tall td, table.osl tr.tall th { height:46px; } table.osl tr.mid td, table.osl tr.mid th { height:30px; }
table.osl tr.shade th { background:#d9d9d9; } table.osl tr.sign td { height:28px; }
.osl-box { display:inline-flex; align-items:center; justify-content:center; width:13px; height:13px; box-sizing:border-box;
  border:1.5px solid #111; margin-left:6px; vertical-align:middle; font-size:11px; line-height:1; font-weight:900; color:#0b3d91; }
@media (max-width:900px) { .osl-bg { padding:74px 8px 16px; } }
.osl-foot { text-align:center; font-size:11.5px; font-weight:700; margin-top:8px; }
`;

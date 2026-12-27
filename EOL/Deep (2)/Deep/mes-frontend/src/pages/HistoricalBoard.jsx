// pages/HistoricalBoard.jsx — Historical Data tabs for the Control Board
// sheets and Line Rejection (2026-11-12).
//
// Operator: "historical data page me control board page ke 4M change, operator
// visual, track record sheet, defect record sheet ke tab bana de jinme inka
// monthly data auto save hota rahe aur pdf download ka button bhi dena and line
// rejection daily basis pe save honi chahiye; filter sab tab me (zone, line)".
//
// The copies are saved by the MES-API every hour (routers/cb_history.py):
// each line's current month of the four sheets, and the Red Bin records per
// day.  A saved sheet opens in the same format as the Control Board (SheetDoc
// with `history`: read-only, Save PDF as usual).  2026-11-26 (operator): an admin edit only saves
// entries (SheetDoc adminEdit: no Submit / Approve / Send to Quality prompts, no auto-opening note).
import TrashIcon from "../components/TrashIcon";
import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { SheetDoc, DOCS, DOC_NOTES, ALL, CIN_SHEET, CIN_VARIANTS, useSwct, swctVariants } from "./ControlBoard";
import { TR_INR, trKey, trParse, trPartQ, trSheetLines } from "../utils/trackSplit";   // 2026-12-23: YWD_SS OTR / INR
import { RejectionListReport, saveRejectionListPdf, Badge, fmtDT } from "../components/RejectionSummary";
import DateInput from "../components/DateInput";
import { OjtModal } from "../components/OjtRecords";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const SHEET_OF = {          // history sheet → Control Board sheet key
  "4m": "4m-change", ops: "operator-visual", track: "track-sheet", defect: "defect-recording",
  oits: "oits",             // 2026-12-23: saved once every issue of the month is closed; view only (no Edit)
};
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const monLabel = (m) => (m ? `${MONTHS[Number(m.slice(5, 7)) - 1]} ${m.slice(0, 4)}` : "");
const thisMonth = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
};
const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const dmy = (s) => (s ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : "");
const savedText = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getDate())}-${p(d.getMonth() + 1)}-${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

const lbl = { fontSize: 12, color: "#475569" };
// 2026-12-14 (operator: "cin tab me month ka dropdown nahi hai usme type karna pad raha hai"): a month list
// instead of <input type="month">, which is a plain text box on browsers without a month picker.  Jan 2026 to
// this month, newest first; a month outside it (an old link) is still shown.
const FIRST_MONTH = "2026-01";
function MonthSelect({ value, onChange, style }) {
  const opts = useMemo(() => {
    const out = [], d = new Date();
    d.setDate(1);
    for (let i = 0; i < 120; i++) {
      const m = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
      if (m < FIRST_MONTH) break;
      out.push(m);
      d.setMonth(d.getMonth() - 1);
    }
    if (value && !out.includes(value)) out.push(value);
    return out;
  }, [value]);
  return (
    <select value={value} onChange={e => e.target.value && onChange(e.target.value)} style={style} data-month-select="">
      {opts.map(m => <option key={m} value={m}>{monLabel(m)}</option>)}
    </select>
  );
}
const inp = { padding: "8px 10px", border: "1px solid #cbd5e1", borderRadius: 8, fontSize: 14,
              fontFamily: "inherit", background: "#fff", color: "#0f172a" };
const btnStyle = (bg, dis) => ({ ...inp, background: bg, color: "#fff", border: "none", fontWeight: 700,
                                 cursor: dis ? "default" : "pointer", opacity: dis ? 0.5 : 1 });
const note = { color: "#64748b", fontSize: 13, padding: 20, textAlign: "center", background: "#fff",
               border: "1.5px dashed #cbd5e1", borderRadius: 12 };

// ── 2026-11-20 (operator): admin "Edit" on the saved sheets ───────────────
// "✎ Edit" opens the SAME sheet for that line and period LIVE (SheetDoc without
// `history`): every change saves at once through the Control Board's own
// endpoints, which already let the admin login correct any day up to today
// (server-checked).  The saved copy is rebuilt a few seconds after each save
// (cb_history.touch), and "Done" reloads it.
const isAdminLogin = (user) => (user && user.role) === "admin";
function EditButton({ onClick }) {
  return (
    <button onClick={onClick} title="Admin: open this sheet to correct it"
            style={{ ...inp, background: "#6d28d9", color: "#fff", border: "none", fontWeight: 700,
                     cursor: "pointer", alignSelf: "flex-end" }}>✎ Edit</button>
  );
}
// 2026-11-20 (operator): 🗑 Delete next to ✎ Edit (admin).  "Saved copy only":
// the live sheet is not changed; what is removed is kept in a backup on the
// server (mes_deleted_items) and can be restored.  The delete password is asked
// by the app-wide prompt (utils/deleteGuard.js).
function DeleteButton({ onClick, busy, label = "Delete" }) {
  return (
    <button data-delete onClick={onClick} disabled={busy} title="Admin: delete (asks the delete password)"
            style={{ ...inp, background: "#fff", color: "#b91c1c", border: "1.5px solid #fecaca", fontWeight: 700,
                     cursor: busy ? "default" : "pointer", opacity: busy ? 0.6 : 1, alignSelf: "flex-end" }}>
      {busy ? "Deleting…" : <><TrashIcon /> {label}</>}
    </button>
  );
}
async function runDelete(url, token, setBusy, after) {
  setBusy(true);
  try { await api.delete(url, token); after(); }
  catch (e) {
    const m = String((e && e.message) || e);
    if (!/Delete cancelled/.test(m)) window.alert("Delete failed: " + m);
  }
  finally { setBusy(false); }
}
// 2026-12-14 (operator: "delete button … sabke samne bhi laga de … jo upar aa raha hai usko delete all ka button
// kar de"): every row has its own Delete icon; the button at the top deletes everything the tab shows, in ONE
// request (one delete-password check).  The server names what it kept (a note MES still needs).
async function runDeleteAll(url, token, setBusy, after) {
  setBusy(true);
  try {
    const r = await api.delete(url, token);
    const kept = (r && Array.isArray(r.kept)) ? r.kept : [];
    if (kept.length) {
      window.alert(`${(r.deleted && r.deleted.length) || 0} deleted. ${kept.length} kept (still required):\n\n`
        + kept.map(k => `${k.no || k.key}: ${k.why}`).join("\n\n"));
    }
    after(r);
  } catch (e) {
    const m = String((e && e.message) || e);
    if (!/Delete cancelled/.test(m)) window.alert("Delete failed: " + m);
  } finally { setBusy(false); }
}
const rowDelStyle = { background: "none", border: "none", padding: 4, cursor: "pointer", fontSize: 16 };
function EditBanner({ what, onDone, note = "every change is saved at once. The saved copy updates a few seconds later." }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", padding: "10px 14px",
                  background: "#f5f3ff", border: "1.5px solid #c4b5fd", borderRadius: 10, color: "#4c1d95",
                  fontSize: 13 }}>
      <span style={{ fontWeight: 800 }}>✎ Admin edit</span>
      <span style={{ flex: "1 1 260px" }}>
        {what}: {note}
      </span>
      <button onClick={onDone}
              style={{ ...inp, padding: "6px 16px", background: "#4c1d95", color: "#fff", border: "none",
                       fontWeight: 700, cursor: "pointer" }}>Done</button>
    </div>
  );
}
// Reload a saved copy shortly after editing stops (the copy is rebuilt 3 s after
// the last save, at most 20 s after the first).
function useReloadAfterEdit() {
  const [rev, setRev] = useState(0);
  const done = (setEdit) => {
    setEdit(false);
    setRev(r => r + 1);
    setTimeout(() => setRev(r => r + 1), 5000);
  };
  return [rev, done];
}

// ── the four monthly sheets ─────────────────────────────────────────────
export function BoardSheetHistory({ kind }) {
  const { token, user } = useAuth();
  // 2026-12-23 (operator: "historical data me kuchh bhi edit nahi hona chahiye"): the OITS copy is never edited here
  const canEdit = isAdminLogin(user) && kind !== "oits";
  const canDel = isAdminLogin(user);
  const [edit, setEdit] = useState(false);
  const [rev, doneEditing] = useReloadAfterEdit();
  const [delBusy, setDelBusy] = useState(false);
  const [lines, setLines] = useState([]);
  const [zone, setZone] = useState("ALL");
  const [lineId, setLineId] = useState("");
  const [month, setMonth] = useState(thisMonth);
  const [months, setMonths] = useState([]);
  const [doc, setDoc] = useState({ key: "", data: null, savedAt: null, busy: false, err: "" });

  useEffect(() => {
    let alive = true;
    api.get("/api/lines/", token)
      .then(ls => { if (alive) setLines(Array.isArray(ls) ? ls : []); })
      .catch(() => { if (alive) setLines([]); });
    return () => { alive = false; };
  }, [token]);
  const zoneOf = (l) => l?.zone_name || "No zone";
  const zones = useMemo(() => [...new Set(lines.map(zoneOf))].sort((a, b) => a.localeCompare(b)), [lines]);
  const shown = useMemo(() => lines.filter(l => zone === "ALL" || zoneOf(l) === zone)
    .slice().sort((a, b) => zoneOf(a).localeCompare(zoneOf(b))
      || String(a.line_name || "").localeCompare(String(b.line_name || ""))), [lines, zone]);
  // 16-Nov-2026 zone first: no "All zones" — open on the first zone, so the
  // line list only ever shows the chosen zone's lines.
  useEffect(() => {
    if (zone === "ALL" && zones.length) setZone(zones[0]);
  }, [zones]);   // eslint-disable-line react-hooks/exhaustive-deps
  // a sheet needs a line: keep one picked (the first of the zone) so the tab never opens empty
  useEffect(() => {
    if (!shown.length) return;
    if (!shown.some(l => String(l.id) === String(lineId))) setLineId(String(shown[0].id));
  }, [shown]);   // eslint-disable-line react-hooks/exhaustive-deps
  const line = lines.find(l => String(l.id) === String(lineId));
  const lineName = line ? (line.line_name || line.line_code || `Line ${line.id}`) : "";

  // saved months of this line
  useEffect(() => {
    if (!lineId) { setMonths([]); return undefined; }
    let alive = true;
    api.get(`/api/cb-history/months?sheet=${kind}&line_id=${lineId}`, token)
      .then(r => { if (alive) setMonths(Array.isArray(r) ? r : []); })
      .catch(() => { if (alive) setMonths([]); });
    return () => { alive = false; };
  }, [kind, lineId, token, rev]);

  // the saved copy
  const want = lineId && month ? `${kind}|${lineId}|${month}` : "";
  useEffect(() => {
    if (!want) return undefined;
    let alive = true;
    // a reload after an edit keeps the sheet on screen (no "Loading…" flash)
    setDoc(d => (d.key === want && d.data ? d : { ...d, key: want, busy: true, err: "" }));
    api.get(`/api/cb-history/sheet?sheet=${kind}&line_id=${lineId}&month=${month}`, token)
      .then(r => { if (alive) setDoc({ key: want, data: r && r.data, savedAt: r && r.saved_at, busy: false, err: "" }); })
      .catch(e => {
        if (!alive) return;
        const m = /404|Not Found/i.test(String(e && e.message))
          ? "Saved sheets appear after the next MES-API restart." : "Could not load the saved sheet.";
        setDoc({ key: want, data: null, savedAt: null, busy: false, err: m });
      });
    return () => { alive = false; };
  }, [want, rev]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Edit mode, Track Record: the live sheet's own data (as on the Control Board)
  // (loading = no answer for this line / month yet)
  const [liveTrack, setLiveTrack] = useState({ key: "", std: null, sheet: null, error: null });
  // 2026-12-23: the INR sheet of a two-model line (picked in the sheet's LINE NAME dropdown), for that line only
  const [trSel, setTrSel] = useState({ line: "", part: null });
  const trPart = kind === "track" && trSel.line === String(lineId) ? trSel.part : null;
  const trackWant = edit && kind === "track" && lineId && month ? `${lineId}|${month}|${trPart || ""}` : "";
  useEffect(() => {
    if (!trackWant) return undefined;
    let alive = true;
    // 2026-11-22 — the cycle time / target in force for THAT month (Standard Data is dated)
    Promise.all([api.get(`/api/standard-data/track-record?month=${month}`, token),
                 api.get(`/api/standard-data/track-record/sheet?line_id=${lineId}&month=${month}${trPartQ(trPart)}`, token)])
      .then(([std, sh]) => { if (alive) setLiveTrack({ key: trackWant, std: Array.isArray(std) ? std : [], sheet: sh, error: null }); })
      .catch(() => { if (alive) setLiveTrack({ key: trackWant, std: null, sheet: null, error: "Could not load MES data." }); });
    return () => { alive = false; };
  }, [trackWant, token]);   // eslint-disable-line react-hooks/exhaustive-deps

  const sheet = ALL.find(s => s.key === SHEET_OF[kind]);
  const n = sheet ? ALL.indexOf(sheet) + 1 : 0;
  const zoneName = line ? zoneOf(line) : "";
  const lineOpts = useMemo(() => lines
    .map(l => ({ line_id: l.id, line_name: l.line_name || l.line_code || `Line ${l.id}`, zone_name: zoneOf(l) }))
    .sort((a, b) => a.zone_name.localeCompare(b.zone_name) || a.line_name.localeCompare(b.line_name)), [lines]);
  const data = doc.key === want ? doc.data : null;
  const std = (data && data.std) || {};
  const liveT = liveTrack.key === trackWant ? liveTrack : null;
  // 2026-12-23: a saved copy of a two-model line holds both sheets (data.inr = the INR one)
  const splitCopy = kind === "track" && data && data.inr ? (data.sheet && data.sheet.parts) || ["OTR", TR_INR] : null;
  const docData = {
    "line-month": { lines: lineOpts, line_id: line ? line.id : null, month },
    "track-record": edit ? {
      lines: liveT && liveT.std
        // 2026-12-05: only the lines this login may see (Standard Data lists every line)
        ? trSheetLines(liveT.std.filter(r => lineOpts.some(o => String(o.line_id) === String(r.line_id))))
        : lineOpts.map(o => ({ ...o, cycle_time: null, target: null })),
      line_id: line ? trKey(line.id, trPart) : null, month,
      sheet: liveT ? liveT.sheet : null, loading: !liveT, error: liveT ? liveT.error : null,
    } : {
      lines: lineOpts.flatMap(o => {
        if (String(o.line_id) !== String(lineId)) return [{ ...o, cycle_time: null, target: null }];
        const r = { ...o, cycle_time: std.cycle_time ?? null, target: std.target ?? null,
                    cycle_time2: std.cycle_time2 ?? null, target2: std.target2 ?? null,
                    remark: std.remark ?? null, remark2: std.remark2 ?? null };
        return splitCopy ? trSheetLines([{ ...r, split: splitCopy }]) : [r];
      }),
      line_id: line ? trKey(line.id, splitCopy ? trPart : null) : null, month,
      sheet: kind === "track" && data ? (splitCopy && trPart === TR_INR ? data.inr.sheet : data.sheet) : null,
      loading: false, error: null,
    },
  };
  // a line / month picked inside the sheet follows the tab's filters
  const onDataSelect = (_k, msg) => {
    const p = trParse(msg && msg.line_id);             // 2026-12-23: "<id>:INR" = the INR Track Record Sheet
    if (p.line_id && String(p.line_id) !== String(lineId)) {
      const l = lines.find(x => String(x.id) === String(p.line_id));
      if (l && zone !== "ALL" && zoneOf(l) !== zone) setZone("ALL");
      setLineId(String(p.line_id));
    }
    if (p.line_id) setTrSel({ line: String(p.line_id), part: p.part });
    if (msg && msg.month && /^\d{4}-\d{2}$/.test(msg.month) && msg.month !== month) setMonth(msg.month);
  };
  const history = data ? {
    m4: kind === "4m" ? data : null,
    ops: kind === "ops" ? (data.sheets || {}) : null,
    rej: kind === "defect" ? data.rej : null,
    sign: kind === "defect" ? data.sign : null,
    // entries typed into the live sheet at the time of the copy (auto-save, 12-Nov)
    cellsByDoc: kind === "track" ? { "track-record": data.cells || {}, "track-record-inr": (data.inr && data.inr.cells) || {} }
      : kind === "defect" ? (data.cells || {}) : kind === "oits" ? { oits: data.cells || {} } : {},
    savedAt: savedText(doc.savedAt),
  } : null;
  const variants = sheet ? (DOCS[sheet.key] || []) : [];
  const fileTag = `${lineName}${trPart === TR_INR ? " (INR)" : ""} - ${monLabel(month)}`;

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <label style={lbl}>Zone<br />
          <ZoneSelect allValue="ALL" value={zone} onChange={e => setZone(e.target.value)} style={inp}>
            {zone === "ALL" && <option value="ALL">Select zone</option>}
            {zones.map(z => <option key={z} value={z}>{z}</option>)}
          </ZoneSelect></label>
        <label style={lbl}>Line<br />
          <select value={lineId} onChange={e => setLineId(e.target.value)} style={{ ...inp, minWidth: 190 }}
                  disabled={zone === "ALL"}>
            {shown.map(l => <option key={l.id} value={l.id}>{l.line_name || l.line_code || `Line ${l.id}`}</option>)}
          </select></label>
        <label style={lbl}>Month<br />
          <MonthSelect value={month} onChange={setMonth} style={inp} /></label>
        {canEdit && !edit && lineId && <EditButton onClick={() => setEdit(true)} />}
        {canDel && !edit && data && sheet && (
          <DeleteButton busy={delBusy} label="Delete all" onClick={() => {
            if (!window.confirm(`Delete the saved ${sheet.label} copy of ${lineName} for ${monLabel(month)}?\n\n`
              + "The live sheet is not changed. The copy is kept in a backup and can be restored on request. "
              + "The hourly save does not bring it back; a change on that sheet and month does.")) return;
            runDelete(`/api/cb-history/copy?sheet=${kind}&line_id=${lineId}&month=${month}`, token, setDelBusy,
                      () => doneEditing(setEdit));
          }} />
        )}
        <div style={{ fontSize: 12, color: "#64748b", paddingBottom: 9 }}>
          {kind === "oits" ? "Saved when every issue of the month is closed · view only · use Save PDF on the sheet to download it"
            : "Saved automatically every hour · use Save PDF on the sheet to download it"}
        </div>
      </div>
      {edit && <EditBanner what={`${lineName} · ${monLabel(month)}`} onDone={() => doneEditing(setEdit)} />}

      {months.length > 0 && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span style={{ fontSize: 12, fontWeight: 700, color: "#475569", marginRight: 4 }}>Saved months:</span>
          {months.map(m => (
            <button key={m.month} onClick={() => setMonth(m.month)} title={`Saved ${savedText(m.saved_at)}`}
                    style={{ border: `1px solid ${m.month === month ? "#1e40af" : "#cbd5e1"}`, borderRadius: 999,
                             padding: "3px 11px", fontSize: 12, fontWeight: 700, cursor: "pointer",
                             fontFamily: "inherit", background: m.month === month ? "#1e40af" : "#fff",
                             color: m.month === month ? "#fff" : "#334155" }}>{monLabel(m.month)}</button>
          ))}
        </div>
      )}

      {edit && lineId && sheet ? (
        kind === "ops" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            {variants.map(v => (
              <SheetDoc key={`e:${v.ops}`} sheet={{ ...sheet, label: `${sheet.label} — ${v.label}` }} n={n}
                        variants={[v]} zoneName={zoneName} fileTag={fileTag} token={token} docData={docData}
                        onDataSelect={onDataSelect} onClose={() => {}} noClose adminEdit />
            ))}
          </div>
        ) : (
          <SheetDoc key={`e:${kind}`} sheet={sheet} n={n} variants={variants} zoneName={zoneName}
                    fileTag={fileTag} token={token} docData={docData} onDataSelect={onDataSelect}
                    onClose={() => {}} noClose adminEdit />
        ))
        : doc.err ? <div style={{ ...note, color: "#b91c1c" }}>{doc.err}</div>
        : !lineId ? <div style={note}>{lines.length ? "Select a line." : "No lines available for this login."}</div>
        : doc.busy && doc.key === want ? <div style={note}>Loading…</div>
        : !data ? (
          <div style={note}>
            {kind === "oits"
              ? `No saved OITS of ${lineName} for ${monLabel(month)}. A month is saved here once it is over and every issue on it is closed (GREEN + Date Closed).`
              : `No saved copy of ${lineName} for ${monLabel(month)}. Copies are saved every hour from 12-Nov-2026 (current month; the previous month once).`}
          </div>
        ) : kind === "ops" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            {variants.map(v => (
              <SheetDoc key={`h:${v.ops}`} sheet={{ ...sheet, label: `${sheet.label} — ${v.label}` }} n={n}
                        variants={[v]} zoneName={zoneName} fileTag={fileTag} token={token} docData={docData}
                        onDataSelect={onDataSelect} onClose={() => {}} history={history} noClose />
            ))}
          </div>
        ) : (
          <SheetDoc key={`h:${kind}`} sheet={sheet} n={n} variants={variants} zoneName={zoneName}
                    fileTag={fileTag} token={token} docData={docData} onDataSelect={onDataSelect}
                    onClose={() => {}} history={history} noClose />
        )}
    </div>
  );
}

// ── Line Rejection, saved per day ───────────────────────────────────────
const th = { padding: "8px 10px", fontSize: 12, fontWeight: 800, color: "#334155", background: "#f8fafc",
             textAlign: "left", borderBottom: "1px solid #e2e8f0", whiteSpace: "nowrap" };
const td = { padding: "7px 10px", fontSize: 13, borderBottom: "1px solid #f1f5f9", verticalAlign: "top" };
const DUE = { process: "Process", child: "Child Part", handling: "Abnormal Handling" };
const zoneShort = (z) => String(z || "").replace(/^Zone\s*\d+\s*-\s*/i, "") || "—";

export function RejectionHistory() {
  const { token, user } = useAuth();
  const canDel = isAdminLogin(user);                 // 2026-12-14: Delete on every Historical tab (admin)
  const [delBusy, setDelBusy] = useState(null);
  const today = new Date();
  const [from, setFrom] = useState(() => ymd(new Date(today.getFullYear(), today.getMonth(), today.getDate() - 6)));
  const [to, setTo] = useState(() => ymd(today));
  const [zone, setZone] = useState("");
  const [line, setLine] = useState("");
  const [meta, setMeta] = useState({ pairs: [], saved_at: null, first_day: null });
  const [res, setRes] = useState({ days: null, busy: false, err: "" });
  const [open, setOpen] = useState(null);           // a day's report
  const [pdf, setPdf] = useState({ day: "", note: "" });

  useEffect(() => {
    let alive = true;
    api.get("/api/cb-history/rejection-filters", token)
      .then(r => { if (alive && r) setMeta(r); })
      .catch(() => {});
    return () => { alive = false; };
  }, [token]);
  const zones = useMemo(() => [...new Set(meta.pairs.map(p => p.zone).filter(Boolean))].sort(), [meta]);
  const lineList = useMemo(() => [...new Set(meta.pairs.filter(p => !zone || p.zone === zone)
    .map(p => p.line).filter(Boolean))].sort(), [meta, zone]);

  const load = () => {
    if (!from || !to) return;
    if (from > to) { setRes({ days: null, busy: false, err: "The From date must be on or before the To date." }); return; }
    setRes(r => ({ ...r, busy: true, err: "" }));
    const qs = `date_from=${from}&date_to=${to}` + (zone ? `&zone=${encodeURIComponent(zone)}` : "")
      + (line ? `&line=${encodeURIComponent(line)}` : "");
    api.get(`/api/cb-history/rejections?${qs}`, token)
      .then(r => setRes({ days: (r && r.days) || [], busy: false, err: "" }))
      .catch(e => setRes({ days: null, busy: false,
        err: /404|Not Found/i.test(String(e && e.message))
          ? "Saved rejections appear after the next MES-API restart." : "Could not load the saved rejections." }));
  };
  useEffect(() => { load(); }, [from, to, zone, line]);   // eslint-disable-line react-hooks/exhaustive-deps

  const scope = line ? `${line}${zone ? ` (${zoneShort(zone)})` : ""}` : zone ? zoneShort(zone) : "All lines";
  const ctx = { line_name: scope };
  const saveDay = (d) => {
    setPdf({ day: d.date, note: "Saving PDF…" });
    saveRejectionListPdf({ title: dmy(d.date), records: d.records, context: ctx,
                           sheetName: "Line Rejection (saved daily)", token,
                           fileTitle: `Line Rejection ${dmy(d.date)} - ${scope}` })
      .then(n => setPdf({ day: d.date, note: n }))
      .catch(e => setPdf({ day: d.date, note: "PDF not saved: " + ((e && e.message) || "error") }));
  };
  const allRecords = (res.days || []).flatMap(d => d.records);
  const saveRange = () => {
    setPdf({ day: "all", note: "Saving PDF…" });
    saveRejectionListPdf({ title: `${dmy(from)} to ${dmy(to)}`, records: allRecords, context: ctx,
                           sheetName: "Line Rejection (saved daily)", token,
                           fileTitle: `Line Rejection ${dmy(from)} to ${dmy(to)} - ${scope}` })
      .then(n => setPdf({ day: "all", note: n }))
      .catch(e => setPdf({ day: "all", note: "PDF not saved: " + ((e && e.message) || "error") }));
  };
  const totalQty = allRecords.reduce((s, r) => s + (Number(r.qty) || 0), 0);
  const delRecord = (d, r) => {
    const what = [r.line_name, r.machine, r.defect].filter(Boolean).join(" · ");
    if (!window.confirm(`Delete this Line Rejection record of ${dmy(d.date)}${what ? ` (${what}, ${r.qty} pcs)` : ""}?\n\n`
      + "Only the copy saved in MES is deleted; the Red Bin portal's record is not changed. "
      + "It is kept in a backup and can be restored on request. The hourly save does not bring it back.")) return;
    runDelete(`/api/cb-history/rejection?date=${d.date}&record_id=${encodeURIComponent(r.id)}`, token,
              b => setDelBusy(b ? `${d.date}|${r.id}` : null), load);
  };

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <label style={lbl}>From<br />
          <DateInput value={from} onChange={e => setFrom(e.target.value)} style={inp} /></label>
        <label style={lbl}>To<br />
          <DateInput value={to} onChange={e => setTo(e.target.value)} style={inp} /></label>
        <label style={lbl}>Zone<br />
          <ZoneSelect value={zone} onChange={e => { setZone(e.target.value); setLine(""); }} style={inp}>
            <option value="">All zones</option>
            {zones.map(z => <option key={z} value={z}>{zoneShort(z)}</option>)}
          </ZoneSelect></label>
        <label style={lbl}>Line<br />
          <select value={line} onChange={e => setLine(e.target.value)} style={{ ...inp, minWidth: 170 }}
                  disabled={!zone} title={zone ? "" : "Pick a zone first"}>
            <option value="">{zone ? "All lines" : "All lines (pick a zone)"}</option>
            {lineList.map(l => <option key={l} value={l}>{l}</option>)}
          </select></label>
        <button data-export onClick={saveRange} disabled={!allRecords.length || pdf.note === "Saving PDF…"}
                style={btnStyle("#1e40af", !allRecords.length)}>⬇ PDF (all shown)</button>
        {canDel && allRecords.length > 0 && (
          <DeleteButton busy={delBusy === "all"} label={`Delete all (${allRecords.length})`} onClick={() => {
            if (!window.confirm(`Delete all ${allRecords.length} Line Rejection records shown (${scope}, ${dmy(from)} to ${dmy(to)})?\n\n`
              + "Only the copies saved in MES are deleted; the Red Bin portal's records are not changed. They are kept "
              + "in a backup and can be restored on request. The hourly save does not bring them back.")) return;
            const qs = `date_from=${from}&date_to=${to}` + (zone ? `&zone=${encodeURIComponent(zone)}` : "")
              + (line ? `&line=${encodeURIComponent(line)}` : "");
            runDeleteAll(`/api/cb-history/rejections?${qs}`, token, b => setDelBusy(b ? "all" : null), load);
          }} />
        )}
        {pdf.day === "all" && pdf.note && <span style={{ fontSize: 12, fontWeight: 600,
          color: /not saved/.test(pdf.note) ? "#b91c1c" : "#15803d", paddingBottom: 9 }}>{pdf.note}</span>}
        <div style={{ marginLeft: "auto", fontSize: 12, color: "#64748b", paddingBottom: 9, textAlign: "right" }}>
          Red Bin portal records, saved per day every hour{meta.saved_at ? ` · last saved ${savedText(meta.saved_at)}` : ""}
        </div>
      </div>

      {res.err && <div style={{ ...note, color: "#b91c1c" }}>{res.err}</div>}
      {res.busy && !res.days && <div style={note}>Loading…</div>}
      {res.days && !res.days.length && !res.busy && (
        <div style={note}>No rejections saved for {scope} from {dmy(from)} to {dmy(to)}.</div>
      )}
      {res.days && res.days.length > 0 && (
        <div style={{ fontSize: 13, color: "#334155" }}>
          <b>{res.days.length}</b> day{res.days.length === 1 ? "" : "s"} · <b>{allRecords.length}</b> record
          {allRecords.length === 1 ? "" : "s"} · <b>{totalQty}</b> pcs rejected
        </div>
      )}
      {(res.days || []).map(d => (
        <div key={d.date} style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, overflow: "hidden" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "10px 14px", flexWrap: "wrap",
                        background: "#f8fafc", borderBottom: "1px solid #e2e8f0" }}>
            <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a" }}>{dmy(d.date)}</div>
            <div style={{ fontSize: 13, color: "#475569" }}>
              {d.records.length} record{d.records.length === 1 ? "" : "s"} · {d.qty} pcs
            </div>
            <div style={{ fontSize: 12, color: "#94a3b8" }}>saved {savedText(d.saved_at)}</div>
            <span style={{ flex: 1 }} />
            {pdf.day === d.date && pdf.note && <span style={{ fontSize: 12, fontWeight: 600,
              color: /not saved/.test(pdf.note) ? "#b91c1c" : "#15803d" }}>{pdf.note}</span>}
            <button onClick={() => setOpen(d)} style={{ ...inp, padding: "5px 12px", fontSize: 13, fontWeight: 700,
                                                       cursor: "pointer" }}>Report</button>
            <button data-export onClick={() => saveDay(d)} disabled={pdf.day === d.date && pdf.note === "Saving PDF…"}
                    style={{ ...btnStyle("#1e40af", false), padding: "5px 12px", fontSize: 13 }}>⬇ PDF</button>
          </div>
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 900 }}>
              <thead><tr>
                {["Time", "Shift", "Zone", "Line", "Machine / station", "Part", "Defect", "Due to", "Qty", "Status", ...(canDel ? [""] : [])]
                  .map(h => <th key={h} style={h === "Qty" ? { ...th, textAlign: "right" } : th}>{h}</th>)}
              </tr></thead>
              <tbody>
                {d.records.map(r => (
                  <tr key={r.id}>
                    <td style={{ ...td, whiteSpace: "nowrap" }}>{fmtDT(r.at).slice(11)}</td>
                    <td style={td}>{r.shift || "—"}</td>
                    <td style={td}>{zoneShort(r.zone_name)}</td>
                    <td style={td}>{r.line_name || "—"}</td>
                    <td style={td}>{r.machine || "—"}</td>
                    <td style={td}>{[r.part_code, r.part_name].filter(Boolean).join(" · ") || "—"}</td>
                    <td style={td}>{r.defect || "—"}</td>
                    <td style={td}>{DUE[r.due] || "Process"}</td>
                    <td style={{ ...td, textAlign: "right", fontWeight: 700 }}>{r.qty}</td>
                    <td style={td}><Badge status={r.status} /></td>
                    {canDel && (
                      <td style={{ ...td, width: 1 }}>
                        <button type="button" data-delete="icon" data-rej-del={r.id} disabled={delBusy === `${d.date}|${r.id}`}
                                title="Delete this record (admin; asks the delete password)" aria-label="Delete this record"
                                onClick={() => delRecord(d, r)}
                                style={{ background: "none", border: "none", padding: 4, cursor: "pointer", fontSize: 16 }}>
                          <TrashIcon /></button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
      {open && (
        <RejectionListReport title={dmy(open.date)} records={open.records} context={ctx}
                             sheetName="Line Rejection (saved daily)" token={token} z={10500}
                             onClose={() => setOpen(null)} />
      )}
    </div>
  );
}

// ── 2026-11-20 (operator): "CIN aur baaki sheets ke tab bhi historical me" ─────
// The typed-only sheets (Annual Safety, Q Chart, 5S, Std Work Monitoring + SWCT
// Daily) keep nothing but what people type / tick (mes_cb_doc_cell, no MES data),
// so their record IS the stored entries: these tabs read them straight from
// /api/control-board/cells (always current) and show them read-only.  CIN notes
// are permanent rows (mes_cb_cin + change log): the tab lists a line's notes of a
// month and opens one in the CIN format, read-only for every login.
const CELL_KINDS = {
  safety: { sheet: "annual-safety", scope: "year" },
  qchart: { sheet: "q-chart", scope: "fy" },
  "5s":   { sheet: "5s-daily", scope: "month" },
  swct:   { sheet: "std-work-monitor", scope: "month" },
};
const fyOfMonth = (m) => {
  const y = Number(m.slice(0, 4)), mo = Number(m.slice(5, 7));
  const s0 = mo >= 4 ? y : y - 1;
  return `${s0}-${String((s0 + 1) % 100).padStart(2, "0")}`;
};

function useLinePick(token) {
  const [lines, setLines] = useState([]);
  const [zone, setZone] = useState("ALL");
  const [lineId, setLineId] = useState("");
  useEffect(() => {
    let alive = true;
    api.get("/api/lines/", token)
      .then(ls => { if (alive) setLines(Array.isArray(ls) ? ls : []); })
      .catch(() => { if (alive) setLines([]); });
    return () => { alive = false; };
  }, [token]);
  const zoneOf = (l) => l?.zone_name || "No zone";
  const zones = useMemo(() => [...new Set(lines.map(zoneOf))].sort((a, b) => a.localeCompare(b)), [lines]);
  const shown = useMemo(() => lines.filter(l => zone === "ALL" || zoneOf(l) === zone)
    .slice().sort((a, b) => String(a.line_name || "").localeCompare(String(b.line_name || ""))), [lines, zone]);
  useEffect(() => { if (zone === "ALL" && zones.length) setZone(zones[0]); }, [zones]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!shown.length) return;
    if (!shown.some(l => String(l.id) === String(lineId))) setLineId(String(shown[0].id));
  }, [shown]);   // eslint-disable-line react-hooks/exhaustive-deps
  const line = lines.find(l => String(l.id) === String(lineId));
  const lineName = line ? (line.line_name || line.line_code || `Line ${line.id}`) : "";
  const lineOpts = useMemo(() => lines
    .map(l => ({ line_id: l.id, line_name: l.line_name || l.line_code || `Line ${l.id}`, zone_name: zoneOf(l) }))
    .sort((a, b) => a.zone_name.localeCompare(b.zone_name) || a.line_name.localeCompare(b.line_name)), [lines]);
  return { lines, zone, setZone, zones, shown, lineId, setLineId, line, lineName, lineOpts, zoneOf };
}

function PickBar({ p, month, setMonth, hint, extra = null }) {
  return (
    <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
      <label style={lbl}>Zone<br />
        <ZoneSelect allValue="ALL" value={p.zone} onChange={e => p.setZone(e.target.value)} style={inp}>
          {p.zone === "ALL" && <option value="ALL">Select zone</option>}
          {p.zones.map(z => <option key={z} value={z}>{z}</option>)}
        </ZoneSelect></label>
      <label style={lbl}>Line<br />
        <select value={p.lineId} onChange={e => p.setLineId(e.target.value)} style={{ ...inp, minWidth: 190 }}
                disabled={p.zone === "ALL"}>
          {p.shown.map(l => <option key={l.id} value={l.id}>{l.line_name || l.line_code || `Line ${l.id}`}</option>)}
        </select></label>
      <label style={lbl}>Month<br />
        <MonthSelect value={month} onChange={setMonth} style={inp} /></label>
      {extra}
      <div style={{ fontSize: 12, color: "#64748b", paddingBottom: 9 }}>{hint}</div>
    </div>
  );
}

export function CellSheetHistory({ kind }) {
  const { token, user } = useAuth();
  const canEdit = isAdminLogin(user);
  const [edit, setEdit] = useState(false);
  const [rev, doneEditing] = useReloadAfterEdit();
  const [delBusy, setDelBusy] = useState(false);
  const p = useLinePick(token);
  const [month, setMonth] = useState(thisMonth);
  const cfg = CELL_KINDS[kind] || CELL_KINDS["5s"];
  const sheet = ALL.find(s => s.key === cfg.sheet);
  const n = sheet ? ALL.indexOf(sheet) + 1 : 0;
  // 2026-12-12: zone variants (SWCT Daily: Seat Slider / Recliner) — only the picked line's, as on the Control Board
  const lineZone = p.line ? p.zoneOf(p.line) : "";
  const zoneVariants = sheet ? (DOCS[sheet.key] || []).filter(v => !v.match || v.match({
    zoneName: lineZone, hasLine: !!p.line, all: !p.line, isYRASS: !!p.line && /^YRA[\s_-]?SS$/i.test(String(p.line.line_name || "").trim()) })) : [];
  // 2026-12-24: SWCT = the line's SWCT group (Standard Data → SWCT) + every SWCT the month's entries were made on
  const isSw = !!sheet && sheet.key === "std-work-monitor";
  const swData = useSwct(token);
  const docs = isSw ? ["swct-monitor", "swct-daily"] : [...new Set(zoneVariants.map(v => v.cells).filter(Boolean))];
  const period = cfg.scope === "year" ? month.slice(0, 4) : cfg.scope === "fy" ? fyOfMonth(month) : month;
  const periodText = cfg.scope === "year" ? `Year ${period}` : cfg.scope === "fy" ? `FY ${period}` : monLabel(month);
  const want = p.lineId ? `${kind}|${p.lineId}|${period}` : "";
  const [res, setRes] = useState({ key: "", cells: null, busy: false, err: "" });
  useEffect(() => {
    if (!want || edit) return undefined;
    let alive = true;
    setRes(r => (r.key === want && r.cells ? r : { ...r, key: want, busy: true, err: "" }));
    Promise.all(docs.map(d => api.get(`/api/control-board/cells?doc=${encodeURIComponent(d)}&line_id=${p.lineId}`
                                      + `&period=${encodeURIComponent(period)}`, token)
      .then(r => [d, (r && r.cells) || {}, (r && r.info) || null])))
      // 2026-12-14 (operator: "isme zone line leader name kyon nahi aa raha hai historical data page par"): MES's
      // info (5S: zone / line / line leaders + each day's leader sign; Q Chart / Safety: the default-green days)
      // goes to the sheet as on the Control Board
      .then(trip => { if (alive) setRes({ key: want, cells: Object.fromEntries(trip.map(x => [x[0], x[1]])),
                                          info: Object.fromEntries(trip.map(x => [x[0], x[2]])), busy: false, err: "" }); })
      .catch(e => {
        if (!alive) return;
        const m = /403/.test(String(e && e.message)) ? "This line is not assigned to your login."
          : "Could not load the stored entries.";
        setRes({ key: want, cells: null, busy: false, err: m });
      });
    return () => { alive = false; };
  }, [want, rev, edit]);   // eslint-disable-line react-hooks/exhaustive-deps
  const cellsByDoc = res.key === want ? res.cells : null;
  const swKeys = isSw && cellsByDoc ? Object.values(cellsByDoc)
    .flatMap(c => Object.keys(c || {}).filter(k => c[k] !== null && c[k] !== "")) : null;
  // 25-Dec-2026: a zone without a line = that zone's SWCTs only (was every SWCT); All zones = every SWCT
  const swZone = !p.line && p.zone && p.zone !== "ALL";
  const swV = isSw ? swctVariants(swData, { lineId: p.line ? Number(p.line.id) : null, all: !p.line && !swZone, keys: swKeys,
                                            zoneLines: swZone ? p.lines.filter(l => p.zoneOf(l) === p.zone).map(l => Number(l.id)) : null }) : null;
  const variants = swV || zoneVariants;
  const filled = cellsByDoc ? Object.values(cellsByDoc)
    .reduce((a, c) => a + Object.values(c || {}).filter(v => v !== null && v !== "").length, 0) : 0;
  const docData = { "line-month": { lines: p.lineOpts, line_id: p.line ? p.line.id : null, month } };
  const onDataSelect = (_k, msg) => {
    if (msg && msg.line_id && String(msg.line_id) !== String(p.lineId)) {
      const l = p.lines.find(x => String(x.id) === String(msg.line_id));
      if (l && p.zone !== "ALL" && p.zoneOf(l) !== p.zone) p.setZone("ALL");
      p.setLineId(String(msg.line_id));
    }
    if (msg && msg.month && /^\d{4}-\d{2}$/.test(msg.month) && msg.month !== month) setMonth(msg.month);
  };
  const history = cellsByDoc ? { cellsByDoc, infoByDoc: res.info || {}, savedAt: "" } : null;
  const caption = sheet ? <>{sheet.side} side · Sheet {String(n).padStart(2, "0")} · {periodText} · entries as saved
    on the Control Board · read-only</> : null;
  return (
    <div style={{ display: "grid", gap: 14 }}>
      <PickBar p={p} month={month} setMonth={setMonth}
               extra={canEdit && !edit && p.lineId && variants.length ? (   // 24-12: none without a sheet
                 <>
                   <EditButton onClick={() => setEdit(true)} />
                   {filled > 0 && sheet && (
                     <DeleteButton busy={delBusy} label="Delete all" onClick={() => {
                       if (!window.confirm(`Clear everything entered on ${sheet.label} for ${p.lineName}, ${periodText}?\n\n`
                         + "This sheet has no separate saved copy: its entries are the record, so the Control Board "
                         + "sheet becomes blank for this period too. They are kept in a backup and can be restored on request.")) return;
                       runDelete(`/api/cb-history/cells?${docs.map(d => `doc=${encodeURIComponent(d)}`).join("&")}`
                                 + `&line_id=${p.lineId}&period=${encodeURIComponent(period)}`, token, setDelBusy,
                                 () => doneEditing(setEdit));
                     }} />
                   )}
                 </>
               ) : null}
               hint={`${periodText} · what was entered on the Control Board (always current) · Save PDF on the sheet`} />
      {edit && <EditBanner what={`${p.lineName} · ${periodText}`} onDone={() => doneEditing(setEdit)} />}
      {/* 24-12-2026: no sheet for the picked line's zone (e.g. SWCT on Loop Pipe) = the Control Board's note */}
      {p.lineId && sheet && !variants.length && (!isSw || cellsByDoc || edit) ? (
        <div style={note}>{DOC_NOTES[sheet.key] || "Format not added for this line yet."}</div>
      ) : edit && p.lineId && sheet ? (
        <SheetDoc key={`e:${kind}`} sheet={sheet} n={n} variants={variants} zoneName={p.line ? p.zoneOf(p.line) : ""}
                  fileTag={`${p.lineName} - ${periodText}`} token={token} docData={docData}
                  onDataSelect={onDataSelect} onClose={() => {}} noClose adminEdit
                  pageSel={{ line_id: p.line ? Number(p.line.id) : null, date: `${month}-01`, line_name: p.line ? p.line.line_name : "" }} />
      )
        : res.err && res.key === want ? <div style={{ ...note, color: "#b91c1c" }}>{res.err}</div>
        : !p.lineId ? <div style={note}>{p.lines.length ? "Select a line." : "No lines available for this login."}</div>
        : !cellsByDoc ? <div style={note}>Loading…</div>
        : (
          <>
            {filled === 0 && (
              <div style={{ ...note, padding: 10 }}>Nothing entered for {p.lineName} in {periodText} yet.</div>
            )}
            {sheet && (
              <SheetDoc key={`c:${kind}`} sheet={sheet} n={n} variants={variants} zoneName={p.line ? p.zoneOf(p.line) : ""}
                        fileTag={`${p.lineName} - ${periodText}`} token={token} docData={docData}
                        onDataSelect={onDataSelect} onClose={() => {}} history={history} noClose
                        pageSel={{ line_id: p.line ? Number(p.line.id) : null, date: `${month}-01`, line_name: p.line ? p.line.line_name : "" }} caption={caption} />
            )}
          </>
        )}
    </div>
  );
}

// ── 2026-12-12: Skill Matrix, one saved copy per 3-month revision ──────────────
// Operator: "yeh sheet every 3 month me revise hoti hai toh every 3 month pe historical data me save ho jaye starting apr".
// cb_history.py keeps the copy of the running revision up to date (after every save, and hourly) and leaves it as it was
// once the next revision starts: the sheet's entries of that financial year + its signs (PREPARED / CHECKED / APPROVED BY
// of that revision, SIGN. per month).
const Q_NAME = { "04": "Apr – Jun", "07": "Jul – Sep", "10": "Oct – Dec", "01": "Jan – Mar" };
const qLabel = (m) => (m ? `${Q_NAME[m.slice(5, 7)] || m.slice(5, 7)} ${m.slice(0, 4)}` : "");
const qOfDate = (d) => `${d.getFullYear()}-${String(Math.floor(d.getMonth() / 3) * 3 + 1).padStart(2, "0")}`;
const qBack = (q, k) => { let y = Number(q.slice(0, 4)), m = Number(q.slice(5, 7)) - 3 * k;
  while (m < 1) { m += 12; y -= 1; } return `${y}-${String(m).padStart(2, "0")}`; };
export function SkillMatrixHistory() {
  const { token, user } = useAuth();
  const canEdit = isAdminLogin(user);
  const [edit, setEdit] = useState(false);
  const [rev, doneEditing] = useReloadAfterEdit();
  const [delBusy, setDelBusy] = useState(false);
  const p = useLinePick(token);
  const qNow = qOfDate(new Date());
  const [quarter, setQuarter] = useState(qNow);
  const [saved, setSaved] = useState([]);
  // 2026-12-23: a Seat Slider / Recliner / Sub Assembly line has two Skill Matrices (one per crew) — Sheet 1 / Sheet 2,
  // each with its own copies ("skill" / "skill2"); the label says which shift each crew is on this week
  const [smInfo, setSmInfo] = useState({ key: "", data: null });
  useEffect(() => {
    if (!p.lineId) return undefined;
    let alive = true;
    api.get(`/api/control-board/skill-matrix/sheets?line_id=${p.lineId}`, token)
      .then(r => { if (alive) setSmInfo({ key: String(p.lineId), data: r || null }); })
      .catch(() => { if (alive) setSmInfo({ key: String(p.lineId), data: null }); });
    return () => { alive = false; };
  }, [p.lineId, token]);
  const smData = smInfo.key === String(p.lineId) ? smInfo.data : null;
  const smTwo = !!(smData && smData.two);
  const [smPick, setSmPick] = useState({ line: "", no: 1 });
  const smNo = smTwo && smPick.line === String(p.lineId) && smPick.no === 2 ? 2 : 1;
  const setSmNo = (n) => setSmPick({ line: String(p.lineId), no: Number(n) === 2 ? 2 : 1 });
  const copySheet = smNo === 2 ? "skill2" : "skill";
  const smShift = (n) => (smData && smData.sheets && smData.sheets[String(n)] && smData.sheets[String(n)].shift) || "";
  useEffect(() => {
    if (!p.lineId) { setSaved([]); return undefined; }
    let alive = true;
    api.get(`/api/cb-history/months?sheet=${copySheet}&line_id=${p.lineId}`, token)
      .then(r => { if (alive) setSaved(Array.isArray(r) ? r : []); })
      .catch(() => { if (alive) setSaved([]); });
    return () => { alive = false; };
  }, [p.lineId, token, rev, copySheet]);
  const want = p.lineId ? `${p.lineId}|${quarter}|${copySheet}` : "";
  const [doc, setDoc] = useState({ key: "", data: null, savedAt: null, busy: false, err: "" });
  useEffect(() => {
    if (!want || edit) return undefined;
    let alive = true;
    setDoc(d => (d.key === want && d.data ? d : { ...d, key: want, busy: true, err: "" }));
    api.get(`/api/cb-history/sheet?sheet=${copySheet}&line_id=${p.lineId}&month=${quarter}`, token)
      .then(r => { if (alive) setDoc({ key: want, data: r && r.data, savedAt: r && r.saved_at, busy: false, err: "" }); })
      .catch(e => {
        if (!alive) return;
        const m = /403/.test(String(e && e.message)) ? "This line is not assigned to your login."
          : /400|404|Not Found/i.test(String(e && e.message)) ? "Saved Skill Matrix copies appear after the next MES-API restart."
          : "Could not load the saved sheet.";
        setDoc({ key: want, data: null, savedAt: null, busy: false, err: m });
      });
    return () => { alive = false; };
  }, [want, rev, edit]);   // eslint-disable-line react-hooks/exhaustive-deps
  const sheet = ALL.find(s => s.key === "skill-matrix");
  const n = sheet ? ALL.indexOf(sheet) + 1 : 0;
  const variants = sheet ? (DOCS[sheet.key] || []) : [];
  const data = doc.key === want ? doc.data : null;
  const docData = { "line-month": { lines: p.lineOpts, line_id: p.line ? p.line.id : null, month: quarter } };
  const onDataSelect = (_k, msg) => {
    if (msg && msg.line_id && String(msg.line_id) !== String(p.lineId)) {
      const l = p.lines.find(x => String(x.id) === String(msg.line_id));
      if (l && p.zone !== "ALL" && p.zoneOf(l) !== p.zone) p.setZone("ALL");
      p.setLineId(String(msg.line_id));
    }
  };
  const history = data ? { cellsByDoc: { "skill-matrix": data.cells || {} }, smSigns: data.signs || null,
                           savedAt: savedText(doc.savedAt) } : null;
  const quarters = [...new Set([...Array.from({ length: 8 }, (_, i) => qBack(qNow, i)), ...saved.map(x => x.month)])]
    .sort().reverse();
  const pageSel = { line_id: p.line ? Number(p.line.id) : null, date: `${quarter}-01`, line_name: p.line ? p.line.line_name : "" };
  const zoneName = p.line ? p.zoneOf(p.line) : "";
  const fileTag = `${p.lineName}${smTwo ? ` - Sheet ${smNo}` : ""} - ${qLabel(quarter)}`;
  return (
    <div style={{ display: "grid", gap: 14 }}>
      <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <label style={lbl}>Zone<br />
          <ZoneSelect allValue="ALL" value={p.zone} onChange={e => p.setZone(e.target.value)} style={inp}>
            {p.zone === "ALL" && <option value="ALL">Select zone</option>}
            {p.zones.map(z => <option key={z} value={z}>{z}</option>)}
          </ZoneSelect></label>
        <label style={lbl}>Line<br />
          <select value={p.lineId} onChange={e => p.setLineId(e.target.value)} style={{ ...inp, minWidth: 190 }} disabled={p.zone === "ALL"}>
            {p.shown.map(l => <option key={l.id} value={l.id}>{l.line_name || l.line_code || `Line ${l.id}`}</option>)}
          </select></label>
        {smTwo && (
          <label style={lbl}>Sheet (crew)<br />
            <select value={smNo} onChange={e => setSmNo(e.target.value)} style={{ ...inp, minWidth: 170 }} data-smh-sheet>
              {[1, 2].map(n => <option key={n} value={n}>{`Sheet ${n}`}{smShift(n) ? ` · Shift ${smShift(n)} this week` : ""}</option>)}
            </select></label>
        )}
        <label style={lbl}>Revision (3 months)<br />
          <select value={quarter} onChange={e => setQuarter(e.target.value)} style={{ ...inp, minWidth: 150 }} data-smh-q>
            {quarters.map(q => <option key={q} value={q}>{qLabel(q)}</option>)}
          </select></label>
        {canEdit && !edit && p.lineId && <EditButton onClick={() => setEdit(true)} />}
        {canEdit && !edit && data && sheet && (
          <DeleteButton busy={delBusy} label="Delete all" onClick={() => {
            if (!window.confirm(`Delete the saved Skill Matrix copy of ${p.lineName}${smTwo ? ` (Sheet ${smNo})` : ""} for ${qLabel(quarter)}?\n\n`
              + "The live sheet is not changed. The copy is kept in a backup and can be restored on request. "
              + "The hourly save does not bring it back; a change on that sheet during this revision does.")) return;
            runDelete(`/api/cb-history/copy?sheet=${copySheet}&line_id=${p.lineId}&month=${quarter}`, token, setDelBusy,
                      () => doneEditing(setEdit));
          }} />
        )}
        <div style={{ fontSize: 12, color: "#64748b", paddingBottom: 9 }}>
          One copy per revision (Apr – Jun, Jul – Sep, Oct – Dec, Jan – Mar), kept up to date during it · Save PDF on the sheet
        </div>
      </div>
      {edit && <EditBanner what={`${p.lineName}${smTwo ? ` · Sheet ${smNo}` : ""} · financial year of ${qLabel(quarter)}`} onDone={() => doneEditing(setEdit)} />}
      {saved.length > 0 && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span style={{ fontSize: 12, fontWeight: 700, color: "#475569", marginRight: 4 }}>Saved revisions:</span>
          {saved.map(m => (
            <button key={m.month} onClick={() => setQuarter(m.month)} title={`Saved ${savedText(m.saved_at)}`} data-smh-chip={m.month}
                    style={{ border: `1px solid ${m.month === quarter ? "#1e40af" : "#cbd5e1"}`, borderRadius: 999,
                             padding: "3px 11px", fontSize: 12, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                             background: m.month === quarter ? "#1e40af" : "#fff", color: m.month === quarter ? "#fff" : "#334155" }}>
              {qLabel(m.month)}</button>
          ))}
        </div>
      )}
      {edit && p.lineId && sheet ? (
        <SheetDoc key="e:skill" sheet={sheet} n={n} variants={variants} zoneName={zoneName} fileTag={fileTag} token={token}
                  docData={docData} onDataSelect={onDataSelect} onClose={() => {}} noClose adminEdit pageSel={pageSel}
                  smSheet={smTwo ? smNo : 1} onSmSheet={setSmNo} />
      )
        : doc.err && doc.key === want ? <div style={{ ...note, color: "#b91c1c" }}>{doc.err}</div>
        : !p.lineId ? <div style={note}>{p.lines.length ? "Select a line." : "No lines available for this login."}</div>
        : doc.busy && doc.key === want ? <div style={note}>Loading…</div>
        : !data ? (
          <div style={note}>
            No saved Skill Matrix of {p.lineName}{smTwo ? ` (Sheet ${smNo})` : ""} for {qLabel(quarter)}. A copy is saved from 12-Dec-2026 for every
            revision in which something is entered on the line's sheet.
          </div>
        ) : sheet ? (
          <SheetDoc key="h:skill" sheet={sheet} n={n} variants={variants} zoneName={zoneName} fileTag={fileTag} token={token}
                    docData={docData} onDataSelect={onDataSelect} onClose={() => {}} history={history} noClose pageSel={pageSel}
                    smSheet={smTwo ? smNo : 1} onSmSheet={setSmNo}
                    caption={<>{sheet.side} side · Sheet {String(n).padStart(2, "0")}{smTwo ? ` · crew Sheet ${smNo}` : ""} · revision {qLabel(quarter)} · saved copy · read-only</>} />
        ) : null}
    </div>
  );
}

const CIN_CLR = {
  A_PENDING:    ["#fef2f2", "#b91c1c", "#fecaca"],
  QA_PENDING:   ["#fffbeb", "#b45309", "#fde68a"],
  OPEN:         ["#f0fdf4", "#15803d", "#bbf7d0"],
  END_PENDING:  ["#eff6ff", "#1d4ed8", "#bfdbfe"],
  CLOSED:       ["#f1f5f9", "#334155", "#cbd5e1"],
  CANCELLED:    ["#f8fafc", "#94a3b8", "#e2e8f0"],
  NOT_REQUIRED: ["#f8fafc", "#64748b", "#e2e8f0"],
};

export function CinHistory() {
  const { token, user } = useAuth();
  const canEdit = isAdminLogin(user);
  const [edit, setEdit] = useState(false);
  const [rev, doneEditing] = useReloadAfterEdit();
  const [delBusy, setDelBusy] = useState(false);
  const p = useLinePick(token);
  const [month, setMonth] = useState(thisMonth);
  const [list, setList] = useState({ key: "", items: null, err: "" });
  const [picked, setPicked] = useState(null);
  const want = p.lineId ? `${p.lineId}|${month}` : "";
  const [lastWant, setLastWant] = useState(want);
  if (lastWant !== want) { setLastWant(want); setPicked(null); }
  useEffect(() => {
    if (!want) return undefined;
    let alive = true;
    setList(l => (l.key === want && l.items ? l : { key: want, items: null, err: "" }));
    // the notes list reaches back up to 400 days from today: enough to cover the month picked
    const days = Math.min(400, Math.max(1, Math.ceil((Date.now() - new Date(`${month}-01T00:00:00`).getTime()) / 86400000) + 1));
    api.get(`/api/control-board/cin?status=all&days=${days}&line_id=${p.lineId}`, token)
      .then(r => {
        if (!alive) return;
        const items = ((r && r.items) || []).filter(x => String(x.date || "").slice(0, 7) === month)
          .sort((a, b) => String(a.date).localeCompare(String(b.date)) || a.id - b.id);
        setList({ key: want, items, err: "" });
      })
      .catch(() => { if (alive) setList({ key: want, items: [], err: "Could not load the notes." }); });
    return () => { alive = false; };
  }, [want, rev]);   // eslint-disable-line react-hooks/exhaustive-deps
  const items = list.key === want ? list.items : null;
  return (
    <div style={{ display: "grid", gap: 14 }}>
      <PickBar p={p} month={month} setMonth={setMonth}
               extra={canEdit && p.lineId ? (
                 <>
                   {!edit && <EditButton onClick={() => setEdit(true)} />}
                   {(items || []).length > 0 && (
                     <DeleteButton busy={delBusy} label={`Delete all (${items.length})`} onClick={() => {
                       const blocked = items.filter(i => i.del_block);
                       if (blocked.length === items.length) {
                         window.alert(`None of these notes can be deleted yet.\n\n${blocked[0].del_block}`); return;
                       }
                       if (!window.confirm(`Delete all ${items.length - blocked.length} Change Information Notes of ${p.lineName} `
                         + `in ${monLabel(month)}?` + (blocked.length ? `\n\n${blocked.length} still required by MES will be kept: `
                         + blocked.map(i => i.no).join(", ") + "." : "")
                         + "\n\nThey are kept in a backup and can be restored on request.")) return;
                       runDeleteAll(`/api/cb-history/cin?line_id=${p.lineId}&month=${month}`, token, setDelBusy,
                                    () => { setPicked(null); doneEditing(setEdit); });
                     }} />
                   )}
                 </>
               ) : null}
               hint={edit ? "Click a note to open it for correction · Save PDF on the note"
                          : "Change Information Notes of the line in the month · click one to open it (read-only) · Save PDF on the note"} />
      {edit && <EditBanner what={`${p.lineName} · CIN notes of ${monLabel(month)}`} onDone={() => doneEditing(setEdit)} />}
      {!p.lineId ? <div style={note}>{p.lines.length ? "Select a line." : "No lines available for this login."}</div>
        : list.err && list.key === want ? <div style={{ ...note, color: "#b91c1c" }}>{list.err}</div>
        : items === null ? <div style={note}>Loading…</div>
        : !items.length ? <div style={note}>No Change Information Note for {p.lineName} in {monLabel(month)}.</div>
        : (
          <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }}>
              <thead><tr>
                {["Note", "Date (shift)", "Operator", "Process", "Why", "Part A", "Part B (Quality)", "Status", ...(canEdit ? [""] : [])].map(h => <th key={h} style={th}>{h}</th>)}
              </tr></thead>
              <tbody>
                {items.map(x => {
                  const c = CIN_CLR[x.status] || CIN_CLR.CLOSED, on = String(x.id) === String(picked);
                  return (
                    <tr key={x.id} onClick={() => setPicked(x.id)} style={{ cursor: "pointer", background: on ? "#eff6ff" : "transparent" }}>
                      <td style={{ ...td, fontWeight: 700, whiteSpace: "nowrap" }}>{x.no}</td>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>{x.label || dmy(x.date)}</td>
                      <td style={td}>{x.who || (x.source === "MANUAL" ? "Raised by hand" : "—")}</td>
                      <td style={td}>{x.process || "—"}</td>
                      <td style={{ ...td, color: "#475569" }}>{x.reason_text || "—"}</td>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>{x.part_a_by ? `${x.part_a_by}${x.part_a_at ? ` · ${savedText(x.part_a_at)}` : ""}` : "—"}</td>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>{x.part_b_by ? `${x.part_b_by}${x.part_b_at ? ` · ${savedText(x.part_b_at)}` : ""}` : "—"}</td>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>
                        <span style={{ background: c[0], color: c[1], border: `1px solid ${c[2]}`, borderRadius: 999,
                                       padding: "2px 9px", fontSize: 12, fontWeight: 700 }}>{x.status_text}</span>
                      </td>
                      {canEdit && (
                        <td style={{ ...td, width: 1 }}>
                          <button type="button" data-delete={x.del_block ? undefined : "icon"} data-cin-del={x.id}
                                  disabled={delBusy}
                                  title={x.del_block ? `Cannot be deleted yet: ${x.del_block}` : "Delete this note (admin; asks the delete password)"}
                                  aria-label={`Delete ${x.no}`}
                                  onClick={e => {
                                    e.stopPropagation();
                                    // 2026-12-02: the server's reason, before the password prompt
                                    if (x.del_block) { window.alert(`${x.no} cannot be deleted yet.\n\n${x.del_block}`); return; }
                                    if (!window.confirm(`Delete ${x.no} (${x.label || dmy(x.date)})?\n\n`
                                      + "It is kept in a backup and can be restored on request.")) return;
                                    runDelete(`/api/cb-history/cin/${x.id}`, token, setDelBusy,
                                              () => { if (String(picked) === String(x.id)) setPicked(null); doneEditing(setEdit); });
                                  }}
                                  style={{ ...rowDelStyle, color: x.del_block ? "#cbd5e1" : undefined }}>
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
      {/* 2026-12-23 (operator): a clicked note opens in a pop-up over the list (it opened below the list) */}
      {picked && (
        <div role="dialog" aria-label="Change Information Note" data-cin-pop=""
             style={{ position: "fixed", inset: 0, zIndex: 10500, background: "rgba(15,23,42,.55)", overflow: "auto",
                      padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 12px) 12px 12px" }}>
          <div style={{ maxWidth: 1180, margin: "0 auto" }}>
            <SheetDoc key={`cin:${picked}:${edit ? "e" : "r"}`} sheet={CIN_SHEET} n={0} variants={CIN_VARIANTS} token={token}
                      cinId={Number(picked)} cinReadOnly={!edit} adminEdit={edit} onClose={() => setPicked(null)} />
          </div>
        </div>
      )}
    </div>
  );
}


// ── 2026-12-05 (operator): "save hand type OJT in historical data okay with zone line etc filter" ──
// Every OJT of the line in the month: typed by hand on CIN & OJT (its line picked above the sheet) or
// attached to a CIN (the CIN's line).  Zone / Line / Month + Type filters; a click opens the sheet
// read-only.  The records are the OJT's own (/api/ojt, the login's lines), so a save shows at once.
export function OjtHistory() {
  const { token, user } = useAuth();
  const canDel = isAdminLogin(user);                 // 2026-12-14: Delete on every Historical tab (admin)
  // 2026-12-23 (operator): a saved OJT is read-only here for every login; the admin corrects one only
  // after ✎ Edit (as on the CIN tab)
  const canEdit = isAdminLogin(user);
  const [edit, setEdit] = useState(false);
  const [delBusy, setDelBusy] = useState(null);
  const [rev, setRev] = useState(0);
  const p = useLinePick(token);
  const [month, setMonth] = useState(thisMonth);
  const [kind, setKind] = useState("all");
  const [all, setAll] = useState(null);
  const [err, setErr] = useState("");
  const [open, setOpen] = useState(null);
  useEffect(() => {
    let alive = true;
    api.get("/api/ojt", token)
      .then(r => { if (alive) setAll((r && r.items) || []); })
      .catch(() => { if (alive) { setAll([]); setErr("Could not load the OJT records."); } });
    return () => { alive = false; };
  }, [token, rev]);
  const delOjt = (x, e) => {
    e.stopPropagation();
    if (!window.confirm(`Delete the OJT record "${x.training_subjects || "(no subject)"}"`
      + `${x.date_of_training ? ` of ${dmy(x.date_of_training)}` : ""}?\n\n`
      + (x.cin_no ? `It is attached to ${x.cin_no}; MES will not attach it again. ` : "")
      + "It is kept in a backup and can be restored on request.")) return;
    runDelete(`/api/ojt/${x.id}`, token, b => setDelBusy(b ? x.id : null), () => { setOpen(null); setRev(r => r + 1); });
  };
  const items = useMemo(() => (all || [])
    .filter(x => String(x.line_id || "") === String(p.lineId) && String(x.date_of_training || "").slice(0, 7) === month
                 && (kind === "all" || (kind === "hand" ? !x.cin_id : !!x.cin_id)))
    .sort((a, b) => String(a.date_of_training).localeCompare(String(b.date_of_training)) || a.id - b.id), [all, p.lineId, month, kind]);
  return (
    <div style={{ display: "grid", gap: 14 }}>
      <PickBar p={p} month={month} setMonth={setMonth}
               extra={(
                 <>
                 <label style={lbl}>Type<br />
                   <select value={kind} onChange={e => setKind(e.target.value)} style={inp} data-ojt-kind="">
                     <option value="all">All OJT</option>
                     <option value="hand">Typed by hand</option>
                     <option value="cin">Attached to a CIN</option>
                   </select></label>
                 {canEdit && p.lineId && !edit && <EditButton onClick={() => setEdit(true)} />}
                 {canDel && items.length > 0 && (
                   <DeleteButton busy={delBusy === "all"} label={`Delete all (${items.length})`} onClick={() => {
                     const att = items.filter(x => x.cin_id).length;
                     if (!window.confirm(`Delete all ${items.length} OJT records shown (${p.lineName}, ${monLabel(month)})?\n\n`
                       + (att ? `${att} are attached to a CIN; MES will not attach them again. ` : "")
                       + "They are kept in a backup and can be restored on request.")) return;
                     runDeleteAll(`/api/ojt?ids=${items.map(x => x.id).join(",")}`, token, b => setDelBusy(b ? "all" : null),
                                  () => { setOpen(null); setRev(r => r + 1); });
                   }} />
                 )}
                 </>
               )}
               hint={edit ? "Click an OJT to open it for correction · Update saves it"
                          : "On Job Training records of the line in the month · click one to open it (read-only)"} />
      {edit && <EditBanner what={`${p.lineName} · OJT records of ${monLabel(month)}`} note="open an OJT, correct it and press Update."
                           onDone={() => { setEdit(false); setOpen(null); setRev(r => r + 1); }} />}
      {!p.lineId ? <div style={note}>{p.lines.length ? "Select a line." : "No lines available for this login."}</div>
        : err ? <div style={{ ...note, color: "#b91c1c" }}>{err}</div>
        : all === null ? <div style={note}>Loading…</div>
        : !items.length ? <div style={note}>No OJT for {p.lineName} in {monLabel(month)}{kind === "hand" ? " typed by hand" : kind === "cin" ? " attached to a CIN" : ""}.</div>
        : (
          <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }} data-ojt-hist="">
              <thead><tr>
                {["Date", "Training subjects", "Trainer", "Employees", "Type", "Saved by", ...(canDel ? [""] : [])].map(h => <th key={h} style={th}>{h}</th>)}
              </tr></thead>
              <tbody>
                {items.map(x => (
                  <tr key={x.id} onClick={() => setOpen(x.id)} style={{ cursor: "pointer" }} title={edit ? "Open the OJT to correct it" : "Open the OJT (read-only)"}>
                    <td style={{ ...td, whiteSpace: "nowrap", fontWeight: 700 }}>{dmy(x.date_of_training) || "—"}</td>
                    <td style={td}>{x.training_subjects || "—"}</td>
                    <td style={{ ...td, whiteSpace: "nowrap" }}>{x.trainer || "—"}</td>
                    <td style={{ ...td, textAlign: "center" }}>{x.count}</td>
                    <td style={{ ...td, whiteSpace: "nowrap" }}>
                      {x.cin_no
                        ? <span style={{ background: "#fdf4ff", color: "#a21caf", border: "1px solid #f0abfc", borderRadius: 999, padding: "2px 9px", fontSize: 12, fontWeight: 700 }}>{x.cin_no}</span>
                        : <span style={{ background: "#eff6ff", color: "#1e3a8a", border: "1px solid #bfdbfe", borderRadius: 999, padding: "2px 9px", fontSize: 12, fontWeight: 700 }}>Typed by hand</span>}
                    </td>
                    <td style={{ ...td, whiteSpace: "nowrap", color: "#475569" }}>
                      {x.cin_id ? "MES" : (x.created_by || "—")}{x.created_at ? ` · ${savedText(x.created_at)}` : ""}</td>
                    {canDel && (
                      <td style={{ ...td, width: 1 }}>
                        <button type="button" data-delete="icon" data-ojt-del={x.id} disabled={delBusy === x.id}
                                title="Delete this OJT record (admin; asks the delete password)" aria-label="Delete this OJT record"
                                onClick={e => delOjt(x, e)}
                                style={{ background: "none", border: "none", padding: 4, cursor: "pointer", fontSize: 16 }}>
                          <TrashIcon /></button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      {open && <OjtModal key={`${open}:${edit ? "e" : "r"}`} id={open} token={token} readOnly={!(canEdit && edit)} editOld={canEdit && edit}
                         onClose={() => { setOpen(null); if (edit) setRev(r => r + 1); }} />}
    </div>
  );
}


// ── 2026-11-20 (operator): "hourly sheet ko bhi historical data me auto save
// karwa de, shift end pe complete hourly sheet save ho jaye" ──────────────────
// The MES-API saves every line's Hourly Sheet 10 min after the shift ends and once
// more 10 min after the next shift starts (overtime in the gap), as the answers
// the sheet itself asks for (routers/peff_history.py).  peff-sheet.html?hist=1
// replays them: same format, read-only, Save PDF as on the live sheet.
export function HourlySheetHistory() {
  const { token, user } = useAuth();
  const canEdit = isAdminLogin(user);
  const [edit, setEdit] = useState(false);
  const [rev, doneEditing] = useReloadAfterEdit();
  const [delBusy, setDelBusy] = useState(false);
  const p = useLinePick(token);
  const [month, setMonth] = useState(thisMonth);
  const [res, setRes] = useState({ key: "", items: null, err: "" });
  const [pick, setPick] = useState(null);
  const want = p.lineId ? `${p.lineId}|${month}` : "";
  const [lastWant, setLastWant] = useState(want);
  if (lastWant !== want) { setLastWant(want); setPick(null); }
  useEffect(() => {
    if (!want) return undefined;
    let alive = true;
    api.get(`/api/peff-history/list?line_id=${p.lineId}&month=${month}`, token)
      .then(r => { if (alive) setRes({ key: want, items: Array.isArray(r) ? r : [], err: "" }); })
      .catch(e => {
        if (!alive) return;
        const m = /404|Not Found/i.test(String(e && e.message))
          ? "Saved Hourly Sheets appear after the next MES-API restart." : "Could not load the saved Hourly Sheets.";
        setRes({ key: want, items: [], err: m });
      });
    return () => { alive = false; };
  }, [want, rev]);   // eslint-disable-line react-hooks/exhaustive-deps
  const items = res.key === want ? res.items : null;
  const cur = (pick && items && items.find(x => x.date === pick.date && x.shift === pick.shift))
    || (items && items[0]) || null;
  const byDate = useMemo(() => {
    const m = new Map();
    (items || []).forEach(x => { if (!m.has(x.date)) m.set(x.date, []); m.get(x.date).push(x); });
    return [...m.entries()];
  }, [items]);
  // edit=1: the same saved sheet with typing on — typed entries save 5 s after
  // typing (as on the live sheet) and the copy is rebuilt from them; rev reloads it
  const src = cur && p.lineId
    ? `/peff-sheet.html?hist=1&line_id=${p.lineId}&date=${cur.date}&shift=${cur.shift}${edit ? "&edit=1" : ""}&r=${rev}` : "";
  return (
    <div style={{ display: "grid", gap: 14 }}>
      <PickBar p={p} month={month} setMonth={setMonth}
               extra={canEdit && cur ? (
                 <>
                   {!edit && <EditButton onClick={() => setEdit(true)} />}
                   {!edit && (
                     <DeleteButton busy={delBusy} label={`Delete all (${items.length})`} onClick={() => {
                       if (!window.confirm(`Delete all ${items.length} saved Hourly Sheets of ${p.lineName} in ${monLabel(month)}?\n\n`
                         + "The typed entries and the MES data are not changed. The copies are kept in a backup and can be "
                         + "restored on request; the shift-end save does not bring them back.")) return;
                       runDeleteAll(`/api/peff-history/copies?line_id=${p.lineId}&month=${month}`, token,
                                    setDelBusy, () => { setPick(null); doneEditing(setEdit); });
                     }} />
                   )}
                 </>
               ) : null}
               hint="Saved 10 min after each shift ends, updated once more when the next shift starts (overtime) · Save PDF on the sheet" />
      {edit && cur && (
        <EditBanner what={`${p.lineName} · ${dmy(cur.date)} · Shift ${cur.shift}`}
                    note="type into the sheet; each entry is saved 5 s after typing and the saved copy updates a few seconds later."
                    onDone={() => doneEditing(setEdit)} />
      )}
      {!p.lineId ? <div style={note}>{p.lines.length ? "Select a line." : "No lines available for this login."}</div>
        : res.err && res.key === want ? <div style={{ ...note, color: "#b91c1c" }}>{res.err}</div>
        : items === null ? <div style={note}>Loading…</div>
        : !items.length ? (
          <div style={note}>
            No saved Hourly Sheet of {p.lineName} in {monLabel(month)}. Sheets are saved at every shift end
            (a shift in which the line did not run is not saved).
          </div>
        ) : (
          <>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {byDate.map(([d, xs]) => (
                <div key={d} style={{ display: "flex", alignItems: "center", gap: 4, padding: "3px 4px 3px 9px",
                                      border: "1px solid #e2e8f0", borderRadius: 999, background: "#fff" }}>
                  <span style={{ fontSize: 12, fontWeight: 700, color: "#475569", marginRight: 2 }}>{dmy(d).slice(0, 5)}</span>
                  {xs.map(x => {
                    const on = cur && cur.date === x.date && cur.shift === x.shift;
                    const ok = x.totals && x.totals.ok != null ? Number(x.totals.ok).toLocaleString("en-IN") : "";
                    return (
                      <button key={x.shift} onClick={() => setPick({ date: x.date, shift: x.shift })}
                              title={`${dmy(x.date)} · Shift ${x.shift}${ok ? ` · ${ok} OK` : ""} · saved ${savedText(x.saved_at)}`}
                              style={{ border: `1px solid ${on ? "#1e40af" : "#cbd5e1"}`, borderRadius: 999,
                                       padding: "2px 9px", fontSize: 12, fontWeight: 700, cursor: "pointer",
                                       fontFamily: "inherit", background: on ? "#1e40af" : "#f8fafc",
                                       color: on ? "#fff" : "#334155" }}>{x.shift}</button>
                    );
                  })}
                </div>
              ))}
            </div>
            {cur && (
              <div style={{ fontSize: 12.5, color: "#475569" }}>
                <b style={{ color: "#0f172a" }}>{p.lineName} · {dmy(cur.date)} · Shift {cur.shift}</b>
                {cur.totals && cur.totals.ok != null ? ` · ${Number(cur.totals.ok).toLocaleString("en-IN")} OK` : ""}
                {` · saved ${savedText(cur.saved_at)}`}
                {cur.final ? " · read-only" : " · overtime is added when the next shift starts · read-only"}
                {canEdit && !edit && (
                  <button type="button" data-delete="icon" data-peff-del={`${cur.date}|${cur.shift}`} disabled={delBusy}
                          title="Delete this saved shift (admin; asks the delete password)" aria-label="Delete this saved shift"
                          onClick={() => {
                            if (!window.confirm(`Delete the saved Hourly Sheet of ${p.lineName}, ${dmy(cur.date)} shift ${cur.shift}?\n\n`
                              + "The typed entries and the MES data are not changed. The copy is kept in a backup and can be "
                              + "restored on request; the shift-end save does not bring it back.")) return;
                            runDelete(`/api/peff-history/copy?line_id=${p.lineId}&date=${cur.date}&shift=${cur.shift}`, token,
                                      setDelBusy, () => { setPick(null); doneEditing(setEdit); });
                          }}
                          style={{ ...rowDelStyle, fontSize: 15, verticalAlign: "middle", marginLeft: 6 }}>
                    <TrashIcon /></button>
                )}
              </div>
            )}
            {src && (
              <iframe key={src} src={src} title="Saved Hourly Sheet"
                      style={{ width: "100%", height: "calc(100vh - 150px)", minHeight: 640, border: "1px solid #e2e8f0",
                               borderRadius: 12, background: "#fff" }} />
            )}
          </>
        )}
    </div>
  );
}

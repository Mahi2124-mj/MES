// pages/ControlBoard.jsx — Control Board (2026-11-04)
//
// The line-side control board documents as one page: a button per sheet
// (front side + back side of the board) with Date / Zone / Line filters.
// UI demo only (operator: "pehle ye ui me sari sheets k demo box bna de") —
// each sheet opens a placeholder sheet area; the real formats and data come
// later.  Nothing is saved; the only API read is the line list for the filter.
// 2026-11-04 — the operator's HTML formats (EOL/Control_Board_Docs, copied to
// public/control-board-docs/) open in a sandboxed frame for the sheets that
// have one; the rest keep the placeholder.  Entries in a format are not saved.
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import RejectDialog from "../components/RejectDialog";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import { snapshotPdf, saveFile, appDownload, inWebViewApp, safeName } from "../utils/cbPdf";
import { usePanelFit } from "../utils/panelFit";
import { RejectionListReport } from "../components/RejectionSummary";
import { OjtModal } from "../components/OjtRecords";
import SignPad from "../components/SignPad";
import { approveMode } from "../utils/signMode";
import DateInput from "../components/DateInput";
import { smBuild } from "../utils/skillMatrix";
import { TR_INR, trKey, trParse, trPartQ, trSheetLines } from "../utils/trackSplit";   // 2026-12-23: YWD_SS OTR / INR
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

// 2026-11-27 (operator): "Track record sheet ka icon yeh wala kar de jahan kahin bhi hai
// … aur Q Chart sheet ka Q jaisa icon laga de" — Track Record = 📈 (as on Awaiting
// Approval), Q Chart = a "Q" badge.  Sized in em, so it follows the span's font size
// like the emoji icons beside it.
const Q_ICON = (
  <span aria-hidden="true" style={{ display: "inline-flex", alignItems: "center", justifyContent: "center",
                                    width: "1.1em", height: "1.1em", borderRadius: ".26em", flexShrink: 0,
                                    background: "linear-gradient(135deg,#1d4ed8,#2563eb)", color: "#fff",
                                    fontFamily: "'Barlow', system-ui, sans-serif", fontWeight: 900,
                                    fontSize: "1em", lineHeight: 1, verticalAlign: "-0.15em" }}>
    <span style={{ fontSize: ".8em", lineHeight: 1 }}>Q</span>
  </span>
);
const FRONT = [
  { key: "layout-yamazumi",   icon: "📐", label: "Layout / Yamazumi Chart" },
  { key: "4m-change",         icon: "🔁", label: "4M Change Control Sheet" },
  { key: "operator-visual",   icon: "👁",  label: "Operator Visualization Sheet" },
  { key: "track-sheet",       icon: "📈", label: "Track Record Sheet" },
  { key: "annual-safety",     icon: "🦺", label: "Annual Safety Chart" },
  { key: "defect-recording",  icon: "❗", label: "Defect Recording Sheet" },
  { key: "dwm-jkk-leader",    icon: "📝", label: "DWM JKK Leader" },
  { key: "manpower-alloc",    icon: "👥", label: "Allocation of Manpower" },
  { key: "skill-matrix",      icon: "🎓", label: "Skill Matrix" },
  { key: "q-chart",           icon: Q_ICON, label: "Q Chart" },
  { key: "abnormal-handling", icon: "⚠",  label: "Abnormal Handling Rule" },
];
const BACK = [
  { key: "5s-daily",          icon: "✨", label: "5S Daily Check Sheet" },
  { key: "std-work-monitor",  icon: "⏱",  label: "Standard Work Monitoring Check Sheet" },
  { key: "oits",              icon: "📋", label: "OITS" },
];
export const ALL = [...FRONT.map(s => ({ ...s, side: "Front" })), ...BACK.map(s => ({ ...s, side: "Back" }))];
// 2026-11-12 — pages that open from the Back side but are not board sheets
// (not numbered, not in ALL, so Control Board View is unchanged).  Line
// Rejection moved here off the main menu (operator); shown to the logins that
// hold the "line-rejection" page access.
const LineRejection = lazy(() => import("./LineRejection"));
// 2026-11-13 — a 4M row filled from a breakdown slip opens that slip
const BreakdownSlipPaper = lazy(() => import("../components/BreakdownSlipPaper"));
// 2026-11-17 — Change Information Note: saved and linked (Phase2/routers/
// control_board_cin.py).  The Operator Visualization Sheet (CIN mark on a day)
// and the 4M sheet (a MAN row from a note) open it in a popup; its own page
// lists the notes.  `cin`: the variant loads /api/control-board/cin/<cinId>.
export const CIN_SHEET = { key: "change-info-note", icon: "📝", label: "Change Information Note" };
export const CIN_VARIANTS = [{ label: "Change Information Note", file: "change-info-note.html", width: 1100, cin: true }];
const BACK_PAGES = [
  { key: "line-rejection", icon: "🟥", label: "Line Rejection", tag: "RED BIN PORTAL", access: "line-rejection" },
];

const isSeatSlider = (z) => /seat[\s_-]*slider/i.test(String(z || ""));   // SEAT_SLIDER since 16-Nov
const isRecliner = (z) => /^recliner$/i.test(String(z || "").trim());
// the zone a line layout is drawn for: the line's own zone when the caller knows it
const layoutZone = (c) => (c.lineZone !== undefined ? c.lineZone : c.zoneName);

// Sheets with a real format: one or more HTML files under /control-board-docs/.
const DOC_BASE = "/control-board-docs/";
// 2026-12-24: a variant's page — its own address (`src`: a line layout uploaded on Standard Data → Line Layout,
// served by routers/line_layouts.py) or a file in /control-board-docs/
const docPath = (v) => (v && v.src) || (DOC_BASE + ((v && v.file) || ""));
const docId = (v) => (v && (v.src || v.file)) || "";
// width = the sheet's own page width (body padding + sheet), for "Fit width".
export const DOCS = {
  // data: the sheet gets line / month dropdowns and its cycle time + target
  // from Admin → Standard Data → Track Record (posted in, see SheetDoc).
  // 2026-11-12 — `cells` / `cellScope`: what the user types or clicks is auto-saved
  // (/api/control-board/cells) for the line + period: "sheet" = the sheet's own
  // line / month picks; "year" / "fy" / "month" = the page's Line filter + Date.
  "track-sheet":      [{ label: "Track Record Sheet", file: "track-record-sheet.html", width: 1710,
                         data: "track-record", cells: "track-record", cellScope: "sheet", week: "track-record" }],
  // 2026-11-06 — line / month dropdowns in every sheet that has those boxes
  // ("line-month": the line list only); Operator Status also gets its rows and
  // day marks from Shift Allocation (until 10-Nov; now filled by the user, see `ops`).
  // Operator Status = TWO sheets a month, one per shift crew, one under the
  // other (`stack`), each with its own crew.  No shift on them: a crew's shift
  // changes every week (operator) — Sheet 1 / Sheet 2.
  // 2026-11-10 — `m4`: saved (circles + detail rows, /api/control-board/4m); see SheetDoc
  // 2026-11-26 — `week`: the sheet's weekly manager sign comes from Awaiting Approval (the line's
  // section in-charge approves the ended week; Phase2/routers/cb_approval.py) and is shown in its box
  "4m-change":        [{ label: "4M Change Control Sheet", file: "4m-change-control-sheet.html", width: 1690,
                         data: "line-month", m4: true, week: "4m" }],
  // 2026-11-10 — `ops`: filled by the user and SAVED (/api/control-board/ops),
  // no auto-fill from Shift Allocation; same shift-time limits as the 4M sheet
  "operator-visual":  [{ label: "Sheet 1", file: "operator-status.html", width: 1790, stack: true,
                         data: "line-month", ops: 1, week: "operator" },
                       { label: "Sheet 2", file: "operator-status.html", width: 1790, stack: true,
                         data: "line-month", ops: 2, week: "operator" }],
  // 2026-11-11 — `rej`: filled from the Red Bin portal rejections of the line's
  // month (/api/line-rejection/sheet); a filled quantity opens their summary
  "defect-recording": [{ label: "Defect Recording Sheet", file: "defect-recording-sheet.html", width: 1725, data: "line-month", rej: true,
                         cells: "defect-std", cellScope: "sheet", week: "defect-std" }],
  // 2026-12-22 (operator): "recliner ke liye alag defect record sheet ... remove karde, common defect record sheet
  // assign kar de" - the Recliner lines use the common sheet too (the Recliner file stays only for old copies)
  // 2026-11-14 — a LINE dropdown under YEAR (the sheets' line pick); the year = the date filter's
  "annual-safety":    [{ label: "Annual Safety Chart", file: "annual-safety-chart.html", width: 1445,
                         data: "line-month", cells: "annual-safety", cellScope: "year" }],
  // 2026-11-12 — the operator's formats for Sheet 10 and Sheet 12 (entries not saved)
  // 2026-12-05 (operator): the Q Chart's LINE box is a line dropdown (`data`: the sheet's own line pick, as on
  // the Track Record); its entries stay per line + financial year of the page's date
  "q-chart":          [{ label: "Q Chart", file: "q-chart.html", width: 1140, cells: "q-chart", cellScope: "fy", data: "line-month" }],
  // 2026-12-11 (operator): Skill Matrix (Operator Skill Matrix / Flexibility Chart) — the DEPT/ LINE box is the
  // sheet's line pick; entries per line + financial year of the page's date; the leader may update any box all
  // year (control_board_cells FREE_EDIT_DOCS); operator photos saved small
  "skill-matrix":     [{ label: "Skill Matrix", file: "skill-matrix.html", width: 1450, data: "line-month",
                         cells: "skill-matrix", cellScope: "fy", sm: true }],
  "5s-daily":         [{ label: "5S Daily Check Sheet", file: "5s-daily-check-sheet.html", width: 1660,
                         cells: "5s-daily", cellScope: "month", week: "5s-daily" }],
  // 2026-11-19 (operator): Sheet 13 — the SWCT monitoring check sheet and the
  // process-wise SWCT daily check sheet (one process at a time, picked inside the
  // sheet; each process saved apart), both with the sheet's own line / month picks
  // 24-12-2026 (operator: "jis zone ke SWCT upload nahi kiye hai unme seat slider ke SWCT show kyon kar rha hai ...
  // wahan yet to upload jaisa koi message show kar jaise hi upload ho toh show ho jaye"): each SWCT only on its own
  // zone, matched on the line's OWN zone (layoutZone, as the layouts): Seat Slider lines the Seat Slider sheets,
  // Recliner lines the Recliner ones; Loop Pipe, Sub-Assembly and YWD (YWD_SS / YWD_RC too) get DOC_NOTES' note until
  // their zone's sheet is added here.  Entries already saved stay in the database (only not shown).
  "std-work-monitor": [{ label: "Monitoring Check Sheet", file: "std-work-monitoring-check-sheet.html", width: 1330,
                         data: "line-month", cells: "swct-monitor", cellScope: "sheet", week: "swct-monitor",
                         match: (c) => c.all || isSeatSlider(layoutZone(c)) },
                       { label: "SWCT Daily Check Sheet", file: "swct-daily-check-sheet.html", width: 1330,
                         data: "line-month", cells: "swct-daily", cellScope: "sheet",
                         fmtKey: "cb:std-work-monitor:swct-daily", match: (c) => c.all || isSeatSlider(layoutZone(c)) },
                       // 2026-12-12 (operator: "Yeh rec zone ki SWCT hai isko rec zone me attach kar de" … "Rec zone me only
                       // rec ki SWCT show honi chahiye seat slider ki nahi") — the Recliner SWCT (5 processes): both sheets on
                       // Recliner lines in place of the Seat Slider ones
                       { label: "Monitoring Check Sheet — Recliner", file: "std-work-monitoring-check-sheet-rec.html", width: 1330,
                         data: "line-month", cells: "swct-monitor", cellScope: "sheet", week: "swct-monitor", zone: "recliner",
                         match: (c) => c.all || isRecliner(layoutZone(c)) },
                       { label: "SWCT Daily Check Sheet — Recliner", file: "swct-daily-check-sheet-rec.html", width: 1330,
                         data: "line-month", cells: "swct-daily", cellScope: "sheet", zone: "recliner",
                         fmtKey: "cb:std-work-monitor:swct-daily", match: (c) => c.all || isRecliner(layoutZone(c)) }],
  // 2026-12-23 (operator): Sheet 14 — OITS (Open Issues Tracking Sheet): the operator's format, one sheet per line per
  // month (its own LINE NAME / MONTH picks), lists for LINE / PROCESS / names, a calendar for the dates, typing in
  // capitals.  An earlier month stays open while an issue on it is open (control_board_cells.py OITS_*); its Historical
  // copy is saved once every issue is closed (cb_history.build_oits); open issues remind (components/OitsReminder.jsx).
  "oits":             [{ label: "OITS", file: "oits.html", width: 1510, data: "line-month", cells: "oits", cellScope: "sheet" }],
  // 2026-12-01 (operator): Sheet 11 — the signed Abnormality Handling Work Instructions
  // (TBDI/PROD/WI/002, QMS controlled copy) shown as scanned, view only, for every line
  "abnormal-handling": [{ label: "Abnormal Handling Rule", file: "abnormal-handling-rule.html", width: 1445, view: true }],
  // Line layouts — the operator's Excel drawings ("SS Line Layout(1).xlsx",
  // "Rec line layout.xlsx") converted to SVG by
  // Control_Board_Docs/_convert/xlsx_layout_to_html.py.  Fluid: each page scales
  // itself to the frame (no Fit width).  `match` = which zone / line it is for.
  // 2026-12-17 (operator: "jis zone ya line ka layout system me nahi hai … baki line ka nahi dikhna chahiye"):
  // matched on the line's OWN zone (c.lineZone), not its feature zone — YWD_SS / YWD_RC (YWD zone), Loop Pipe and
  // Sub-Assembly have no layout yet and get the "not uploaded" note instead of the Seat Slider / Recliner drawing.
  "layout-yamazumi":  [
    { label: "Without Advance Bending", file: "seat-slider-line-layout.html", fluid: true, view: true,
      match: (c) => c.all || (isSeatSlider(layoutZone(c)) && !c.isYRASS) },
    { label: "With Advance Bending", file: "seat-slider-line-layout-advance-bending.html", fluid: true, view: true,
      match: (c) => c.all || (isSeatSlider(layoutZone(c)) && !c.isYRASS) },
    { label: "YRA-SS", file: "yra-ss-line-layout.html", fluid: true, view: true,
      match: (c) => c.all || (isSeatSlider(layoutZone(c)) && (!c.hasLine || c.isYRASS)) },
    { label: "Recliner", file: "recliner-line-layout.html", fluid: true, view: true,
      match: (c) => c.all || isRecliner(layoutZone(c)) },
  ],
};
// Formats added only for some zones: variants carry `match(ctx)`; when none
// matches the selected zone / line the placeholder shows this note instead.
// With no zone / line picked every variant shows (4-Nov: requiring a pick first
// left the operator looking at the placeholder, "ye nhi aa rha").
// 2026-12-24 (operator: "Standard data page me ek aur tab bana de line layout ke name se usme mai excel sheet me
// layout upload karunga aur management dashboard par reflect hoga and line grouping ka option bhi add kar dena jisse
// us group ki line me same layout reflect ho"): the layouts of a line = its layout group's (Standard Data → Line
// Layout, routers/line_layouts.py).  Loaded once and shared by the Control Board and the Management dashboard
// (fresh after 60 s, at once after a save on Standard Data).  Until it answers (or before that API exists) the
// DOCS["layout-yamazumi"] rule above stays in force, so the screens never go blank.
export const LL_URL = "/api/standard-data/line-layouts";
let _llCache = null, _llAt = 0, _llWait = null;
export function useLineLayouts(token) {
  const [d, setD] = useState(_llCache);
  useEffect(() => {
    let alive = true;
    const load = (force) => {
      if (!token) return;
      if (!force && _llCache && Date.now() - _llAt < 60000) { setD(_llCache); return; }
      (_llWait = _llWait || api.get(LL_URL, token).finally(() => { _llWait = null; }))
        .then(r => { if (r && Array.isArray(r.layouts)) { _llCache = r; _llAt = Date.now(); if (alive) setD(r); } })
        .catch(() => { /* keep the old rule */ });
    };
    load(false);
    const onChange = (e) => { if (String((e && e.detail && e.detail.path) || "").startsWith(LL_URL)) load(true); };
    window.addEventListener("ap-config-changed", onChange);
    return () => { alive = false; window.removeEventListener("ap-config-changed", onChange); };
  }, [token]);
  return d;
}
// Sheet variants of the layouts for a line (its group's, in the group's order) / a zone (its lines' groups) /
// every zone (all layouts).  null = not loaded: the caller keeps DOCS["layout-yamazumi"].
// 25-Dec-2026: `zoneLines` = the line ids of the picked zone, from the page's own line list (the API sends its
// zone list only with ?full=1, so a zone without a line found nothing); without it the API's zones are used.
export function lineLayoutVariants(d, { lineId = null, zoneName = "", all = false, zoneLines = null } = {}) {
  if (!d || !Array.isArray(d.layouts) || !Array.isArray(d.groups)) return null;
  const byId = Object.fromEntries(d.layouts.map(l => [l.id, l]));
  let ids;
  if (lineId) {
    const g = d.groups.find(x => x.line_ids.includes(Number(lineId)));
    ids = g ? g.layout_ids : [];
  } else if (all) {
    ids = d.layouts.map(l => l.id);
  } else {
    const z = zoneLines ? null : (d.zones || []).find(x => String(x.zone_name).toUpperCase() === String(zoneName || "").toUpperCase());
    const lines = new Set(zoneLines ? zoneLines.map(Number) : z ? z.lines.map(l => l.line_id) : []);
    ids = d.groups.filter(g => g.line_ids.some(id => lines.has(id))).flatMap(g => g.layout_ids);
  }
  // 26-12-2026 (operator: "uploaded dated box me only line name jis bhi line ka mai layout open karu"): the page is
  // served by the API (built-ins too) and its header shows the line of ?line=… (Control_Board_Docs line-layout.js)
  let lineName = "";
  if (lineId) (d.zones || []).forEach(z => (z.lines || []).forEach(x => { if (Number(x.line_id) === Number(lineId)) lineName = x.line_name; }));
  const q = lineName ? `?line=${encodeURIComponent(lineName)}` : "";
  return [...new Set(ids)].filter(id => byId[id]).map(id => {
    const l = byId[id];
    return { label: l.name, ...(l.src ? { src: l.src + q } : { file: l.file }), fluid: true, view: true, layoutId: l.id };
  });
}

// 2026-12-24 (operator: "Same tab SWCT ka bhi bana de okay jo kaam usme bole the same isme bhi kar dena" … "SWCT bahut
// sari line ki same ho sakti hai lekin fill har line ki alg alg hi hogi"): the SWCT of a line = its SWCT group's
// (Standard Data → SWCT, routers/swct_std.py): its Monitoring + Daily check sheets.  The entries stay the line's own
// (cells swct-monitor / swct-daily per line and month, as before); each SWCT has its own entry keys (prefix).
// Loaded once, shared (fresh after 60 s, at once after a save on Standard Data); until it answers the
// DOCS["std-work-monitor"] zone rule stays in force.
export const SWCT_URL = "/api/standard-data/swct";
let _swCache = null, _swAt = 0, _swWait = null;
export function useSwct(token) {
  const [d, setD] = useState(_swCache);
  useEffect(() => {
    let alive = true;
    const load = (force) => {
      if (!token) return;
      if (!force && _swCache && Date.now() - _swAt < 60000) { setD(_swCache); return; }
      (_swWait = _swWait || api.get(SWCT_URL, token).finally(() => { _swWait = null; }))
        .then(r => { if (r && Array.isArray(r.swcts)) { _swCache = r; _swAt = Date.now(); if (alive) setD(r); } })
        .catch(() => { /* keep the old rule */ });
    };
    load(false);
    const onChange = (e) => { if (String((e && e.detail && e.detail.path) || "").startsWith(SWCT_URL)) load(true); };
    window.addEventListener("ap-config-changed", onChange);
    return () => { alive = false; window.removeEventListener("ap-config-changed", onChange); };
  }, [token]);
  return d;
}
const reEsc = (t) => String(t).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// Does a saved entry key belong to this SWCT?  (#p1-r0-d5 daily, #r3-d5 monitoring; typed names fN are anyone's)
const swctOwnsKey = (s, k) => {
  const p = s.prefix || {};
  return (!!p.daily && new RegExp(`^#${reEsc(p.daily)}\\d+-`).test(k)) || (!!p.monitor && new RegExp(`^#${reEsc(p.monitor)}\\d+-d\\d+$`).test(k));
};
// The two sheets of each SWCT for a line (its group's; with `keys` = the saved entry keys of a month, also every
// SWCT the line HAD before (d.past, logged on each change) whose entries are in that month, so an old month opens
// with the SWCT it was filled on — never another zone's sheet for stray ticks) / a zone / every SWCT.
// null = not loaded: the caller keeps DOCS["std-work-monitor"].
// 25-Dec-2026 (operator: "ss login pe recliner ke SWCT show kyon ho rahe hai"): `zoneLines` as in lineLayoutVariants.
export function swctVariants(d, { lineId = null, zoneName = "", all = false, keys = null, zoneLines = null } = {}) {
  if (!d || !Array.isArray(d.swcts) || !Array.isArray(d.groups)) return null;
  const byId = Object.fromEntries([...(d.old_swcts || []), ...d.swcts].map(s => [s.id, s]));
  let ids;
  if (lineId) {
    const g = d.groups.find(x => x.line_ids.includes(Number(lineId)));
    ids = g && g.swct_id ? [g.swct_id] : [];
  } else if (all) {
    ids = d.swcts.map(s => s.id);
  } else {
    const z = zoneLines ? null : (d.zones || []).find(x => String(x.zone_name).toUpperCase() === String(zoneName || "").toUpperCase());
    const lines = new Set(zoneLines ? zoneLines.map(Number) : z ? z.lines.map(l => l.line_id) : []);
    ids = d.groups.filter(g => g.swct_id && g.line_ids.some(id => lines.has(id))).map(g => g.swct_id);
  }
  if (keys && keys.length && lineId) {
    const past = new Set(((d.past || {})[String(Number(lineId))]) || []);
    const had = Object.values(byId).filter(s => past.has(s.id) && keys.some(k => swctOwnsKey(s, k))).map(s => s.id);
    ids = [...had, ...ids];
  }
  return [...new Set(ids)].filter(id => byId[id]).flatMap(id => {
    const s = byId[id], tag = s.builtin === "ss" ? "" : ` — ${s.name}`;
    const at = (kind) => (s.files ? { file: s.files[kind] } : { src: s.src[kind] });
    const zone = s.builtin === "rec" ? { zone: "recliner" } : {};
    return [
      { label: `Monitoring Check Sheet${tag}`, ...at("monitor"), width: 1330, data: "line-month", cells: "swct-monitor",
        cellScope: "sheet", week: "swct-monitor", swctId: s.id, ...zone },
      { label: `SWCT Daily Check Sheet${tag}`, ...at("daily"), width: 1330, data: "line-month", cells: "swct-daily",
        cellScope: "sheet", fmtKey: "cb:std-work-monitor:swct-daily", swctId: s.id, ...zone },
    ];
  });
}

export const DOC_NOTES = {
  "layout-yamazumi": "Layout not uploaded yet.",
  "std-work-monitor": "SWCT not uploaded yet for this line.",   // 24-12-2026 (per line: Standard Data → SWCT groups)
};

const todayStr = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const fmtDate = (s) => {
  const [y, m, d] = String(s || "").split("-");
  return y && m && d ? `${d}-${m}-${y}` : "—";
};

const lbl = { display: "block", fontSize: 11, fontWeight: 700, color: "#64748b", textTransform: "uppercase",
              letterSpacing: ".06em", marginBottom: 5 };
const inp = { background: "#fff", color: "#0f172a", border: "1px solid #cbd5e1", borderRadius: 8,
              padding: "8px 12px", fontSize: 14, minWidth: 150, fontFamily: "inherit" };

// 2026-11-25 (operator: "format number … appear karwa de, future me jo bhi number add
// karoon wo apne aap appear hone chahiye") — each sheet's format number from Admin →
// Standard Data → Format Number (/api/standard-data/format-no, any login).  Key: the
// variant's `fmtKey`, else "cb:<sheet key>" (Format Number tab, routers/standard_data.py
// FORMAT_SHEETS).  One list for every open sheet, read again after 60 s (an open sheet
// re-checks every 2 minutes), so a number saved there shows without a new build.
const FMT_TTL = 60000;
let fmtCache = { at: 0, p: null };
function loadFormatNos(token) {
  const now = Date.now();
  if (fmtCache.p && now - fmtCache.at < FMT_TTL) return fmtCache.p;
  const p = api.get("/api/standard-data/format-no", token)
    .then(r => {
      const m = {};
      ((r && r.rows) || []).forEach(x => { if (x && x.key && x.format_no) m[x.key] = String(x.format_no); });
      return m;
    })
    .catch(() => { if (fmtCache.p === p) fmtCache = { at: 0, p: null }; return null; });   // tried again next time
  fmtCache = { at: now, p };
  return p;
}
function fmtKeyOf(sheet, v) {
  return (v && v.fmtKey) || (sheet && sheet.key ? `cb:${sheet.key}` : "");
}
function useFormatNo(key, token) {
  const [got, setGot] = useState({ key: "", text: "" });     // the text belongs to `key` only
  useEffect(() => {
    if (!key) return undefined;
    let alive = true;
    const pull = () => loadFormatNos(token).then(m => { if (alive && m) setGot({ key, text: m[key] || "" }); });
    pull();
    const t = setInterval(pull, 120000);
    return () => { alive = false; clearInterval(t); };
  }, [key, token]);
  return key && got.key === key ? got.text : "";
}

function SheetButton({ sheet, n, active, onClick }) {
  return (
    <button onClick={onClick} style={{
      display: "flex", alignItems: "center", gap: 12, textAlign: "left", width: "100%",
      padding: "12px 14px", borderRadius: 12, cursor: "pointer", fontFamily: "inherit",
      border: `1.5px solid ${active ? "#2563eb" : "#e2e8f0"}`,
      background: active ? "#eff6ff" : "#fff",
      boxShadow: active ? "0 0 0 3px rgba(37,99,235,.12)" : "0 1px 2px rgba(0,0,0,.04)",
      transition: "border-color .12s, background .12s",
    }}>
      <span style={{ width: 38, height: 38, borderRadius: 10, flexShrink: 0, display: "flex",
                     alignItems: "center", justifyContent: "center", fontSize: 19,
                     background: active ? "#dbeafe" : "#f1f5f9" }}>{sheet.icon}</span>
      <span style={{ minWidth: 0 }}>
        <span style={{ display: "block", fontSize: 10, fontWeight: 700, color: "#94a3b8", letterSpacing: ".06em" }}>
          {sheet.tag || `SHEET ${String(n).padStart(2, "0")}`}
        </span>
        <span style={{ display: "block", fontSize: 14, fontWeight: 700, color: active ? "#1e40af" : "#0f172a",
                       lineHeight: 1.25 }}>{sheet.label}</span>
      </span>
      {DOCS[sheet.key] && (
        <span title="Sheet format added" style={{ marginLeft: "auto", flexShrink: 0, fontSize: 10, fontWeight: 700,
                       color: "#15803d", background: "#f0fdf4", border: "1px solid #bbf7d0",
                       borderRadius: 999, padding: "2px 8px" }}>Format</span>
      )}
    </button>
  );
}

// A sheet that has a real format: the operator's HTML in a sandboxed frame
// (scripts + print/confirm dialogs only — no access to the MES page, its
// login or storage).  Variants (e.g. Operator Status: Sheet 1 / Sheet 2)
// switch with tabs; the Recliner one is picked first when the Recliner zone
// is selected.
// 2026-11-06 — Save PDF (A3, saved straight to the device).  The sheet frame is
// sandboxed: it may not download, and html2canvas cannot run in it.  So the
// sheet (cb-pdf.js) posts a snapshot — its HTML with the typed values and the
// graph as an image, no scripts — and this page draws it in a hidden frame
// that cannot run scripts (sandbox allow-same-origin only), turns it into one
// A3 page (control-board-docs/cb-pdf-render.js: html2canvas + jsPDF) and saves
// it.  The Android app's WebView cannot save a file the page makes, but it
// hands server downloads to the phone's browser (MainActivity DownloadListener,
// as for "Update now"): there the PDF is uploaded to /api/control-board/pdf and
// its 10-minute link opened, and the browser saves it to Downloads.
// 2026-11-12 — the helpers moved to utils/cbPdf.js (also used by the Line
// Rejection report and Historical Data).

// 2026-11-12 — `history`: a SAVED copy (Historical Data, /api/cb-history):
// { m4, ops: {"1","2"}, rej, sign, savedAt } replace the live fetches, saves
// are refused (read-only) and the header says when it was saved.  `noClose`
// hides the ✕ (a Historical tab has nothing to close to).
// 2026-11-21 (operator, portrait LAN panel 30.20 = 720 px wide): "saare sheets is
// panel ke according screen fit honi chahiye … stretch ya contract na ho aur
// scrolling na ho, only panel ke liye".  Only on a Seat Slider / Recliner /
// Sub-Assembly / Loop Pipe zone panel (utils/panelFit.js); the website and
// every other screen never see it.

// 2026-11-22 — what a Change Information Note still needs, for the header line
// (the note's own top row, which said it, is not shown inside MES any more)
const cinFill = (c) => {
  const a = (c && c.missing_a) || [], b = (c && c.missing_b) || [];
  if (c && c.status === "A_PENDING" && a.length) return ` — fill: ${a.join(", ")}`;
  // 2026-11-26 (operator): Quality approves Part B with "✓ Approve" and closes with "Approve & Close"
  if (c && c.status === "QA_PENDING" && (c.can_approve || (c.can_b && b.length))) return " — Quality: check Part B, then press ✓ Approve";
  if (c && c.status === "END_PENDING" && (c.can_close || c.can_b)) return " — Quality: write the comments, then Approve & Close";
  return "";
};

// 2026-12-12 — the Skill Matrix's stations (+ Standard Data mapping) come from utils/skillMatrix.js (shared with Standard Data)
export function SheetDoc({ sheet, n, variants, zoneName, fileTag, token, docData, onDataSelect, onClose,
                           history = null, noClose = false, pageSel = null, caption = null,
                           fitHeight = false, cinId = null, onCinSaved = null, cinReadOnly = false, adminEdit = false,
                           panelFit = false, stackN = 1, weekTick = 0, canSign = false, onDataChanged = null,
                           smSheet = 0, onSmSheet = null, onCellsSaved = null }) {
  // panelFit (2026-11-21, Control Board pop-up on the portrait LAN panel only):
  // the frame is exactly as tall as the sheet and the sheet is zoomed evenly
  // (never stretched) so the whole sheet — or the whole stack of `stackN`
  // sheets — fits the screen with no scrolling.
  // fitHeight (2026-11-17, Control Board View viewer only): the frame is as tall
  // as the drawn sheet (cb-size from cb-pdf.js) instead of nearly a full screen,
  // so a second sheet below follows right after the first.
  // 2026-11-13 (operator): the admin login may edit every sheet on any day (server-checked)
  const { user: authUser } = useAuth();
  const cbAdmin = (authUser && authUser.role) === "admin";
  const pref = Math.max(0, variants.findIndex(v => v.zone && String(zoneName).toLowerCase().includes(v.zone)));
  const [vi, setVi] = useState(pref);
  const [full, setFull] = useState(false);
  const vKey = variants.map(docId).join("|");
  useEffect(() => { setVi(pref); }, [sheet.key, pref, vKey]);
  useEffect(() => {
    if (!full) return undefined;
    const onKey = (e) => { if (e.key === "Escape") setFull(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [full]);
  const v = variants[Math.min(vi, variants.length - 1)];
  const vId = docId(v);              // 2026-12-24: file or own address (uploaded line layout)
  // Fit width: the sheets are 1450-1790 px wide; on a narrower screen the frame
  // is drawn at the sheet's own width and scaled down to the box (default on).
  const boxRef = useRef(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  const fit = true;                         // 2026-11-26 (operator): no "Actual size" button any more
  useEffect(() => {
    const el = boxRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const upd = () => setBox({ w: el.clientWidth, h: el.clientHeight });
    upd();
    const ro = new ResizeObserver(upd);
    ro.observe(el);
    return () => ro.disconnect();
  }, [full]);
  const natW = v.fluid ? 0 : (v.width || 1700);
  const narrow = natW > 0 && box.w > 0 && box.w < natW;
  // panelFit: the height left for this frame (pop-up height minus everything
  // above / below it; a stack shares it), and the sheet's own height at zoom 1
  const headRef = useRef(null);
  const zoomSentRef = useRef(1);                 // zoom the sheet was last drawn at
  const [availH, setAvailH] = useState(0);
  const [natH, setNatH] = useState(0);
  useEffect(() => { setNatH(0); }, [vId, full]);
  useEffect(() => {
    if (!panelFit) return undefined;
    const calc = () => {
      const el = boxRef.current;
      if (!el) return;
      if (full) { setAvailH(el.clientHeight); return; }
      const dlg = el.closest('[role="dialog"]');
      if (!dlg) return;
      const cs = window.getComputedStyle(dlg);
      const padT = parseFloat(cs.paddingTop) || 0, padB = parseFloat(cs.paddingBottom) || 0;
      const headH = headRef.current ? headRef.current.offsetHeight : 0;
      const h = stackN > 1
        ? (dlg.clientHeight - padT - padB - 16 * (stackN - 1)) / stackN - headH - 4
        : dlg.clientHeight - el.offsetTop - padB - 4;
      setAvailH((old) => (Math.abs(old - h) < 2 ? old : Math.max(160, Math.floor(h))));
    };
    calc();
    const t = setTimeout(calc, 300);
    let ro = null;
    if (typeof ResizeObserver !== "undefined" && headRef.current) {
      ro = new ResizeObserver(calc);
      ro.observe(headRef.current);
    }
    window.addEventListener("resize", calc);
    return () => { clearTimeout(t); ro && ro.disconnect(); window.removeEventListener("resize", calc); };
  }, [panelFit, full, stackN, vId]);
  const fitW = narrow ? box.w / natW : 1;
  const scale = panelFit && fit && natW > 0 && natH > 0 && availH > 0
    ? Math.max(0.2, Math.min(fitW, availH / natH))
    : (fit && narrow ? box.w / natW : 1);
  const panelW = panelFit && natW > 0 && natH > 0 && scale < fitW - 0.002;   // height-limited: centre it
  // 2026-11-30 (operator, panel 30.20: "sheet ki height thodi si badha de"): the sheet's height that still
  // fits at the fit-width zoom, sent to the sheet ("cb-fill", #cbfill= in the frame address).  The Track
  // Record Sheet grows its rows into it (up to an A3 portrait shape); other sheets ignore it.
  const fillRoom = panelFit && !v.fluid && natW > 0 && box.w > 0 && availH > 0 ? Math.floor(availH / fitW) : 0;
  // Save PDF (see saveFile above): state shown on the header button
  const [pdf, setPdf] = useState({ state: "", note: "" });
  const pdfBusy = useRef(false);
  const tokenRef = useRef(token);
  useEffect(() => { tokenRef.current = token; }, [token]);
  const noteTimer = useRef(null);
  const pdfNote = (state, note) => {
    setPdf({ state, note });
    clearTimeout(noteTimer.current);
    if (note) noteTimer.current = setTimeout(() => setPdf(p => (p.state === "busy" ? p : { state: "", note: "" })), 6000);
  };
  useEffect(() => () => clearTimeout(noteTimer.current), []);
  const pdfName = safeName([sheet.label, variants.length > 1 ? v.label : "", fileTag].filter(Boolean).join(" - "));
  // (a Change Information Note names its own file: cbPdfName in the sheet)
  const pdfNameRef = useRef(pdfName);
  useEffect(() => { pdfNameRef.current = pdfName; }, [pdfName]);
  const savePdf = () => {
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-pdf-request" }, "*"); }
    catch { pdfNote("error", "PDF not saved"); }
  };
  // 2026-11-22 (operator): one Save PDF and one Print, both here in the header.
  // The sheet hides its own two buttons (#cbh=1 in the frame address, cb-pdf.js)
  // and prints itself when asked.
  const printSheet = () => {
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-print-request" }, "*"); }
    catch { /* frame gone */ }
  };
  // 2026-11-22 (operator): a Change Information Note shows no top row of its own
  // inside MES; its "Submit to Quality" is here in the header.  The note keeps the
  // logic (saves the last typed entries first, then submits) and posts the
  // button's state ("cb-cin-sub"); this button asks it ("cb-cin-submit-request").
  const [cinSub, setCinSub] = useState(null);
  const [cinRejecting, setCinRejecting] = useState(false);   // 2026-11-28: Quality's ✕ Reject (reason)
  const [ojtOpen, setOjtOpen] = useState(null);   // 2026-11-26: the OJT attached to this note (pop-up)
  const submitCin = () => {
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-cin-submit-request" }, "*"); }
    catch { /* frame gone */ }
  };
  // 2026-11-22 (operator): no sheet shows its own top row inside MES.  What the
  // row held comes here ("cb-bar", cb-pdf.js): its hints / MES notes under the
  // caption, its buttons and dropdowns in this header ("cb-bar-act" back).
  // Kept with the frame address it came from, so a switched sheet never shows
  // the previous one's.
  const [sheetBar, setSheetBar] = useState(null);
  const barAct = (id, value) => {
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-bar-act", id, value }, "*"); }
    catch { /* frame gone */ }
  };
  const btn = { border: "1px solid #e2e8f0", background: "#fff", color: "#475569", borderRadius: 8,
                padding: "5px 10px", fontSize: 13, cursor: "pointer", fontFamily: "inherit", whiteSpace: "nowrap" };
  // 2026-11-05 — the sheet zooms ITSELF to the frame (postMessage "cb-zoom",
  // script added by Control_Board_Docs/_convert/install_sheets.py): a CSS
  // transform of the whole frame made Firefox drop 1 px table lines (Track
  // Record Sheet, columns 7-10 merged on the operator's laptop).  A sheet that
  // does not answer "cb-zoom-ok" within 1.5 s of loading (browser without CSS
  // zoom) falls back to the transform.
  const frameRef = useRef(null);
  const fallbackRef = useRef(null);
  const [inner, setInner] = useState(null);      // null = asked, true = sheet zooms, false = transform
  useEffect(() => { setInner(null); }, [vId]);
  const [contentH, setContentH] = useState(0);   // drawn sheet height reported by the frame (cb-size)
  useEffect(() => { setContentH(0); }, [vId, full]);
  // the sheet reports its own line / month pick ("cb-select") so the page can
  // fetch that line's MES data for it
  const selectRef = useRef(null);
  selectRef.current = (msg) => { if (v.data && onDataSelect) onDataSelect(v.data, msg); };
  useEffect(() => {
    const onMsg = (e) => {
      const f = frameRef.current;
      if (!f || e.source !== f.contentWindow || !e.data) return;
      if (e.data.type === "cb-size") {
        const h = Number(e.data.h) || 0;
        if (h > 0) setContentH(h);
        // the sheet's height at zoom 1 (it reports its drawn height at the zoom it has)
        const z = zoomSentRef.current > 0 ? zoomSentRef.current : 1;
        if (h > 0) setNatH((old) => (Math.abs(old - h / z) < 2 ? old : h / z));
      } else if (e.data.type === "cb-zoom-ok") {
        clearTimeout(fallbackRef.current);
        if (Number(e.data.zoom) > 0) zoomSentRef.current = Number(e.data.zoom);
        setInner(true);
      } else if (e.data.type === "cb-select") {
        selectRef.current && selectRef.current(e.data);
      } else if (e.data.type === "cb-sm-sheet") {               // 2026-12-23: Skill Matrix — the other crew's sheet
        smSheetRef.current && smSheetRef.current(e.data);
      } else if (e.data.type === "cb-rj-open" && Array.isArray(e.data.ids)) {
        setRjOpen({ ids: e.data.ids.map(String), title: String(e.data.title || "Rejections") });
      } else if (e.data.type === "cb-slip-open" && e.data.id) {
        setSlipView({ src: e.data.src === "toolroom" ? "AUTO-TOOLROOM" : "AUTO-MAINT",
                      id: Number(e.data.id), stage: String(e.data.stage || "") });
      } else if (e.data.type === "cb-sign-open" && e.data.slot) {
        signOpenRef.current && signOpenRef.current(e.data);
      } else if (e.data.type === "cb-sign-delete" && e.data.slot) {
        signDelRef.current && signDelRef.current(e.data);
      } else if (e.data.type === "cb-cin-unsign" && e.data.which) {
        unsignCinRef.current && unsignCinRef.current(e.data);
      } else if (e.data.type === "cb-cin-open" && e.data.id) {
        clearTimeout(cinAutoRef.current);
        setCinView({ id: Number(e.data.id) });
      } else if (e.data.type === "cb-cin-save") {
        saveCinRef.current && saveCinRef.current(e.data);
      } else if (e.data.type === "cb-cin-submit") {
        submitCinRef.current && submitCinRef.current(e.data);
      } else if (e.data.type === "cb-4m-save" || e.data.type === "cb-ops-save") {
        save4mRef.current && save4mRef.current(e.data);
      } else if (e.data.type === "cb-cells-save") {
        saveCellsRef.current && saveCellsRef.current(e.data);
      } else if (e.data.type === "cb-tr-admin") {
        trAdminRef.current && trAdminRef.current(e.data);
      } else if (e.data.type === "cb-bar") {
        const d = e.data;
        setSheetBar({ src: f.getAttribute("src") || "",
                      info: (Array.isArray(d.info) ? d.info : []).slice(0, 12)
                        .map(x => ({ text: String((x && x.text) || "").slice(0, 300), color: String((x && x.color) || "") })),
                      tools: (Array.isArray(d.tools) ? d.tools : []).slice(0, 8) });
      } else if (e.data.type === "cb-cin-sub") {
        const d = e.data;
        setCinSub(d.show ? { text: String(d.text || ""), title: String(d.title || ""), done: !!d.done,
                             wait: !!d.wait, missing: !!d.missing } : null);
      } else if (e.data.type === "cb-cells-status") {
        setCellNote({ text: String(e.data.text || ""), state: String(e.data.state || ""), at: Date.now() });
      } else if (e.data.type === "cb-pdf-status") {
        if (e.data.state === "busy") pdfNote("busy", "");
        else if (e.data.state === "error") pdfNote("error", "PDF not saved: " + (e.data.error || "error"));
      } else if (e.data.type === "cb-pdf-snapshot" && e.data.html) {
        if (pdfBusy.current) return;
        const app = inWebViewApp();
        let name = (e.data.own && e.data.name) ? safeName(e.data.name) : `${pdfNameRef.current}.pdf`;
        if (!name.toLowerCase().endsWith(".pdf")) name += ".pdf";
        pdfBusy.current = true;
        pdfNote("busy", "");
        snapshotPdf(e.data.html, name.replace(/\.pdf$/i, ""))
          .then(buf => (app
            ? appDownload(buf, name, tokenRef.current).then(() => pdfNote("done", "PDF opened in the browser — saved to Downloads"))
            : (saveFile(buf, name), pdfNote("done", `Saved ${name}`))))
          .catch(err => pdfNote("error", "PDF not saved: " + ((err && err.message) || "error")))
          .finally(() => { pdfBusy.current = false; });
      }
    };
    window.addEventListener("message", onMsg);
    return () => { window.removeEventListener("message", onMsg); clearTimeout(fallbackRef.current);
                   clearTimeout(cinAutoRef.current); };
  }, []);
  const sendZoom = (z) => {
    if (v.fluid) return;
    zoomSentRef.current = z;
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-zoom", zoom: z }, "*"); }
    catch { /* frame gone */ }
  };
  useEffect(() => { if (inner !== false) sendZoom(scale); }, [scale, inner]);   // eslint-disable-line
  const fillSentRef = useRef(false);               // sent once: later changes (and 0 = back to normal) follow
  const sendFill = () => {
    if (v.fluid || (!fillRoom && !fillSentRef.current)) return;
    fillSentRef.current = fillRoom > 0;
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-fill", h: fillRoom }, "*"); }
    catch { /* frame gone */ }
  };
  useEffect(() => { sendFill(); }, [fillRoom]);   // eslint-disable-line
  // Standard data for sheets that use it (Track Record: lines, cycle time,
  // target, plus the page's line and month) — sent on load and on every change.
  const baseFor = v.data && docData ? docData[v.data] : null;
  // 2026-12-12 — Skill Matrix: the line's stations + the Employee Master operators (smBuild above), posted in with the
  // line as "sm" (the sheet fills its process names and opens the operator list).  Not for a saved (history) copy.
  const smLine = v.sm && baseFor && !history ? baseFor.line_id : null;
  const [smData, setSmData] = useState({ key: "", data: null });
  useEffect(() => {
    if (!smLine) return undefined;
    let alive = true;
    Promise.all([
      api.get(`/api/manpower/processes?line_id=${smLine}`, tokenRef.current),
      api.get(`/api/manpower/process-links?line_id=${smLine}`, tokenRef.current).catch(() => ({ links: {} })),
      api.get("/api/operators", tokenRef.current).catch(() => []),
      api.get("/api/lines/", tokenRef.current).catch(() => []),
      api.get(`/api/standard-data/skill-matrix?line_id=${smLine}`, tokenRef.current).catch(() => ({ rows: [] })),
    ]).then(([procs, links, ops, lines, std]) => {
      if (alive) setSmData({ key: String(smLine), data: smBuild(smLine, procs, (links && links.links) || {}, ops, lines,
                                                                (std && std.rows) || []) });
    }).catch(() => { if (alive) setSmData({ key: String(smLine), data: null }); });
    return () => { alive = false; };
  }, [smLine]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 2026-11-10 — 4M Change Control Sheet is SAVED.  This frame loads the
  // month's circles + detail rows for the sheet's line and month
  // (/api/control-board/4m), posts them in with the line list, and saves every
  // circle / cell the sheet reports ("cb-4m-save", answered with "cb-4m-ack").
  // Refreshed every minute: OK / NG and the supervisor arrive at shift end.
  // 2026-11-10 — the Operator Visualization Sheet (v.ops = sheet 1 / 2) works the same way
  const saved = !!(v.m4 || v.ops);
  const m4Line = saved && baseFor && !history ? baseFor.line_id : null;
  const m4Month = saved && baseFor ? baseFor.month : null;
  const m4Want = m4Line && m4Month ? `${m4Line}|${m4Month}` : "";
  const [m4, setM4] = useState({ key: "", data: null, loading: false, error: null });
  const [m4Tick, setM4Tick] = useState(0);
  useEffect(() => {
    if (!m4Want) { setM4({ key: "", data: null, loading: false, error: null }); return undefined; }
    let alive = true;
    setM4(s => (s.key === m4Want ? s : { key: m4Want, data: null, loading: true, error: null }));
    api.get(v.ops ? `/api/control-board/ops?line_id=${m4Line}&month=${m4Month}&sheet=${v.ops}`
                  : `/api/control-board/4m?line_id=${m4Line}&month=${m4Month}`, tokenRef.current)
      .then(r => { if (alive) setM4({ key: m4Want, data: r, loading: false, error: null }); })
      .catch(e => {
        if (!alive) return;
        const msg = /404|Not Found/i.test(String(e && e.message))
          ? "Saving starts after the next MES-API restart." : "Could not load the saved sheet.";
        setM4(s => ({ ...s, key: m4Want, loading: false, error: msg }));
      });
    return () => { alive = false; };
  }, [m4Want, m4Tick, v.ops]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!m4Want) return undefined;
    const t = setInterval(() => setM4Tick(x => x + 1), 60000);
    return () => clearInterval(t);
  }, [m4Want]);
  // 2026-11-11 — Defect Recording Sheet (v.rej): the Red Bin rejections of the
  // sheet's line and month, posted in as `rej`; refreshed every 2 minutes.  A
  // click on a filled cell ("cb-rj-open", record ids) opens their summary.
  const rjLine = v.rej && baseFor && !history ? baseFor.line_id : null;
  const rjMonth = v.rej && baseFor ? baseFor.month : null;
  const rjWant = rjLine && rjMonth ? `${rjLine}|${rjMonth}` : "";
  const [rj, setRj] = useState({ key: "", data: null, loading: false, error: null });
  const [rjTick, setRjTick] = useState(0);
  const [rjOpen, setRjOpen] = useState(null);
  const [slipView, setSlipView] = useState(null);
  // 2026-11-17 — a Change Information Note in a popup (from the Operator sheet's
  // CIN mark, a 4M MAN row, or right after a ● / □ that needs one)
  const [cinView, setCinView] = useState(null);
  const cinAutoRef = useRef(null);
  useEffect(() => {
    if (!rjWant) { setRj({ key: "", data: null, loading: false, error: null }); return undefined; }
    let alive = true;
    setRj(s => (s.key === rjWant ? s : { key: rjWant, data: null, loading: true, error: null }));
    api.get(`/api/line-rejection/sheet?line_id=${rjLine}&month=${rjMonth}`, tokenRef.current)
      .then(r => { if (alive) setRj({ key: rjWant, data: r, loading: false, error: null }); })
      .catch(e => {
        if (!alive) return;
        const msg = /404|Not Found/i.test(String(e && e.message))
          ? "Red Bin rejections appear after the next MES-API restart." : "Could not load the Red Bin rejections.";
        setRj(s => ({ ...s, key: rjWant, loading: false, error: msg }));
      });
    return () => { alive = false; };
  }, [rjWant, rjTick]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!rjWant) return undefined;
    const t = setInterval(() => setRjTick(x => x + 1), 120000);
    return () => clearInterval(t);
  }, [rjWant]);
  const rjData = history ? (history.rej || null) : rj.key === rjWant ? rj.data : null;
  // 2026-11-12 — the line leader's signature per day / shift on the Defect
  // Recording Sheet: the Track Record Sheet's own data (leader in Shift
  // Allocation of each shift that ran, signature from Employee Master), so both
  // sheets carry the same signatures.  Only leader ids, names and images are kept.
  const [rjSign, setRjSign] = useState({ key: "", data: null });
  useEffect(() => {
    if (!rjWant) { setRjSign({ key: "", data: null }); return undefined; }
    let alive = true;
    api.get(`/api/standard-data/track-record/sheet?line_id=${rjLine}&month=${rjMonth}`, tokenRef.current)
      .then(r => {
        if (!alive) return;
        const shifts = {};
        Object.entries((r && r.shifts) || {}).forEach(([sh, days]) => {
          shifts[sh] = {};
          Object.entries(days || {}).forEach(([d, x]) => {
            // 2026-12-22: + D (parts) - the Defect sheet puts 0 + the sign on a shift that ran with no defect
            if (x && (x.S1 || x.S1_name || x.D)) shifts[sh][d] = { S1: x.S1 || null, S1_name: x.S1_name || null, D: x.D ?? null };
          });
        });
        setRjSign({ key: rjWant, data: { line_id: r.line_id, month: r.month, shifts, leaders: r.leaders || {} } });
      })
      .catch(() => { if (alive) setRjSign({ key: rjWant, data: null }); });
    return () => { alive = false; };
  }, [rjWant, rjTick]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 2026-11-12 — auto-save of typed / clicked entries (see DOCS `cells`)
  // 2026-12-23 (operator): the INR Track Record Sheet of a two-model line (utils/trackSplit) — line "<id>:INR", its
  // own typed boxes / loss reasons and weekly signs (doc "track-record-inr")
  const trP = v.data === "track-record" && baseFor ? trParse(baseFor.line_id) : null;
  const trInr = !!(trP && trP.part === TR_INR);
  const cellDoc = v.cells ? (trInr ? `${v.cells}-inr` : v.cells) : null;
  const fyOf = (d) => { const y = Number(String(d).slice(0, 4)), m = Number(String(d).slice(5, 7));
    if (!y || !m) return null; const s0 = m >= 4 ? y : y - 1; return `${s0}-${String((s0 + 1) % 100).padStart(2, "0")}`; };
  // the sheet's own line pick when it has a line dropdown (`data`), else the page's line
  const cellLine = !cellDoc ? null : (v.cellScope === "sheet" || v.data) ? (baseFor ? (trP ? trP.line_id : baseFor.line_id) : null)
    : (pageSel ? pageSel.line_id : null);
  // 2026-12-23 (operator: "2 shift hai toh 2 skill matrix banegi ek line ki … jab skill matrix button pe click kare toh
  // current shift ki open ho and us button pe tap kare to dusri wali shift ki open ho jaye"; chose "by crew") — a Seat
  // Slider / Recliner / Sub Assembly line has two Skill Matrices, one per crew (the crews swap A / B every week).
  // /api/control-board/skill-matrix/sheets says which sheet is the crew on shift now (opened first) and each sheet's shift
  // this week; the sheet's top-right button ("cb-sm-sheet") opens the other one.  Sheet 2 = period "<fy>-2", its signs
  // doc "skill-matrix-2".  Historical Data picks the sheet itself (smSheet / onSmSheet).  The DEPT/ LINE names come too.
  const smInfoLine = v.sm && cellLine ? String(cellLine) : "";
  const [smInfo, setSmInfo] = useState({ key: "", data: null, sheet: 0 });
  useEffect(() => {
    if (!smInfoLine) return undefined;
    let alive = true;
    api.get(`/api/control-board/skill-matrix/sheets?line_id=${smInfoLine}`, tokenRef.current)
      .then(r => { if (alive) setSmInfo({ key: smInfoLine, data: r || null,
                                          sheet: r && r.two && Number(r.sheet_now) === 2 ? 2 : 1 }); })
      .catch(() => { if (alive) setSmInfo({ key: smInfoLine, data: null, sheet: 1 }); });
    return () => { alive = false; };
  }, [smInfoLine]);   // eslint-disable-line react-hooks/exhaustive-deps
  const smInfoNow = smInfo.key === smInfoLine ? smInfo : null;
  const smTwo = !!(smInfoNow && smInfoNow.data && smInfoNow.data.two);
  // 0 = not known yet (the cells wait for it, so the other crew's sheet never shows first)
  const smSheetNo = !v.sm ? 1 : smSheet ? (Number(smSheet) === 2 ? 2 : 1)
    : smInfoNow ? (smTwo && smInfoNow.sheet === 2 ? 2 : 1) : 0;
  const smSignDoc = smSheetNo === 2 ? "skill-matrix-2" : "skill-matrix";
  const smSheetRef = useRef(null);
  smSheetRef.current = (d) => {
    const n = Number(d && d.sheet) === 2 ? 2 : 1;
    if (onSmSheet) { onSmSheet(n); return; }
    if (smTwo) setSmInfo(s => (s.key === smInfoLine ? { ...s, sheet: n } : s));
  };
  const cellFy = !cellDoc || !pageSel || !pageSel.date || v.cellScope !== "fy" ? null : fyOf(pageSel.date);
  const cellPeriod = !cellDoc ? null
    : v.cellScope === "sheet" ? (baseFor ? baseFor.month : null)
    : !pageSel || !pageSel.date ? null
    : v.cellScope === "year" ? String(pageSel.date).slice(0, 4)
    : v.cellScope === "fy" ? (!v.sm ? cellFy : !smSheetNo || !cellFy ? null : smSheetNo === 2 ? `${cellFy}-2` : cellFy)
    : String(pageSel.date).slice(0, 7);
  const cellWant = cellDoc && cellLine && cellPeriod ? `${cellDoc}|${cellLine}|${cellPeriod}` : "";
  // 2026-11-26 — the weekly manager signs of this sheet (Awaiting Approval → section in-charge,
  // /api/cb-approval/signs), posted in as "cb-week-signs": an approved week shows the sign in its box
  const weekDoc = v.week ? (trInr ? `${v.week}-inr` : v.week) : null;
  const weekLine = weekDoc ? (baseFor ? (trP ? trP.line_id : baseFor.line_id) : cellLine) : null;
  const weekMonth = weekDoc ? (baseFor ? baseFor.month : (/^\d{4}-\d{2}$/.test(String(cellPeriod || "")) ? cellPeriod : null)) : null;
  const weekWant = weekDoc && weekLine && weekMonth ? `${weekDoc}|${weekLine}|${weekMonth}` : "";
  const [weekSigns, setWeekSigns] = useState({ key: "", signs: [], direct: {}, dept: false, today: "", head: "", ap: false });
  // 2026-12-16 (operator): in a browser the sign boxes are ✓ Approve buttons for the sheet's approver (utils/signMode.js)
  const [apMode] = useState(() => approveMode());
  // 2026-11-28 (operator): a week the section in-charge rejected comes back to the line (Pending Tasks);
  // its boxes are open again and this header sends it again ("↻ Send week N again")
  const [weekRe, setWeekRe] = useState(0);
  const [weekSend, setWeekSend] = useState({ busy: 0, msg: "", err: "" });
  useEffect(() => {
    if (!weekWant) return undefined;
    let alive = true;
    const pull = () => api.get(`/api/cb-approval/signs?doc=${weekDoc}&line_id=${weekLine}&month=${weekMonth}`, tokenRef.current)
      .then(r => { if (alive) setWeekSigns({ key: weekWant, signs: (r && r.signs) || [], direct: (r && r.direct) || {},
                                             dept: !!(r && r.dept_signable), today: (r && r.today) || "",
                                             head: (r && r.head_name) || "", ap: !!(r && r.can_approve) }); })
      .catch(() => { /* not available (yet): the boxes stay as they are */ });
    pull();
    const t = setInterval(pull, 120000);
    return () => { alive = false; clearInterval(t); };
  }, [weekWant, weekTick, weekRe]);   // eslint-disable-line react-hooks/exhaustive-deps
  const resendWeek = async (wk) => {
    setWeekSend({ busy: wk, msg: "", err: "" });
    try {
      await api.post("/api/cb-approval/resend", { doc: weekDoc, line_id: Number(weekLine), month: weekMonth, week: wk }, tokenRef.current);
      setWeekSend({ busy: 0, msg: `Week ${wk} sent again for approval`, err: "" });
      setWeekRe(x => x + 1);
      setCellTick(x => x + 1);                 // its boxes lock again
      setM4Tick(x => x + 1);
    } catch (e) {
      setWeekSend({ busy: 0, msg: "", err: (e && e.message) || "Could not send it again" });
    }
  };
  const weekNow = weekWant && weekSigns.key === weekWant ? weekSigns.signs : null;
  const weekKey = weekNow ? JSON.stringify([weekNow, Object.keys(weekSigns.direct || {}), weekSigns.dept, weekSigns.head, canSign, weekSigns.ap, cbAdmin]) : "";
  // 2026-12-12 (operator: Skill Matrix "prepared, checked and approved me signature box … sign me signature box") — the
  // sheet's signs (/api/cb-approval/sm-signs: SIGN. of each month, PREPARED / CHECKED / APPROVED BY of the 3-month
  // revision), posted in as "cb-sm-signs".  A saved copy (Historical Data) carries its own (history.smSigns).
  const smSignWant = v.sm && !history && cellLine && cellPeriod ? `${cellLine}|${cellPeriod}` : "";
  const [smSigns, setSmSigns] = useState({ key: "", data: null });
  const [smSignRe, setSmSignRe] = useState(0);
  useEffect(() => {
    if (!smSignWant) return undefined;
    let alive = true;
    const pull = () => api.get(`/api/cb-approval/sm-signs?line_id=${cellLine}&fy=${cellFy}&sheet=${smSheetNo === 2 ? 2 : 1}`,
                               tokenRef.current)
      .then(r => { if (alive) setSmSigns({ key: smSignWant, data: r || null }); })
      .catch(() => { /* not available (yet): the boxes stay empty */ });
    pull();
    const t = setInterval(pull, 120000);
    return () => { alive = false; clearInterval(t); };
  }, [smSignWant, smSignRe]);   // eslint-disable-line react-hooks/exhaustive-deps
  const smSignNow = !v.sm ? null : history ? (history.smSigns || null) : (smSigns.key === smSignWant ? smSigns.data : null);
  const smSignKey = smSignNow ? JSON.stringify([smSignNow, !!canSign, !!history, cbAdmin]) : "";
  // 2026-12-02 (operator): sign directly on the sheet (week boxes, 4M Name /Sign of Manager, 4M Deptt Head box)
  // — any login on the Control Board; only the drawing is kept and shown.  A week signed here is not
  // sent for approval (taken off Awaiting Approval if it was).  Views elsewhere only show the signs.
  const [signBox, setSignBox] = useState(null);
  const signOpenRef = useRef(null);
  signOpenRef.current = (d) => {
    if (d.sm) {                                // 2026-12-12: a Skill Matrix sign box
      if (!canSign || history || !v.sm || !cellLine || !/^\d{4}-\d{2}$/.test(String(d.month || ""))) return;
      if (apMode && !(smSignNow && smSignNow.can_approve)) return;        // 2026-12-16: browser = approver only
      const box = { sm: true, ap: apMode, slot: String(d.slot || "").slice(0, 10), month: String(d.month), label: String(d.label || "").slice(0, 120) };
      if (apMode) approveSign(box); else setSignBox(box);    // 2026-12-18: one tap approves (no second pop-up)
      return;
    }
    if (!canSign || !weekDoc || !weekLine || !weekMonth) return;
    if (apMode && !weekSigns.ap) return;
    const box = { ap: apMode, slot: String(d.slot || "").slice(0, 80), label: String(d.label || "").slice(0, 120) };
    if (apMode) approveSign(box); else setSignBox(box);
  };
  // 2026-12-16: browser — ✓ Approve puts the login's saved signature (else its name) in the box (POST direct-approve)
  // 2026-12-18 (operator: "pahle wale button par click karte hi approve ho jaye"): the tap on the sheet's ✓ Approve
  // approves at once — no confirm pop-up; a second tap while it is saving is ignored
  const apBusy = useRef(false);
  const approveSign = async (box) => {
    if (!box || apBusy.current) return;
    apBusy.current = true;
    setCellNote({ text: "Approving…", state: "busy", at: Date.now() });
    try {
      await api.post("/api/cb-approval/direct-approve", box.sm
        ? { doc: smSignDoc, line_id: Number(cellLine), month: box.month, slot: box.slot }
        : { doc: weekDoc, line_id: Number(weekLine), month: weekMonth, slot: box.slot }, tokenRef.current);
      setCellNote({ text: "Approved ✓", state: "done", at: Date.now() });
      if (box.sm) setSmSignRe(x => x + 1); else setWeekRe(x => x + 1);
    } catch (e) {
      setCellNote({ text: (e && e.message) || "Not approved", state: "error", at: Date.now() });
    } finally {
      apBusy.current = false;
    }
  };
  const saveSign = async (url) => {
    const box = signBox;
    setSignBox(null);
    if (!box) return;
    setCellNote({ text: "Saving sign…", state: "busy", at: Date.now() });
    try {
      await api.put("/api/cb-approval/direct", box.sm
        ? { doc: smSignDoc, line_id: Number(cellLine), month: box.month, slot: box.slot, image: url }
        : { doc: weekDoc, line_id: Number(weekLine), month: weekMonth, slot: box.slot, image: url }, tokenRef.current);
      setCellNote({ text: "Sign saved ✓", state: "done", at: Date.now() });
      if (box.sm) setSmSignRe(x => x + 1); else setWeekRe(x => x + 1);
    } catch (e) {
      setCellNote({ text: (e && e.message) || "Sign not saved", state: "error", at: Date.now() });
    }
  };
  // 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin login gets a red × on a sign the
  // sheet shows (week boxes, 4M Deptt Head / Name /Sign of Manager, Skill Matrix); a tap asks, takes the delete
  // password (utils/deleteGuard.js) and deletes it (DELETE /api/cb-approval/sign).  The box is empty again and can be
  // signed again; a week goes back to where it was before the sign (an approved one back to Awaiting Approval).
  const canUnsign = cbAdmin && !!canSign && !history;
  const signDelRef = useRef(null);
  const delBusy = useRef(false);
  signDelRef.current = async (d) => {
    if (!canUnsign || delBusy.current) return;
    const slot = String(d.slot || "").slice(0, 80);
    let q;
    if (d.sm) {
      const month = String(d.month || "");
      if (!v.sm || !cellLine || !/^\d{4}-\d{2}$/.test(month)) return;
      q = { doc: smSignDoc, line_id: cellLine, month };
    } else {
      if (!weekDoc || !weekLine || !weekMonth) return;
      q = { doc: weekDoc, line_id: weekLine, month: weekMonth };
    }
    const label = String(d.label || "this box").slice(0, 120);
    if (!window.confirm(`Delete the sign in ${label}?\n\nThe box becomes empty and can be signed again.`)) return;
    delBusy.current = true;
    setCellNote({ text: "Deleting sign…", state: "busy", at: Date.now() });
    try {
      await api.delete(`/api/cb-approval/sign?doc=${encodeURIComponent(q.doc)}&line_id=${Number(q.line_id)}`
                       + `&month=${q.month}&slot=${encodeURIComponent(slot)}`, tokenRef.current);
      setCellNote({ text: "Sign deleted ✓", state: "done", at: Date.now() });
      if (d.sm) setSmSignRe(x => x + 1);
      else { setWeekRe(x => x + 1); setCellTick(x => x + 1); setM4Tick(x => x + 1); }
    } catch (e) {
      const msg = (e && e.message) || "Sign not deleted";
      setCellNote(/Delete cancelled/i.test(msg) ? { text: "", state: "", at: 0 } : { text: msg, state: "error", at: Date.now() });
    } finally {
      delBusy.current = false;
    }
  };
  const signModal = signBox && !signBox.ap && (
    <SignPad title={`Sign · ${signBox.label || "sheet"}`} onSave={saveSign} onClose={() => setSignBox(null)} />
  );
  // 2026-11-13: + `set` (production day each value was entered), `today` (the
  // line's production day) and `open` (period contains today) for the today-only lock
  const [cells, setCells] = useState({ key: "", data: {}, set: {}, today: "", open: true });
  const [cellNote, setCellNote] = useState({ text: "", state: "", at: 0 });
  useEffect(() => {
    if (!cellNote.text || cellNote.state === "busy") return undefined;
    const t = setTimeout(() => setCellNote(n => (n.at === cellNote.at ? { text: "", state: "", at: 0 } : n)), 4000);
    return () => clearTimeout(t);
  }, [cellNote]);
  const [cellTick, setCellTick] = useState(0);
  useEffect(() => {
    if (history || !cellWant) { setCells({ key: "", data: {}, set: {}, today: "", open: true }); return undefined; }
    let alive = true;
    api.get(`/api/control-board/cells?doc=${cellDoc}&line_id=${cellLine}&period=${cellPeriod}`, tokenRef.current)
      .then(r => { if (alive) setCells({ key: cellWant, data: (r && r.cells) || {}, set: (r && r.set) || {},
                                         today: (r && r.today) || "", open: !(r && r.open === false),
                                         admin: !!(r && r.admin),
                                         // 2026-11-28: a rejected week (cb-approval), open again for correction
                                         reopen: (r && Array.isArray(r.reopen)) ? r.reopen : [],
                                         // 2026-12-01: Safety Chart - today's box opens at the end of the night
                                         // shift / its OT: the local time it opens (ms), rounded UP to the minute (never early)
                                         // (opens_in 0 = open already: no hold)
                                         opensAt: (r && typeof r.opens_in === "number" && r.opens_in > 0)
                                           ? Math.ceil((Date.now() + r.opens_in * 1000) / 60000) * 60000 : 0,
                                         opensWhy: (r && r.opens_text) || "",
                                         // 2026-12-05: Q Chart — filled by the Quality in-charge only (server rule)
                                         canEdit: !(r && r.can_edit === false), roWhy: (r && r.ro_why) || "",
                                         lineName: (r && r.line_name) || "",
                                         // 2026-12-07: 5S - zone / line / line leaders + each day's leader sign
                                         info: (r && r.info) || null }); })
      .catch(e => {
        if (!alive) return;
        setCells({ key: cellWant, data: {}, set: {}, today: "", open: true });
        if (/404|Not Found/i.test(String(e && e.message))) setCellNote({ text: "Auto-save starts after the next MES-API restart", state: "error", at: Date.now() });
      });
    return () => { alive = false; };
  }, [cellWant, cellTick, history]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {                     // other users' entries: refresh every minute
    if (history || !cellWant) return undefined;
    const t = setInterval(() => setCellTick(x => x + 1), 60000);
    return () => clearInterval(t);
  }, [cellWant, history]);
  const histCells = history && cellDoc
    ? ((history.cellsByDoc || {})[cellDoc] || {}) : null;
  // 2026-12-14: a Historical Data tab that read the sheet's entries live also passes MES's info (5S header +
  // leader signs, Q Chart / Safety default greens), so it looks as on the Control Board
  const histInfo = history && cellDoc ? ((history.infoByDoc || {})[cellDoc] || null) : null;
  const cellData = history ? histCells : (cells.key === cellWant ? cells.data : null);
  // 2026-12-08: the Q Chart / Safety Chart default ranges are in the key too — the Safety day's box opens at the
  // night-shift end, and the minute's refresh then re-sends the cells so the sheet greens that day
  const cellsKey = history ? `h|${cellDoc}|${JSON.stringify(histCells)}|${histInfo ? JSON.stringify([histInfo.zone_name, histInfo.line_name, histInfo.leaders, histInfo.days, histInfo.q_from, histInfo.q_to, histInfo.s_from, histInfo.s_to, histInfo.s_off, histInfo.swct]) : ""}`
    : `${cellWant}|${cells.key === cellWant ? `${cells.today}|${cells.open}|${cells.admin}|${cells.canEdit}|${cells.lineName || ""}|${cells.opensAt || 0}|${JSON.stringify(cells.reopen || [])}|${JSON.stringify(cells.data)}|${cells.info ? JSON.stringify([cells.info.zone_name, cells.info.line_name, cells.info.leaders, cells.info.days, cells.info.q_from, cells.info.q_to, cells.info.s_from, cells.info.s_to, cells.info.s_off, cells.info.swct]) : ""}` : "-"}`;
  const sendCells = () => {
    if (!cellDoc || cellData === null) return;
    const mine = !history && !!cellWant && cells.key === cellWant;
    try {
      frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-cells", cells: cellData,
        canSave: !history && !!cellWant && !(mine && cells.canEdit === false), scope: history ? `h|${cellDoc}` : cellWant,
        roWhy: mine && cells.canEdit === false ? (cells.roWhy || "View only") : "",
        lineName: mine ? (cells.lineName || "") : ((pageSel && pageSel.line_name) || ""),
        // today-only lock: a saved copy and "no line picked" are fully locked
        today: mine ? cells.today : (history || !cellWant ? "1970-01-01" : ""),
        set: mine ? cells.set : {}, open: mine ? cells.open : false, admin: mine ? !!cells.admin : false,
        reopen: mine ? (cells.reopen || []) : [],
        opensAt: mine ? (cells.opensAt || 0) : 0, opensWhy: mine ? (cells.opensWhy || "") : "",
        info: mine ? (cells.info || null) : (histInfo || null),
        period: (v.sm ? cellFy : cellPeriod) || "", pkind: v.cellScope === "year" ? "year" : v.cellScope === "fy" ? "fy" : "month" }, "*");
    } catch { /* frame gone */ }
  };
  const saveCellsRef = useRef(null);
  saveCellsRef.current = (m) => {
    const reply = (x) => {
      try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-cells-ack", seq: m.seq, ...x }, "*"); }
      catch { /* frame gone */ }
    };
    if (history || !cellWant || String(m.scope || "") !== cellWant) { reply({ ok: false, error: "read-only" }); return; }
    api.put("/api/control-board/cells", { doc: cellDoc, line_id: Number(cellLine), period: cellPeriod,
                                          changes: m.changes || {}, dates: m.dates || {}, clear: !!m.clear }, tokenRef.current)
      .then(r => {
        reply({ ok: true, saved_at: r && r.saved_at });
        setCells(c => {
          if (c.key !== cellWant) return c;
          const set = { ...(c.set || {}) };
          Object.entries(m.changes || {}).forEach(([k, val]) => {
            if (String(val == null ? "" : val).trim()) { if (!set[k] && c.today) set[k] = c.today; } else delete set[k];
          });
          return { ...c, data: m.clear ? {} : { ...c.data, ...(m.changes || {}) }, set };
        });
        if (m.clear) setTimeout(() => sendData(), 0);       // MES values back in after a Clear
        if (onCellsSaved) onCellsSaved(cellDoc);            // 2026-12-23: the OITS reminder asks again
      })
      .catch(err => {
        const msg = String((err && err.message) || "error");
        reply({ ok: false, error: /404|Not Found/i.test(msg) ? "auto-save starts after the next MES-API restart" : msg,
                // 2026-11-13: the today-only rule refused it: the sheet puts the saved value back
                locked: /today|earlier days|cannot be changed|current week|another period|Clear is not allowed|future/i.test(msg)
                  || /OITS|Date Opened|DD-MM-YYYY|earlier month|RED, YELLOW/.test(msg) });   // 2026-12-23: OITS refusals
      });
  };
  // 2026-12-21 (operator: admin edits / deletes every data, the delete with the delete password; no approval, no
  // stamp): the Track Record sheet's admin change of one shift's day -> /api/standard-data/track-record/admin-day.
  // The DELETE goes through fetch, so the delete-password prompt asks first; then the page reloads the month.
  const trAdminRef = useRef(null);
  trAdminRef.current = (m) => {
    const reply = (x) => {
      try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-tr-admin-ack", seq: m.seq, ...x }, "*"); }
      catch { /* frame gone */ }
    };
    const tp = trParse(m.line_id);                     // 2026-12-23: "<id>:INR" = the INR sheet
    const lid = tp.line_id, d = String(m.date || ""), sh = String(m.shift || "");
    if (history || !onDataChanged || v.data !== "track-record" || !lid || !/^\d{4}-\d{2}-\d{2}$/.test(d) || !/^[AB]$/.test(sh)) {
      reply({ ok: false, error: "read-only" }); return;
    }
    const del = m.op === "delete";
    if (!del) setCellNote({ text: "Saving…", state: "busy", at: Date.now() });
    (del ? api.delete(`/api/standard-data/track-record/admin-day?line_id=${lid}&date=${d}&shift=${sh}${trPartQ(tp.part)}`, tokenRef.current)
         : api.put("/api/standard-data/track-record/admin-day", { line_id: lid, date: d, shift: sh, values: m.values || {},
                                                                  ...(tp.part ? { part: tp.part } : {}) },
                   tokenRef.current))
      .then(() => {
        reply({ ok: true });
        setCellNote({ text: del ? `Day ${Number(d.slice(8))} (${sh}) deleted` : "Saved", state: "done", at: Date.now() });
        onDataChanged(v.data);
      })
      .catch(err => {
        const msg = String((err && err.message) || "error");
        reply({ ok: false, error: msg });
        setCellNote({ text: /cancel/i.test(msg) ? "Delete cancelled" : `Not saved: ${msg}`, state: "error", at: Date.now() });
      });
  };
  const save4mRef = useRef(null);
  save4mRef.current = (m) => {
    const ackType = m.type === "cb-ops-save" ? "cb-ops-ack" : "cb-4m-ack";
    const reply = (x) => {
      try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: ackType, seq: m.seq, ...x }, "*"); }
      catch { /* frame gone */ }
    };
    if (history) { reply({ ok: false, error: "Saved copy: read-only" }); return; }
    if (m.type === "cb-ops-save") {
      if (!v.ops) return;
      clearTimeout(cinAutoRef.current);
      api.put("/api/control-board/ops/cell", { line_id: Number(m.line_id), month: m.month, sheet: v.ops,
                                               key: m.key, value: m.value == null ? "" : String(m.value) }, tokenRef.current)
        .then(r => {
          reply({ ok: true, saved_at: r && r.saved_at }); setM4Tick(x => x + 1);
          // 2026-11-17 (operator): the note is compulsory — it opens by itself once
          // the mark has stayed ● / □ for a moment
          const c = r && r.cin;
          if (c && c.pending && c.id && !adminEdit) {         // 2026-11-26: not in Historical Data admin edit
            clearTimeout(cinAutoRef.current);
            cinAutoRef.current = setTimeout(() => setCinView({ id: Number(c.id), auto: true }), 1800);
          }
        })
        .catch(err => reply({ ok: false, error: (err && err.message) || "error" }));
      return;
    }
    const kind = m.kind === "mark" ? "mark" : "row";
    const base = { line_id: Number(m.line_id), date: m.date, shift: m.shift, param: m.param };
    api.put(`/api/control-board/4m/${kind}`,
            kind === "mark" ? { ...base, state: m.state } : { ...base, slip_key: m.slip_key || "", fields: m.fields || {} },
            tokenRef.current)
      .then(r => { reply({ ok: true, saved_at: r && r.saved_at }); if (kind === "mark") setM4Tick(x => x + 1); })
      .catch(err => reply({ ok: false, error: (err && err.message) || "error" }));
  };
  // 2026-11-17 — a Change Information Note (v.cin): the note itself, refreshed
  // every minute and after every save ("cb-cin-save" -> PUT -> "cb-cin-ack")
  const cinWant = v.cin && cinId ? String(cinId) : "";
  const [cinDoc, setCinDoc] = useState({ key: "", data: null, loading: false, error: null });
  const [cinTick, setCinTick] = useState(0);
  useEffect(() => {
    if (!cinWant) { setCinDoc({ key: "", data: null, loading: false, error: null }); return undefined; }
    let alive = true;
    setCinDoc(s => (s.key === cinWant ? s : { key: cinWant, data: null, loading: true, error: null }));
    api.get(`/api/control-board/cin/${cinWant}`, tokenRef.current)
      .then(r => { if (alive) setCinDoc({ key: cinWant, data: r, loading: false, error: null }); })
      .catch(e => {
        if (!alive) return;
        const msg = /404|Not Found/i.test(String(e && e.message)) ? "Change Information Note not found (or saving starts after the next MES-API restart)."
          : "Could not load the Change Information Note.";
        setCinDoc(s => ({ ...s, key: cinWant, loading: false, error: msg }));
      });
    return () => { alive = false; };
  }, [cinWant, cinTick]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!cinWant) return undefined;
    const t = setInterval(() => setCinTick(x => x + 1), 60000);
    return () => clearInterval(t);
  }, [cinWant]);
  const saveCinRef = useRef(null);
  saveCinRef.current = (m) => {
    const reply = (x) => {
      try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-cin-ack", seq: m.seq, ...x }, "*"); }
      catch { /* frame gone */ }
    };
    if (cinReadOnly) { reply({ ok: false, error: "Historical record: read-only" }); return; }
    if (!v.cin || !cinWant || String(m.id) !== cinWant) { reply({ ok: false, error: "read-only" }); return; }
    api.put(`/api/control-board/cin/${cinWant}`, { changes: m.changes || {} }, tokenRef.current)
      .then(r => {
        reply({ ok: true, cin: r });
        setCinDoc(s => (s.key === cinWant ? { ...s, data: r } : s));
        if (onCinSaved) onCinSaved(r);
      })
      .catch(err => reply({ ok: false, error: (err && err.message) || "error" }));
  };
  // 2026-11-19 — "Submit to Quality" on the note ("cb-cin-submit" -> POST -> "cb-cin-submit-ack")
  const submitCinRef = useRef(null);
  submitCinRef.current = (m) => {
    const reply = (x) => {
      try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-cin-submit-ack", seq: m.seq, ...x }, "*"); }
      catch { /* frame gone */ }
    };
    if (cinReadOnly) { reply({ ok: false, error: "Historical record: read-only" }); return; }
    if (!v.cin || !cinWant || String(m.id) !== cinWant) { reply({ ok: false, error: "read-only" }); return; }
    // 2026-11-24: stage "end" = "Send to Quality" with the closing part (retroactive check filled)
    // 2026-11-26: stage "b" = Quality's "✓ Approve" (Part B as shown), "close" = "Approve & Close"
    //             (the comments) — Quality's boxes are saved only here, with the values
    const stg = ["end", "b", "close"].includes(m.stage) ? m.stage : "";
    api.post(`/api/control-board/cin/${cinWant}/submit${stg ? `?stage=${stg}` : ""}`,
             stg === "b" || stg === "close" ? { values: m.values || {} } : {}, tokenRef.current)
      .then(r => {
        reply({ ok: true, cin: r });
        setCinDoc(s => (s.key === cinWant ? { ...s, data: r } : s));
        if (onCinSaved) onCinSaved(r);
      })
      .catch(err => reply({ ok: false, error: (err && err.message) || "error" }));
  };
  // 2026-12-18: the admin's × on the note's LAST sign ("cb-cin-unsign" {id, which}; the server allows the last one only)
  const unsignCinRef = useRef(null);
  unsignCinRef.current = async (m) => {
    if (!cbAdmin || cinReadOnly || !v.cin || !cinWant || String(m.id) !== cinWant || delBusy.current) return;
    const LABEL = { originator: "ORIGINATOR SIGN", qa: "QA SIGN", qa_end: "closing QA SIGN" };
    const AFTER = { originator: "Part A opens again for production.", qa: "Part B goes back to Quality for approval.",
                    qa_end: "The note goes back to Quality for closing." };
    const which = Object.prototype.hasOwnProperty.call(LABEL, m.which) ? m.which : "";
    if (!which) return;
    const no = (cinDoc.data && cinDoc.data.no) || "this note";
    if (!window.confirm(`Delete the ${LABEL[which]} of ${no}?\n\n${AFTER[which]}`)) return;
    delBusy.current = true;
    setCellNote({ text: "Deleting sign…", state: "busy", at: Date.now() });
    try {
      const r = await api.delete(`/api/control-board/cin/${cinWant}/sign?which=${which}`, tokenRef.current);
      setCinDoc(s => (s.key === cinWant ? { ...s, data: r } : s));
      if (onCinSaved) onCinSaved(r);
      setCellNote({ text: "Sign deleted ✓", state: "done", at: Date.now() });
    } catch (e) {
      const msg = (e && e.message) || "Sign not deleted";
      setCellNote(/Delete cancelled/i.test(msg) ? { text: "", state: "", at: 0 } : { text: msg, state: "error", at: Date.now() });
    } finally {
      delBusy.current = false;
    }
  };
  const cinData = cinDoc.key === cinWant ? cinDoc.data : null;
  const dataFor = v.cin
    // 2026-11-20 — cinReadOnly (Historical Data): every box locked, no Submit, for admin too
  // 2026-12-23 (operator) — and its 🎓 OJT opens read-only too (it was editable for every login)
    ? (cinData ? { cin: cinReadOnly ? { ...cinData, readonly: true, can_submit: false, can_end: false }
                      // 2026-11-26 (operator): Historical Data admin edit = entries saved as typed, no
                      // Submit / Approve / Send to Quality buttons or prompts
                      : adminEdit ? { ...cinData, edit_only: true, can_submit: false, can_end: false, can_approve: false, can_close: false }
                      : cinData } : { cinLoading: cinDoc.loading, cinError: cinWant ? cinDoc.error : "No note selected" })
    : baseFor && v.m4 && history
    ? { ...baseFor, m4: true, sheet4m: history.m4 || null, loading: false, error: null }
    : baseFor && v.ops && history
    ? { ...baseFor, ops: true, sheet_no: v.ops, sheetOps: (history.ops || {})[String(v.ops)] || null,
        loading: false, error: null }
    : baseFor && v.rej && history
    ? { ...baseFor, rej: rjData, rejLoading: false, rejError: null, sign: history.sign || null }
    : baseFor && v.m4
    ? { ...baseFor, m4: true, sheet4m: m4.key === m4Want ? m4.data : null,
        loading: m4.loading, error: m4.error }
    : baseFor && v.ops
    ? { ...baseFor, ops: true, sheet_no: v.ops, sheetOps: m4.key === m4Want ? m4.data : null,
        loading: m4.loading, error: m4.error }
    : baseFor && v.rej
    ? { ...baseFor, rej: rjData, rejLoading: rj.loading, rejError: rj.error,
        sign: rjSign.key === rjWant ? rjSign.data : null }
    : baseFor && v.sm
    ? { ...baseFor, sm: !history && smData.key === String(baseFor.line_id) ? smData.data : null,
        smx: smInfoNow && smInfoNow.data ? { line_id: smInfoNow.data.line_id, names: smInfoNow.data.names || [],
                                             two: smTwo, sheet: smSheetNo, sheets: smInfoNow.data.sheets || {},
                                             switch: smTwo && (!history || !!onSmSheet) } : null }
    : baseFor;
  const dataKey = dataFor ? JSON.stringify(dataFor) : "";
  // 2026-11-25 — the format number, printed under the sheet by cb-pdf.js ("cb-format")
  const fmtText = useFormatNo(fmtKeyOf(sheet, v), token);
  const sendFormat = () => {
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-format", text: fmtText }, "*"); }
    catch { /* frame gone */ }
  };
  useEffect(() => { sendFormat(); }, [fmtText]);              // eslint-disable-line
  const sendData = () => {
    if (!dataFor) return;
    // 2026-12-21: trAdminEdit = the Track Record admin edit / delete (Control Board page only, not a saved copy)
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-data", ...dataFor,
            trAdminEdit: !!(onDataChanged && !history && v.data === "track-record") }, "*"); }
    catch { /* frame gone */ }
  };
  const sendWeek = () => {
    if (!weekNow) return;
    try {
      const w = frameRef.current && frameRef.current.contentWindow;
      if (!w) return;
      // 2026-12-16: browser — only the sheet's approver gets the boxes, as ✓ Approve buttons (approve: true)
      const can = !!canSign && (!apMode || !!weekSigns.ap);
      w.postMessage({ type: "cb-week-signs", signs: weekNow, can_sign: can, approve: apMode, unsign: canUnsign }, "*");
      if (weekDoc === "4m") w.postMessage({ type: "cb-direct-signs", signs: weekSigns.direct || {}, can_sign: can,
                                            dept_signable: !!weekSigns.dept, today: weekSigns.today || "",
                                            head_name: weekSigns.head || "", approve: apMode, unsign: canUnsign }, "*");
    }
    catch { /* frame gone */ }
  };
  const sendSm = () => {
    if (!smSignNow) return;
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-sm-signs", ...smSignNow,
                                                                            can_sign: !!canSign && !history && (!apMode || !!smSignNow.can_approve),
                                                                            approve: apMode, unsign: cbAdmin && !!canSign && !history }, "*"); }
    catch { /* frame gone */ }
  };
  useEffect(() => { sendData(); sendCells(); sendWeek(); sendSm(); }, [dataKey]);   // eslint-disable-line
  useEffect(() => { sendWeek(); }, [weekKey]);                // eslint-disable-line
  useEffect(() => { sendSm(); }, [smSignKey]);                // eslint-disable-line
  useEffect(() => { sendCells(); }, [cellsKey]);              // eslint-disable-line
  const onFrameLoad = () => {
    // 2026-11-17 (operator: "sheet khulti hai to size bada rehta hai, 1-2 sec
    // baad fit hoti hai") — zoom FIRST: the sheet handles its messages in
    // order, and filling the MES data (Track: 2 shifts × 31 days) kept it busy
    // ~1.5 s before it got to the zoom, so the sheet sat at full size until then.
    sendZoom(scale);
    sendFill();
    sendData();
    sendCells();
    sendFormat();
    sendWeek();
    sendSm();
    // the sheet's top row for the header (sent by the sheet itself too; this is a re-ask)
    try { frameRef.current && frameRef.current.contentWindow.postMessage({ type: "cb-bar-get" }, "*"); }
    catch { /* frame gone */ }
    clearTimeout(fallbackRef.current);
    if (!v.fluid) fallbackRef.current = setTimeout(() => setInner(x => (x === null ? false : x)), 1500);
  };
  // panelFit: 2026-11-30 (operator, panel 30.20: "heading ke neeche jo buttons hai unko heading wali row
  // me right side me kar de") - the buttons sit on the heading's row at the right; any that do not fit
  // wrap to a next row, also at the right.
  // the sheet's own top row, only while it belongs to the sheet now shown
  const bar = sheetBar && sheetBar.src.split("#")[0] === docPath(v) ? sheetBar : null;
  // 2026-11-26: the details the header line used to show, now the heading's tooltip
  const headTip = [
    caption == null && v.cin ? (cinData ? `${cinData.no} · ${cinData.line_name || ""} · ${cinData.label}`
        + `${cinData.who ? ` · ${cinData.who}` : ""} · ${cinData.status_text}${cinFill(cinData)}` : "")
      : caption != null ? (typeof caption === "string" ? caption : "")
      : `${sheet.side} side · Sheet ${String(n).padStart(2, "0")}` + (history
        ? ` · saved copy${history.savedAt ? `, saved ${history.savedAt}` : ""} · read-only`
        : v.view ? "" : (v.m4 || v.ops) ? ` · entries are saved${cbAdmin ? " · admin: any day up to today can be edited" : " · only today's entries can be changed"}`
        : v.cells ? (cellWant ? ` · entries are saved automatically${v.rej ? " · Red Bin rejections filled in" : ""}`
                                + (cbAdmin ? " · admin: any day up to today can be edited" : " · only today's entries can be changed")
                              : " · pick a line in the filter to enter data")
        : v.rej ? " · rejections from the Red Bin portal · click a quantity for its summary" : " · entries are not saved yet"),
    ...((bar && bar.info) || []).map(x => x.text),
  ].filter(Boolean).join("\n");
  const head = (
    <div ref={headRef} style={{ display: "flex", alignItems: "center", gap: panelFit ? 8 : 10,
                  padding: panelFit ? "8px 12px" : "10px 14px", flexWrap: "wrap",
                  justifyContent: panelFit ? "flex-end" : undefined,
                  borderBottom: "1px solid #e2e8f0", background: "#f8fafc" }}>
      <span style={{ fontSize: 20 }}>{sheet.icon}</span>
      <div style={{ minWidth: 0, flex: panelFit ? "1 1 auto" : "1 1 200px" }}>
        {/* 2026-11-26 (operator): only the heading — the grey details line and the sheet's
            hints under it are gone; they stay readable as the heading's tooltip */}
        <div title={headTip} style={{ fontSize: 16, fontWeight: 800, color: "#0f172a" }}>{sheet.label}</div>
      </div>
      {bar && bar.tools.map(t => (t.kind === "select" ? (
        <label key={`s${t.id}`} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12,
                                         fontWeight: 600, color: "#475569" }}>
          {String(t.label || "")}
          <select value={String(t.value ?? "")} disabled={!!t.disabled}
                  onChange={e => {
                    const val = e.target.value;
                    setSheetBar(b => (b ? { ...b, tools: b.tools.map(x => (x.id === t.id ? { ...x, value: val } : x)) } : b));
                    barAct(t.id, val);
                  }}
                  style={{ ...btn, padding: "5px 8px", maxWidth: 280 }}>
            {(Array.isArray(t.options) ? t.options : []).map((o, i) => (
              <option key={i} value={String(o.value ?? "")}>{String(o.text ?? "")}</option>))}
          </select>
        </label>
      ) : (
        <button key={`b${t.id}`} onClick={() => barAct(t.id)} disabled={!!t.disabled}
                title={String(t.title || "")}
                style={{ ...btn, opacity: t.disabled ? 0.5 : 1, cursor: t.disabled ? "default" : "pointer" }}>
          {String(t.text || "")}</button>
      )))}
      {variants.length > 1 && (
        <div style={{ display: "flex", border: "1px solid #cbd5e1", borderRadius: 8, overflow: "hidden",
                      flexWrap: panelFit ? "wrap" : undefined }}>
          {variants.map((x, i) => (
            <button key={docId(x)} onClick={() => setVi(i)} style={{
              border: "none", padding: "6px 12px", fontSize: 13, fontWeight: 700, cursor: "pointer",
              fontFamily: "inherit", background: i === vi ? "#1e40af" : "#fff",
              color: i === vi ? "#fff" : "#334155" }}>{x.label}</button>
          ))}
        </div>
      )}
      {/* 2026-11-28: a rejected week of this sheet — the reason, and "↻ Send week N again" */}
      {!history && weekNow && weekNow.filter(w => w.status === "REJECTED").map(w => (
        <span key={`rej${w.week}`} data-week-rejected={w.week} style={{ display: "inline-flex", alignItems: "center", gap: 6, maxWidth: 520 }}>
          <span title={`Week ${w.week} rejected by ${String(w.by || "").toUpperCase()}: ${w.reason || ""}`}
                style={{ fontSize: 12, fontWeight: 700, color: "#b91c1c", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            Week {w.week} rejected{w.by ? ` by ${String(w.by).toUpperCase()}` : ""}: {w.reason}</span>
          {w.can_resend && (
            <button type="button" onClick={() => resendWeek(w.week)} disabled={!!weekSend.busy} data-week-resend-cb={w.week}
                    title="After correcting this week's boxes: send it to the section in-charge again"
                    style={{ ...btn, fontWeight: 700, whiteSpace: "nowrap", background: "#2563eb", borderColor: "#1d4ed8", color: "#fff" }}>
              {weekSend.busy === w.week ? "Sending…" : `↻ Send week ${w.week} again`}
            </button>
          )}
        </span>
      ))}
      {weekSend.msg && <span style={{ fontSize: 12, fontWeight: 700, color: "#15803d" }}>{weekSend.msg}</span>}
      {weekSend.err && <span style={{ fontSize: 12, fontWeight: 700, color: "#b91c1c" }}>{weekSend.err}</span>}
      {/* 2026-11-28 (operator): Quality's ✕ Reject with a reason, beside ✓ Approve / Approve & Close —
          the note goes back to the production login that sent it */}
      {v.cin && cinData && cinData.can_reject && !cinReadOnly && !adminEdit && (
        <button type="button" onClick={() => setCinRejecting(true)} data-cin-reject
                title="Send the note back to production with a reason"
                style={{ ...btn, fontWeight: 700, background: "#fff", borderColor: "#b91c1c", color: "#b91c1c" }}>
          ✕ Reject
        </button>
      )}
      {v.cin && cinRejecting && cinData && (
        <RejectDialog title={`Reject ${cinData.no}`} what={`${cinData.line_name || ""} · ${cinData.label || ""}${cinData.status === "END_PENDING" ? " · closing part" : " · Part A"}`}
                      onCancel={() => setCinRejecting(false)}
                      onSubmit={async (reason) => {
                        const r = await api.post(`/api/control-board/cin/${cinData.id}/reject`, { reason }, tokenRef.current);
                        setCinRejecting(false);
                        setCinTick(x => x + 1);
                        if (onCinSaved) onCinSaved(r);
                      }} />
      )}
      {v.cin && cinData && cinData.rejected && !cinReadOnly && (
        <span data-cin-rejected style={{ fontSize: 12, fontWeight: 700, color: "#b91c1c", maxWidth: 360, overflow: "hidden",
                                         textOverflow: "ellipsis", whiteSpace: "nowrap" }}
              title={`Rejected by ${String(cinData.rejected.by || "Quality").toUpperCase()}: ${cinData.rejected.reason}`}>
          Rejected by {String(cinData.rejected.by || "Quality").toUpperCase()}: {cinData.rejected.reason}
        </span>
      )}
      {v.cin && cinSub && (
        <button onClick={submitCin} disabled={cinSub.done || cinSub.wait}
                title={cinSub.title || (cinSub.missing ? "Fill the red boxes first" : "")}
                style={{ ...btn, fontWeight: 700,
                         ...(cinSub.done ? { background: "#dcfce7", borderColor: "#86efac", color: "#15803d", cursor: "default" }
                           : { background: "#15803d", borderColor: "#15803d", color: "#fff",
                               opacity: cinSub.missing || cinSub.wait ? 0.55 : 1,
                               cursor: cinSub.wait ? "wait" : "pointer" }) }}>
          {cinSub.text || "Submit to Quality"}
        </button>
      )}
      {/* 2026-11-26 (operator): the zone OJT of the operator's process, attached by MES (Standard Data → OJT) */}
      {v.cin && cinData && cinData.ojt && (
        <button type="button" onClick={() => setOjtOpen(cinData.ojt.id)} title={`OJT attached: ${cinData.ojt.subjects || ""}`}
                style={{ ...btn, background: "#fdf4ff", borderColor: "#f0abfc", color: "#a21caf", fontWeight: 800 }}>🎓 OJT</button>
      )}
      <button data-export onClick={savePdf} disabled={pdf.state === "busy"} title="Save this sheet as an A3 PDF"
              style={{ ...btn, background: "#1e40af", borderColor: "#1e40af", color: "#fff", fontWeight: 700,
                       opacity: pdf.state === "busy" ? 0.6 : 1, cursor: pdf.state === "busy" ? "wait" : "pointer" }}>
        {pdf.state === "busy" ? "Saving PDF…" : "Save PDF"}
      </button>
      <button onClick={printSheet} title="Print this sheet" style={btn}>Print</button>
      {pdf.note &&<span style={{ fontSize: 12, fontWeight: 600, color: pdf.state === "error" ? "#b91c1c" : "#15803d" }}>
        {pdf.note}</span>}
      {!pdf.note && cellNote.text && <span title={cellNote.text} style={{ fontSize: 12, fontWeight: 600,
        maxWidth: 340, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",   // never pushes the buttons down
        color: cellNote.state === "error" ? "#b91c1c" : cellNote.state === "busy" ? "#64748b" : "#15803d" }}>{cellNote.text}</span>}
      {/* 2026-11-26 (operator): Full screen as a symbol; Close in light red */}
      <button onClick={() => setFull(f => !f)} title={full ? "Exit full screen" : "Full screen"}
              aria-label={full ? "Exit full screen" : "Full screen"}
              style={{ ...btn, padding: "6px 9px", display: "inline-flex", alignItems: "center", justifyContent: "center" }}>
        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3"
             strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d={full ? "M9 3v6H3M15 3v6h6M9 21v-6H3M15 21v-6h6" : "M3 9V3h6M21 9V3h-6M3 15v6h6M21 15v6h-6"} />
        </svg>
      </button>
      {!noClose && <button onClick={() => { setFull(false); onClose(); }} title="Close" aria-label="Close"
                           style={{ ...btn, background: "#fee2e2", borderColor: "#fca5a5", color: "#b91c1c", fontWeight: 800 }}>✕</button>}
    </div>
  );
  const useTransform = scale < 1 && inner === false;
  // 2026-11-17 — the frame stays hidden until the sheet is drawn at its fitted
  // size (sheet zoomed itself, or the transform fallback, or no scaling needed),
  // so the full-size sheet never flashes up before it shrinks to fit.
  const fitted = v.fluid || scale >= 1 || inner === true || useTransform;
  // 2026-11-17 — the fit zoom rides in the frame address (#cbz=…, read by
  // cb-pdf.js as soon as the sheet is parsed), so the sheet is drawn fitted
  // without waiting for its load event.  The address is fixed once per sheet
  // (and per full-screen switch) after the box has been measured, so a later
  // resize never reloads the frame — later zoom changes still go by message.
  const srcRef = useRef({ key: null, src: null });
  const srcKey = `${vId}|${full ? 1 : 0}`;
  if (srcRef.current.key !== srcKey && (v.fluid || box.w > 0)) {
    srcRef.current = { key: srcKey,
                       // cbh=1: the sheet's own Save PDF / Print are hidden (this header has them)
                       src: docPath(v) + "#cbh=1" + (!v.fluid && scale < 1 ? `&cbz=${scale.toFixed(4)}` : "")
                            + (fillRoom > 0 ? `&cbfill=${fillRoom}` : "") };
    zoomSentRef.current = !v.fluid && scale < 1 ? Number(scale.toFixed(4)) : 1;
  }
  const frameSrc = srcRef.current.key === srcKey ? srcRef.current.src : null;
  const frame = (
    <div ref={boxRef} style={{ position: "relative", overflow: "hidden", background: "#e9ecef",
                               flex: full ? 1 : undefined, minHeight: 0,
                               height: full ? undefined
                                     // panelFit: exactly the sheet at its fitted zoom (no empty grey,
                                     // no scroll); until the sheet reports its size, the room left
                                     : panelFit && !useTransform
                                       ? (v.fluid ? (contentH > 0 ? Math.min(contentH + 4, availH || contentH + 4) : (availH || 620))
                                          : natH > 0 ? Math.ceil(natH * scale) + 4 : (availH || 620))
                                     // fitHeight: the sheet's own drawn height once it reports it;
                                     // until then (or a sheet that never reports) the usual height
                                     : fitHeight && contentH > 0 ? Math.ceil(useTransform ? contentH * scale : contentH) + 4
                                     : "max(620px, calc(100vh - 180px))" }}>
      {!fitted && (
        <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
                      color: "#64748b", fontSize: 14, fontWeight: 600 }}>Opening sheet…</div>
      )}
      {frameSrc && <iframe key={vId} ref={frameRef} onLoad={onFrameLoad}
              title={`${sheet.label} — ${v.label}`} src={frameSrc}
              sandbox="allow-scripts allow-modals"
              style={{ ...(useTransform
                ? { position: "absolute", left: 0, top: 0, border: "none", width: natW,
                    height: box.h / scale, transform: `scale(${scale})`, transformOrigin: "0 0" }
                : panelW
                ? { position: "absolute", top: 0, border: "none", height: "100%",
                    left: Math.max(0, Math.floor((box.w - natW * scale) / 2)), width: Math.ceil(natW * scale) + 2 }
                : { position: "absolute", inset: 0, border: "none", width: "100%", height: "100%" }),
                visibility: fitted ? "visible" : "hidden" }} />}
    </div>
  );
  const rjModal = rjOpen && (
    <RejectionListReport title={rjOpen.title} token={token} z={10500}
                         records={(rjData?.records || []).filter(r => rjOpen.ids.includes(String(r.id)))}
                         context={rjData || {}} onClose={() => setRjOpen(null)} />
  );
  const slipModal = slipView && (
    <div style={{ position: "fixed", inset: 0, zIndex: 10500 }}>
      <Suspense fallback={null}>
        <BreakdownSlipPaper row={slipView} showRetro onClose={() => setSlipView(null)} />
      </Suspense>
    </div>
  );
  const cinModal = cinView && (
    <div role="dialog" aria-label="Change Information Note"
         style={{ position: "fixed", inset: 0, zIndex: 10500, background: "rgba(15,23,42,.55)", overflow: "auto",
                  padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 12px) 12px 12px" }}>
      {cinView.auto && (
        <div style={{ maxWidth: 1180, margin: "0 auto 8px", background: "#fef2f2", border: "1.5px solid #fca5a5",
                      borderRadius: 10, padding: "8px 12px", fontSize: 13, fontWeight: 700, color: "#991b1b" }}>
          Change Information Note required: this operator's mark needs a note on its first day. Fill Part A below.
        </div>
      )}
      <div style={{ maxWidth: 1180, margin: "0 auto" }}>
        <SheetDoc sheet={CIN_SHEET} n={0} variants={CIN_VARIANTS} token={token} cinId={cinView.id}
                  panelFit={panelFit} adminEdit={adminEdit}
                  onClose={() => { setCinView(null); setM4Tick(x => x + 1); }} />
      </div>
    </div>
  );
  if (full) {
    return (
      <div style={{ position: "fixed", inset: 0, zIndex: 9500, background: "#fff", display: "flex",
                    flexDirection: "column",
                    // installed app: start below the status bar (0 on the website)
                    paddingTop: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1))" }}>
        {head}
        {frame}
        {rjModal}
        {slipModal}
        {cinModal}
        {signModal}
        {ojtOpen && <OjtModal id={ojtOpen} token={token} readOnly={cinReadOnly} editOld={adminEdit} onClose={() => setOjtOpen(null)} />}
      </div>
    );
  }
  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, overflow: "hidden",
                  boxShadow: "0 1px 3px rgba(0,0,0,.05)" }}>
      {head}
      {frame}
      {rjModal}
      {slipModal}
      {cinModal}
      {signModal}
      {ojtOpen && <OjtModal id={ojtOpen} token={token} readOnly={cinReadOnly} editOld={adminEdit} onClose={() => setOjtOpen(null)} />}
    </div>
  );
}

function SheetDemo({ sheet, n, date, zoneName, lineName, note, onClose, token }) {
  const cols = ["No.", "Item", "Standard", "Actual", "Remarks", "Sign"];
  const fmtText = useFormatNo(fmtKeyOf(sheet, null), token);   // 2026-11-25
  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, overflow: "hidden",
                  boxShadow: "0 1px 3px rgba(0,0,0,.05)" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 16px",
                    borderBottom: "1px solid #e2e8f0", background: "#f8fafc" }}>
        <span style={{ fontSize: 20 }}>{sheet.icon}</span>
        <div style={{ minWidth: 0, flex: 1 }}>
          <div style={{ fontSize: 16, fontWeight: 800, color: "#0f172a" }}>{sheet.label}</div>
          <div style={{ fontSize: 12, color: "#64748b" }}>
            {sheet.side} side · Sheet {String(n).padStart(2, "0")}
          </div>
        </div>
        <span style={{ fontSize: 11, fontWeight: 700, color: "#b45309", background: "#fffbeb",
                       border: "1px solid #fde68a", borderRadius: 999, padding: "3px 10px" }}>Demo</span>
        <button onClick={onClose} title="Close" style={{
          border: "1px solid #e2e8f0", background: "#fff", color: "#475569", borderRadius: 8,
          padding: "5px 10px", fontSize: 13, cursor: "pointer", fontFamily: "inherit" }}>✕</button>
      </div>

      {/* Placeholder sheet: letterhead, the filter values, and an empty grid */}
      <div style={{ padding: 16 }}>
        {note && (
          <div style={{ marginBottom: 12, padding: "9px 12px", borderRadius: 8, background: "#eff6ff",
                        border: "1px solid #bfdbfe", color: "#1e3a8a", fontSize: 13, fontWeight: 600 }}>{note}</div>
        )}
        <div style={{ border: "1.5px solid #0f172a", borderRadius: 4, overflow: "hidden" }}>
          <div style={{ display: "flex", alignItems: "center", borderBottom: "1.5px solid #0f172a" }}>
            <div style={{ width: 90, alignSelf: "stretch", display: "flex", alignItems: "center",
                          justifyContent: "center", borderRight: "1.5px solid #0f172a", padding: 6 }}>
              <img src="/logo.jpg" alt="" style={{ maxWidth: "100%", maxHeight: 40, objectFit: "contain" }}
                   onError={(e) => { e.currentTarget.style.display = "none"; }} />
            </div>
            <div style={{ flex: 1, textAlign: "center", padding: "8px 10px" }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: "#334155" }}>TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</div>
              <div style={{ fontSize: 17, fontWeight: 800, color: "#0f172a", textTransform: "uppercase" }}>{sheet.label}</div>
            </div>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
                        borderBottom: "1.5px solid #0f172a", fontSize: 12 }}>
            {[["Date", fmtDate(date)], ["Zone", zoneName], ["Line", lineName]].map(([k, v], i) => (
              <div key={k} style={{ padding: "7px 10px", borderLeft: i ? "1px solid #0f172a" : "none" }}>
                <span style={{ color: "#64748b", fontWeight: 700 }}>{k}: </span>
                <span style={{ color: "#0f172a", fontWeight: 700 }}>{v}</span>
              </div>
            ))}
          </div>
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12, minWidth: 520 }}>
              <thead>
                <tr>
                  {cols.map((c, i) => (
                    <th key={c} style={{ padding: "7px 8px", background: "#f1f5f9", color: "#334155",
                                         textAlign: "left", fontWeight: 700, borderBottom: "1px solid #0f172a",
                                         borderLeft: i ? "1px solid #cbd5e1" : "none",
                                         width: i === 0 ? 46 : i === 1 ? "30%" : undefined }}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {Array.from({ length: 8 }, (_, r) => (
                  <tr key={r}>
                    {cols.map((c, i) => (
                      <td key={c} style={{ height: 30, padding: "0 8px", color: "#94a3b8",
                                           borderTop: "1px solid #e2e8f0",
                                           borderLeft: i ? "1px solid #e2e8f0" : "none" }}>
                        {i === 0 ? r + 1 : ""}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        {fmtText && (
          <div className="cb-format-no" style={{ marginTop: 5, textAlign: "center", fontFamily: "Arial, Helvetica, sans-serif",
                                                fontSize: 12, fontWeight: 700, color: "#000", overflowWrap: "anywhere" }}>
            {fmtText}
          </div>
        )}
        <div style={{ marginTop: 10, fontSize: 12, color: "#64748b" }}>
          Demo layout. The actual sheet format will be added here.
        </div>
      </div>
    </div>
  );
}

export default function ControlBoard() {
  const { token, canAccess, user } = useAuth();
  const llData = useLineLayouts(token);          // 2026-12-24: Standard Data → Line Layout
  const swData = useSwct(token);                 // 2026-12-24: Standard Data → SWCT
  // 2026-12-05 (operator): the Quality in-charge login sees only the Q Chart (they fill it daily)
  const qOnly = (user && user.role) === "quality_incharge";
  // 2026-11-21 — portrait LAN panel: opened sheets fit the screen (SheetDoc panelFit)
  const panel = usePanelFit();
  const backPages = BACK_PAGES.filter(p => !p.access || typeof canAccess !== "function" || canAccess(p.access));
  const [lines, setLines]   = useState([]);
  // 2026-11-14 — ?line=<id>&date=YYYY-MM-DD: opened from a line's Control Board
  // View ("Go to Control Board"), the filters start on that line and its day
  const urlQ = useMemo(() => { try { return new URLSearchParams(window.location.search); } catch { return null; } }, []);
  const [date, setDate]     = useState(() => {
    const d = urlQ && urlQ.get("date");
    return d && /^\d{4}-\d{2}-\d{2}$/.test(d) ? d : todayStr();
  });
  const [zone, setZone]     = useState("__all");
  const [lineId, setLineId] = useState("");
  const urlLineDone = useRef(false);
  useEffect(() => {
    const want = urlQ && urlQ.get("line");
    if (urlLineDone.current || !want || !lines.length) return;
    urlLineDone.current = true;
    const l = lines.find(x => String(x.id) === String(want));
    if (l) { setZone(l.zone_name || "No zone"); setLineId(String(l.id)); }
  }, [lines, urlQ]);
  // ?sheet=<key> opens that sheet directly (e.g. /control-board?sheet=track-sheet)
  const [pick, setPick]     = useState(() => {
    try {
      const k = new URLSearchParams(window.location.search).get("sheet");
      if (qOnly) return k === "q-chart" ? k : null;
      return ALL.some(s => s.key === k) || BACK_PAGES.some(p => p.key === k) ? k : null;
    } catch { return null; }
  });
  const pickedPage = backPages.find(p => p.key === pick) || null;

  useEffect(() => { document.title = "Control Board"; }, []);
  // 2026-11-14 (operator: "popup based, not switch page based") — a sheet opens
  // in a popup over the page; the page behind does not scroll while it is open.
  // Closed with its own ✕ only (no backdrop click / Escape: a stray tap must not
  // close a sheet that is still saving what was just typed).
  useEffect(() => {
    if (!pick) return undefined;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = prev; };
  }, [pick]);
  useEffect(() => {
    let alive = true;
    api.get("/api/lines/", token)
      .then(ls => { if (alive) setLines(Array.isArray(ls) ? ls : []); })
      .catch(() => {});
    return () => { alive = false; };
  }, [token]);

  const zoneOf = (l) => l?.zone_name || "No zone";
  const zones = useMemo(() => [...new Set(lines.map(zoneOf))].sort((a, b) => a.localeCompare(b)), [lines]);
  const shownLines = useMemo(
    () => (zone === "__all" ? lines : lines.filter(l => zoneOf(l) === zone))
      .slice().sort((a, b) => String(a.line_name || "").localeCompare(String(b.line_name || ""))),
    [lines, zone]);
  const curLine = lines.find(l => String(l.id) === String(lineId));
  const pickZone = (z) => {
    setZone(z);
    // 16-Nov-2026 zone first: "All zones" clears the line (line only after a zone)
    if (curLine && (z === "__all" || zoneOf(curLine) !== z)) setLineId("");
  };
  const zoneName = curLine ? zoneOf(curLine) : (zone === "__all" ? "All zones" : zone);
  // 2026-11-25 — YWD zone move: YWD_SS / YWD_RC are grouped in zone YWD but keep
  // the Seat Slider / Recliner sheets (layouts, defect-sheet variant): those pick
  // on the line's FEATURE zone; the zone shown stays the real one
  const featZone = curLine ? (curLine.feature_zone_name || zoneOf(curLine)) : zoneName;
  const lineName = curLine ? (curLine.line_name || curLine.line_code || `Line ${curLine.id}`) : "All lines";
  const picked = ALL.find(s => s.key === pick) || null;
  const pickedNo = picked ? ALL.indexOf(picked) + 1 : 0;
  // Sheets with line / month dropdowns: line and month follow the filters until
  // picked inside a sheet (one pick for every sheet); the MES data of a sheet
  // that has some is fetched for that line and month and posted in.
  // tr (2026-12-23): "INR" = the INR Track Record Sheet of a two-model line (?part=INR opens it, e.g. a rejected week)
  const [sheetSel, setSheetSel] = useState({ line_id: null, month: null, tr: null });
  const urlTr = useRef(urlQ && urlQ.get("part") === TR_INR ? TR_INR : null);
  useEffect(() => {
    const tr = urlTr.current && curLine && String(curLine.id) === String(urlQ && urlQ.get("line")) ? urlTr.current : null;
    if (curLine) urlTr.current = null;
    setSheetSel({ line_id: curLine ? curLine.id : null, month: String(date || "").slice(0, 7), tr });
  }, [curLine ? curLine.id : null, date]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 2026-11-22 — the cycle time / target IN FORCE for the month on the sheet
  // (Standard Data keeps every change dated: a past month keeps its old values)
  const [stdTrack, setStdTrack] = useState(null);
  const stdMonth = sheetSel.month || String(date || "").slice(0, 7);
  useEffect(() => {
    if (pick !== "track-sheet") return undefined;
    let alive = true;
    api.get(`/api/standard-data/track-record${/^\d{4}-\d{2}$/.test(stdMonth) ? `?month=${stdMonth}` : ""}`, token)
      .then(r => { if (alive) setStdTrack(Array.isArray(r) ? r : []); })
      .catch(() => { if (alive) setStdTrack([]); });
    return () => { alive = false; };
  }, [pick, token, stdMonth]);
  const loadErr = (e) => (/404|Not Found/i.test(String(e && e.message))
    ? "MES data becomes available after the next MES-API restart." : "Could not load MES data.");
  // Track Record Sheet: man-hour, parts, losses, leader per day
  const [trackSheet, setTrackSheet] = useState({ data: null, loading: false, error: null });
  const [trTick, setTrTick] = useState(0);            // 2026-12-21: reload after an admin edit / delete
  useEffect(() => {
    if (pick !== "track-sheet" || !sheetSel.line_id || !sheetSel.month) return undefined;
    let alive = true;
    setTrackSheet(s => ({ ...s, loading: true, error: null }));
    api.get(`/api/standard-data/track-record/sheet?line_id=${sheetSel.line_id}&month=${sheetSel.month}${trPartQ(sheetSel.tr)}`, token)
      .then(r => { if (alive) setTrackSheet({ data: r, loading: false, error: null }); })
      .catch(e => { if (alive) setTrackSheet({ data: null, loading: false, error: loadErr(e) }); });
    return () => { alive = false; };
  }, [pick, sheetSel.line_id, sheetSel.month, sheetSel.tr, token, trTick]);
  const onDataChanged = (kind) => { if (kind === "track-record") setTrTick(t => t + 1); };
  const onDataSelect = (kind, msg) => {
    const p = trParse(msg && msg.line_id);             // 2026-12-23: "<id>:INR" = the INR Track Record Sheet
    const lid = p.line_id, tr = kind === "track-record" ? p.part : null;
    const mon = (msg && msg.month) || sheetSel.month;
    setSheetSel(s => (s.line_id === lid && s.month === mon && (s.tr || null) === tr) ? s : { line_id: lid, month: mon, tr });
  };
  // line list of the dropdowns (the lines this login may see), zone by zone
  const lineOpts = useMemo(() => lines
    .map(l => ({ line_id: l.id, line_name: l.line_name || l.line_code || `Line ${l.id}`, zone_name: zoneOf(l) }))
    .sort((a, b) => a.zone_name.localeCompare(b.zone_name) || a.line_name.localeCompare(b.line_name)),
  [lines]);
  // 2026-12-05 (operator): Standard Data lists every line; the Track Record
  // dropdown keeps only the lines this login may see (a zone login: its own zone)
  const seeIds = useMemo(() => new Set(lines.map(l => String(l.id))), [lines]);
  const docData = {
    "track-record": stdTrack ? {
      // Loop Pipe: 2nd pair; 2026-12-01: remark at the red line; 2026-12-23: YWD_SS = two rows, (OTR) and (INR)
      lines: trSheetLines(stdTrack.filter(r => seeIds.has(String(r.line_id)))),
      line_id: trKey(sheetSel.line_id, sheetSel.tr),
      month: sheetSel.month,
      sheet: trackSheet.data, loading: trackSheet.loading, error: trackSheet.error,
    } : null,
    "line-month": { lines: lineOpts, line_id: sheetSel.line_id, month: sheetSel.month },
  };
  const docCtx = { zoneName: featZone, lineName, hasLine: !!curLine, all: zone === "__all" && !curLine,
                   lineZone: curLine ? (curLine.zone_name || "") : zoneName,
                   isYRASS: !!curLine && /^YRA[\s_-]?SS$/i.test(String(lineName).trim()) };
  // 2026-12-24: Layout / Yamazumi Chart = the line's layout group (Standard Data → Line Layout) once loaded
  // 25-Dec-2026: a zone without a line = the groups of THAT zone's lines (this page's own line list)
  const zoneLines = !curLine && zone !== "__all" ? lines.filter(l => zoneOf(l) === zone).map(l => Number(l.id)) : null;
  const llVariants = picked && picked.key === "layout-yamazumi"
    ? lineLayoutVariants(llData, { lineId: curLine ? curLine.id : null, zoneName: docCtx.lineZone, all: docCtx.all, zoneLines }) : null;
  // 2026-12-24: Standard Work Monitoring (SWCT) = the line's SWCT group (Standard Data → SWCT) once loaded
  const swVariants = picked && picked.key === "std-work-monitor"
    ? swctVariants(swData, { lineId: curLine ? curLine.id : null, zoneName: docCtx.lineZone, all: docCtx.all, zoneLines }) : null;
  const docVariants = llVariants ? llVariants
    : swVariants ? swVariants
    : picked && DOCS[picked.key]
    ? DOCS[picked.key].filter(v => !v.match || v.match(docCtx))
    : [];

  const section = (title, list, offset, pages = []) => (
    <div style={{ marginBottom: 18 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
        <span style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", letterSpacing: ".04em",
                       textTransform: "uppercase" }}>{title}</span>
        <span style={{ fontSize: 11, fontWeight: 700, color: "#1e40af", background: "rgba(30,64,175,.08)",
                       border: "1px solid rgba(30,64,175,.18)", borderRadius: 999, padding: "1px 9px" }}>
          {list.length} sheets
        </span>
        <span style={{ flex: 1, height: 1, background: "#e2e8f0" }} />
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 10 }}>
        {[...list, ...pages].map((s, i) => (
          <SheetButton key={s.key} sheet={s} n={offset + i + 1} active={pick === s.key}
                       onClick={() => setPick(p => (p === s.key ? null : s.key))} />
        ))}
      </div>
    </div>
  );

  return (
    <div style={{ padding: "18px 22px 60px", color: "#0f172a", minHeight: "100vh", background: "#f8fafc",
                  fontFamily: "'Barlow',sans-serif" }}>
      <PageTopbar leading="Control" accent="Board" />

      {/* Filters */}
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", margin: "16px 0 18px",
                    background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, padding: "14px 16px" }}>
        <div>
          <label style={lbl}>Date</label>
          <DateInput value={date} onChange={e => setDate(e.target.value)} style={inp} />
        </div>
        <div>
          <label style={lbl}>Zone</label>
          <ZoneSelect allValue="__all" value={zone} onChange={e => pickZone(e.target.value)} style={inp}>
            <option value="__all">All zones</option>
            {zones.map(z => <option key={z} value={z}>{z}</option>)}
          </ZoneSelect>
        </div>
        <div>
          <label style={lbl}>Line</label>
          <select value={lineId} onChange={e => setLineId(e.target.value)} style={{ ...inp, minWidth: 200 }}
                  disabled={zone === "__all"} title={zone === "__all" ? "Pick a zone first" : ""}>
            <option value="">{zone === "__all" ? "All lines (pick a zone)" : "All lines"}</option>
            {shownLines.map(l => <option key={l.id} value={l.id}>{l.line_name || l.line_code || `Line ${l.id}`}</option>)}
          </select>
        </div>
        <div style={{ marginLeft: "auto", fontSize: 12, color: "#64748b", paddingBottom: 9 }}>
          {fmtDate(date)} · {zoneName} · {lineName}
        </div>
      </div>

      {qOnly ? section("Q Chart", FRONT.filter(s => s.key === "q-chart"), FRONT.findIndex(s => s.key === "q-chart"))
        : <>{section("Front side", FRONT, 0)}
            {section("Back side", BACK, FRONT.length, backPages)}</>}

      {pick && (
        <div role="dialog" aria-modal="true"
             style={{ position: "fixed", inset: 0, zIndex: 9400, background: "rgba(2,6,23,.72)", overflowY: "auto",
                      // installed app: start below the status bar (0 on the website)
                      padding: `calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 14px) 14px ${panel ? 12 : 30}px` }}>
          <div style={{ maxWidth: 1900, margin: "0 auto" }}>
      {pickedPage ? (
        <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, overflow: "hidden",
                      boxShadow: "0 1px 3px rgba(0,0,0,.05)" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 16px",
                        borderBottom: "1px solid #e2e8f0", background: "#f8fafc" }}>
            <span style={{ fontSize: 20 }}>{pickedPage.icon}</span>
            <div style={{ minWidth: 0, flex: 1 }}>
              <div style={{ fontSize: 16, fontWeight: 800, color: "#0f172a" }}>{pickedPage.label}</div>
              <div style={{ fontSize: 12, color: "#64748b" }}>Back side · Red Bin portal rejections, zone and line wise</div>
            </div>
            <button onClick={() => setPick(null)} title="Close" style={{
              border: "1px solid #e2e8f0", background: "#fff", color: "#475569", borderRadius: 8,
              padding: "5px 10px", fontSize: 13, cursor: "pointer", fontFamily: "inherit" }}>✕</button>
          </div>
          <div style={{ background: "#f8fafc" }}>
            <Suspense fallback={<div style={{ padding: 24, color: "#64748b", fontSize: 14 }}>Loading…</div>}>
              <LineRejection embedded />
            </Suspense>
          </div>
        </div>
      ) : picked && docVariants.length > 0 && docVariants.every(v => v.stack) ? (
        // several sheets of one format, one under the other (Operator Status: Sheet 1 / Sheet 2)
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          {/* 2026-12-18 (operator: no double Close) — the ✕ on the first sheet only; each sheet keeps Print / Full screen */}
          {docVariants.map((v, i) => (
            <SheetDoc key={`${v.data}:${v.ops || v.label}`} sheet={{ ...picked, label: `${picked.label} — ${v.label}` }} n={pickedNo}
                      variants={[v]} zoneName={featZone} fileTag={`${curLine ? lineName : zoneName} ${date}`}
                      token={token} docData={docData} onDataSelect={onDataSelect} onDataChanged={onDataChanged}
                      onClose={() => setPick(null)} noClose={i > 0}
                      pageSel={{ line_id: curLine ? curLine.id : null, date }}
                      panelFit={panel} stackN={docVariants.length} canSign />
          ))}
        </div>
      ) : picked && docVariants.length > 0 ? (
        <SheetDoc sheet={picked} n={pickedNo} variants={docVariants} zoneName={featZone}
                  fileTag={`${curLine ? lineName : zoneName} ${date}`} token={token}
                  docData={docData} onDataSelect={onDataSelect} onDataChanged={onDataChanged} onClose={() => setPick(null)}
                  pageSel={{ line_id: curLine ? curLine.id : null, date }} panelFit={panel} canSign />
      ) : picked ? (
        <SheetDemo sheet={picked} n={pickedNo} date={date} zoneName={zoneName} lineName={lineName}
                   note={DOCS[picked.key] ? (DOC_NOTES[picked.key] || "Format not added for this line yet.") : null}
                   onClose={() => setPick(null)} token={token} />
      ) : null}
          </div>
        </div>
      )}
    </div>
  );
}

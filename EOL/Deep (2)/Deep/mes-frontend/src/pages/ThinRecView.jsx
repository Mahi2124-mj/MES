// pages/ThinRecView.jsx — 2026-12-23 (operator): "thin rec ke name se management wala dashboard … jaise
// control board view banaya tha waise hi … final machine ka graph nahi chahiye and takt balance chart bhi
// nahi chahiye and jo khali space bacha usme mujhe extra tiles chahiye".
//
// The Control Board View layout (ControlBoardView.jsx, not changed) for the Thin Recliner line:
//   header · KPI band (gauges, Production / Cycle / Takt, Loss Distribution, Poka-Yoke, Sensor Health) ·
//   shift timeline · hourly table + CT Distribution · board documents
// without the Final machine CT Graph and without the TAKT Balance Chart.  Their space holds 8 tiles:
//   where the CT Graph was:   1 Faults · 2 Rejection Qty (station-wise) · 3 Cycle Time (station-wise) · 4 Lot Information
//   where the TAKT chart was: 5 Guide Measure ST#2 · 6 Stacking Force ST#12 · 7 Spring OK/NG ST#13 · 8 Barcode Marking ST#17
//
// Thin Recliner has NO MES line, machine or PLC yet, so nothing here calls a line API: every tile says
// "No data yet".  The data will come from the line's own PC / database — wire it in loadThinRecData() only.
// Read-only: nothing here writes anything.
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import SlideNav from "../components/SlideNav";
import { LanRefreshSlot } from "../components/LanRefresh";

// ── THE ONE PLACE TO WIRE THE DATA ─────────────────────────────────────────────
// Return null while nothing is connected, else an object with any of these keys (a missing key = "No data yet"):
//   faults, rejections, stationCt, lot : [{ label, value }]                  (rows, e.g. station + qty)
//   guide, stacking                    : { value, unit, lsl, usl, ok, ng }   (last measured value + counts)
//   spring, barcode                    : { last: "OK" | "NG", ok, ng }       (last part + counts)
async function loadThinRecData() {
  return THIN_REC_DEMO ? DEMO : null;
}

// 2026-12-23 (operator: "thin rec wale dashboard me dummy data fill kar de"): dummy figures to check the layout,
// shown with a DEMO DATA badge.  Set THIN_REC_DEMO = false (or return real data above) when the line is connected.
const THIN_REC_DEMO = true;
const CT_BINS = Array.from({ length: 21 }, (_, i) => 10 + i);           // 10 … 30 s
const DEMO = {
  demo: true,
  model: "THIN_REC_RH",
  gauges: { oee: 86.6, availability: 92.1, performance: 95.6, quality: 98.4 },
  production: { plan: 800, actual: 770, ok: 758, alarm: 12 },
  cycle: { ideal: 15.0, avg: 15.7, status: "RUNNING" },
  takt: { plan: 16.7, actual: 15.9 },
  losses: { speed: 540, setup: 300, quality: 180, breakdown: 420, material: 150, changeover: 0, others: 100 },   // seconds
  poka: { ok: true, checks: 12 },
  sensor: { ok: 18, total: 20 },
  // shift A 08:30 → 17:15 (525 min); [from, to, status] in minutes from 08:30, "now" = 12:40
  shift: { name: "A", start: "08:30", end: "17:15", minutes: 525, now: 250 },
  timeline: [[0, 5, "SETUP"], [5, 58, "RUNNING"], [58, 65, "BREAKDOWN"], [65, 90, "RUNNING"], [90, 100, "BREAK"],
             [100, 160, "RUNNING"], [160, 165, "MATERIAL"], [165, 210, "RUNNING"], [210, 245, "BREAK"], [245, 250, "RUNNING"]],
  slots: [
    { label: "08:30-09:30", plan: 220, ok: 209, alarm: 3, actual: 212 },
    { label: "09:30-10:30", plan: 200, ok: 191, alarm: 3, actual: 194 },
    { label: "10:30-11:30", plan: 240, ok: 232, alarm: 4, actual: 236 },
    { label: "11:30-13:05", plan: 140, ok: 126, alarm: 2, actual: 128, current: true },
    { label: "13:05-14:05" }, { label: "14:05-15:05" }, { label: "15:05-16:05" }, { label: "16:05-17:15" },
  ],
  ctHist: CT_BINS.map(x => Math.round(900 * Math.exp(-((x - 15.2) ** 2) / (2 * 1.5 ** 2)) + (x > 17 ? 40 * Math.exp(-(x - 17) / 4) : 0))),
  faults: [
    { label: "ST#5 Rivet press · pressure low", value: "3" },
    { label: "ST#9 Clamp not home", value: "2" },
    { label: "ST#12 Force out of range", value: "1" },
    { label: "ST#17 Marking camera", value: "1" },
  ],
  rejections: [
    { label: "ST#2 Guide measure", value: "3" }, { label: "ST#12 Stacking force", value: "4" },
    { label: "ST#13 Spring check", value: "3" }, { label: "ST#17 Barcode marking", value: "2" },
    { label: "Total", value: "12" },
  ],
  stationCt: [
    { label: "ST#2", value: "13.8 s" }, { label: "ST#5", value: "14.6 s" }, { label: "ST#9", value: "15.1 s" },
    { label: "ST#12", value: "15.4 s max" }, { label: "ST#13", value: "12.9 s" }, { label: "ST#17", value: "11.7 s" },
  ],
  lot: [
    { label: "Lot no.", value: "TR-2312-A04" }, { label: "Model", value: "THIN REC RH" },
    { label: "Lot qty", value: "500" }, { label: "Done", value: "312" }, { label: "Started", value: "10:42" },
  ],
  guide:    { value: "12.46", unit: "mm", lsl: "12.30", usl: "12.60", ok: 767, ng: 3 },
  stacking: { value: "2.84",  unit: "kN", lsl: "2.50",  usl: "3.20",  ok: 766, ng: 4 },
  spring:   { last: "OK", ok: 767, ng: 3 },
  barcode:  { last: "OK", ok: 768, ng: 2 },
};
const hms = (sec) => [Math.floor(sec / 3600), Math.floor(sec / 60) % 60, sec % 60].map(n => String(n).padStart(2, "0")).join(":");
const minToClock = (start, m) => { const [h, mm] = start.split(":").map(Number); const t = (h * 60 + mm + m) % 1440;
  return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`; };
const REFRESH_MS = 30000;

const DOC_BASE = "/control-board-docs/";
const SHEETS = {
  track:  { file: "track-record-sheet.html",      width: 1710, title: "Track Record Sheet" },
  m4:     { file: "4m-change-control-sheet.html", width: 1690, title: "4M Change Control Sheet" },
  defect: { file: "defect-recording-sheet.html",  width: 1725, title: "Defect Recording Sheet" },
  safety: { file: "annual-safety-chart.html",     width: 1445, title: "Annual Safety Chart" },
};
const CT_LEFT_PCT = 60.2;          // as on Control Board View: hourly table + tiles left, CT Distribution right

const STATUS_CLR = {
  RUNNING: "#22c55e", BREAKDOWN: "#ef4444", TOOLROOM: "#ec4899", QUALITY: "#f97316", MATERIAL: "#eab308",
  SETUP: "#3b82f6", CHANGE_OVER: "#06b6d4", OTHERS: "#a855f7", BREAK: "#7dd3fc",
};
const LOSSES = [
  { key: "speed", label: "Speed Loss", color: STATUS_CLR.RUNNING },
  { key: "setup", label: "Setup", color: STATUS_CLR.SETUP },
  { key: "quality", label: "Quality", color: STATUS_CLR.QUALITY },
  { key: "breakdown", label: "Breakdown", color: STATUS_CLR.BREAKDOWN },
  { key: "material", label: "Material", color: STATUS_CLR.MATERIAL },
  { key: "changeover", label: "Change Over", color: STATUS_CLR.CHANGE_OVER },
  { key: "others", label: "Others", color: STATUS_CLR.OTHERS },
];
const LEGEND = [
  ["RUNNING", STATUS_CLR.RUNNING], ["BREAKDOWN / MAINT", STATUS_CLR.BREAKDOWN], ["TOOLROOM", STATUS_CLR.TOOLROOM],
  ["QUAL ISSUE", STATUS_CLR.QUALITY], ["MATERIAL", STATUS_CLR.MATERIAL], ["SETUP", STATUS_CLR.SETUP],
  ["CHANGE OVER", STATUS_CLR.CHANGE_OVER], ["OTHERS", STATUS_CLR.OTHERS], ["BREAK", STATUS_CLR.BREAK],
];
const LINE_TILES = [
  { key: "faults",     kind: "rows",    title: "Faults",          tag: "Line",         hint: "Faults by station" },
  { key: "rejections", kind: "rows",    title: "Rejection Qty",   tag: "Station-wise", hint: "Rejected parts per station" },
  { key: "stationCt",  kind: "rows",    title: "Cycle Time",      tag: "Station-wise", hint: "Average cycle time per station" },
  { key: "lot",        kind: "rows",    title: "Lot Information", tag: "Running lot",  hint: "Lot no. · model · quantity" },
];
const STATION_TILES = [
  { key: "guide",    kind: "measure", title: "Guide Measure",   tag: "ST#2",  hint: "Measured value vs limits" },
  { key: "stacking", kind: "measure", title: "Stacking Force",  tag: "ST#12", hint: "Force vs limits" },
  { key: "spring",   kind: "status",  title: "Spring OK / NG",  tag: "ST#13", hint: "Spring check per part" },
  { key: "barcode",  kind: "status",  title: "Barcode Marking", tag: "ST#17", hint: "Marking check per part" },
];

// production day runs 08:30 → 08:30 (before 08:30 = the day before)
function productionDay(now) {
  const d = new Date(now);
  if (d.getHours() * 60 + d.getMinutes() < 8 * 60 + 30) d.setDate(d.getDate() - 1);
  const day = d.toLocaleDateString("en-GB", { weekday: "short" });
  return `${day},${String(d.getDate()).padStart(2, "0")}-${String(d.getMonth() + 1).padStart(2, "0")}-${d.getFullYear()}`;
}

function Gauge({ label, size, textSub, isMain = false, value = null, text = null }) {
  const r = 38, cx = 50, cy = 52, C = 2 * Math.PI * r, arcLen = (220 / 360) * C;
  const has = value != null && !Number.isNaN(Number(value));
  const pct = has ? Math.max(0, Math.min(100, Number(value))) : 0;
  const col = pct >= 85 ? "#22c55e" : pct >= 65 ? "#eab308" : "#ef4444";
  return (
    <svg width={size} height={Math.round(size * 0.88)} viewBox="0 0 100 88" aria-label={has ? `${label} ${pct}%` : `${label} — no data yet`}>
      <circle cx={cx} cy={cy} r={r} fill="none" stroke="rgba(128,128,128,0.15)" strokeWidth={9} strokeLinecap="round"
              strokeDasharray={`${arcLen} ${C - arcLen}`} transform={`rotate(160 ${cx} ${cy})`} />
      {has && <circle cx={cx} cy={cy} r={r} fill="none" stroke={col} strokeWidth={9} strokeLinecap="round"
              strokeDasharray={`${arcLen * pct / 100} ${C}`} transform={`rotate(160 ${cx} ${cy})`} />}
      <text x={cx} y={cy - 3} textAnchor="middle" fill={has ? (text || col) : textSub}
            style={{ fontSize: isMain ? 18 : 16, fontWeight: 800, fontFamily: "monospace", dominantBaseline: "middle" }}>{has ? `${pct.toFixed(1)}%` : "—"}</text>
      <text x={cx} y={cy + 13} textAnchor="middle" fill={textSub}
            style={{ fontSize: 7.5, fontWeight: 700, letterSpacing: ".06em", dominantBaseline: "middle" }}>{label.toUpperCase()}</text>
    </svg>
  );
}

// a board sheet drawn blank (no line yet): the same live preview as on Control Board View, nothing posted to it
function SheetThumb({ file, width, onSize }) {
  const boxRef = useRef(null), frameRef = useRef(null), fallback = useRef(null);
  const [w, setW] = useState(0), [h, setH] = useState(0), [inner, setInner] = useState(null);
  useEffect(() => {
    const el = boxRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const upd = () => { setW(el.clientWidth); setH(el.clientHeight); };
    upd();
    const ro = new ResizeObserver(upd);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const scale = w > 0 ? Math.min(1, w / width) : 0.3;
  const ref = useRef({ raw: 0 });
  Object.assign(ref.current, { onSize, zoomed: inner === true, fallback: inner === false, scale });
  useEffect(() => {
    const onMsg = (e) => {
      const f = frameRef.current;
      if (!f || e.source !== f.contentWindow || !e.data) return;
      const r = ref.current;
      if (e.data.type === "cb-zoom-ok") { clearTimeout(fallback.current); r.zoomed = true; setInner(true); }
      else if (e.data.type === "cb-size") {
        const hh = Number(e.data.h) || 0;
        r.raw = hh;
        if (hh > 0 && r.onSize && r.zoomed) r.onSize(hh);
        else if (hh > 0 && r.onSize && r.fallback) r.onSize(Math.ceil(hh * r.scale));
      }
    };
    window.addEventListener("message", onMsg);
    return () => { window.removeEventListener("message", onMsg); clearTimeout(fallback.current); };
  }, []);
  const post = (msg) => { try { frameRef.current && frameRef.current.contentWindow.postMessage(msg, "*"); } catch { /* gone */ } };
  useEffect(() => { if (inner !== false) post({ type: "cb-zoom", zoom: scale }); }, [scale, inner]);   // eslint-disable-line
  useEffect(() => {
    const r = ref.current;
    if (inner === false && r.raw > 0 && r.onSize) r.onSize(Math.ceil(r.raw * scale));
  }, [inner, scale]);
  const onLoad = () => {
    post({ type: "cb-zoom", zoom: scale });
    clearTimeout(fallback.current);
    fallback.current = setTimeout(() => setInner(x => (x === null ? false : x)), 1500);
  };
  const useTransform = inner === false && scale < 1;
  return (
    <div ref={boxRef} style={{ position: "absolute", inset: 0, overflow: "hidden", background: "#fff" }}>
      <iframe ref={frameRef} title={file} src={DOC_BASE + file + "?thumb=1"} onLoad={onLoad} tabIndex={-1}
              sandbox="allow-scripts" scrolling="no" aria-hidden="true"
              style={useTransform
                ? { position: "absolute", left: 0, top: 0, border: "none", width, height: h / scale,
                    transform: `scale(${scale})`, transformOrigin: "0 0", pointerEvents: "none" }
                : { position: "absolute", inset: 0, border: "none", width: "100%", height: "100%", pointerEvents: "none" }} />
    </div>
  );
}

export default function ThinRecView() {
  const [dark, setDark] = useState(() => localStorage.getItem("thinrec_theme") !== "light");
  useEffect(() => { try { localStorage.setItem("thinrec_theme", dark ? "dark" : "light"); } catch { /* private mode */ } }, [dark]);
  const D = dark;
  const bg      = D ? "#060912" : "#e8eef5";
  const bgCard  = D ? "#0a0f1a" : "#ffffff";
  const bgDeep  = D ? "#070c14" : "#dde5f0";
  const border  = D ? "#141e2e" : "#b8c8dc";
  const cardBorder = D ? "#34475f" : "#a3b5cb";
  const text    = D ? "#e8edf5" : "#0f172a";
  const textSub = D ? "#8092af" : "#374151";
  const textMut = D ? "#dde4ef" : "#1e293b";
  const dim     = D ? "#9ca3af" : "#8a94a3";       // "no value" grey, as the 00:00:00 losses on Control Board View
  const card = (e = {}) => ({ background: bgCard, borderRadius: 10, border: `1px solid ${cardBorder}`, overflow: "hidden", ...e });
  const hdr  = (e = {}) => ({ padding: "6px 12px", background: bgDeep, borderBottom: `1px solid ${border}`, display: "flex",
                              alignItems: "center", justifyContent: "space-between", ...e });
  const lbl9 = { fontSize: 11, fontWeight: 800, color: D ? "#fff" : textSub, letterSpacing: ".1em", textTransform: "uppercase" };
  const dash = <span style={{ fontFamily: "monospace", fontWeight: 900, color: dim }}>—</span>;

  // viewport: fit the screen on a portrait panel ≥ 700 px wide (as Control Board View), else scroll
  const [vp, setVp] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }));
  useEffect(() => {
    const f = () => setVp({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", f);
    return () => window.removeEventListener("resize", f);
  }, []);
  const narrow = vp.w < 700;
  const fitScreen = vp.h > vp.w && !narrow;

  const [now, setNow] = useState(() => new Date());
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 1000); return () => clearInterval(t); }, []);
  const timeStr = now.toLocaleTimeString("en-GB", { hour12: false });

  const [isFS, setIsFS] = useState(!!document.fullscreenElement);
  useEffect(() => {
    const f = () => setIsFS(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", f);
    return () => document.removeEventListener("fullscreenchange", f);
  }, []);
  const toggleFS = () => {
    try { if (!document.fullscreenElement) document.documentElement.requestFullscreen(); else document.exitFullscreen(); }
    catch { /* not allowed here */ }
  };

  const [data, setData] = useState(null);
  useEffect(() => {
    let stop = false;
    const run = async () => { try { const d = await loadThinRecData(); if (!stop) setData(d || null); } catch { if (!stop) setData(null); } };
    run();
    const t = setInterval(run, REFRESH_MS);
    return () => { stop = true; clearInterval(t); };
  }, []);

  const isDemo = !!(data && data.demo);
  const G = (data && data.gauges) || {};
  const P = data && data.production, CY = data && data.cycle, TK = data && data.takt, LS = data && data.losses;
  const lossTotal = LS ? Object.values(LS).reduce((a, b) => a + (Number(b) || 0), 0) : 0;
  const SH = data && data.shift, TL = (data && data.timeline) || [];
  const SL = (data && data.slots) || [];
  const HIST = (data && data.ctHist) || [];

  // board documents: rows as tall as the drawn Track Record and Safety sheets (same rule as Control Board View)
  const [sheetH, setSheetH] = useState({ track: 0, safety: 0 });
  const onTrackH = useRef((hh) => setSheetH(s => (Math.abs(s.track - hh) <= 1 ? s : { ...s, track: hh }))).current;
  const onSafetyH = useRef((hh) => setSheetH(s => (Math.abs(s.safety - hh) <= 1 ? s : { ...s, safety: hh }))).current;
  const docsFit = !narrow && sheetH.track > 0 && sheetH.safety > 0;

  const noData = (hint, big = false) => (
    <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
                  gap: 2, padding: "2px 6px", textAlign: "center" }}>
      <span style={{ fontSize: big ? 13 : 12, fontWeight: 800, color: dim, letterSpacing: ".04em", whiteSpace: "nowrap" }}>No data yet</span>
      {hint && <span style={{ fontSize: 9, fontWeight: 600, color: textSub, lineHeight: 1.15 }}>{hint}</span>}
    </div>
  );

  const tileBody = (t) => {
    const v = data && data[t.key];
    if (t.kind === "rows") {
      const rows = Array.isArray(v) ? v : [];
      if (!rows.length) return noData(t.hint);
      return (
        <div style={{ flex: 1, minHeight: 0, overflow: "hidden", padding: "3px 9px", display: "grid", alignContent: "start",
                      columnGap: 14, rowGap: 1, gridTemplateColumns: rows.length > 5 ? "repeat(2, minmax(0,1fr))" : "minmax(0,1fr)" }}>
          {rows.map((r, i) => (
            <div key={i} style={{ display: "flex", justifyContent: "space-between", gap: 6, fontSize: 10, lineHeight: 1.35 }}>
              <span style={{ color: textMut, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{String(r.label ?? "")}</span>
              <span style={{ fontFamily: "monospace", fontWeight: 800, color: text, whiteSpace: "nowrap" }}>{String(r.value ?? "—")}</span>
            </div>
          ))}
        </div>
      );
    }
    if (!v || typeof v !== "object") return noData(t.hint);
    const counts = (
      <div style={{ display: "flex", gap: 10, fontSize: 9, fontWeight: 700, color: textMut }}>
        <span>OK <b style={{ fontFamily: "monospace", fontSize: 11, color: STATUS_CLR.RUNNING }}>{v.ok ?? "—"}</b></span>
        <span>NG <b style={{ fontFamily: "monospace", fontSize: 11, color: STATUS_CLR.BREAKDOWN }}>{v.ng ?? "—"}</b></span>
      </div>
    );
    if (t.kind === "measure") {
      return (
        <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 2 }}>
          <span style={{ fontFamily: "monospace", fontSize: 18, fontWeight: 900, color: text }}>
            {v.value ?? "—"}{v.unit ? <span style={{ fontSize: 10, color: textSub, marginLeft: 3 }}>{v.unit}</span> : null}
          </span>
          {(v.lsl != null || v.usl != null) && (
            <span style={{ fontSize: 9, color: textSub }}>LSL {v.lsl ?? "—"} · USL {v.usl ?? "—"}</span>
          )}
          {counts}
        </div>
      );
    }
    const last = String(v.last || "").toUpperCase();
    const c = last === "OK" ? STATUS_CLR.RUNNING : last === "NG" ? STATUS_CLR.BREAKDOWN : dim;
    return (
      <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 3 }}>
        <span style={{ fontSize: 18, fontWeight: 900, letterSpacing: ".06em", color: c }}>{last || "—"}</span>
        {counts}
      </div>
    );
  };

  const tile = (t, area) => (
    <div key={t.key} data-thinrec-tile={t.key}
         style={{ ...card(), display: "flex", flexDirection: "column", minHeight: 0, minWidth: 0, ...(area ? { gridArea: area } : {}) }}>
      <div style={hdr({ padding: "4px 9px", gap: 6 })}>
        <span style={{ ...lbl9, fontSize: 10, letterSpacing: ".06em", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{t.title}</span>
        <span style={{ fontSize: 9, fontWeight: 800, color: D ? "#38bdf8" : "#0369a1", background: D ? "rgba(56,189,248,.10)" : "rgba(3,105,161,.08)",
                       border: `1px solid ${D ? "rgba(56,189,248,.45)" : "rgba(3,105,161,.4)"}`, borderRadius: 99, padding: "1px 7px", whiteSpace: "nowrap", flexShrink: 0 }}>{t.tag}</span>
      </div>
      {tileBody(t)}
    </div>
  );

  const sheetTile = (key, area, onSize) => (
    <div key={key} title={SHEETS[key].title}
         style={{ gridArea: area, position: "relative", minHeight: 0, minWidth: 0, overflow: "hidden",
                  borderRadius: 6, border: "1px solid #94a3b8", background: "#fff" }}>
      <SheetThumb file={SHEETS[key].file} width={SHEETS[key].width} onSize={onSize} />
      <span style={{ position: "absolute", top: 4, right: 4, zIndex: 2, fontSize: 9, fontWeight: 800, letterSpacing: ".04em",
                     color: "#475569", background: "rgba(241,245,249,.95)", border: "1px solid #cbd5e1", borderRadius: 99,
                     padding: "1px 8px", whiteSpace: "nowrap", pointerEvents: "none" }}>No data yet</span>
    </div>
  );

  const hdrBtn = { padding: "4px 10px", borderRadius: 6, border: `1px solid ${border}`, background: bgDeep, color: textSub,
                   cursor: "pointer", fontSize: 11, fontWeight: 700, flexShrink: 0 };
  const kpiCard = (title, rows, col) => (
    <div style={{ ...card(), gridColumn: col, gridRow: 2, display: "flex", flexDirection: "column", minHeight: 0 }}>
      <div style={hdr({ padding: "4px 10px" })}><span style={lbl9}>{title}</span></div>
      <div style={{ padding: "4px 9px", display: "flex", flexDirection: "column", gap: 2, flex: 1, justifyContent: "space-around" }}>
        {rows.map(row => { const [l, val, col] = Array.isArray(row) ? row : [row];
          return (
          <div key={l} style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontSize: 10, fontWeight: 700, color: textSub, whiteSpace: "nowrap" }}>{l}</span>
            <span style={{ fontSize: 15, whiteSpace: "nowrap" }}>{val == null ? dash
              : <span style={{ fontFamily: "monospace", fontWeight: 900, color: col || text }}>{val}</span>}</span>
          </div>); })}
      </div>
    </div>
  );
  const bigStatus = (title, sub, st = null) => (
    <div style={{ ...card(), flex: 1, display: "flex", flexDirection: "column", overflow: "hidden", minHeight: 0 }}>
      <div style={hdr({ padding: "4px 10px" })}><span style={lbl9}>{title}</span></div>
      <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 3,
                    padding: "6px 8px", background: st ? (D ? `${st.color}1f` : `${st.color}14`) : (D ? "#141e2e" : "#e2e8f0"),
                    fontFamily: "'Barlow Condensed','Barlow',sans-serif" }}>
        <div style={{ fontSize: 34, lineHeight: 1, color: st ? st.color : dim }}>{st ? st.icon : "—"}</div>
        <div style={{ fontSize: 14, fontWeight: 900, letterSpacing: ".04em", textTransform: "uppercase", color: st ? st.color : dim }}>{st ? st.label : "No data yet"}</div>
        <div style={{ fontSize: 8, fontWeight: 700, color: textMut, letterSpacing: ".05em", textTransform: "uppercase" }}>{st ? st.sub : sub}</div>
      </div>
    </div>
  );

  const docsRows = docsFit
    ? `repeat(4, ${Math.max(20, (sheetH.track + 2 - 3 * 6) / 4).toFixed(2)}px) repeat(2, ${Math.max(20, (sheetH.safety + 2 - 6) / 2).toFixed(2)}px)`
    : "repeat(4, minmax(0,1fr)) repeat(2, minmax(0,1.16fr))";

  return (
    <>
      <style>{`
        body{background:${bg};font-family:'Segoe UI',system-ui,sans-serif;margin:0;}
        [data-thinrec], [data-thinrec] *{box-sizing:border-box;}
        ${fitScreen ? "@media(min-width:601px){ body{overflow:hidden;} }" : "html,body{overflow-y:auto;}"}
      `}</style>
      <div data-thinrec="1" style={{
        boxSizing: "border-box",
        height: fitScreen ? "calc((100vh - var(--cap-sat, 0px)) * var(--mes-zinv, 1))" : "auto",
        minHeight: fitScreen ? undefined : "100vh",
        width: "100%", display: "grid", gap: 6, padding: 6, background: bg, color: text, overflow: "hidden",
        fontFamily: "'Segoe UI',system-ui,sans-serif",
        gridTemplateColumns: narrow ? "minmax(0,1fr)" : "minmax(0,1fr) 200px 185px",
        gridTemplateRows: narrow ? "auto"
          : fitScreen
            ? (docsFit ? "minmax(50px, auto) 205px auto auto minmax(150px, 1fr) minmax(0, auto)"
                       : "minmax(50px, auto) 205px auto auto minmax(150px, 0.75fr) minmax(0, 3fr)")
            : `minmax(50px, auto) 205px auto auto 260px ${docsFit ? "auto" : "clamp(760px, 78vw, 1500px)"}`,
        ...(narrow ? { gridAutoRows: "auto" } : {}),
      }}>

        {/* ── 1. HEADER ── */}
        <div style={{ ...card(), gridColumn: "1/-1", display: "flex", alignItems: "stretch", padding: "4px 10px", gap: 10,
                      minHeight: 50, overflow: "visible", position: "relative", zIndex: 200 }}>
          <div style={{ flex: "1 1 auto", minWidth: 0, display: "flex", alignItems: "center", alignContent: "center",
                        justifyContent: "space-between", flexWrap: "wrap", rowGap: 4, gap: 8 }}>
            <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", rowGap: 4, gap: 6, minWidth: 0 }}>
              {createPortal(<SlideNav hideTrigger raise />, document.body)}
              <img src="/logo.jpg" alt="logo" title="Open menu" onClick={() => window.dispatchEvent(new Event("tbdi:open-nav"))}
                   style={{ width: 36, height: 36, borderRadius: 7, objectFit: "contain", cursor: "pointer", flexShrink: 0 }} />
              <div style={{ fontSize: 13, fontWeight: 900, color: text, lineHeight: 1.1, whiteSpace: "nowrap" }}>THIN REC</div>
              <div style={{ width: 1, height: 22, background: border }} />
              {isDemo
                ? <span data-thinrec-demo="" title="Dummy figures to check the layout: not real production data"
                        style={{ padding: "3px 10px", borderRadius: 99, fontSize: 11, fontWeight: 900, whiteSpace: "nowrap", letterSpacing: ".05em",
                                 color: "#f59e0b", background: "rgba(245,158,11,.12)", border: "1px solid rgba(245,158,11,.6)" }}>DEMO DATA</span>
                : <span title="Thin Recliner is not connected to MES yet"
                    style={{ padding: "3px 10px", borderRadius: 99, fontSize: 11, fontWeight: 800, whiteSpace: "nowrap",
                             color: dim, background: D ? "rgba(148,163,184,.10)" : "rgba(100,116,139,.10)",
                             border: `1px solid ${D ? "rgba(148,163,184,.35)" : "rgba(100,116,139,.35)"}` }}>NO DATA YET</span>}
              {isDemo && data.model && <span style={{ fontSize: 11, fontWeight: 800, color: textSub, whiteSpace: "nowrap" }}>
                MODEL <span style={{ color: text }}>{data.model}</span></span>}
            </div>
            <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", rowGap: 4, gap: 10 }}>
              <LanRefreshSlot tone={D ? "dark" : "light"} style={{ height: 24, padding: "0 9px", fontSize: 11, borderRadius: 6, flexShrink: 0 }} />
              <button onClick={() => setDark(d => !d)} style={hdrBtn}>{D ? "☀ LIGHT" : "🌙 DARK"}</button>
              <button onClick={toggleFS} title={isFS ? "Exit fullscreen" : "Enter fullscreen"}
                      style={{ ...hdrBtn, padding: "3px 8px", display: "inline-flex", alignItems: "center", justifyContent: "center" }}>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                  {isFS
                    ? <><path d="M9 3v4a2 2 0 0 1-2 2H3" /><path d="M15 3v4a2 2 0 0 0 2 2h4" /><path d="M9 21v-4a2 2 0 0 0-2-2H3" /><path d="M15 21v-4a2 2 0 0 1 2-2h4" /></>
                    : <><path d="M3 9V5a2 2 0 0 1 2-2h4" /><path d="M21 9V5a2 2 0 0 0-2-2h-4" /><path d="M3 15v4a2 2 0 0 0 2 2h4" /><path d="M21 15v4a2 2 0 0 1-2 2h-4" /></>}
                </svg>
              </button>
            </div>
          </div>
          <div title="Production date · time now"
               style={{ flex: "none", alignSelf: "flex-start", height: 36, display: "flex", flexDirection: "column",
                        alignItems: "stretch", justifyContent: "center", gap: 1, whiteSpace: "nowrap" }}>
            <span style={{ fontFamily: "monospace", fontSize: 16, fontWeight: 800, color: textSub, letterSpacing: ".04em", lineHeight: 1, textAlign: "right" }}>{timeStr}</span>
            <span style={{ textAlign: "right", fontFamily: "monospace", fontSize: 9.5, fontWeight: 700, color: textMut, lineHeight: 1.1 }}>{productionDay(now)}</span>
          </div>
        </div>

        {/* ── 2. KPI BAND ── gauges + Production / Cycle Time / Takt Time */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(12, 1fr)", gridTemplateRows: "90px 1fr", gap: 6,
                      gridColumn: 1, gridRow: narrow ? "auto" : 2, minHeight: 0, overflow: "hidden", ...(narrow ? { height: 205 } : {}) }}>
          {[["OEE", "1 / 4", 70, true], ["Availability", "4 / 7", 78], ["Performance", "7 / 10", 78], ["Quality", "10 / 13", 78]].map(([l, span, size, main]) => (
            <div key={l} style={{ ...card(), gridColumn: span, gridRow: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", padding: "4px 0" }}>
              <Gauge label={l} size={size} textSub={textSub} isMain={!!main} value={G[l.toLowerCase()]} />
            </div>
          ))}
          {kpiCard("Production", [["Plan", P && P.plan, "#3b82f6"], ["Actual", P && P.actual, P && P.actual >= P.plan ? STATUS_CLR.RUNNING : STATUS_CLR.BREAKDOWN],
                                  ["OK/Alarm", P && <span style={{ fontSize: 13 }}>{P.ok}<span style={{ color: textSub }}>/</span><span style={{ color: STATUS_CLR.BREAKDOWN }}>{P.alarm}</span></span>, STATUS_CLR.RUNNING]], "1 / 5")}
          {kpiCard("Cycle Time", [["Ideal", CY && `${CY.ideal.toFixed(2)}s`], ["Avg", CY && `${CY.avg.toFixed(2)}s`, CY && CY.avg > CY.ideal + 0.1 ? STATUS_CLR.QUALITY : STATUS_CLR.RUNNING],
                                  ["Status", CY && CY.status, STATUS_CLR[CY && CY.status] || text]], "5 / 9")}
          {kpiCard("Takt Time", [["Plan", TK && `${TK.plan.toFixed(2)}s`, "#38bdf8"], ["Actual", TK && `${TK.actual.toFixed(2)}s`],
                                 ["Variance", TK && `${TK.plan - TK.actual >= 0 ? "+" : ""}${(TK.plan - TK.actual).toFixed(2)}s`, TK && TK.plan >= TK.actual ? STATUS_CLR.RUNNING : STATUS_CLR.BREAKDOWN]], "9 / 13")}
        </div>

        {/* Loss Distribution */}
        <div style={{ ...card(), display: "flex", flexDirection: "column", minHeight: 0,
                      gridColumn: narrow ? 1 : 2, gridRow: narrow ? "auto" : 2 }}>
          <div style={hdr({ justifyContent: "center", padding: "5px 8px", gap: 6 })}>
            <span style={{ ...lbl9, fontSize: 10, letterSpacing: ".04em", whiteSpace: "nowrap" }}>Loss Distribution</span>
          </div>
          <div style={{ flex: 1, overflow: "hidden", padding: "2px 0", display: "flex", flexDirection: "column", justifyContent: "space-between" }}>
            {LOSSES.map(r => (
              <div key={r.key} style={{ padding: "1.5px 10px" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 1 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <div style={{ width: 6, height: 6, borderRadius: 2, background: r.color, flexShrink: 0 }} />
                    <span style={{ fontSize: 11, color: LS && LS[r.key] ? textMut : dim, fontWeight: 500 }}>{r.label}</span>
                  </div>
                  <span style={{ fontFamily: "monospace", fontSize: 11, fontWeight: 800, color: LS && LS[r.key] ? r.color : dim }}>{LS ? hms(LS[r.key] || 0) : "—"}</span>
                </div>
                <div style={{ height: 2, background: D ? "#141e2e" : "#e2e8f0", borderRadius: 99, overflow: "hidden" }}>
                  {LS && lossTotal > 0 && <div style={{ height: "100%", width: `${(100 * (LS[r.key] || 0)) / lossTotal}%`, background: r.color }} />}
                </div>
              </div>
            ))}
          </div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "3px 10px",
                        borderTop: `1px solid ${border}`, background: bgDeep }}>
            <span style={{ fontSize: 11, fontWeight: 800, letterSpacing: ".06em", textTransform: "uppercase", color: D ? "#fff" : textSub }}>Total</span>
            <span style={{ fontFamily: "monospace", fontSize: 12, fontWeight: 900, color: LS ? STATUS_CLR.BREAKDOWN : dim }}>{LS ? hms(lossTotal) : "—"}</span>
          </div>
        </div>

        {/* Poka-Yoke + Sensor Health */}
        <div style={{ display: "flex", flexDirection: "column", gap: 6, minHeight: 0, overflow: "hidden",
                      gridColumn: narrow ? 1 : 3, gridRow: narrow ? "auto" : 2, ...(narrow ? { height: 205 } : {}) }}>
          {bigStatus("Poka-Yoke", "Poka-Yoke", data && data.poka
            ? (data.poka.ok ? { icon: "✓", label: "All set OK", sub: `Poka-Yoke · ${data.poka.checks} checks`, color: STATUS_CLR.RUNNING }
                            : { icon: "!", label: "Bypass on", sub: "Poka-Yoke", color: STATUS_CLR.BREAKDOWN }) : null)}
          {bigStatus("Sensor Health", "Sensor Health", data && data.sensor
            ? (data.sensor.ok === data.sensor.total ? { icon: "✓", label: "All healthy", sub: `Sensor Health · ${data.sensor.ok}/${data.sensor.total}`, color: STATUS_CLR.RUNNING }
                            : { icon: "⚠", label: `${data.sensor.total - data.sensor.ok} to check`, sub: `Sensor Health · ${data.sensor.ok}/${data.sensor.total} OK`, color: STATUS_CLR.MATERIAL }) : null)}
        </div>

        {/* ── 3. SHIFT TIMELINE ── */}
        <div style={{ ...card(), gridColumn: "1/-1", gridRow: narrow ? "auto" : 3, padding: "6px 12px", display: "flex", flexDirection: "column", gap: 5 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
              <span style={{ fontSize: 12, fontWeight: 900, color: D ? "#fff" : STATUS_CLR.RUNNING, whiteSpace: "nowrap" }}>
                {SH ? `${SH.name} SHIFT TIMELINE` : "SHIFT TIMELINE"}</span>
              {SH && <span style={{ fontSize: 11, fontWeight: 700, color: textSub, whiteSpace: "nowrap" }}>{SH.start} – {SH.end}</span>}
              {SH
                ? <span style={{ fontSize: 10, fontWeight: 800, color: STATUS_CLR.RUNNING, padding: "2px 9px", borderRadius: 99,
                                 background: "rgba(34,197,94,.10)", border: "1px solid rgba(34,197,94,.45)" }}>● RUNNING</span>
                : <span style={{ fontSize: 10, fontWeight: 800, color: dim, padding: "2px 9px", borderRadius: 99,
                             background: D ? "rgba(148,163,184,.10)" : "rgba(100,116,139,.10)", border: `1px solid ${D ? "rgba(148,163,184,.3)" : "rgba(100,116,139,.3)"}` }}>NO DATA YET</span>}
            </div>
            <span style={{ fontSize: 12, fontWeight: 900, color: SH ? STATUS_CLR.RUNNING : dim }}>
              {SH ? `${((100 * SH.now) / SH.minutes).toFixed(1)}% done` : "— % done"}</span>
          </div>
          <div style={{ position: "relative", height: 13, background: D ? "#141e2e" : "#e2e8f0", borderRadius: 4, overflow: "hidden" }}>
            {SH && TL.map(([a, z, st], i) => (
              <div key={i} title={`${st} ${minToClock(SH.start, a)}–${minToClock(SH.start, z)}`}
                   style={{ position: "absolute", top: 0, bottom: 0, left: `${(100 * a) / SH.minutes}%`, width: `${(100 * (z - a)) / SH.minutes}%`,
                            background: STATUS_CLR[st] || dim, borderRight: `1px solid ${bgCard}` }} />
            ))}
            {SH && <div style={{ position: "absolute", top: -2, bottom: -2, left: `${(100 * SH.now) / SH.minutes}%`, width: 2, background: "#fff",
                                 boxShadow: "0 0 4px rgba(0,0,0,.6)" }} />}
          </div>
          <div style={{ position: "relative", height: 12 }}>
            {SH && Array.from({ length: Math.floor(SH.minutes / 60) + 1 }, (_, h) => h * 60).map(m => (
              <span key={m} style={{ position: "absolute", left: `${(100 * m) / SH.minutes}%`, transform: m ? "translateX(-50%)" : "none",
                                     fontSize: 9, fontWeight: 700, color: textSub, fontFamily: "monospace" }}>{minToClock(SH.start, m)}</span>
            ))}
            {SH && <span style={{ position: "absolute", right: 0, fontSize: 9, fontWeight: 700, color: textSub, fontFamily: "monospace" }}>{SH.end}</span>}
          </div>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", rowGap: 3 }}>
            {LEGEND.map(([l, c]) => (
              <div key={l} style={{ display: "flex", alignItems: "center", gap: 4 }}>
                <div style={{ width: 9, height: 9, borderRadius: 2, background: c }} />
                <span style={{ fontSize: 9, fontWeight: 700, color: textMut, whiteSpace: "nowrap" }}>{l}</span>
              </div>
            ))}
          </div>
        </div>

        {/* ── 4. HOURLY TABLE ── */}
        <div style={{ ...card(), gridColumn: "1/-1", gridRow: narrow ? "auto" : 4, display: "flex", flexDirection: "column",
                      ...(narrow ? {} : { justifySelf: "start", width: `calc(${CT_LEFT_PCT}% - 3px)` }) }}>
          {SL.length ? (() => {
            const tot = SL.reduce((a, x) => ({ plan: a.plan + (x.plan || 0), ok: a.ok + (x.ok || 0), alarm: a.alarm + (x.alarm || 0), actual: a.actual + (x.actual || 0) }),
                                  { plan: 0, ok: 0, alarm: 0, actual: 0 });
            const cellBase = { textAlign: "center", borderRight: `1px solid ${border}`, fontWeight: 800 };
            const curBg = D ? "rgba(59,130,246,.16)" : "rgba(59,130,246,.10)";
            const rowsDef = [
              ["HOUR SLOT", x => x.label.replace("-", "-\n"), "TOTAL"],
              ["PLAN", x => x.plan ?? 0, tot.plan],
              ["OK/Alarm", x => x.plan == null ? "0/0" : <>{x.ok}/<span style={{ color: STATUS_CLR.BREAKDOWN }}>{x.alarm}</span></>,
                <>{tot.ok}/<span style={{ color: STATUS_CLR.BREAKDOWN }}>{tot.alarm}</span></>],
              ["ACTUAL", x => x.plan == null ? 0 : <>{x.actual}<div style={{ fontSize: 9, color: x.actual >= x.plan ? STATUS_CLR.RUNNING : STATUS_CLR.BREAKDOWN }}>
                ({x.actual - x.plan >= 0 ? "+" : ""}{x.actual - x.plan})</div></>,
                <>{tot.actual}<div style={{ fontSize: 9, color: tot.actual >= tot.plan ? STATUS_CLR.RUNNING : STATUS_CLR.BREAKDOWN }}>
                ({tot.actual - tot.plan >= 0 ? "+" : ""}{tot.actual - tot.plan})</div></>],
            ];
            return (
              <table style={{ width: "100%", borderCollapse: "collapse", tableLayout: "fixed" }}>
                <colgroup><col style={{ width: 54 }} />{SL.map((_, i) => <col key={i} />)}<col style={{ width: 64 }} /></colgroup>
                <tbody>
                  {rowsDef.map(([l, f, tv], i) => (
                    <tr key={l} style={{ background: i === 0 ? bgDeep : undefined, borderTop: i ? `1px solid ${border}` : undefined }}>
                      <td style={{ height: i === 0 ? 30 : 34, padding: "0 5px", fontWeight: 800, fontSize: i === 0 ? 9 : 9.5, lineHeight: 1.1,
                                   color: l === "OK/Alarm" ? STATUS_CLR.RUNNING : textSub, borderRight: `1px solid ${border}`, whiteSpace: "nowrap" }}>
                        {l === "OK/Alarm" ? <>OK/<span style={{ color: STATUS_CLR.BREAKDOWN }}>Alarm</span></> : l}
                      </td>
                      {SL.map((x, j) => (
                        <td key={j} style={{ ...cellBase, background: x.current ? curBg : undefined, whiteSpace: i === 0 ? "pre-line" : "nowrap",
                                             fontSize: i === 0 ? 9.5 : 12, lineHeight: i === 0 ? 1.1 : 1.15,
                                             color: x.plan == null ? dim : i === 0 ? text : i === 1 ? "#3b82f6" : i === 2 ? STATUS_CLR.RUNNING : text,
                                             ...(x.current ? { boxShadow: `inset 2px 0 0 #3b82f6, inset -2px 0 0 #3b82f6${i === 0 ? ", inset 0 2px 0 #3b82f6" : i === 3 ? ", inset 0 -2px 0 #3b82f6" : ""}` } : {}) }}>
                          {f(x)}
                        </td>
                      ))}
                      <td style={{ textAlign: "center", fontSize: i === 0 ? 9.5 : 13, fontWeight: 900,
                                   color: i === 0 ? STATUS_CLR.QUALITY : i === 1 ? "#3b82f6" : i === 2 ? STATUS_CLR.RUNNING : text }}>{tv}</td>
                    </tr>
                  ))}
                </tbody>
              </table>);
          })() : (
          <table style={{ width: "100%", borderCollapse: "collapse", tableLayout: "fixed" }}>
            <colgroup><col style={{ width: 54 }} /><col /><col style={{ width: 64 }} /></colgroup>
            <tbody>
              {[["HOUR SLOT", "No data yet", "TOTAL"], ["PLAN"], ["OK/Alarm"], ["ACTUAL"]].map(([l, mid, tot], i) => (
                <tr key={l} style={{ background: i === 0 ? bgDeep : undefined, borderTop: i ? `1px solid ${border}` : undefined }}>
                  <td style={{ height: i === 0 ? 30 : 34, padding: "0 5px", fontWeight: 800, fontSize: i === 0 ? 9 : 9.5, lineHeight: 1.1,
                               color: l === "OK/Alarm" ? STATUS_CLR.RUNNING : textSub, borderRight: `1px solid ${border}`, whiteSpace: "nowrap" }}>
                    {l === "OK/Alarm" ? <>OK/<span style={{ color: STATUS_CLR.BREAKDOWN }}>Alarm</span></> : l}
                  </td>
                  <td style={{ textAlign: "center", fontSize: i === 0 ? 11 : 13, fontWeight: 800, color: dim, borderRight: `1px solid ${border}` }}>
                    {i === 0 ? mid : "—"}
                  </td>
                  <td style={{ textAlign: "center", fontSize: i === 0 ? 9.5 : 13, fontWeight: 800, color: i === 0 ? STATUS_CLR.QUALITY : dim }}>
                    {i === 0 ? tot : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>)}
        </div>

        {/* ── 5a. LINE TILES — where the Final machine CT Graph was ── */}
        <div data-thinrec-group="line"
             style={{ gridColumn: "1/-1", gridRow: narrow ? "auto" : 5, minHeight: 0, display: "grid", gap: 6,
                      gridTemplateColumns: "repeat(2, minmax(0,1fr))", gridTemplateRows: narrow ? "repeat(2, 110px)" : "repeat(2, minmax(0,1fr))",
                      ...(narrow ? {} : { justifySelf: "start", width: `calc(${CT_LEFT_PCT}% - 3px)` }) }}>
          {LINE_TILES.map(t => tile(t))}
        </div>

        {/* ── 5b. CT DISTRIBUTION · 30 DAYS ── right of the hourly table and the line tiles */}
        <div style={{ ...card(), gridColumn: "1/-1", gridRow: narrow ? "auto" : "4 / 6", display: "flex", flexDirection: "column", minHeight: narrow ? 160 : 0,
                      ...(narrow ? {} : { justifySelf: "end", width: `calc(${100 - CT_LEFT_PCT}% - 3px)` }) }}>
          <div style={hdr({ padding: "3px 8px", gap: 6 })}>
            <span style={{ fontSize: 9, fontWeight: 600, color: D ? "#fff" : textSub, letterSpacing: ".06em", textTransform: "uppercase", whiteSpace: "nowrap" }}>CT Distribution · 30 days</span>
            <span style={{ fontSize: 8, color: textMut, fontWeight: 600, whiteSpace: "nowrap" }}>
              {HIST.length ? `${HIST.reduce((a, b) => a + b, 0).toLocaleString("en-IN")} cycles` : "— cycles"}</span>
          </div>
          {HIST.length ? (() => {
            const mx = Math.max(...HIST, 1), ideal = (CY && CY.ideal) || 15, W = 300, H = 150, L = 26, B = 18, bw = (W - L - 4) / HIST.length;
            const xOf = (sec) => L + (sec - CT_BINS[0]) * bw;
            return (
              <div style={{ flex: 1, minHeight: 0, padding: "4px 6px 2px" }}>
                <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" style={{ width: "100%", height: "100%" }} aria-label="CT distribution (demo)">
                  {[0, 0.5, 1].map(f => <g key={f}>
                    <line x1={L} x2={W - 2} y1={H - B - f * (H - B - 8)} y2={H - B - f * (H - B - 8)} stroke={border} strokeWidth={0.6} />
                    <text x={L - 3} y={H - B - f * (H - B - 8) + 3} textAnchor="end" fontSize={7} fill={textSub}>{Math.round(f * mx)}</text></g>)}
                  {HIST.map((n, i) => { const h = (n / mx) * (H - B - 8);
                    return <rect key={i} x={L + i * bw + 0.6} y={H - B - h} width={bw - 1.2} height={h} rx={1}
                                 fill={CT_BINS[i] <= ideal + 0.1 ? STATUS_CLR.RUNNING : STATUS_CLR.BREAKDOWN} opacity={0.85} />; })}
                  <line x1={xOf(ideal) + bw / 2} x2={xOf(ideal) + bw / 2} y1={6} y2={H - B} stroke="#eab308" strokeDasharray="3 2" strokeWidth={1} />
                  <text x={xOf(ideal) + bw / 2 + 3} y={12} fontSize={7.5} fontWeight={700} fill="#eab308">Ideal {ideal.toFixed(2)}s</text>
                  {CT_BINS.filter(x => x % 5 === 0).map(x => <text key={x} x={xOf(x) + bw / 2} y={H - 6} textAnchor="middle" fontSize={7} fill={textSub}>{x}s</text>)}
                </svg>
              </div>);
          })() : noData("Cycle times of the last 30 days", true)}
        </div>

        {/* ── 6. BOARD DOCUMENTS ── blank sheets; the TAKT Balance Chart's place holds the station tiles */}
        <div style={{ gridColumn: "1/-1", gridRow: narrow ? "auto" : 6, display: "grid", gap: 6, minHeight: 0,
                      ...(narrow
                        ? { gridTemplateColumns: "minmax(0,1fr)", gridTemplateRows: "560px 230px 340px 340px 400px",
                            gridTemplateAreas: `"track" "st" "m4" "defect" "safety"` }
                        : { gridTemplateColumns: "minmax(0,1fr) minmax(0,1fr)", gridTemplateRows: docsRows,
                            gridTemplateAreas: `"track st" "track st" "track m4" "track m4" "defect safety" "defect safety"` }) }}>
          {sheetTile("track", "track", onTrackH)}
          <div data-thinrec-group="station"
               style={{ gridArea: "st", minHeight: 0, minWidth: 0, display: "grid", gap: 6,
                        gridTemplateColumns: "repeat(2, minmax(0,1fr))", gridTemplateRows: "repeat(2, minmax(0,1fr))" }}>
            {STATION_TILES.map(t => tile(t))}
          </div>
          {sheetTile("m4", "m4")}
          {sheetTile("defect", "defect")}
          {sheetTile("safety", "safety", onSafetyH)}
        </div>
      </div>
    </>
  );
}

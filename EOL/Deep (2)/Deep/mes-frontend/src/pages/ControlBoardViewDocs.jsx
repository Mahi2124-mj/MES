// pages/ControlBoardViewDocs.jsx — the board documents band of the Control
// Board View (2026-11-07, operator's "Rev. Control Board View" sheet: "Control
// Board Document Merging with Dx Management Dashboard").  Pilot on YNC-SS.
//
// Five tiles under the line's live dashboard:
//   Track Record (left, tall) · TAKT Balance Chart (Yamazumi, last 10 cycles; title 7-Dec) · 4M Change → Operator
//   Status · Defect Record · Annual Safety Chart.
// The sheet tiles show the real Control Board formats (public/control-board-docs)
// as live previews for this line and month; a tap opens the full sheet (same
// viewer as the Control Board page: Save PDF, Full screen, line / month pick).
// Yamazumi = man-wise (7-Nov): one bar per operator of the crew, his pace over
// the last 10 cycles of his machines, against the takt (see useManYamazumi).
// Read-only: nothing here writes to MES.
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { SheetDoc, DOCS, ALL, useLineLayouts, lineLayoutVariants } from "./ControlBoard";
import { trKey, trParse, trPartQ, trSheetLines } from "../utils/trackSplit";   // 2026-12-23 (operator): YWD_SS OTR / INR
import { FourMSheetBtn } from "../components/FourMPendingBox";
import SheetHeaderBtn from "../components/SheetHeaderBtn";   // 2026-12-18 — one style / fit for every button on a sheet   // 2026-12-10 — 4M pending, on the 4M tile
import { useSignPadHost } from "../components/SignPad";

const DOC_BASE = "/control-board-docs/";
// 2026-11-17 (operator) — the white/blue name labels over the tiles ("Track
// Record", "4M Change", "Operator Status ›", "Defect Record", "Safety Chart")
// were removed; a tap on a tile still opens its sheet.

// ── small GET cache: several tiles + the viewer ask for the same data ──
const cache = new Map();              // url -> { t, p }
function getCached(url, token, ttl) {
  const hit = cache.get(url);
  if (hit && Date.now() - hit.t < ttl) return hit.p;
  const p = api.get(url, token);
  cache.set(url, { t: Date.now(), p });
  p.catch(() => cache.delete(url));
  return p;
}
function useApi(url, token, { ttl = 60000, refreshMs = 0 } = {}) {
  const [st, setSt] = useState({ data: null, loading: !!url, error: null });
  useEffect(() => {
    if (!url) { setSt({ data: null, loading: false, error: null }); return undefined; }
    let alive = true;
    const load = (force) => {
      if (force) cache.delete(url);
      setSt(s => ({ ...s, loading: true }));
      getCached(url, token, ttl)
        .then(d => { if (alive) setSt({ data: d, loading: false, error: null }); })
        .catch(e => {
          if (!alive) return;
          const msg = /404|Not Found/i.test(String(e && e.message))
            ? "MES data becomes available after the next MES-API restart." : "Could not load MES data.";
          setSt({ data: null, loading: false, error: msg });
        });
    };
    load(false);
    const t = refreshMs ? setInterval(() => load(true), refreshMs) : null;
    return () => { alive = false; if (t) clearInterval(t); };
  }, [url, token, ttl, refreshMs]);
  return st;
}

// ── live sheet preview: the format drawn at its own width, zoomed to the tile ──
// 2026-11-14 (operator: "baki sheet ke liye bhi" like the Track Record tile):
// `data` = the sheet's MES data (cb-data: Track MES values, 4M saved sheet,
// Defect Red Bin rejections + leader signatures), `cells` = its auto-saved
// typed / clicked entries (cb-cells, read-only: canSave false, every box locked).
// Nothing here writes: the preview never answers a save request.
// 2026-11-20 — onSize(h): the sheet's drawn height in the tile (cb-size from
// cb-pdf.js), so the docs grid can make the Track Record / Safety rows exactly
// that tall (operator: "bottom me khali space hata de").  A height is passed on
// only once the sheet is zoomed (cb-zoom-ok) - the first report after load is
// the full-size sheet - or, on a browser without CSS zoom, scaled like the
// transform.
// 2026-12-02 (operator: "Management dashboard par production head ka name direct bhi show hone chahiye")
// — `signs`: the 4M sheet's direct signs + the Production Head name (cb-direct-signs, display only).
function SheetThumb({ file, width, data, cells, onSize, signs = null }) {
  const boxRef = useRef(null);
  const frameRef = useRef(null);
  const [w, setW] = useState(0);
  const [h, setH] = useState(0);
  const [inner, setInner] = useState(null);     // null = asked, true = sheet zooms itself, false = transform
  const fallback = useRef(null);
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
  const sizeRef = useRef({ raw: 0 });
  sizeRef.current.onSize = onSize;
  sizeRef.current.zoomed = inner === true;
  sizeRef.current.fallback = inner === false;
  sizeRef.current.scale = Math.min(1, scale);
  useEffect(() => {
    const onMsg = (e) => {
      const f = frameRef.current;
      if (!f || e.source !== f.contentWindow || !e.data) return;
      if (e.data.type === "cb-zoom-ok") { clearTimeout(fallback.current); sizeRef.current.zoomed = true; setInner(true); }
      else if (e.data.type === "cb-size") {
        const h = Number(e.data.h) || 0;
        sizeRef.current.raw = h;
        const r = sizeRef.current;
        if (h > 0 && r.onSize && r.zoomed) r.onSize(h);
        else if (h > 0 && r.onSize && r.fallback) r.onSize(Math.ceil(h * r.scale));
      }
    };
    window.addEventListener("message", onMsg);
    return () => { window.removeEventListener("message", onMsg); clearTimeout(fallback.current); };
  }, []);
  const post = (msg) => {
    try { frameRef.current && frameRef.current.contentWindow.postMessage(msg, "*"); } catch { /* frame gone */ }
  };
  const dataKey = data ? JSON.stringify(data) : "";
  const cellsKey = cells ? JSON.stringify(cells) : "";
  const sendCells = () => { if (cells) post(cells); };
  const signsKey = signs ? JSON.stringify(signs) : "";
  const sendSigns = () => { if (signs) post(signs); };
  // as on the Control Board: MES data first, then the saved entries on top
  useEffect(() => { if (data) post({ type: "cb-data", ...data }); sendCells(); sendSigns(); }, [dataKey]);   // eslint-disable-line
  useEffect(() => { sendSigns(); }, [signsKey]);                                               // eslint-disable-line
  useEffect(() => { sendCells(); }, [cellsKey]);                                               // eslint-disable-line
  useEffect(() => { if (inner !== false) post({ type: "cb-zoom", zoom: scale }); }, [scale, inner]);  // eslint-disable-line
  const onLoad = () => {
    // 2026-11-17 — zoom first: the sheet handles messages in order and filling
    // the data first kept it at full size for ~1.5 s (same fix as SheetDoc)
    post({ type: "cb-zoom", zoom: scale });
    if (data) post({ type: "cb-data", ...data });
    sendCells();
    sendSigns();
    clearTimeout(fallback.current);
    fallback.current = setTimeout(() => setInner(x => (x === null ? false : x)), 1500);
  };
  const useTransform = inner === false && scale < 1;
  useEffect(() => {        // no CSS zoom: the sheet is drawn at full size and scaled
    const r = sizeRef.current;
    if (inner === false && r.raw > 0 && r.onSize) r.onSize(Math.ceil(r.raw * Math.min(1, scale)));
  }, [inner, scale]);
  return (
    <div ref={boxRef} style={{ position: "absolute", inset: 0, overflow: "hidden", background: "#fff" }}>
      {/* ?thumb=1 (2026-11-17, cb-pdf.js): tile mode — sheet only, no toolbar
          row / Save PDF / Print, no dropdown arrows, Track values a bit bigger */}
      <iframe ref={frameRef} title={file} src={DOC_BASE + file + "?thumb=1"} onLoad={onLoad} tabIndex={-1}
              sandbox="allow-scripts" scrolling="no" aria-hidden="true"
              style={useTransform
                ? { position: "absolute", left: 0, top: 0, border: "none", width, height: h / scale,
                    transform: `scale(${scale})`, transformOrigin: "0 0", pointerEvents: "none" }
                : { position: "absolute", inset: 0, border: "none", width: "100%", height: "100%",
                    pointerEvents: "none" }} />
    </div>
  );
}

function Tile({ area, onOpen, title, children }) {
  return (
    <div role="button" tabIndex={0} title={title} onClick={onOpen}
         onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(); } }}
         style={{ gridArea: area, position: "relative", minHeight: 0, minWidth: 0, overflow: "hidden",
                  borderRadius: 6, border: "1px solid #94a3b8", background: "#fff", cursor: "pointer" }}>
      {children}
    </div>
  );
}

// ── Yamazumi, man-wise (operator, 7-Nov: "man wise bnti h not machine wise") ──
// One bar per operator of the line's crew (Shift Allocation: this shift, else
// the latest saved crew of the line).  An operator's time = his pace over the
// last 10 cycles of the machines he runs:
//   * a machine's time = average of its last 10 cycle times (cycle-to-cycle,
//     from the PLC: sub-machine cycle log, or the line's own log for the main
//     PLC — Final Inspection);
//   * parallel twins (same name, "# 01" / "# 02", e.g. Rail Assy) share the
//     parts, so together they give one part every 1 / (1/t1 + 1/t2) seconds;
//   * machines in series run at the operator's pace, so he is as slow as his
//     slowest one (max).  Summing cycle-to-cycle times would count his loop twice.
// A process with no machine signal (E-Ring, Manual Movement) has no time — the
// bar shows "No signal".  Green = at or under the target (takt), red = above.
// 2026-11-20 (operator): "OP4 pe semiauto process ka cycle time link kar de".  The
// E-Ring / Lighter protector / Pop Gun Riveter process has no machine signal of its
// own - it is done at the SEMI_AUTO machine, so its bar takes that machine's cycle
// time (on every line that has both).  The link cannot sit in mes_processes: one
// machine = one process there, and the master sync renames a linked process.
const CT_BORROW = [{ proc: /(^|[^a-z])e[\s_-]*ring/i, machine: /semi[\s_-]*auto/i }];
// 2026-12-21 (operator, Loop Pipe photo): "Loop Pipe pe teeno line pe M1 ka jo bar hai uska time squaring process se
// and M2 ka slit cutting wale se link kar de".  An operator who runs one of these processes is timed by that machine
// alone (M1 also runs Flowering + 2 Bending, which no longer count); the others stay in the tooltip.  Only the
// three Loop Pipe lines have these processes.
const CT_LINK = [/PIPE[\s_-]*SQUARING/i, /PIPE[\s_-]*SLIT[\s_-]*CUT/i];
const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
// 16-Nov-2026: names follow the maintenance master, machine no. first —
// "YNC_SS_04 (BALL_GUIDE_INSERT)", "YHB_RC_01 (ROUND_REC_MAG_WELDING) ST#1" — so the
// twin key is the name in brackets (the older "NAME (NO) TAG" form is cut the
// other way round); then the old "# 01" / "-02" ending, so the twins pair as before.
const twinKey = (name) => {
  let s = String(name || "").toLowerCase().trim();
  const m = s.match(/^([a-z0-9_]+)\s*\(([^)]+)\)/);
  if (m && /_\d+$/.test(m[1])) s = m[2];
  else s = s.replace(/\s*\([a-z0-9_]+\)(\s+\S+)?\s*$/, "");
  return s.replace(/\s*(#|no\.?)?\s*0*\d+\s*$/, "").trim();
};
const firstName = (n) => String(n || "").trim().split(/\s+/)[0] || "—";

async function crewOf(lineId, recordDate, shiftName, token) {
  // this shift first, then the other shift, going back up to 7 days
  const cur = /^[AB]$/.test(shiftName || "") ? shiftName
    : (/^GAP_([AB])/.exec(shiftName || "") || [])[1] || "A";
  // shifts going back in time from the current one: B → A → yesterday B → A …
  const base = recordDate ? new Date(`${recordDate}T12:00:00`) : new Date();
  const seq = [];
  for (let back = 0; back <= 7; back++) {
    const d = new Date(base); d.setDate(d.getDate() - back);
    const day = ymd(d);
    if (back > 0 || cur === "B") seq.push([day, "B"]);  // today's B only once it is the current shift
    seq.push([day, "A"]);
  }
  for (let i = 0; i < seq.length; i += 4) {               // four shifts per round trip
    const chunk = seq.slice(i, i + 4);
    const got = await Promise.all(chunk.map(([day, sh]) =>
      api.get(`/api/manpower/allocations?line_id=${lineId}&date=${day}&shift=${sh}`, token).catch(() => [])));
    for (let k = 0; k < chunk.length; k++) {
      const rows = Array.isArray(got[k]) ? got[k] : [];
      // current: the allocation is the running shift's own (seq[0]), not an older one borrowed for the layout
      if (rows.length) return { rows, date: chunk[k][0], shift: chunk[k][1], current: i === 0 && k === 0 };
    }
  }
  return { rows: [], date: null, shift: null, current: false };
}

async function lastCyclesSub(subId, base, token) {
  let cyc = [];
  for (let back = 0; back < 7 && cyc.length < 10; back++) {
    const d = new Date(base); d.setDate(d.getDate() - back);
    try {
      const r = await api.get(`/api/submachines/${subId}/ct-history?date=${ymd(d)}&limit=${10 - cyc.length}`, token);
      cyc = [...(Array.isArray(r) ? r : []).filter(c => Number(c.ct_seconds) > 0).map(c => Number(c.ct_seconds)), ...cyc];
    } catch { break; }
  }
  return cyc.slice(-10);
}
async function lastCyclesLine(lineId, base, ideal, token) {
  const cap = Math.max((ideal || 15) * 5, 60);       // same outlier cap as the sub-machine log
  let cyc = [];
  for (let back = 0; back < 7 && cyc.length < 10; back++) {
    const d = new Date(base); d.setDate(d.getDate() - back);
    try {
      const r = await api.get(`/api/lines/${lineId}/ct-history?date=${ymd(d)}`, token);
      const v = (Array.isArray(r) ? r : []).map(c => Number(c.ct_value)).filter(x => x > 0).map(x => Math.min(x, cap));
      cyc = [...v.slice(-(10 - cyc.length)), ...cyc];
    } catch { break; }
  }
  return cyc.slice(-10);
}

function useManYamazumi(lineId, recordDate, shiftName, idealCt, token, rec = false) {
  const [st, setSt] = useState({ ops: null, crew: null, error: null });
  useEffect(() => {
    if (!lineId) return undefined;
    let alive = true;
    const load = async () => {
      try {
        const base = recordDate ? new Date(`${recordDate}T12:00:00`) : new Date();
        const [crew, procs, subs] = await Promise.all([
          crewOf(lineId, recordDate, shiftName, token),
          getCached(`/api/manpower/processes?line_id=${lineId}`, token, 600000),
          getCached(`/api/lines/${lineId}/submachines`, token, 600000),
        ]);
        const procMap = new Map((Array.isArray(procs) ? procs : []).map(p => [p.id, p]));
        const subMap = new Map((Array.isArray(subs) ? subs : []).map(s => [s.id, s]));
        // operators in process order, each with his machines
        const ops = new Map();
        for (const a of crew.rows) {
          const p = procMap.get(a.process_id) || {};
          const pn = a.process_name || p.process_name || "";
          let mach = null;
          if (p.plc_config_id) mach = { plc: p.plc_config_id, proc: pn };
          else {                                       // no machine of its own: a borrowed signal?
            const rule = CT_BORROW.find(r => r.proc.test(pn));
            const m = rule && (Array.isArray(subs) ? subs : []).find(s => rule.machine.test(s.machine_name || ""));
            if (m) mach = { plc: m.id, proc: pn, via: m.machine_name };
          }
          // 2026-12-08 (operator): "oiling process ko remove kar de … manual process only rec me remove karna hai" —
          // in the Recliner zone a manual process (no machine, no borrowed signal: Oiling) is left out of the chart
          if (rec && !mach) continue;
          const o = ops.get(a.operator_id) || { id: a.operator_id, name: a.full_name || `Operator ${a.operator_id}`,
                                               code: a.employee_id || a.badge_code || "",
                                               skill: a.op_skill ?? null, procs: [], plcs: [] };
          o.procs.push(pn || "—");
          if (mach) o.plcs.push(mach);
          ops.set(a.operator_id, o);
        }
        // last 10 cycles of every machine the crew runs (once each)
        const need = [...new Set([...ops.values()].flatMap(o => o.plcs.map(x => x.plc)))];
        const times = new Map();
        await Promise.all(need.map(async (plc) => {
          const cyc = subMap.has(plc) ? await lastCyclesSub(plc, base, token)
                                      : await lastCyclesLine(lineId, base, idealCt, token);   // the line's main PLC
          times.set(plc, cyc.length ? { avg: cyc.reduce((a, b) => a + b, 0) / cyc.length, n: cyc.length } : null);
        }));
        const out = [...ops.values()].map(o => {
          const groups = new Map();                    // twin machines together
          for (const x of o.plcs) {
            const t = times.get(x.plc);
            // twins only when a machine is built slower than the line (ideal ≥ 1.5 × line ideal,
            // e.g. Rail Assy 30 s on a 15 s line) — otherwise "Station 1 / 2" are in series
            const mIdeal = Number((subMap.get(x.plc) || {}).ideal_ct) || 0;
            const slow = idealCt > 0 && mIdeal >= idealCt * 1.5;
            const key = slow ? `twin:${twinKey(x.proc)}` : `plc:${x.plc}`;
            const g = groups.get(key) || { name: x.proc, items: [] };
            g.items.push({ proc: x.proc, t, link: CT_LINK.some(r => r.test(x.proc || "")) });
            groups.set(key, g);
          }
          const parts = [...groups.values()].map(g => {
            const ok = g.items.filter(i => i.t && i.t.avg > 0);
            const t = ok.length ? 1 / ok.reduce((s, i) => s + 1 / i.t.avg, 0) : null;
            return { name: g.items.length > 1 ? `${g.name.replace(/\s*(#|no\.?)?\s*0*\d+\s*$/i, "")} (×${g.items.length})` : g.name,
                     t, items: g.items, link: g.items.some(i => i.link) };
          });
          const link = parts.some(p => p.link);
          const vals = parts.filter(p => !link || p.link).map(p => p.t).filter(v => v != null);
          return { ...o, parts, link, time: vals.length ? Math.max(...vals) : null,
                   manual: o.plcs.length === 0 };
        });
        // 2026-12-11 (operator, YRA_SS photo): "final process last hai" — the Final Inspection is the end of the line, so
        // its operator is always the last bar (M-last), even when he also covers an earlier process (YRA_SS PARVEEN:
        // E-ring + Final; YCA_SS SADHU: E-Ring + Final).  Everyone else keeps the process order.
        const isFinal = (o) => o.procs.some(p => /FINAL[\s_]*INSPECTION/i.test(p));
        const ordered = [...out.filter(o => !isFinal(o)), ...out.filter(isFinal)];
        if (alive) setSt({ ops: ordered, crew: { date: crew.date, shift: crew.shift, current: !!crew.current }, error: null });
      } catch {
        if (alive) setSt(s => ({ ...s, error: "Could not load the crew / cycle times." }));
      }
    };
    load();
    const t = setInterval(load, 120000);
    return () => { alive = false; clearInterval(t); };
  }, [lineId, recordDate, shiftName, idealCt, token, rec]);
  return st;
}

const Y_GREEN = "#2e9e44", Y_RED = "#d03b3b", Y_TARGET = "#1f3a93", Y_GREY = "#b8bec8";
// 2026-12-08 (operator, every zone): "op1, op2 ki jagah M1, M2" and "operator name tabhi show ho jab allocation
// ho" — man labels M1, M2 …; names: false when the running shift has no Shift Allocation (the bars then come
// from the last saved crew, but no name is shown)
// 2026-12-12 (operator: "operator ka skill level bhi show kar de M1, M2 ke sath bracket me … OJT, L1, L2") — the man
// label reads "M1 (L2)", "M2 (OJT)": the operator's skill level from the Employee Master (allocation op_skill).  Shown
// with the name only (this shift's own allocation): an older crew is not the people at work now.
const skillTxt = (s) => (s == null || s === "" || !Number.isFinite(Number(s)) ? "" : Number(s) === 0 ? "OJT" : `L${Number(s)}`);
function YamazumiChart({ ops, target, names = true }) {
  const manLabel = (i, o) => {
    const sk = names && o ? skillTxt(o.skill) : "";
    return sk ? `M${i + 1} (${sk})` : `M${i + 1}`;
  };
  const boxRef = useRef(null);
  const [sz, setSz] = useState({ w: 400, h: 200 });
  const [tip, setTip] = useState(null);
  useEffect(() => {
    const el = boxRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const upd = () => setSz({ w: Math.max(160, el.clientWidth), h: Math.max(90, el.clientHeight) });
    upd();
    const ro = new ResizeObserver(upd);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const { w, h } = sz;
  const fs = Math.max(10, Math.min(15, h / 14));
  // 2026-12-22 (operator photo): Y-axis title "Time (in sec)"; only the takt value on the blue line, just above it
  // at its right end ("line ke upar kar, right me sahi nahi lag rha"), on a light pill so a bar under it stays readable.
  const axFs = fs * 0.72, tgtFs = fs * 0.72;
  const tgtTxt = target > 0 ? `${target.toFixed(1)} s` : "";
  const tgtW = tgtTxt.length * tgtFs * 0.62 + 6;
  const padL = 30 + axFs * 1.5, padR = 6, padT = fs * 1.2, padB = fs * 2.3;
  const top = Math.max(1, target || 0, ...ops.map(o => o.time || 0)) * 1.15;
  const cw = (w - padL - padR) / Math.max(1, ops.length);
  const bw = Math.min(cw * 0.6, 80);
  const y = (v) => padT + (h - padT - padB) * (1 - v / top);
  const step = top > 40 ? 10 : 5;
  const ticks = [];
  for (let v = 0; v <= top; v += step) ticks.push(v);
  return (
    <div ref={boxRef} style={{ position: "absolute", inset: 0 }} onMouseLeave={() => setTip(null)}>
      <svg width={w} height={h} style={{ display: "block" }}>
        <text transform={`translate(${axFs * 1.05}, ${(padT + h - padB) / 2}) rotate(-90)`} textAnchor="middle"
              fontSize={axFs} fontWeight="600" fill="#6b7280">Time (in sec)</text>
        {ticks.map(v => (
          <g key={v}>
            <line x1={padL} x2={w - padR} y1={y(v)} y2={y(v)} stroke={v ? "#d9d9d9" : "#9ca3af"} strokeWidth="1" />
            <text x={padL - 4} y={y(v) + fs * 0.35} textAnchor="end" fontSize={fs * 0.75} fill="#6b7280">{v}</text>
          </g>
        ))}
        {ops.map((o, i) => {
          const cx = padL + cw * i + cw / 2;
          const has = o.time != null;
          const fill = !has ? Y_GREY : (target && o.time > target ? Y_RED : Y_GREEN);
          return (
            <g key={o.id} onMouseEnter={() => setTip({ o, x: cx, i })} onClick={() => setTip({ o, x: cx, i })}>
              <rect x={cx - cw / 2} y={padT} width={cw} height={h - padT - padB} fill="transparent" />
              {has ? (
                <>
                  <rect x={cx - bw / 2} y={y(o.time)} width={bw} height={Math.max(0, y(0) - y(o.time))} fill={fill} />
                  <text x={cx} y={Math.min(y(o.time) + fs * 1.2, y(0) - 3)} textAnchor="middle" fontSize={fs}
                        fontWeight="700" fill="#fff">{o.time.toFixed(1)}</text>
                </>
              ) : (
                <>
                  <rect x={cx - bw / 2} y={y(0) - fs * 1.6} width={bw} height={fs * 1.6} fill="none"
                        stroke={Y_GREY} strokeDasharray="4 3" />
                  <text x={cx} y={y(0) - fs * 0.5} textAnchor="middle" fontSize={fs * 0.72} fill="#6b7280">
                    {o.manual ? "Manual" : "No data"}</text>
                </>
              )}
              <text x={cx} y={h - padB + fs * 1.1} textAnchor="middle" fontSize={fs * 0.85} fontWeight="700" fill="#374151">
                {names ? firstName(o.name).slice(0, Math.max(4, Math.floor(cw / (fs * 0.55)))) : ""}</text>
              {/* a narrow bar shrinks the "M1 (OJT)" text to its width */}
              <text x={cx} y={h - padB + fs * 2.1} textAnchor="middle" fill="#6b7280"
                    fontSize={Math.min(fs * 0.68, (cw * 0.94) / (manLabel(i, o).length * 0.56))}>
                {manLabel(i, o)}</text>
            </g>
          );
        })}
        {target > 0 && (
          <g>
            {/* 2026-12-07 (operator: "target wali blue line thoda sa patla") — 2.5 → 1.5 */}
            <line x1={padL} x2={w - padR} y1={y(target)} y2={y(target)} stroke={Y_TARGET} strokeWidth="1.5" />
            <rect x={w - padR - tgtW} y={y(target) - tgtFs * 1.45} width={tgtW} height={tgtFs * 1.3} rx="2" fill="#f5f5f5" fillOpacity="0.85" />
            <text x={w - padR - 3} y={y(target) - tgtFs * 0.45} textAnchor="end" fontSize={tgtFs} fontWeight="700" fill={Y_TARGET}>{tgtTxt}</text>
          </g>
        )}
      </svg>
      {tip && (
        <div style={{ position: "absolute", left: Math.min(Math.max(4, tip.x - 120), w - 244), top: 4, width: 240,
                      background: "#0f172a", color: "#e2e8f0", borderRadius: 6, padding: "6px 9px", fontSize: 11,
                      lineHeight: 1.45, pointerEvents: "none", boxShadow: "0 4px 14px rgba(0,0,0,.3)", zIndex: 2 }}>
          <div style={{ fontWeight: 800, color: "#fff" }}>
            {names ? `${manLabel(tip.i, tip.o)} · ${tip.o.name}${tip.o.code ? ` · ${tip.o.code}` : ""}` : manLabel(tip.i)}</div>
          {tip.o.time != null
            ? <div>{tip.o.time.toFixed(1)} s per part{target ? ` · target ${target.toFixed(1)} s` : ""}</div>
            : <div>{tip.o.manual ? "Manual process — no machine signal" : "No cycles in the last 7 days"}</div>}
          {tip.o.parts.map(p => (
            <div key={p.name} style={{ color: "#cbd5e1" }}>
              {p.name}: {p.t != null ? `${p.t.toFixed(1)} s` : "no data"}{tip.o.link && tip.o.parts.length > 1 ? (p.link ? " · bar" : " · not counted") : ""}
              {p.items.length > 1 && p.items.every(i => i.t) ? ` (${p.items.map(i => i.t.avg.toFixed(1)).join(" + ")} s in parallel)` : ""}
            </div>
          ))}
          {tip.o.procs.filter((p, k, a) => a.indexOf(p) === k).length > tip.o.parts.reduce((s, p) => s + p.items.length, 0) && (
            <div style={{ color: "#94a3b8" }}>Also: {tip.o.procs.filter(p => !tip.o.parts.some(g => g.items.some(i => i.proc === p))).join(", ")}</div>
          )}
        </div>
      )}
    </div>
  );
}

export function YamazumiTile({ lineId, recordDate, shiftName, idealCt, target, token, onOpen, rec = false, leftSlot = null }) {
  const { ops, crew, error } = useManYamazumi(lineId, recordDate, shiftName, idealCt, token, rec);
  const showNames = !!(crew && crew.current);      // 2026-12-08: names only from this shift's own allocation
  // 2026-11-17 (operator: "legend chhote, single line me") — 10 px text, 10 px
  // swatches, no wrapping: all four fit in one line of the 390 px panel tile.
  // 2026-12-22 (operator: "legend ke size thode chhote kar de") — 8.5 px text, 8 px swatches; "Target (TAKT)"
  // without its value (the value sits on the blue line).
  const leg = (sw, label) => (
    <div style={{ display: "flex", alignItems: "center", gap: 3, fontSize: 8.5, whiteSpace: "nowrap",
                  color: "#374151", lineHeight: 1.2 }}>{sw}<span>{label}</span></div>
  );
  const box = (c, dashed) => <i style={{ flexShrink: 0, display: "inline-block", width: 8, height: 8, background: dashed ? "transparent" : c,
                                          border: dashed ? `1.5px dashed ${c}` : "none" }} />;
  return (
    <div style={{ gridArea: "yam", position: "relative", minHeight: 0, minWidth: 0, overflow: "hidden",
                  borderRadius: 6, border: "1px solid #94a3b8",
                  background: "linear-gradient(#f5f5f5,#e9e9e9)", display: "flex", flexDirection: "column" }}>
      {/* 2026-12-07 (operator: "main title and subtitle dono aligned") — 1fr | title | 1fr grid: the title is
          centred on the whole tile (same axis as the subtitle below), "Layout ›" stays at the right and never overlaps. */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr auto 1fr", alignItems: "center", columnGap: 8,
                    padding: "6px 10px 0" }}>
        {leftSlot || <span aria-hidden="true" />}
        <span style={{ textAlign: "center", fontSize: "clamp(13px, 1.9vmin, 26px)", fontWeight: 700,
                       color: "#404040", fontFamily: "'Segoe UI',system-ui,sans-serif" }}>
          TAKT Balance Chart
        </span>
        {/* 18-12: the same light, sober colours as the buttons on the sheets (components/SheetHeaderBtn) */}
        <button onClick={onOpen} title="Open the line layout / Yamazumi sheet"
                style={{ justifySelf: "end", border: "1px solid #bfd0e3", background: "#eaf1f8", color: "#2c4a6b", borderRadius: 6,
                         boxShadow: "0 1px 2px rgba(30,58,95,.14)",
                         fontSize: 11, fontWeight: 700, padding: "3px 8px", cursor: "pointer" }}>Layout ›</button>
      </div>
      {/* 2026-12-07 (operator): title "TAKT Balance Chart"; the "Man-wise · crew of …" line removed and
          "Last 10 Cycle" moved down into its place. */}
      <div style={{ textAlign: "center", fontSize: 10, color: "#6b7280" }}>
        Last 10 Cycle
      </div>
      <div style={{ flex: 1, position: "relative", minHeight: 0, minWidth: 0 }}>
        {ops && ops.length > 0 ? <YamazumiChart ops={ops} target={target} names={showNames} />
          : (
            <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
                          fontSize: 12, color: "#64748b", textAlign: "center", padding: 10 }}>
              {error || (ops ? "No crew saved in Shift Allocation for this line in the last 7 days." : "Loading…")}
            </div>
          )}
      </div>
      {/* legend at the bottom (operator, 7-Nov) */}
      <div style={{ display: "flex", flexWrap: "nowrap", justifyContent: "center", columnGap: 8,
                    padding: "2px 6px 4px", borderTop: "1px solid #d4d4d8", overflow: "hidden" }}>
        {leg(box(Y_GREEN), "Within target")}
        {leg(box(Y_RED), "Above target")}
        {leg(<i style={{ flexShrink: 0, display: "inline-block", width: 12, borderTop: `2px solid ${Y_TARGET}` }} />, "Target (TAKT)")}
        {leg(box(Y_GREY, true), "Manual / no signal")}
      </div>
    </div>
  );
}

// 2026-12-05 (operator): "Right corner me kar de lekin month and line box ke left me … kuchh bhi cover nahi hoga" —
// the Track Record tile's "Hourly ›" sits in the sheet's header, just left of the LINE NAME / MONTH boxes, in the
// blank right of the centred title.  Geometry of track-record-sheet.html?thumb=1 at its own width (1710 px,
// measured 5-Dec): those boxes start at x 1425, the title text ends near x 1035, header rows 1-2 run y 25-104.
// The tile draws the sheet at scale = tile width / 1710 from its top-left (SheetThumb).  Too narrow a tile for
// the gap → the top-right corner.
// 18-12: the panel WebView draws the title wider (row 1 text to x ~1067 on 192.168.30.20), so the blank starts at 1075.
const TRACK_HDR = { boxLeft: 1425, titleEnd: 1075, top: 25, bottom: 104 };
function HourlyBtn({ sheetW, onOpen }) {
  return (
    <SheetHeaderBtn sheetW={sheetW || 1710} anchor="right" data-mgmt-hourly-btn title="Open this line's Hourly Monitoring Sheet"
                    box={{ x0: TRACK_HDR.titleEnd, x1: TRACK_HDR.boxLeft, y0: TRACK_HDR.top, y1: TRACK_HDR.bottom }}
                    onClick={onOpen}>Hourly ›</SheetHeaderBtn>
  );
}

// ── 2026-12-12: Skill Matrix — new operators to add ──────────────────────────────────────────────
// Operator: "3 month ke andar koi naya operator add hota hai line par toh uske liye bhi update karne ka alert dena hai";
// asked: first time on the line + 7 days worked on it, shown on the Management dashboard.  /api/control-board/skill-matrix/
// new-ops lists them (Shift Allocation; not yet on the line's Skill Matrix sheet).  A white "Skill Matrix N ›" in the TAKT
// Balance Chart tile's header (left of the title, like "Layout ›" on the right); hidden when there is nobody.  A tap lists
// them; "Open Skill Matrix" opens the line's sheet in the viewer.
const dmyOf = (s) => (s ? `${String(s).slice(8, 10)}-${String(s).slice(5, 7)}-${String(s).slice(0, 4)}` : "");
// 2026-12-18 (operator, photo of the TAKT tile: "Skill matrix button ko neeche 4m change sheet pe laga de logo ke right
// side me aur always visible hona chahiye") — the button sits on the 4M Change tile, in the sheet's header just right of
// the logo, on row 2 ("4M CHANGE CONTROL SHEET", the "4M pending ›" row), and is always there: "Skill Matrix N ›" with
// new operators (tap = the list), "Skill Matrix ›" without (tap = the line's Skill Matrix sheet).  Geometry of
// 4m-change-control-sheet.html?thumb=1 at 1690 px (FourMPendingBox M4_HDR): the logo cell ends at x 191, row 2 runs
// y 71-113 and its centred title starts near x 615.  The tile draws the sheet at width / 1690.
// 18-12 (operator, panel photo: "position sahi kar upar kar de thoda … poora name show ho"): centred on header rows 1-2
// (y 25-113, the logo cell's height, like "Hourly ›" on the Track Record), from the logo cell (ends x 191) to where the
// row-1 title starts (x ~456 on the panel WebView, ~488 in Edge -> 450), the full "Skill Matrix" always, scaled to fit.
const M4_LOGO = { logoRight: 191, textStart: 450, top: 25, bottom: 113 };
function SkillAlertBtn({ ops, onList, onSheet, sheetW = 1690 }) {
  const n = ops ? ops.length : 0;
  return (
    <SheetHeaderBtn sheetW={sheetW} anchor="left" data-sm-alert data-sm-n={n}
                    box={{ x0: M4_LOGO.logoRight, x1: M4_LOGO.textStart, y0: M4_LOGO.top, y1: M4_LOGO.bottom }}
                    title={n ? `${n} new operator(s) on this line for 7 days or more, not on the Skill Matrix yet`
                             : "Open this line's Skill Matrix"}
                    onClick={() => { if (n) onList(); else onSheet(); }}>
      Skill Matrix{n > 0 && <span style={{ color: "#c2410c", fontWeight: 800 }}>{n}</span>} ›
    </SheetHeaderBtn>
  );
}
function SkillAlertList({ open, onClose, ops, lineName, needDays, onSheet, rotated }) {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  return createPortal(
    <div onClick={onClose} data-sm-alert-list style={{ position: "fixed", zIndex: 9450, background: "rgba(2,6,23,.6)",
                                    display: "flex", alignItems: "flex-start", justifyContent: "center",
                                    padding: "calc(var(--cap-sat, 0px) + 6vh) 14px 20px",
                                    ...(rotated ? { top: 0, left: "100vw", width: "100vh", height: "100vw",
                                                    transform: "rotate(90deg)", transformOrigin: "top left" } : { inset: 0 }) }}>
      <div onClick={e => e.stopPropagation()} style={{ background: "#fff", borderRadius: 12, width: 460, maxWidth: "100%",
                                                      maxHeight: "80%", display: "flex", flexDirection: "column", overflow: "hidden",
                                                      fontFamily: "'Barlow',sans-serif", color: "#0f172a", boxShadow: "0 14px 44px rgba(0,0,0,.35)" }}>
        <div style={{ padding: "14px 16px 8px" }}>
          <div style={{ fontSize: 17, fontWeight: 800 }}>Skill Matrix update needed{lineName ? ` · ${lineName}` : ""}</div>
          <div style={{ fontSize: 12.5, color: "#64748b", marginTop: 3, lineHeight: 1.4 }}>
            New on this line and worked here {needDays || 7} days or more, but not on the line's Skill Matrix sheet yet.
          </div>
        </div>
        <div style={{ overflowY: "auto", borderTop: "1px solid #e2e8f0" }}>
          {ops.map(o => (
            <div key={o.id} data-sm-alert-op={o.id} style={{ padding: "9px 16px", borderBottom: "1px solid #f1f5f9", display: "flex",
                                                             justifyContent: "space-between", gap: 10, alignItems: "baseline" }}>
              <span style={{ fontSize: 14, fontWeight: 700 }}>{o.name}{o.code ? ` (${o.code})` : ""}</span>
              <span style={{ fontSize: 12, color: "#475569", whiteSpace: "nowrap" }}>since {dmyOf(o.first)} · {o.days} days</span>
            </div>
          ))}
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", gap: 8, padding: "10px 16px", borderTop: "1px solid #e2e8f0" }}>
          <button type="button" onClick={onClose} style={{ padding: "8px 14px", borderRadius: 8, fontSize: 14, cursor: "pointer",
                                                           border: "1px solid #cbd5e1", background: "#fff", color: "#334155", fontFamily: "inherit" }}>Close</button>
          <button type="button" data-sm-alert-open onClick={onSheet} style={{ padding: "8px 14px", borderRadius: 8, fontSize: 14, cursor: "pointer",
                                                           border: "none", background: "#1d4ed8", color: "#fff", fontWeight: 700, fontFamily: "inherit" }}>
            Open Skill Matrix</button>
        </div>
      </div>
    </div>,
    document.body);
}

// ── viewer: the full sheet over the page (same component as the Control Board page) ──
function Viewer({ open, onClose, sheets, title, rotated }) {
  const [tab, setTab] = useState(0);
  useEffect(() => { setTab(0); }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  const cur = sheets[Math.min(tab, sheets.length - 1)];
  return createPortal(
    <div onClick={onClose} style={{ position: "fixed", zIndex: 9400, background: "rgba(2,6,23,.72)",
                                    overflowY: "auto", padding: "calc(var(--cap-sat, 0px) + 14px) 14px 30px",
                                    // turned with the page on a vertical TV (page "Rotate" on)
                                    ...(rotated
                                      ? { top: 0, left: "100vw", width: "100vh", height: "100vw",
                                          transform: "rotate(90deg)", transformOrigin: "top left" }
                                      : { inset: 0 }) }}>
      <div onClick={e => e.stopPropagation()} style={{ maxWidth: 1900, margin: "0 auto",
                                                      fontFamily: "'Barlow',sans-serif", color: "#0f172a" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10, flexWrap: "wrap" }}>
          <span style={{ fontSize: 18, fontWeight: 800, color: "#fff" }}>{title}</span>
          {sheets.length > 1 && (
            <div style={{ display: "flex", border: "1px solid #64748b", borderRadius: 8, overflow: "hidden" }}>
              {sheets.map((s, i) => (
                <button key={s.tab} onClick={() => setTab(i)} style={{
                  border: "none", padding: "7px 14px", fontSize: 13, fontWeight: 700, cursor: "pointer",
                  fontFamily: "inherit", background: i === tab ? "#2563eb" : "#fff",
                  color: i === tab ? "#fff" : "#334155" }}>{s.tab}</button>
              ))}
            </div>
          )}
          {/* 2026-12-18 (operator: "Close ka double button hai upar wale ko hata de") — a sheet has its own ✕ (beside
              Print / Full screen), so this Close shows only for what has none: the Hourly Sheet, "Layout not uploaded" */}
          {!cur.own && (
          <button onClick={onClose} style={{ marginLeft: "auto", border: "1px solid #cbd5e1", background: "#fff",
                                             color: "#334155", borderRadius: 8, padding: "7px 14px", fontSize: 13,
                                             fontWeight: 700, cursor: "pointer", fontFamily: "inherit" }}>
            Close
          </button>)}
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>{cur.render()}</div>
      </div>
    </div>,
    document.body);
}

const sheetOf = (key) => {
  const i = ALL.findIndex(s => s.key === key);
  return { sheet: ALL[i], n: i + 1 };
};

// 2026-12-05 (operator): "track record sheet uspar hourly ka button laga de top corner me jaise Yamazumi chart tile
// pe laga hai layout ka … jis line ka management page open hai usi line ki hourly open ho" — the Hourly Sheet of
// THIS line, on the shift the page shows (rt.record_date + shift A / B; else the production day 08:30 → 08:30 and
// A from 08:30, B from 18:30), in the viewer over the page.
function hourlyAt(recordDate, shiftName) {
  const sh = String(shiftName || "").trim().toUpperCase();
  const now = new Date(), m = now.getHours() * 60 + now.getMinutes();
  const pd = new Date(now);
  if (m < 510) pd.setDate(pd.getDate() - 1);
  const date = /^\d{4}-\d{2}-\d{2}/.test(String(recordDate || "")) ? String(recordDate).slice(0, 10) : ymd(pd);
  return { date, shift: sh === "A" || sh === "B" ? sh : (m >= 510 && m < 1110 ? "A" : "B") };
}

export default function ControlBoardViewDocs({ lineId, lineName, zoneId, lineZoneId, recordDate, shiftName, idealCt, taktSec,
                                               narrow, rotated, style, onFit }) {
  const { token, canAccess } = useAuth();
  const llData = useLineLayouts(token);          // 2026-12-24: Standard Data → Line Layout
  const canHourly = !!lineId && typeof canAccess === "function" && canAccess("peff-sheet");
  // 2026-11-20 (operator: "track sheet aur safety chart dono me bottom me khali
  // space hai, hata de, sheets neeche shift kar de, upar wala dashboard adjust
  // kar de") — rows 1-4 exactly as tall as the drawn Track Record sheet and rows
  // 5-6 as the Safety Chart (cb-size via SheetThumb onSize).  The band then has
  // no blank under either sheet; onFit(true) tells the page to give the band only
  // this height, so the dashboard above gets the rest.  Until both heights are
  // known (and on a phone) the old fr rows stay.
  const [sheetH, setSheetH] = useState({ track: 0, safety: 0 });
  const onTrackH = useMemo(() => (h) => setSheetH(s => (Math.abs(s.track - h) <= 1 ? s : { ...s, track: h })), []);
  const onSafetyH = useMemo(() => (h) => setSheetH(s => (Math.abs(s.safety - h) <= 1 ? s : { ...s, safety: h })), []);
  const exactRows = !narrow && sheetH.track > 0 && sheetH.safety > 0;
  useEffect(() => { if (onFit) onFit(exactRows); }, [exactRows]);   // eslint-disable-line
  const month = String(recordDate || ymd(new Date())).slice(0, 7);
  const isRec = Number(zoneId) === 2;          // 2 = Recliner zone
  const zoneName = isRec ? "Recliner" : "";

  // line list of the sheets' line dropdowns (the lines this login may see)
  const linesQ = useApi("/api/lines/", token, { ttl: 300000 });
  const lineOpts = useMemo(() => (Array.isArray(linesQ.data) ? linesQ.data : [])
    .map(l => ({ line_id: l.id, line_name: l.line_name || l.line_code || `Line ${l.id}`, zone_name: l.zone_name || "No zone" }))
    .sort((a, b) => a.zone_name.localeCompare(b.zone_name) || a.line_name.localeCompare(b.line_name)),
  [linesQ.data]);
  // 2026-11-22 — the cycle time / target in force for the month shown (Standard Data is dated)
  const stdQ = useApi(`/api/standard-data/track-record?month=${month}`, token, { ttl: 300000 });

  // tiles: this line, this month (refreshed every 5 min)
  const base = { line_id: Number(lineId) || null, month };
  const thumbTrackQ = useApi(lineId ? `/api/standard-data/track-record/sheet?line_id=${lineId}&month=${month}` : null,
                             token, { ttl: 240000, refreshMs: 300000 });
  // 2026-11-14 — the other tiles live too (operator): 4M saved sheet, Defect
  // Red Bin rejections, and every sheet's auto-saved entries (refreshed 2 min;
  // rejections 5 min, as the Track Record data)
  const defDoc = (DOCS["defect-recording"].find(v => (v.zone === "recliner") === isRec) || DOCS["defect-recording"][0]);
  const year = month.slice(0, 4);
  const cellsUrl = (doc, period) => (lineId && doc ? `/api/control-board/cells?doc=${doc}&line_id=${lineId}&period=${period}` : null);
  const LIVE = { ttl: 100000, refreshMs: 120000 };
  const thumbM4Q = useApi(lineId ? `/api/control-board/4m?line_id=${lineId}&month=${month}` : null, token, LIVE);
  // 2026-12-02: the 4M tile shows the Production Head name and the signs made on the sheet
  const thumbM4SignQ = useApi(lineId ? `/api/cb-approval/signs?doc=4m&line_id=${lineId}&month=${month}` : null, token, LIVE);
  const m4Sig = thumbM4SignQ.data;
  const thumbM4Signs = m4Sig ? { type: "cb-direct-signs", signs: m4Sig.direct || {}, can_sign: false, dept_signable: false,
                                 today: m4Sig.today || "", head_name: m4Sig.head_name || "" } : null;
  // 2026-12-12: new operators to add to the Skill Matrix (every 5 min)
  const smAlertQ = useApi(lineId ? `/api/control-board/skill-matrix/new-ops?line_id=${lineId}` : null, token, { ttl: 240000, refreshMs: 300000 });
  const smOps = smAlertQ.data && Array.isArray(smAlertQ.data.ops) ? smAlertQ.data.ops : [];
  const [smList, setSmList] = useState(false);
  const thumbRejQ = useApi(lineId ? `/api/line-rejection/sheet?line_id=${lineId}&month=${month}` : null,
                           token, { ttl: 240000, refreshMs: 300000 });
  const trackCellsQ = useApi(cellsUrl(DOCS["track-sheet"][0].cells, month), token, LIVE);
  const defectCellsQ = useApi(cellsUrl(defDoc.cells, month), token, LIVE);
  const safetyCellsQ = useApi(cellsUrl(DOCS["annual-safety"][0].cells, year), token, LIVE);
  // read-only: like a saved copy on Historical Data, every box locked, no saving
  const cellsMsg = (q, doc, period, pkind) => (q.data ? {
    type: "cb-cells", cells: q.data.cells || {}, canSave: false, scope: `view|${doc}|${lineId}|${period}`,
    today: "1970-01-01", set: {}, open: false, admin: false, period, pkind,
    info: q.data.info || null,                 // 2026-12-08: Safety Chart green-by-default range
  } : null);
  // the line leader's signature per day / shift on the Defect sheet = the Track
  // Record Sheet's own (same as SheetDoc builds it)
  const signOf = (r) => {
    if (!r) return null;
    const shifts = {};
    Object.entries(r.shifts || {}).forEach(([sh, days]) => {
      shifts[sh] = {};
      Object.entries(days || {}).forEach(([d, x]) => {
        // 2026-12-22: + D (parts) - the Defect sheet puts 0 + the sign on a shift that ran with no defect
            if (x && (x.S1 || x.S1_name || x.D)) shifts[sh][d] = { S1: x.S1 || null, S1_name: x.S1_name || null, D: x.D ?? null };
      });
    });
    return { line_id: r.line_id, month: r.month, shifts, leaders: r.leaders || {} };
  };

  // viewer: starts on this line / month; a pick inside a sheet moves it
  const [open, setOpen] = useState(null);      // "track" | "4m" | "defect" | "safety" | "layout" | "hourly"
  // the Hourly Sheet's CHECKED BY sign pad, while its viewer is open (same as the Hourly Sheet page)
  const signPad = useSignPadHost(open === "hourly");
  const hAt = open === "hourly" ? hourlyAt(recordDate, shiftName) : null;
  // 2026-12-26 (operator photo: "time and shift above sheet is different from date and shift in hourly sheet") —
  // the viewer's title follows what the Hourly Sheet shows (peff-sheet posts "peff-at" on every load), so a date,
  // shift or WC picked inside the sheet changes the title too.  Until the sheet answers: the shift it opened on.
  const [hShown, setHShown] = useState(null);
  useEffect(() => {
    setHShown(null);
    if (open !== "hourly") return undefined;
    const onMsg = (e) => {
      const d = e.data;
      if (!d || d.type !== "peff-at" || e.origin !== window.location.origin) return;
      const f = document.querySelector("iframe[data-mgmt-hourly]");
      if (!f || e.source !== f.contentWindow) return;
      if (/^\d{4}-\d{2}-\d{2}$/.test(String(d.date || "")) && /^[A-Z]$/.test(String(d.shift || "")))
        setHShown({ date: d.date, shift: d.shift, line: String(d.line_name || "") });
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [open]);
  const hT = hShown || hAt;
  const hLine = (hShown && hShown.line) || lineName;
  const [sel, setSel] = useState(base);
  useEffect(() => { if (open) setSel(base); }, [open]);    // eslint-disable-line react-hooks/exhaustive-deps
  // 2026-12-23 (operator, chose "OTR + dropdown"): the tile opens YWD_SS (OTR); "<id>:INR" picked in the sheet's LINE
  // NAME dropdown = the INR sheet (tr)
  const onDataSelect = (kind, msg) => {
    const p = trParse(msg && msg.line_id);
    const lid = p.line_id, tr = kind === "track-record" ? p.part : null;
    const mon = (msg && msg.month) || sel.month;
    setSel(s => (s.line_id === lid && s.month === mon && (s.tr || null) === tr) ? s : { line_id: lid, month: mon, tr });
  };
  const viewTrackQ = useApi(open === "track" && sel.line_id && sel.month
    ? `/api/standard-data/track-record/sheet?line_id=${sel.line_id}&month=${sel.month}${trPartQ(sel.tr)}` : null, token, { ttl: 60000 });
  // the viewer's month may differ from the tiles' (picked inside the sheet)
  const stdViewQ = useApi(open === "track" && sel.month && sel.month !== month
    ? `/api/standard-data/track-record?month=${sel.month}` : null, token, { ttl: 300000 });

  // 2026-12-09 (operator: "ss ki id login hai lekin fir bhi sabhi zone ki list aa
  // rhi hai"): Standard Data lists every line; the Track Record line dropdown keeps
  // only the lines this login may see (a zone login: its own zone), as on the
  // Control Board page; this view's own line always stays.  It waits for the line
  // list; if that fails, every line.
  const seeIds = useMemo(() => (Array.isArray(linesQ.data) ? new Set(linesQ.data.map(l => String(l.id))) : null),
                            [linesQ.data]);
  const linesReady = !!seeIds || (!linesQ.loading && !!linesQ.error);
  const canSee = (r) => !seeIds || seeIds.has(String(r.line_id)) || String(r.line_id) === String(lineId);
  // Loop Pipe: 2nd pair (25-Nov); 2026-12-01: remark at the red line; 2026-12-23: YWD_SS = (OTR) and (INR) rows
  const linesOf = (d) => (Array.isArray(d) && linesReady ? trSheetLines(d.filter(canSee)) : null);
  const trackLines = linesOf(stdQ.data);
  const trackData = (s, q) => {
    const tl = s.month && s.month !== month ? linesOf(stdViewQ.data) : trackLines;
    return tl ? { lines: tl, line_id: trKey(s.line_id, s.tr), month: s.month, sheet: q.data, loading: q.loading, error: q.error } : null;
  };
  const docData = {
    "track-record": trackData(sel, viewTrackQ),
    "line-month": { lines: lineOpts, line_id: sel.line_id, month: sel.month },
  };
  const thumbLineMonth = lineOpts.length ? { lines: lineOpts, ...base } : null;
  const thumbM4 = thumbLineMonth && {
    ...thumbLineMonth, m4: true, sheet4m: thumbM4Q.data, loading: thumbM4Q.loading && !thumbM4Q.data, error: thumbM4Q.error,
  };
  const thumbDefect = thumbLineMonth && {
    ...thumbLineMonth, rej: thumbRejQ.data, rejLoading: thumbRejQ.loading && !thumbRejQ.data, rejError: thumbRejQ.error,
    sign: signOf(thumbTrackQ.data),
  };

  const fileTag = `${lineName || ""} ${recordDate || ""}`.trim();
  // noClose: a sheet under the first one of a stack (Operator Status Sheet 1 / 2) — one ✕ per view (18-12)
  const doc = (key, variants, label, noClose = false) => {
    const { sheet, n } = sheetOf(key);
    const sh = label ? { ...sheet, label } : sheet;
    return (
      <SheetDoc key={`${key}:${variants.map(v => `${v.data || v.file}:${v.ops || v.label}`).join("|")}`} sheet={sh} n={n} variants={variants}
                zoneName={zoneName} fileTag={fileTag} token={token} docData={docData}
                onDataSelect={onDataSelect} onClose={() => setOpen(null)} noClose={noClose} fitHeight
                pageSel={{ line_id: Number(lineId) || null, date: recordDate || new Date().toISOString().slice(0, 10) }}
                canSign /* 2026-12-02 (operator): "Management dashboard pe bhi allow kar de sign ke liye" */ />
    );
  };
  const defectVariants = DOCS["defect-recording"];
  const defect = defectVariants.find(v => (v.zone === "recliner") === isRec) || defectVariants[0];
  // 2026-12-17 (operator): the layout of the line's OWN zone only (1 Seat Slider, 2 Recliner); every other zone
  // (YWD, Loop Pipe, Sub-Assembly) has none yet -> "Layout not uploaded yet", never another zone's drawing
  const ownZone = Number(lineZoneId) === 1 ? "SEAT_SLIDER" : Number(lineZoneId) === 2 ? "RECLINER" : "";
  // 2026-12-24 (operator: "... layout upload karunga aur management dashboard par reflect hoga"): the line's layout
  // group (Standard Data → Line Layout) once loaded; until then the zone rule below
  const layoutVariants = (lineId ? lineLayoutVariants(llData, { lineId }) : null) || (DOCS["layout-yamazumi"] || []).filter(v => !v.match || v.match({
    zoneName: isRec ? "Recliner" : "SEAT SLIDER", lineZone: ownZone, lineName, hasLine: true, all: false,
    isYRASS: /^YRA[\s_-]?SS$/i.test(String(lineName || "").trim()),   // YRA_SS since 16-Nov
  }));
  const VIEW = {
    // own: the sheet has its own ✕ (the viewer's Close is hidden then, 18-12)
    track:  { title: "Track Record Sheet", sheets: [{ tab: "Track Record", own: true, render: () => doc("track-sheet", DOCS["track-sheet"]) }] },
    "4m":   { title: "4M Change", sheets: [
      { tab: "Operator Status", own: true, render: () => DOCS["operator-visual"].map((v, i) =>
          doc("operator-visual", [v], `Operator Visualization Sheet — ${v.label}`, i > 0)) },
      { tab: "4M Change Control Sheet", own: true, render: () => doc("4m-change", DOCS["4m-change"]) },
    ] },
    defect: { title: "Defect Recording Sheet", sheets: [{ tab: "Defect", own: true, render: () => doc("defect-recording", [defect]) }] },
    safety: { title: "Annual Safety Chart", sheets: [{ tab: "Safety", own: true, render: () => doc("annual-safety", DOCS["annual-safety"]) }] },
    skill:  { title: "Skill Matrix", sheets: [{ tab: "Skill Matrix", own: true, render: () => doc("skill-matrix", DOCS["skill-matrix"]) }] },
    layout: { title: "Layout / Yamazumi Chart", sheets: [{ tab: "Layout", own: layoutVariants.length > 0, render: () => (layoutVariants.length
      ? doc("layout-yamazumi", layoutVariants)
      : <div style={{ background: "#fff", borderRadius: 12, padding: 20, fontSize: 16, fontWeight: 700, color: "#334155",
                      textAlign: "center" }}>Layout not uploaded yet{lineName ? ` for ${lineName}` : ""}.</div>) }] },
    hourly: { title: `Hourly Monitoring Sheet${hLine ? ` · ${hLine}` : ""}${hT ? ` · ${hT.date.slice(8, 10)}-${hT.date.slice(5, 7)}-${hT.date.slice(0, 4)} · ${hT.shift} shift` : ""}`,
              sheets: [{ tab: "Hourly", render: () => (
      <iframe key={`${lineId}|${hAt && hAt.date}|${hAt && hAt.shift}`} title="Hourly Monitoring Sheet" data-mgmt-hourly
              src={`/peff-sheet.html?line_id=${encodeURIComponent(lineId)}&date=${hAt ? hAt.date : ""}&shift=${hAt ? hAt.shift : "A"}`}
              style={{ display: "block", width: "100%", border: "none", borderRadius: 10, background: "#fff", minHeight: 420,
                       // the viewer's own box (turned with the page on a vertical TV) less its header and padding
                       height: rotated ? "calc(100vw - var(--cap-sat, 0px) - 100px)"
                                       : "calc((100vh - var(--cap-sat, 0px)) * var(--mes-zinv, 1) - 100px)" }} />) }] },
  };

  const track = DOCS["track-sheet"][0];
  const m4 = DOCS["4m-change"][0];
  const safety = DOCS["annual-safety"][0];
  return (
    <div style={{ display: "grid", gap: 6, minHeight: 0,
                  ...(narrow
                    // phone: one column, each tile its own height
                    ? { gridTemplateColumns: "minmax(0,1fr)", gridTemplateRows: "560px 300px 340px 340px 400px",
                        gridTemplateAreas: `"track" "yam" "m4" "defect" "safety"` }
                    // 2026-11-17 (operator) — bottom band (Defect / Safety) gets
                    // more height: the 4 top rows stay at what the Track Record
                    // sheet needs (≈424 px on the 720 px panel), the 2 bottom
                    // rows take 1.16× each so the Safety Chart shows whole and
                    // the Defect sheet reaches TOTAL REJECTION QTY.
                    : { gridTemplateColumns: "minmax(0,1fr) minmax(0,1fr)",
                        // tile = sheet + 2 px border; 4 rows + 3 gaps = Track, 2 rows + 1 gap = Safety
                        gridTemplateRows: exactRows
                          ? `repeat(4, ${Math.max(20, (sheetH.track + 2 - 3 * 6) / 4).toFixed(2)}px) `
                            + `repeat(2, ${Math.max(20, (sheetH.safety + 2 - 6) / 2).toFixed(2)}px)`
                          : "repeat(4, minmax(0,1fr)) repeat(2, minmax(0,1.16fr))",
                        gridTemplateAreas: `"track yam" "track yam" "track m4" "track m4" "defect safety" "defect safety"` }),
                  ...style }}>
      <Tile area="track" title="Open the Track Record Sheet" onOpen={() => setOpen("track")}>
        <SheetThumb file={track.file} width={track.width} data={trackData(base, thumbTrackQ)}
                    cells={cellsMsg(trackCellsQ, track.cells, month, "month")} onSize={onTrackH} />
        {canHourly && <HourlyBtn sheetW={track.width} onOpen={() => setOpen("hourly")} />}
      </Tile>
      <YamazumiTile lineId={lineId} recordDate={recordDate} shiftName={shiftName} idealCt={idealCt} target={taktSec}
                    token={token} onOpen={() => setOpen("layout")} rec={isRec} />
      <Tile area="m4" title="Open 4M Change → Operator Status" onOpen={() => setOpen("4m")}>
        <SheetThumb file={m4.file} width={m4.width} data={thumbM4} signs={thumbM4Signs} />
        <FourMSheetBtn lineId={lineId} sheetW={m4.width} />
        {lineId && <SkillAlertBtn ops={smOps} onList={() => setSmList(true)} onSheet={() => setOpen("skill")} sheetW={m4.width} />}
      </Tile>
      <Tile area="defect" title="Open the Defect Recording Sheet" onOpen={() => setOpen("defect")}>
        <SheetThumb file={defect.file} width={defect.width} data={thumbDefect}
                    cells={cellsMsg(defectCellsQ, defect.cells, month, "month")} />
      </Tile>
      <Tile area="safety" title="Open the Annual Safety Chart" onOpen={() => setOpen("safety")}>
        <SheetThumb file={safety.file} width={safety.width} data={thumbLineMonth}
                    cells={cellsMsg(safetyCellsQ, safety.cells, year, "year")} onSize={onSafetyH} />
      </Tile>
      <SkillAlertList open={smList && smOps.length > 0} onClose={() => setSmList(false)} ops={smOps} lineName={lineName}
                      needDays={smAlertQ.data && smAlertQ.data.need_days} rotated={rotated}
                      onSheet={() => { setSmList(false); setOpen("skill"); }} />
      <Viewer open={!!open} onClose={() => setOpen(null)} title={open ? VIEW[open].title : ""} rotated={rotated}
              sheets={open ? VIEW[open].sheets : []} />
      {signPad && createPortal(signPad, document.body)}
    </div>
  );
}

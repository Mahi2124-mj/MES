/* Air Flow (Maintenance) — 2026-10-10
 * A self-contained air-flow monitor, moved out of Weld Monitor at the
 * operator's request.  Two tabs:
 *   • Live   — one live chart per configured air sensor (served by the same
 *              /api/weld/gas feed the gas chart uses; sensors are mes_weld_master
 *              rows with signal='sensor').
 *   • Master — add / edit / delete those sensors (card, channel, scale, …)
 *              through /api/weld/master, exactly like the Weld Master.
 * The analog card gives raw mA; L/min = (mA-4) × F.S./16, stored as
 * value = raw × scale + offset  (scale = F.S./16, offset = -F.S./4).
 */
import { useState, useEffect, useCallback, useRef, useMemo } from "react";
import { useAuth } from "../context/AuthContext";
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, ReferenceArea, ReferenceLine,
} from "recharts";
import { fmtDate, fmtDateTime } from "../utils/dateFmt";
import PageTopbar from "../components/PageTopbar";

const api = {
  async get(p, t) {
    const r = await fetch(p, { headers: t ? { Authorization: `Bearer ${t}` } : {} });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  },
  async send(method, p, body, t) {
    const r = await fetch(p, {
      method,
      headers: { "Content-Type": "application/json", ...(t ? { Authorization: `Bearer ${t}` } : {}) },
      body: body != null ? JSON.stringify(body) : undefined,
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || j.error || `HTTP ${r.status}`);
    return j;
  },
};

const num = (v, d = 1) => (v == null || isNaN(Number(v)) ? "—" : Number(v).toFixed(d));

// 2026-11-28 — per-chart signal heading: what each chart shows, colour-coded by
// kind (air / gas / vibration / temperature).  Shown above every live chart.
const SIGNAL_META = {
  flow:        { label: "Air Flow",    color: "#0891b2" },
  gas:         { label: "Gas Flow",    color: "#1d4ed8" },
  vibration:   { label: "Vibration",   color: "#7c3aed" },
  temperature: { label: "Temperature", color: "#ea580c" },
  current:     { label: "Weld Current", color: "#d97706" },   // 2026-12-03: D535 Amps (shunt 60mV=600A)
};

// 2026-12-10 — Live view is grouped by CATEGORY (operator request): air, vibration,
// temperature, gas (then weld current).  Each section is a colour-coded heading over
// a responsive grid: it fills the screen width in LANDSCAPE (auto-fit columns) and
// shows exactly TWO charts side by side in PORTRAIT.  Order follows the operator's.
const CATS = [
  { key: "flow",        label: "Air Flow",     icon: "💨", color: "#0891b2" },
  { key: "vibration",   label: "Vibration",    icon: "📳", color: "#7c3aed" },
  { key: "temperature", label: "Temperature",  icon: "🌡️", color: "#ea580c" },
  { key: "gas",         label: "Gas Flow",     icon: "🔥", color: "#1d4ed8" },
  { key: "current",     label: "Weld Current", icon: "⚡", color: "#d97706" },
];
// Every tile is the SAME width (equal 1fr columns), filling the screen full-width.
// Column count steps up with the viewport; portrait is always exactly 2 across.
const AF_GRID_CSS = `
.af-grid{display:grid;gap:16px;grid-template-columns:repeat(2,minmax(0,1fr));align-items:stretch;}
@media (min-width:1080px){.af-grid{grid-template-columns:repeat(3,minmax(0,1fr));}}
@media (min-width:1640px){.af-grid{grid-template-columns:repeat(4,minmax(0,1fr));}}
@media (orientation:portrait){.af-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;}}
.af-board:fullscreen{background:#f1f5f9;padding:18px 22px;overflow:hidden;display:flex;flex-direction:column;}
.af-board:-webkit-full-screen{background:#f1f5f9;padding:18px 22px;overflow:hidden;display:flex;flex-direction:column;}
.af-tile:fullscreen{background:#fff;padding:20px 26px;}
.af-tile:-webkit-full-screen{background:#fff;padding:20px 26px;}
`;
// CSS fallback for the per-graph full screen.  On kiosk / embedded browsers the
// native Fullscreen API is often allowed (so the button shows) yet silently does
// nothing on click.  When that happens we fill the whole viewport with the tile
// instead, so "Full screen" always works.
const FS_OVERLAY = {
  // inset:0 (all four offsets) fills the viewport reliably even under the app's
  // html `zoom`, where 100vw/100vh would mis-size the overlay.
  position: "fixed", left: 0, top: 0, right: 0, bottom: 0, zIndex: 99999,
  borderRadius: 0, background: "#fff", padding: "20px 26px",
  boxShadow: "none", overflow: "auto",
};
// Same fallback for the whole-board (wallboard) full screen; it keeps the flex
// column layout the fit-to-screen grid needs.
const FS_BOARD_OVERLAY = {
  position: "fixed", left: 0, top: 0, right: 0, bottom: 0, zIndex: 99999,
  background: "#f1f5f9", padding: "18px 22px", overflow: "hidden",
  display: "flex", flexDirection: "column",
};
function CatSection({ cat, count, children }) {
  return (
    <div style={{ marginBottom: 26 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 9, margin: "0 0 14px",
                     paddingBottom: 9, borderBottom: `2px solid ${cat.color}26` }}>
        <span style={{ fontSize: 19, lineHeight: 1 }}>{cat.icon}</span>
        <span style={{ fontSize: 14, fontWeight: 800, letterSpacing: ".05em",
                       textTransform: "uppercase", color: cat.color }}>{cat.label}</span>
        <span style={{ fontSize: 11, fontWeight: 800, color: cat.color, opacity: .7,
                       background: `${cat.color}14`, borderRadius: 999, padding: "2px 9px" }}>{count}</span>
      </div>
      <div className="af-grid">{children}</div>
    </div>
  );
}

// 2026-12-12 — per-graph full screen (operator: "sabhi graph pr ek full screen ka option
// de de").  Each tile can expand JUST itself to full screen; in that state the card shows
// its full detail with a big filling chart (compact off, fill on).  Separate from the
// board-level Full screen button in the control row.
function useSelfFs() {
  const ref = useRef(null);
  const [nat, setNat] = useState(false);     // real OS full screen on this tile
  const [over, setOver] = useState(false);   // CSS fallback: tile fills the viewport
  useEffect(() => {
    const h = () => setNat(document.fullscreenElement === ref.current);
    document.addEventListener("fullscreenchange", h);
    document.addEventListener("webkitfullscreenchange", h);
    return () => { document.removeEventListener("fullscreenchange", h);
                   document.removeEventListener("webkitfullscreenchange", h); };
  }, []);
  useEffect(() => {
    if (!over) return;
    const esc = (e) => { if (e.key === "Escape" || e.key === "Esc") setOver(false); };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [over]);
  // The native Fullscreen API is unreliable in this embedded / zoomed shop-floor
  // browser — requestFullscreen() can resolve (or claim success) without ever
  // showing full screen, so the old "try native, then fall back" never fell back.
  // Use the reliable viewport-filling CSS overlay directly instead.
  const toggle = () => {
    if (document.fullscreenElement) {
      (document.exitFullscreen || document.webkitExitFullscreen || function () {}).call(document);
    }
    setOver((o) => !o);
  };
  const on = nat || over;
  return { ref, on, over, toggle, can: true };
}
function FsBtn({ on, toggle, can, accent = "#1d4ed8" }) {
  if (!can) return null;
  // 2026-12-15 — small ICON-ONLY button ("full screen ka logo") so it sits in the
  // card's right corner without crowding the centred heading; grows a little in
  // full screen, solid accent fill when that tile is open.
  const sz = on ? 40 : 28;
  return (
    <button onClick={toggle} title={on ? "Exit full screen" : "Full screen"} aria-label="Full screen" style={{
      flexShrink: 0, width: sz, height: sz, borderRadius: 8, cursor: "pointer", padding: 0,
      display: "inline-flex", alignItems: "center", justifyContent: "center",
      border: "1.5px solid " + (on ? accent : accent + "55"),
      background: on ? accent : accent + "14",
      color: on ? "#fff" : accent, lineHeight: 1,
      boxShadow: on ? "0 0 0 3px " + accent + "26" : "none",
    }}>
      <span style={{ fontSize: on ? 22 : 15, lineHeight: 1 }}>⛶</span>
    </button>
  );
}
// 2026-12-15 — small on-screen alert when a graph crosses its threshold.  A card
// fires a window event on the ok -> breach edge; this toaster (mounted once on the
// page) shows a small red notification for a few seconds.  z-index sits above the
// per-graph full-screen overlay so it is visible there too.
function fireAlert(title, msg) {
  try { window.dispatchEvent(new CustomEvent("af-alert", { detail: { title, msg } })); } catch (e) {}
}
function AlertToaster() {
  const [items, setItems] = useState([]);
  useEffect(() => {
    const onAlert = (e) => {
      const d = (e && e.detail) || {};
      const id = Date.now() + Math.random();
      setItems((xs) => [...xs, { id, title: d.title, msg: d.msg }].slice(-4));
      setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== id)), 6000);
    };
    window.addEventListener("af-alert", onAlert);
    return () => window.removeEventListener("af-alert", onAlert);
  }, []);
  if (!items.length) return null;
  return (
    <div style={{ position: "fixed", top: 16, right: 16, zIndex: 100000, display: "flex",
                   flexDirection: "column", gap: 8, width: 300, pointerEvents: "none" }}>
      {items.map((it) => (
        <div key={it.id} style={{ background: "#fef2f2", border: "1.5px solid #dc2626",
             borderRadius: 10, padding: "9px 12px", boxShadow: "0 8px 24px rgba(0,0,0,.16)", pointerEvents: "auto" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
            <span style={{ fontSize: 14, lineHeight: 1 }}>⚠️</span>
            <span style={{ fontSize: 12.5, fontWeight: 800, color: "#991b1b" }}>{it.title}</span>
          </div>
          {it.msg && <div style={{ fontSize: 11.5, color: "#7f1d1d", marginTop: 2 }}>{it.msg}</div>}
        </div>
      ))}
    </div>
  );
}
// Centered graph heading (title at top-centre) with the full-screen button pinned
// to the top-right corner of the card.
function GraphHeading({ title, sfs, accent, compact }) {
  // Attractive boxed heading, tinted in the graph's own accent colour; the title
  // scales with the viewport in full screen (clamp keeps it sensible everywhere).
  const titleSize = sfs.on ? "clamp(24px, 2.8vw, 50px)" : (compact ? 15 : 18);
  const pad = sfs.on ? "8px 28px" : (compact ? "4px 14px" : "5px 18px");
  const sideW = sfs.on ? 52 : 34;   // side columns reserve room so the icon never overlaps
  return (
    <div style={{ display: "grid", gridTemplateColumns: `minmax(${sideW}px,1fr) auto minmax(${sideW}px,1fr)`,
                   alignItems: "center", gap: 8, marginBottom: sfs.on ? 16 : (compact ? 8 : 12) }}>
      <span aria-hidden="true" />
      <span style={{ justifySelf: "center", maxWidth: "100%", boxSizing: "border-box",
                     background: accent + "14", border: "1.5px solid " + accent + "40", color: accent,
                     borderRadius: 10, padding: pad, fontSize: titleSize, fontWeight: 800, lineHeight: 1.15,
                     letterSpacing: ".01em", boxShadow: "0 1px 3px " + accent + "1f" }}>{title}</span>
      <span style={{ justifySelf: "end" }}>
        <FsBtn on={sfs.on} toggle={sfs.toggle} can={sfs.can} accent={accent} />
      </span>
    </div>
  );
}
// 2026-12-15 — shown in a line-driven chart (flow / gas / current / vibration /
// temperature) when the line is NOT running, in place of the empty chart.
function CycleNotStarted() {
  return (
    <div>
      <div style={{ fontSize: 15, fontWeight: 800, color: "#64748b" }}>Cycle not started yet</div>
      <div style={{ fontSize: 11.5, color: "#94a3b8", marginTop: 4 }}>Line not running — waiting for the first cycle</div>
    </div>
  );
}
// 2026-12-15 — "last updated N ago" under the status badge; seconds when recent,
// then minutes, then hours.  Returns "" when the age is unknown.
function agoText(s) {
  if (s == null || isNaN(Number(s))) return "";
  s = Math.max(0, Math.round(Number(s)));
  if (s < 60) return `last updated ${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `last updated ${m} min ago`;
  const h = Math.floor(m / 60), mm = m % 60;
  return mm ? `last updated ${h}h ${mm}m ago` : `last updated ${h}h ago`;
}

// ── Liquid-equivalent conversion (27-Nov) ─────────────────────────────────
// A CO₂/Ar shielding-gas blend is metered as GAS; this expresses that gas
// consumption as litres of LIQUID (how the gas is bought / stored).  Expansion
// ratios = gas litres (at 15 °C, 1 atm) per 1 litre of cryogenic liquid:
//   liquid CO₂ ≈ 553×, liquid Argon ≈ 842×.  Vendor datasheets vary slightly —
//   change these two numbers if the supplier's figures differ.
const LIQ_E_CO2 = 553, LIQ_E_AR = 842;
// gas litres → { total, co2, ar } litres of liquid, for a blend given by volume %.
// null when no blend is set (plain air sensor) or the input is not a number.
function gasToLiquid(gasL, co2pct, arpct) {
  const c = (Number(co2pct) || 0) / 100, a = (Number(arpct) || 0) / 100;
  const denom = c / LIQ_E_CO2 + a / LIQ_E_AR;
  if (gasL == null || isNaN(Number(gasL)) || denom <= 0) return null;
  const g = Number(gasL);
  return { total: g * denom, co2: (g * c) / LIQ_E_CO2, ar: (g * a) / LIQ_E_AR };
}
const AVG_S = 30;

// each plotted point = mean of the readings in the last AVG_S seconds, flow-on
// only (a reading at/under 0 is "off"), so the fast on/off pulse averages to the
// flow actually going through the line.
function rollingAvg(series, windowS) {
  const out = [];
  let lo = 0;
  for (let hi = 0; hi < series.length; hi++) {
    const t = series[hi].t;
    if (t == null) { out.push(series[hi].v); continue; }
    while (lo < hi && series[lo].t != null && series[lo].t < t - windowS * 1000) lo++;
    let sum = 0, n = 0, seen = false;
    for (let k = lo; k <= hi; k++) {
      const v = series[k].v;
      if (v == null) continue;
      seen = true;
      if (v <= 0.5) continue;
      sum += v; n++;
    }
    out.push(n ? sum / n : seen ? 0 : null);
  }
  return out;
}

// 2026-12-12 — operator: show each graph's running AVERAGE and run the trace RED
// wherever it goes ABOVE that average (no separate limit line).  The average is the
// mean of the on-screen values that are actually running — nulls and zeros are
// ignored so the idle gaps between cycles don't drag it down.
function onScreenAvg(values) {
  const v = (values || []).filter((x) => x != null && !isNaN(x) && x > 0);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
}
// Shared grey dashed AVERAGE reference line, drawn the same way on every chart type.
function AvgLine({ avg, dec = 1 }) {
  if (avg == null) return null;
  return (
    <ReferenceLine y={avg} stroke="#475569" strokeDasharray="5 4" strokeWidth={1.3}
                   ifOverflow="extendDomain" isFront
                   label={{ value: `avg ${num(avg, dec)}`, position: "insideBottomLeft",
                            fontSize: 9.5, fontWeight: 700, fill: "#475569" }} />
  );
}

/* ── one live chart for a sensor station ─────────────────────────────────── */
function SensorChart({ token, station, machine, band, compact: compactProp, fill: fillProp, accent = "#0891b2" }) {
  const sfs = useSelfFs();
  const compact = compactProp && !sfs.on;
  const fill = fillProp || sfs.on;
  const [g, setG] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let alive = true;
    const pull = () => api.get(`/api/weld/gas?station=${encodeURIComponent(station)}&minutes=30`, token)
      .then(r => { if (alive) { setG(r); setErr(""); } })
      .catch(e => { if (alive) setErr(String((e && e.message) || e)); });
    pull();
    const t = setInterval(pull, 3000);
    return () => { alive = false; clearInterval(t); };
  }, [token, station]);

  const unit = (g && g.unit) || "L/min";
  const toNum = (v) => (v == null || v === "" || isNaN(Number(v)) ? null : Number(v));
  const series = ((g && g.readings) || []).map(r => ({
    t: r.ts ? new Date(r.ts).getTime() : null,
    x: r.ts ? new Date(r.ts).toLocaleTimeString("en-GB", { hour12: false }) : "",
    v: toNum(r.v),
  }));
  const avg = rollingAvg(series, AVG_S);
  const lo = band && band.lo != null && band.lo !== "" ? Number(band.lo) : null;
  const hi = band && band.hi != null && band.hi !== "" ? Number(band.hi) : null;
  // running average of what's on screen; the trace runs RED above it
  const dataAvg = onScreenAvg(avg);
  const aboveAvg = (v) => v != null && dataAvg != null && v > dataAvg;
  const isOutBand = (v) => v != null && ((lo != null && v < lo) || (hi != null && v > hi));
  const flags = avg.map(aboveAvg);
  // vOut carries the value only where it's OUTSIDE the band (below lo or above
  // hi); the points next to a crossing are bridged in so the red segment joins
  // the blue line cleanly.  A second red <Line> draws just those regions.
  const data = series.map((d, i) => ({
    x: d.x, v: avg[i],
    vOut: (flags[i] || flags[i - 1] || flags[i + 1]) ? avg[i] : null,
  }));
  const latest = g ? toNum(g.latest) : null;
  const avgLatest = avg.length ? avg[avg.length - 1] : null;
  const live = g && g.age_s != null && g.age_s <= 30;
  const badge = latest == null ? "NO DATA" : live ? "LIVE" : "NO NEW DATA";
  const outOfBand = avgLatest != null && avgLatest > 0 && isOutBand(avgLatest);
  // 2026-12-15 — threshold breach: the live reading has gone ABOVE the upper
  // threshold (healthy-high).  Card turns red + a small alert fires on the edge.
  const breach = live && avgLatest != null && avgLatest > 0 && hi != null && avgLatest > hi;
  const prevBreach = useRef(false);
  useEffect(() => {
    if (breach && !prevBreach.current)
      fireAlert(`${station} · above threshold`, `${num(avgLatest, 1)} ${unit} — limit ${num(hi, 1)}`);
    prevBreach.current = breach;
  }, [breach]);

  return (
    <div ref={sfs.ref} className="af-tile" style={{
      background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14,
      borderTop: compact ? `4px solid ${accent}` : "1px solid #e2e8f0",
      padding: compact ? "12px 14px" : "18px 20px", boxShadow: "0 1px 3px rgba(0,0,0,.05)",
      height: "100%", minWidth: 0, boxSizing: "border-box",
      ...(fill ? { display: "flex", flexDirection: "column" } : {}),
      ...(breach ? { border: "1.5px solid #dc2626", borderTop: compact ? "4px solid #dc2626" : "1.5px solid #dc2626", background: "#fff5f5" } : {}),
      ...(sfs.over ? FS_OVERLAY : {}),
    }}>
      <GraphHeading title={station} sfs={sfs} accent={accent} compact={compact} />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end",
                     marginBottom: compact ? 6 : 12, flexWrap: "wrap", gap: 10 }}>
        <div>
          {!compact && machine && (
          <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>{machine}</div>)}
          {compact && machine && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 1 }}>{machine}</div>}
        </div>
        <div style={{ textAlign: "right" }}>
          <span style={{ fontSize: sfs.on ? "clamp(40px, 4.5vw, 84px)" : (compact ? 28 : 34), fontWeight: 800, fontFamily: "monospace", lineHeight: 1,
                          color: avgLatest == null ? "#94a3b8" : outOfBand ? "#dc2626" : "#1d4ed8" }}>
            {num(avgLatest, 1)}<span style={{ fontSize: sfs.on ? 26 : 15, marginLeft: 3 }}>{unit}</span>
          </span>
          <div style={{ marginTop: 4 }}>
            <span style={{
              fontSize: 10, fontWeight: 800, padding: "2px 10px", borderRadius: 999,
              background: live ? "rgba(29,78,216,.12)" : "#f1f5f9",
              color: live ? "#1d4ed8" : "#64748b",
            }}>{badge}</span>
          </div>
          {g && g.age_s != null &&
            <div style={{ fontSize: 10, color: "#94a3b8", marginTop: 3 }}>
              {live ? `updated ${Math.max(0, Math.round(g.age_s))}s ago` : agoText(g.age_s)}</div>}
          {!compact && latest != null && (
            <div style={{ fontSize: 10, color: "#94a3b8", marginTop: 4, fontFamily: "monospace" }}>
              now {num(latest, 1)} {unit}
            </div>
          )}
        </div>
      </div>
      <div style={fill ? { flex: 1, minHeight: 0 } : undefined}>
      {data.length === 0 ? (
        <div style={{ height: fill ? "100%" : (compact ? 150 : 240), display: "flex", alignItems: "center", justifyContent: "center",
                       color: "#94a3b8", fontSize: 13, textAlign: "center" }}>
          {err ? `Feed not reachable (${err}).` : ((g && !live) ? <CycleNotStarted /> : "Waiting for readings…")}
        </div>
      ) : (
        <ResponsiveContainer width="100%" height={fill ? "100%" : (compact ? 150 : 240)}>
          <LineChart data={data} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" />
            <XAxis dataKey="x" tick={{ fontSize: sfs.on ? 15 : 10, fill: "#94a3b8" }} minTickGap={24} />
            <YAxis domain={[0, (max) => Math.max(10, Math.ceil((Math.max(max || 0, hi || 0)) / 10) * 10)]}
                   tick={{ fontSize: sfs.on ? 15 : 10, fill: "#94a3b8" }} width={44} />
            {lo != null && hi != null &&
              <ReferenceArea y1={lo} y2={hi} fill="#16a34a" fillOpacity={0.12}
                             stroke="#16a34a" strokeOpacity={0.35} strokeDasharray="4 3" ifOverflow="extendDomain" />}
            {hi != null &&
              <ReferenceLine y={hi} stroke="#dc2626" strokeDasharray="6 4" strokeWidth={1.4} ifOverflow="extendDomain"
                             label={{ value: `threshold ${num(hi, 1)}`, position: "insideTopRight",
                                      fontSize: 9.5, fontWeight: 700, fill: "#dc2626" }} />}
            <Tooltip formatter={(v) => [`${num(v, 1)} ${unit}`.trim(), `${AVG_S}s average`]} />
            <Line type="monotone" dataKey="v" stroke="#1d4ed8" strokeWidth={2}
                  dot={false} isAnimationActive={false} connectNulls />
          </LineChart>
        </ResponsiveContainer>
      )}
      </div>
    </div>
  );
}

/* ── Live tab: empty state (no sensors configured at all) ────────────────── */
function LiveEmpty() {
  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14,
                   padding: 50, textAlign: "center", color: "#94a3b8" }}>
      <div style={{ fontSize: 40, marginBottom: 10 }}>💨</div>
      <div style={{ fontSize: 15, fontWeight: 700, color: "#475569" }}>No sensors yet</div>
      <div style={{ fontSize: 13, marginTop: 6 }}>Add one in the <b>PLC Sensors</b> or <b>Master</b> tab and its live chart appears here.</div>
    </div>
  );
}

/* ── Master tab ──────────────────────────────────────────────────────────── */
const BLANK = {
  id: null, station: "", machine_name: "", card_ip: "", card_port: 502, unit_id: 1,
  channel: 1, base_register: 2001, fs: 500, scale: 31.25, offset_val: -125,
  unit: "L/min", sample_s: 1, band_lo: "", band_hi: "", is_active: true,
};

function MasterTab({ token, sensors, lines, machines, onChanged }) {
  const [form, setForm] = useState(null);     // null = not editing
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  const edit = (s) => setForm({
    ...BLANK, ...s,
    fs: s.scale ? Math.round(Number(s.scale) * 16) : 500,
    band_lo: s.band_lo ?? "", band_hi: s.band_hi ?? "",
  });
  const add = () => setForm({ ...BLANK });
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const setFS = (v) => {
    const fs = Number(v);
    setForm(f => ({ ...f, fs: v, ...(isNaN(fs) ? {} : { scale: +(fs / 16).toFixed(5), offset_val: +(-fs / 4).toFixed(5) }) }));
  };

  const save = async () => {
    if (!form.station.trim()) { setMsg("Station name is required."); return; }
    if (!form.card_ip.trim()) { setMsg("Card IP is required."); return; }
    setBusy(true); setMsg("");
    try {
      const body = {
        id: form.id || undefined, signal: "sensor", weld_type: "sensor",
        station: form.station.trim(), machine_name: form.machine_name || null,
        card_ip: form.card_ip.trim(), card_port: Number(form.card_port) || 502,
        unit_id: Number(form.unit_id) || 1, channel: Number(form.channel) || 1,
        base_register: Number(form.base_register) || 2001,
        scale: Number(form.scale), offset_val: Number(form.offset_val),
        unit: form.unit || "L/min", sample_s: Number(form.sample_s) || 1,
        band_lo: form.band_lo === "" || form.band_lo == null ? null : Number(form.band_lo),
        band_hi: form.band_hi === "" || form.band_hi == null ? null : Number(form.band_hi),
        is_active: !!form.is_active,
      };
      const r = await api.send("POST", "/api/weld/master", body, token);
      if (r.ok === false) { setMsg(r.error || "Save failed."); setBusy(false); return; }
      setForm(null); onChanged();
    } catch (e) { setMsg(String((e && e.message) || e)); }
    setBusy(false);
  };

  const del = async (s) => {
    if (!window.confirm(`Delete air sensor "${s.station}"? Its live reading stops; stored history stays.`)) return;
    setBusy(true);
    try { await api.send("DELETE", `/api/weld/master/${s.id}`, null, token); onChanged(); }
    catch (e) { setMsg(String((e && e.message) || e)); }
    setBusy(false);
  };

  const TH = { textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 800,
               color: "#64748b", borderBottom: "2px solid #e2e8f0", textTransform: "uppercase", letterSpacing: ".04em" };
  const TD = { padding: "8px 10px", fontSize: 13, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };
  const INP = { padding: "8px 10px", borderRadius: 8, border: "1.5px solid #e2e8f0", fontSize: 13, width: "100%", background: "#f8fafc" };
  const Field = ({ label, hint, children }) => (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <label style={{ fontSize: 11, fontWeight: 700, color: "#64748b" }}>{label}</label>
      {children}
      {hint && <span style={{ fontSize: 10, color: "#94a3b8" }}>{hint}</span>}
    </div>
  );

  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, padding: 20 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>Air-flow sensors</div>
        {!form && <button onClick={add} style={{ padding: "8px 16px", borderRadius: 8, border: "none",
          background: "#1d4ed8", color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>+ Add sensor</button>}
      </div>

      {form ? (
        <div style={{ border: "1px solid #e2e8f0", borderRadius: 12, padding: 16, background: "#f8fafc", marginBottom: 16 }}>
          <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 12, color: "#0f172a" }}>
            {form.id ? `Edit "${form.station}"` : "New air-flow sensor"}
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 12 }}>
            <Field label="Station name *"><input style={INP} value={form.station} onChange={e => set("station", e.target.value)} placeholder="Y17-SS FI Air" /></Field>
            <Field label="Machine">
              <input style={INP} list="airflow-machines" value={form.machine_name || ""} onChange={e => set("machine_name", e.target.value)} placeholder="Final Inspection M/c" />
              <datalist id="airflow-machines">{(machines || []).map((m, i) => <option key={i} value={m.machine_name} />)}</datalist>
            </Field>
            <Field label="Card IP *"><input style={INP} value={form.card_ip} onChange={e => set("card_ip", e.target.value)} placeholder="192.168.30.177" /></Field>
            <Field label="Card port"><input style={INP} type="number" value={form.card_port} onChange={e => set("card_port", e.target.value)} /></Field>
            <Field label="Unit id"><input style={INP} type="number" value={form.unit_id} onChange={e => set("unit_id", e.target.value)} /></Field>
            <Field label="Channel (1–8)"><input style={INP} type="number" min={1} max={8} value={form.channel} onChange={e => set("channel", e.target.value)} /></Field>
            <Field label="Base register" hint="ch1 low reg (FC4)"><input style={INP} type="number" value={form.base_register} onChange={e => set("base_register", e.target.value)} /></Field>
            <Field label="Full scale (F.S.)" hint="L/min at 20 mA → sets scale & offset"><input style={INP} type="number" value={form.fs} onChange={e => setFS(e.target.value)} /></Field>
            <Field label="Scale" hint="value = mA × scale + offset"><input style={INP} type="number" step="any" value={form.scale} onChange={e => set("scale", e.target.value)} /></Field>
            <Field label="Offset"><input style={INP} type="number" step="any" value={form.offset_val} onChange={e => set("offset_val", e.target.value)} /></Field>
            <Field label="Unit"><input style={INP} value={form.unit} onChange={e => set("unit", e.target.value)} /></Field>
            <Field label="Healthy low" hint="green band lower (blank = none)"><input style={INP} type="number" step="any" value={form.band_lo} onChange={e => set("band_lo", e.target.value)} placeholder="e.g. 85" /></Field>
            <Field label="Healthy high" hint="green band upper (blank = none)"><input style={INP} type="number" step="any" value={form.band_hi} onChange={e => set("band_hi", e.target.value)} placeholder="e.g. 110" /></Field>
            <Field label="Sample (s)"><input style={INP} type="number" step="any" value={form.sample_s} onChange={e => set("sample_s", e.target.value)} /></Field>
            <Field label="Active">
              <select style={INP} value={form.is_active ? "1" : "0"} onChange={e => set("is_active", e.target.value === "1")}>
                <option value="1">Yes — reading</option><option value="0">No — paused</option>
              </select>
            </Field>
          </div>
          <div style={{ fontSize: 11, color: "#64748b", marginTop: 10 }}>
            4–20 mA sensor: L/min = (mA − 4) × F.S./16. Set <b>Full scale</b> to the sensor's analog
            F.S. (e.g. 500) and Scale / Offset fill in. The card must pass raw mA (Range Low/High = 4/20).
          </div>
          {msg && <div style={{ color: "#dc2626", fontSize: 12, marginTop: 10 }}>{msg}</div>}
          <div style={{ display: "flex", gap: 10, marginTop: 14 }}>
            <button disabled={busy} onClick={save} style={{ padding: "9px 20px", borderRadius: 8, border: "none",
              background: "#16a34a", color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer", opacity: busy ? .6 : 1 }}>
              {busy ? "Saving…" : "Save"}</button>
            <button disabled={busy} onClick={() => { setForm(null); setMsg(""); }} style={{ padding: "9px 20px", borderRadius: 8,
              border: "1.5px solid #e2e8f0", background: "#fff", color: "#475569", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>Cancel</button>
          </div>
        </div>
      ) : null}

      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }}>
          <thead><tr>
            <th style={TH}>Station</th><th style={TH}>Machine</th><th style={TH}>Card</th>
            <th style={TH}>CH</th><th style={TH}>Scale</th><th style={TH}>Offset</th>
            <th style={TH}>Unit</th><th style={TH}>Every</th><th style={TH}>Status</th><th style={TH}></th>
          </tr></thead>
          <tbody>
            {sensors.length === 0 && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={10}>No air-flow sensors configured.</td></tr>}
            {sensors.map(s => (
              <tr key={s.id}>
                <td style={{ ...TD, fontWeight: 700 }}>{s.station}</td>
                <td style={TD}>{s.machine_name || "—"}</td>
                <td style={{ ...TD, fontFamily: "monospace", fontSize: 12 }}>{s.card_ip}</td>
                <td style={TD}>{s.channel}</td>
                <td style={TD}>{s.scale}</td>
                <td style={TD}>{s.offset_val}</td>
                <td style={TD}>{s.unit || "—"}</td>
                <td style={TD}>{s.sample_s || 1}s</td>
                <td style={TD}>
                  <span style={{ fontSize: 11, fontWeight: 700, padding: "2px 9px", borderRadius: 999,
                    background: s.is_active ? "rgba(22,163,74,.12)" : "#f1f5f9", color: s.is_active ? "#16a34a" : "#64748b" }}>
                    {s.is_active ? "Reading" : "Paused"}</span>
                </td>
                <td style={{ ...TD, whiteSpace: "nowrap" }}>
                  <button onClick={() => edit(s)} style={{ marginRight: 8, padding: "5px 12px", borderRadius: 7,
                    border: "1.5px solid #e2e8f0", background: "#fff", color: "#1d4ed8", fontWeight: 700, fontSize: 12, cursor: "pointer" }}>Edit</button>
                  <button data-delete onClick={() => del(s)} style={{ padding: "5px 12px", borderRadius: 7, border: "1.5px solid #fecaca",
                    background: "#fff", color: "#dc2626", fontWeight: 700, fontSize: 12, cursor: "pointer" }}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ── Cycles tab — per-cycle air flow, by date + shift ────────────────────── */
const cardBox = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, boxShadow: "0 1px 3px rgba(0,0,0,.05)" };
const lbl = { display: "flex", flexDirection: "column", gap: 6, fontSize: 11, fontWeight: 700, color: "#64748b" };
function Stat({ label, value, color, tint, bd, ac }) {
  // `ac` = the graph's accent colour → a coloured border + faint tint that matches
  // the graph, so the small stat cards read as part of it.
  const b = bd || (ac ? ac + "66" : undefined);
  const t = tint || (ac ? ac + "0f" : undefined);
  return (
    <div style={{ ...cardBox, padding: "10px 16px", minWidth: 110,
                   ...(t ? { background: t } : {}),
                   ...(b ? { borderColor: b, borderWidth: 1.5, borderStyle: "solid" } : {}) }}>
      <div style={{ fontSize: 10, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase" }}>{label}</div>
      <div style={{ fontSize: 22, fontWeight: 800, color: color || "#0f172a", fontFamily: "monospace" }}>{value}</div>
    </div>
  );
}

function CyclesTab({ token, sensors }) {
  const [station, setStation] = useState(sensors[0]?.station || "");
  const [date, setDate] = useState("");
  const [shift, setShift] = useState("");
  const [d, setD] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  // 2026-11-18 — only the newest request may fill the table (a slow older
  // reply must not overwrite a newer date / shift), and a failed load keeps
  // the date list so a date can still be picked.
  const reqId = useRef(0);

  useEffect(() => { if (!station && sensors[0]) setStation(sensors[0].station); }, [sensors, station]);

  const load = useCallback(() => {
    if (!station) return;
    const my = ++reqId.current;
    setLoading(true);
    setErr("");
    const q = new URLSearchParams({ station });
    if (date) q.set("date", date);
    if (shift) q.set("shift", shift);
    api.get(`/api/weld/air-cycles?${q.toString()}`, token)
      .then(r => {
        if (my !== reqId.current) return;
        setD(prev => ({ ...r, dates: (r.dates && r.dates.length) ? r.dates : ((prev && prev.dates) || []) }));
        if (r.error) setErr(r.error);
        if (!date && r.date) setDate(r.date);
      })
      .catch(e => {
        if (my !== reqId.current) return;
        setD(prev => ({ rows: [], dates: (prev && prev.dates) || [] }));
        setErr(`Could not load cycles (${(e && e.message) || e}).`);
      })
      .finally(() => { if (my === reqId.current) setLoading(false); });
  }, [station, date, shift, token]);
  useEffect(() => { load(); }, [load]);

  if (!sensors.length) {
    return <div style={{ ...cardBox, padding: 50, textAlign: "center", color: "#94a3b8" }}>
      Add an air-flow sensor in the <b>Master</b> tab first.</div>;
  }

  const rows = (d && d.rows) || [];
  const unit = (d && d.unit) || "L/min";
  const dates0 = (d && d.dates) || [];
  const dates = date && !dates0.includes(date) ? [date, ...dates0] : dates0;
  const okCnt = rows.filter(r => !r.is_ng).length;
  const ngCnt = rows.length - okCnt;
  const avgAir = (() => { const v = rows.map(r => r.air_avg).filter(x => x != null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; })();

  const TH = { textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 800, color: "#64748b",
               borderBottom: "2px solid #e2e8f0", textTransform: "uppercase", whiteSpace: "nowrap" };
  const TD = { padding: "7px 10px", fontSize: 12.5, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };
  const SEL = { padding: "8px 12px", borderRadius: 8, border: "1.5px solid #e2e8f0", fontSize: 13, background: "#f8fafc" };

  return (
    <div>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 16 }}>
        {sensors.length > 1 &&
          <label style={lbl}>Sensor<select style={SEL} value={station} onChange={e => { setStation(e.target.value); setDate(""); setD(null); }}>
            {sensors.map(s => <option key={s.id} value={s.station}>{s.station}</option>)}</select></label>}
        <label style={lbl}>Date<select style={SEL} value={date} onChange={e => setDate(e.target.value)}>
          {dates.length === 0 && <option value="">—</option>}
          {dates.map(dt => <option key={dt} value={dt}>{dt}</option>)}</select></label>
        <label style={lbl}>Shift<select style={SEL} value={shift} onChange={e => setShift(e.target.value)}>
          <option value="">All</option><option value="A">A</option><option value="B">B</option></select></label>
        <button onClick={load} style={{ padding: "9px 16px", borderRadius: 8, border: "none", background: "#1d4ed8",
          color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>Refresh</button>
      </div>

      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 14 }}>
        <Stat label="Cycles" value={rows.length} />
        <Stat label="OK" value={okCnt} color="#16a34a" />
        <Stat label="NG" value={ngCnt} color={ngCnt ? "#dc2626" : "#64748b"} />
        <Stat label={`Avg air (${unit})`} value={avgAir == null ? "—" : avgAir.toFixed(1)} color="#1d4ed8" />
      </div>

      <div style={{ ...cardBox, overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 720 }}>
          <thead><tr>
            <th style={TH}>Time</th><th style={TH}>Part code</th><th style={TH}>Shift</th>
            <th style={TH}>CT (s)</th><th style={TH}>Air avg</th><th style={TH}>Air min</th>
            <th style={TH}>Air max</th><th style={TH}>OK/NG</th>
          </tr></thead>
          <tbody>
            {loading && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={8}>Loading…</td></tr>}
            {!loading && err && <tr><td style={{ ...TD, color: "#dc2626", fontWeight: 700 }} colSpan={8}>{err}</td></tr>}
            {!loading && !err && rows.length === 0 && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={8}>No cycles for this date / shift.</td></tr>}
            {!loading && rows.map((r, i) => (
              <tr key={i} style={{ background: r.is_ng ? "rgba(220,38,38,.05)" : "transparent" }}>
                <td style={{ ...TD, fontFamily: "monospace", whiteSpace: "nowrap" }}>{r.ts ? r.ts.slice(11, 19) : "—"}</td>
                <td style={{ ...TD, fontFamily: "monospace", fontSize: 11 }}>{r.part_code || "—"}</td>
                <td style={TD}>{r.shift || "—"}</td>
                <td style={TD}>{r.ct == null ? "—" : r.ct}</td>
                <td style={{ ...TD, fontWeight: 700, color: "#1d4ed8" }}>{r.air_avg == null ? "—" : r.air_avg}</td>
                <td style={TD}>{r.air_min == null ? "—" : r.air_min}</td>
                <td style={TD}>{r.air_max == null ? "—" : r.air_max}</td>
                <td style={TD}>{r.is_ng
                  ? <span style={{ color: "#dc2626", fontWeight: 800 }}>NG</span>
                  : <span style={{ color: "#16a34a", fontWeight: 700 }}>OK</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > 0 && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 8 }}>
        Air avg / min / max = flow over each cycle's window (cycle start → end). Newest first, every cycle of the selected date / shift. A date runs 08:30 → 08:30 next morning.</div>}
    </div>
  );
}

/* ── PLC-register air sensor: live flow + per-cycle + shift total ────────── */
function RegAirCard({ token, sensor, compact: compactProp, fill: fillProp }) {
  const sfs = useSelfFs();
  const compact = compactProp && !sfs.on;
  const fill = fillProp || sfs.on;
  const [d, setD] = useState(null);
  const [nowD, setNowD] = useState(null);   // 21-Nov: ~1 s reading (mes_air_flow_live)
  const [err, setErr] = useState("");
  const [zoom, setZoom] = useState(false);  // 25-Nov: seconds-scale live zoom
  const [winS, setWinS] = useState(300);    // zoom window (seconds)
  const [zPts, setZPts] = useState([]);      // server-sourced seconds-zoom series {t,v}
  const [zNow, setZNow] = useState(0);       // server clock (ms) for the zoom time axis
  // 2026-12-03 — Flow ⇄ Consumption view.  Flow = the live rate + healthy band (default).
  // Consumption (flow/gas only) = per-cycle gas litres on the shift trend, and the
  // cumulative LIQUID-equivalent used over the window on the seconds zoom.
  const [mode, setMode] = useState("flow");  // "flow" | "consume"
  const [consRows, setConsRows] = useState([]);   // /history rows for the consumption trend
  useEffect(() => {
    let alive = true;
    const pull = () => api.get(`/api/airflow/live?sensor_id=${sensor.id}`, token)
      .then(r => { if (alive) { setD(r); setErr(""); } })
      .catch(e => { if (alive) setErr(String((e && e.message) || e)); });
    const pullNow = () => api.get(`/api/airflow/now?sensor_id=${sensor.id}`, token)
      .then(r => { if (alive) setNowD(r); })
      .catch(() => { /* keep the per-cycle values */ });
    pull(); pullNow();
    const t = setInterval(pull, 5000);       // per-cycle + shift totals
    const t2 = setInterval(pullNow, 1000);   // live flow + counter, every second
    return () => { alive = false; clearInterval(t); clearInterval(t2); };
  }, [token, sensor.id]);

  // 27-Nov: the seconds-zoom chart is now fully SERVER-sourced (/api/airflow/seconds):
  // the past is FILLED with per-cycle flow and the recent part with 1-second detail,
  // all on the server's clock — so it's never empty on the left, and there are no
  // stray crossing lines from mixing browser time with server timestamps.  Polled
  // every 2.5 s while zoomed; cleared when zoom is off.
  useEffect(() => {
    if (!zoom) { setZPts([]); return; }
    let alive = true;
    const load = () => api.get(`/api/airflow/seconds?sensor_id=${sensor.id}&win=${winS}`, token)
      .then(r => {
        if (!alive || !r || !Array.isArray(r.points)) return;
        setZPts(r.points.map(p => ({ t: p.t, v: p.v == null ? null : Number(p.v) })));
        if (r.now) setZNow(r.now);
      })
      .catch(() => {});
    load();
    const iv = setInterval(load, 2500);
    return () => { alive = false; clearInterval(iv); };
  }, [zoom, winS, sensor.id, token]);

  // Consumption trend: pull this shift's per-cycle litres (cycle_l) from /history.
  const consDate = d && d.record_date, consShift = d && d.shift;
  useEffect(() => {
    if (mode !== "consume" || zoom || !consDate || !consShift) return;
    let alive = true;
    const load = () => api.get(
      `/api/airflow/history?sensor_id=${sensor.id}&date=${consDate}&shift=${encodeURIComponent(consShift)}`, token)
      .then(r => { if (alive && r && Array.isArray(r.rows)) setConsRows(r.rows); })
      .catch(() => {});
    load();
    const iv = setInterval(load, 5000);
    return () => { alive = false; clearInterval(iv); };
  }, [mode, zoom, sensor.id, token, consDate, consShift]);

  const unit = (d && d.unit) || "L/min";
  const sig = SIGNAL_META[sensor.kind] || SIGNAL_META.flow;   // chart heading
  // live = the collector's ~1 s reading is fresh; otherwise the last cycle's values
  const nowLive = !!(nowD && nowD.live && nowD.age_s != null && nowD.age_s <= 10);
  const flow = nowLive ? nowD.flow : (d ? d.flow : null);
  const live = nowLive || (d && d.age_s != null && d.age_s <= 180);   // one cycle ≈ 38 s here
  const cumulative = nowLive && nowD.cumulative_l != null ? nowD.cumulative_l : (d ? d.cumulative_l : null);
  // 25-Nov: out-of-band read (station idle / sensor fault, e.g. D7020 parks at
  // ~8180 when idle) — show IDLE, never the bogus number.
  const idle = nowLive ? !!nowD.idle : !!(d && d.flow_idle);
  // 26-Nov: a sensor with no cumulative counter (e.g. gas on D7090) hides the counter bits
  const hasCounter = !!(sensor.consume_reg && String(sensor.consume_reg).trim());
  // 26-Nov: fixed Y-axis max (L/min) when configured — gas reads ~0-20, so a 0-30
  // frame is readable without zooming (the server then plots per-cycle PEAK flow).
  const ymax = (d && d.chart_ymax != null) ? Number(d.chart_ymax)
             : (sensor.chart_ymax != null ? Number(sensor.chart_ymax) : null);
  // 2026-12-02: healthy OK band (e.g. gas weld flow 15-22).  Gas only flows while
  // welding, so the band is the welding range and the between-weld 0 is NORMAL —
  // never flagged.  The shift trend plots the per-cycle PEAK (the weld), so a red
  // point there = a cycle whose weld left the band; the live number only reddens a
  // real gas-on reading (> 0.5), never the gas-off 0.
  const lo = (d && d.band_lo != null) ? Number(d.band_lo) : (sensor.band_lo != null ? Number(sensor.band_lo) : null);
  const hi = (d && d.band_hi != null) ? Number(d.band_hi) : (sensor.band_hi != null ? Number(sensor.band_hi) : null);
  // running average of the shift trend; the trace runs RED above it
  const dataAvg = onScreenAvg(((d && d.series) || []).map(p => (p && p.v != null ? Number(p.v) : null)));
  const aboveAvg = (v) => v != null && dataAvg != null && v > dataAvg;
  const isOutBand = (v) => v != null && ((lo != null && v < lo) || (hi != null && v > hi));
  const outOfBand = !idle && flow != null && Number(flow) > 0.5 && isOutBand(Number(flow));
  // 2026-12-15 — threshold breach (live flow above the upper threshold) → red card + alert
  const breach = live && !idle && flow != null && Number(flow) > 0.5 && hi != null && Number(flow) > hi;
  const prevBreach = useRef(false);
  useEffect(() => {
    if (breach && !prevBreach.current)
      fireAlert(`${sensor.station} · above threshold`, `${num(Number(flow), 1)} ${unit} — limit ${num(hi, 1)}`);
    prevBreach.current = breach;
  }, [breach]);
  // 27-Nov: liquid-equivalent card — only when a CO₂/Ar blend is set on the sensor.
  const co2pct = Number(sensor.gas_co2_pct) || 0;
  const arpct  = Number(sensor.gas_ar_pct)  || 0;
  const liqOn  = co2pct + arpct > 0;
  const cycSoFarL = nowLive && nowD.cycle_so_far_l != null ? Number(nowD.cycle_so_far_l) : null;
  const liqCyc   = liqOn && !idle ? gasToLiquid(cycSoFarL, co2pct, arpct) : null;
  const liqLast  = liqOn && d ? gasToLiquid(d.cycle_l, co2pct, arpct) : null;
  const liqShift = liqOn && d ? gasToLiquid(d.shift_total_l, co2pct, arpct) : null;
  const sRaw = ((d && d.series) || []).map(p => ({
    x: p.ts ? new Date(p.ts).toLocaleTimeString("en-GB", { hour12: false }) : "",
    v: p.v == null ? null : Number(p.v),
  }));
  // vOut carries the value only where the per-cycle peak is OUTSIDE the band; the
  // neighbours of a crossing are bridged so the red joins the blue line cleanly.
  const sFlags = sRaw.map(p => aboveAvg(p.v));
  const series = sRaw.map((p, i) => ({
    ...p, vOut: (sFlags[i] || sFlags[i - 1] || sFlags[i + 1]) ? p.v : null,
  }));
  // 27-Nov: seconds-zoom chart — fully server-sourced (zPts from /api/airflow/seconds).
  // x is the raw epoch; the axis domain is pinned to [serverNow − window, serverNow]
  // on the SERVER clock, so the 1m…1h buttons change the span and the data lines up
  // with the axis (mixing browser time with server timestamps drew stray crossing
  // lines near the baseline).
  const zNowMs = zNow || Date.now();
  const zData = zPts
    .filter(p => p.t >= zNowMs - winS * 1000)
    .map(p => ({ x: p.t, v: p.v == null ? null : Number(p.v) }));

  // ── Consumption view (flow / gas / current) ─────────────────────────────
  const isCurrent = sensor.kind === "current";
  const consumable = sensor.kind === "flow" || sensor.kind === "gas" || isCurrent;
  const consuming = mode === "consume" && consumable;
  // Min / Max / Avg for a bursty signal (current): the close-moment read is 0
  // between welds, so the server's flow_rate-based min/avg read 0 — derive them
  // from the per-cycle PEAK trend instead (welds only, glitch-fenced).  Max keeps
  // the server's shift-wide peak when present.
  let cMin = null, cMax = null, cAvg = null;
  if (isCurrent) {
    const pk = series.map(p => p.v).filter(v => v != null && v > 0);
    const srt = [...pk].sort((a, b) => a - b);
    const med = srt.length ? srt[Math.floor(srt.length / 2)] : 0;
    const clean = pk.filter(v => v <= Math.max(med * 3, 50));
    if (clean.length) {
      cMin = Math.min(...clean);
      cAvg = clean.reduce((a, b) => a + b, 0) / clean.length;
      cMax = (d && d.shift_max != null) ? Number(d.shift_max) : Math.max(...clean);
    }
  }
  // trend: this shift's per-cycle consumption (gas litres, or A·min for current)
  const consSeries = [...consRows].reverse().map(r => ({
    x: r.ts ? new Date(r.ts).toLocaleTimeString("en-GB", { hour12: false }) : "",
    v: r.cycle_l == null ? null : Number(r.cycle_l),
  }));
  // zoom: integrate the 1-s reading over time → cumulative used.  Gas with a
  // CO₂/Ar blend is shown as LIQUID (ml); plain flow as gas litres; current as
  // amp-minutes (∫ current dt — the weld charge, ∝ energy at constant voltage).
  const consZoom = [];
  { let acc = 0, prev = null;
    for (const p of zData) {
      if (p.v != null && prev && prev.v != null) {
        const dtMin = (p.x - prev.x) / 60000;
        if (dtMin > 0 && dtMin < 1) acc += ((p.v + prev.v) / 2) * dtMin;
      }
      const liq = (liqOn && !isCurrent) ? gasToLiquid(acc, co2pct, arpct) : null;
      consZoom.push({ x: p.x, v: liq ? liq.total * 1000 : acc });
      prev = p;
    } }
  const chartData = consuming ? (zoom ? consZoom : consSeries) : (zoom ? zData : series);
  // chart framing differs in consumption mode (no fixed Y-max, no healthy band)
  const consUnit = isCurrent ? "A·min" : (zoom ? (liqOn ? "ml liq" : "L") : "L");
  const chartUnit = consuming ? consUnit : unit;
  const chartDec  = consuming ? (zoom && liqOn && !isCurrent ? 0 : 1) : 0;
  const chartYmax = consuming ? null : ymax;
  const showBand  = !consuming && lo != null && hi != null;
  const chartLabel = consuming
    ? (isCurrent ? (zoom ? "Weld charge used" : "Weld charge / cycle")
                 : (zoom ? (liqOn ? "Liquid consumption" : "Gas consumption") : "Gas consumption / cycle"))
    : sig.label;
  const chartColor = consuming ? (isCurrent ? "#b45309" : "#0891b2") : (isCurrent ? "#d97706" : "#1d4ed8");

  return (
    <div ref={sfs.ref} className="af-tile" style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14,
                   borderTop: compact ? `4px solid ${sig.color}` : "1px solid #e2e8f0",
                   padding: compact ? "12px 14px" : "18px 20px", boxShadow: "0 1px 3px rgba(0,0,0,.05)",
                   height: "100%", minWidth: 0, boxSizing: "border-box",
                   ...(fill ? { display: "flex", flexDirection: "column" } : {}),
                   ...(breach ? { border: "1.5px solid #dc2626", borderTop: compact ? "4px solid #dc2626" : "1.5px solid #dc2626", background: "#fff5f5" } : {}),
                   ...(sfs.over ? FS_OVERLAY : {}) }}>
      <GraphHeading title={sensor.station} sfs={sfs} accent={sig.color} compact={compact} />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end",
                     marginBottom: compact ? 6 : 12, flexWrap: "wrap", gap: 10 }}>
        <div>
          {!compact && sensor.machine_no && (
          <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>{sensor.machine_no}</div>)}
          {compact && sensor.machine_no && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 1 }}>{sensor.machine_no}</div>}
        </div>
        <div style={{ textAlign: "right" }}>
          <span style={{ fontSize: sfs.on ? "clamp(40px, 4.5vw, 84px)" : 34, fontWeight: 800, fontFamily: "monospace", lineHeight: 1,
                          color: idle ? "#b45309" : (flow == null ? "#94a3b8" : (outOfBand ? "#dc2626" : "#1d4ed8")) }}>
            {idle ? "IDLE" : num(flow, 0)}
            {!idle && <span style={{ fontSize: sfs.on ? 26 : 15, marginLeft: 3 }}>{unit}</span>}
          </span>
          <div style={{ marginTop: 4 }}>
            <span style={{ fontSize: 10, fontWeight: 800, padding: "2px 10px", borderRadius: 999,
                            background: idle ? "rgba(180,83,9,.12)" : (live ? "rgba(29,78,216,.12)" : "#f1f5f9"),
                            color: idle ? "#b45309" : (live ? "#1d4ed8" : "#64748b") }}>
              {idle ? "NO FLOW" : flow == null ? "NO DATA" : live ? "LIVE" : "NO NEW DATA"}</span>
            <div style={{ fontSize: 10, color: "#94a3b8", marginTop: 3 }}>
              {idle ? "station idle — flow out of range, ignored"
                    : nowLive ? `updated ${Math.max(0, Math.round(nowD.age_s))} s ago · every 1 s`
                       : (agoText((nowD && nowD.age_s != null) ? nowD.age_s : (d && d.age_s)) || (flow != null ? "flow at the last cycle" : ""))}</div>
          </div>
        </div>
      </div>
      {!compact && (<>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 14 }}>
        {isCurrent ? (<>
          <Stat label="Now (A)" value={idle ? "—" : num(flow, 0)} color="#d97706" ac={sig.color} />
          <Stat label="Min · recent (A)" value={cMin == null ? "—" : num(cMin, 0)} color="#0f766e" ac={sig.color} />
          <Stat label="Max · recent (A)" value={cMax == null ? "—" : num(cMax, 0)} color="#b45309" ac={sig.color} />
          <Stat label="Avg · recent (A)" value={cAvg == null ? "—" : num(cAvg, 0)} color="#1d4ed8" ac={sig.color} />
          <Stat label="Weld charge · last cycle (A·min)" value={d ? num(d.cycle_l, 1) : "—"} color="#0891b2" ac={sig.color} />
        </>) : (<>
          <Stat label="Current cycle so far (L)" value={idle ? "—" : (nowLive ? num(nowD.cycle_so_far_l, 1) : "—")} color="#0369a1" ac={sig.color} />
          <Stat label="Last cycle (L)" value={d ? num(d.cycle_l, 1) : "—"} color="#0f766e" ac={sig.color} />
          <Stat label={`Shift total · ${(d && d.shift) || "—"} (L)`} value={d ? num(d.shift_total_l, 0) : "—"} color="#1d4ed8" ac={sig.color} />
          {hasCounter && <Stat label="Shift consumption · counter (L)" value={d && d.counter_shift_l != null ? num(d.counter_shift_l, 0) : "—"} color="#b45309" ac={sig.color} />}
          {hasCounter && <Stat label="Total consumption · counter (L)" value={cumulative != null ? num(cumulative, 0) : "—"} color="#64748b" ac={sig.color} />}
          {liqOn && <div style={{ alignSelf: "stretch", width: 1, background: "#e2e8f0", margin: "2px 4px" }} />}
          {liqOn && <Stat label="Liquid · cycle (ml)" value={liqCyc ? num(liqCyc.total * 1000, 0) : "—"} color="#0891b2" ac={sig.color} />}
          {liqOn && <Stat label="Liquid · last cycle (ml)" value={liqLast ? num(liqLast.total * 1000, 0) : "—"} color="#0891b2" ac={sig.color} />}
          {liqOn && <Stat label={`Liquid · shift total · ${(d && d.shift) || "—"} (L)`} value={liqShift ? num(liqShift.total, 2) : "—"} color="#0891b2" ac={sig.color} />}
        </>)}
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center",
                     flexWrap: "wrap", gap: 8, marginBottom: 6 }}>
        <div>
          <div style={{ fontSize: 12.5, fontWeight: 800, color: consuming ? "#0891b2" : sig.color,
                         textTransform: "uppercase", letterSpacing: ".05em", lineHeight: 1.2 }}>{chartLabel}</div>
          <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 1 }}>
            {consuming
              ? (zoom ? `Cumulative ${liqOn ? "liquid " : ""}used · last ${winS < 60 ? winS + " s" : winS < 3600 ? (winS / 60) + " min" : (winS / 3600) + " h"}`
                      : "Per-cycle litres · this shift")
              : (zoom ? `Live · last ${winS < 60 ? winS + " s" : winS < 3600 ? (winS / 60) + " min" : (winS / 3600) + " h"} at 1 s resolution`
                      : "Shift trend")}</div>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {consumable && (
            <div style={{ display: "flex", border: "1px solid #e2e8f0", borderRadius: 999, overflow: "hidden" }}>
              {[["flow", "Flow"], ["consume", "Consumption"]].map(([m, lbl]) => (
                <button key={m} onClick={() => setMode(m)} style={{
                  fontSize: 11, fontWeight: 700, padding: "3px 11px", cursor: "pointer", border: "none",
                  background: mode === m ? (m === "consume" ? "#0891b2" : "#1d4ed8") : "#fff",
                  color: mode === m ? "#fff" : "#64748b" }}>{lbl}</button>
              ))}
            </div>
          )}
          {zoom && [60, 120, 300, 900, 3600].map(w => (
            <button key={w} onClick={() => setWinS(w)} style={{
              fontSize: 11, fontWeight: 700, padding: "3px 9px", borderRadius: 999, cursor: "pointer",
              border: "1px solid " + (winS === w ? "#1d4ed8" : "#e2e8f0"),
              background: winS === w ? "rgba(29,78,216,.10)" : "#fff",
              color: winS === w ? "#1d4ed8" : "#64748b" }}>
              {w < 60 ? w + "s" : w < 3600 ? (w / 60) + "m" : (w / 3600) + "h"}</button>
          ))}
          <button onClick={() => setZoom(z => !z)} style={{
            fontSize: 11, fontWeight: 800, padding: "4px 12px", borderRadius: 999, cursor: "pointer",
            border: "1px solid " + (zoom ? "#1d4ed8" : "#cbd5e1"),
            background: zoom ? "#1d4ed8" : "#fff", color: zoom ? "#fff" : "#334155" }}>
            {zoom ? "Seconds zoom · on" : "Zoom to seconds"}</button>
        </div>
      </div>
      </>)}
      <div style={fill ? { flex: 1, minHeight: 0 } : undefined}>
      {chartData.length < (zoom ? 2 : 1) ? (
        <div style={{ height: fill ? "100%" : (compact ? 150 : 180), display: "flex", alignItems: "center", justifyContent: "center",
                       color: "#94a3b8", fontSize: 13, textAlign: "center" }}>
          {err ? `Feed not reachable (${err}).`
               : (d && !live && !consuming) ? <CycleNotStarted />
               : zoom ? (consuming ? "Collecting live samples…" : "Collecting live samples… (1 per second)")
                      : (consuming ? "Waiting for this shift's cycles…" : "Waiting for the first cycle…")}
        </div>
      ) : (
        <ResponsiveContainer width="100%" height={fill ? "100%" : (compact ? 150 : 180)}>
          <LineChart data={chartData} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" />
            <XAxis dataKey="x" tick={{ fontSize: sfs.on ? 15 : 10, fill: "#94a3b8" }} minTickGap={zoom ? 44 : 28}
                   {...(zoom ? { type: "number", allowDataOverflow: true,
                                 domain: [zNowMs - winS * 1000, zNowMs],
                                 tickFormatter: (t) => new Date(t).toLocaleTimeString("en-GB", { hour12: false }) }
                             : {})} />
            <YAxis tick={{ fontSize: sfs.on ? 15 : 10, fill: "#94a3b8" }} width={40}
                   {...(chartYmax != null ? { domain: [0, chartYmax] }
                         : (zoom || consuming ? { domain: ["auto", "auto"] } : {}))} />
            {showBand &&
              <ReferenceArea y1={lo} y2={hi} fill="#16a34a" fillOpacity={0.12}
                             stroke="#16a34a" strokeOpacity={0.35} strokeDasharray="4 3" ifOverflow="extendDomain" />}
            {!consuming && hi != null &&
              <ReferenceLine y={hi} stroke="#dc2626" strokeDasharray="6 4" strokeWidth={1.4} ifOverflow="extendDomain"
                             label={{ value: `threshold ${num(hi, 1)}`, position: "insideTopRight",
                                      fontSize: 9.5, fontWeight: 700, fill: "#dc2626" }} />}
            <Tooltip formatter={(v) => [`${num(v, chartDec)} ${chartUnit}`, consuming ? (zoom ? "used" : "per cycle") : "flow"]}
                     labelFormatter={zoom ? (t) => new Date(t).toLocaleTimeString("en-GB", { hour12: false }) : undefined} />
            <Line type={zoom ? "linear" : "monotone"} dataKey="v" stroke={chartColor} strokeWidth={2}
                  dot={false} isAnimationActive={false} connectNulls={!zoom} />
          </LineChart>
        </ResponsiveContainer>
      )}
      </div>
    </div>
  );
}

/* ── PLC-register scalar metric (vibration / temperature …) ──────────────────
 * Same /now + /live + /seconds feed as the flow card, but a scalar signal has no
 * consumption / counter / liquid — just the live reading and its trend.  `kind`
 * drives the accent colour and the default unit.  The collector reads it exactly
 * like a flow register (flow_reg × flow_scale), so nothing changes server-side. */
const METRIC_STYLE = {
  vibration:   { accent: "#7c3aed", unit: "mm/s", label: "Vibration" },
  temperature: { accent: "#ea580c", unit: "°C",   label: "Temperature" },
  current:     { accent: "#d97706", unit: "A",    label: "Weld Current" },
};
function MetricCard({ token, sensor, compact: compactProp, fill: fillProp }) {
  const sfs = useSelfFs();
  const compact = compactProp && !sfs.on;
  const fill = fillProp || sfs.on;
  const ms = METRIC_STYLE[sensor.kind] || { accent: "#1d4ed8", unit: sensor.unit || "", label: "Signal" };
  const accent = ms.accent;
  const sig = SIGNAL_META[sensor.kind] || { label: ms.label, color: accent };   // chart heading
  const [d, setD] = useState(null);
  const [nowD, setNowD] = useState(null);   // ~1 s reading (mes_air_flow_live)
  const [err, setErr] = useState("");
  const [zoom, setZoom] = useState(false);  // seconds-scale live zoom
  const [winS, setWinS] = useState(300);
  const [zPts, setZPts] = useState([]);
  const [zNow, setZNow] = useState(0);

  useEffect(() => {
    let alive = true;
    const pull = () => api.get(`/api/airflow/live?sensor_id=${sensor.id}`, token)
      .then(r => { if (alive) { setD(r); setErr(""); } })
      .catch(e => { if (alive) setErr(String((e && e.message) || e)); });
    const pullNow = () => api.get(`/api/airflow/now?sensor_id=${sensor.id}`, token)
      .then(r => { if (alive) setNowD(r); }).catch(() => {});
    pull(); pullNow();
    const t = setInterval(pull, 5000);
    const t2 = setInterval(pullNow, 1000);
    return () => { alive = false; clearInterval(t); clearInterval(t2); };
  }, [token, sensor.id]);

  // seconds-zoom — fully server-sourced (/api/airflow/seconds), same as the flow card.
  useEffect(() => {
    if (!zoom) { setZPts([]); return; }
    let alive = true;
    const load = () => api.get(`/api/airflow/seconds?sensor_id=${sensor.id}&win=${winS}`, token)
      .then(r => {
        if (!alive || !r || !Array.isArray(r.points)) return;
        setZPts(r.points.map(p => ({ t: p.t, v: p.v == null ? null : Number(p.v) })));
        if (r.now) setZNow(r.now);
      }).catch(() => {});
    load();
    const iv = setInterval(load, 2500);
    return () => { alive = false; clearInterval(iv); };
  }, [zoom, winS, sensor.id, token]);

  const unit = sensor.unit || (d && d.unit) || ms.unit;
  const nowFresh = !!(nowD && nowD.live && nowD.age_s != null && nowD.age_s <= 10);
  const nowIdle = !!(nowD && nowD.idle);                   // station stopped: register parked out-of-band
  const nowLive = nowFresh && !nowIdle;                    // a genuine live reading
  const value = nowLive ? nowD.flow : (d ? d.flow : null); // idle / stale → last completed cycle
  const live = nowLive || (d && d.age_s != null && d.age_s <= 180);
  const ymax = (d && d.chart_ymax != null) ? Number(d.chart_ymax)
             : (sensor.chart_ymax != null ? Number(sensor.chart_ymax) : null);

  const series = ((d && d.series) || []).map(p => ({
    x: p.ts ? new Date(p.ts).toLocaleTimeString("en-GB", { hour12: false }) : "",
    v: p.v == null ? null : Number(p.v),
  }));
  // 2026-12-12 — running average of the trend; the trace runs RED above it, so
  // vibration / temperature flag an above-average reading too.
  const bandLo = (d && d.band_lo != null) ? Number(d.band_lo) : (sensor.band_lo != null ? Number(sensor.band_lo) : null);
  const bandHi = (d && d.band_hi != null) ? Number(d.band_hi) : (sensor.band_hi != null ? Number(sensor.band_hi) : null);
  const dataAvg = onScreenAvg(series.map(p => p.v));
  const aboveAvg = (v) => v != null && dataAvg != null && v > dataAvg;
  const mFlags = series.map(p => aboveAvg(p.v));
  const trend = series.map((p, i) => ({ ...p, vOut: (mFlags[i] || mFlags[i - 1] || mFlags[i + 1]) ? p.v : null }));
  // Min/Max/Avg · shift — prefer the server's current-shift, spike-filtered stats
  // (2026-11-30).  Fall back to the series with the same median*8 glitch guard so a
  // single impossible read (e.g. a one-sample vibration spike) can never show.
  const rawVals = series.map(p => p.v).filter(v => v != null);
  const sortedV = [...rawVals].sort((a, b) => a - b);
  const medV = sortedV.length ? sortedV[Math.floor(sortedV.length / 2)] : 0;
  const capV = Math.max(medV * 8, 20);
  const vals = rawVals.filter(v => v <= capV);
  const vmin = (d && d.shift_min != null) ? d.shift_min : (vals.length ? Math.min(...vals) : null);
  const vmax = (d && d.shift_max != null) ? d.shift_max : (vals.length ? Math.max(...vals) : null);
  const vavg = (d && d.shift_avg != null) ? d.shift_avg : (vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null);

  const zNowMs = zNow || Date.now();
  const zData = zPts.filter(p => p.t >= zNowMs - winS * 1000).map(p => ({ x: p.t, v: p.v == null ? null : Number(p.v) }));
  const chartData = zoom ? zData : trend;
  // live number reddens only when outside a configured healthy band (if one is set)
  const aboveLimit = !nowIdle && value != null && Number(value) > 0 &&
    ((bandLo != null && Number(value) < bandLo) || (bandHi != null && Number(value) > bandHi));
  // 2026-12-15 — threshold breach (live reading above the upper threshold) → red card + alert
  const breach = live && !nowIdle && value != null && Number(value) > 0 && bandHi != null && Number(value) > bandHi;
  const prevBreach = useRef(false);
  useEffect(() => {
    if (breach && !prevBreach.current)
      fireAlert(`${sensor.station} · above threshold`, `${num(Number(value), 1)} ${unit} — limit ${num(bandHi, 1)}`);
    prevBreach.current = breach;
  }, [breach]);

  return (
    <div ref={sfs.ref} className="af-tile" style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14,
                   borderTop: compact ? `4px solid ${sig.color}` : "1px solid #e2e8f0",
                   padding: compact ? "12px 14px" : "18px 20px", boxShadow: "0 1px 3px rgba(0,0,0,.05)",
                   height: "100%", minWidth: 0, boxSizing: "border-box",
                   ...(fill ? { display: "flex", flexDirection: "column" } : {}),
                   ...(breach ? { border: "1.5px solid #dc2626", borderTop: compact ? "4px solid #dc2626" : "1.5px solid #dc2626", background: "#fff5f5" } : {}),
                   ...(sfs.over ? FS_OVERLAY : {}) }}>
      <GraphHeading title={sensor.station} sfs={sfs} accent={sig.color} compact={compact} />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end",
                     marginBottom: compact ? 6 : 12, flexWrap: "wrap", gap: 10 }}>
        <div>
          {!compact && sensor.machine_no && (
          <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>{sensor.machine_no}</div>)}
          {compact && sensor.machine_no && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 1 }}>{sensor.machine_no}</div>}
        </div>
        <div style={{ textAlign: "right" }}>
          <span style={{ fontSize: sfs.on ? "clamp(40px, 4.5vw, 84px)" : 34, fontWeight: 800, fontFamily: "monospace", lineHeight: 1,
                          color: (value == null || nowIdle) ? "#94a3b8" : (aboveLimit ? "#dc2626" : accent) }}>
            {num(value, 1)}<span style={{ fontSize: sfs.on ? 26 : 15, marginLeft: 3 }}>{unit}</span>
          </span>
          <div style={{ marginTop: 4 }}>
            <span style={{ fontSize: 10, fontWeight: 800, padding: "2px 10px", borderRadius: 999,
                            background: nowIdle ? "rgba(180,83,9,.12)" : live ? "rgba(29,78,216,.12)" : "#f1f5f9",
                            color: nowIdle ? "#b45309" : live ? "#1d4ed8" : "#64748b" }}>
              {nowIdle ? "IDLE" : value == null ? "NO DATA" : live ? "LIVE" : "NO NEW DATA"}</span>
            <div style={{ fontSize: 10, color: "#94a3b8", marginTop: 3 }}>
              {nowIdle ? "machine stopped · last reading shown"
                       : nowLive ? `updated ${Math.max(0, Math.round(nowD.age_s))} s ago · every 1 s`
                       : (agoText((nowD && nowD.age_s != null) ? nowD.age_s : (d && d.age_s)) || (value != null ? "at the last cycle" : ""))}</div>
          </div>
        </div>
      </div>
      {!compact && (<>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 14 }}>
        <Stat label={`Now (${unit})`} value={num(value, 1)} color={accent} ac={accent} />
        <Stat label={`Min · shift (${unit})`} value={vmin == null ? "—" : num(vmin, 1)} color="#0f766e" ac={accent} />
        <Stat label={`Max · shift (${unit})`} value={vmax == null ? "—" : num(vmax, 1)} color="#b45309" ac={accent} />
        <Stat label={`Avg · shift (${unit})`} value={vavg == null ? "—" : num(vavg, 1)} color="#1d4ed8" ac={accent} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center",
                     flexWrap: "wrap", gap: 8, marginBottom: 6 }}>
        <div>
          <div style={{ fontSize: 12.5, fontWeight: 800, color: sig.color,
                         textTransform: "uppercase", letterSpacing: ".05em", lineHeight: 1.2 }}>{sig.label}</div>
          <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 1 }}>
            {zoom ? `Live · last ${winS < 60 ? winS + " s" : winS < 3600 ? (winS / 60) + " min" : (winS / 3600) + " h"} at 1 s resolution`
                  : "Shift trend"}</div>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {zoom && [60, 120, 300, 900, 3600].map(w => (
            <button key={w} onClick={() => setWinS(w)} style={{
              fontSize: 11, fontWeight: 700, padding: "3px 9px", borderRadius: 999, cursor: "pointer",
              border: "1px solid " + (winS === w ? "#1d4ed8" : "#e2e8f0"),
              background: winS === w ? "rgba(29,78,216,.10)" : "#fff",
              color: winS === w ? "#1d4ed8" : "#64748b" }}>
              {w < 60 ? w + "s" : w < 3600 ? (w / 60) + "m" : (w / 3600) + "h"}</button>
          ))}
          <button onClick={() => setZoom(z => !z)} style={{
            fontSize: 11, fontWeight: 800, padding: "4px 12px", borderRadius: 999, cursor: "pointer",
            border: "1px solid " + (zoom ? "#1d4ed8" : "#cbd5e1"),
            background: zoom ? "#1d4ed8" : "#fff", color: zoom ? "#fff" : "#334155" }}>
            {zoom ? "Seconds zoom · on" : "Zoom to seconds"}</button>
        </div>
      </div>
      </>)}
      <div style={fill ? { flex: 1, minHeight: 0 } : undefined}>
      {chartData.length < (zoom ? 2 : 1) ? (
        <div style={{ height: fill ? "100%" : (compact ? 150 : 180), display: "flex", alignItems: "center", justifyContent: "center",
                       color: "#94a3b8", fontSize: 13, textAlign: "center" }}>
          {err ? `Feed not reachable (${err}).`
               : (d && !live) ? <CycleNotStarted />
               : zoom ? "Collecting live samples… (1 per second)"
                      : "Waiting for the first cycle…"}
        </div>
      ) : (
        <ResponsiveContainer width="100%" height={fill ? "100%" : (compact ? 150 : 180)}>
          <LineChart data={chartData} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" />
            <XAxis dataKey="x" tick={{ fontSize: sfs.on ? 15 : 10, fill: "#94a3b8" }} minTickGap={zoom ? 44 : 28}
                   {...(zoom ? { type: "number", allowDataOverflow: true,
                                 domain: [zNowMs - winS * 1000, zNowMs],
                                 tickFormatter: (t) => new Date(t).toLocaleTimeString("en-GB", { hour12: false }) }
                             : {})} />
            <YAxis tick={{ fontSize: sfs.on ? 15 : 10, fill: "#94a3b8" }} width={40}
                   {...(ymax != null ? { domain: [0, ymax] }
                         : (zoom ? { domain: ["auto", "auto"] } : {}))} />
            {bandLo != null && bandHi != null &&
              <ReferenceArea y1={bandLo} y2={bandHi} fill="#16a34a" fillOpacity={0.12}
                             stroke="#16a34a" strokeOpacity={0.35} strokeDasharray="4 3" ifOverflow="extendDomain" />}
            {bandHi != null &&
              <ReferenceLine y={bandHi} stroke="#dc2626" strokeDasharray="6 4" strokeWidth={1.4} ifOverflow="extendDomain"
                             label={{ value: `threshold ${num(bandHi, 1)}`, position: "insideTopRight",
                                      fontSize: 9.5, fontWeight: 700, fill: "#dc2626" }} />}
            <Tooltip formatter={(v) => [`${num(v, 1)} ${unit}`, ms.label.toLowerCase()]}
                     labelFormatter={zoom ? (t) => new Date(t).toLocaleTimeString("en-GB", { hour12: false }) : undefined} />
            <Line type={zoom ? "linear" : "monotone"} dataKey="v" stroke={accent} strokeWidth={2}
                  dot={false} isAnimationActive={false} connectNulls={!zoom} />
          </LineChart>
        </ResponsiveContainer>
      )}
      </div>
    </div>
  );
}

/* ── Live register panel: a LINE picker on top, then each sensor's card ───────
 * The page can carry sensors from several lines; the picker filters the cards to
 * one line ("All lines" shows every line, plus the analog sensors).  A flow / gas
 * sensor renders the consumption card; a vibration / temperature sensor the scalar
 * metric card.                                                                    */
function LiveRegisterPanel({ token, regSensors, analogSensors }) {
  const lines = useMemo(() => {
    const m = new Map();
    for (const s of regSensors)
      if (s.line_id != null && !m.has(s.line_id))
        m.set(s.line_id, { line_id: s.line_id, line_code: s.line_code, line_name: s.line_name });
    return [...m.values()];
  }, [regSensors]);
  const [sel, setSel] = useState("all");   // 'all' | line_id
  useEffect(() => {
    if (sel !== "all" && !lines.some(l => String(l.line_id) === String(sel))) setSel("all");
  }, [lines, sel]);

  const shown = sel === "all" ? regSensors : regSensors.filter(s => String(s.line_id) === String(sel));
  // analog (mes_weld_master signal='sensor') air sensors carry no line, so they only
  // belong under "All lines"; they are air-flow → the "flow" category.
  const showAnalog = sel === "all";

  // Full-screen wallboard (operator: "full screen, control board jaisa — sab same, sab
  // aana chahiye"): ONE grid sized so EVERY tile fits on the screen at once, no scroll.
  // Uses the same robust full-screen helper as the per-graph button (native where the
  // browser allows it, a viewport-filling CSS overlay otherwise), so it always works.
  const bfs = useSelfFs();
  const fs = bfs.on;
  const [vp, setVp] = useState({ w: 1280, h: 720 });
  useEffect(() => {
    const measure = () => { const el = bfs.ref.current;
      setVp({ w: (el && el.clientWidth) || window.innerWidth, h: (el && el.clientHeight) || window.innerHeight }); };
    const t = setTimeout(measure, 80); measure();
    window.addEventListener("resize", measure);
    return () => { clearTimeout(t); window.removeEventListener("resize", measure); };
  }, [fs]);

  // Bucket sensors by category (air / vibration / temperature / gas / current), in the
  // operator's order.  Analog air sensors carry no line, so only under "All lines".
  const accentOf = (kind) => (CATS.find(c => c.key === kind) || CATS[0]).color;
  const catSensors = {};
  const pushS = (k, item) => { (catSensors[k] = catSensors[k] || []).push(item); };
  if (showAnalog) (analogSensors || []).forEach(s => pushS("flow", { sensor: s, kind: "flow", analog: true }));
  shown.forEach(s => {
    const kind = s.kind || "flow";
    pushS(CATS.some(c => c.key === kind) ? kind : "flow", { sensor: s, kind, analog: false });
  });
  const renderCard = (it, fill) => it.analog
    ? <SensorChart key={"a" + it.sensor.id} token={token} station={it.sensor.station}
                   machine={it.sensor.machine_name} band={{ lo: it.sensor.band_lo, hi: it.sensor.band_hi }}
                   compact fill={fill} accent={accentOf("flow")} />
    : ((it.kind === "vibration" || it.kind === "temperature")
        ? <MetricCard key={it.sensor.id} token={token} sensor={it.sensor} compact fill={fill} />
        : <RegAirCard key={it.sensor.id} token={token} sensor={it.sensor} compact fill={fill} />);
  const flatAll = CATS.flatMap(c => catSensors[c.key] || []);
  const anyCards = flatAll.length > 0;
  const nothingConfigured = regSensors.length === 0 && (analogSensors || []).length === 0;

  // pick columns×rows so all N tiles fit the screen with a landscape-ish tile shape
  const fitGrid = (n, w, h) => {
    if (n <= 1) return { cols: 1, rows: 1 };
    let best = { cols: 1, rows: n, score: Infinity };
    for (let cols = 1; cols <= n; cols++) {
      const rows = Math.ceil(n / cols);
      const ratio = (w / cols) / (h / rows);
      const score = Math.abs(Math.log(ratio / 1.6));
      if (score < best.score) best = { cols, rows, score };
    }
    return best;
  };
  const fit = fitGrid(flatAll.length, vp.w, vp.h);

  const Pill = ({ k, label }) => (
    <button onClick={() => setSel(k)} style={{
      fontSize: 12, fontWeight: 800, padding: "7px 15px", borderRadius: 8, cursor: "pointer",
      border: "1px solid " + (String(sel) === String(k) ? "#1d4ed8" : "#e2e8f0"),
      background: String(sel) === String(k) ? "#eff6ff" : "#fff",
      color: String(sel) === String(k) ? "#1d4ed8" : "#475569", whiteSpace: "nowrap",
      boxShadow: String(sel) === String(k) ? "0 0 0 3px rgba(37,99,235,.12)" : "0 1px 2px rgba(0,0,0,.04)",
    }}>{label}</button>
  );

  return (
    <div ref={bfs.ref} className="af-board" style={bfs.over ? FS_BOARD_OVERLAY : undefined}>
      <style>{AF_GRID_CSS}</style>
      {!nothingConfigured && (
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 16 }}>
          {lines.length > 0 && <>
            <span style={{ fontSize: 12, fontWeight: 700, color: "#64748b", marginRight: 2 }}>Line</span>
            <Pill k="all" label="All lines" />
            {lines.map(l => <Pill key={l.line_id} k={l.line_id}
              label={(l.line_code || ("Line " + l.line_id)) + (l.line_name ? " · " + l.line_name : "")} />)}
          </>}
          <button onClick={bfs.toggle} title={fs ? "Exit full screen" : "Full screen"} aria-label="Full screen" style={{
            marginLeft: "auto", display: "inline-flex", alignItems: "center", gap: 7,
            fontSize: 12.5, fontWeight: 800, padding: "8px 16px", borderRadius: 8, cursor: "pointer",
            border: "1.5px solid #1d4ed8",
            background: fs ? "#1d4ed8" : "#eff6ff", color: fs ? "#fff" : "#1d4ed8",
            boxShadow: fs ? "0 0 0 3px rgba(37,99,235,.18)" : "0 1px 2px rgba(0,0,0,.06)",
          }}><span style={{ fontSize: 15, lineHeight: 1 }}>⛶</span>{fs ? "Exit full screen" : "Full screen"}</button>
        </div>
      )}
      {!anyCards && (nothingConfigured
        ? <LiveEmpty />
        : <div style={{ ...cardBox, padding: 40, textAlign: "center", color: "#94a3b8" }}>No sensors on this line.</div>)}
      {anyCards && (fs
        ? <div style={{ flex: 1, minHeight: 0, display: "grid", gap: 12,
                        gridTemplateColumns: `repeat(${fit.cols}, minmax(0,1fr))`,
                        gridTemplateRows: `repeat(${fit.rows}, minmax(0,1fr))` }}>
            {flatAll.map(it => renderCard(it, true))}
          </div>
        : CATS.map(cat => (catSensors[cat.key] || []).length
            ? <CatSection key={cat.key} cat={cat} count={catSensors[cat.key].length}>
                {catSensors[cat.key].map(it => renderCard(it, false))}
              </CatSection>
            : null))}
    </div>
  );
}

/* ── Consumption tab: per-cycle + per-shift totals, by date ──────────────── */
function ConsumptionTab({ token, sensors }) {
  const [lineId, setLineId] = useState(sensors[0]?.line_id ?? null);
  const [sid, setSid] = useState(sensors[0]?.id || null);
  const [date, setDate] = useState("");
  const [shift, setShift] = useState("");
  const [d, setD] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const reqId = useRef(0);

  // distinct lines among the added sensors (step 1 — pick a line)
  const lines = useMemo(() => {
    const m = new Map();
    for (const s of sensors)
      if (s.line_id != null && !m.has(s.line_id))
        m.set(s.line_id, { line_id: s.line_id, line_code: s.line_code, line_name: s.line_name });
    return [...m.values()];
  }, [sensors]);
  // sensors on the chosen line (step 2 — pick the sensor, if more than one)
  const lineSensors = useMemo(
    () => sensors.filter(s => String(s.line_id) === String(lineId)), [sensors, lineId]);

  // default / repair the line when the sensor list changes
  useEffect(() => {
    if (!sensors.length) return;
    if (!sensors.some(s => String(s.line_id) === String(lineId)))
      setLineId(sensors[0].line_id ?? null);
  }, [sensors, lineId]);
  // keep the selected sensor inside the chosen line
  useEffect(() => {
    if (!lineSensors.length) return;
    if (!lineSensors.some(s => String(s.id) === String(sid))) {
      setSid(lineSensors[0].id); setDate(""); setD(null);
    }
  }, [lineSensors, sid]);

  const load = useCallback(() => {
    if (!sid) return;
    const my = ++reqId.current; setLoading(true); setErr("");
    const q = new URLSearchParams({ sensor_id: sid });
    if (date) q.set("date", date);
    if (shift) q.set("shift", shift);
    api.get(`/api/airflow/history?${q.toString()}`, token)
      .then(r => { if (my !== reqId.current) return; setD(r); if (!date && r.date) setDate(r.date); })
      .catch(e => { if (my !== reqId.current) return; setErr(String((e && e.message) || e)); setD({ rows: [], totals: [], dates: [] }); })
      .finally(() => { if (my === reqId.current) setLoading(false); });
  }, [sid, date, shift, token]);
  useEffect(() => { load(); }, [load]);

  if (!sensors.length) {
    return <div style={{ ...cardBox, padding: 50, textAlign: "center", color: "#94a3b8" }}>
      No PLC-register air sensor configured.</div>;
  }

  const rows = (d && d.rows) || [];
  const totals = (d && d.totals) || [];
  const dates0 = (d && d.dates) || [];
  const dates = date && !dates0.includes(date) ? [date, ...dates0] : dates0;
  const unit = (d && d.unit) || "L/min";

  const TH = { textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 800, color: "#64748b",
               borderBottom: "2px solid #e2e8f0", textTransform: "uppercase", whiteSpace: "nowrap" };
  const TD = { padding: "7px 10px", fontSize: 12.5, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };
  const SEL = { padding: "8px 12px", borderRadius: 8, border: "1.5px solid #e2e8f0", fontSize: 13, background: "#f8fafc" };

  return (
    <div>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 16 }}>
        {lines.length > 0 &&
          <label style={lbl}>Line<select style={SEL} value={lineId ?? ""} onChange={e => { setLineId(Number(e.target.value)); setDate(""); setD(null); }}>
            {lines.map(l => <option key={l.line_id} value={l.line_id}>{l.line_code || ("Line " + l.line_id)}{l.line_name ? ` — ${l.line_name}` : ""}</option>)}</select></label>}
        {lineSensors.length > 1 &&
          <label style={lbl}>Sensor<select style={SEL} value={sid || ""} onChange={e => { setSid(Number(e.target.value)); setDate(""); setD(null); }}>
            {lineSensors.map(s => <option key={s.id} value={s.id}>{s.station}</option>)}</select></label>}
        {lineSensors.length === 1 &&
          <label style={lbl}>Sensor<div style={{ ...SEL, fontWeight: 700, color: "#0f172a", background: "#fff" }}>{lineSensors[0].station}</div></label>}
        <label style={lbl}>Date<select style={SEL} value={date} onChange={e => setDate(e.target.value)}>
          {dates.length === 0 && <option value="">—</option>}
          {dates.map(dt => <option key={dt} value={dt}>{dt}</option>)}</select></label>
        <label style={lbl}>Shift<select style={SEL} value={shift} onChange={e => setShift(e.target.value)}>
          <option value="">All</option><option value="A">A</option><option value="B">B</option>
          <option value="NONPROD">Non-production</option></select></label>
        <button onClick={load} style={{ padding: "9px 16px", borderRadius: 8, border: "none", background: "#1d4ed8",
          color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>Refresh</button>
      </div>

      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 14 }}>
        {totals.length === 0 && <Stat label="Total (L)" value="—" />}
        {totals.flatMap(t => ([
          <Stat key={t.shift + "f"} label={`${t.shift} total (L) · ${t.cycles} cyc`} value={num(t.total_l, 0)} color="#1d4ed8" />,
          <Stat key={t.shift + "c"} label={`${t.shift} · consumption · counter (L)`} value={num(t.counter_total_l, 0)} color="#b45309" />,
        ]))}
      </div>

      <div style={{ ...cardBox, overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 680 }}>
          <thead><tr>
            <th style={TH}>Time</th><th style={TH}>Shift</th><th style={TH}>Cycle #</th>
            <th style={TH}>Flow ({unit})</th><th style={TH}>This cycle (L)</th><th style={TH}>Counter (L)</th>
          </tr></thead>
          <tbody>
            {loading && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={6}>Loading…</td></tr>}
            {!loading && err && <tr><td style={{ ...TD, color: "#dc2626", fontWeight: 700 }} colSpan={6}>{err}</td></tr>}
            {!loading && !err && rows.length === 0 && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={6}>No readings for this date / shift yet.</td></tr>}
            {!loading && rows.map((r, i) => (
              <tr key={i}>
                <td style={{ ...TD, fontFamily: "monospace", whiteSpace: "nowrap" }}>{r.ts ? r.ts.slice(11, 19) : "—"}</td>
                <td style={TD}>{r.shift || "—"}</td>
                <td style={TD}>{r.cycle_seq ?? "—"}</td>
                <td style={{ ...TD, color: "#1d4ed8", fontWeight: 700 }}>{r.flow == null ? "—" : num(r.flow, 0)}</td>
                <td style={{ ...TD, fontWeight: 700, color: "#0f766e" }}>{r.cycle_l == null ? "—" : num(r.cycle_l, 0)}</td>
                <td style={{ ...TD, fontFamily: "monospace", color: "#64748b" }}>{r.cumulative_l == null ? "—" : num(r.cumulative_l, 0)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > 0 && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 8 }}>
        One row per cycle. "This cycle (L)" = flow integrated over that cycle (finer than the counter); shift totals sum them. "Counter (L)" is the consumption from the D7015 counter (×50 L per step). Newest first. A date runs 08:30 → 08:30 next morning.</div>}
    </div>
  );
}


/* ── Idle air / leak tab (2026-12-02) ──────────────────────────────────────────
 * Operator: "real air hai, leakage hai — sahi se formatted aur structured".
 * Air the machine uses while it is STOPPED (no cycle for 2 min) = leakage.
 * Data: /api/airflow/idle — per production day (08:30 → 08:30), an hourly series
 * and the state now.  The limit (L/min) is set here by an admin.                */
const IDLE_STATUS = {
  above:   { text: "Above limit",  color: "#b91c1c", tint: "#fef2f2", bd: "#fecaca" },
  ok:      { text: "Within limit", color: "#15803d", tint: "#f0fdf4", bd: "#bbf7d0" },
  no_data: { text: "Not enough stopped time", color: "#64748b", tint: "#f8fafc", bd: "#e2e8f0" },
};
function IdleTab({ token, sensors, isAdmin }) {
  const air = useMemo(() => sensors.filter(s => (s.kind || "flow") === "flow"), [sensors]);
  const [sid, setSid] = useState(null);
  const [days, setDays] = useState(7);
  const [d, setD] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [lim, setLim] = useState("");
  const [msg, setMsg] = useState("");
  const reqId = useRef(0);
  useEffect(() => { if (air.length && !air.some(s => s.id === sid)) setSid(air[0].id); }, [air, sid]);
  const load = useCallback(() => {
    if (!sid) return;
    const my = ++reqId.current; setLoading(true); setErr("");
    api.get(`/api/airflow/idle?sensor_id=${sid}&days=${days}`, token)
      .then(r => { if (my !== reqId.current) return; setD(r); if (r && r.limit_lpm != null) setLim(String(r.limit_lpm)); })
      .catch(e => { if (my !== reqId.current) return; setErr(String((e && e.message) || e)); })
      .finally(() => { if (my === reqId.current) setLoading(false); });
  }, [sid, days, token]);
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, [load]);
  const saveLimit = () => {
    setMsg("");
    api.send("POST", "/api/airflow/idle/limit", { sensor_id: sid, limit_lpm: Number(lim) }, token)
      .then(() => { setMsg("Limit saved"); load(); })
      .catch(e => setMsg(String((e && e.message) || e)));
  };

  if (!air.length) return <div style={{ ...cardBox, padding: 50, textAlign: "center", color: "#94a3b8" }}>No PLC-register air sensor configured.</div>;
  const SEL = { padding: "8px 12px", borderRadius: 8, border: "1.5px solid #e2e8f0", fontSize: 13, background: "#f8fafc" };
  const TH = { textAlign: "right", padding: "8px 10px", fontSize: 11, fontWeight: 800, color: "#64748b", borderBottom: "2px solid #e2e8f0", whiteSpace: "nowrap", background: "#f8fafc" };
  const TD = { textAlign: "right", padding: "7px 10px", fontSize: 12.5, borderBottom: "1px solid #f1f5f9", color: "#0f172a", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" };
  const L = { textAlign: "left" };
  const ready = d && d.ready;
  const sm = (ready && d.summary) || {};
  const nw = (ready && d.now) || {};
  const st = IDLE_STATUS[sm.status] || IDLE_STATUS.no_data;
  const unit = (ready && d.sensor && d.sensor.unit) || "L/min";
  const hours = ((ready && d.hours) || []).map(h => ({ ...h, label: fmtDateTime(h.t).slice(0, 5) + " " + fmtDateTime(h.t).slice(11) }));
  const limit = ready ? d.limit_lpm : null;

  return (
    <div>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 14 }}>
        <label style={lbl}>Sensor<select style={SEL} value={sid || ""} onChange={e => setSid(Number(e.target.value))}>
          {air.map(s => <option key={s.id} value={s.id}>{s.station}</option>)}</select></label>
        <label style={lbl}>Period<select style={SEL} value={days} onChange={e => setDays(Number(e.target.value))}>
          <option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select></label>
        <button onClick={load} style={{ padding: "9px 16px", borderRadius: 8, border: "none", background: "#1d4ed8", color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>Refresh</button>
        {loading && <span style={{ fontSize: 12, color: "#94a3b8" }}>Loading…</span>}
      </div>
      {err && <div style={{ ...cardBox, padding: 14, color: "#b91c1c", fontWeight: 700, marginBottom: 12 }}>{err}</div>}
      {d && !d.ready && <div style={{ ...cardBox, padding: 14, color: "#64748b", marginBottom: 12 }}>Idle-air recording is not set up on the server yet.</div>}

      {ready && sm.status === "above" && (
        <div style={{ ...cardBox, padding: "12px 16px", marginBottom: 14, background: "#fef2f2", borderColor: "#fecaca", color: "#7f1d1d", fontSize: 13.5 }}>
          <b>Air leak:</b> {num(sm.flow_median, 1)} {unit} flows while the machine is stopped (limit {num(limit, 1)} {unit}) — about <b>{num(sm.leak_day_m3, 1)} m³ a day</b>.
        </div>)}

      {ready && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 10, marginBottom: 14 }}>
          <Stat label="Machine now" value={nw.running ? "Running" : "Stopped"} color={nw.running ? "#15803d" : "#0f172a"} />
          <Stat label={`Flow now (${unit})`} value={num(nw.flow, 1)} />
          <Stat label={`Flow when stopped (${unit})`} value={num(sm.flow_median, 1)} color={st.color} tint={st.tint} bd={st.bd} />
          <Stat label="Air lost while stopped (m³)" value={num(sm.lost_m3, 1)} />
          <Stat label="Leak per day at this rate (m³)" value={num(sm.leak_day_m3, 1)} />
          <Stat label={`Limit (${unit}) · ${st.text}`} value={num(limit, 1)} color={st.color} />
        </div>)}

      {ready && (
        <div style={{ ...cardBox, overflowX: "auto", marginBottom: 14 }}>
          <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }}>
            <thead><tr>
              <th style={{ ...TH, ...L }}>Date</th><th style={TH}>Recorded (h)</th><th style={TH}>Stopped (h)</th>
              <th style={TH}>Flow when stopped ({unit})</th><th style={TH}>Range ({unit})</th>
              <th style={TH}>Air lost while stopped (m³)</th><th style={TH}>Leak per day at this rate (m³)</th><th style={{ ...TH, ...L }}>Status</th>
            </tr></thead>
            <tbody>
              {d.rows.length === 0 && <tr><td style={{ ...TD, ...L, color: "#94a3b8" }} colSpan={8}>No readings in this period yet.</td></tr>}
              {d.rows.map(r => { const rs = IDLE_STATUS[r.status] || IDLE_STATUS.no_data; return (
                <tr key={r.date}>
                  <td style={{ ...TD, ...L, fontWeight: 700 }}>{fmtDate(r.date)}</td>
                  <td style={TD}>{num(r.data_h, 1)}</td>
                  <td style={TD}>{num(r.stopped_h, 1)}</td>
                  <td style={{ ...TD, fontWeight: 700, color: rs.color }}>{num(r.flow_median, 1)}</td>
                  <td style={{ ...TD, color: "#64748b" }}>{r.flow_p10 == null ? "—" : `${num(r.flow_p10, 1)} – ${num(r.flow_p90, 1)}`}</td>
                  <td style={TD}>{num(r.lost_m3, 2)}</td>
                  <td style={TD}>{num(r.leak_day_m3, 1)}</td>
                  <td style={{ ...TD, ...L }}><span style={{ padding: "2px 9px", borderRadius: 999, fontSize: 11.5, fontWeight: 700, color: rs.color, background: rs.tint, border: `1px solid ${rs.bd}` }}>{rs.text}</span></td>
                </tr>); })}
            </tbody>
          </table>
        </div>)}

      {ready && (
        <div style={{ ...cardBox, padding: "14px 16px", marginBottom: 14 }}>
          <div style={{ fontSize: 13, fontWeight: 800, color: "#0f172a", marginBottom: 8 }}>Flow when stopped — hourly ({unit})</div>
          {hours.length === 0
            ? <div style={{ color: "#94a3b8", fontSize: 13, padding: "20px 0" }}>No stopped hours recorded yet.</div>
            : <ResponsiveContainer width="100%" height={240}>
                <LineChart data={hours} margin={{ top: 6, right: 24, left: 0, bottom: 0 }}>
                  <CartesianGrid stroke="#f1f5f9" />
                  <XAxis dataKey="label" tick={{ fontSize: 10.5, fill: "#64748b" }} minTickGap={40} />
                  <YAxis tick={{ fontSize: 11, fill: "#64748b" }} width={44} domain={[0, (max) => Math.max(Math.ceil(max * 1.2), Math.ceil((limit || 0) * 1.3))]} />
                  <Tooltip formatter={(v) => [`${num(v, 1)} ${unit}`, "Flow when stopped"]} labelStyle={{ fontWeight: 700 }} />
                  {limit != null && <ReferenceLine y={limit} stroke="#b91c1c" strokeDasharray="5 4" label={{ value: `Limit ${num(limit, 1)}`, position: "insideTopRight", fill: "#b91c1c", fontSize: 11 }} />}
                  <Line type="monotone" dataKey="flow" stroke="#0891b2" strokeWidth={2} dot={{ r: 2.5 }} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>}
        </div>)}

      {ready && (
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", fontSize: 12, color: "#64748b" }}>
          <span>Stopped = no machine cycle for 2 min or more. Days run 08:30 → 08:30.{d.since ? ` Recording since ${fmtDateTime(d.since)}.` : ""}</span>
          {isAdmin && <span style={{ marginLeft: "auto", display: "flex", gap: 6, alignItems: "center" }}>
            Limit ({unit})
            <input value={lim} onChange={e => setLim(e.target.value)} inputMode="decimal"
              style={{ width: 70, padding: "5px 8px", borderRadius: 7, border: "1.5px solid #e2e8f0", fontSize: 13 }} />
            <button onClick={saveLimit} style={{ padding: "6px 12px", borderRadius: 7, border: "none", background: "#1d4ed8", color: "#fff", fontWeight: 700, fontSize: 12.5, cursor: "pointer" }}>Save</button>
            {msg && <span style={{ color: msg === "Limit saved" ? "#15803d" : "#b91c1c", fontWeight: 700 }}>{msg}</span>}
          </span>}
        </div>)}
    </div>
  );
}

/* ── PLC Sensors tab — add / edit / delete PLC-register air/gas sensors ──────
 * Self-service (2026-11-27): pick a LINE → pick the PLC on that line the sensor
 * is wired into → type the flow register/bit → give the graph a title.  A saved
 * sensor's live card + consumption show automatically, and the line's collector
 * starts reading it within ~1 min (hot reload) — no restart needed.            */
const REG_BLANK = {
  id: null, line_id: "", sub_plc_id: "", machine_no: "", kind: "flow",
  station: "", flow_reg: "", consume_reg: "", consume_scale: 50,
  flow_scale: 1, unit: "L/min", chart_ymax: "", flow_max_valid: 600, enabled: true,
  gas_co2_pct: "", gas_ar_pct: "", band_lo: "", band_hi: "",
};
// default unit + idle ceiling per signal kind (ceiling high for scalar signals so a
// real vibration / temperature reading is never mistaken for an idle "out of range").
const KIND_DEFAULTS = {
  flow:        { unit: "L/min", flow_max_valid: 600 },
  gas:         { unit: "L/min", flow_max_valid: 600 },
  vibration:   { unit: "mm/s",  flow_max_valid: 200 },   // parks ~4090 when stopped → idle
  temperature: { unit: "°C",    flow_max_valid: 600 },   // parks 0/~8191 when stopped → idle
  current:     { unit: "A",     flow_max_valid: 650 },   // D535 = PLC Amps (0..600), reject glitch > 650
};

function RegSensorTab({ token, isAdmin, sensors, onChanged }) {
  const [lines, setLines] = useState([]);
  const [plcs, setPlcs] = useState([]);
  const [form, setForm] = useState(null);     // null = not editing
  const [adv, setAdv] = useState(false);       // show advanced fields
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  useEffect(() => {
    api.get("/api/airflow/lines", token).then(r => setLines(r.rows || [])).catch(() => {});
  }, [token]);

  // load the PLCs for the form's line whenever it changes
  useEffect(() => {
    if (!form || !form.line_id) { setPlcs([]); return; }
    let alive = true;
    api.get(`/api/airflow/plcs?line_id=${form.line_id}`, token)
      .then(r => { if (alive) setPlcs(r.rows || []); })
      .catch(() => { if (alive) setPlcs([]); });
    return () => { alive = false; };
  }, [token, form && form.line_id]);

  const add = () => { setMsg(""); setAdv(false); setForm({ ...REG_BLANK }); };
  const edit = (s) => {
    setMsg(""); setAdv(!!(s.consume_reg || s.chart_ymax != null || (s.flow_scale && Number(s.flow_scale) !== 1)
                          || s.gas_co2_pct != null || s.gas_ar_pct != null
                          || s.band_lo != null || s.band_hi != null));
    setForm({
      ...REG_BLANK, ...s,
      kind: s.kind || "flow",
      line_id: s.line_id ?? "", sub_plc_id: s.sub_plc_id ?? "",
      consume_reg: s.consume_reg || "",
      chart_ymax: s.chart_ymax == null ? "" : s.chart_ymax,
      flow_max_valid: s.flow_max_valid == null ? 600 : s.flow_max_valid,
      gas_co2_pct: s.gas_co2_pct == null ? "" : s.gas_co2_pct,
      gas_ar_pct: s.gas_ar_pct == null ? "" : s.gas_ar_pct,
      band_lo: s.band_lo == null ? "" : s.band_lo,
      band_hi: s.band_hi == null ? "" : s.band_hi,
      enabled: s.enabled !== false,
    });
  };
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  // changing the signal type pre-fills a sensible unit + idle ceiling (kept if the
  // user had already typed a custom unit for this kind).
  const pickKind = (v) => setForm(f => {
    const dft = KIND_DEFAULTS[v] || {};
    const hadDefaultUnit = !f.unit || Object.values(KIND_DEFAULTS).some(k => k.unit === f.unit);
    return { ...f, kind: v,
             unit: hadDefaultUnit && dft.unit ? dft.unit : f.unit,
             flow_max_valid: dft.flow_max_valid ?? f.flow_max_valid };
  });
  const pickLine = (v) => setForm(f => ({ ...f, line_id: v, sub_plc_id: "", machine_no: "" }));
  const pickPlc = (v) => {
    const p = plcs.find(x => String(x.id) === String(v));
    setForm(f => ({ ...f, sub_plc_id: v, machine_no: p ? (p.machine_no || "") : f.machine_no }));
  };

  const save = async () => {
    if (!form.line_id) { setMsg("Choose a line."); return; }
    if (!form.sub_plc_id) { setMsg("Choose the PLC the sensor is wired into."); return; }
    if (!String(form.flow_reg).trim()) { setMsg("Enter the flow register / bit (e.g. D7090)."); return; }
    if (!String(form.station).trim()) { setMsg("Enter a title for the graph."); return; }
    setBusy(true); setMsg("");
    try {
      const body = {
        id: form.id || undefined,
        line_id: Number(form.line_id),
        sub_plc_id: Number(form.sub_plc_id),
        machine_no: form.machine_no || null,
        kind: form.kind || "flow",
        station: String(form.station).trim(),
        flow_reg: String(form.flow_reg).trim(),
        consume_reg: String(form.consume_reg || "").trim(),
        consume_scale: Number(form.consume_scale) || 50,
        flow_scale: Number(form.flow_scale) || 1,
        unit: (form.unit || "L/min").trim(),
        chart_ymax: form.chart_ymax === "" || form.chart_ymax == null ? null : Number(form.chart_ymax),
        flow_max_valid: Number(form.flow_max_valid) || 600,
        gas_co2_pct: form.gas_co2_pct === "" || form.gas_co2_pct == null ? null : Number(form.gas_co2_pct),
        gas_ar_pct: form.gas_ar_pct === "" || form.gas_ar_pct == null ? null : Number(form.gas_ar_pct),
        band_lo: form.band_lo === "" || form.band_lo == null ? null : Number(form.band_lo),
        band_hi: form.band_hi === "" || form.band_hi == null ? null : Number(form.band_hi),
        enabled: !!form.enabled,
      };
      await api.send("POST", "/api/airflow/sensors", body, token);
      setForm(null); onChanged();
    } catch (e) { setMsg(String((e && e.message) || e)); }
    setBusy(false);
  };

  const del = async (s) => {
    if (!window.confirm(`Delete sensor "${s.station}"? Its live card stops; stored history stays.`)) return;
    setBusy(true); setMsg("");
    try { await api.send("DELETE", `/api/airflow/sensors/${s.id}`, null, token); onChanged(); }
    catch (e) { const m = String((e && e.message) || e); if (!/Delete cancelled/.test(m)) setMsg("Delete failed: " + m); }
    setBusy(false);
  };

  const TH = { textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 800,
               color: "#64748b", borderBottom: "2px solid #e2e8f0", textTransform: "uppercase", letterSpacing: ".04em" };
  const TD = { padding: "8px 10px", fontSize: 13, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };
  const INP = { padding: "8px 10px", borderRadius: 8, border: "1.5px solid #e2e8f0", fontSize: 13, width: "100%", background: "#f8fafc", boxSizing: "border-box" };
  const Field = ({ label, hint, children }) => (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <label style={{ fontSize: 11, fontWeight: 700, color: "#64748b" }}>{label}</label>
      {children}
      {hint && <span style={{ fontSize: 10, color: "#94a3b8" }}>{hint}</span>}
    </div>
  );

  const lineName = (id) => { const l = lines.find(x => x.id === id); return l ? `${l.line_code} — ${l.line_name}` : (id ?? "—"); };
  const selPlc = plcs.find(p => String(p.id) === String(form && form.sub_plc_id));

  return (
    <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14, padding: 20 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
        <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>PLC-register air / gas sensors</div>
        {isAdmin && !form && <button onClick={add} style={{ padding: "8px 16px", borderRadius: 8, border: "none",
          background: "#1d4ed8", color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>+ Add sensor</button>}
      </div>
      <div style={{ fontSize: 12, color: "#94a3b8", marginBottom: 14 }}>
        Flow meters wired straight into a sub-machine PLC (a flow register such as D7020 / D7090). Each one gets a
        live card and a per-cycle consumption breakdown. {isAdmin
          ? "Add one below — it starts reading within about a minute, no collector restart needed."
          : "Only an admin can add or edit these."}
      </div>

      {form ? (
        <div style={{ border: "1px solid #e2e8f0", borderRadius: 12, padding: 16, background: "#f8fafc", marginBottom: 16 }}>
          <div style={{ fontSize: 13, fontWeight: 800, marginBottom: 12, color: "#0f172a" }}>
            {form.id ? `Edit "${form.station}"` : "New PLC-register sensor"}
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 12 }}>
            <Field label="1 · Line *" hint="which line the sensor is on">
              <select style={INP} value={form.line_id} onChange={e => pickLine(e.target.value)}>
                <option value="">Choose a line…</option>
                {lines.map(l => <option key={l.id} value={l.id}>{l.line_code} — {l.line_name}</option>)}
              </select>
            </Field>
            <Field label="2 · PLC *" hint={selPlc ? `${selPlc.plc_ip || "no IP"}${selPlc.plc_port ? ":" + selPlc.plc_port : ""}` : "the PLC the sensor is wired into"}>
              <select style={INP} value={form.sub_plc_id} onChange={e => pickPlc(e.target.value)} disabled={!form.line_id}>
                <option value="">{form.line_id ? "Choose a PLC…" : "Pick a line first"}</option>
                {plcs.map(p => (
                  <option key={p.id} value={p.id}>
                    {p.machine_name || p.machine_no || ("PLC " + p.id)}{p.plc_ip ? ` · ${p.plc_ip}` : ""}
                    {p.is_sub ? "" : " · MAIN"}{p.sensor_count ? ` · ${p.sensor_count} sensor${p.sensor_count > 1 ? "s" : ""}` : ""}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="3 · Flow register / bit *" hint="where the flow value is read, e.g. D7090">
              <input style={INP} value={form.flow_reg} onChange={e => set("flow_reg", e.target.value.toUpperCase())} placeholder="D7090" />
            </Field>
            <Field label="4 · Graph title *" hint="shown on the card, e.g. 6-Way SA Gas">
              <input style={INP} value={form.station} onChange={e => set("station", e.target.value)} placeholder="6-Way SA Gas (SS_03)" />
            </Field>
            <Field label="5 · Signal type" hint="flow / gas get the consumption card; vibration / temperature a plain trend">
              <select style={INP} value={form.kind || "flow"} onChange={e => pickKind(e.target.value)}>
                <option value="flow">Air flow</option>
                <option value="gas">Gas flow</option>
                <option value="vibration">Vibration</option>
                <option value="temperature">Temperature</option>
                <option value="current">Weld current</option>
              </select>
            </Field>
          </div>

          {selPlc && !selPlc.is_sub && (
            <div style={{ fontSize: 11.5, color: "#b45309", fontWeight: 700, marginTop: 10 }}>
              ⚠ This is the line's MAIN PLC, not a sub-machine. The collector reads flow sensors on sub-machine
              PLCs; pick a sub-machine or this sensor will show no readings.
            </div>
          )}

          <button onClick={() => setAdv(a => !a)} style={{ marginTop: 14, padding: "4px 0", border: "none",
            background: "none", color: "#1d4ed8", fontWeight: 700, fontSize: 12, cursor: "pointer" }}>
            {adv ? "▾ Hide options" : "▸ More options (counter, units, graph scale)"}
          </button>
          {adv && (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 12, marginTop: 10 }}>
              <Field label="Cumulative counter register" hint="blank = none (consumption from flow only)">
                <input style={INP} value={form.consume_reg} onChange={e => set("consume_reg", e.target.value.toUpperCase())} placeholder="e.g. D7015 — or blank" />
              </Field>
              <Field label="Counter scale" hint="litres per counter step (×)">
                <input style={INP} type="number" step="any" value={form.consume_scale} onChange={e => set("consume_scale", e.target.value)} />
              </Field>
              <Field label="Flow scale" hint="raw × this = flow value (usually 1)">
                <input style={INP} type="number" step="any" value={form.flow_scale} onChange={e => set("flow_scale", e.target.value)} />
              </Field>
              <Field label="Unit"><input style={INP} value={form.unit} onChange={e => set("unit", e.target.value)} placeholder="L/min" /></Field>
              <Field label="Fixed graph max" hint="Y-axis top (L/min); blank = auto. Gas ≈ 30">
                <input style={INP} type="number" step="any" value={form.chart_ymax} onChange={e => set("chart_ymax", e.target.value)} placeholder="auto" />
              </Field>
              <Field label="Healthy low" hint="green OK zone lower (blank = no band)">
                <input style={INP} type="number" step="any" value={form.band_lo} onChange={e => set("band_lo", e.target.value)} placeholder="e.g. 15" />
              </Field>
              <Field label="Healthy high" hint="green OK zone upper; outside = red">
                <input style={INP} type="number" step="any" value={form.band_hi} onChange={e => set("band_hi", e.target.value)} placeholder="e.g. 22" />
              </Field>
              <Field label="Idle ceiling" hint="reads above this = idle/fault, ignored">
                <input style={INP} type="number" step="any" value={form.flow_max_valid} onChange={e => set("flow_max_valid", e.target.value)} />
              </Field>
              <Field label="Gas blend · CO₂ %" hint="adds a liquid-equivalent card; blank = off">
                <input style={INP} type="number" step="any" value={form.gas_co2_pct} onChange={e => set("gas_co2_pct", e.target.value)} placeholder="e.g. 80" />
              </Field>
              <Field label="Gas blend · Ar %" hint="e.g. 20 for an 80/20 CO₂–Ar gas">
                <input style={INP} type="number" step="any" value={form.gas_ar_pct} onChange={e => set("gas_ar_pct", e.target.value)} placeholder="e.g. 20" />
              </Field>
              <Field label="Reading">
                <select style={INP} value={form.enabled ? "1" : "0"} onChange={e => set("enabled", e.target.value === "1")}>
                  <option value="1">Yes — reading</option><option value="0">No — paused</option>
                </select>
              </Field>
            </div>
          )}

          {msg && <div style={{ color: "#dc2626", fontSize: 12, marginTop: 10, fontWeight: 600 }}>{msg}</div>}
          <div style={{ display: "flex", gap: 10, marginTop: 14 }}>
            <button disabled={busy} onClick={save} style={{ padding: "9px 20px", borderRadius: 8, border: "none",
              background: "#16a34a", color: "#fff", fontWeight: 700, fontSize: 13, cursor: "pointer", opacity: busy ? .6 : 1 }}>
              {busy ? "Saving…" : "Save sensor"}</button>
            <button disabled={busy} onClick={() => { setForm(null); setMsg(""); }} style={{ padding: "9px 20px", borderRadius: 8,
              border: "1.5px solid #e2e8f0", background: "#fff", color: "#475569", fontWeight: 700, fontSize: 13, cursor: "pointer" }}>Cancel</button>
          </div>
        </div>
      ) : null}

      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 720 }}>
          <thead><tr>
            <th style={TH}>Title</th><th style={TH}>Type</th><th style={TH}>Line</th><th style={TH}>PLC</th>
            <th style={TH}>Reg</th><th style={TH}>Counter</th><th style={TH}>Graph max</th><th style={TH}>Healthy</th>
            <th style={TH}>Status</th>{isAdmin && <th style={TH}></th>}
          </tr></thead>
          <tbody>
            {sensors.length === 0 && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={isAdmin ? 10 : 9}>No PLC-register sensors configured.</td></tr>}
            {sensors.map(s => (
              <tr key={s.id}>
                <td style={{ ...TD, fontWeight: 700 }}>{s.station}</td>
                <td style={{ ...TD, textTransform: "capitalize", color: "#475569" }}>{s.kind || "flow"}</td>
                <td style={TD}>{s.line_code ? `${s.line_code}` : lineName(s.line_id)}</td>
                <td style={{ ...TD, fontFamily: "monospace", fontSize: 12 }}>{s.machine_no || s.sub_plc_id}</td>
                <td style={{ ...TD, fontFamily: "monospace", fontWeight: 700 }}>{s.flow_reg}</td>
                <td style={{ ...TD, fontFamily: "monospace", fontSize: 12 }}>{s.consume_reg ? `${s.consume_reg}×${s.consume_scale}` : "—"}</td>
                <td style={TD}>{s.chart_ymax != null ? s.chart_ymax : "auto"}</td>
                <td style={{ ...TD, color: s.band_lo != null && s.band_hi != null ? "#16a34a" : "#94a3b8", fontWeight: 700 }}>
                  {s.band_lo != null && s.band_hi != null ? `${s.band_lo}–${s.band_hi}` : "—"}</td>
                <td style={TD}>
                  <span style={{ fontSize: 11, fontWeight: 700, padding: "2px 9px", borderRadius: 999,
                    background: s.enabled ? "rgba(22,163,74,.12)" : "#f1f5f9", color: s.enabled ? "#16a34a" : "#64748b" }}>
                    {s.enabled ? "Reading" : "Paused"}</span>
                </td>
                {isAdmin && (
                  <td style={{ ...TD, whiteSpace: "nowrap" }}>
                    <button onClick={() => edit(s)} style={{ marginRight: 8, padding: "5px 12px", borderRadius: 7,
                      border: "1.5px solid #e2e8f0", background: "#fff", color: "#1d4ed8", fontWeight: 700, fontSize: 12, cursor: "pointer" }}>Edit</button>
                    <button data-delete onClick={() => del(s)} style={{ padding: "5px 12px", borderRadius: 7, border: "1.5px solid #f3b6ba",
                      background: "#fff", color: "#c30010", fontWeight: 700, fontSize: 12, cursor: "pointer" }}>Delete</button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ── page ────────────────────────────────────────────────────────────────── */
export default function AirFlow() {
  const { token, isAdmin } = useAuth();
  const [tab, setTab] = useState("live");
  const [data, setData] = useState({ rows: [], lines: [], machines: [] });
  const [regSensors, setRegSensors] = useState([]);   // PLC-register air sensors

  useEffect(() => { document.title = "Air Flow"; }, []);
  const loadReg = useCallback(() => {
    api.get("/api/airflow/sensors", token)
      .then(d => setRegSensors(d.rows || []))
      .catch(() => {});
  }, [token]);
  useEffect(() => { loadReg(); }, [loadReg]);
  const load = useCallback(() => {
    api.get("/api/weld/master", token)
      .then(d => setData({ rows: d.rows || [], lines: d.lines || [], machines: d.machines || [] }))
      .catch(() => {});
  }, [token]);
  useEffect(() => { load(); }, [load]);

  const sensors = (data.rows || []).filter(r => String(r.signal || "").toLowerCase() === "sensor");

  // Control-board-style tab buttons: white tiles, blue ring on the active one.
  const TabBtn = ({ k, label }) => {
    const on = tab === k;
    return (
      <button onClick={() => setTab(k)} style={{
        padding: "8px 18px", borderRadius: 8, flexShrink: 0, whiteSpace: "nowrap", cursor: "pointer",
        fontFamily: "inherit", fontWeight: 700, fontSize: 13.5,
        border: "1px solid " + (on ? "#1d4ed8" : "#e2e8f0"),
        background: on ? "#eff6ff" : "#fff", color: on ? "#1d4ed8" : "#64748b",
        boxShadow: on ? "0 0 0 3px rgba(37,99,235,.12)" : "0 1px 2px rgba(0,0,0,.04)",
      }}>{label}</button>
    );
  };

  return (
    <div style={{ minHeight: "100vh", background: "#f8fafc", fontFamily: "'Barlow',sans-serif", paddingBottom: 60 }}>
      <AlertToaster />
      {/* Control-board header: centred two-tone title, gradient underline, LAN Refresh slot */}
      <PageTopbar leading="Air" accent="Flow" />
      <div style={{ padding: "22px clamp(14px,2.2vw,30px) 0", margin: "0 auto",
                     maxWidth: tab === "live" ? "100%" : 1180 }}>
        <div style={{ fontSize: 13, color: "#94a3b8", marginBottom: 16 }}>
          Live air flow, gas, vibration and temperature — grouped by category, with their configuration.
        </div>
        <div style={{ display: "flex", gap: 8, marginBottom: 22, flexWrap: "wrap", overflowX: "auto" }}>
          <TabBtn k="live" label="Live" />
          <TabBtn k="consumption" label="Consumption" />
          <TabBtn k="idle" label="Idle air / leak" />
          <TabBtn k="cycles" label="Cycles" />
          <TabBtn k="plc" label="PLC Sensors" />
          <TabBtn k="master" label="Master" />
        </div>
        {tab === "live" ? (
          <LiveRegisterPanel token={token} regSensors={regSensors} analogSensors={sensors} />
        )
          : tab === "consumption" ? <ConsumptionTab token={token} sensors={regSensors} />
          : tab === "idle" ? <IdleTab token={token} sensors={regSensors} isAdmin={isAdmin} />
          : tab === "cycles" ? <CyclesTab token={token} sensors={sensors} />
          : tab === "plc" ? <RegSensorTab token={token} isAdmin={isAdmin} sensors={regSensors} onChanged={loadReg} />
          : <MasterTab token={token} sensors={sensors} lines={data.lines} machines={data.machines} onChanged={load} />}
      </div>
    </div>
  );
}

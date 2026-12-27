import { useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo, lazy, Suspense } from "react";
import { createPortal }                                       from "react-dom";
import { useParams, useNavigate } from "react-router-dom";
import { startTimer } from "../api/timing";
import axios from "axios";
import VideoProgressBar from "../components/VideoProgressBar";
import { CombinedRobotCharts } from "../components/CombinedMachineView";
import { isOverCt, ctLimit } from "../utils/ctTolerance";   // 2026-12-18: green up to ideal + 0.1 s
import { fmtDate } from "../utils/dateFmt";
import SlideNav from "../components/SlideNav";
import ControlBoardViewDocs from "./ControlBoardViewDocs";
import { LanRefreshSlot } from "../components/LanRefresh";
import { useAuth } from "../context/AuthContext";
// 2026-10-16 — full breakdown slip from the Loss Remark card (loaded on first use)
const BreakdownSlipPaper = lazy(() => import("../components/BreakdownSlipPaper"));

// 2026-06-01 — a timeout (server answers /realtime in ~13ms, so this NEVER
// trips a healthy call) so a request queued behind a stuck socket releases and
// the 3s poll retries instead of hanging FOREVER.  Without it, one wedged poll
// pinned the dashboard on "Offline" permanently.
//
// 2026-08-20 — 12s -> 5s.  Traced one wall panel (.235) for three minutes: it
// polls cleanly every 2.9 s except when a response gets stuck behind the NIC
// dropping its ACKs (ens2f1 RX ring is 200 of a possible 2047 and is losing
// ~1 packet/s while the box runs at load ~50).  That one wedged request burned
// the full 12 s, and 12 s + the next tick pushed the gap to 19 s -- past the
// staleness cut-off, so the panel painted "Offline" for a stall the operator
// could not see in the data.  At 5 s the same stall costs ~8 s end to end and
// the badge stays Live.  This is a shock absorber, not the cure: the real fix
// is raising the NIC ring (needs root) and taking CPU load off the box.
const api = axios.create({ baseURL: "", timeout: 5000 });
api.interceptors.request.use(cfg => {
  const t = sessionStorage.getItem("mes_token");
  if (t) cfg.headers.Authorization = `Bearer ${t}`;
  return cfg;
});
// 401-handler: any auth-fail response → wipe session + bounce to /login.
// Stops the 401-flood that used to happen when an expired-tab kept
// polling realtime endpoints in the background.
api.interceptors.response.use(
  r => r,
  err => {
    // Native Android app with a saved session: swallow transient 401s rather
    // than bouncing the operator to the password screen (the boot /me probe is
    // the real validity gate). Desktop / TV wallboards: unchanged.
    const appHasSavedSession = (() => {
      try {
        if (!document.documentElement.classList.contains("cap-android")) return false;
        const raw = localStorage.getItem("mes_auth_persist");
        return !!(raw && JSON.parse(raw)?.mes_token);
      } catch { return false; }
    })();
    if (err?.response?.status === 401 && !appHasSavedSession) {
      try {
        ["mes_token","mes_username","user_role","user_id","user_dept_slug"]
          .forEach(k => sessionStorage.removeItem(k));
      } catch {}
      if (window.location.pathname !== "/login") {
        window.location.replace("/login");
      }
    }
    return Promise.reject(err);
  }
);

function useChartJS(cb, deps = []) {
  useEffect(() => {
    if (window.Chart) { cb(); return; }
    const s = document.createElement("script");
    // Local copy — shop-floor TVs run on an air-gapped LAN with no
    // internet, so the jsdelivr CDN never resolves there.  File is
    // served from /public/chart.umd.min.js by Vite.
    s.src = "/chart.umd.min.js";
    s.onload = () => cb();
    document.head.appendChild(s);
  }, deps);
}

function fmtSec(s) {
  if (!s) return "00:00:00";
  s = parseInt(s);
  return [Math.floor(s/3600), Math.floor((s%3600)/60), s%60]
    .map(v => String(v).padStart(2,"0")).join(":");
}

function fmtPcs(v) {
  if (!v) return "0";
  if (v >= 100000) return (v/100000).toFixed(1)+"L";
  if (v >= 1000)   return (v/1000).toFixed(1)+"k";
  return String(v);
}

function toMin(t) {
  if (!t) return 0;
  const p = String(t).split(":").map(Number);
  return p[0]*60+(p[1]||0);
}

function oeeColor(v) {
  return v >= 85 ? "#22c55e" : v >= 65 ? "#f59e0b" : v > 0 ? "#ef4444" : "#3d4450";
}

// 2026-06-05 — A single cycle recorded ACROSS a server restart / long stop
// reads as a 700s+ "cycle" that is NOT a real cycle time, yet it dominates the
// MAX chip.  Pick the highest REAL cycle for the Max chip: walk the CT-sorted
// list and skip leading EXTREME outliers (a CT > 3x the next-highest is such an
// artifact, e.g. the restart gap).  Returns the same cycle shape (ct_value, ts,
// part_code, cycle_seq) so the chip + click-to-video keep working.  Only
// overrides the backend max when that max really IS the skipped outlier — a
// normal slow cycle (within 3x of the next) is left untouched.
function pickDisplayMax(eMax, cycles) {
  if (!eMax || !Array.isArray(cycles) || cycles.length < 2) return eMax;
  const sorted = cycles.filter(c => c && c.ct_value > 0)
                       .sort((a, b) => b.ct_value - a.ct_value);
  let i = 0;
  while (i < sorted.length - 1 && sorted[i].ct_value > sorted[i + 1].ct_value * 3) i++;
  const sane = sorted[i];
  if (sane && eMax.ct_value > sane.ct_value * 3) return sane;
  return eMax;
}

// 2026-06-10 — Real-cycle MIN / MAX for the inline chips.  The backend
// /cycle-extremes reads raw ct_log, so its min is a shift-start scan-fail
// PHANTOM (0.38s) and its max is a server-restart / long-stop GAP recorded as
// one giant "cycle" (115-700s) — neither is a real cycle time, and neither has
// a playable clip.  pickDisplayMax's "3x the next" rule misses GAPS that
// CLUSTER (192s next to 115s look like a normal step).  So compute both chips
// from the plausible band [ideal*0.5 , ideal*6]: phantoms (too fast) and gaps
// (too slow, clustered or not) drop out, leaving genuine cycles whose
// click-to-play video actually exists.  Falls back to the raw extremes only
// when no real cycle is available yet (initial load).
function realCycleExtremes(cycles, ideal, fallback) {
  const id = Number(ideal) > 0 ? Number(ideal) : 15;
  const lo = id * 0.5;      // phantom floor (scan-fail warm-up, ~5-8s)
  const hi = id * 6;        // gap ceiling (a real FI cycle is never ~6x ideal)
  let mn = null, mx = null;
  for (const c of (Array.isArray(cycles) ? cycles : [])) {
    const v = c ? Number(c.ct_value) : NaN;
    if (!Number.isFinite(v) || v < lo || v > hi) continue;
    if (mn === null || v < Number(mn.ct_value)) mn = c;
    if (mx === null || v > Number(mx.ct_value)) mx = c;
  }
  if (mn === null && mx === null) return fallback || { min: null, max: null };
  return { min: mn, max: mx };
}

function Gauge({ value, color, label, size = 95, textSub, isMain = false }) {
  const r = 38, cx = 50, cy = 52;
  const C      = 2 * Math.PI * r;
  const arcDeg = 220;
  const arcLen = (arcDeg / 360) * C;
  const pct    = Math.min(100, Math.max(0, value)) / 100;
  const fill   = pct * arcLen;
  // rotate(160) centers the 140° gap at the bottom (6-o'clock)
  return (
    <div style={{ display:"flex", flexDirection:"column", alignItems:"center" }}>
      <svg width={size} height={Math.round(size * 0.88)} viewBox="0 0 100 88">
        {/* track */}
        <circle cx={cx} cy={cy} r={r} fill="none"
          stroke="rgba(128,128,128,0.15)" strokeWidth={9} strokeLinecap="round"
          strokeDasharray={`${arcLen} ${C - arcLen}`}
          transform={`rotate(160 ${cx} ${cy})`} />
        {/* fill */}
        <circle cx={cx} cy={cy} r={r} fill="none"
          stroke={color} strokeWidth={9} strokeLinecap="round"
          strokeDasharray={`${fill} ${C - fill}`}
          transform={`rotate(160 ${cx} ${cy})`}
          style={{ transition:"stroke-dasharray 0.8s cubic-bezier(.4,0,.2,1)" }} />
        {/* value */}
        <text x={cx} y={cy - 3} textAnchor="middle" fill={color}
          style={{ fontSize:isMain?18:16, fontWeight:800, fontFamily:"monospace", dominantBaseline:"middle" }}>
          {value.toFixed(1)}%
        </text>
        {/* label inside */}
        {label && (
          <text x={cx} y={cy + 13} textAnchor="middle" fill={textSub || "rgba(128,128,128,0.6)"}
            style={{ fontSize:7.5, fontWeight:700, letterSpacing:".06em", dominantBaseline:"middle" }}>
            {label.toUpperCase()}
          </text>
        )}
      </svg>
    </div>
  );
}

// ── Status color map ──────────────────────────────────────────
const STATUS_CLR = {
  "IDLE":          "#94a3b8",
  "RUNNING":       "#22c55e",
  "BREAKDOWN":     "#ef4444",
  // 2026-10-07 — andon calls show their own name: Maintenance (red, it IS the
  // breakdown call) and Toolroom (pink) — both still count as breakdown loss.
  "MAINTENANCE":   "#ef4444",
  "TOOLROOM":      "#ec4899",
  "QUALITY ISSUE": "#f97316",
  "QUALITY_ISSUE": "#f97316",
  "SETUP":         "#3b82f6",
  "MODEL_SETUP":   "#3b82f6",
  "MATERIAL WAIT": "#eab308",
  "MATERIAL_WAIT": "#eab308",
  "OTHERS":        "#a855f7",
  "OTHER_LOSS":    "#a855f7",
  "CHANGE OVER":   "#06b6d4",
  "CHANGE_OVER":   "#06b6d4",
  "SPEED":         "#22c55e",      // speed loss = green (not a stoppage)
  "SPEED_LOSS":    "#22c55e",
  "SPEED LOSS":    "#22c55e",
  "BREAK":         "#7dd3fc",
  // 2026-11-30 — between shifts, once closed on Shift Compile (operator: orange)
  "SHIFT CLOSED":  "#f97316",
};

// Speed loss always renders green on the timeline bar
const SPEED_STATUSES = new Set(["SPEED","SPEED_LOSS","SPEED LOSS"]);

function getStatusColor(st) {
  if (!st) return STATUS_CLR["IDLE"];
  const up = st.toUpperCase();
  if (SPEED_STATUSES.has(up)) return STATUS_CLR["RUNNING"];
  return STATUS_CLR[up] || "#94a3b8";
}

// ─── CT distribution KPI tile (2026-11-23, operator) ─────────────────
// "CT distribution graph me right side me khali space hai, usme ek badi tile,
// andar 4 tiles — 2 upar, 2 neeche".  Four figures for the chart's 30 days:
//   Within ideal %  (cycles · over %)      Mean CT  (P95 · perf = ideal ÷ mean)
//   Slow CT loss h  (~parts · slow cycles)  Spread ±sd (very short · very long)
// 2026-11-23 (operator: "bilkul exact and accurate") — the figures come from
// GET /api/lines/{id}/ct-kpi, worked out on the server from every cycle (not
// from the chart's 0.1 s buckets), each cycle against the ideal CT of the
// model running when it was made.  Cycles of 60 s or more are left out, as in
// the chart.

// Where the tile can sit: the largest box in the plot that no bar, guide line
// or guide label reaches — beside the slow tail on the right first, else on
// the left.  Chart px (= CSS px of the canvas box).  null = no room.
// 2026-11-25 (operator: "panel pe bhi same format") — the LAN panel (30.20)
// draws no text under 8 px (Android WebView minimum font size), so the 2 x 2
// small-card tile clipped its names there.  A small card (plot < 300 px) now
// shows the SAME tiles as the wide card (full names, Mean | P95, one bottom
// line) as ONE column of four at the right edge, sized for 8 px text with the
// panel's own font widths (widest name "SLOW CT LOSS (> model CT)" 110 px).
// No room for the column: the 2 x 2 compact tile as before, sized for 8 px.
const KPI_COL_W = 136, KPI_COL_H = 191;   // 4 tiles of 44 px (8 px names, 12 px values)
const kpiSmall = a => a.right - a.left < 300;
function kpiLimits(a, mode = "grid") {
  if (mode === "col") return { minW: KPI_COL_W, maxW: KPI_COL_W, minH: KPI_COL_H, maxH: KPI_COL_H };
  if (mode === "compact") return { minW: 144, maxW: 144, minH: 114, maxH: Math.min(114, a.bottom - a.top - 8) };
  const plotW = a.right - a.left, plotH = a.bottom - a.top, small = plotW < 300;
  // a small card needs a taller box (two-line names and figures) and may be narrower
  // 2026-11-23 (operator: "tiles kafi badi, khali space") — capped near the
  // content size: 350 x 176 on a wide card, 140 high on a small one
  // 2026-11-25 (operator photo of the panel: "tiles kafi badi, font chhota,
  // extreme right") — smaller again: 290 x 146 wide card, 120 x 108 small card
  // (120 = the narrowest where every tile name stays on one line)
  const minW = small ? 104 : Math.min(160, Math.max(104, plotW * 0.34)), minH = small ? 96 : 84;
  return { minW, minH, maxW: Math.min(small ? 120 : 290, Math.max(minW, plotW * (small ? 0.7 : 0.55))),
           maxH: Math.min(small ? 108 : 146, plotH - 8) };
}

// 2026-11-25 (operator: "extreme right side") — the tile's right edge sits at
// the card's right edge (6 px in), past the plot's own right padding.  The
// chart box is inset 6 px in the card (was 12, "plot area chauda"), so the
// tile ends at the canvas edge.
const kpiRight = chart => chart.width;

function fitKpiRoom(chart, mode = "grid") {
  const a = chart.chartArea, xs = chart.scales.x, ys = chart.scales.y, lv = chart.$live;
  if (!a || !xs || !ys || !lv) return null;
  const counts = lv.counts, n = counts.length;
  const { minW, minH, maxW, maxH } = kpiLimits(a, mode);
  if (maxH < minH) return null;
  const half = n > 1 ? Math.abs(xs.getPixelForValue(1) - xs.getPixelForValue(0)) / 2 + 1 : 4;
  const obs = [...(chart.$obst || [])];
  for (let i = 0; i < n; i++) {
    if (counts[i] > 0) { const x = xs.getPixelForValue(i); obs.push({ x1: x - half, x2: x + half, y1: ys.getPixelForValue(counts[i]) }); }
  }
  const G = 6, L = a.left + 3, R = kpiRight(chart);
  let best = null;
  // the column slides down from the top to the first band clear of the guide
  // labels and the bars (it is nearly as tall as the plot); the grid tries
  // the top and just under the labels, as before
  const tys = [a.top + 3, a.top + 34];
  if (mode === "col") { tys.length = 0; for (let t = a.top + 3; t + minH + 4 <= a.bottom; t += 2) tys.push(t); }
  for (const ty of tys) {
    for (let h = Math.min(maxH, a.bottom - 6 - ty); h >= minH; h -= 6) {
      const yb = ty + h + 4;
      let r0 = L, l1 = R;
      for (const o of obs) {
        if (o.y1 >= yb || (o.y2 != null && o.y2 < ty)) continue;   // clear of this band
        r0 = Math.max(r0, o.x2 + G);
        l1 = Math.min(l1, o.x1 - G);
      }
      // area, but a box much taller than wide loses
      const sc = (w, side) => w * h * Math.min(1, w / h / 0.75) ** 2 * (side === "left" ? 0.9 : 1);
      const wr = Math.min(R - r0, maxW), wl = Math.min(l1 - L, maxW);
      if (wr >= minW && (!best || sc(wr, "right") > best.score)) best = { x: R - wr, y: ty, w: wr, h, score: sc(wr, "right"), side: "right" };
      if (wl >= minW && (!best || sc(wl, "left") > best.score)) best = { x: L, y: ty, w: wl, h, score: sc(wl, "left"), side: "left" };
    }
  }
  return best && { x: Math.round(best.x), y: Math.round(best.y), w: Math.round(best.w), h: Math.round(best.h), side: best.side, mode };
}

// No box because the bars are too tall (there is width beside the guide
// lines): the y-axis top that puts the bars under a minimum box at the right,
// or null (no width there either, or the chart would be squashed past 4x).
function kpiHeadroom(chart, mode = "grid") {
  const a = chart.chartArea, xs = chart.scales.x, ys = chart.scales.y, lv = chart.$live;
  if (!a || !xs || !ys || !lv || !lv.counts.length) return null;
  const { minW, minH } = kpiLimits(a, mode);
  const ty = a.top + 34, yb = ty + minH + 6, R = kpiRight(chart);
  let r0 = a.left + 3;
  for (const o of chart.$obst || []) if (!(o.y1 >= yb || o.y2 < ty)) r0 = Math.max(r0, o.x2 + 6);
  if (R - r0 < minW) return null;
  const frac = (a.bottom - yb) / (a.bottom - a.top);
  if (frac < 0.15) return null;
  const c = lv.counts, half = c.length > 1 ? Math.abs(xs.getPixelForValue(1) - xs.getPixelForValue(0)) / 2 + 1 : 4;
  let right = 0;
  for (let i = 0; i < c.length; i++) if (xs.getPixelForValue(i) + half >= R - minW - 6) right = Math.max(right, c[i]);
  const need = right / frac * 1.1, peak = Math.max(...c);
  if (need <= ys.max || need > peak * 4) return null;
  const p = 10 ** Math.floor(Math.log10(need));
  return Math.ceil(need / p * 2) / 2 * p;
}

const hexA = (h, a) => `rgba(${parseInt(h.slice(1, 3), 16)},${parseInt(h.slice(3, 5), 16)},${parseInt(h.slice(5, 7), 16)},${a})`;

function CtKpiPanel({ k, room, D, border, text, textSub, onPick }) {
  // col = the small card's single column of four (panel); else the 2 x 2 grid
  const col = room.mode === "col";
  const pad = col ? 3 : room.w < 200 ? 3 : 6, gap = col ? 3 : room.w < 200 ? 3 : 6;
  const tw = col ? room.w - 2 * pad : (room.w - 2 * pad - gap) / 2;
  const th = col ? (room.h - 2 * pad - 3 * gap) / 4 : (room.h - 2 * pad - gap) / 2;
  const compact = !col && tw < 118;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  // text that still does not fit (a long count in a small tile) shrinks a step
  // at a time, down to 80 % (a CSS variable set before paint, no re-render)
  const boxRef = useRef(null);
  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const over = () => [...el.querySelectorAll("[data-ctkpi-tile]")]
      .some(t => t.scrollWidth > t.clientWidth + 0.5 || t.scrollHeight > t.clientHeight + 0.5);
    let s = 1;
    el.style.setProperty("--kfit", "1");
    while (s > 0.81 && over()) { s = Math.round((s - 0.05) * 100) / 100; el.style.setProperty("--kfit", String(s)); }
    el.dataset.ctkpiScale = String(s);
  }, [room.w, room.h, room.mode, k]);
  const px = v => `calc(${v.toFixed(2)}px * var(--kfit, 1))`;
  // 2026-11-25 (operator: "font size chhota kar de") — about 15-25 % smaller;
  // names and bottom lines never under 8 px (the panel WebView draws 8 px
  // anyway, so the box sizes above are worked out for 8 px)
  const vf = px(col ? 12 : clamp(Math.min(tw * 0.12, th * 0.26), 10, 18));   // value
  const lf = px(col ? 8 : clamp(Math.min(tw * 0.055, th * 0.12), 8, 9));     // tile name
  const sf = px(col ? 8 : clamp(Math.min(tw * 0.064, th * 0.13), 8, 9.5));   // bottom line
  const f1 = v => String(Math.round(v * 10) / 10);
  const N = v => Math.round(v).toLocaleString();
  const C = D ? { g: "#22c55e", p: "#a855f7", r: "#ef4444", a: "#f59e0b" }
              : { g: "#15803d", p: "#7e22ce", r: "#b91c1c", a: "#b45309" };
  // one ideal CT over the 30 days: "15s"; models with different CTs ran:
  // each cycle was judged against its own model's CT ("model CT")
  // 2026-12-18 (operator): within = up to ideal + 0.1 s, slow = above it (days before 18-12: the ideal)
  const lim = k.mixed ? "model CT" : `${+ctLimit(k.ideal).toFixed(2)}s`;
  const tolNote = " From 18-12-2026 a cycle up to 0.1 s over the ideal CT counts as within; earlier days use the ideal CT itself.";
  const range = k.mixed ? ` Models with different ideal CTs ran (${f1(k.ideal_min)}–${f1(k.ideal_max)} s): each cycle is judged against the ideal CT of the model running when it was made.` : "";
  const note = ` Last ${k.days} days, from every cycle under 60 s (${N(k.excluded_60)} cycles of 60 s or more are left out, as in the chart).${range}`;
  const wPct = k.within_pct.toFixed(1);           // Over = 100 − the shown Within, so the two add up
  const tiles = [
    { id: "within", c: C.g, l: compact ? "WITHIN IDEAL" : `WITHIN IDEAL (≤ ${lim})`, v: `${wPct}%`,
      s: [["", `${N(k.n)} cyc`], ["Over", `${(100 - Number(wPct)).toFixed(1)}%`]],
      tip: `Share of cycles at or under the ideal CT + 0.1 s (${lim}). Over = share slower than that.${tolNote}${note}` },
    // 2026-11-23 (operator) — Mean CT on the left, P95 on the right with a thin
    // line between, "Performance Rate" in full from the left.  The small panel
    // tile (about 50 px wide) has no room for two columns: stacked as before.
    { id: "mean", c: C.p, l: "MEAN CT", v: `${k.mean.toFixed(1)}s`,
      split: compact ? null : [["MEAN CT", `${k.mean.toFixed(1)}s`, "Average cycle time."],
                               ["P95", `${k.p95.toFixed(1)}s`, "95% of cycles are at or under this cycle time."]],
      s: compact ? [["P95", `${k.p95.toFixed(1)}s`], ["Perf", `${k.perf}%`]] : [["Performance Rate", `${k.perf}%`]],
      tip: `Average cycle time. P95 = 95% of cycles are at or under this. Perf = ideal CT ÷ actual CT, over all cycles.${note}` },
    // 2026-11-23 (operator) — the parts in full (~9,812, not ~9.8k)
    { id: "loss", c: C.r, l: compact ? "SLOW CT LOSS" : `SLOW CT LOSS (> ${lim})`, v: `${k.loss_hrs.toFixed(1)} ${compact ? "h" : "hrs"}`,
      s: [["", `~${N(k.loss_pcs)} pcs`], ["Slow", N(k.slow)]],
      tip: `Time lost in cycles slower than the ideal CT + 0.1 s (${lim}), as the sum of CT − ideal CT.${tolNote} ~pcs = parts that time would make at ideal CT. Slow = number of slow cycles.${note}` },
    // 2026-12-25 (operator: "only name remove karna tha, content nhi") — the name is "STABILITY" only;
    // the very-short / very-long counts stay
    { id: "stab", c: C.a, l: "STABILITY", v: `±${k.sd.toFixed(1)}s`,
      s: k.mixed ? [["<⅓ CT", N(k.short_n)], [">2× CT", N(k.long_n)]]
                 : [[`<${f1(k.short_cut)}s`, N(k.short_n)], [`>${f1(k.long_cut)}s`, N(k.long_n)]],
      tip: `Spread of cycle time (standard deviation). ${k.mixed ? "<⅓ CT" : `<${f1(k.short_cut)}s`} = very short cycles (under a third of ideal); ${k.mixed ? ">2× CT" : `>${f1(k.long_cut)}s`} = very long cycles (over twice ideal).${note}` },
  ];
  // 2026-11-30 (operator: "glossy se liquid glass look, jaisa Apple me") — clear
  // glass instead of the glossy cards: the outer panel blurs and lifts what is
  // behind it (the only backdrop filter, so the panels stay light), the tiles
  // are clear with a light rim (bright top edge, faint bottom edge), a curved
  // highlight across the top and the tile colour glowing in from the top-left
  // and the bottom-right.  No painted colour bar: glass has no painted edge.
  const lay = { position: "relative" };          // above the highlight layers
  const small = col || compact || room.w < 200;
  const rOut = small ? 12 : 16, rTile = small ? 9 : 12;
  // the glass edge: a 1 px ring lit at the top-left, nearly clear along the
  // sides, catching light again at the bottom-right (in the tile's colour)
  const rim = (c2, hi) => (
    <div aria-hidden="true" style={{ position: "absolute", inset: 0, borderRadius: "inherit", padding: 1, pointerEvents: "none",
         background: `linear-gradient(135deg, ${hi} 0%, rgba(255,255,255,${D ? 0.10 : 0.45}) 28%, rgba(255,255,255,${D ? 0.03 : 0.20}) 55%, rgba(255,255,255,${D ? 0.08 : 0.35}) 75%, ${c2} 100%)`,
         WebkitMask: "linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0)", WebkitMaskComposite: "xor",
         mask: "linear-gradient(#000 0 0) content-box exclude, linear-gradient(#000 0 0)" }} />);
  return (
    <div ref={boxRef} data-ctkpi={room.side} style={{
        position: "absolute", left: room.x, top: room.y, width: room.w, height: room.h, boxSizing: "border-box", zIndex: 1,
        display: "grid", gridTemplateColumns: col ? "1fr" : "1fr 1fr", gridTemplateRows: col ? "repeat(4, 1fr)" : "1fr 1fr", gap, padding: pad,
        background: D ? "linear-gradient(135deg, rgba(255,255,255,0.11) 0%, rgba(255,255,255,0.035) 42%, rgba(255,255,255,0.025) 62%, rgba(255,255,255,0.07) 100%), rgba(15,23,42,0.38)"
                      : "linear-gradient(135deg, rgba(255,255,255,0.72) 0%, rgba(255,255,255,0.40) 45%, rgba(255,255,255,0.55) 100%)",
        backdropFilter: "blur(14px) saturate(170%)", WebkitBackdropFilter: "blur(14px) saturate(170%)",
        border: "none", borderRadius: rOut,
        boxShadow: D ? "inset 0 1px 0 rgba(255,255,255,0.30), inset 1px 0 0 rgba(255,255,255,0.08), inset 0 -1px 0 rgba(255,255,255,0.06), 0 12px 32px rgba(0,0,0,0.45), 0 2px 6px rgba(0,0,0,0.25)"
                     : "inset 0 1px 0 #fff, inset 0 -1px 0 rgba(255,255,255,0.6), 0 12px 30px rgba(15,23,42,0.14), 0 2px 6px rgba(15,23,42,0.08)" }}>
      {rim(D ? "rgba(255,255,255,0.30)" : "rgba(255,255,255,0.95)", D ? "rgba(255,255,255,0.55)" : "#fff")}
      {tiles.map(t => (
        <div key={t.c} data-ctkpi-tile="" title={`${t.tip} Click for the day-wise and shift-wise breakdown.`}
             role="button" tabIndex={0} onClick={() => onPick?.(t.id)}
             onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPick?.(t.id); } }} style={{
            cursor: "pointer", position: "relative", minWidth: 0, minHeight: 0, overflow: "hidden", boxSizing: "border-box", borderRadius: rTile,
            border: "none",
            background: D ? `radial-gradient(130% 120% at 0% 0%, ${hexA(t.c, 0.30)} 0%, ${hexA(t.c, 0.10)} 38%, rgba(255,255,255,0) 68%), linear-gradient(160deg, rgba(255,255,255,0.10) 0%, rgba(255,255,255,0.03) 50%, rgba(255,255,255,0.06) 100%)`
                          : `radial-gradient(130% 120% at 0% 0%, ${hexA(t.c, 0.16)} 0%, ${hexA(t.c, 0.05)} 40%, rgba(255,255,255,0) 70%), linear-gradient(160deg, rgba(255,255,255,0.78) 0%, rgba(255,255,255,0.46) 55%, rgba(255,255,255,0.62) 100%)`,
            boxShadow: D ? `inset 0 1px 0.5px rgba(255,255,255,0.42), inset 1px 0 0.5px rgba(255,255,255,0.14), inset 0 -1px 1px rgba(255,255,255,0.10), inset 0 0 16px ${hexA(t.c, 0.12)}, 0 6px 16px rgba(0,0,0,0.32)`
                         : `inset 0 1px 0.5px #fff, inset 1px 0 0.5px rgba(255,255,255,0.8), inset 0 -1px 1px rgba(255,255,255,0.7), inset 0 0 14px ${hexA(t.c, 0.07)}, 0 4px 12px rgba(15,23,42,0.10)`,
            padding: col ? "2px 6px 2px 7px" : compact ? "3px 2px 3px 4px" : "5px 8px 4px 9px",
            display: "flex", flexDirection: "column", justifyContent: "space-between", gap: compact || col ? 1 : 2 }}>
          {rim(hexA(t.c, D ? 0.70 : 0.45), D ? "rgba(255,255,255,0.70)" : "#fff")}
          {/* curved highlight across the top, and the colour gathering at the bottom-right edge */}
          <div aria-hidden="true" style={{ position: "absolute", inset: 0, pointerEvents: "none", borderRadius: "inherit",
               background: D ? `radial-gradient(90% 55% at 30% -12%, rgba(255,255,255,0.24) 0%, rgba(255,255,255,0.06) 55%, rgba(255,255,255,0) 72%), radial-gradient(70% 55% at 100% 112%, ${hexA(t.c, 0.22)} 0%, rgba(255,255,255,0) 70%)`
                             : `radial-gradient(90% 55% at 30% -12%, rgba(255,255,255,0.95) 0%, rgba(255,255,255,0.35) 55%, rgba(255,255,255,0) 72%), radial-gradient(70% 55% at 100% 112%, ${hexA(t.c, 0.12)} 0%, rgba(255,255,255,0) 70%)` }} />
          {t.split ? (
            <div style={{ ...lay, display: "flex", flex: 1, minHeight: 0 }}>
              {t.split.map(([lab, val, tip], n) => (
                <div key={lab} title={tip} style={{
                    flex: 1, minWidth: 0, display: "flex", flexDirection: "column", justifyContent: "space-between", gap: col ? 1 : 2,
                    ...(n ? { marginLeft: col ? 6 : 8, paddingLeft: col ? 6 : 8,
                              borderLeft: `1px solid ${D ? "rgba(255,255,255,0.16)" : "rgba(15,23,42,0.14)"}` } : {}) }}>
                  <div style={{ fontSize: lf, fontWeight: 800, letterSpacing: ".03em", color: textSub, lineHeight: 1.12 }}>{lab}</div>
                  <div style={{ fontSize: vf, fontWeight: 800, color: t.c, lineHeight: 1.05, whiteSpace: "nowrap",
                                fontVariantNumeric: "tabular-nums", textShadow: D ? `0 0 10px ${hexA(t.c, 0.35)}` : "none" }}>{val}</div>
                </div>
              ))}
            </div>
          ) : (<>
          {/* 2026-11-25 — the small tile and the panel column keep the name on
              one line (no extra spacing in the small tile) */}
          <div style={{ ...lay, fontSize: lf, fontWeight: 800, letterSpacing: compact ? 0 : col ? ".01em" : ".03em", color: textSub, lineHeight: 1.12,
                        whiteSpace: compact || col ? "nowrap" : undefined }}>{t.l}</div>
          <div style={{ ...lay, fontSize: vf, fontWeight: 800, color: t.c, lineHeight: 1.05, whiteSpace: "nowrap",
                        fontVariantNumeric: "tabular-nums", textShadow: D ? `0 0 10px ${hexA(t.c, 0.35)}` : "none" }}>{t.v}</div>
          </>)}
          <div style={{ ...lay, display: "flex", flexDirection: compact ? "column" : "row",
                        justifyContent: t.s.length > 1 ? "space-between" : "flex-start",
                        gap: compact ? 0 : 6, borderTop: `1px solid ${D ? "rgba(255,255,255,0.10)" : "rgba(15,23,42,0.10)"}`,
                        paddingTop: compact ? 1 : col ? 2 : 3, fontSize: sf, lineHeight: 1.25, whiteSpace: "nowrap",
                        fontVariantNumeric: "tabular-nums" }}>
            {t.s.map(([a, b]) => (
              <span key={a + b}>{a && <span style={{ color: textSub }}>{a} </span>}
                <span style={{ color: text, fontWeight: 700 }}>{b}</span></span>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

// ─── CT tile pop-up: day-wise trend + shift-wise (2026-11-23, operator) ───
// "tiles pe click karoon toh data ko better way me breakup … jo management ke
// liye useful ho" — chosen: day-wise trend + shift-wise A / B / C.  Figures
// from GET /api/lines/{id}/ct-kpi/breakdown (same exact server calculation
// as the tile; day = production day 08:30 → 08:30 from each cycle's time).
const CT_METRICS = [
  { id: "within", label: "Within ideal", c: ["#22c55e", "#15803d"] },
  { id: "mean",   label: "Mean CT & P95", c: ["#a855f7", "#7e22ce"] },
  { id: "loss",   label: "Slow CT loss",  c: ["#ef4444", "#b91c1c"] },
  { id: "stab",   label: "Stability",     c: ["#f59e0b", "#b45309"] },
];
const SHIFT_NAME = s => (s === "GAP" ? "Outside shift time" : /_OT$/i.test(s) ? `${s.replace(/_OT$/i, "")} OT` : `Shift ${s}`);
// 2026-11-28 — one formatter each, made once: toLocaleDateString / toLocaleString build a new one
// on every call, and the pop-up's chart, findings and tables call them some 400 times (80 ms of
// the tap on a PC, several times that on a panel).  Same text as before.
const CT_DAY_FMT = (() => { try { return new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short" }); } catch { return null; } })();
const CT_NUM_FMT = (() => { try { return new Intl.NumberFormat(); } catch { return null; } })();
const ctNum = v => (CT_NUM_FMT ? CT_NUM_FMT.format(v) : v.toLocaleString());
const dayLabel = d => { const x = new Date(`${d}T00:00:00`); return isNaN(x) ? d : CT_DAY_FMT ? CT_DAY_FMT.format(x) : x.toLocaleDateString("en-GB", { day: "2-digit", month: "short" }); };

// weighted figures of a set of days (cycles carry the weight)
function ctAgg(rows) {
  let n = 0, w = 0, ctSum = 0, loss = 0;
  for (const r of rows) { n += r.n; w += r.within; ctSum += r.mean * r.n; loss += r.loss_hrs; }
  return n ? { n, within_pct: 100 * w / n, mean: ctSum / n, loss_hrs: loss, days: rows.length } : null;
}

// days with very few cycles (a Sunday, a short run, the window's edge) would top
// or bottom every list and spike the trend: under a quarter of the median day's
// cycles they are shown apart (grey) and left out of best / worst
function ctFewCut(days) {
  if (!days.length) return 0;
  return [...days].map(d => d.n).sort((a, z) => a - z)[Math.floor(days.length / 2)] / 4;
}

function ctFindings(metric, b, k) {
  const days = b.by_day || [], shifts = (b.by_shift || []).filter(x => x.shift !== "GAP");
  if (!days.length) return [];
  const cut = ctFewCut(days);
  const ok = days.filter(d => d.n >= cut);
  const last7 = ctAgg(days.slice(-7)), prev7 = ctAgg(days.slice(-14, -7));
  const f1 = v => v.toFixed(1), out = [];
  const pick = (arr, key, hi) => arr.reduce((a, d) => (a == null || (hi ? d[key] > a[key] : d[key] < a[key]) ? d : a), null);
  // the difference of the two figures as shown (16.3 vs 15.8 → 0.5, not 0.4)
  const trend = (a, z, unit, betterLow) => {
    const ra = Number(f1(a)), rz = Number(f1(z)), d = Math.round((ra - rz) * 10) / 10, good = betterLow ? d < 0 : d > 0;
    if (d === 0) return { t: `Last 7 working days ${f1(a)}${unit}, same as the 7 before`, tone: 0 };
    return { t: `Last 7 working days ${f1(a)}${unit} vs ${f1(z)}${unit} the 7 before (${d > 0 ? "▲" : "▼"} ${f1(Math.abs(d))}${unit === "%" ? " pts" : unit})`, tone: good ? 1 : -1 };
  };
  if (metric === "within") {
    const best = pick(ok, "within_pct", true), worst = pick(ok, "within_pct", false);
    out.push({ t: `Best day ${dayLabel(best.date)}: ${f1(best.within_pct)}% · worst day ${dayLabel(worst.date)}: ${f1(worst.within_pct)}%`, tone: 0 });
    if (last7 && prev7) out.push(trend(last7.within_pct, prev7.within_pct, "%", false));
    if (shifts.length > 1) { const lo = pick(shifts, "within_pct", false), hi = pick(shifts, "within_pct", true);
      out.push({ t: `${SHIFT_NAME(lo.shift)} lowest at ${f1(lo.within_pct)}% (${SHIFT_NAME(hi.shift)} ${f1(hi.within_pct)}%)`, tone: 0 }); }
  } else if (metric === "mean") {
    const best = pick(ok, "mean", false), worst = pick(ok, "mean", true);
    out.push({ t: `Fastest day ${dayLabel(best.date)}: ${f1(best.mean)}s · slowest day ${dayLabel(worst.date)}: ${f1(worst.mean)}s`, tone: 0 });
    if (last7 && prev7) out.push(trend(last7.mean, prev7.mean, "s", true));
    if (shifts.length > 1) { const hi = pick(shifts, "mean", true), lo = pick(shifts, "mean", false);
      out.push({ t: `${SHIFT_NAME(hi.shift)} slowest: mean ${f1(hi.mean)}s, P95 ${f1(hi.p95)}s (${SHIFT_NAME(lo.shift)} ${f1(lo.mean)}s)`, tone: 0 }); }
  } else if (metric === "loss") {
    const worst = pick(ok, "loss_hrs", true);
    out.push({ t: `Worst day ${dayLabel(worst.date)}: ${f1(worst.loss_hrs)} h lost (~${ctNum(Math.round(worst.loss_pcs))} parts)`, tone: 0 });
    if (last7 && prev7) out.push(trend(last7.loss_hrs / last7.days, prev7.loss_hrs / prev7.days, " h/day", true));
    const all = (b.by_shift || []).reduce((a, x) => a + x.loss_hrs, 0);
    if (all > 0) out.push({ t: "Share of the loss: " + (b.by_shift || []).map(x => `${SHIFT_NAME(x.shift)} ${Math.round(100 * x.loss_hrs / all)}%`).join(" · "), tone: 0 });
  } else {
    const worst = pick(ok, "sd", true), best = pick(ok, "sd", false);
    out.push({ t: `Most uneven day ${dayLabel(worst.date)}: ±${f1(worst.sd)}s · steadiest ${dayLabel(best.date)}: ±${f1(best.sd)}s`, tone: 0 });
    const lp = x => 100 * x.long_n / x.n;
    if (shifts.length > 1) { const hi = pick(shifts.map(x => ({ ...x, lp: lp(x) })), "lp", true);
      out.push({ t: `${SHIFT_NAME(hi.shift)} has the most very long cycles: ${ctNum(hi.long_n)} (${f1(hi.lp)}% of its cycles)`, tone: 0 }); }
    if (k) out.push({ t: `30 days: ${ctNum(k.short_n)} very short and ${ctNum(k.long_n)} very long cycles`, tone: 0 });
  }
  return out;
}

// The pop-up's day-wise chart: datasets + a legend that draws each item the way
// the chart does (2026-11-23, operator: "legend graph ke sath match nahi kar
// rahe … square" — Chart.js legend boxes are squares for every series).
function ctDrillSets(b, metric, kpi, col, T, D) {
  const days = b.by_day || [];
  const cut = ctFewCut(days), few = d => d.n < cut, anyFew = days.some(few);
  const f1 = v => (v == null ? "—" : v.toFixed(1));
  const main = f => days.map(d => (few(d) ? null : f(d)));            // the trend: normal days
  const apart = f => ({ type: "line", label: "Day with few cycles", data: days.map(d => (few(d) ? f(d) : null)),
                        showLine: false, pointRadius: 4, pointHoverRadius: 6, borderColor: T.sub,
                        backgroundColor: "transparent", borderWidth: 1.5,
                        $fmt: v => v.toFixed(1), $color: T.sub });
  const ref = (v, lab, c) => ({ type: "line", label: lab, data: days.map(() => v), borderColor: c || T.sub, borderWidth: 1.2,
                                borderDash: [5, 4], pointRadius: 0, pointHitRadius: 0, pointHoverRadius: 0, fill: false });
  const line = (data, lab, c, dash, pos, lc) => ({ type: "line", label: lab, data, borderColor: c, backgroundColor: c, borderWidth: 2,
                                                   borderDash: dash || [], pointRadius: 3, pointHoverRadius: 5, tension: 0.25,
                                                   fill: false, spanGaps: true, $fmt: v => v.toFixed(1), $pos: pos, $color: lc || T.tx });
  const L = (kind, color, label) => ({ kind, color, label });
  const fewL = anyFew ? [L("hollow", T.sub, "Day with few cycles")] : [];
  if (metric === "within") return {
    yTitle: "% of cycles within ideal",
    sets: [line(main(d => d.within_pct), "Within ideal %", col), ref(kpi?.within_pct, "30-day"), ...(anyFew ? [apart(d => d.within_pct)] : [])],
    legend: [L("line", col, "Within ideal % (day)"), L("ref", T.sub, `30-day ${f1(kpi?.within_pct)}%`), ...fewL] };
  if (metric === "mean") {
    const p95c = hexA(col, 0.55), idc = D ? "#fbbf24" : "#b45309", hasIdeal = kpi && !kpi.mixed;
    return {
      yTitle: "Cycle time (s)",
      sets: [line(main(d => d.mean), "Mean CT", col, null, "below"), line(main(d => d.p95), "P95", p95c, [6, 4], "above", T.sub),
             ...(hasIdeal ? [ref(kpi.ideal, "Ideal CT", idc)] : []), ...(anyFew ? [apart(d => d.mean)] : [])],
      legend: [L("line", col, "Mean CT (day)"), L("dashline", p95c, "P95 (day)"),
               ...(hasIdeal ? [L("ref", idc, `Ideal CT ${kpi.ideal}s`)] : []), ...fewL] };
  }
  if (metric === "loss") return {
    yTitle: "Hours lost to slow cycles",
    sets: [{ type: "bar", label: "Hours lost", data: days.map(d => d.loss_hrs), borderRadius: 3, maxBarThickness: 26,
             backgroundColor: days.map(d => (few(d) ? hexA(T.sub, 0.5) : hexA(col, 0.8))),
             $fmt: v => v.toFixed(1), $pos: "above", $color: T.tx }],
    legend: [L("bar", hexA(col, 0.8), "Hours lost (day)"), ...(anyFew ? [L("bar", hexA(T.sub, 0.5), "Day with few cycles")] : [])] };
  return {
    yTitle: "Spread of CT ± (s)",
    sets: [line(main(d => d.sd), "Spread ±s", col), ref(kpi?.sd, "30-day"), ...(anyFew ? [apart(d => d.sd)] : [])],
    legend: [L("line", col, "Spread ±s (day)"), L("ref", T.sub, `30-day ±${f1(kpi?.sd)}s`), ...fewL] };
}

function CtLegendMark({ kind, color }) {
  return (
    <svg width="28" height="12" viewBox="0 0 28 12" aria-hidden="true" style={{ flexShrink: 0 }}>
      {(kind === "line" || kind === "dashline") && (<>
        <line x1="1" y1="6" x2="27" y2="6" stroke={color} strokeWidth="2" strokeDasharray={kind === "dashline" ? "6 4" : undefined} />
        <circle cx="14" cy="6" r="3.2" fill={color} /></>)}
      {kind === "ref" && <line x1="1" y1="6" x2="27" y2="6" stroke={color} strokeWidth="1.5" strokeDasharray="5 4" />}
      {kind === "hollow" && <circle cx="14" cy="6" r="4" fill="none" stroke={color} strokeWidth="1.5" />}
      {kind === "bar" && <rect x="8" y="1" width="12" height="10" rx="2" fill={color} />}
    </svg>);
}

// data labels: the value on every point / bar (operator: "graph me data label")
const ctDrillLabels = {
  id: "ctDrillLabels",
  afterDatasetsDraw(chart) {
    const { ctx, chartArea: a } = chart;
    const n = chart.data.labels.length || 1;
    const size = (a.right - a.left) / n < 26 ? 8 : 9.5;
    chart.data.datasets.forEach((ds, di) => {
      const meta = chart.getDatasetMeta(di);
      if (!ds.$fmt || meta.hidden) return;
      ctx.save();
      ctx.font = `600 ${size}px ${window.Chart.defaults.font.family}`;
      ctx.fillStyle = ds.$color;
      ctx.textAlign = "center";
      meta.data.forEach((el, i) => {
        const v = ds.data[i];
        if (v == null || !el) return;
        ctx.fillText(ds.$fmt(v), el.x, ds.$pos === "below" ? el.y + size + 5 : el.y - 6);
      });
      ctx.restore();
    });
  },
};

function CtKpiDrill({ lineId, lineName, ideal, metric, setMetric, kpi, D, onClose }) {
  // 2026-11-28 (operator: "tiles pe tap karne se jo pop-up open hota hai … time lagta hai … fast
  // open hona chahiye") — the breakdown now comes with the tile figures (ct-kpi?breakdown=1), so
  // the pop-up opens with its figures at once.  Asked separately only if it is not there (an
  // older API).
  const pre = kpi && kpi.breakdown && Array.isArray(kpi.breakdown.by_day) ? kpi.breakdown : null;
  const [res, setRes] = useState({ key: "", data: null, err: null });
  const key = `${lineId}|${ideal}`;
  useEffect(() => {
    if (pre) return undefined;
    let alive = true;
    api.get(`/api/lines/${lineId}/ct-kpi/breakdown?days=30&ideal=${ideal}`, { timeout: 30000 })
       .then(r => { if (alive) setRes({ key, data: r.data, err: null }); })
       .catch(() => { if (alive) setRes({ key, data: null, err: "The breakdown could not be loaded. Close and try again." }); });
    return () => { alive = false; };
  }, [lineId, ideal, key, !pre]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const onKey = e => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const b = pre || (res.key === key ? res.data : null);
  const err = !pre && res.key === key ? res.err : null;
  const m = CT_METRICS.find(x => x.id === metric) || CT_METRICS[0];
  const col = m.c[D ? 0 : 1];
  const T = D ? { bg: "#0b1220", card: "#111a2e", bd: "rgba(148,163,184,0.22)", tx: "#e2e8f0", sub: "#94a3b8", grid: "rgba(255,255,255,0.06)", hl: "rgba(255,255,255,0.05)" }
              : { bg: "#ffffff", card: "#f8fafc", bd: "rgba(15,23,42,0.14)", tx: "#0f172a", sub: "#64748b", grid: "rgba(15,23,42,0.07)", hl: "rgba(15,23,42,0.035)" };
  const f1 = v => (v == null ? "—" : v.toFixed(1)), N = v => ctNum(Math.round(v));

  // day-wise chart: a line for the rates, bars for the hours lost
  const canvasRef = useRef(null), chartRef = useRef(null);
  // 2026-11-28 — the pop-up is drawn first (heading, tabs, findings) and the chart and the two
  // tables a frame later: the tap shows the pop-up at once, also on the slower panels, where
  // building the ~900 table cells in the tap itself held the pop-up back.
  const [full, setFull] = useState(false);
  useEffect(() => {
    let t = 0;
    const f = requestAnimationFrame(() => { t = setTimeout(() => setFull(true), 0); });   // after the first paint
    return () => { cancelAnimationFrame(f); clearTimeout(t); };
  }, []);
  const drawn = useMemo(() => (b ? ctDrillSets(b, metric, kpi, col, T, D) : null), [b, metric, kpi, col, D]); // eslint-disable-line
  useEffect(() => {
    if (!full || !b || !drawn || !canvasRef.current || !window.Chart) return;
    const days = b.by_day || [];
    const labels = days.map(d => dayLabel(d.date));
    const { sets, yTitle } = drawn;
    const cfg = {
      data: { labels, datasets: sets },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        layout: { padding: { top: 4, right: 18 } },        // room for the last data label
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },          // drawn in HTML, matching the marks
          tooltip: { callbacks: {
            afterBody: it => { const d = days[it[0].dataIndex]; if (!d) return "";
              return [`Cycles: ${N(d.n)}`, `Within ideal: ${f1(d.within_pct)}%`, `Slow CT loss: ${d.loss_hrs.toFixed(2)} h (~${N(d.loss_pcs)} pcs)`]; },
            label: t => (t.parsed.y == null ? null : `${t.dataset.label}: ${t.parsed.y.toFixed(metric === "loss" ? 2 : 1)}`),
          } },
        },
        scales: {
          x: { ticks: { color: T.sub, font: { size: 10 }, maxRotation: 0, autoSkip: true }, grid: { display: false } },
          y: { beginAtZero: metric === "loss", grace: "12%", ticks: { color: T.sub, font: { size: 10 } }, grid: { color: T.grid },
               title: { display: true, text: yTitle, color: T.sub, font: { size: 10, weight: "bold" } } },
        },
      },
    };
    if (chartRef.current) chartRef.current.destroy();
    chartRef.current = new window.Chart(canvasRef.current.getContext("2d"),
                                        { type: metric === "loss" ? "bar" : "line", ...cfg, plugins: [ctDrillLabels] });
    return () => { if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; } };
  }, [full, b, drawn, metric, T.sub, T.grid]);

  // a narrow screen (the panel) scrolls the tables sideways: bring the chosen
  // tile's columns into view, next to the frozen first column — both tables to
  // the same place, and kept in step when either is scrolled, so their columns
  // stay one under the other
  const dlgRef = useRef(null);
  useEffect(() => {
    if (!full || !b || !dlgRef.current) return undefined;
    const boxes = [...dlgRef.current.querySelectorAll("[data-ct-tbox]")];
    const h = boxes[0]?.querySelector("th[data-sel]"), first = boxes[0]?.querySelector("th");
    if (h && first && boxes.some(x => x.scrollWidth > x.clientWidth)) {
      const max = Math.min(...boxes.map(x => x.scrollWidth - x.clientWidth));
      const to = Math.max(0, Math.min(h.offsetLeft - first.offsetWidth - 6, max));
      boxes.forEach(x => { x.scrollLeft = to; });
    }
    let busy = false;
    const sync = e => { if (busy) return; busy = true;
      boxes.forEach(x => { if (x !== e.currentTarget) x.scrollLeft = e.currentTarget.scrollLeft; });
      requestAnimationFrame(() => { busy = false; }); };
    boxes.forEach(x => x.addEventListener("scroll", sync, { passive: true }));
    return () => boxes.forEach(x => x.removeEventListener("scroll", sync));
  }, [full, b, metric]);
  const findings = b ? ctFindings(metric, b, kpi) : [];
  const lossAll = b ? (b.by_shift || []).reduce((a, x) => a + x.loss_hrs, 0) : 0;
  // table columns: [title, value(row), metric it belongs to]
  const cols = [
    ["Cycles", r => N(r.n), ""],
    ["Within ideal", r => `${f1(r.within_pct)}%`, "within"],
    ["Mean CT", r => `${f1(r.mean)}s`, "mean"],
    ["P95", r => `${f1(r.p95)}s`, "mean"],
    ["Performance Rate", r => (r.perf == null ? "—" : `${r.perf}%`), "mean"],
    ["Slow CT loss", r => `${r.loss_hrs.toFixed(1)} h`, "loss"],
    ["~Parts", r => N(r.loss_pcs), "loss"],
    ["Spread", r => `±${f1(r.sd)}s`, "stab"],
    [kpi && !kpi.mixed ? `<${kpi.short_cut}s` : "<⅓ CT", r => N(r.short_n), "stab"],
    [kpi && !kpi.mixed ? `>${kpi.long_cut}s` : ">2× CT", r => N(r.long_n), "stab"],
  ];
  // 2026-11-23 (operator: "columns aligned nahi … headings scroll karne par
  // gayab") — both tables use the same fixed column widths, so the columns line
  // up; the day table scrolls inside one box with its heading row and first
  // column frozen (sticky; opaque backgrounds so nothing shows through)
  // 992 px: fits the 1006 px box on a desktop with room for the day box's scrollbar
  const W = [146, 80, 98, 80, 74, 122, 112, 74, 74, 66, 66];
  const tint = (sel, a) => (sel ? `linear-gradient(${hexA(col, a)}, ${hexA(col, a)}), ${T.bg}` : T.bg);
  const th = (sel, first) => ({ padding: "7px 8px", textAlign: first ? "left" : "right", fontSize: 10.5, fontWeight: 800,
                                letterSpacing: ".03em", color: sel ? col : T.sub, whiteSpace: "nowrap",
                                background: tint(sel, D ? 0.16 : 0.09), boxShadow: `inset 0 -1px 0 ${T.bd}`,
                                position: "sticky", top: 0, zIndex: first ? 3 : 2, ...(first ? { left: 0 } : {}) });
  const td = (sel, first) => ({ padding: "6px 8px", textAlign: first ? "left" : "right", fontSize: 12, whiteSpace: "nowrap",
                                fontVariantNumeric: "tabular-nums", color: T.tx, fontWeight: first ? 700 : sel ? 800 : 500,
                                background: first ? T.bg : sel ? hexA(col, D ? 0.10 : 0.06) : "transparent",
                                borderBottom: `1px solid ${T.bd}`, overflow: "hidden", textOverflow: "ellipsis",
                                ...(first ? { position: "sticky", left: 0, zIndex: 1 } : {}) });
  const fewCut = b ? ctFewCut(b.by_day || []) : 0;
  const table = (rows, first, firstLabel, box) => (
    <div data-ct-tbox="" style={{ overflow: "auto", ...box }}>
      {/* exact width, not 100%: the day box's scrollbar would narrow only that table */}
      <table style={{ borderCollapse: "separate", borderSpacing: 0, tableLayout: "fixed",
                      width: W.reduce((a, x) => a + x, 0) }}>
        <colgroup>{W.map((w, i) => <col key={i} style={{ width: w }} />)}</colgroup>
        <thead><tr>
          <th style={th(false, true)}>{firstLabel}</th>
          {cols.map(([t, , g]) => <th key={t} data-sel={g === metric ? "1" : undefined} style={th(g === metric)}>{t}</th>)}
        </tr></thead>
        <tbody>{rows.map(r => (
          <tr key={first(r)} style={first === DAY_ROW && r.n < fewCut ? { opacity: 0.5 } : undefined}>
            <td style={td(false, true)}>{first(r)}</td>
            {cols.map(([t, f, g]) => (
              <td key={t} style={td(g === metric)}>{f(r)}{t === "Slow CT loss" && first === SHIFT_ROW && lossAll > 0
                ? <span style={{ color: T.sub, fontWeight: 500 }}> ({Math.round(100 * r.loss_hrs / lossAll)}%)</span> : null}</td>
            ))}
          </tr>))}
        </tbody>
      </table>
    </div>);
  const sec = { fontSize: 11, fontWeight: 800, letterSpacing: ".06em", color: T.sub, margin: "14px 0 6px" };
  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 10050, background: "rgba(2,6,23,0.62)",
                                    display: "flex", alignItems: "center", justifyContent: "center", padding: 12 }}>
      <div ref={dlgRef} role="dialog" aria-label="CT analysis" onClick={e => e.stopPropagation()} style={{
          width: "min(1040px, 96vw)", maxHeight: "92vh", overflowY: "auto", boxSizing: "border-box",
          background: T.bg, color: T.tx, border: `1px solid ${T.bd}`, borderRadius: 12, padding: "14px 16px 16px",
          boxShadow: "0 24px 60px rgba(0,0,0,.45)", fontFamily: "inherit" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 15, fontWeight: 800 }}>CT analysis · {lineName || `line ${lineId}`}</div>
            <div style={{ fontSize: 11.5, color: T.sub }}>
              Last {kpi?.days || 30} days · production day 08:30 → 08:30 · cycles under 60 s
              {kpi?.mixed ? ` · each cycle against its own model's ideal CT (${f1(kpi.ideal_min)}–${f1(kpi.ideal_max)} s)` : kpi?.ideal ? ` · ideal CT ${kpi.ideal}s` : ""}
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ width: 32, height: 32, borderRadius: 8, border: `1px solid ${T.bd}`,
              background: T.card, color: T.tx, fontSize: 16, cursor: "pointer", flexShrink: 0 }}>✕</button>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 12 }}>
          {CT_METRICS.map(x => { const on = x.id === metric, c = x.c[D ? 0 : 1];
            return (<button key={x.id} onClick={() => setMetric(x.id)} style={{
                padding: "6px 12px", borderRadius: 8, fontSize: 12.5, fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                border: `1px solid ${on ? c : T.bd}`, background: on ? hexA(c, D ? 0.18 : 0.10) : "transparent", color: on ? c : T.sub }}>
              {x.label}</button>); })}
        </div>
        {err && <div style={{ marginTop: 14, color: D ? "#fca5a5" : "#b91c1c", fontSize: 13 }}>{err}</div>}
        {!b && !err && <div style={{ marginTop: 14, color: T.sub, fontSize: 13 }}>Loading…</div>}
        {b && (<>
          {findings.length > 0 && (
            <div style={{ marginTop: 12, padding: "8px 12px", borderRadius: 8, background: T.card, border: `1px solid ${T.bd}`,
                          borderLeft: `3px solid ${col}` }}>
              {findings.map((x, i) => (
                <div key={i} style={{ fontSize: 12.5, lineHeight: 1.6,
                     color: x.tone > 0 ? (D ? "#4ade80" : "#15803d") : x.tone < 0 ? (D ? "#f87171" : "#b91c1c") : T.tx }}>• {x.t}</div>))}
            </div>)}
          <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap", margin: "14px 0 6px" }}>
            <div style={{ ...sec, margin: 0, flex: 1 }}>DAY-WISE TREND</div>
            {drawn && drawn.legend.map(x => (
              <span key={x.label} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 11.5, color: T.sub }}>
                <CtLegendMark kind={x.kind} color={x.color} />{x.label}</span>))}
          </div>
          <div style={{ position: "relative", height: 250 }}><canvas ref={canvasRef} /></div>
          {full && (<>
          <div style={sec}>SHIFT-WISE</div>
          {table(b.by_shift || [], SHIFT_ROW, "Shift")}
          <div style={sec}>DAY BY DAY (latest first)</div>
          {table([...(b.by_day || [])].reverse(), DAY_ROW, "Production day", { maxHeight: 300 })}
          </>)}
          {full && (b.by_day || []).some(d => d.n < fewCut) && (
            <div style={{ fontSize: 11, color: T.sub, marginTop: 6 }}>
              Grey: days with fewer than {ctNum(Math.ceil(fewCut))} cycles (a quarter of a normal day: a Sunday,
              a short run or the edge of the 30 days). They are shown apart on the chart and left out of best / worst.
            </div>)}
        </>)}
      </div>
    </div>
  );
}
const SHIFT_ROW = r => SHIFT_NAME(r.shift);
const DAY_ROW = r => dayLabel(r.date);

// ─── CT distribution histogram (last 30-day density, 0.1 s buckets) ──
// Rendered into the chart card when `chartMode === "histogram"`.  Bars
// are coloured green/amber/red by their CT value vs ideal, and the
// global peak bucket is highlighted in yellow.  2026-11-23: the KPI tile
// (CtKpiPanel) sits in the empty part of the plot.
function CtDistributionChart({ data, kpi, kpiIdeal, lineId, lineName, idealCt, bgDeep, border, text, textMut, textSub, D, chartReady }) {
  const [drill, setDrill] = useState(null);        // metric of the open tile pop-up
  const closeDrill = useCallback(() => setDrill(null), []);
  const canvasRef = useRef(null);
  const chartRef  = useRef(null);
  const [room, setRoom] = useState(null);

  useEffect(() => {
    if (!chartReady || !canvasRef.current || !window.Chart) return;
    if (!data || !data.buckets?.length) {
      if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; }
      return;
    }

    const buckets = data.buckets;
    const labels  = buckets.map(b => b.ct.toFixed(1));
    const counts  = buckets.map(b => b.count);
    const xSpan   = buckets[buckets.length - 1].ct - buckets[0].ct;
    const xStep   = xSpan > 120 ? 20 : xSpan > 50 ? 10 : xSpan > 20 ? 5 : 2;

    // Bar colour per bucket — green below ideal, amber on, red above.
    // Peak bucket shows in solid yellow regardless so the operator can
    // locate the operating mode at a glance.
    const peak   = data.peak_bucket;
    const colors = buckets.map(b => {
      if (Math.abs(b.ct - peak) < 0.05) return "#fbbf24";
      if (b.ct > ctLimit(idealCt) + 0.05) return "rgba(239,68,68,0.85)";   // 2026-12-18: + 0.1 s tolerance
      if (b.ct < idealCt - 0.05)        return "rgba(34,197,94,0.85)";
      return "rgba(245,158,11,0.85)";
    });

    const cfg = {
      type: "bar",
      data: {
        labels,
        datasets: [{
          label: "Cycles",
          data: counts,
          backgroundColor: colors,
          borderWidth: 0,
          borderRadius: 1,
          categoryPercentage: 0.95,
          barPercentage: 0.95,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        // 2026-11-25 (operator: "plot area chauda, y-axis name ke left-right
        // bahut space; values ka font chhota") — no side padding, no tick
        // marks (8 px each), tick values 9 px (were 10), axis names 9 px
        layout: { padding: { top: 3, bottom: 1, left: 0, right: 2 } },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: "rgba(15,23,41,.95)",
            borderColor: "rgba(59,130,246,.5)",
            borderWidth: 1,
            padding: 8,
            titleFont: { weight: 800, size: 12 },
            bodyFont: { size: 11, family: "monospace" },
            callbacks: {
              title: i => `CT ${labels[i[0].dataIndex]}s`,
              label: t => `${t.parsed.y.toLocaleString()} cycles`,
            },
          },
          // Ideal-CT vertical guide via annotation-like fake dataset is
          // overkill — just paint it onto the canvas after render via
          // Chart.js's afterDraw plugin.
        },
        scales: {
          x: {
            ticks: {
              color: textMut, font: { size: 9, family: "monospace" }, padding: 3,
              maxRotation: 0,
              // 2026-11-20 — autoSkip picked every n-th 0.1 s bucket and almost
              // none of those is a whole second, so the panel showed only "0s".
              // Now: a label every 2/5/10/20 s (by the data's span), null =
              // no tick and no grid line for the other buckets.
              autoSkip: false,
              callback(value) {
                const v = parseFloat(this.getLabelForValue(value));
                const r = Math.round(v);
                return (Math.abs(v - r) < 0.05 && r % xStep === 0) ? `${r}s` : null;
              },
            },
            grid: { color: "rgba(255,255,255,0.03)", drawTicks: false },
            // 2026-11-22 (operator) — axis names
            title: { display: true, text: "Cycle time (s)", color: textMut, padding: { top: 1, bottom: 0 },
                     font: { size: 9, weight: "bold" } },
          },
          y: {
            beginAtZero: true,
            ticks: {
              color: textMut, font: { size: 9, family: "monospace" }, padding: 3,
              callback: v => v.toLocaleString(),
            },
            grid: { color: "rgba(255,255,255,0.04)", drawTicks: false },
            title: { display: true, text: "No. of cycles", color: textMut, padding: { top: 0, bottom: 1 },
                     font: { size: 9, weight: "bold" } },
          },
        },
      },
      plugins: [{
        id: "idealAndMedianLines",
        afterDraw(chart) {
          // 2026-11-23 — the values of the latest update (the plugin object is
          // kept from the first render, so its closure would be stale)
          const { labels, buckets, counts, idealCt, D } = chart.$live;
          const xScale = chart.scales.x;
          const yScale = chart.scales.y;
          const ctx = chart.ctx;
          const obst = [];                 // guide lines + labels: the KPI tile keeps clear
          chart.$obst = obst;
          // 2026-05-18-r11 — theme-aware fill colors so the "ideal"
          // and "median" labels are readable in light mode (amber on
          // white was too pale; switched to dark amber).
          const idealColor  = D ? "#fbbf24" : "#b45309";
          const idealStroke = D ? "rgba(251,191,36,0.75)" : "rgba(180,83,9,0.85)";
          const medColor    = D ? "#a855f7" : "#7e22ce";
          const medStroke   = D ? "rgba(168,85,247,0.85)" : "rgba(126,34,206,0.9)";

          // ── Ideal CT vertical guide ──
          const idx = labels.findIndex(l => Math.abs(parseFloat(l) - idealCt) < 0.05);
          if (idx >= 0) {
            const xPx = xScale.getPixelForValue(idx);
            ctx.save();
            ctx.strokeStyle = idealStroke;
            ctx.lineWidth   = 1.4;
            ctx.setLineDash([5, 4]);
            ctx.beginPath();
            ctx.moveTo(xPx, yScale.top);
            ctx.lineTo(xPx, yScale.bottom);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = idealColor;
            ctx.font      = "bold 9px monospace";
            ctx.fillText(`Ideal ${Number(idealCt).toFixed(2)}s`, xPx + 4, yScale.top + 11);
            obst.push({ x1: xPx - 2, x2: xPx + 2, y1: yScale.top, y2: yScale.bottom },
                      { x1: xPx, x2: xPx + 6 + ctx.measureText(`Ideal ${Number(idealCt).toFixed(2)}s`).width,
                        y1: yScale.top + 1, y2: yScale.top + 14 });
            ctx.restore();
          }

          // ── 2026-05-18-r9 — Median CT vertical guide ──
          // Operator spec from sample.docx: "Monthly histographical
          // graoh ith median ct line".  Walk buckets in ct order,
          // accumulate counts, mark the bucket where cumulative count
          // crosses 50% of total — that ct is the population median.
          const total = counts.reduce((a, b) => a + b, 0);
          if (total > 0) {
            let acc = 0, medIdx = -1;
            for (let i = 0; i < buckets.length; i++) {
              acc += buckets[i].count;
              if (acc >= total / 2) { medIdx = i; break; }
            }
            if (medIdx >= 0) {
              const medCt = buckets[medIdx].ct;
              const xPxM  = xScale.getPixelForValue(medIdx);
              ctx.save();
              ctx.strokeStyle = medStroke;
              ctx.lineWidth   = 1.4;
              ctx.setLineDash([3, 3]);
              ctx.beginPath();
              ctx.moveTo(xPxM, yScale.top);
              ctx.lineTo(xPxM, yScale.bottom);
              ctx.stroke();
              ctx.setLineDash([]);
              ctx.fillStyle = medColor;
              ctx.font      = "bold 9px monospace";
              ctx.fillText(`Median ${medCt.toFixed(1)}s`,
                            xPxM + 4, yScale.top + 24);
              obst.push({ x1: xPxM - 2, x2: xPxM + 2, y1: yScale.top, y2: yScale.bottom },
                        { x1: xPxM, x2: xPxM + 6 + ctx.measureText(`Median ${medCt.toFixed(1)}s`).width,
                          y1: yScale.top + 14, y2: yScale.top + 27 });
              ctx.restore();
            }
          }
        },
      }, {
        // 2026-11-23 — find the empty box for the KPI tile after every draw
        // (data, resize).  No box because the bars are too tall: raise the
        // y-axis once, just enough (kpiHeadroom), so the top band is free;
        // still no box after that: put the axis back (no tile, chart as is).
        id: "ctKpiRoom",
        afterDraw(chart) {
          // 2026-11-25 — small card (panel): the column of four first; no
          // room for it: the 2 x 2 compact tile (with the raised axis if needed)
          const small = chart.chartArea && kpiSmall(chart.chartArea);
          const mode = small ? "compact" : "grid";
          const r = (small && fitKpiRoom(chart, "col")) || fitKpiRoom(chart, mode);
          const y = chart.options.scales.y;
          const later = fn => requestAnimationFrame(() => { if (chart.canvas) { fn(); chart.update("none"); } });
          if (!r && !chart.$kpiHead) {
            chart.$kpiHead = 1;
            const ymax = kpiHeadroom(chart, mode);
            if (ymax) later(() => { y.max = ymax; y.ticks.includeBounds = false; });
          } else if (!r && chart.$kpiHead === 1 && y.max != null) {
            chart.$kpiHead = 2;
            later(() => { delete y.max; y.ticks.includeBounds = true; });
          }
          chart.$onRoom?.(r);
        },
      }],
    };

    const live = { labels, buckets, counts, idealCt, D };
    const onRoom = r => setRoom(p => (p && r && p.x === r.x && p.y === r.y && p.w === r.w && p.h === r.h
                                      && p.side === r.side && p.mode === r.mode) || (!p && !r) ? p : r);
    if (chartRef.current) {
      chartRef.current.$live   = live;
      chartRef.current.$kpiHead = 0;              // fresh options: no raised y-axis
      chartRef.current.data    = cfg.data;
      chartRef.current.options = cfg.options;
      chartRef.current.update("none");
    } else {
      const ch = new window.Chart(canvasRef.current.getContext("2d"), {
        ...cfg, plugins: cfg.plugins.map(p => ({ ...p, beforeInit(c) { c.$live = live; c.$onRoom = onRoom; } })),
      });
      chartRef.current = ch;
    }
  }, [data, idealCt, chartReady, D]);

  useEffect(() => () => {
    if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; }
  }, []);

  if (!data || !data.buckets?.length) {
    return (
      <div style={{
        position: "absolute", inset: 8, display: "flex",
        alignItems: "center", justifyContent: "center",
        color: textMut, fontSize: 13,
      }}>
        CT histogram — no cycle data in the last 30 days
      </div>
    );
  }

  return (
    <div style={{ position: "absolute", top: 5, left: 6,               // 2026-11-25: was 8 / 12 (wider, taller plot)
                   width: "calc(100% - 12px)", height: "calc(100% - 11px)" }}>
      {/* Header strip — total count + peak.
          2026-05-18-r11 — theme-aware background + text colour so the
          chip is legible in light mode too (was dark-text-on-dark
          semi-transparent bg → invisible in light mode). */}
      {/* 2026-11-17 (operator: "kuchh overlap hai") — the "N cycles · peak"
          strip inside the chart was removed on the Control Board View: in the
          narrow 9:16 card it wrapped onto the bars and the ideal / median
          labels, and the card title already shows the same numbers. */}
      <canvas ref={canvasRef} style={{ width: "100%", height: "100%" }} />
      {room && kpi?.n > 0 && (
        <CtKpiPanel k={kpi} room={room} D={D}
                    border={border} text={text} textSub={textSub}
                    onPick={lineId != null && kpiIdeal != null ? setDrill : undefined} />
      )}
      {drill && createPortal(
        <CtKpiDrill lineId={lineId} lineName={lineName} ideal={kpiIdeal} metric={drill} setMetric={setDrill}
                    kpi={kpi} D={D} onClose={closeDrill} />, document.body)}
    </div>
  );
}

// ─── Chart.js event position under CSS zoom (2026-10-31) ─────────
// Under CSS zoom (the LAN panel zoom, PanelZoom in App.jsx) the browser
// reports offsetX/Y in on-screen px while Chart.js expects chart px, so
// a tap on the CT graph picked the wrong cycle (on the 0.958-zoom panel
// the right-hand dots opened the previous cycle's video). Divide by the
// zoom — the on-screen / chart area ratio, which also holds when the
// dashboard is rotated 90°. No-op when there is no zoom.
const zoomEventPlugin = {
  id: "zoomEventFix",
  beforeEvent(chart, args) {
    const e = args.event, n = e && e.native;
    if (!n || !chart.width || !chart.height) return;
    const r = chart.canvas.getBoundingClientRect();
    const z = Math.sqrt((r.width * r.height) / (chart.width * chart.height));
    if (!z || Math.abs(z - 1) < 0.005) return;
    if (n.offsetX != null && !(n.touches || n.changedTouches)) {
      e.x = n.offsetX / z; e.y = n.offsetY / z;
    } else {
      // Touch events carry no offsetX; map from the screen box (not rotated).
      const t = (n.changedTouches && n.changedTouches[0]) || (n.touches && n.touches[0]);
      const k = r.width / chart.width;
      if (!t || Math.abs(r.height / chart.height - k) > 0.02) return;
      e.x = (t.clientX - r.left) / k; e.y = (t.clientY - r.top) / k;
    }
    args.inChartArea = chart.isPointInArea(e);
  },
};

// ─── Mini production bar chart for the 9:16 quad grid (r9) ───────
// One reusable Chart.js wrapper for Weekly + Monthly mini-views in
// the portrait 2×2 chart panel.  `mode` controls aggregation:
//   "weekly"  — rolling last 7 days, each bar = that day's own total
//               (non-cumulative).  Maps the operator's sample.docx box
//               "Weekly Graph plan vs actual no cummulative".
//   "monthly" — current month, week-wise cumulative (W1, W1+W2, ...).
//               Maps "Monthly plan va actual cumulative ok".
// Plan = blue dashed reference line, Actual = green/red bars.
function MiniProductionChart({ mode, history, dark, chartReady }) {
  const canvasRef = useRef(null);
  const chartRef  = useRef(null);

  useEffect(() => {
    if (!chartReady || !canvasRef.current || !window.Chart) return;
    if (!history || history.length === 0) {
      if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; }
      return;
    }

    let labels = [], barData = [], planData = [];

    if (mode === "weekly") {
      const today = new Date();
      for (let i = 6; i >= 0; i--) {
        const d = new Date(today);
        d.setDate(today.getDate() - i);
        const k = d.toISOString().slice(0, 10);
        const e = history.find(r => r.record_date === k);
        labels.push(d.toLocaleDateString("en-IN", { day:"numeric", month:"short" }));
        barData.push(Number(e?.total_actual) || 0);
        planData.push(Number(e?.total_plan)   || 0);
      }
    } else if (mode === "monthly") {
      const now = new Date();
      const yr = now.getFullYear(), mo = now.getMonth();
      const monthHist = history.filter(d => {
        const dt = new Date(d.record_date);
        return dt.getFullYear() === yr && dt.getMonth() === mo;
      });
      const byWeek = {};
      for (const d of monthHist) {
        const dt = new Date(d.record_date);
        const wk = `W${Math.ceil(dt.getDate() / 7)}`;
        if (!byWeek[wk]) byWeek[wk] = { plan: 0, actual: 0 };
        byWeek[wk].plan   += Number(d.total_plan)   || 0;
        byWeek[wk].actual += Number(d.total_actual) || 0;
      }
      let cp = 0, ca = 0;
      for (const wk of Object.keys(byWeek).sort()) {
        cp += byWeek[wk].plan; ca += byWeek[wk].actual;
        labels.push(wk); planData.push(cp); barData.push(ca);
      }
    }

    // 2026-05-18-r11 — Colour palette change per operator spec:
    // "weekly monthly graph ki target line ka colour red yellow kr de
    // or actual ka green kr do".  Bars ALWAYS green (no longer
    // red-on-shortfall), and the Plan/target line switches from
    // blue → amber (#fbbf24, same yellow used for the ideal-CT
    // reference line on the histogram so the operator's eye has a
    // consistent "this is a target" cue across all four panels).
    const RUN  = "#22c55e";    // green — actual bars
    const AMB  = "#fbbf24";    // amber/yellow — plan/target line
    const txt  = dark ? "#c8d3e8" : "#1e293b";
    const txtMut = dark ? "#8092af" : "#475569";
    const grid = dark ? "rgba(255,255,255,0.06)" : "rgba(0,0,0,0.06)";

    // Bars uniformly green (translucent fill + solid border for crisp
    // edges).  Old behaviour painted RED when actual<plan, but the
    // operator wants the Plan line itself to be the colour-coded
    // reference — bars stay green regardless.
    const barColors  = barData.map(() => `${RUN}bb`);
    const barBorders = barData.map(() => RUN);

    // r10 — value-on-bar plugin so the operator can read each day's
    // actual count without hovering.  Tooltip kept for plan compare.
    const topLabelPlugin = {
      id: "miniTopLabels",
      afterDatasetsDraw(chart) {
        const { ctx: c } = chart;
        const meta = chart.getDatasetMeta(0);   // bar dataset
        if (!meta || meta.hidden) return;
        meta.data.forEach((bar, j) => {
          const v = barData[j];
          if (v == null || v === 0) return;
          c.save();
          c.font = "800 10px 'Segoe UI', sans-serif";
          c.fillStyle = txt;
          c.textAlign = "center";
          c.textBaseline = "bottom";
          const label = v >= 1000 ? `${(v/1000).toFixed(1)}k` : String(v);
          c.fillText(label, bar.x, bar.y - 3);
          c.restore();
        });
      },
    };

    const cfg = {
      type: "bar",
      data: {
        labels,
        datasets: [
          { type: "bar",  label: "Actual", data: barData,
            backgroundColor: barColors, borderColor: barBorders,
            borderWidth: 1.5, borderRadius: 4, order: 2,
            barPercentage: 0.85, categoryPercentage: 0.85 },
          { type: "line", label: "Plan (target)", data: planData,
            borderColor: AMB, borderWidth: 2.5, borderDash: [7, 4],
            pointRadius: 3.5, pointBackgroundColor: AMB,
            pointBorderColor: dark ? "#060912" : "#ffffff",
            pointBorderWidth: 1.2,
            tension: 0.25, fill: false, order: 1 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        layout: { padding: { top: 22, bottom: 2, left: 6, right: 8 } },
        interaction: { intersect: false, mode: "index" },
        plugins: {
          legend: {
            display: true, position: "top", align: "end",
            labels: { color: txtMut, boxWidth: 10, boxHeight: 8,
                      font: { size: 10, weight: 700 }, usePointStyle: true,
                      padding: 6 },
          },
          tooltip: {
            backgroundColor: "rgba(15,23,41,.95)",
            borderColor: "rgba(59,130,246,.5)",
            borderWidth: 1, padding: 9,
            titleFont: { weight: 800, size: 12 },
            bodyFont: { size: 11, family: "monospace" },
            callbacks: {
              title: items => items[0].label,
              label: c => {
                const v = c.parsed.y;
                const lbl = c.dataset.label;
                if (lbl === "Actual" && planData[c.dataIndex] > 0) {
                  const pct = (v / planData[c.dataIndex] * 100).toFixed(1);
                  return ` ${lbl}: ${v.toLocaleString()} pcs  (${pct}%)`;
                }
                return ` ${lbl}: ${v.toLocaleString()} pcs`;
              },
            },
          },
        },
        scales: {
          x: { ticks: { color: txt, font: { size: 10, weight: 700 }, maxRotation: 0 },
               grid: { color: grid, drawBorder: false } },
          y: { beginAtZero: true,
               ticks: { color: txt, font: { size: 10, weight: 700 },
                        callback: v => v >= 1000 ? `${(v/1000).toFixed(1)}k` : v,
                        maxTicksLimit: 5 },
               grid: { color: grid, drawBorder: false } },
        },
      },
      plugins: [topLabelPlugin],
    };

    if (chartRef.current) {
      chartRef.current.data    = cfg.data;
      chartRef.current.options = cfg.options;
      chartRef.current.update("none");
    } else {
      chartRef.current = new window.Chart(canvasRef.current.getContext("2d"), cfg);
    }
  }, [mode, history, dark, chartReady]);

  useEffect(() => () => {
    if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; }
  }, []);

  if (!history || history.length === 0) {
    return (
      <div style={{
        position: "absolute", inset: 8, display: "flex",
        alignItems: "center", justifyContent: "center",
        color: dark ? "#dde4ef" : "#1e293b", fontSize: 11,
        fontStyle: "italic",
      }}>
        {mode === "weekly" ? "Weekly" : "Monthly"} data loading…
      </div>
    );
  }

  return (
    <div style={{ position: "absolute", inset: 4 }}>
      <canvas ref={canvasRef} style={{ width: "100%", height: "100%" }} />
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
// 2026-08-07 — WELD MONITOR tile.  One per machine on the line: draws that
// machine's weld CURRENT and VOLTAGE trace with the spec band from
// mes_weld_master.  Machines with no weld card configured render an empty
// plot area instead — the operator asked to keep a slot for every machine so
// the grid mirrors the line, and fill them in as cards get wired.
// Read-only: the data comes from GET /api/weld/live, nothing is written.
// ─────────────────────────────────────────────────────────────
function WeldTile({ machineName, payload, chartReady, D, bgDeep, border, text, textSub, textMut }) {
  const canvasRef = useRef(null);
  const chartRef  = useRef(null);
  const readings  = payload?.readings || [];
  const spec      = payload?.spec     || {};
  const latest    = payload?.latest   || null;

  useEffect(() => {
    if (!chartReady || !canvasRef.current || !window.Chart) return;
    if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; }
    if (!readings.length) return;

    // X axis = part count when the poller captured one, else the weld
    // sequence — same choice the standalone Weld Monitor page makes.
    const labels = readings.map(r => r.part_count ?? r.weld_seq ?? "");
    const cur    = readings.map(r => (r.weld_current == null ? null : Number(r.weld_current)));
    const volt   = readings.map(r => (r.weld_voltage == null ? null : Number(r.weld_voltage)));
    const hasVolt = volt.some(v => v != null);

    const ds = [{
      label: "Current (A)", data: cur, borderColor: "#38bdf8",
      backgroundColor: "transparent", borderWidth: 2, pointRadius: 0,
      tension: 0.25, spanGaps: true, yAxisID: "yA",
    }];
    if (hasVolt) ds.push({
      label: "Voltage (V)", data: volt, borderColor: "#f59e0b",
      backgroundColor: "transparent", borderWidth: 2, pointRadius: 0,
      tension: 0.25, spanGaps: true, yAxisID: "yV",
    });

    chartRef.current = new window.Chart(canvasRef.current.getContext("2d"), {
      type: "line",
      data: { labels, datasets: ds },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: hasVolt, labels: { color: textMut, boxWidth: 10, font: { size: 9 } } },
          tooltip: { enabled: true },
        },
        scales: {
          x: { ticks: { color: textMut, font: { size: 8 }, maxTicksLimit: 6 },
               grid:  { color: D ? "rgba(255,255,255,.05)" : "rgba(0,0,0,.05)" } },
          yA: { position: "left",
                // Keep the spec window visible even when the trace sits inside it.
                suggestedMin: spec?.current?.min != null ? Number(spec.current.min) - 40 : undefined,
                suggestedMax: spec?.current?.max != null ? Number(spec.current.max) + 60 : undefined,
                ticks: { color: "#38bdf8", font: { size: 8 } },
                grid:  { color: D ? "rgba(255,255,255,.05)" : "rgba(0,0,0,.05)" } },
          ...(hasVolt ? { yV: { position: "right",
                ticks: { color: "#f59e0b", font: { size: 8 } },
                grid:  { drawOnChartArea: false } } } : {}),
        },
      },
    });
    return () => { if (chartRef.current) { chartRef.current.destroy(); chartRef.current = null; } };
  }, [readings, spec, chartReady, D, textMut]);

  const hasData = readings.length > 0;
  return (
    <div style={{ background: bgDeep, border: `1px solid ${border}`, borderRadius: 8,
                  display: "flex", flexDirection: "column", minHeight: 0, overflow: "hidden" }}>
      <div style={{ padding: "5px 9px", borderBottom: `1px solid ${border}`,
                    display: "flex", alignItems: "center", justifyContent: "space-between",
                    gap: 8 }}>
        <span style={{ fontSize: 10, fontWeight: 800, color: text, letterSpacing: ".03em",
                       overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {machineName}
        </span>
        {hasData && latest && (
          <span style={{ fontSize: 10, fontWeight: 900, fontFamily: "monospace",
                         color: latest.is_ng ? "#ef4444" : "#22c55e", whiteSpace: "nowrap" }}>
            {latest.weld_current != null ? `${Number(latest.weld_current).toFixed(0)} A` : "— A"}
            {latest.weld_voltage != null ? ` · ${Number(latest.weld_voltage).toFixed(1)} V` : ""}
          </span>
        )}
      </div>
      <div style={{ flex: 1, minHeight: 90, position: "relative", padding: 4 }}>
        {hasData
          ? <canvas ref={canvasRef} style={{ width: "100%", height: "100%" }} />
          : <div style={{ position: "absolute", inset: 0, display: "flex",
                          alignItems: "center", justifyContent: "center",
                          color: textMut, fontSize: 10, fontStyle: "italic",
                          textAlign: "center", padding: "0 10px" }}>
              No weld card configured for this machine
            </div>}
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
// 2026-11-07 — CONTROL BOARD VIEW (pilot: YNC-SS).  A COPY of Fullscreen.jsx
// (the live MANAGEMENT line dashboard), re-laid-out per the operator's sheet
// "Rev. Control Board View" — "Control Board Document Merging with Dx
// Management Dashboard":
//   header · KPI band (gauges, Production / Cycle / Takt, Loss Distribution,
//   Poka-Yoke + Sensor Health) · shift timeline · hourly table · CT graph +
//   CT distribution · board documents (Track Record, Yamazumi, 4M Change →
//   Operator Status, Defect Record, Safety Chart — ControlBoardViewDocs.jsx).
// Daily / Weekly Plan-vs-Actual charts are dropped (crossed out on the sheet).
// Fullscreen.jsx itself is NOT touched (operator rule: never change the live
// MANAGEMENT dashboard); this file has its own route /control-board-view/:line.
// One layout only (the 9:16 board): a portrait screen fits it on one page,
// other screens scroll; "Rotate" turns it for a vertical TV with a landscape
// output.  Its theme / rotate choices are kept apart from the live dashboard.
// 2026-11-20 (operator, with a sketch): the final-process CT graph shows the last
// 25 cycles (was 30) and keeps its spacing per cycle, so it is 25/30 as wide as
// before: 2.6/3.6 x 25/30 = 60.2 % of the row.  The hourly table above it is cut to
// the same width, and the CT distribution takes the rest of the width and the
// height of both rows (hourly + CT graph) on the right.
const CT_WINDOW = 25;
const CT_LEFT_PCT = 60.2;
// 2026-11-20 — hourly table: narrow label / total columns, one row height for
// PLAN, OK/Alarm and ACTUAL, and a minimum slot width (below it the table
// scrolls sideways instead of the numbers running into each other).
const HR_METRIC_W = 54;
const HR_TOTAL_W  = 64;
const HR_SLOT_MIN = 44;
const HR_ROW_H    = 34;

export default function ControlBoardView() {
  // 2026-08-11 — the URL may be "/fullscreen/YHB-SS.MANAGEMENT" or the plain
  // numeric id.  Numeric is used as-is (no extra request), so every existing
  // bookmark and wall display is untouched; a named URL costs one tiny
  // anonymous lookup, and the backend strips the ".MANAGEMENT" suffix itself.
  const { lineId: _urlRef } = useParams();      // `lineRef` is taken (a useRef below)
  const urlLineRef = _urlRef || "YNC-SS";        // pilot line when the URL names none
  const [resolvedId, setResolvedId] = useState(
    /^\d+$/.test(urlLineRef || "") ? urlLineRef : null);
  useEffect(() => {
    if (/^\d+$/.test(urlLineRef || "")) { setResolvedId(urlLineRef); return; }
    let stop = false;
    fetch(`/api/lines/resolve-ref/${encodeURIComponent(urlLineRef || "")}`)
      .then(r => r.ok ? r.json() : null)
      .then(j => { if (!stop && j?.line_id) setResolvedId(String(j.line_id)); })
      .catch(() => { /* unknown name — page shows its normal empty state */ });
    return () => { stop = true; };
  }, [urlLineRef]);
  const lineId = resolvedId;
  // 2026-10-10 — a line whose final is a combined machine (YRA-SA-6WAY FINAL =
  // Mag Weld robot 1 + 2) shows one CT chart per robot.  Every other line gets
  // [] here and keeps its normal chart.
  const [comboMembers, setComboMembers] = useState([]);
  useEffect(() => {
    if (!lineId) return undefined;
    let stop = false;
    api.get(`/api/lines/${lineId}/combined-members`)
      .then(r => { if (!stop) setComboMembers(Array.isArray(r.data) ? r.data : []); })
      .catch(() => { if (!stop) setComboMembers([]); });
    return () => { stop = true; };
  }, [lineId]);
  const [dark, setDark]      = useState(() => localStorage.getItem("cbv_theme") !== "light");
  // Orientation — "portrait" (9:16 grid) vs "landscape" (16:9 grid).
  //
  // 2026-05-18-r8 — TWO-AXIS ORIENTATION MODEL.
  //
  // The previous revisions kept conflating two distinct ideas:
  //   (a) LAYOUT type  — which CSS grid template renders (3-col×6-row
  //       portrait vs 1-col×4-row landscape).  Picked by `isPortrait`.
  //   (b) ROTATION     — whether to CSS-rotate the entire dashboard
  //       90° so it can fill a vertically-mounted screen whose OS
  //       still publishes a landscape viewport.  Picked by
  //       `needsRotation` (further below).
  //
  // The natural mapping for (a) is: viewport portrait → portrait
  // layout, viewport landscape → landscape layout.  No rotation is
  // needed when the layout already matches the viewport's shape; the
  // grid fills the viewport naturally.
  //
  // Rotation only kicks in when there's a MISMATCH between the
  // operator-selected layout and the viewport shape — i.e. the user
  // toggled to portrait layout while their browser is still landscape
  // (because their 16:9 screen is mounted vertically and OS hasn't
  // auto-rotated the viewport).  This covers the operator's previous
  // "16:9 CALL KRU TOH POTRAIT VAALA AAYE" request without forcing
  // every desktop dev to see sideways content.
  const _detectOrient = () =>
    (typeof window !== "undefined" && window.innerHeight > window.innerWidth)
      ? "portrait" : "landscape";
  const [orientation, setOrientation] = useState(_detectOrient);   // eslint-disable-line no-unused-vars
  // Control Board View: always the 9:16 board layout.  `rotateTv` = turn it
  // 90° for a vertically-mounted TV whose output is landscape.
  const isPortrait = true;
  const [rotateTv, setRotateTv] = useState(() => {
    try { return localStorage.getItem("cbv_rotate") === "1"; } catch { return false; }
  });
  useEffect(() => { try { localStorage.setItem("cbv_rotate", rotateTv ? "1" : "0"); } catch { /* private mode */ } }, [rotateTv]);
  const [vpW, setVpW] = useState(() => (typeof window !== "undefined" ? window.innerWidth : 1080));
  // 2026-11-20 — true once the board documents size their rows to the drawn
  // Track Record / Safety sheets: their row then takes only that height and the
  // CT graph row above gets the rest (no blank under the sheets).
  const [docsFit, setDocsFit] = useState(false);
  useEffect(() => {
    const f = () => setVpW(window.innerWidth);
    window.addEventListener("resize", f);
    return () => window.removeEventListener("resize", f);
  }, []);
  // 2026-09-07 — LAN interactive-panel build only (&lan=1 marker, persisted to
  // sessionStorage by getApkInfo): give the lower chart band (Weekly Plan-vs-
  // Actual + CT Distribution) more height. No effect on phones / the internet
  // app / any other page.
  const isLanPanel = (() => { try { return sessionStorage.getItem("tbdi_lan") === "1"; } catch { return false; } })();

  // Live viewport tracking — needed to compute `needsRotation` below.
  // We track viewport-is-portrait separately because the user can
  // manually toggle `orientation` independently of the viewport shape.
  const [viewportPortrait, setViewportPortrait] = useState(() =>
    typeof window !== "undefined" && window.innerHeight > window.innerWidth);

  // Rotation flag: true only when the operator-selected layout
  // direction is the OPPOSITE of the viewport's natural orientation.
  // - viewport landscape + isPortrait=true  → rotate (vertical-mount case)
  // - viewport portrait  + isPortrait=false → rotate (manual landscape on portrait browser)
  // - everything else: layout fits viewport natively, no rotation.
  const needsRotation = rotateTv && !viewportPortrait;
  // one screen (portrait TV / rotated TV): everything fits the viewport;
  // anything else (desktop, phone): the page scrolls, documents get room
  const fitScreen = needsRotation || (viewportPortrait && vpW >= 700);

  // 2026-05-18-r13 — Auto-correct orientation ONLY when the viewport
  // actually FLIPS shape (landscape↔portrait).  Earlier this ran on
  // every resize event, including same-shape resizes (scrollbar
  // appear, devtools open, browser frame nudge…), which then
  // overwrote the operator's manual toggle: "toggle krta hu to ye h
  // jata h vertical se landscape".  Now the ref tracks the last
  // observed viewport shape; orientation only auto-snaps when the
  // shape genuinely flips.  Manual toggles survive indefinitely
  // (until the operator rotates the screen / window).
  const prevVpShapeRef = useRef(
    typeof window !== "undefined" && window.innerHeight > window.innerWidth);
  useEffect(() => {
    const onResize = () => {
      const vp = window.innerHeight > window.innerWidth;
      setViewportPortrait(prev => prev === vp ? prev : vp);
      if (prevVpShapeRef.current !== vp) {
        prevVpShapeRef.current = vp;
        setOrientation(vp ? "portrait" : "landscape");
      }
    };
    onResize();
    window.addEventListener("resize", onResize);
    window.addEventListener("orientationchange", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      window.removeEventListener("orientationchange", onResize);
    };
  }, []);

  // Keyboard shortcut R: toggle orientation (manual override).  Skip
  // when focus is in an input/textarea/contenteditable so admin notes
  // don't accidentally rotate the screen mid-typing.  The next resize
  // event will re-sync to viewport — this is intentional, the override
  // is one-shot.
  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== "r" && e.key !== "R") return;
      const t = e.target;
      const tag = (t?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || t?.isContentEditable) return;
      setRotateTv(r => !r);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Loss Distribution → click → hourly-breakup floating popup state.
  // Click the Loss panel to open; click backdrop or × to close.  No
  // hover triggers, no on-screen "click" hint label.
  const [lossModalOpen, setLossModalOpen] = useState(false);
  const [lossBreakup,   setLossBreakup]   = useState(null);
  const [lossLoading,   setLossLoading]   = useState(false);

  // 2026-05-13 — Poka-Yoke turned into a compact green/red status button.
  // Click → modal that lists every PY failure event of the current shift,
  // grouped by hourly slot.  Same UX pattern as the Loss-breakup modal.
  const [pyModalOpen,    setPyModalOpen]    = useState(false);
  // 2026-08-07 — Weld Monitor overlay (Recliner).  `weldData` is keyed by
  // machine_name; a machine missing from the map has no weld card wired and
  // renders an empty plot.  Loaded only while the overlay is open.
  const [weldOpen,       setWeldOpen]       = useState(false);
  const [weldData,       setWeldData]       = useState({});
  const [weldLoading,    setWeldLoading]    = useState(false);
  // PM Check overlay — per-machine due/overdue from the maintenance yearly plan.
  const [pmOpen,         setPmOpen]         = useState(false);
  const [pmData,         setPmData]         = useState(null);
  const [pmLoading,      setPmLoading]      = useState(false);
  const [pyEvents,       setPyEvents]       = useState(null);
  const [pyEventsLoading,setPyEventsLoading]= useState(false);

  // 2026-05-13 — Sensor Status button + modal, same UX as PY.
  // Backend already publishes a passive X-bit health snapshot every 10 s
  // via /api/poka-yoke/sensor-sweep/<line_id> — see SENSOR SWEEP block in
  // routers/poka_yoke.py.  Each entry has a `status` field:
  //   "alive"  → sensor is toggling normally  (SENSING — green)
  //   "stuck"  → no toggle for >threshold     (DESENSED — red)
  // Card polls every 10 s in background; modal opens current snapshot.
  const [sensorSweep,    setSensorSweep]    = useState(null);
  const [sensorModalOpen,setSensorModalOpen]= useState(false);

  // ── Shift min/max cycle box ────────────────────────────────────
  // 2026-05-15 — Department review asked for a side box showing the
  // shift's slowest + fastest cycles with click → part_code + time +
  // video.  Backend resolves the actual cycle rows via the
  // /cycle-extremes endpoint (uses the line's ct_log table), so the
  // numbers shown here ALWAYS map to a real cycle, never stale aggregate.
  const [extremes, setExtremes] = useState(null);  // {min:{...}, max:{...}}
  // 2026-06-10 — The MIN/MAX chips must point at a cycle whose video CLIP
  // actually plays.  Resolved async by probing /cycle-video (see effect below);
  // until then the chips fall back to the band-based realCycleExtremes().
  const [chipMin, setChipMin] = useState(null);
  const [chipMax, setChipMax] = useState(null);
  const videoProbeRef = useRef(new Map());   // cycle_seq -> has-real-clip (bool)

  // ── Header machine list (2026-05-16) ──────────────────────────
  // Operator wants the yellow header pill to show the MAIN machine's
  // name + (machine_seq), with a click to toggle/cycle through other
  // machines on this line (jump to their sub-machine fullscreen).
  // machine_seq is the M-N badge admin assigns in PLC Config.
  //
  // 2026-05-18 perf — seed from sessionStorage so the header pill paints
  // instantly on reload instead of waiting for /api/lines/{id}/machines
  // (which can be 1-2 s on a saturated LAN).  Background fetch still
  // refreshes the list, but the user never sees an empty header.
  const [machines,       setMachines]       = useState(() => {
    try {
      const raw = sessionStorage.getItem(`mes:fs:machines:line:${lineId}`);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch { return []; }
  });
  const [machineMenuOpen,setMachineMenuOpen]= useState(false);
  // 2026-07-13 — Zone line-switcher (YWD/2UA only): when this line belongs
  // to the YWD/2UA zone, the header MACHINE pill turns into a LINE switcher
  // listing every active line in that zone so the operator can hop between
  // lines.  Empty for every other zone → header keeps the sub-machine menu.
  const [zoneLines,      setZoneLines]      = useState([]);
  // 2026-10-21 — this line's zone name (the Recliner zone hides Takt in the video header)
  const [zoneName,       setZoneName]       = useState("");
  // 2026-09-13 — Loop Pipe line-switcher: when THIS line is a Loop Pipe line
  // the header line-NAME text turns into a dropdown listing every Loop Pipe
  // line so the wall can switch between them. Empty for every other line →
  // the line name renders as plain text exactly as before.
  const [loopLines,      setLoopLines]      = useState([]);
  const [loopMenuOpen,   setLoopMenuOpen]   = useState(false);
  const navigate                            = useNavigate();
  // 2026-11-14 — "Go to Control Board" (header) only for logins that may open it
  const { canAccess }                       = useAuth();

  const [rt,   setRt]        = useState(null);
  const [line, setLine]      = useState(null);
  const [connected, setConn] = useState(false);
  // 2026-09-14 — set when /realtime answers 404 = this line has no live
  // dashboard table (never provisioned). We render a clear "not configured"
  // screen instead of spinning on "CONNECTING…" forever + reload-looping.
  const [notProvisioned, setNotProvisioned] = useState(false);
  const [now,  setNow]       = useState(new Date());

  const chartRef    = useRef(null);
  const chartInst   = useRef(null);
  const lineRef     = useRef(null);
  const lastCtRef   = useRef(null);
  const rtRef       = useRef(null);
  const lastPokaRef = useRef(null);
  // 2026-09-14 — mirrors `notProvisioned` for use inside interval closures
  // (which capture stale state). When true, the child pollers below skip so an
  // unprovisioned line stops hammering endpoints that only 404/500 for it.
  const notProvRef  = useRef(false);

  // ── CMS Camera cycle data ─────────────────────────────────────
  const [cmsData,      setCmsData]      = useState([]);
  // 2026-10-14 — row count BEFORE the <7.5 s phantom filter; the OK stuck-guard
  // compares against this (see _okStuck), not the filtered chart data.
  const [cmsRawCount,  setCmsRawCount]  = useState(0);
  const [cmsLoading,   setCmsLoading]   = useState(false);
  // 2026-06-08 — real per-slot NG from /ng-list (ct_log is_ng, incl. scan-fail
  // ERROR cycles that /ct-history omits) so hourly table matches ct_log + D102.
  const [ngEvents,     setNgEvents]     = useState([]);
  const [ngLoaded,     setNgLoaded]     = useState(false);
  const [videoModal,   setVideoModal]   = useState(null);
  // 2026-05-31 — Replace the browser's native HTML5 buffering spinner
  // (the round throbber that shows while a cycle clip is still loading)
  // with a "Please wait while loading" text card.  Operator request:
  // text instead of the spinning ring.  Pure UI overlay — set on
  // loadstart/waiting/seeking, cleared on playing/canplay.
  const [videoBuffering, setVideoBuffering] = useState(false);
  // 2026-08-11 — elapsed wait, shown live and logged to the Waiting Time page.
  const [vidWait, setVidWait] = useState(0);
  const vidTimerRef = useRef(null);
  const vidSrcRef   = useRef(null);               // promise of X-Clip-Source
  // 2026-08-12 — elapsed is computed from the moment the clip was OPENED, not
  // accumulated by the ticker.  `videoBuffering` flips true/false several times
  // per clip (loadstart, waiting, stalled, seeking) and the old ticker added
  // 0.1 on every tick, so the number carried across those flips — the operator
  // saw "19.7s" on a clip that had been open a couple of seconds.
  const vidWaitStart = useRef(0);
  useEffect(() => {
    if (!videoBuffering) return;
    const t = setInterval(() => {
      if (vidWaitStart.current) {
        setVidWait((performance.now() - vidWaitStart.current) / 1000);
      }
    }, 100);
    return () => clearInterval(t);
  }, [videoBuffering]);
  // 2026-05-21 — Slot NG list modal.  Holds {slot, date} when the user
  // clicks the NG count cell in the slot table.  Null = closed.
  const [ngListModal,  setNgListModal]  = useState(null);
  // 2026-05-22 — Loss-remark modal.  Holds {date, shift_name, slot_label,
  // loss_type, loss_label, loss_color, loss_secs} when production clicks
  // a loss cell in the Hourly Loss Breakup modal.  Null = closed.
  const [lossRemarkModal, setLossRemarkModal] = useState(null);
  // 2026-12-10 — Breakdown calls & slips table: {date, shift, end} while open (BreakdownCallsModal)
  const [bdCalls, setBdCalls] = useState(null);
  // Timeline hover tooltip — rendered at root level to avoid overflow:hidden clipping
  const [tlTip, setTlTip] = useState(null); // {x, y, status, times, dur, color}
  // When the user puts the current cycle video into the browser's Picture-in-Picture
  // window, we keep the <video> element mounted (even if the modal UI is closed)
  // so that clicking another cycle simply swaps the src inside the existing PiP
  // window instead of opening a brand-new one.
  const [pipActive,    setPipActive]    = useState(false);
  const [showModalUI,  setShowModalUI]  = useState(false); // visibility of the modal chrome
  const videoElRef     = useRef(null);
  const [cmsViewStart, setCmsViewStart] = useState(null); // null = auto (latest 40)
  const [cmsSlotFilter, setCmsSlotFilter] = useState(""); // slot label (for dropdown display)
  const [cmsSlotRange,  setCmsSlotRange]  = useState(null); // {ssMin, seMin} — actual time range to filter
  // Part search moved to Historical page — removed from here
  const [ngNavIdx,      setNgNavIdx]      = useState(0);  // current NG navigation index (0-based)
  const cmsChartRef  = useRef(null);
  const cmsChartInst = useRef(null);
  const cmsScrollRef = useRef(null);
  const cmsSortedRef = useRef([]);

  // ── Filtered CMS data (slot + part search) ─────────────────
  // NOTE: depends on `allSlots` which is computed later in the render body.
  // Since allSlots is derived from `line` (stable ref), we compute a matching
  // slot range here inline rather than referencing allSlots (avoids circular dep).
  const filteredCms = useMemo(() => {
    let data = cmsData;
    // Slot filter: use pre-computed {ssMin, seMin} range (set when dropdown changes)
    if (cmsSlotRange) {
      const { ssMin, seMin } = cmsSlotRange;
      data = data.filter(cy => {
        if (!cy.ts) return false;
        const dt = new Date(cy.ts);
        const m  = dt.getHours()*60 + dt.getMinutes() + dt.getSeconds()/60;
        return seMin > ssMin ? (m >= ssMin && m < seMin) : (m >= ssMin || m < seMin);
      });
    }
    return data;
  }, [cmsData, cmsSlotRange]);

  // NG indices within the (filtered) dataset for up/down navigation
  const ngIndices = useMemo(
    () => filteredCms.map((cy, i) => cy.is_ng ? i : -1).filter(i => i >= 0),
    [filteredCms]
  );

  // ── Gap-shift freeze ─────────────────────────────────────────
  // When shift rolls over (ok_count drops to 0 + shift_name changes),
  // we freeze the last good rt so KPI numbers don't blank out.
  const frozenRtRef      = useRef(null);   // last rt snapshot with active production
  const prevShiftRef     = useRef(null);   // shift name we last saw with production
  const [gapShift, setGapShift] = useState(null); // "A→B" or null

  // ── Status log ───────────────────────────────────────────────
  // Each entry: { ts: ms, status: string, nowMinFrac: float, shift: string }
  // Primary storage: DB (mes_status_log) so all devices stay in sync.
  // localStorage is an immediate-render fallback (cleared on shift change).
  const statusLogRef  = useRef([]);
  // 2026-05-16 — bumped to v2 so any browser still holding the v1
  // localStorage payload (entries written by the now-removed frontend
  // POST path) ignores the old cache automatically.  v1 key never gets
  // touched again, so it's effectively orphaned and dies on browser
  // cache eviction.  v2 is server-fed only.
  const statusLogKey  = `mes_slog_v2_${lineId}`;
  const lastStatusRef = useRef(null);  // last recorded status (change-detector + dedup)
  // Debounce — only commit a status change after the new value has held
  // for STATUS_DEBOUNCE_MS.  Prevents the shift timeline from filling
  // with PLC-flicker slivers (transient SETUP / QUALITY_ISSUE bands
  // during a normal cycle handoff).
  const pendingStatusRef       = useRef(null);
  const pendingStatusSinceRef  = useRef(0);
  const dbFetchedRef  = useRef(null);  // shift name we last fetched DB for

  const [chartMode,   setChartMode]   = useState("ct");
  const [history,     setHistory]     = useState(null);
  const [histLoading, setHistLoading] = useState(false);
  const [pokaStatus,  setPokaStatus]  = useState([]);

  // 2026-05-18-r11 — Portrait FORCES chartMode = "ct".
  // The portrait 3-row quad layout shows CT graph + Weekly + Monthly
  // + Histogram all simultaneously — the chartMode toggle (which
  // only appears in landscape) is hidden.  If the operator was on
  // any non-"ct" mode in landscape and rotates to portrait, the
  // cmsChartInst build effect short-circuits (its guard is
  // `chartMode !== "ct"` → return), so the CT canvas in the quad's
  // top row stays empty and dot-click → video is dead.  Force "ct"
  // whenever isPortrait flips on so the chart always builds.
  useEffect(() => {
    if (isPortrait && chartMode !== "ct") {
      setChartMode("ct");
    }
  }, [isPortrait, chartMode]);

  // CT distribution histogram (last-30-day 0.1s buckets).  Populated only
  // when chartMode === "histogram" so we don't poll when the operator
  // isn't looking at it.  Refresh every 30 s when active.
  const [ctHistogram, setCtHistogram] = useState(null);
  const [ctKpiRes, setCtKpiRes] = useState(null);   // {key, data} — CT KPI tile (server)

  // ── FY selector ──────────────────────────────────────────────
  const curFyStart = (() => {
    const d = new Date();
    return d.getMonth() >= 3 ? d.getFullYear() : d.getFullYear() - 1;
  })();
  const [selectedFY, setSelectedFY] = useState(curFyStart);
  // Options: current FY + 2 previous
  // Dynamic FY options: current + up to 5 prior, limited to years present in history
  const fyOptions = (() => {
    const years = [];
    for (let i = 0; i <= 5; i++) years.push(curFyStart - i);
    if (history && history.length) {
      // Only keep years that have at least one record in history
      const dataYears = new Set(
        history.map(r => {
          const dt = new Date(r.record_date);
          // FY year starts in April: if month >= 3 (April) the FY start year = calendar year
          return dt.getMonth() >= 3 ? dt.getFullYear() : dt.getFullYear() - 1;
        })
      );
      return years
        .filter(y => y === curFyStart || dataYears.has(y))
        .map(y => ({ value: y, label: `FY${String(y).slice(-2)}-${String(y+1).slice(-2)}` }));
    }
    return years.slice(0, 3).map(y => ({ value: y, label: `FY${String(y).slice(-2)}-${String(y+1).slice(-2)}` }));
  })();

  // ── Mount: WIPE any stale localStorage cache ─────────────────────
  // 2026-05-15 17:15 — Department review aftermath.  Earlier the frontend
  // POSTed its own status guesses to mes_status_log and ALSO cached them
  // in localStorage.  Even after collector became the sole writer +
  // server data was cleaned, browsers kept rendering the stale garbage
  // from their own localStorage on next page load.  Nuke that cache on
  // every mount — server is the only source of truth now.  Also nuke
  // the legacy v1 key so the orphaned blob doesn't sit around forever
  // confusing future-me when debugging localStorage.
  useEffect(() => {
    try {
      localStorage.removeItem(statusLogKey);
      localStorage.removeItem(`mes_slog_${lineId}`);
    } catch {}
    statusLogRef.current = [];
  }, [statusLogKey, lineId]);

  // ── DB fetch: runs once per shift (re-runs when shift changes) ──
  // Now REPLACES instead of merging — collector is the authoritative
  // writer, so any in-memory entry that's not in the DB is stale.
  // During GAP_* we fetch the PREVIOUS real shift's timeline so the
  // bar doesn't blank out between shifts.
  useEffect(() => {
    if (!rt) return;
    const rawShift  = rt.shift_name || "A";
    const isGap     = rawShift.startsWith("GAP");
    let shiftName   = rawShift;
    if (isGap) {
      if (prevShiftRef.current && !prevShiftRef.current.startsWith("GAP")) {
        shiftName = prevShiftRef.current;
      } else {
        const m = /^GAP_([AB])([AB])$/.exec(rawShift);
        if (m) shiftName = m[1];
      }
    }
    const recDate   = rt.record_date || new Date().toISOString().slice(0, 10);
    if (dbFetchedRef.current === shiftName) return; // already loaded for this shift
    dbFetchedRef.current = shiftName;

    lastStatusRef.current = null;

    api.get(`/api/lines/${lineId}/status-log?date=${recDate}&shift=${encodeURIComponent(shiftName)}`)
      .then(res => {
        const rows   = Array.isArray(res.data) ? res.data : [];
        const cutoff = Date.now() - 16 * 3600 * 1000;
        statusLogRef.current = rows
          .filter(e => e.ts >= cutoff)
          .map(e => ({ ...e, shift: e.shift || shiftName }));
        try { localStorage.setItem(statusLogKey, JSON.stringify(statusLogRef.current)); } catch {}
      })
      .catch(() => {});
  }, [rt]); // eslint-disable-line

  useEffect(() => {
    document.title = line ? `${line.line_name} · Control Board View` : "Control Board View";
  }, [line]);
  useEffect(() => { localStorage.setItem("cbv_theme", dark?"dark":"light"); }, [dark]);
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);

  // ── Stale-data watchdog ref: timestamp of the last GOOD poll ──
  // Updated on every successful fetchData; the watchdog effect below
  // auto-reloads the page if this goes stale → self-healing TV.
  const lastGoodPollRef = useRef(Date.now());

  // ── 2026-08-20 — "Offline" means STALE DATA, not one failed request ──
  // The badge used to flip on a single failed fetch, so on the LAN wall
  // panels one dropped keep-alive painted the whole dashboard "Offline"
  // while the line, the collector and the API were all fine (the browser on
  // the server never showed it -- its socket was already established).
  // Judge freshness instead of the last request: as long as a poll succeeded
  // within STALE_OFFLINE_MS we are still Live, however the individual
  // requests fail or cluster.  The 30 s watchdog below still reloads a truly
  // dead page, so a real outage surfaces here first and then self-heals.
  // 2026-08-22 — operator raised this 15 s -> 30 s.  It now matches the
  // watchdog below, so the badge turns "Offline" and the self-heal reload
  // fire at the same age: the panel shows Offline only in the moment
  // before it reloads itself.
  const STALE_OFFLINE_MS = 30000;

  // ── Realtime fetch every 3s ──────────────────────────────────
  const fetchData = useCallback(async () => {
    // 2026-09-14 — Load the line record INDEPENDENTLY of /realtime. Previously
    // both were fetched in one Promise.all, so a /realtime failure (e.g. an
    // unprovisioned sub-assembly line that 404s) threw before setLine() ran —
    // leaving both rt AND line null, which pinned the wall on "CONNECTING…"
    // forever while the stale-data watchdog reloaded the page every 30s (an
    // endless reload loop = "dashboard won't open"). Now the line always loads
    // and a realtime 404 is handled as a clean "not configured" state.
    if (!lineRef.current) {
      try {
        const lineRes = await api.get(`/api/lines/${lineId}`);
        lineRef.current = lineRes.data;
        setLine(lineRes.data);
      } catch { /* transient — retry next poll */ }
    }
    try {
      const rtRes = await api.get(`/api/lines/${lineId}/realtime`);
      setRt(rtRes.data);
      rtRef.current = rtRes.data;
      setConn(true);
      setNotProvisioned(false);
      notProvRef.current = false;
      lastGoodPollRef.current = Date.now();   // watchdog heartbeat
    } catch (err) {
      const code = err && err.response && err.response.status;
      if (code === 404) {
        // This line has no live dashboard table — there will never be data.
        // Show a clear message (see the gate below) instead of hanging, and
        // keep the watchdog heartbeat fresh so it does NOT reload in a loop.
        setNotProvisioned(true);
        notProvRef.current = true;
        setConn(false);
        lastGoodPollRef.current = Date.now();
      } else if (Date.now() - lastGoodPollRef.current > STALE_OFFLINE_MS) {
        // Keep showing Live while the data on screen is still fresh.
        setConn(false);
      }
    }
  }, [lineId]);

  useEffect(() => {
    fetchData();
    const t = setInterval(fetchData, 3000);
    return () => clearInterval(t);
  }, [fetchData]);

  // 2026-12-22 (operator): an ideal CT edit shows without a page reload - the line record is re-read every
  // 60 s and replaced only when its CT figures changed.
  useEffect(() => {
    if (!lineId) return undefined;
    const sig = x => (x ? `${x.ideal_cycle_time}|${x.plc_config?.ideal_cycle_time}|${x.plc_config?.max_allowed_cycle}` : "");
    const t = setInterval(async () => {
      try {
        const r = await api.get(`/api/lines/${lineId}`);
        if (r && r.data && lineRef.current && sig(r.data) !== sig(lineRef.current)) { lineRef.current = r.data; setLine(r.data); }
      } catch { /* next round */ }
    }, 60000);
    return () => clearInterval(t);
  }, [lineId]);

  // ── Stale-data watchdog: shop-floor TV must self-heal ─────────
  // 2026-06-01 — Backend + Vite proxy are proven bulletproof (50
  // concurrent /realtime → all 200 in <30ms), so a frozen count is
  // ALWAYS a wedged BROWSER connection pool (stuck video stream / OS
  // socket cap / HMR drop), never the server.  When it wedges, the 3s
  // poll can't grab a socket, the count sticks on its last value and
  // the badge shows "Offline" — and till now a human had to hit refresh.
  // This reloads the page after 30s with no good poll, which drops the
  // wedged sockets and resumes LIVE counting with ZERO human touch.  A
  // healthy dashboard refreshes lastGoodPollRef every 3s so it NEVER
  // trips.  Counting is 100% backend, so a reload can't lose a count.
  useEffect(() => {
    const STALE_MS = 30000;
    const t = setInterval(() => {
      if (document.hidden) return;            // don't thrash a backgrounded tab
      if (Date.now() - lastGoodPollRef.current > STALE_MS) {
        // eslint-disable-next-line no-console
        console.warn("[WATCHDOG] no live data for >30s — reloading to drop wedged connections");
        window.location.reload();
      }
    }, 5000);
    return () => clearInterval(t);
  }, []);

  // ── Machines list (refresh every 60 s) ───────────────────────
  // Drives the header machine pill + its toggle dropdown.  60 s is
  // fine — admins don't change machine names on the fly during a
  // shift, and machine_seq edits propagate via the next poll.
  // 2026-08-07 — Weld Monitor loader.  Reads mes_weld_master to learn which
  // of this line's machines actually have a weld card, then pulls each one's
  // trace from /api/weld/live.  Machines absent from the master are simply
  // never fetched — their tile stays blank.  Runs only while the overlay is
  // open so the dashboard's normal polling is untouched.
  useEffect(() => {
    if (!weldOpen) return;
    let alive = true;
    (async () => {
      setWeldLoading(true);
      try {
        const mr   = await api.get("/api/weld/master");
        const rows = (mr.data?.rows || []).filter(
          r => String(r.line_id) === String(lineId) && r.is_active !== false);
        const out  = {};
        await Promise.all(rows.map(async (r) => {
          try {
            const lr = await api.get("/api/weld/live", { params: {
              weld_type: r.weld_type || "robot",
              station:   r.station,
              machine:   r.machine_name,
              line_id:   lineId,
              limit:     200,
            }});
            if (lr.data) out[r.machine_name] = lr.data;
          } catch { /* leave this machine blank */ }
        }));
        if (alive) setWeldData(out);
      } catch {
        if (alive) setWeldData({});
      } finally {
        if (alive) setWeldLoading(false);
      }
    })();
    return () => { alive = false; };
  }, [weldOpen, lineId]);

  // 2026-08-07 — PM Check loader.  One read-only call; the endpoint does the
  // week math against the maintenance yearly plan and returns per-machine
  // status. Loaded only while the overlay is open.
  useEffect(() => {
    if (!pmOpen) return;
    let alive = true;
    (async () => {
      setPmLoading(true);
      try {
        const r = await api.get(`/api/pm-status/line/${lineId}`);
        if (alive) setPmData(r.data || null);
      } catch {
        if (alive) setPmData(null);
      } finally {
        if (alive) setPmLoading(false);
      }
    })();
    return () => { alive = false; };
  }, [pmOpen, lineId]);

  useEffect(() => {
    let alive = true;
    const fetchMachines = async () => {
      try {
        const r = await api.get(`/api/lines/${lineId}/machines`);
        const list = Array.isArray(r.data) ? r.data : [];
        if (alive) {
          setMachines(list);
          // Persist so the next reload paints instantly with the same list.
          try { sessionStorage.setItem(`mes:fs:machines:line:${lineId}`,
                                        JSON.stringify(list)); } catch {}
        }
      } catch { /* keep last known list on transient errors */ }
    };
    fetchMachines();
    const t = setInterval(fetchMachines, 60_000);
    return () => { alive = false; clearInterval(t); };
  }, [lineId]);

  // ── Zone line-switcher list (YWD/2UA only) ───────────────────
  // 2026-07-13 — One /api/lines fetch; if THIS line's zone is 'YWD/2UA',
  // expose every active line in that zone for the header LINE switcher.
  // Any other zone → zoneLines stays [] and the header keeps its normal
  // sub-machine menu, so no other zone's behaviour changes.
  useEffect(() => {
    let alive = true;
    api.get(`/api/lines`).then(r => {
      if (!alive) return;
      const all = Array.isArray(r.data) ? r.data : [];
      const cur = all.find(l => String(l.id) === String(lineId));
      // 2026-11-25: the feature zone (YWD_RC sits in zone YWD, still a Recliner line)
      setZoneName((cur && (cur.feature_zone_name || cur.zone_name)) || "");
      // 16-Nov-2026 — zones and lines follow the maintenance master, so the
      // old YWD/2UA zone is gone; the five lines are kept together by id
      // (same set and order as before): YWD-SS, YWD Recliner, Gear Lifter,
      // 2UA Recliner, Nut Lifting.
      const YWD_GROUP = ["6", "10", "7", "8", "9"];
      if (cur && YWD_GROUP.includes(String(cur.id))) {
        setZoneLines(
          all.filter(l => YWD_GROUP.includes(String(l.id)) && l.is_active)
             .sort((a, b) => YWD_GROUP.indexOf(String(a.id)) - YWD_GROUP.indexOf(String(b.id)))
        );
      } else {
        setZoneLines([]);
      }
    }).catch(() => { /* keep last known list on transient errors */ });
    return () => { alive = false; };
  }, [lineId]);

  // ── Loop Pipe line-switcher list (Loop Pipe lines only) ──────
  // 2026-09-13 — One /api/lines fetch; if THIS line is a Loop Pipe line
  // (db_table_name starts with 'loop_pipe', the same marker the backend uses),
  // expose every active Loop Pipe line for the header line-NAME dropdown.
  // Any other line → loopLines stays [] and the line name is plain text, so
  // no other line's behaviour changes.
  useEffect(() => {
    let alive = true;
    const isLoop = (l) =>
      String(l?.db_table_name || "").toLowerCase().startsWith("loop_pipe");
    api.get(`/api/lines`).then(r => {
      if (!alive) return;
      const all = Array.isArray(r.data) ? r.data : [];
      const cur = all.find(l => String(l.id) === String(lineId));
      if (cur && isLoop(cur)) {
        setLoopLines(
          all.filter(l => isLoop(l) && l.is_active !== false)
             .sort((a, b) => a.id - b.id)
        );
      } else {
        setLoopLines([]);
      }
    }).catch(() => { /* keep last known list on transient errors */ });
    return () => { alive = false; };
  }, [lineId]);

  // ── Shift min/max cycle (every 15s) ──────────────────────────
  // 2026-05-15 — Polled separately from /realtime because the backend
  // query is heavier (two ORDER BY scans on ct_log) and the values
  // only change when a new extreme cycle finishes — no need to fetch
  // every 3 s like the live KPI strip.
  useEffect(() => {
    let cancelled = false;
    const pullExtremes = async () => {
      if (notProvRef.current) return;   // unprovisioned line — skip, would only 500
      const recDate = rtRef.current?.record_date || new Date().toISOString().slice(0,10);
      const shiftNm = rtRef.current?.shift_name || "";
      const qs = `date=${recDate}${shiftNm ? `&shift=${encodeURIComponent(shiftNm)}` : ""}`;
      try {
        const r = await api.get(`/api/lines/${lineId}/cycle-extremes?${qs}`);
        if (!cancelled) setExtremes(r.data || null);
      } catch { /* silent — preserve last value */ }
    };
    pullExtremes();
    const t = setInterval(pullExtremes, 15000);
    return () => { cancelled = true; clearInterval(t); };
  }, [lineId]);

  // Build a video URL for a cycle row (same pattern as in-chart click).
  // Used by min/max cards so click → same video modal experience.
  // A <video> tag never exposes response headers, so ask for one byte and read
  // X-Clip-Source off that — tells the Waiting Time page whether the clip came
  // off the archive or was transcoded on the click.
  // 2026-09-18 — Defined at COMPONENT scope so the <video onLoadStart> handler
  // down in render can call it.  It used to be a local const inside
  // openCycleVideo, so render threw "_probeSrc is not defined" every time the
  // video modal opened and the probe never ran at all.  WallboardLeft hit this
  // exact bug and was fixed the same way; this page was missed.
  const _probeSrc = useCallback((u, el) => {
    try {
      // Kept as a promise: an archived clip starts playing long before this
      // resolves, so reading the dataset synchronously labelled fast samples
      // "render" and the Waiting Time page showed 0 archive hits.
      vidSrcRef.current = fetch(u, { headers: { Range: "bytes=0-0" } })
        .then(r => {
          const s = r.headers.get("x-clip-source") || "render";
          if (el) el.dataset.clipSource = s;
          return { source: s };
        })
        .catch(() => ({ source: "render" }));
    } catch { vidSrcRef.current = null; }
  }, []);

  const openCycleVideo = useCallback((cy) => {
    if (!cy || cy.ct_value == null) return;
    const pc = String(cy.part_code || "")
      .replace(/:$/, "")
      .replace(/[^A-Za-z0-9._-]/g, "_")
      .replace(/^_+|_+$/g, "");
    const recDate = rtRef.current?.record_date || new Date().toISOString().slice(0,10);
    const shiftNm = rtRef.current?.shift_name || cy.shift_name || "";
    // 2026-08-11 — `ng` names the row that was clicked (Alarm and OK rows can
    // share a cycle_seq).  For an Alarm the server returns ONE continuous clip
    // covering the Alarm plus the cycle after it.
    const qs = `date=${recDate}&shift=${encodeURIComponent(shiftNm)}&cycle_seq=${cy.cycle_seq || ""}`
             + `&ng=${cy.is_ng ? 1 : 0}`;
    // 2026-05-27 — Operator: "ek video sab pe chal rhi h".  When the
    // scanner is off / many cycles share one part_code, the by-part
    // MP4 returns the SAME file every click.  Always use the cycle_seq
    // time-window endpoint instead — each cycle's timestamp produces
    // its own unique clip from the rolling TS file.  Cache-buster
    // ensures the browser doesn't reuse an earlier cycle's stream.
    const videoSrc =
      `/api/lines/${lineId}/cycle-video?${qs}`
      + `&t=${cy.cycle_seq || Date.now()}`
      + `&token=${encodeURIComponent(sessionStorage.getItem("mes_token")||"")}`;
    // 2026-06-01 — Older dots: the live /cycle-video cut only works while the
    // rolling camera TS still holds this cycle's timestamp (TS is wiped at
    // every shift boundary), so older cycles 404 there.  Pre-build the
    // PERMANENT archive-clip URL (D:\VideoArchive via mes_video_archive) so
    // the <video> onError 404 handler can transparently fall back to it.
    // machine_seq=0 = main Final-Inspection line.  Recent dots never reach
    // the fallback (live cut succeeds) -> zero change to existing behaviour.
    const archiveSrc =
      `/api/lines/${lineId}/archive-video?${qs}&machine_seq=0`
      + `&t=${cy.cycle_seq || Date.now()}`
      + `&token=${encodeURIComponent(sessionStorage.getItem("mes_token")||"")}`;
    const tsMs = cy.ts ? Date.parse(cy.ts) : Date.now();
    setVidWait(0);
    vidWaitStart.current = performance.now();
    vidTimerRef.current = startTimer("video",
      String(line?.line_name || `line ${lineId}`) + " · Final Inspection",
      { lineId });
    setVideoModal({
      cycle_seq: cy.cycle_seq,
      part_code: pc,
      ct_value:  cy.ct_value,
      ts:        tsMs,
      is_ng:     !!cy.is_ng,
      loading:   false,
      video_url: videoSrc,
      _archive_url: archiveSrc,
      _seek_offset: 0,  // populated after metadata fetch
    });
    setShowModalUI(!pipActive);
    // 2026-05-28 — Probe response headers for X-Video-Offset.  When 4
    // NGs share one by-part MP4, each one opens at its own moment
    // (offset = NG.ts - prev_OK.ts).  Time-window clips return 0.
    if (cy.is_ng) {
      // 2026-06-01 LEAK FIX — body.cancel() + 4s abort so this header-only
      // probe can NEVER hold an HTTP/1.1 connection open.  Un-consumed fetch
      // bodies were piling up past the browser's 6-per-origin limit and
      // starving the 3s /realtime poll → dashboard stuck on "Offline".
      const _ngCtrl = new AbortController();
      const _ngTmo = setTimeout(() => _ngCtrl.abort(), 4000);
      fetch(videoSrc, { method: "GET", headers: { Range: "bytes=0-0" }, signal: _ngCtrl.signal })
        .then(r => {
          clearTimeout(_ngTmo);
          const off = parseFloat(r.headers.get("x-video-offset") || "0");
          const src = r.headers.get("x-video-source") || "";
          try { if (r.body) r.body.cancel(); } catch { /* noop */ }
          if (off > 0) {
            console.log(`[CT-VIDEO] NG seek: source=${src} offset=${off}s`);
            setVideoModal(m => m ? { ...m, _seek_offset: off } : m);
          }
        })
        .catch(() => { clearTimeout(_ngTmo); /* silent — video will still play from start */ });
    }
  }, [lineId, pipActive]);

  // 2026-10-27 — a robot dot on a combined-machine line (YRA-SA-6WAY) opens
  // THIS full-screen video + comments modal, with that robot's own clip.  The
  // comment thread is keyed per robot (part code, else M<id>-C<seq>-<date>,
  // the sub-machine key the Supervisor board uses).
  const openRobotVideo = useCallback((m, idx, cy) => {
    if (!m || !cy || cy.ct_value == null) return;
    const tok = encodeURIComponent(sessionStorage.getItem("mes_token") || "");
    const videoSrc = `/api/submachines/${m.id}/cycle-video?cycle_seq=${cy.cycle_seq}&ng=0`
                   + `&token=${tok}&r=${cy.cycle_seq}`;
    const tsMs = cy.ts ? Date.parse(cy.ts) : Date.now();
    const day = new Date(tsMs).toISOString().slice(0, 10);
    const realPc = String(cy.part_code || "").trim().replace(/:$/, "");
    const robot = `Robot ${idx + 1}`;
    setVidWait(0);
    vidWaitStart.current = performance.now();
    vidTimerRef.current = startTimer("video",
      String(line?.line_name || `line ${lineId}`) + ` · ${robot}`, { lineId });
    setVideoModal({
      cycle_seq: cy.cycle_seq,
      part_code: realPc,
      ct_value:  cy.ct_value,
      ts:        tsMs,
      is_ng:     false,
      shift_name: cy.shift_name,
      loading:   false,
      video_url: videoSrc,
      _archive_url: null,
      _seek_offset: 0,
      _machine_name: `${robot} · ${m.machine_name || ""}`.trim(),
      _comment_key: realPc || `M${m.id}-C${cy.cycle_seq}-${day}`,
    });
    setShowModalUI(!pipActive);
  }, [lineId, pipActive, line?.line_name]);
  const robotSlots = (line?.hourly_slots || []).filter(sl => sl.shift_name === rt?.shift_name);

  // 2026-05-28 — Apply seek when BOTH the offset has been fetched
  // (from X-Video-Offset header) AND the video metadata has loaded
  // (we know the duration).  Whichever arrives last fires this effect.
  // Used for the multi-NG-same-cycle case where 4 NG rows share one
  // big by-part MP4 and each opens at its own moment within it.
  useEffect(() => {
    const off = videoModal?._seek_offset || 0;
    const meta = videoModal?._meta_loaded;
    const v = videoElRef.current;
    if (off > 0 && meta && v && isFinite(v.duration) && off < v.duration - 0.5) {
      try {
        v.currentTime = off;
        console.log(`[CT-VIDEO] seeked to ${off}s of ${v.duration.toFixed(1)}s`);
      } catch {}
    }
  }, [videoModal?._seek_offset, videoModal?._meta_loaded]);

  // ── Record status change → localStorage + DB ─────────────────
  // 2026-05-15 — DEPARTMENT REVIEW FIX.  Frontend NO LONGER writes
  // to mes_status_log.  The collector reads the PLC status bit at
  // 30 ms cadence and is now the SINGLE source of truth for the
  // timeline.  Multiple open dashboards (operator HMI + supervisor
  // LCD + manager laptop + etc.) each had their own 3 s poll cadence
  // + debounce + clock skew, and EACH was POSTing its interpretation
  // of `operating_status` — different tabs saw different transient
  // PLC-ladder values, so the timeline filled with phantom IDLE /
  // BREAKDOWN / BREAK chunks even while production count incremented
  // normally.
  //
  // Frontend now READS-ONLY from /api/lines/<id>/status-log on
  // initial mount; the periodic timeline refresh below (every 10 s)
  // re-pulls fresh server data so all dashboards stay in sync with
  // the collector's authoritative writes.
  const STATUS_DEBOUNCE_MS = 6000;  // kept as reference value (no longer used for writes)
  useEffect(() => {
    if (!rt || !line) return;
    // Seed the in-memory ref so the legacy debounce code that other
    // components key off of (e.g. PiP video logic) still sees a
    // current status — but we DO NOT POST anywhere.
    const rawStatus = rt.operating_status;
    if (rawStatus == null || rawStatus === "") return;
    if (lastStatusRef.current !== rawStatus) {
      lastStatusRef.current = rawStatus;
    }
  }, [rt, line]); // eslint-disable-line

  // ── Periodic timeline refresh from authoritative collector log ──
  // Every 10 s pull /status-log so segments that the collector wrote
  // during this minute appear on the bar.  Replaces the old POST-driven
  // local cache.
  useEffect(() => {
    if (!lineId) return;
    let cancelled = false;
    // During GAP_AB / GAP_BA the backend's shift_name is "GAP_*" but
    // the timeline must still display the PREVIOUS real shift's
    // entries (A or B).  Derive the underlying shift letter from
    // either prevShiftRef (set after a real shift was observed) or
    // the GAP code itself (GAP_AB → A, GAP_BA → B).
    const resolveShift = () => {
      const cur = rtRef.current?.shift_name || "";
      if (cur && !cur.startsWith("GAP")) return cur;
      if (prevShiftRef.current && !prevShiftRef.current.startsWith("GAP")) {
        return prevShiftRef.current;
      }
      // Page reload during gap → infer from gap code itself
      const m = /^GAP_([AB])([AB])$/.exec(cur);
      if (m) return m[1];      // GAP_AB → A, GAP_BA → B
      return "";
    };
    const pullTimeline = async () => {
      const d = new Date();
      const recDate = rtRef.current?.record_date || d.toISOString().slice(0, 10);
      const shiftNm = resolveShift();
      const qs = shiftNm ? `date=${recDate}&shift=${encodeURIComponent(shiftNm)}`
                         : `date=${recDate}`;
      try {
        const r = await api.get(`/api/lines/${lineId}/status-log?${qs}`);
        if (cancelled) return;
        const arr = Array.isArray(r.data) ? r.data : [];
        statusLogRef.current = arr.map(e => ({
          ts:         typeof e.ts === "number" ? e.ts : Date.parse(e.ts),
          status:     e.status,
          andon:      e.andon || null,   // every andon call open in this segment
          nowMinFrac: typeof e.nowMinFrac === "number" ? e.nowMinFrac : e.nowminfrac,
          shift:      e.shift || e.shift_name || shiftNm,
        })).filter(e => Number.isFinite(e.ts));
        try { localStorage.setItem(statusLogKey, JSON.stringify(statusLogRef.current)); } catch {}
      } catch { /* silent — keep previous snapshot */ }
    };
    pullTimeline();
    const t = setInterval(pullTimeline, 10000);
    return () => { cancelled = true; clearInterval(t); };
  }, [lineId, statusLogKey]);

  // ── Gap-shift detection ──────────────────────────────────────
  // Runs on every rt update. We freeze the previous shift's snapshot ONLY
  // while we're inside a GAP_* shift (the real between-shift window). As
  // soon as the backend reports a real shift (A/B/...), we show its live
  // data immediately — even if ok_count is 0 (setup/changeover period),
  // so the dashboard reflects the new shift at its scheduled start time.
  useEffect(() => {
    if (!rt) return;
    const curShift = rt.shift_name || "";
    const curCount = rt.ok_count   || 0;
    const isGap    = curShift.startsWith("GAP");

    if (!isGap && curShift) {
      // Real shift in progress — always show live data. Update frozen
      // snapshot while production is active so we have a good fallback
      // the next time we enter a GAP window.
      if (curCount > 0) frozenRtRef.current = rt;
      prevShiftRef.current = curShift;
      setGapShift(null);
    } else if (isGap) {
      // Between shifts — keep showing the previous shift's frozen data so
      // the screen doesn't blank out. Only enter this state if we have a
      // previous shift snapshot; otherwise show whatever the backend gives.
      if (prevShiftRef.current && prevShiftRef.current !== curShift) {
        setGapShift(`${prevShiftRef.current} → ${curShift}`);
        prevShiftRef.current = curShift;
      }
    }
  }, [rt]); // eslint-disable-line

  // ── Poka-yoke polling every 5s ───────────────────────────────
  // Primary key is model_bit (stable across name edits); model_name is a
  // secondary hint for legacy rows. Always re-fetches so bypass events
  // surfacing after first load still reach the UI.
  useEffect(() => {
    const fetchPoka = () => {
      if (notProvRef.current) return;   // unprovisioned line — skip, would only 500
      const modelName = rtRef.current?.current_model_name || "";
      const modelBit  = rtRef.current?.current_model_number;
      lastPokaRef.current = modelName;
      const params = new URLSearchParams();
      if (modelBit != null && modelBit !== 0) params.append("model_bit",  String(modelBit));
      if (modelName)                          params.append("model_name", modelName);
      const qs  = params.toString();
      const url = `/api/poka-yoke/live/${lineId}${qs ? `?${qs}` : ""}`;
      api.get(url)
        .then(r => setPokaStatus(Array.isArray(r.data) ? r.data : []))
        .catch(() => {});
    };
    fetchPoka();
    const t = setInterval(fetchPoka, 5000);
    return () => clearInterval(t);
  }, [lineId]); // eslint-disable-line


  // ── Sensor sweep poll (10 s) ────────────────────────────────
  // 2026-05-14 — switched from raw `/sensor-sweep/` (which returned
  // whatever the collector last POSTed, often empty) to the new
  // `/sensor-health/` endpoint that ALWAYS returns one entry per
  // applicable PY of the current model, with status derived from the
  // sweep cache when present and "unknown" otherwise.  Net result: the
  // sensor modal shows the configured list immediately, the operator
  // never sees "0 sensors" again, and as soon as the collector publishes
  // its first row the statuses flip from unknown → alive/stuck.
  useEffect(() => {
    let alive = true;
    const fetchSweep = () => {
      api.get(`/api/poka-yoke/sensor-health/${lineId}`)
        .catch(err => {
          // Fallback for old backends that don't have the new endpoint
          // yet (i.e. someone deployed the frontend but forgot to restart
          // the MES API).  Pull the legacy /sensor-sweep/ shape instead
          // so the modal still shows whatever the collector has cached.
          return api.get(`/api/poka-yoke/sensor-sweep/${lineId}`)
            .then(r => {
              const legacy = r.data || r;
              return { data: { ...legacy, health: null, counts: null,
                                checks: (legacy.entries || []).map(e => ({
                                  py_no:        e.py_no,
                                  py_name:      e.py_name,
                                  sensing_bits: e.sensing_bits,
                                  status:       e.status,
                                  stuck_for_sec: e.stuck_for_sec ?? null,
                                  last_toggle_at: e.last_toggle_at,
                                  bits: [{ bit: e.bit, status: e.status,
                                            current_value: e.current_value,
                                            last_toggle_at: e.last_toggle_at,
                                            stuck_for_sec: e.stuck_for_sec ?? null }],
                                })) } };
            })
            .catch(() => null);
        })
        .then(r => {
          if (!alive || !r) return;
          const data = r.data || r;
          // Adapt to the legacy shape the rest of this file expects:
          // `swept_at` + `entries[]` with bit/py_no/py_name/status/etc.
          const entries = (data.checks || []).map(c => ({
            bit:                 (c.bits && c.bits[0] && c.bits[0].bit) || "",
            current_value:       (c.bits && c.bits[0] && c.bits[0].current_value) ?? null,
            last_toggle_at:      c.last_toggle_at,
            stuck_for_sec:       c.stuck_for_sec,
            status:              c.status,
            py_no:               c.py_no,
            py_name:             c.py_name,
            sensing_bits:        c.sensing_bits,
            d_bit:               c.register_addr,
            // Extras for richer display
            bits_detail:         c.bits,
          }));
          setSensorSweep({
            swept_at:           data.swept_at,
            entries:            entries,
            health:             data.health,
            counts:             data.counts,
            stuck_threshold_sec: data.stuck_threshold_sec,
            model_bit:          data.model_bit,
            model_name:         data.model_name,
          });
        })
        .catch(() => {});
    };
    fetchSweep();
    const t = setInterval(fetchSweep, 10000);
    return () => { alive = false; clearInterval(t); };
  }, [lineId]);


  // ── Cycle time log — auto-polls backend every 8s ─────────
  useEffect(() => {
    if (chartMode !== "ct" || !rt) return;
    const recDate = rt.record_date || new Date().toISOString().slice(0,10);
    const shift   = rt.shift_name  || "";
    // Clear old shift's data immediately so the graph doesn't show stale cycles
    setCmsData([]);
    setCmsRawCount(0);
    setCmsViewStart(null);
    // Destroy any chart instance left over from the previous shift so the
    // graph area is visually empty until the new shift's first cycle.
    if (cmsChartInst.current) {
      cmsChartInst.current.destroy();
      cmsChartInst.current = null;
    }
    const fetchCt = (first) => {
      if (first) setCmsLoading(true);
      api.get(`/api/lines/${lineId}/ct-history?date=${recDate}&shift=${encodeURIComponent(shift)}`)
        .then(res => {
          // 2026-06-10 — drop phantom cycles (CT < half ideal) from the CYCLE
          // TIME graph + counts: 08:30 warm-up scan-fail rows the PLC register
          // never counts (implausibly fast).  Final Inspection ideal = 15s.
          setCmsRawCount(Array.isArray(res.data) ? res.data.length : 0);
          setCmsData(
            (Array.isArray(res.data) ? res.data : []).filter(c => {
              const ct = Number(c.ct_value);
              return !(Number.isFinite(ct) && ct < 7.5);
            }));
          if (first) setCmsLoading(false);
        })
        .catch(() => { if (first) setCmsLoading(false); });
    };
    fetchCt(true);
    const t = setInterval(() => fetchCt(false), 8000);
    return () => clearInterval(t);
  }, [chartMode, rt?.shift_name, rt?.record_date, lineId]); // eslint-disable-line

  // ── 2026-06-10 — Resolve MIN / MAX chips to a cycle whose clip PLAYS ──
  // The backend /cycle-extremes min is a scan-fail PHANTOM (0.38s) and its max
  // is a stop/restart GAP (100-700s) — neither is a real cycle.  Even among
  // real cycles, an old/over-written one has no live clip: /cycle-video then
  // returns a ~261-byte placeholder.  And the shift-startup mega-gaps (08:3x
  // warm-up spanning minutes) aren't real cycles either.  So: walk inward from
  // each extreme over the plausible band and keep the FIRST candidate whose
  // clip is real (range request body > a few KB).  Startup gaps are excluded
  // from MAX so it lands on the genuine slowest mid-shift event.  Probe results
  // are cached per cycle_seq, so the 8 s refresh never re-cuts the same clip.
  useEffect(() => {
    if (!Array.isArray(cmsData) || cmsData.length === 0) {
      setChipMin(null); setChipMax(null); return;
    }
    let cancelled = false;
    const ideal = line?.plc_config?.ideal_cycle_time || 15;
    const lo = ideal * 0.5, hi = ideal * 6;
    const shiftStartMin = toMin(rt?.shift_start_time || "08:30");
    const isStartupGap = (c) => {
      const v = Number(c.ct_value);
      if (!(v > hi) || !c.ts) return false;
      const dt = new Date(c.ts);
      let m = dt.getHours() * 60 + dt.getMinutes() - shiftStartMin;
      if (m < 0) m += 1440;
      return m < 30;     // a minutes-long "cycle" in the first 30 min = warm-up gap
    };
    const real = cmsData.filter(c => c && Number.isFinite(Number(c.ct_value))
                                       && Number(c.ct_value) >= lo);
    const minList = [...real].sort((a, b) => Number(a.ct_value) - Number(b.ct_value));
    const maxList = real.filter(c => !isStartupGap(c))
                        .sort((a, b) => Number(b.ct_value) - Number(a.ct_value));
    const token = (typeof window !== "undefined" && sessionStorage.getItem("mes_token")) || "";
    const hasClip = async (c) => {
      const seq = c.cycle_seq;
      const cache = videoProbeRef.current;
      if (cache.has(seq)) return cache.get(seq);
      let ok = false;
      try {
        const qs = `cycle_seq=${seq}`
                 + (rt?.record_date ? `&date=${rt.record_date}` : "")
                 + (rt?.shift_name ? `&shift=${encodeURIComponent(rt.shift_name)}` : "")
                 + (token ? `&token=${encodeURIComponent(token)}` : "");
        const res = await fetch(`/api/lines/${lineId}/cycle-video?${qs}`,
                                { headers: { Range: "bytes=0-40000" } });
        if (res.ok || res.status === 206) {
          const buf = await res.arrayBuffer();
          ok = buf.byteLength > 5000;     // real clip vs ~261-byte placeholder
        }
      } catch { ok = false; }
      cache.set(seq, ok);
      return ok;
    };
    const walk = async (list, setter) => {
      for (let i = 0; i < Math.min(12, list.length); i++) {
        if (cancelled) return;
        if (await hasClip(list[i])) { if (!cancelled) setter(list[i]); return; }
      }
      if (!cancelled) setter(list[0] || null);   // none had a clip → show the extreme anyway
    };
    walk(minList, setChipMin);
    walk(maxList, setChipMax);
    return () => { cancelled = true; };
  }, [cmsData, lineId, line?.plc_config?.ideal_cycle_time, rt?.record_date, rt?.shift_name, rt?.shift_start_time]); // eslint-disable-line

  // ── 2026-06-08 — Per-slot NG events (real ct_log is_ng) ───────────
  // /ct-history (cmsData) OMITS scan-fail ERROR cycles, so its is_ng
  // under-counts NG; _distribute then SCALES that short shape up to the PLC
  // total, producing junk per-slot NG (e.g. 1/0/3/5 -> 2/0/5/8).  Pull the
  // authoritative NG list straight from ct_log via /ng-list (whole-day window)
  // and bucket it by ts below, so per-slot NG matches ct_log + D102 exactly.
  // Independent of chartMode (the hourly table always needs it).
  useEffect(() => {
    if (!rt) return;
    const recDate = rt.record_date || new Date().toISOString().slice(0, 10);
    let alive = true;
    const fetchNg = () => {
      api.get(`/api/lines/${lineId}/ng-list?date=${recDate}`
              + `&slot_label=${encodeURIComponent("00:00-23:59")}`)
        .then(res => {
          if (!alive) return;
          setNgEvents(Array.isArray(res.data?.rows) ? res.data.rows : []);
          setNgLoaded(true);
        })
        .catch(() => {});   // transient fail: keep last-good NG / fall back to column
    };
    fetchNg();
    const t = setInterval(fetchNg, 8000);
    return () => { alive = false; clearInterval(t); };
  }, [lineId, rt?.record_date, rt?.shift_name]);

  // ── Historical chart data ─────────────────────────────────────
  useEffect(() => {
    if (chartMode === "ct" || chartMode === "histogram") return;
    setHistory(null);   // clear stale data so buildChart waits for correct fetch
    const daysMap = { weekly:14, monthly:90, yearly:1200 };
    setHistLoading(true);
    api.get(`/api/lines/${lineId}/production_history?days=${daysMap[chartMode]||14}`)
      .then(r => setHistory(r.data))
      .catch(() => setHistory([]))
      .finally(() => setHistLoading(false));
  }, [chartMode, lineId]);

  // ── 2026-05-18-r9 — QUAD-PANEL history (portrait only) ────────
  // The 2×2 portrait layout shows Weekly + Monthly side-by-side, both
  // derived from the same 90-day production_history pull (Weekly slices
  // the last 7 days; Monthly groups current month by week).
  // 2026-06-17 — now AUTO-REFRESHED every 30 s (was a one-shot per shift
  // change).  Without the timer the portrait Daily/Weekly bars froze at
  // their first-fetched value — operator: "9:16 mein 335 hi dikhata hai
  // jabki 500 ho gaye".  16:9 dodged this because a Daily/Weekly toggle
  // re-fetched `history`; portrait has no toggle, so it needs the timer.
  const [quadHistory, setQuadHistory] = useState(null);
  useEffect(() => {
    if (isPortrait) return;   // Control Board View: no Daily / Weekly charts → no 90-day pull
    const fetchQuad = () =>
      api.get(`/api/lines/${lineId}/production_history?days=90`)
        .then(r => setQuadHistory(r.data))
        .catch(() => setQuadHistory([]));
    fetchQuad();
    const t = setInterval(fetchQuad, 30000);
    return () => clearInterval(t);
  }, [isPortrait, lineId, rt?.record_date]);

  // ── CT distribution histogram — fetched + refreshed only when active ─
  // 2026-05-18 — Moved from the (now-deleted) Summary wallboard.  Shows
  // the 0.1 s-bucket density of every cycle in the last 30 days so the
  // supervisor can see the operating range at a glance.  Backend caps
  // ct_value to 0-60 s so a 600 s outlier doesn't flatten the X axis.
  // Fires when chartMode === "histogram" (16:9 toggle) OR always in 9:16
  // portrait (where the histogram is its own card at outer-grid row 4).
  useEffect(() => {
    if (chartMode !== "histogram" && !isPortrait) return;
    let alive = true;
    const fetchHisto = () =>
      api.get(`/api/lines/${lineId}/ct-histogram?days=30`)
         .then(r => { if (alive) setCtHistogram(r.data); })
         .catch(() => {});
    fetchHisto();
    const id = setInterval(fetchHisto, 30000);
    return () => { alive = false; clearInterval(id); };
  }, [chartMode, lineId, isPortrait]);

  // 2026-11-23 — CT KPI tile figures, exact, from the server (every 2 min; the
  // server keeps them 5 min).  Asked only once the page knows the line's
  // ideal CT, so the first answer is never against the 15 s default.
  // 2026-11-28 — with the tile pop-up's day-wise / shift-wise breakdown
  // (breakdown=1, worked out in the same server query): the pop-up opens at once.
  // 2026-12-22 (operator: CT distribution "ideal abhi bhi 15.5 hai, yeh auto update ho jana chahiye jab bhi ideal CT
  // change ho"): the chart's ideal = the Cycle Time card's (line record; model-wise lines: the running model's CT,
  // live from the collector).  The collector writes cycle_time_plan only when the shift row starts.
  const ctIdealNow = (line?.plc_config?.model_ct ? Number(rt?.cycle_time_plan) : Number(line?.plc_config?.ideal_cycle_time))
    || Number(rt?.cycle_time_plan) || 15;
  const ctIdeal = rt ? ctIdealNow : null;
  useEffect(() => {
    if ((chartMode !== "histogram" && !isPortrait) || ctIdeal == null) return;
    let alive = true, retry = null;
    const key = `${lineId}|${ctIdeal}`;
    const fetchKpi = () =>
      api.get(`/api/lines/${lineId}/ct-kpi?days=30&ideal=${ctIdeal}&breakdown=1`)
         .then(r => { if (alive) setCtKpiRes({ key, data: r.data }); })
         // a failed ask is tried again in 15 s, not left for the 2-min round
         .catch(() => { if (alive) { clearTimeout(retry); retry = setTimeout(fetchKpi, 15000); } });
    fetchKpi();
    const id = setInterval(fetchKpi, 120000);
    return () => { alive = false; clearInterval(id); clearTimeout(retry); };
  }, [chartMode, lineId, isPortrait, ctIdeal]);
  const ctKpi = ctKpiRes && ctKpiRes.key === `${lineId}|${ctIdeal}` ? ctKpiRes.data : null;

  // ── Hourly Loss breakup — fetched on demand when modal opens, then
  // refreshed every 30 s while the modal stays open. ──
  useEffect(() => {
    if (!lossModalOpen) return;
    const recDate  = rt?.record_date;
    const shiftNm  = rt?.shift_name;
    if (!recDate || !shiftNm) return;
    let alive = true;
    const fetchBreakup = (initial = false) => {
      if (initial) setLossLoading(true);
      api.get(`/api/lines/${lineId}/hourly-loss-breakdown?date=${recDate}&shift=${encodeURIComponent(shiftNm)}`)
        .then(r => { if (alive) setLossBreakup(r.data || r); })
        .catch(() => {})
        .finally(() => { if (alive && initial) setLossLoading(false); });
    };
    fetchBreakup(true);
    const t = setInterval(() => fetchBreakup(false), 30000);
    return () => { alive = false; clearInterval(t); };
  }, [lossModalOpen, lineId, rt?.record_date, rt?.shift_name]);
  // 2026-12-26 (operator photo, panel 720 px): the Hourly Loss Breakup table never scrolls sideways.
  // Header words wrap first; if it is still wider than its box it is shrunk to fit (min 0.7) instead
  // of the Slot column covering Breakdown and Total falling off the right edge.
  const lossWrapRef = useRef(null), lossTblRef = useRef(null);
  useLayoutEffect(() => {
    if (!lossModalOpen) return undefined;
    const fit = () => {
      const w = lossWrapRef.current, t = lossTblRef.current;
      if (!w || !t) return;
      t.style.zoom = "";
      const have = w.clientWidth, need = t.offsetWidth;
      if (have > 0 && need > have + 1) t.style.zoom = String(Math.max(0.7, Math.floor((have / need) * 1000) / 1000));
    };
    fit();
    const late = setTimeout(fit, 400);          // web fonts arriving late change the widths
    window.addEventListener("resize", fit);
    return () => { clearTimeout(late); window.removeEventListener("resize", fit); };
  }, [lossModalOpen, lossBreakup, lossLoading]);

  // ── PY events fetcher (only when modal is open) ─────────────
  // Pulls every recent failure event for the line and lets the
  // modal filter to today's shift on the fly.  Auto-refresh every
  // 30 s while open so live failures appear without a manual reload.
  useEffect(() => {
    if (!pyModalOpen) return;
    let alive = true;
    const fetchEvents = (initial = false) => {
      if (initial) setPyEventsLoading(true);
      // 2026-05-16 — switched to server-side episode builder.  Old
      // /events?limit=500 path:
      //   (a) capped at 500 → high-frequency PYs (e.g. D401's 300+
      //       events/shift) crowded out other PYs entirely
      //   (b) shipped raw events, frontend had to re-parse + group
      //   (c) modal showed only what /events returned in current page
      // New /bypass-episodes endpoint:
      //   (a) returns ALL episodes for current shift (no cap)
      //   (b) groups events into start/end episodes per py_no
      //   (c) attributes each episode to its hourly slot
      //   (d) persists the result to a local JSON file for audit + DR
      //   (e) honors shift boundary: at shift end the file rotates;
      //       during OT it keeps appending to the same shift's file
      const today = rt?.record_date || new Date().toISOString().slice(0,10);
      const sh    = rt?.shift_name || "";
      const qs    = `date=${today}${sh ? `&shift=${encodeURIComponent(sh)}` : ""}`;
      api.get(`/api/poka-yoke/bypass-episodes/${lineId}?${qs}`)
        .then(r => { if (alive) setPyEvents(r.data || r); })
        .catch(() => {})
        .finally(() => { if (alive && initial) setPyEventsLoading(false); });
    };
    fetchEvents(true);
    const t = setInterval(() => fetchEvents(false), 15000);
    return () => { alive = false; clearInterval(t); };
  }, [pyModalOpen, lineId]); // eslint-disable-line

  // ── Theme tokens ─────────────────────────────────────────────
  const D       = dark;
  const bg      = D ? "#060912" : "#e8eef5";
  const bgCard  = D ? "#0a0f1a" : "#ffffff";
  const bgDeep  = D ? "#070c14" : "#dde5f0";
  const border  = D ? "#141e2e" : "#b8c8dc";
  const text    = D ? "#e8edf5" : "#0f172a";
  const textSub = D ? "#8092af" : "#374151";
  const textMut = D ? "#dde4ef" : "#1e293b";

  const ideal  = line?.plc_config?.ideal_cycle_time || 15;
  const ctData = rt ? Array.from({ length:20 }, (_,i) => {
    const v = rt[`ct${i+1}`];
    return v && v > 0 ? v : null;
  }) : [];

  const [chartReady, setChartReady] = useState(false);
  useEffect(() => { if (rt && !chartReady) setChartReady(true); }, [rt]); // eslint-disable-line

  // ── Load Chart.js once on mount ──────────────────────────
  const [chartLib, setChartLib] = useState(!!window.Chart);
  useEffect(() => {
    if (window.Chart) { setChartLib(true); return; }
    const s = document.createElement("script");
    // Local copy — shop-floor TVs run on an air-gapped LAN with no
    // internet, so the jsdelivr CDN never resolves there.  File is
    // served from /public/chart.umd.min.js by Vite.
    s.src = "/chart.umd.min.js";
    s.onload = () => setChartLib(true);
    document.head.appendChild(s);
  }, []);

  // ── Main chart (Weekly / Monthly / Yearly) ────────────────
  useEffect(() => {
    if (!chartReady || !chartLib) return;
    buildChart(chartMode, history, selectedFY);
    // Defensive: TV browsers (older Samsung Tizen / LG WebOS) sometimes
    // don't fire ResizeObserver when the canvas transitions from
    // display:none → display:block.  Chart.js then keeps the 0-width
    // dimensions it captured at build time, and the bar/line chart
    // never paints.  Forcing chart.resize() — twice on consecutive
    // animation frames — picks up the real parent size after the
    // layout has truly settled.  The second resize covers the 9:16
    // case where CSS rotate(90deg) takes an extra frame to commit.
    const cleanupIds = [];
    const id1 = requestAnimationFrame(() => {
      try { chartInst.current?.resize(); } catch (_) {}
      const id2 = requestAnimationFrame(() => {
        try { chartInst.current?.resize(); } catch (_) {}
      });
      cleanupIds.push(id2);
    });
    cleanupIds.push(id1);
    return () => cleanupIds.forEach(cancelAnimationFrame);
    // include isPortrait so toggling orientation triggers a rebuild +
    // resize cycle — otherwise the canvas keeps its pre-rotation size.
  }, [dark, chartMode, history, chartReady, chartLib, selectedFY, isPortrait]); // eslint-disable-line

  // In-place CT chart update (no destroy/rebuild on every rt tick)
  useEffect(() => {
    if (chartMode !== "ct" || !chartInst.current || !rt) return;
    const valid = ctData.filter(v => v !== null);
    if (valid.length > 0) lastCtRef.current = ctData;
    const display = valid.length > 0 ? ctData : (lastCtRef.current || ctData);
    const avg = valid.length
      ? (valid.reduce((a,b) => a+b, 0) / valid.length).toFixed(1)
      : null;

    chartInst.current.data.datasets[0].data  = display;
    chartInst.current.data.datasets[0].label = avg ? `Cycle Time  (Avg: ${avg}s)` : "Cycle Time";
    chartInst.current.data.datasets[0].pointRadius =
      display.map(v => v === null ? 0 : 4);
    chartInst.current.data.datasets[0].pointBackgroundColor =
      display.map(v => v === null ? "transparent" : v <= ideal ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"]);

    const yScale  = chartInst.current.options.scales.y;
    const allVals = display.filter(v => v !== null);
    if (allVals.length) {
      const mn = Math.min(...allVals), mx = Math.max(...allVals);
      const pad = Math.max(3, (mx-mn)*0.25);
      yScale.suggestedMin = Math.max(0, Math.floor(Math.min(mn-pad, ideal-8)));
      yScale.suggestedMax = Math.ceil(Math.max(mx+pad, ideal+6));
    } else {
      yScale.suggestedMin = Math.max(0, Math.floor(ideal-8));
      yScale.suggestedMax = ideal + 25;
    }
    chartInst.current.update("none");
  }, [rt]); // eslint-disable-line

  const buildChart = (mode, hist, fyStartYear) => {
    if (!chartRef.current || !window.Chart) return;
    if (mode === "ct") return; // ct mode handled by CMS chart below
    if (!hist || hist.length === 0) return;
    // Destroy any chart on this canvas (handles ref-out-of-sync edge cases)
    const _existing = window.Chart.getChart?.(chartRef.current);
    if (_existing) { try { _existing.destroy(); } catch(_){} }
    if (chartInst.current) { try { chartInst.current.destroy(); } catch(_){} chartInst.current = null; }
    const ctx = chartRef.current.getContext("2d");

    if (mode === "ct") {
      const raw   = ctData.filter(v => v!==null).length > 0 ? ctData : (lastCtRef.current || ctData);
      const valid = raw.filter(v => v !== null);
      if (valid.length > 0) lastCtRef.current = raw;
      const avg = valid.length ? (valid.reduce((a,b)=>a+b,0)/valid.length).toFixed(1) : null;
      const mn  = valid.length ? Math.min(...valid) : ideal;
      const mx  = valid.length ? Math.max(...valid) : ideal;
      const pad = Math.max(3, (mx-mn)*0.25);

      chartInst.current = new window.Chart(ctx, {
        type:"line",
        data:{
          labels: Array.from({length:20},(_,i)=>i+1),
          datasets:[
            {
              label: avg ? `Cycle Time  (Avg: ${avg}s)` : "Cycle Time",
              data: raw, borderWidth:2.5, tension:0.35, fill:false,
              pointRadius: raw.map(v => v!==null ? 4 : 0),
              pointHoverRadius: 6,
              pointBackgroundColor: raw.map(v => v===null ? "transparent" : !isOverCt(v, ideal) ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"]),
              pointBorderColor: D ? "#060912" : "#ffffff",
              pointBorderWidth: 1.5,
              spanGaps: false,
              segment:{
                borderColor: ctx2 => {
                  const live = ctx2.chart.data.datasets[0].data;
                  const a = live[ctx2.p0DataIndex], b = live[ctx2.p1DataIndex];
                  if (a===null||b===null) return "transparent";
                  // 2026-12-18 (operator): green up to ideal + 0.1 s, red above
                  const aUp = isOverCt(a, ideal), bUp = isOverCt(b, ideal), lim = ctLimit(ideal);
                  if (!aUp && !bUp) return STATUS_CLR["RUNNING"];
                  if (aUp && bUp)   return STATUS_CLR["BREAKDOWN"];
                  const ratio = Math.abs(a-lim)/Math.abs(a-b);
                  const c2 = chartRef.current?.getContext("2d");
                  if (!c2) return STATUS_CLR["RUNNING"];
                  const grad = c2.createLinearGradient(ctx2.p0.x, 0, ctx2.p1.x, 0);
                  if (aUp) {
                    grad.addColorStop(0,                      STATUS_CLR["BREAKDOWN"]);
                    grad.addColorStop(Math.max(0,ratio-0.3),  STATUS_CLR["BREAKDOWN"]);
                    grad.addColorStop(ratio,                  STATUS_CLR["QUALITY ISSUE"]);
                    grad.addColorStop(Math.min(1,ratio+0.3),  STATUS_CLR["RUNNING"]);
                    grad.addColorStop(1,                      STATUS_CLR["RUNNING"]);
                  } else {
                    grad.addColorStop(0,                      STATUS_CLR["RUNNING"]);
                    grad.addColorStop(Math.max(0,ratio-0.3),  STATUS_CLR["RUNNING"]);
                    grad.addColorStop(ratio,                  STATUS_CLR["QUALITY ISSUE"]);
                    grad.addColorStop(Math.min(1,ratio+0.3),  STATUS_CLR["BREAKDOWN"]);
                    grad.addColorStop(1,                      STATUS_CLR["BREAKDOWN"]);
                  }
                  return grad;
                },
              },
            },
            {
              label: `Threshold ${ideal}s`,
              data: Array(20).fill(ideal),
              borderColor: "rgba(251,191,36,0.85)",
              borderWidth:2, borderDash:[6,4],
              pointRadius:0, fill:false, tension:0,
            },
          ],
        },
        options:{
          responsive:true, maintainAspectRatio:false, animation:false,
          interaction:{intersect:false, mode:"index"},
          plugins:{
            legend:{ position:"top", align:"end", labels:{ color:textSub, boxWidth:12, font:{size:11}, usePointStyle:true, padding:10 } },
            tooltip:{
              backgroundColor: D?"#0d1420":"#fff",
              titleColor:text, bodyColor:textSub, borderColor:border, borderWidth:1, padding:10,
              titleFont:{size:12}, bodyFont:{size:12},
              callbacks:{
                title: i => `Cycle #${i[0].label}`,
                label: c => {
                  if (c.datasetIndex===1) return ` Threshold: ${ideal}s`;
                  const v = c.parsed.y;
                  return v===null ? " No data" : ` ${v.toFixed(2)}s  ${isOverCt(v, ideal)?"⚠ Above":"✓ Below"} target`;
                },
              },
            },
          },
          scales:{
            y:{
              beginAtZero:false,
              suggestedMin: Math.max(0, Math.floor(Math.min(mn-pad, ideal-8))),
              suggestedMax: Math.ceil(Math.max(mx+pad, ideal+6)),
              grid:{ color:D?"rgba(255,255,255,0.04)":"rgba(0,0,0,0.04)", drawBorder:false },
              border:{ display:false },
              ticks:{ color:textSub, font:{size:11}, callback:v=>`${Math.round(v)}s`, maxTicksLimit:7 },
            },
            x:{
              grid:{ color:D?"rgba(255,255,255,0.04)":"rgba(0,0,0,0.04)", drawBorder:false },
              border:{ display:false },
              ticks:{ color:textSub, font:{size:11} },
            },
          },
        },
      });
      return;
    }

    // ── Bar label plugin: value on top of each bar ────────────
    const topLabelPlugin = {
      id: "topLabels",
      afterDatasetsDraw(chart) {
        const { ctx: c } = chart;
        chart.data.datasets.forEach((ds, di) => {
          if (ds.type === "line") return;
          const meta = chart.getDatasetMeta(di);
          if (meta.hidden) return;
          meta.data.forEach((bar, j) => {
            const v = ds.data[j];
            if (!v) return;
            c.save();
            c.font = "700 9px 'Segoe UI',sans-serif";
            c.fillStyle = D ? "#c8d3e8" : "#374151";
            c.textAlign = "center";
            c.textBaseline = "bottom";
            c.fillText(fmtPcs(v), bar.x, bar.y - 2);
            c.restore();
          });
        });
      },
    };

    let labels = [], barData = [], planData = [], chartTitle2 = "";

    if (mode === "weekly") {
      // Rolling last 7 days — each bar = that day's own total (non-cumulative)
      const today = new Date();
      for (let i = 6; i >= 0; i--) {
        const d = new Date(today);
        d.setDate(today.getDate() - i);
        const k = d.toISOString().slice(0, 10);
        const entry = (hist || []).find(r => r.record_date === k);
        labels.push(d.toLocaleDateString("en-IN", { day:"numeric", month:"short" }));
        barData.push(Number(entry?.total_actual) || 0);
        planData.push(Number(entry?.total_plan)   || 0);
      }

    } else if (mode === "monthly") {
      // Current month only — week-wise cumulative (W1, W1+W2, …)
      const now = new Date();
      const yr = now.getFullYear(), mo = now.getMonth();
      chartTitle2 = now.toLocaleDateString("en-IN", { month:"long", year:"numeric" });
      const monthHist = (hist || []).filter(d => {
        const dt = new Date(d.record_date);
        return dt.getFullYear() === yr && dt.getMonth() === mo;
      });
      const byWeek = {};
      for (const d of monthHist) {
        const dt = new Date(d.record_date);
        const wk = `W${Math.ceil(dt.getDate() / 7)}`;
        if (!byWeek[wk]) byWeek[wk] = { plan:0, actual:0 };
        byWeek[wk].plan   += Number(d.total_plan)   || 0;
        byWeek[wk].actual += Number(d.total_actual) || 0;
      }
      let cp = 0, ca = 0;
      for (const wk of Object.keys(byWeek).sort()) {
        cp += byWeek[wk].plan; ca += byWeek[wk].actual;
        labels.push(wk); planData.push(cp); barData.push(ca);
      }

    } else if (mode === "yearly") {
      // Selected financial year (Apr–Mar) — month-wise cumulative
      const fyStart = fyStartYear ?? curFyStart;
      chartTitle2 = `FY${String(fyStart).slice(-2)}-${String(fyStart+1).slice(-2)}`;
      const fyMonths = Array.from({ length:12 }, (_, i) => {
        const m = (3 + i) % 12;
        const y = m >= 3 ? fyStart : fyStart + 1;
        return { year:y, month:m, label: new Date(y, m, 1).toLocaleDateString("en-IN", { month:"short" }) };
      });
      const byMo = {};
      for (const d of (hist || [])) {
        const dt = new Date(d.record_date);
        const k  = `${dt.getFullYear()}-${dt.getMonth()}`;
        if (!byMo[k]) byMo[k] = { plan:0, actual:0 };
        byMo[k].plan   += Number(d.total_plan)   || 0;
        byMo[k].actual += Number(d.total_actual) || 0;
      }
      let cp = 0, ca = 0;
      for (const fm of fyMonths) {
        const k = `${fm.year}-${fm.month}`;
        if (!byMo[k]) continue;           // skip future months with no data
        cp += byMo[k].plan; ca += byMo[k].actual;
        labels.push(fm.label); planData.push(cp); barData.push(ca);
      }
    }

    const barColors  = barData.map((a,i) => a >= planData[i] ? `${STATUS_CLR["RUNNING"]}88` : `${STATUS_CLR["BREAKDOWN"]}88`);
    const barBorders = barData.map((a,i) => a >= planData[i] ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"]);

    chartInst.current = new window.Chart(ctx, {
      type: "bar",
      data: {
        labels,
        datasets: [
          { type:"bar",  label:"Actual", data:barData,  backgroundColor:barColors,  borderColor:barBorders, borderWidth:1.5, borderRadius:3, order:2 },
          { type:"line", label:"Plan",   data:planData, borderColor:STATUS_CLR["SETUP"], borderWidth:2.5, borderDash:[6,4], pointRadius:3, pointBackgroundColor:STATUS_CLR["SETUP"], pointBorderColor:D?"#060912":"#fff", pointBorderWidth:1.5, tension:0.3, fill:false, order:1 },
        ],
      },
      options: {
        responsive:true, maintainAspectRatio:false, animation:{duration:400},
        interaction:{intersect:false, mode:"index"},
        layout:{ padding:{ top:18 } },
        plugins:{
          title:{
            display: true,
            text: mode === "weekly"  ? "Production  · Daily (Last 7 days)"
                : mode === "monthly" ? `Production  ·  ${chartTitle2 || "Monthly"}`
                :                     `Production  ·  ${chartTitle2 || "Yearly"}`,
            color: text,
            font:{ size:13, weight:900, family:"'Segoe UI',sans-serif" },
            padding:{ top:4, bottom:8 },
            align:"start",
          },
          legend:{ position:"top", align:"end", labels:{ color:textSub, boxWidth:12, font:{size:11}, usePointStyle:true, padding:10 } },
          tooltip:{
            backgroundColor:D?"#0d1420":"#fff", titleColor:text, bodyColor:textSub, borderColor:border, borderWidth:1, padding:10, titleFont:{size:12}, bodyFont:{size:12},
            callbacks:{
              title: items => chartTitle2 ? `${items[0].label}  (${chartTitle2})` : items[0].label,
              label: c => {
                // 2026-06-04 — Operator: hover par US DIN ka apna plan+actual
                // dikhe, running cumulative nahi (e.g. "2 Jun  Plan 3720 / Actual N").
                // Har bar pehle se us din ka total hai, to seedha c.parsed.y dikhao.
                return ` ${c.dataset.label}: ${c.parsed.y.toLocaleString()} pcs`;
              },
            },
          },
        },
        scales:{
          y:{ beginAtZero:true, grid:{color:D?"rgba(255,255,255,0.04)":"rgba(0,0,0,0.04)",drawBorder:false}, border:{display:false}, ticks:{color:textSub,font:{size:11},callback:v=>fmtPcs(v),maxTicksLimit:6} },
          x:{ grid:{color:D?"rgba(255,255,255,0.04)":"rgba(0,0,0,0.04)",drawBorder:false}, border:{display:false}, ticks:{color:textSub,font:{size:11},maxRotation:40} },
        },
      },
      plugins: [topLabelPlugin],
    });
  };

  // ── CMS Chart — ECG-style spike graph ────────────────────────
  useChartJS(() => {
    if (chartMode !== "ct" || !cmsChartRef.current || !chartReady) return;

    // Use filtered dataset (slot/part/NG filters applied via useMemo above).
    // Fall back to live ctData when no DB rows exist yet.
    const hasFull = filteredCms.length > 0;
    const fullSorted = hasFull
      ? filteredCms
      : [...ctData]
          .reverse()
          .map((v, i) => v !== null ? { ct_value: v, cycle_seq: i + 1, ts: null } : null)
          .filter(Boolean);

    cmsSortedRef.current = fullSorted;
    // Shift just changed + no cycles yet → destroy the stale chart from
    // the previous shift so the graph area goes empty instead of keeping
    // the old spikes visible until new data comes in.
    if (fullSorted.length === 0) {
      if (cmsChartInst.current) {
        cmsChartInst.current.destroy();
        cmsChartInst.current = null;
      }
      return;
    }

    // Visible window: CT_WINDOW (25) cycles. Slider controls start index.
    const WINDOW   = CT_WINDOW;
    const maxStart = Math.max(0, fullSorted.length - WINDOW);
    const start    = cmsViewStart !== null ? Math.min(cmsViewStart, maxStart) : maxStart;
    const visSlice = fullSorted.slice(start, start + WINDOW);

    if (cmsChartInst.current) { cmsChartInst.current.destroy(); cmsChartInst.current = null; }

    const D2      = dark;
    const idealCT = line?.plc_config?.ideal_cycle_time || 15;
    const CT_TOL  = 0.009; // anything > ideal+0.009 = spike
    // 2026-10-12 — /ct-history gives `ideal` per cycle on a line with a model
    // timeline (YWD-SS: INNER 23 s / OUTER 14.4 s): each cycle is coloured
    // against the model that made it, not the model running now.
    const idealOf = (cy) => (cy && Number(cy.ideal) > 0 ? Number(cy.ideal) : idealCT);

    // 2026-09-28 — Loop Pipe shows the Ideal line only.  Those lines run
    // several processes off one register, so the DERIVED takt (working
    // minutes / plan) sat a fraction below ideal and drew a second
    // near-identical horizontal line that was read as cycle data.  The
    // takt figure is still on the Takt Time card.  Matched by name so a
    // future Loop Pipe line is covered without touching this file.
    const isLoopPipe = /^\s*loop[\s_-]*pipe/i.test(line?.line_name || "");
    const hideTakt = isLoopPipe;

    // ── Hourly slot dividers ─────────────────────────────────────
    // Shift slots from refs (avoids stale closure dep issues).
    // Sort by relative position within the shift so night shifts that wrap
    // past midnight (e.g. 18:30 → 03:15) order correctly: evening slots
    // first, then post-midnight slots.
    const _curShiftName = rtRef.current?.shift_name || "A";
    const _curShiftCfg  = (lineRef.current?.shifts || []).find(s => s.shift_name === _curShiftName);
    const _sStart = toMin(_curShiftCfg?.start_time || "08:30");
    const _shiftSlots = (lineRef.current?.hourly_slots || [])
      .filter(s => s.shift_name === _curShiftName)
      .sort((a,b) => {
        const aMin = toMin(a.start_time), bMin = toMin(b.start_time);
        const aRel = aMin >= _sStart ? aMin - _sStart : aMin + 1440 - _sStart;
        const bRel = bMin >= _sStart ? bMin - _sStart : bMin + 1440 - _sStart;
        return aRel - bRel;
      });

    const hourlySlotPlugin = {
      id: "cmsHourlySlots",
      afterDraw(chart) {
        const { ctx: c, scales } = chart;
        const xScale = scales.x, yScale = scales.y;
        let prevLabel = null, slotStartX = xScale.left, slotLabel = "";
        const drawDiv = (x, label, startX) => {
          c.save();
          c.strokeStyle = D2 ? "rgba(255,255,255,0.18)" : "rgba(0,0,0,0.12)";
          c.lineWidth = 1.5; c.setLineDash([4,3]);
          c.beginPath(); c.moveTo(x, yScale.top+18); c.lineTo(x, yScale.bottom); c.stroke();
          c.setLineDash([]);
          c.font = "800 9px 'Segoe UI',sans-serif";
          c.fillStyle = D2 ? "rgba(150,180,220,0.85)" : "rgba(40,70,130,0.75)";
          c.textAlign = "center";
          c.fillText(label, (startX+x)/2, yScale.top+11);
          c.restore();
        };
        visSlice.forEach((cy, i) => {
          if (!cy.ts) return;
          const x = xScale.getPixelForValue(i);
          const dt = new Date(cy.ts);
          const cyMin = dt.getHours()*60 + dt.getMinutes();
          // Find which slot this cycle falls in
          const slot = _shiftSlots.find(s => {
            const ssM = toMin(s.start_time), seM = toMin(s.end_time);
            return cyMin >= ssM && cyMin < seM;
          });
          const lbl = slot ? slot.slot_label : `${String(dt.getHours()).padStart(2,"0")}:00`;
          if (prevLabel === null) { prevLabel = lbl; slotLabel = lbl; }
          else if (lbl !== prevLabel) {
            drawDiv(x, slotLabel, slotStartX);
            slotStartX = x; slotLabel = lbl; prevLabel = lbl;
          }
        });
        if (visSlice.length > 0 && prevLabel) {
          c.save();
          c.font = "800 9px 'Segoe UI',sans-serif";
          c.fillStyle = D2 ? "rgba(150,180,220,0.85)" : "rgba(40,70,130,0.75)";
          c.textAlign = "center";
          c.fillText(slotLabel, (slotStartX+xScale.right)/2, yScale.top+11);
          c.restore();
        }
      },
    };

    // ── Cycle number label on every dot ─────────────────────────
    // 2026-05-18-r13 — In portrait mode the chart cell is smaller, so
    // labeling EVERY cycle dot creates an unreadable wall of "33.63s
    // 33.63s 33.63s …" stacked text (operator: "ye 33.63 kha se aa
    // rha h").  Now: portrait labels only spikes (>ideal) + every
    // 5th normal cycle.  Landscape behavior unchanged.
    const cycleLabelsPlugin = {
      id: "cycleLabels",
      afterDatasetsDraw(chart) {
        const { ctx: c } = chart;
        const meta = chart.getDatasetMeta(0);
        meta.data.forEach((pt, i) => {
          const cy = visSlice[i];
          if (!cy) return;
          const isNg = !!cy.is_ng;
          // Throttle labels in portrait — only NG + every 5th normal.
          // 2026-05-27 — Dropped the >Ideal-CT spike highlighting:
          // operator: "ng k liye jo ui tha vo sab shi kr".  OK cycles
          // are now always plain green text regardless of CT length.
          if (isPortrait && !isNg && i % 5 !== 0) return;
          c.save();
          c.font = `${isNg ? 700 : 500} 8px 'Segoe UI',sans-serif`;
          c.fillStyle = isNg
            ? STATUS_CLR["BREAKDOWN"]
            : D2 ? "rgba(100,200,130,0.7)" : "rgba(20,120,60,0.65)";
          c.textAlign = "center";
          c.textBaseline = "bottom";
          c.fillText(cy.ct_value + "s" + (isNg ? "  ⚠" : ""),
                     pt.x, pt.y - (isNg ? 7 : 4));
          c.restore();
        });
      },
    };

    // 2026-05-27 — Binary: OK = green (always), NG = red (always).
    // Operator: ">ideal ct wala bhi red dikha rha tha jo confusing tha,
    // sirf real NG hi red ho".  Earlier amber/red-on-OK was based on
    // CT vs ideal, which made long-but-OK cycles look like NG.  Now
    // colour purely tells you bit_type, CT goes in the label / tooltip.
    const ptColors = visSlice.map(cy =>
      cy.is_ng ? STATUS_CLR["BREAKDOWN"] : STATUS_CLR["RUNNING"]);
    // 2026-05-27 — Radius keyed on is_ng (not CT-vs-ideal) so a long
    // OK cycle stays the same size as a regular OK, and only NG dots
    // stand out larger.
    const ptRadius = visSlice.map(cy => cy.is_ng ? 5 : 3);
    const ptHoverR = visSlice.map(cy => cy.is_ng ? 9 : 6);

    // 2026-05-18-r7 — Y-AXIS HARD CAP at 40s.  Same fix that
    // WallboardLeft.jsx got: a single 60s+ outlier was forcing the
    // auto-scaled y-axis up to 70-80s, which squashed every normal
    // 12-25s cycle into a flat band at the bottom of the chart.
    // Operator complaint (Fullscreen 9:16): "SARI DOT DOT HI DIKH RHI
    // H".  Clamp the plotted values at 40s; tooltip + dot-click stay
    // on the REAL ct_value (so video URL + numeric readouts honor
    // the true cycle time).
    //  2026-09-28 — Operator: Loop Pipe ka graph 30s tak hi.  Its ideal is
    //  9.5s, so a 40s ceiling left the band the cycles actually live in
    //  squashed into the bottom quarter.  Everything else keeps 40s.
    //  Cycles above the cap still plot at the ceiling with a white ring and
    //  the tooltip reads the real value, exactly as it did at 40s.
    const Y_CAP   = isLoopPipe ? 30 : 40;
    const ptBorder  = visSlice.map(cy => cy.ct_value > Y_CAP
                                       ? "#ffffff"
                                       : (D2 ? "#060912" : "#ffffff"));
    const ptBorderW = visSlice.map(cy => cy.ct_value > Y_CAP ? 2.5 : 1);
    const plotData  = visSlice.map(cy => cy.ct_value == null
                                       ? null
                                       : Math.min(cy.ct_value, Y_CAP));

    const ctx2 = cmsChartRef.current.getContext("2d");
    cmsChartInst.current = new window.Chart(ctx2, {
      type: "line",
      data: {
        labels: visSlice.map(cy => cy.cycle_seq),
        datasets: [
          {
            label: "Cycle Time",
            // 2026-05-18-r7 — plotData clamps at Y_CAP (40s) so the
            // chart stays readable when one cycle blows past 60s.
            data: plotData,
            borderWidth: 2,
            tension: 0,
            fill: false,
            spanGaps: false,
            pointBackgroundColor: ptColors,
            pointBorderColor: ptBorder,
            pointBorderWidth: ptBorderW,
            pointRadius: ptRadius,
            pointHoverRadius: ptHoverR,
            segment: {
              borderColor: seg => {
                // 2026-05-28 — Per operator clarification: LINE segment
                // colour is CT-vs-ideal based ("target line se upr red,
                // niche green") — gradient at crossings.  DOTS still
                // stay binary (OK green / NG red, via ptColors above).
                // Tooltip box also stays binary (NG=red, OK=white).
                const aCy = visSlice[seg.p0DataIndex];
                const bCy = visSlice[seg.p1DataIndex];
                const a = aCy?.ct_value;
                const b = bCy?.ct_value;
                if (a == null || b == null) return "transparent";
                // 2026-12-18 (operator): green up to ideal + 0.1 s (from 18-12), red above; iA / iB = the limits
                const iA  = ctLimit(idealOf(aCy), aCy?.record_date);
                const iB  = ctLimit(idealOf(bCy), bCy?.record_date);
                const aUp = isOverCt(a, idealOf(aCy), aCy?.record_date);
                const bUp = isOverCt(b, idealOf(bCy), bCy?.record_date);
                // Both above ideal → solid red line
                if (aUp && bUp) return `${STATUS_CLR["BREAKDOWN"]}cc`;
                // Both below ideal → solid green line
                if (!aUp && !bUp) return `${STATUS_CLR["RUNNING"]}cc`;
                // Crossing the ideal line — gradient at the crossing point
                const c2 = cmsChartRef.current?.getContext("2d");
                if (!c2 || seg.p0.x === seg.p1.x) {
                  return aUp ? `${STATUS_CLR["BREAKDOWN"]}cc` : `${STATUS_CLR["RUNNING"]}cc`;
                }
                const ratio = Math.max(0.01, Math.min(0.99,
                  Math.abs(a - (iA + iB) / 2) / Math.abs(a - b)
                ));
                const grad = c2.createLinearGradient(seg.p0.x, 0, seg.p1.x, 0);
                if (aUp) {
                  // falling from above ideal → red → green
                  grad.addColorStop(0,                          `${STATUS_CLR["BREAKDOWN"]}cc`);
                  grad.addColorStop(Math.max(0, ratio - 0.01), `${STATUS_CLR["BREAKDOWN"]}cc`);
                  grad.addColorStop(Math.min(1, ratio + 0.01), `${STATUS_CLR["RUNNING"]}cc`);
                  grad.addColorStop(1,                          `${STATUS_CLR["RUNNING"]}cc`);
                } else {
                  // rising from below ideal → green → red
                  grad.addColorStop(0,                          `${STATUS_CLR["RUNNING"]}cc`);
                  grad.addColorStop(Math.max(0, ratio - 0.01), `${STATUS_CLR["RUNNING"]}cc`);
                  grad.addColorStop(Math.min(1, ratio + 0.01), `${STATUS_CLR["BREAKDOWN"]}cc`);
                  grad.addColorStop(1,                          `${STATUS_CLR["BREAKDOWN"]}cc`);
                }
                return grad;
              },
            },
          },
          {
            type: "line",
            label: `Ideal ${idealCT}s`,
            data: visSlice.map(idealOf),
            stepped: "middle",
            borderColor: "rgba(251,191,36,0.7)",
            borderWidth: 1.5,
            borderDash: [5, 4],
            pointRadius: 0,
            fill: false,
            tension: 0,
          },
          // Takt = customer demand rhythm.  Surfaced when rt.takt_seconds
          // is provided AND differs from ideal by >0.1s.  Helps the
          // supervisor see whether the machine is running TO TAKT (not
          // just to its mechanical capability).
          // 2026-05-18-r13 — Suppressed in portrait so the small CT
          // cell doesn't carry an extra 33.63s horizontal line that
          // operators mistake for cycle data.  Takt info is still
          // shown in the Takt Time card to the right of the gauges.
          ...(!isPortrait && !hideTakt && rt?.takt_seconds && Math.abs(rt.takt_seconds - idealCT) > 0.1 ? [{
            type: "line",
            label: `Takt ${Number(rt.takt_seconds).toFixed(2)}s`,
            data: Array(visSlice.length).fill(Number(rt.takt_seconds)),
            borderColor: "rgba(96,165,250,0.85)",   // cyan-blue
            borderWidth: 2,
            borderDash: [10, 4],
            pointRadius: 0,
            fill: false,
            tension: 0,
          }] : []),
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        layout: { padding: { top: 30, bottom: 2 } },
        // 2026-05-18-r12 — `intersect:false, mode:"index", axis:"x"`
        // so a click ANYWHERE along an X-column opens that cycle's
        // video.  Same fix WallboardLeft.jsx got — pixel-perfect dot
        // hit was almost impossible on a 65" wallboard, and now-also
        // on the smaller portrait-quad CT cell.  Operator complaint:
        // "video kyu nhi aati h baar same issue h".
        interaction: { intersect: false, mode: "index", axis: "x" },
        onClick: (evt, _els, chart) => {
          // Two-path hit detection:
          //   1. Chart.js `index` mode — finds the cycle index closest
          //      to the click's X position (forgiving on small dots).
          //   2. Manual xScale.getValueForPixel fallback for dead zones
          //      between bars or outside the dataset's interaction area.
          // `evt` (not evt.native) so both paths use the chart-px x/y that
          // zoomEventPlugin corrected; without zoom it equals the old values.
          let idx = -1;
          const els = chart.getElementsAtEventForMode(
            evt, "index", { intersect: false, axis: "x" }, false);
          const hit = els && els.find ? els.find(e => e.datasetIndex === 0) : null;
          if (hit) {
            idx = hit.index;
          } else if (evt.x != null && chart.scales?.x) {
            const v = chart.scales.x.getValueForPixel(evt.x);
            if (v != null) idx = Math.round(v);
          }
          if (idx < 0 || idx >= visSlice.length) return;
          const cy = visSlice[idx];
          if (!cy) return;
          // Fetch video from Deep backend; it looks up part_code in _ct_log
          // and proxies to the New-folder-2 camera server.
          const recDate = rtRef.current?.record_date || new Date().toISOString().slice(0,10);
          const shiftNm = rtRef.current?.shift_name || "";
          const qs = `date=${recDate}&shift=${encodeURIComponent(shiftNm)}&cycle_seq=${cy.cycle_seq}`;
          // 2026-05-27 — Always use cycle_seq time-window endpoint, not
          // by-part MP4.  Same operator complaint as above: when many
          // cycles share one part_code (scanner stuck), by-part returns
          // the same file for every click.  Time-window slices unique
          // clips per cycle from the rolling TS using each cycle's ts.
          const videoSrc =
            `/api/lines/${lineId}/cycle-video?${qs}`
            + `&t=${cy.cycle_seq || Date.now()}`
            + `&token=${encodeURIComponent(sessionStorage.getItem("mes_token")||"")}`;
          // 2026-06-01 — Permanent archive fallback for older dots whose
          // rolling-TS clip is gone (see openCycleVideo).  FI main line,
          // machine_seq=0.  Used only when the live cut 404s.
          const archiveSrc =
            `/api/lines/${lineId}/archive-video?${qs}&machine_seq=0`
            + `&t=${cy.cycle_seq || Date.now()}`
            + `&token=${encodeURIComponent(sessionStorage.getItem("mes_token")||"")}`;
          // 2026-08-22 — the chart's dot-click built its own URLs and opened the
          // modal directly, so it skipped the wait-clock that openCycleVideo sets
          // up.  The counter under "Loading cycle video" is driven by
          // vidWaitStart, so from here it never started and every clip read 0.0s —
          // and the Waiting Time page got no sample for the way operators most
          // often open a clip.  Start both here.  Only refs / stable setState /
          // the imported startTimer are touched, so the memoised chart callback
          // cannot capture a stale copy of them.
          setVidWait(0);
          vidWaitStart.current = performance.now();
          vidTimerRef.current = startTimer("video",
            String(lineRef.current?.line_name || `line ${lineId}`) + " · Final Inspection",
            { lineId });
          setVideoModal({ ...cy, loading: false, video_url: videoSrc, _archive_url: archiveSrc });
          setShowModalUI(!pipActive);
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            // 2026-05-27 — Per-cycle tooltip styling.  Operator: NG
            // cycles ka hover box bhi red ho, OK ka mat chedna.  We
            // dynamically swap `backgroundColor` + `borderColor` based
            // on whichever cycle the cursor is over.
            backgroundColor: ctx => {
              const idx = ctx.tooltip?.dataPoints?.[0]?.dataIndex;
              const cy  = idx != null ? visSlice[idx] : null;
              if (cy?.is_ng) return D2 ? "#3a0d10" : "#fee2e2";
              return D2 ? "#0d1420" : "#fff";
            },
            titleColor: ctx => {
              const idx = ctx.tooltip?.dataPoints?.[0]?.dataIndex;
              const cy  = idx != null ? visSlice[idx] : null;
              if (cy?.is_ng) return "#fecaca";
              return D2 ? "#e8edf5" : "#0f172a";
            },
            bodyColor:  ctx => {
              const idx = ctx.tooltip?.dataPoints?.[0]?.dataIndex;
              const cy  = idx != null ? visSlice[idx] : null;
              if (cy?.is_ng) return "#fecaca";
              return D2 ? "#8092af" : "#374151";
            },
            borderColor: ctx => {
              const idx = ctx.tooltip?.dataPoints?.[0]?.dataIndex;
              const cy  = idx != null ? visSlice[idx] : null;
              if (cy?.is_ng) return "#ef4444";
              return D2 ? "#141e2e" : "#b8c8dc";
            },
            borderWidth: 1, padding: 10,
            callbacks: {
              title: items => `Cycle #${items[0].label}`,
              label: c => {
                if (c.datasetIndex === 1) return ` Ideal: ${idealCT}s`;
                // 2026-05-18-r7 — Tooltip always shows the REAL ct
                // from visSlice, not the clamped `c.parsed.y` — so a
                // 312s outlier reads as 312s here (with a clamp
                // note) instead of silently appearing as 40s.
                const cy   = visSlice[c.dataIndex];
                const real = cy?.ct_value;
                if (real == null) return " —";
                const t  = cy?.ts ? new Date(cy.ts).toLocaleTimeString("en-IN",
                  { hour:"2-digit", minute:"2-digit", second:"2-digit" }) : "";
                // 2026-05-27 — Pure binary tag now.  Operator: ">ideal
                // wala bhi red dikha tha confusing".  OK = always "OK ✓"
                // regardless of CT vs ideal; NG = always "⚠ NG".  Slow
                // cycles still show actual CT in the tooltip (e.g.
                // "CT: 15.59s") so the data is visible — just no false
                // alarm via the status text.
                const msg = cy?.is_ng ? "⚠ Alarm" : "✓ OK";
                const tag = real > Y_CAP ? `  (>${Y_CAP}s clamped)` : "";
                const out = [` CT: ${real}s${tag}  ${msg}`];
                if (cy?.part_code) out.push(` Part: ${cy.part_code}`);
                if (t) out.push(` Time: ${t}`);
                out.push(` 🎥 Click for video`);
                return out;
              },
            },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            // 2026-05-27 — Operator: "graph 0 se 40s kr de bs".
            // Earlier the chart pinned at [idealCT-8, 40] which made
            // the floor wander with model (7-15s).  Fixed at 0-40 now
            // so post-NG OK rows that drop to ~5s remain visible and
            // dot positions stay comparable across models.
            min: 0,
            max: Y_CAP,
            grid:   { color: D2 ? "rgba(255,255,255,0.04)" : "rgba(0,0,0,0.04)", drawBorder: false },
            border: { display: false },
            ticks:  { color: D2 ? "#8092af" : "#374151", font: { size: 11 }, callback: v => `${Math.round(v)}s`, maxTicksLimit: 7 },
          },
          x: {
            grid:   { display: false },
            border: { display: false },
            ticks:  { display: false },
          },
        },
        // 2026-05-18-r12 — Cursor pointer canvas-wide.  With index-mode
        // click detection, ANY click on a cycle column opens the
        // video — operator shouldn't have to guess where exactly to
        // tap, so the whole chart area shows the clickable cursor.
        onHover: (evt) => {
          if (evt?.native?.target) evt.native.target.style.cursor = "pointer";
        },
      },
      plugins: [hourlySlotPlugin, cycleLabelsPlugin, zoomEventPlugin],
    });
    // 2026-10-31 — Under CSS zoom (LAN panel zoom, PanelZoom in App.jsx)
    // a new chart sizes itself from the zoomed getBoundingClientRect (516 px
    // instead of 539), and its ResizeObserver fixes it ~100 ms later, so the
    // graph shrank and snapped back on every rebuild (each data poll). When
    // the box's on-screen width differs from its layout width, give the
    // chart the layout size straight away; the observer then sees no change.
    try {
      const box = cmsChartRef.current.parentElement;
      if (Math.abs(box.getBoundingClientRect().width - box.offsetWidth) > 0.5) {
        const cs  = getComputedStyle(box);
        const w = box.clientWidth  - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
        const h = box.clientHeight - parseFloat(cs.paddingTop)  - parseFloat(cs.paddingBottom);
        if (w > 0 && h > 0) cmsChartInst.current.resize(w, h);
      }
    } catch (_) {}
    // 2026-05-18-r9 — `isPortrait` added so the chart instance is
    // destroyed + rebuilt when the operator toggles orientation.
    // The cmsChartRef canvas lives in DIFFERENT DOM positions for
    // landscape (inside the toggle-chart card) vs portrait (inside
    // the quad panel's top-left cell) — Chart.js gets confused if
    // we don't rebuild on the swap.
  }, [dark, chartMode, filteredCms, chartReady, cmsViewStart, isPortrait]); // eslint-disable-line

  // ── Live rt update for fallback (when ct_log DB has no data yet) ─
  useEffect(() => {
    if (chartMode !== "ct" || !cmsChartInst.current || cmsData.length > 0 || !rt) return;
    const idealCT = line?.plc_config?.ideal_cycle_time || 15;
    const vals = [...ctData].reverse().filter(v => v !== null);
    if (!vals.length) return;
    // 2026-12-18: dots green up to ideal + 0.1 s, red above (utils/ctTolerance; was ±0.009 with amber)
    // 2026-05-18-r7 — Clamp the fallback live values at the same 40s
    // cap used for the main chart, otherwise an outlier coming
    // through the rt path would still blow up the y-axis.
    const Y_CAP2 = /^\s*loop[\s_-]*pipe/i.test(line?.line_name || "") ? 30 : 40;
    cmsChartInst.current.data.datasets[0].data =
      vals.map(v => v == null ? null : Math.min(v, Y_CAP2));
    cmsChartInst.current.data.datasets[0].pointBackgroundColor =
      vals.map(v => isOverCt(v, idealCT) ? STATUS_CLR["BREAKDOWN"] : STATUS_CLR["RUNNING"]);
    cmsChartInst.current.data.datasets[0].pointRadius =
      vals.map(v => isOverCt(v, idealCT) ? 5 : 3);
    cmsChartInst.current.data.datasets[0].pointBorderColor =
      vals.map(v => v > Y_CAP2 ? "#ffffff" : (dark ? "#060912" : "#ffffff"));
    cmsChartInst.current.data.datasets[0].pointBorderWidth =
      vals.map(v => v > Y_CAP2 ? 2.5 : 1);
    cmsChartInst.current.data.datasets[1].data = Array(vals.length).fill(idealCT);
    cmsChartInst.current.update("none");
  }, [rt]); // eslint-disable-line

  const [isFS, setIsFS] = useState(!!document.fullscreenElement);
  useEffect(() => {
    const onChange = () => setIsFS(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);

  const toggleFS = () => {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen();
    else document.exitFullscreen();
  };

  // Video modal "expanded" mode. CSS-only — the modal fills the whole viewport.
  // We deliberately do NOT use the video element's native fullscreen API,
  // because exiting native fullscreen via Esc also drops the outer dashboard
  // fullscreen (Chrome behaviour). With Keyboard Lock below we can instead
  // intercept Esc ourselves and collapse just the video.
  const [videoExpanded, setVideoExpanded] = useState(false);

  // Keyboard Lock: when the dashboard is in browser fullscreen we need to
  // capture Esc so we can decide what it should do (close video? collapse
  // expanded video? exit dashboard fullscreen?) instead of the browser
  // unconditionally exiting fullscreen. Chrome/Edge support this; other
  // browsers silently fall back to default behaviour.
  useEffect(() => {
    if (!isFS) return;
    let locked = false;
    const kb = navigator.keyboard;
    if (kb && typeof kb.lock === "function") {
      kb.lock(["Escape"]).then(() => { locked = true; }).catch(() => {});
    }
    return () => {
      if (locked && kb && typeof kb.unlock === "function") {
        try { kb.unlock(); } catch {}
      }
    };
  }, [isFS]);

  // Global Esc handler — priority order:
  //   1. If video is expanded → collapse it (dashboard FS stays).
  //   2. Else if video modal is open → close the modal (dashboard FS stays).
  //   3. Else → let the browser handle it (exits dashboard fullscreen normally).
  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== "Escape") return;
      if (videoExpanded) {
        e.preventDefault();
        e.stopPropagation();
        setVideoExpanded(false);
        return;
      }
      // Dependency list below must include pipActive for fresh reads.
      if (videoModal) {
        e.preventDefault();
        e.stopPropagation();
        if (pipActive) {
          // PiP is playing — just hide the modal chrome, keep video mounted
          setShowModalUI(false);
        } else {
          if (videoModal.video_url) {
            /* blob cleanup no longer needed — video uses streaming URL */
          }
          setVideoModal(null);
          setShowModalUI(false);
        }
        return;
      }
      // otherwise: let Esc fall through and exit dashboard FS (default)
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [videoExpanded, videoModal, pipActive]);

  // If the modal closes via any path, don't leave expanded mode stuck on.
  useEffect(() => {
    if (!videoModal && videoExpanded) setVideoExpanded(false);
  }, [videoModal]); // eslint-disable-line

  // 2026-09-14 — This line has no live dashboard table (never provisioned).
  // Render a clear message so the page OPENS instead of spinning forever on
  // "CONNECTING…" (and reload-looping). The line name still shows if loaded.
  if (notProvisioned && !rt) return (
    <div style={{height:"100vh",display:"flex",alignItems:"center",justifyContent:"center",
      background:D?"#060912":"#f0f4f8",flexDirection:"column",gap:14,padding:24,textAlign:"center"}}>
      <div style={{fontSize:44,lineHeight:1}}>📊</div>
      <span style={{fontSize:20,fontWeight:800,color:D?"#e2e8f0":"#1e293b"}}>
        {line ? (line.line_name || line.line_code || "—") : `Line ${lineId}`}
      </span>
      <span style={{fontSize:15,fontWeight:600,color:"#8092af",maxWidth:520}}>
        Live dashboard is not configured for this line yet.
      </span>
      <span style={{fontSize:12,color:"#5b6b86",maxWidth:520}}>
        No production data is being collected for this line, so there is nothing to display.
      </span>
    </div>
  );

  if (!rt || !line) return (
    <div style={{height:"100vh",display:"flex",alignItems:"center",justifyContent:"center",
      background:D?"#060912":"#f0f4f8",flexDirection:"column",gap:12}}>
      <div style={{width:40,height:40,borderRadius:"50%",
        border:`4px solid ${D?"#141e2e":"#e2e8f0"}`,
        borderTopColor:STATUS_CLR["QUALITY ISSUE"],
        animation:"spin .7s linear infinite"}}/>
      <span style={{fontSize:14,fontWeight:600,color:"#8092af",letterSpacing:".1em"}}>CONNECTING…</span>
      <style>{`@keyframes spin{to{transform:rotate(360deg)}}`}</style>
    </div>
  );

  // ── Derived values ────────────────────────────────────────────
  // During a gap-shift phase, display the frozen previous-shift snapshot
  // so the screen doesn't blank out between shifts.
  const _rawRt        = (gapShift && frozenRtRef.current) ? frozenRtRef.current : rt;
  // 2026-06-06 — OK-count stuck-guard ONLY.  Both UIs read the PLC register
  // (D101/D102) — the SAME source — so they always match.  The 619 bug = the
  // collector latched the previous shift's Final OK count at rollover; guard it:
  // if ok_count >> this shift's real cycle count (cmsData, which resets every
  // shift) use the real OK count for OK + Actual + the OK/actual hourly slots.
  // NG (= D102 register) and the PLAN (shift_plan_completed / hour_*_plan) are
  // NOT touched — so NG stays exact and the realtime plan is intact.  No restart.
  // 2026-10-14 — count the cycles BEFORE the <7.5 s chart filter.  YWD-SS makes
  // ~half its parts 6.5-8 s apart (real, = D101), so the filtered cmsData held
  // 508 of 960 rows, this guard fired, OK dropped to 508 and the current hour
  // reconciled to max(0, 508 - Σpast) = 0 while the line was running.
  const _cyc          = Array.isArray(cmsData) ? cmsData : [];
  const _cycN         = Math.max(cmsRawCount || 0, _cyc.length);
  const _realOk       = _cycN ? Math.max(0, _cycN - ((_rawRt && _rawRt.ng_count) || 0)) : 0;
  const _okStuck      = !!(_rawRt && _cycN > 0 && (_rawRt.ok_count || 0) - _realOk > 200);
  const displayRt     = !_okStuck ? _rawRt : (() => {
    const o = { ...(_rawRt || {}) };
    o.ok_count = _realOk;
    const _tot = _realOk + ((o.ng_count) || 0);
    for (const k in o) {
      if (/^hour_.*_ok$/.test(k)     && o[k] > _realOk) o[k] = 0;   // time-bucket refills the
      if (/^hour_.*_actual$/.test(k) && o[k] > _tot)    o[k] = 0;   // real per-slot value
    }
    return o;   // ng_count / shift_plan_completed / hour_*_plan UNTOUCHED
  })();
  const okTotal       = displayRt.ok_count || 0;
  // 2026-06-02 (FINAL-v5) — NG badge = PLC D102 register (rt.ng_count), EXACT.
  // The collector now mirrors D102 byte-for-byte (no guard / hold / clamp — the
  // 301 was a collector LATCH bug, the PLC's real D102 was 2).  ct_log/L109 NG
  // sourcing REMOVED per operator.  Dashboard NG == D102, always.
  const ngTotal       = displayRt.ng_count || 0;
  const actual        = okTotal + ngTotal;
  const oee           = parseFloat(displayRt.overall_oee  || 0);
  const avail         = parseFloat(displayRt.availability || 0);
  const perf          = parseFloat(displayRt.performance  || 0);
  const qual          = parseFloat(displayRt.quality_oee  || 0);
  // 2026-05-18-r12 — Outlier-filtered shift average CT.
  // Operator spec: "33.43 ct aa rha h breakdown chal rha h to bhi" —
  // when a breakdown happens MID-CYCLE the L108 edge for that cycle
  // fires after the resume, so its ct_value reads (real-active-time
  // + breakdown-pause-time).  A single such cycle of 200s polluted
  // the shift average even though all other cycles were ~15s.
  //
  // Two-layer guard, mirroring the chart's Y_CAP=40s clamp:
  //   1. AbsoluteCap : drop any cycle > 40s (== the chart-clamp limit).
  //                    Anything beyond is almost certainly machine-
  //                    pause padding, not real cycle time.
  //   2. MedianFilter: of what remains, drop cycles > 2.5× the median.
  //                    Catches the "ladder bug → 60s every now and
  //                    then" pattern where 40s cap isn't enough.
  // Both filters report `excluded` count back for the operator info
  // chip rendered in the Cycle Time card body.
  const ctStats = (() => {
    if (cmsData.length === 0) {
      const actual = (displayRt.ok_count || 0) + (displayRt.ng_count || 0);
      return {
        avg: actual > 0 ? parseFloat(displayRt.ct_avg_20 || 0) : 0,
        used: 0, excluded: 0,
      };
    }
    const Y_CAP_AVG = 40;
    const raw = cmsData.map(cy => cy.ct_value).filter(v => v > 0);
    const capped = raw.filter(v => v <= Y_CAP_AVG);
    // Median of the capped subset for the 2.5× outlier guard.
    let median = 0;
    if (capped.length > 0) {
      const sorted = [...capped].sort((a,b) => a-b);
      const mid = Math.floor(sorted.length / 2);
      median = sorted.length % 2 === 0
        ? (sorted[mid-1] + sorted[mid]) / 2
        : sorted[mid];
    }
    const filtered = median > 0
      ? capped.filter(v => v <= median * 2.5)
      : capped;
    const used = filtered.length;
    const avg  = used > 0 ? filtered.reduce((a,b) => a+b, 0) / used : 0;
    // 2026-11-17 (operator: "avg actual ka nahi hai, actual se kam part ka
    // dikhata hai") — the Cycle Time card shows the average over ALL of this
    // shift's cycles (every actual part, stops included), not the filtered set.
    const allAvg = raw.length > 0 ? raw.reduce((a,b) => a+b, 0) / raw.length : 0;
    return { avg, used, excluded: raw.length - used, allAvg, all: raw.length };
  })();
  const avgCT = ctStats.avg;
  // Cycle Time card: all cycles (falls back to the filtered/dashboard avg)
  const avgCTAll = ctStats.all > 0 ? ctStats.allAvg : avgCT;
  const shift         = displayRt.shift_name    || "A";
  const otActiveShift = rt.ot_active_shift      || null;
  const isOtActive    = otActiveShift === shift;

  // Status: during gap show "GAP SHIFT A→B", otherwise live status
  // 2026-11-25 (operator: "break time me bhi RUNNING dikhta hai — break ke naam se,
  // break colour ke saath blink kare") — the PLC keeps saying RUNNING through a
  // break; the collector logs BREAK at the break's start and the next status at
  // its end (the timeline's light-blue part).  While the latest log entry is BREAK
  // (and under 65 min old: a stopped collector never logs the end) and the machine
  // reports nothing worse than running / idle, the tile says BREAK in the break
  // colour and blinks.  A breakdown etc. during a break still shows as itself.
  const _lastLog = (statusLogRef.current || []).reduce((a, e) => (!a || e.ts > a.ts ? e : a), null);
  const _opSt = String(rt.operating_status || "IDLE").toUpperCase();
  const onBreak = !gapShift && !!_lastLog && /(^|_)BREAK$/i.test(String(_lastLog.status || ""))
                  && Date.now() - _lastLog.ts < 65 * 60 * 1000
                  && /^(RUNNING|IDLE|SPEED|SPEED_LOSS|SPEED LOSS)$/.test(_opSt);
  const status      = gapShift ? `GAP SHIFT ${gapShift}` : onBreak ? "BREAK" : (rt.operating_status || "IDLE");
  const statusColor = gapShift ? STATUS_CLR["IDLE"]
                    : onBreak ? (D ? STATUS_CLR["BREAK"] : "#0284c7")
                    : getStatusColor(rt.operating_status || "IDLE");

  const LOSSES = [
    { key:"breakdown",   label:"Breakdown",   color:STATUS_CLR["BREAKDOWN"]    },
    { key:"quality",     label:"Quality",     color:STATUS_CLR["QUALITY ISSUE"] },
    { key:"material",    label:"Material",    color:STATUS_CLR["MATERIAL WAIT"] },
    { key:"setup",       label:"Setup",       color:STATUS_CLR["SETUP"]         },
    { key:"change_over", label:"Change Over", color:STATUS_CLR["CHANGE OVER"]   },
    { key:"speed",       label:"Speed Loss",  color:"#06b6d4"                   },
    { key:"others",      label:"Others",      color:STATUS_CLR["OTHERS"]        },
  ];
  let totalLoss = 0;
  const lossData = LOSSES.map(c => {
    const sec = (displayRt[`loss_${c.key}_seconds`] || 0)
      + (c.key === "others" ? (displayRt.loss_power_seconds || 0) : 0);   // 2026-12-03 (operator): power cut under Others
    totalLoss += sec;
    return { ...c, sec };
  });

  const shiftCfg = (line.shifts || []).find(s => s.shift_name === shift);
  const sStart   = toMin(shiftCfg?.start_time || "08:30");
  const sEnd     = toMin(shiftCfg?.end_time   || "17:15");
  let   sDur     = shiftCfg?.crosses_midnight ? (sEnd+1440-sStart) : (sEnd-sStart);
  // ── OT extension: if OT is active for this shift and configured, extend
  // the timeline/plan horizon to the OT end time so the bar shows the OT
  // window and hourly table includes the OT slot.
  const otActive = (rt.ot_active_shift === shift);
  if (otActive && shiftCfg?.ot_end_time) {
    const otEnd = toMin(shiftCfg.ot_end_time);
    // Distance from shift start to OT end (handle midnight wrap)
    let otDur = otEnd - sStart;
    if (otDur <= 0) otDur += 1440;
    if (otDur > sDur) sDur = otDur;
  }
  // 2026-12-10 — the Breakdown calls & slips table for the shift on screen (to the OT end when OT ran)
  const openBdCalls = () => setBdCalls({
    date:  rt?.record_date || lossBreakup?.date || "",
    shift: rt?.shift_name || shift || "",
    end:   (otActive && shiftCfg?.ot_end_time) ? String(shiftCfg.ot_end_time).slice(0, 5) : "",
  });
  const nowMin   = now.getHours()*60 + now.getMinutes();
  const nowSec   = now.getSeconds();
  // Fractional current minute-of-day (for progress marker precision)
  const nowMinFrac = now.getHours()*60 + now.getMinutes() + now.getSeconds()/60;
  const sElapsed   = Math.max(0, nowMinFrac>=sStart ? nowMinFrac-sStart : nowMinFrac+1440-sStart);
  const tlPct      = Math.min(100, (sElapsed/sDur)*100);

  const allSlots = (line.hourly_slots || [])
    .filter(s => s.shift_name === shift)
    .sort((a,b) => {
      // Sort by position within the shift, not by clock-time string.
      // A night shift like 18:30→03:15 wraps past midnight, so slots whose
      // start_time is numerically smaller than sStart (e.g. 00:30, 01:30)
      // actually come AFTER the evening slots — add 24h when wrapped.
      const aMin = toMin(a.start_time);
      const bMin = toMin(b.start_time);
      const aRel = aMin >= sStart ? aMin - sStart : aMin + 1440 - sStart;
      const bRel = bMin >= sStart ? bMin - sStart : bMin + 1440 - sStart;
      return aRel - bRel;
    });

  // ── OT slot gating ───────────────────────────────────────────
  // 2026-06-01 — A persisted "OT" slot (db_column_prefix ending `_ot`, e.g.
  // hour_1715_1815_ot, slot_order 999) lives permanently in mes_hourly_slots
  // and is NOT managed by the OT on/off toggle (set_ot_active only flips
  // mes_lines.ot_active_shift — it never inserts/deletes this slot).  Because
  // every configured slot renders unconditionally, this made the OT row in the
  // hourly table AND the OT colour-fill in the shift timeline appear even when
  // OT is OFF.  Operator spec: OT must surface ONLY when the OT switch is on.
  //
  // Fix (frontend-only, no DB/collector change): drop the persisted OT slot
  // from BOTH render pipelines — the table-data build (_rawSlots) and the
  // timeline bar.  When OT is actually on (otActive), the OT window is already
  // shown by the gated synthetic OT row (hourly table) and the gated dedicated
  // OT timeline segment, so nothing is lost when OT is enabled — and the old
  // double-row (configured slot + synthetic) when OT was on is removed too.
  // allSlots itself is left intact so unrelated consumers (CT-chart slot
  // filter, PY-bypass episode modal, CT divider labels) are byte-for-byte
  // untouched — zero regression.
  const isOtSlot = (s) => /_ot$/i.test(s?.db_column_prefix || "");

  // ── Slot data — 100% collector-sourced ───────────────────────
  // The collector's _realtime_slot_plan() already:
  //   • increments every ideal-CT second
  //   • subtracts break / setup seconds (no phantom pieces during setup)
  //   • caps at the static slot target
  //   • writes to ${p}_plan every 2 s
  // So we just read what the collector wrote — no frontend arithmetic.
  // First pass — compute geometry + raw collector plan for every slot
  const _rawSlots = allSlots.filter(s => !isOtSlot(s)).map(s => {
    const p        = s.db_column_prefix;
    const ssMin    = toMin(s.start_time);
    const seMin    = toMin(s.end_time);
    const sdur     = seMin > ssMin ? seMin-ssMin : seMin+1440-ssMin;
    const ssRel    = ssMin >= sStart ? ssMin-sStart : ssMin+1440-sStart;
    const seRel    = ssRel + sdur;
    const isFuture  = sElapsed < ssRel;
    const isCurrent = sElapsed >= ssRel && sElapsed < seRel;
    const planDB    = isFuture ? 0 : (displayRt[`${p}_plan`]   ?? 0);
    const okDB      = isFuture ? 0 : (displayRt[`${p}_ok`]     ?? 0);
    const ngDB      = isFuture ? 0 : (displayRt[`${p}_ng`]     ?? 0);
    const actualDB  = isFuture ? 0 : (displayRt[`${p}_actual`] ?? (okDB + ngDB));
    return { label:s.slot_label, planDB, actualDB, okDB, ngDB, isFuture, isCurrent, p, ssRel, seRel };
  });

  // ── Gap-fill slot actuals from ct_log timestamps ─────────────────
  // 2026-06-01 — operator: "ye gap mt rkha kr ... ek hour me bhar de ya
  // 2 hour me bhar de".  The collector's per-slot _ok/_ng/_actual columns
  // can fall behind the register total when a snap-on-reconnect backfills
  // the register (and writes ct_log rows) WITHOUT bumping any one slot
  // bucket — leaving  Σ(slot actual) < total actual  (the visible "gap").
  //
  // cmsData already holds every cycle's timestamp (the very same ct_log we
  // render in the CT chart), so we bucket those cycles into the SAME slot
  // windows and lift each slot up to its true count.  This lands the
  // missing parts in the EXACT hour they occurred (1-h gap → that hour,
  // 2-h gap → spread across both), which is what the operator asked for.
  //
  // Zero-regression guards:
  //   • pure Math.max — never LOWERS a collector value, so a slot the
  //     collector already counted correctly is left untouched.
  //   • no-op when cmsData hasn't loaded yet → falls back to the collector
  //     values (== today's behaviour); it can only ever improve the table.
  //   • skipped during a between-shift gap (displayRt is then a frozen
  //     previous-shift snapshot and cmsData may belong to the next shift).
  //   • a cycle buckets only if its time-of-day lands inside a slot window,
  //     so any foreign-shift row simply fails to match and is ignored.
  // The synthetic OT row below sums these filled values, so its leftover
  // shrinks automatically and never double-counts.
  // 2026-06-02 — ct_log readiness gate, shared by the NG-truth sourcing
  // below.  Require >0 rows so an empty / not-yet-loaded cmsData falls back
  // to the collector columns (never blanks NG mid-load or on fetch failure).
  const _ctReady = !gapShift && Array.isArray(cmsData) && cmsData.length > 0;
  // 2026-06-08 — NG per slot now bucketed from /ng-list events (ngEvents),
  // NOT cmsData.  /ct-history omits scan-fail ERROR cycles so its is_ng
  // under-counts; the real ct_log NG (== D102) comes from /ng-list.  OK is
  // still sourced from cmsData (unchanged).  Shared ts->slot mapper below.
  const _ngReady = !gapShift && ngLoaded;
  const _tsFill = {};   // slot index -> { ok, ng }  (per slot)
  const _slotOf = (tsRaw) => {
    if (!tsRaw) return -1;
    const d = new Date(tsRaw);
    if (isNaN(d.getTime())) return -1;
    const cyMin = d.getHours()*60 + d.getMinutes();
    const cyRel = cyMin >= sStart ? cyMin - sStart : cyMin + 1440 - sStart;
    for (let i = 0; i < _rawSlots.length; i++) {
      const r = _rawSlots[i];
      if (!r.isFuture && cyRel >= r.ssRel && cyRel < r.seRel) return i;
    }
    return -1;
  };
  if (_ctReady) {                         // OK from cmsData (unchanged source)
    for (const cy of cmsData) {
      if (!cy || cy.is_ng) continue;
      const i = _slotOf(cy.ts);
      if (i < 0) continue;
      const b = _tsFill[i] || (_tsFill[i] = { ok:0, ng:0 });
      b.ok++;
    }
  }
  if (_ngReady) {                         // NG from /ng-list (real ct_log is_ng)
    for (const ev of ngEvents) {
      const i = _slotOf(ev && ev.ts);
      if (i < 0) continue;
      const b = _tsFill[i] || (_tsFill[i] = { ok:0, ng:0 });
      b.ng++;
    }
  }

  const _baseSlotData = _rawSlots.map((s, i) => {
    // 22-12-2026 (operator, YNC_SS): "mera stored plan hai usko consider kar".  The running hour's plan is
    // the collector's own plan for that hour (grows with the ideal CT, capped at the stored hour plan) -
    // no longer shift_plan_completed minus the past hours' stored plans, which left it ~22 short.
    const planFinal = s.planDB;
    const tb   = _tsFill[i] || { ok:0, ng:0 };
    // 2026-08-01 — LOCK completed slots.  A PAST (ended) slot shows exactly
    // its DB-recorded hour_*_{ok,ng,actual} columns — FROZEN, no cmsData /
    // ngEvents re-bucketing.  The old code did Math.max(s.okDB, tb.ok) (and
    // tb.ng for NG), where tb comes from bucketing cmsData/ngEvents by
    // wall-clock ts on EVERY render; those fetches are unstable (the
    // /ct-history reset_id anchor truncates history when a new cycle_seq=1
    // row lands, and duplicate ct_log rows over-count), so a finished slot's
    // value drifted up/down even though the DB never moved.  Operator spec:
    // "jis hour me jitne part recorded, wahi lock — slot end hote hi na ek
    // badhe na ek kam ho."  Only the CURRENT in-progress slot keeps the live
    // gap-fill (it is legitimately changing); and its cells are anyway
    // reconciled to the live PLC register in the FINAL block below.
    // 2026-06-02 note (retained, applies to the current slot's NG only):
    // NG for the live slot is sourced from ct_log EVENTS (tb.ng) because the
    // hour_*_ng register column could carry desync junk; past slots now read
    // the recorded column directly per the lock rule above.
    const okF  = s.isFuture ? 0 : (s.isCurrent ? Math.max(s.okDB, tb.ok) : s.okDB);
    const ngF  = s.isFuture ? 0 : (s.isCurrent ? (_ngReady ? tb.ng : Math.max(s.ngDB, tb.ng)) : s.ngDB);
    const actF = s.isFuture ? 0 : (s.isCurrent ? ((_ctReady && _ngReady) ? (okF + ngF) : Math.max(s.actualDB, okF + ngF)) : s.actualDB);
    return { label:s.label, plan:planFinal, planDB:planFinal, actualDB:actF,
             actual:actF, okDB:okF, ngDB:ngF, variance:actF - planFinal,
             isFuture:s.isFuture, isCurrent:s.isCurrent, p:s.p };
  });

  // ── Synthetic OT slot ────────────────────────────────────────
  // 2026-05-13 — operator spec:
  //   "OT on krte hi dashboard prr ek slot add bhi hona chaiye uska
  //    plan zero hona chaiye actual kaa data collector se aana chaiye"
  //
  // When OT is active for THIS shift AND ot_end_time is configured,
  // append an OT-window row to the hourly table.  Logic:
  //   plan   = 0  (no shift target carries into OT)
  //   ok/ng  = total - sum(regular slots)  (cycles produced after the
  //           last regular slot's end fall outside every slot window
  //           but are still counted in rt.ok_count / rt.ng_count)
  //   actual = ok + ng
  //   variance = actual (since plan is 0)
  // Time geometry follows the same minute-of-day relative-frame used
  // by every other slot.  isCurrent / isFuture wired so the "▶ NOW"
  // indicator moves into the OT slot once we cross shift_end.
  const slotData = (() => {
    const out = [..._baseSlotData];
    // 2026-11-30 — one column per OT hour (operator: "jitne hour OT chalti hai
    // utne hour ke column").  /realtime sends ot_hours when OT is assigned for
    // this shift or ran for it: per-hour OK / Alarm from the shift's own cycles
    // and ot_plan spread by minutes.  Past OT hours stay on those counts; the
    // running one is reconciled to the register like any current hour.
    const otHours = displayRt.ot_hours ?? rt.ot_hours;
    if (Array.isArray(otHours) && otHours.length) {
      for (const h of otHours) {
        const a = toMin(h.start), b = toMin(h.end);
        let dur = b - a; if (dur <= 0) dur += 1440;
        const aRel = a >= sStart ? a - sStart : a + 1440 - sStart;
        const isFuture  = otActive && sElapsed < aRel;
        const isCurrent = otActive && sElapsed >= aRel && sElapsed < aRel + dur;
        const ok = isFuture ? 0 : (h.ok || 0);
        const ng = isFuture ? 0 : (h.ng || 0);
        const plan = isFuture ? 0 : (h.plan || 0);
        out.push({ label: `OT ${h.start}-${h.end}`, plan, planDB: plan,
                   actual: ok + ng, actualDB: ok + ng, okDB: ok, ngDB: ng,
                   variance: ok + ng - plan, isFuture, isCurrent, p: "ot_hour", ot: true });
      }
      return out;
    }
    if (!otActive || !shiftCfg?.ot_end_time) return out;

    const sEndMin   = sEnd;
    const otEndMin  = toMin(shiftCfg.ot_end_time);
    // Distance from shift_end to ot_end_time (handle midnight wrap)
    let otDur = otEndMin - sEndMin;
    if (otDur <= 0) otDur += 1440;
    const sEndRel   = sEndMin >= sStart ? sEndMin - sStart : sEndMin + 1440 - sStart;
    const otEndRel  = sEndRel + otDur;
    const isFuture  = sElapsed < sEndRel;
    const isCurrent = sElapsed >= sEndRel && sElapsed < otEndRel;

    // OT actual = total - sum of regular slots' actuals
    // The collector still counts OK/NG into rt.ok_count / rt.ng_count
    // during the OT window, but those cycles don't land in any configured
    // hourly slot (none exist past shift_end), so the leftover IS the
    // OT count.
    const regularOk     = out.reduce((acc, s) => acc + (s.okDB || 0), 0);
    const regularNg     = out.reduce((acc, s) => acc + (s.ngDB || 0), 0);
    const regularActual = out.reduce((acc, s) => acc + (s.actualDB || 0), 0);
    const totalOk       = displayRt.ok_count || 0;
    // 2026-06-02 (FINAL-v5) — OT leftover NG from PLC D102 register (rt.ng_count).
    const totalNg       = displayRt.ng_count || 0;
    const totalActual   = totalOk + totalNg;
    const otOk     = Math.max(0, totalOk - regularOk);
    const otNg     = Math.max(0, totalNg - regularNg);
    const otActual = Math.max(0, totalActual - regularActual);

    const fmtHM = (m) => {
      const mod = ((m % 1440) + 1440) % 1440;
      return `${String(Math.floor(mod/60)).padStart(2,'0')}:${String(mod%60).padStart(2,'0')}`;
    };

    // 2026-06-19 — manual OT target (mes_shift_configs.ot_plan, surfaced on the
    // realtime payload as rt.ot_plan).  The collector never auto-plans the OT
    // slot, so the production admin sets this by hand; use it as the OT row's
    // plan so OT shows real plan / variance / efficiency like a normal slot.
    const otPlan = Math.max(0, Math.round(Number(displayRt.ot_plan ?? rt.ot_plan) || 0));
    out.push({
      label:    `OT ${fmtHM(sEndMin)}-${fmtHM(otEndMin)}`,
      plan:     otPlan,
      planDB:   otPlan,
      actual:   otActual,
      actualDB: otActual,
      okDB:     otOk,
      ngDB:     otNg,
      variance: otActual - otPlan,   // manual OT target → real variance
      isFuture,
      isCurrent,
      p:        "ot_synth",
      ot:       true,
    });
    return out;
  })();

  // ── 2026-06-01 — DISPLAY total = Σ(slotData) ──────────────────
  // Operator spec: "vo part jo gap me chale to vo if OT enable ho to
  //  count ho, nhi to mujhe needn nhi un part ko count krne ki."
  // The collector mirrors the PLC register straight into ok_count /
  // ng_count, so parts produced in the between-shift GAP, scheduled
  // breaks, or after the last regular slot inflate the raw total even
  // though they land in NO hourly slot.  For the DISPLAY ONLY (collector
  // / DB / counts are UNTOUCHED) the headline Actual + OK/NG totals are
  // re-derived as the sum of the hourly table itself:
  //   • OT off → no synthetic OT row  → Σ = regular slots = gap EXCLUDED
  //   • OT on  → synthetic OT row adds (ok_count − Σregular) → Σ = ok_count
  // So OT-window parts ARE counted (via the OT row) while gap / break /
  // un-slotted parts are NOT — exactly the operator rule.  This also
  // makes the ACTUAL row cells add up to the TOTAL column (previously
  // the TOTAL showed the raw register count and didn't reconcile).
  // ── 2026-06-02 — Un-slotted NG reconcile (frontend DISPLAY only) ──
  // A register-counted NG can land in rt.ng_count WITHOUT ever writing a
  // per-slot hour_*_ng column OR a ct_log cycle row (no timestamp exists to
  // bucket it).  The header + hourly table are built 100% from per-slot data,
  // so they show NG 0 while the dropdown (ng_count) shows the real NG — the
  // NG "vanishes" everywhere except the raw total.  Operator 2026-06-02: a
  // real NG MUST surface in the header AND the hourly table, in the current
  // hour.  Mirror the synthetic-OT-row pattern (otNg = totalNg − regularNg):
  // top up the CURRENT hour slot's NG so Σ(slot ng) reconciles to ng_count.
  //
  // Zero-regression guards:
  //   • NG-ONLY — okDB / plan are never touched, so OK's deliberate
  //     gap-exclusion (the Σ-only rule above) stays byte-for-byte intact.
  //   • No double-count: when OT is on the OT row already absorbed the
  //     leftover, so Σ(slot ng) already == ng_count → leftover is 0 → no-op.
  //     The whole OT pipeline is therefore left untouched.
  //   • Pure top-up via Math.max(0, …) — can only ADD a missing NG, never
  //     lower a slot the collector already attributed correctly.
  //   • Targets the in-progress slot; falls back to the last already-started
  //     slot when none is current (e.g. shift ended / between-shift gap).
  // ── 2026-06-03 (FINAL-v6) — OK *and* NG total = PLC registers, distributed ─
  // Operator: "sab match karva, live PLC value utha ke."  BOTH counts must equal
  // the live PLC registers EXACTLY — OK = rt.ok_count (D101), NG = rt.ng_count
  // (D102) — mirrored byte-for-byte by the collector.  Earlier OK used the slot
  // Σ (gap-excluded -> showed 104 while D101=124); now OK is ALSO laid across the
  // hourly slots by ct_log shape so header / cells / total / footer / Actual ALL
  // equal the live PLC count.  Hourly split is by shape only; the TOTAL is exact.
  // 2026-08-01 — LOCK past slots; reconcile the live register total into the
  // CURRENT slot ONLY.  The old FINAL-v6 code proportionally RE-DISTRIBUTED the
  // whole live ok_count / ng_count across EVERY non-future slot on every
  // render.  Because the total grows each cycle and the largest-remainder
  // rounding reshuffles the ±1 leftover, completed slots jittered up/down (the
  // reported "upar-neeche kam-zyada") even though their DB value never changed.
  // New rule: each PAST slot keeps its recorded value frozen, and only the
  // in-progress slot absorbs the leftover (register total − Σ past), so the
  // header / footer / total still equal the live PLC register EXACTLY while
  // finished hours stay locked.  When no slot is current (shift ended / gap),
  // nothing is reconciled — every slot stays on its recorded DB value.
  (() => {
    const _nonFut = slotData.map((s, i) => (!s.isFuture ? i : -1)).filter(i => i >= 0);
    if (!_nonFut.length) return;
    const _cur = slotData.findIndex(s => s.isCurrent && !s.isFuture);
    const _reconcile = (target, key) => {
      if (_cur < 0) return;                       // shift ended / gap → all locked
      let _past = 0;
      for (const i of _nonFut) if (i !== _cur) _past += (slotData[i][key] || 0);
      slotData[_cur][key] = Math.max(0, (target || 0) - _past);
    };
    _reconcile(displayRt.ok_count || 0, "okDB");
    _reconcile(displayRt.ng_count || 0, "ngDB");
    slotData.forEach((s) => {
      if (s.isFuture) return;
      s.actualDB = (s.okDB || 0) + (s.ngDB || 0);
      s.actual   = s.actualDB;
      s.variance = s.actual - (s.plan || 0);
    });
  })();

  // 2026-07-01 — OK/Actual headline + timeline + table TOTALs now read the PLC
  // register DIRECTLY (D101=ok_count, D102=ng_count), exactly like the NG badge
  // already does (see the _okStuck note above).  The old slot-sum flowed through
  // the _okStuck guard, which MISFIRES for a line provisioned/started MID-SHIFT:
  // its ct_log has only post-start rows, so a legitimately-high register got
  // wrongly downgraded (YCA-SS D101=1149 was shown as 16).  For a normal
  // full-shift line this is a NO-OP (Σ slotData.okDB already == ok_count).  The
  // per-slot cells still show observed hours; the headline/total are register-truth.
  const okShown     = (_rawRt && _rawRt.ok_count) || 0;   // D101 register (truth)
  const ngShown     = (_rawRt && _rawRt.ng_count) || 0;   // D102 register (truth)
  const actualShown = okShown + ngShown;

  // Total plan and actual — both straight from collector
  // 22-12-2026 (operator): Plan = the stored plans of the finished hours + the running hour's plan (= the
  // hourly table's TOTAL).  No plan this shift (GAP, off day) or no slots = the collector's figure, as before.
  const _spcPlan = displayRt.shift_plan_completed || 0;
  const tPlan   = (_spcPlan > 0 && _baseSlotData.length)
    ? _baseSlotData.reduce((a, s) => a + (s.isFuture ? 0 : (s.plan || 0)), 0)
    : _spcPlan;
  const tActual = actualShown;
  const tVar    = tActual - tPlan;
  const progress = tPlan ? Math.min(100, (tActual/tPlan)*100) : 0;

  // 2026-09-14 — Manual HH:MM:SS format instead of toLocaleTimeString("en-IN").
  // On the panel's WebView that locale wrapped the time in invisible directional
  // marks (LRM/U+200E) that rendered as stray white dashes on either side of the
  // clock. A plain padStart string has no locale characters at all.
  const timeStr = `${String(now.getHours()).padStart(2,"0")}:${String(now.getMinutes()).padStart(2,"0")}:${String(now.getSeconds()).padStart(2,"0")}`;

  const chartTitle = (() => {
    if (chartMode === "yearly") return `FY${String(selectedFY).slice(-2)}-${String(selectedFY+1).slice(-2)}`;
    if (chartMode === "monthly") return now.toLocaleDateString("en-IN",{month:"long",year:"numeric"});
    return "";
  })();

  // 2026-11-20 (operator: "dashboard ke sabhi section ke border me light and sober
  // colour daal de taki difference pata chal sake") — the section outline has its
  // own soft steel-blue, clearly visible on the dark page; inner dividers keep `border`.
  const cardBorder = D ? "#34475f" : "#a3b5cb";
  const card = (e={}) => ({ background:bgCard, borderRadius:10, border:`1px solid ${cardBorder}`, overflow:"hidden", ...e });

  // 2026-05-18-r8 — Floating-modal positioning helper.
  // Modals (Loss / PY / Sensor) follow the dashboard's ROTATION
  // state, not its isPortrait state.  If the dashboard itself isn't
  // CSS-rotated (i.e. layout matches viewport), the modal opens with
  // plain `inset:0` so it covers the natural viewport.  If the
  // dashboard is rotated (mismatch case), the modal rotates 90°
  // around top-left to land in the same rotated frame.  This keeps
  // the modal text upright relative to the operator's eyeline
  // regardless of which combination of viewport + manual override is
  // in play.
  // 2026-05-19 — REVERTED on operator request.  Previous rev tried to
  // match the dashboard orientation (portrait popup when portrait
  // dashboard).  Reverted back to ALWAYS-landscape: the popup always
  // covers the natural viewport with plain `inset:0`, regardless of
  // dashboard rotation state.  Combined with the React-Portal escape
  // hatch (renders at document.body, outside the rotated dashboard's
  // transform-ancestor), this guarantees popups are upright relative
  // to the physical monitor — never inheriting the dashboard's CSS
  // rotation.  Operator quote: "VIDEO STILL ULTI HI RENDER HO RHI HAI".
  const overlayPosStyle = {
    position: "fixed",
    inset: 0,
  };
  const hdr  = (e={}) => ({ padding:"6px 12px", background:bgDeep, borderBottom:`1px solid ${border}`, display:"flex", alignItems:"center", justifyContent:"space-between", ...e });
  // 2026-12-02 (operator: "sabhi tiles ki main heading white") — tile titles white on the dark theme
  const lbl9 = { fontSize:11, fontWeight:800, color:D ? "#fff" : textSub, letterSpacing:".1em", textTransform:"uppercase" };
  // 2026-11-20 — smaller, lighter card title for the CT Graph / CT Distribution pair
  const ctTitle = { fontSize:9, fontWeight:600, color:D ? "#fff" : textSub, letterSpacing:".06em", textTransform:"uppercase",
                    whiteSpace:"nowrap", flexShrink:0 };
  const hrLbl  = { padding:"0 5px", height:HR_ROW_H, fontWeight:800, fontSize:9.5, whiteSpace:"nowrap",
                  overflow:"hidden", borderRight:`1px solid ${border}` };
  const hrCell = { padding:"0 2px", height:HR_ROW_H, textAlign:"center", verticalAlign:"middle",
                   borderRight:`1px solid ${border}` };
  // 2026-11-22 — running-hour column tint (sober steel blue); the header a shade deeper
  const hrCurBg = D ? "rgba(96,140,200,0.16)" : "rgba(59,110,180,0.09)";
  const hrCurHd = D ? "rgba(96,140,200,0.30)" : "rgba(59,110,180,0.18)";
  // …and framed: a 2 px steel-blue border round the whole column (2 px so it wins
  // over the neighbours' 1 px lines in the collapsed table)
  const hrCurBd = `2px solid ${D ? "rgba(125,165,220,0.85)" : "rgba(59,110,180,0.70)"}`;
  const hrCurFrame = (top, bottom) => ({ borderLeft: hrCurBd, borderRight: hrCurBd,
                                         ...(top ? { borderTop: hrCurBd } : {}), ...(bottom ? { borderBottom: hrCurBd } : {}) });
  // 2026-11-30 — OT hour columns (operator: "table ka size change nahi karna, only
  // scroll"): the regular hours keep their width, OT hours continue to the right
  // (sideways scroll) and HOUR SLOT / TOTAL stay pinned, so the visible table is
  // unchanged.
  const hrExtra  = slotData.filter(s => s.ot).length;
  const hrNormal = Math.max(1, slotData.length - hrExtra);
  const hrTableW = hrExtra
    ? `calc(100% + ${hrExtra} * ((100% - ${HR_METRIC_W + HR_TOTAL_W}px) / ${hrNormal}))`
    : "100%";
  const hrPin = (side, bg) => (hrExtra ? { position: "sticky", [side]: 0, zIndex: 2, background: bg,
    boxShadow: `inset ${side === "left" ? -1 : 1}px 0 0 ${border}` } : {});

  // ── Build timeline segments from status log ───────────────────
  // Carry-over logic: a status that started BEFORE this slot continues
  // painting into it until the next recorded transition.
  // Slots that are fully in the future are never called.
  // Unknown periods (no data before or within slot) are left empty.
  function buildSlotSegments(ssRel, seRel, sdur) {
    // Convert every log entry to its relative-minute position within the shift.
    // Filter to the current display shift so cross-shift data never bleeds in.
    const allEntries = statusLogRef.current
      .filter(e => e.shift === shift)
      .map(e => ({
        status:  e.status,
        andon:   e.andon || null,
        relFrac: e.nowMinFrac >= sStart
          ? e.nowMinFrac - sStart
          : e.nowMinFrac + 1440 - sStart,
      }))
      .sort((a, b) => a.relFrac - b.relFrac);

    if (allEntries.length === 0) return null;

    // Carry-over: the LAST entry whose relFrac ≤ ssRel.
    // This is the status that was active when this slot began.
    let carryOver = null;
    for (let i = allEntries.length - 1; i >= 0; i--) {
      if (allEntries[i].relFrac <= ssRel) { carryOver = allEntries[i]; break; }
    }

    // Status transitions that start strictly within this slot
    const inSlot = allEntries.filter(e => e.relFrac > ssRel && e.relFrac < seRel);

    // No data at all for or before this slot → unknown, leave empty
    if (!carryOver && inSlot.length === 0) return null;

    // Build the ordered sequence covering [ssRel, seRel]
    let sequence = [];
    if (carryOver) sequence.push({ status: carryOver.status, andon: carryOver.andon || null, relFrac: ssRel });
    sequence.push(...inSlot);

    // Collapse adjacent same-status entries — the collector writes periodic
    // status heartbeats, so a continuous 30-minute RUN would otherwise show
    // up as multiple hover fragments (5m, 10m, 15m…). Keep only the
    // transitions where status actually changes.
    sequence = sequence.filter((e, i) =>
      i === 0 || e.status !== sequence[i - 1].status
              || (e.andon || null) !== (sequence[i - 1].andon || null)
    );

    // For the current (live) slot don't paint beyond sElapsed;
    // for past slots fill all the way to the slot end.
    const slotIsPast = seRel <= sElapsed;
    const endCap     = slotIsPast ? seRel : Math.min(seRel, sElapsed);

    const segs = [];
    for (let i = 0; i < sequence.length; i++) {
      const e       = sequence[i];
      const nextRel = i < sequence.length - 1 ? sequence[i + 1].relFrac : endCap;

      const startRel = Math.max(e.relFrac, ssRel);
      const endRel   = Math.min(nextRel,   endCap);
      if (endRel <= startRel) continue;

      const startPct = ((startRel - ssRel) / sdur) * 100;
      const widthPct = ((endRel  - startRel) / sdur) * 100;
      if (widthPct <= 0) continue;

      // Convert relative minutes back to clock time for hover tooltip.
      // Earlier this stripped seconds, so a segment that ran 08:30:43→
      // 08:35:00 (4m 17s) showed as "08:30 – 08:35" — looking like 5 min
      // and contradicting the 4m 17s duration shown alongside.  Now we
      // include seconds so the math the user reads matches what they see.
      const toClk = (relMin) => {
        // Total seconds since midnight, wrapped to 24 h.
        const absSec = Math.round(((sStart + relMin) * 60)) % 86400;
        const hh = String(Math.floor(absSec / 3600)).padStart(2, "0");
        const mm = String(Math.floor((absSec % 3600) / 60)).padStart(2, "0");
        const ss = String(absSec % 60).padStart(2, "0");
        return `${hh}:${mm}:${ss}`;
      };
      const totalSec = Math.round((endRel - startRel) * 60);
      const durMin   = Math.floor(totalSec / 60);
      const durSec   = totalSec % 60;
      segs.push({
        startPct: Math.max(0, startPct),
        widthPct: Math.min(widthPct, 100 - Math.max(0, startPct)),
        color:    getStatusColor(e.status),
        status:   e.status,
        tooltip:  `${e.status}${e.andon ? ` — andon: ${e.andon}` : ""}  ${toClk(startRel)} – ${toClk(endRel)}  (${durMin}m ${durSec}s)`,
      });
    }

    return segs.length > 0 ? segs : null;
  }

  return (
    <>
      <style>{`
        *{box-sizing:border-box;margin:0;padding:0;}
        /* Lock body scroll ONLY on desktop/TV (the fixed-viewport grid). On a
           phone this page scrolls, so locking body here used to force a global
           html,body{overflow:auto} override in index.html that broke every
           other page's sticky topbar. Keep the lock desktop-only. */
        body{background:${bg};font-family:'Segoe UI',system-ui,sans-serif;}
        ${fitScreen ? "@media(min-width:601px){ body{overflow:hidden;} }" : "html,body{overflow-y:auto;}"}
        ::-webkit-scrollbar{width:6px;height:6px;}
        ::-webkit-scrollbar-thumb{background:${D?"#1e293b":"#cbd5e1"};border-radius:4px;}
        @keyframes spin{to{transform:rotate(360deg)}}
        @keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
        @keyframes blink{0%,100%{opacity:1}50%{opacity:.1}}
        @keyframes wbShimmer{0%{transform:translateX(-100%)}100%{transform:translateX(100%)}}
        @keyframes wbSlide{0%{transform:translateX(-115%)}100%{transform:translateX(265%)}}
        @keyframes wbBreathe{0%,100%{opacity:.45;transform:scale(.97)}50%{opacity:1;transform:scale(1.03)}}
        @keyframes tlFadeIn{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
        video::-webkit-media-controls-fullscreen-button{display:none!important;}
        video::-webkit-media-controls-overflow-button{display:none!important;}
        /* 2026-11-20 — CT cycle-window slider drawn as a thin 2 px bar (the
           native range on the panel WebView was a thick green bar). The 14 px
           input height keeps a usable touch area. --p = filled part. */
        .cbv-ct-range{-webkit-appearance:none;appearance:none;width:100%;height:14px;margin:0;
          background:transparent;cursor:pointer;display:block;}
        .cbv-ct-range:focus{outline:none;}
        .cbv-ct-range::-webkit-slider-runnable-track{height:2px;border-radius:2px;
          background:linear-gradient(to right,${STATUS_CLR["RUNNING"]} var(--p,100%),${D?"#334155":"#cbd5e1"} var(--p,100%));}
        .cbv-ct-range::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:10px;height:10px;
          margin-top:-4px;border-radius:50%;border:none;background:${STATUS_CLR["RUNNING"]};}
        .cbv-ct-range::-moz-range-track{height:2px;border-radius:2px;background:${D?"#334155":"#cbd5e1"};}
        .cbv-ct-range::-moz-range-progress{height:2px;border-radius:2px;background:${STATUS_CLR["RUNNING"]};}
        .cbv-ct-range::-moz-range-thumb{width:10px;height:10px;border-radius:50%;border:none;background:${STATUS_CLR["RUNNING"]};}
      `}</style>

      {/* ── ORIENTATION ESCAPE HATCH (removed 2026-05-18) ──
          Earlier this rendered a floating circular toggle pinned at
          top:12/right:12 outside the rotated container.  Goal was to
          stay upright when portrait so operator could un-rotate.
          But it overlapped the existing fullscreen [⛶] button in the
          header (same corner), and the header's own 16:9/9:16 toggle
          was duplicated.  Reverted — the in-header toggle plus the
          `R` keyboard shortcut (registered below) cover both cases
          without UI clutter.  See git blame for full original block. */}

      {/* ── GAP-SHIFT BANNER ── */}
      {gapShift && (
        <div style={{
          position:"fixed", top:0, left:0, right:0, zIndex:999,
          background:"linear-gradient(90deg,#1e3a5f,#0f2744)",
          borderBottom:"2px solid #3b82f6",
          display:"flex", alignItems:"center", justifyContent:"center", gap:16,
          padding:"6px 20px",
          animation:"pulse 2s infinite",
        }}>
          <div style={{width:8,height:8,borderRadius:"50%",background:"#60a5fa",flexShrink:0}}/>
          <span style={{fontSize:13,fontWeight:900,color:"#93c5fd",letterSpacing:".15em"}}>
            SHIFT CHANGE · {gapShift}
          </span>
          <span style={{fontSize:11,color:"#64748b"}}>·</span>
          <span style={{fontSize:11,color:"#7dd3fc"}}>
            Previous shift data frozen — waiting for next shift production to start
          </span>
          <div style={{width:8,height:8,borderRadius:"50%",background:"#60a5fa",flexShrink:0}}/>
        </div>
      )}

      <div style={{
        // Layout stays IDENTICAL in portrait — we just CSS-rotate the
        // whole tree 90° clockwise (see the .fs-rotated wrapper above
        // these grid styles).  This way nothing reflows / overlaps —
        // a vertically-mounted screen sees the same dashboard, just
        // physically rotated.
        // 2026-05-18-r8 — dimensions follow `needsRotation`, not
        // `isPortrait`.  When the layout already matches the viewport
        // (e.g. portrait grid on a portrait browser), we want the grid
        // to fill the viewport NATIVELY — height=100vh, width=100vw —
        // not be rotated.  Rotation case still swaps the two values so
        // the 90°-rotated grid lands inside the viewport box.
        // 2026-11-17 — the LAN panel app zooms this page to 90 % (App.jsx
        // PanelZoom: not a wall path) and pads #root by the status bar, so a
        // plain 100vh grid filled only 90 % of the screen (empty band under
        // the docs on TV 192.168.30.20).  Undo the zoom and take off the
        // status bar: (100vh − bar) × 1/zoom.  Both vars are neutral (0 / 1)
        // in a normal browser, so the height stays 100vh there.
        height:  needsRotation ? "100vw"
               : (fitScreen ? "calc((100vh - var(--cap-sat, 0px)) * var(--mes-zinv, 1))" : "auto"),
        minHeight: fitScreen ? undefined : "100vh",
        width:   needsRotation ? "100vh" : "100%",
        display:"grid",
        // 2026-05-18 — operator-drawn 9:16 spec:
        //   row 1 (title)  : full width
        //   row 2 (KPI area): col1 = KPI gauges + Prod/CT/Takt left-aligned,
        //                      col2 = Loss Distribution center,
        //                      col3 = PY + Sensor side
        //   row 3 (CT graph + Daily/Weekly/Monthly toggle): full width
        //   row 4 (CT Histogram Distribution)              : full width
        //   row 5 (Timeline)                               : full width
        //   row 6 (Hourly slot table)                      : full width
        gridTemplateColumns: isPortrait ? "1fr 200px 185px" : "1fr 285px",
        gridTemplateRows:    isPortrait
          // 2026-05-18-r4 — KPI band tightened from 240px to 95px + 110px
          // split via gridAutoRows below.  Operator complaint: "kpi KI
          // PADDING BOHOT ZADA HAI ... MAIN COMPONENT KO HAMPER KRR RHI
          // HAI".  Gauges sub-row a = 90px (was floating ~95px); cards
          // sub-row b = 110px tight (Production / CT / Takt fill 100%
          // of cell height now via flex column space-around so they no
          // longer look "khali").  Total KPI band ~205px — buys 35 px
          // back for the chart + histogram rows below.
          // 2026-05-18-r9 — Portrait grid simplified from 6 rows to 5:
          //   row 1: header (auto-grow when flex-wrapped)
          //   row 2: KPI band (205px)
          //   row 3: 2×2 QUAD chart panel (1fr — fills remaining)
          //   row 4: timeline (auto)
          //   row 5: hourly  (auto)
          // The old separate histogram row (was row 4) folds INTO the
          // quad panel's bottom-right cell.  Matches operator's
          // sample.docx layout: "page box hi shi h baki kr de or
          // niche timeline and hourly same rhegi".
          // 2026-08-10 — 5 rows → 6.  The quad panel was split so the CT graph
          // gets its own row (beside the PY / Sensor / PM column) and the
          // Daily / CT-Distribution / Weekly band gets a full-width row below.
          //   row 1 header · row 2 KPI band · row 3 CT graph
          //   row 4 lower chart band · row 5 timeline · row 6 hourly
          // Control Board View rows: header · KPI band · timeline · hourly ·
          // CT graph + CT distribution · board documents
          // 2026-11-17 (operator) — the space saved by the one-row header goes
          // to the board documents: CT graph 0.9fr → 0.75fr (168 px on the
          // 720 px panel, min 150) so Track Record, Defect Record and Safety
          // Chart show whole (see ControlBoardViewDocs row weights).
          ? (fitScreen
              ? (docsFit
                  ? "minmax(50px, auto) 205px auto auto minmax(150px, 1fr) minmax(0, auto)"
                  : "minmax(50px, auto) 205px auto auto minmax(150px, 0.75fr) minmax(0, 3fr)")
              : `minmax(50px, auto) 205px auto auto 300px ${docsFit ? "auto" : "clamp(760px, 78vw, 1500px)"}`)
          : "minmax(50px, auto) 1fr auto auto",
        gap:6, padding:6,
        paddingTop: gapShift ? 40 : 6,
        background:bg, color:text,
        overflow:"hidden",
        // 2026-05-18-r8 — Clockwise rotation only fires when the
        // selected layout direction differs from the viewport's
        // natural orientation (e.g. portrait layout requested on a
        // landscape viewport for vertical-mounted 16:9 screens).  In
        // all other cases the grid renders inline without rotation,
        // so a desktop dev viewing a landscape browser sees the
        // landscape dashboard upright, and a tablet user on a
        // portrait browser sees the portrait dashboard upright.
        position:    needsRotation ? "fixed" : "static",
        top:         needsRotation ? 0       : undefined,
        left:        needsRotation ? "100vw" : undefined,
        transformOrigin: needsRotation ? "top left" : undefined,
        transform:   needsRotation ? "rotate(90deg)" : undefined,
      }}>

        {/* ── 1. HEADER ──
            overflow:"visible" override so the machine-toggle dropdown
            (position:absolute inside this card) isn't clipped by the
            card()'s default overflow:hidden.  zIndex bump keeps the
            whole header above sibling KPI cards.
            2026-05-18-r8 — `flexWrap:"wrap"` + left/right groups also
            wrap so on a narrow portrait viewport (phone / tablet) the
            elements that won't fit on one row flow down to a second
            row instead of getting clipped.  Operator complaint:
            "details upr row me nhi aa rhi vo second row mw exist
            kr de".                                                  */}
        {/* 2026-11-22 (operator) — date + time together in the TOP-RIGHT corner:
            the header is [wrapping groups | date/time]; the date/time block is
            pinned to the top of the header, whatever the groups wrap to. */}
        <div style={{...card(),gridColumn:"1/-1",display:"flex",alignItems:"stretch",
                     padding: isPortrait ? "4px 10px" : "0 16px",
                     gap: 10,
                     minHeight: 50,
                     overflow:"visible", position:"relative", zIndex:200}}>
        <div style={{flex:"1 1 auto", minWidth:0, display:"flex", alignItems:"center",
                     alignContent:"center", justifyContent:"space-between",
                     flexWrap:"wrap", rowGap: 4, gap: isPortrait ? 8 : undefined}}>
          <div style={{display:"flex",alignItems:"center",
                       flexWrap:"wrap", rowGap: 4,
                       gap: isPortrait ? 6 : 14, minWidth: 0}}>
            {/* Slide-nav menu — portaled to <body> so it escapes the rotate()
                wrapper (a transformed ancestor breaks position:fixed). Trigger
                hidden; the logo click below opens it via "tbdi:open-nav". */}
            {createPortal(<SlideNav hideTrigger raise />, document.body)}
            <img src="/logo.jpg" alt="logo"
                  onClick={() => window.dispatchEvent(new Event("tbdi:open-nav"))}
                  title="Open menu"
                  style={{
                    width: isPortrait ? 36 : 55,
                    height: isPortrait ? 36 : 55,
                    borderRadius: isPortrait ? 7 : 10,
                    objectFit:"contain",
                    cursor:"pointer",
                    flexShrink: 0,
                  }}/>
            <div style={{ minWidth: 0, position: "relative" }}>
              {/* 2026-09-13 — Loop Pipe lines only: the line-NAME text becomes a
                  dropdown to switch between the Loop Pipe lines (keeps the same
                  view — Management / Supervisor / Fullscreen). Every other line
                  keeps the plain, non-clickable line name below. */}
              {loopLines.length > 0 ? (
                <div
                  onClick={() => setLoopMenuOpen(o => !o)}
                  title="Switch between Loop Pipe lines"
                  style={{
                    fontSize: isPortrait ? 13 : 16,
                    fontWeight:900,color:text,lineHeight:1.1,
                    whiteSpace:"nowrap",overflow:"hidden",textOverflow:"ellipsis",
                    cursor:"pointer", display:"inline-flex", alignItems:"center", gap:6,
                  }}>
                  <span style={{overflow:"hidden",textOverflow:"ellipsis"}}>{line.line_name}</span>
                  <span style={{fontSize: isPortrait ? 10 : 12, opacity:.55}}>▾</span>
                </div>
              ) : (
                <div style={{
                  fontSize: isPortrait ? 13 : 16,
                  fontWeight:900,color:text,lineHeight:1.1,
                  whiteSpace:"nowrap",overflow:"hidden",textOverflow:"ellipsis",
                }}>{line.line_name}</div>
              )}
              {/* Loop Pipe line dropdown */}
              {loopLines.length > 0 && loopMenuOpen && (
                <div onClick={() => setLoopMenuOpen(false)}
                     style={{position:"absolute",top:"100%",left:0,marginTop:4,
                       background:bgCard,border:`1px solid ${border}`,borderRadius:8,
                       minWidth:220,maxHeight:320,overflowY:"auto",
                       boxShadow:"0 12px 32px rgba(0,0,0,.55)",
                       zIndex:9999,padding:4}}>
                  {loopLines.map((l, idx) => {
                    const isCurrent = String(l.id) === String(lineId);
                    return (
                      <div key={l.id}
                        onClick={(e) => {
                          e.stopPropagation();
                          setLoopMenuOpen(false);
                          if (isCurrent) return;
                          // Preserve the current view (Management / Supervisor /
                          // Fullscreen) and full-reload for completely fresh line
                          // state. The line NAME resolves via /api/lines/resolve-ref (16-Nov-2026: no line code in the address).
                          const ref = encodeURIComponent(
                            String(l.line_name || l.line_code || l.id).trim().replace(/\s+/g, "-"));
                          const p = window.location.pathname;
                          // 16-Nov-2026 — stay on Control Board View (was sent to /fullscreen/<id>)
                          const dest = p.startsWith("/control-board-view") ? `/control-board-view/${ref}`
                                     : p.endsWith("/SUPERVISOR")       ? `/${ref}/SUPERVISOR`
                                     : p.endsWith("/MANAGEMENT")       ? `/${ref}/MANAGEMENT`
                                     : p.startsWith("/ywd-fullscreen/") ? `/ywd-fullscreen/${l.id}`
                                     :                                    `/fullscreen/${l.id}`;
                          window.location.assign(dest);
                        }}
                        style={{padding:"8px 10px",borderRadius:5,fontSize:12,
                          color: isCurrent ? STATUS_CLR["SETUP"] : text,
                          background: isCurrent ? `${STATUS_CLR["SETUP"]}15` : "transparent",
                          cursor: isCurrent ? "default" : "pointer",
                          display:"flex",alignItems:"center",justifyContent:"space-between",gap:8}}
                        onMouseEnter={e => { if(!isCurrent) e.currentTarget.style.background = `${STATUS_CLR["SETUP"]}10`; }}
                        onMouseLeave={e => { if(!isCurrent) e.currentTarget.style.background = "transparent"; }}>
                        <span style={{display:"flex",alignItems:"center",gap:10}}>
                          <span style={{minWidth:24,height:24,display:"inline-flex",
                            alignItems:"center",justifyContent:"center",fontSize:13,fontWeight:900,
                            fontFamily:"monospace",
                            color: isCurrent ? STATUS_CLR["SETUP"] : text,
                            background: isCurrent ? `${STATUS_CLR["SETUP"]}28` : `${border}`,
                            borderRadius:6}}>
                            {idx + 1}
                          </span>
                          <strong>{l.line_name}</strong>
                        </span>
                        {isCurrent && (
                          <span style={{fontSize:9,fontWeight:800,color:STATUS_CLR["SETUP"]}}>
                            ● HERE
                          </span>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
            <div style={{width:1,height:22,background:border}}/>
            <span style={{padding:"3px 10px",borderRadius:99,fontSize:11,fontWeight:800,
              color:STATUS_CLR["RUNNING"],background:`${STATUS_CLR["RUNNING"]}18`,border:`1px solid ${STATUS_CLR["RUNNING"]}33`}}>
              {shift} SHIFT
            </span>
            {/* 2026-11-17 (operator) — the header status pill (RUNNING …) was
                removed on the Control Board View; the status still shows in
                the Cycle Time card and on the shift timeline. */}
            {/* 2026-05-16 — MACHINE PILL (yellow-box position).
                Shows the line's MAIN machine name + (machine_seq) badge.
                Click → dropdown lists all machines on this line (Main +
                Subs) so operator can hop to any of them.  Main = stays
                on /fullscreen/<line_id>; Sub navigates to
                /submachine/<sub_id> for that machine's detail view. */}
            {(() => {
              // 2026-07-13 — In the YWD/2UA zone this pill switches LINES
              // (zoneLines populated); everywhere else it keeps switching
              // this line's sub-machines exactly as before.
              const zoneMode    = zoneLines.length > 0;
              const mainMachine = machines.find(m => !m.parent_plc_id);
              const machineName = mainMachine?.machine_name
                                 || line?.line_name
                                 || "Machine";
              const machineSeq  = mainMachine?.machine_seq;
              const hasMenu     = zoneMode || machines.length > 0;
              // 2026-11-17 (operator) — Machine / Supervisor / Control Board sit
              // in the FIRST header row, next to "A SHIFT" + status.  The group
              // is a no-wrap flex row with a 300 px basis (fits beside the
              // status on the 720 px panel, wraps below it on a phone), the
              // machine name shortens with "…" if room runs out, and on the
              // LAN app it keeps clear of the fixed ↻ Refresh button (App.jsx).
              return (
                <div className="cbv-mgroup" style={{position:"relative", display:"flex", alignItems:"center", gap:5,
                             flex:"1 1 300px", minWidth:0}}>
                  <button
                    onClick={() => hasMenu && setMachineMenuOpen(o => !o)}
                    title={zoneMode ? "Switch lines in the YWD/2UA zone"
                                    : "Switch between machines on this line"}
                    style={{padding:"3px 8px", borderRadius:99, fontSize:11, fontWeight:800,
                      color:STATUS_CLR["SETUP"],
                      background:`${STATUS_CLR["SETUP"]}18`,
                      border:`1px solid ${STATUS_CLR["SETUP"]}44`,
                      cursor:hasMenu?"pointer":"default", display:"inline-flex", alignItems:"center", gap:5,
                      letterSpacing:".02em",
                      flex:"0 1 auto", minWidth:0, overflow:"hidden", whiteSpace:"nowrap"}}>
                    <span style={{fontSize:8,opacity:.7,textTransform:"uppercase",flexShrink:0}}>{zoneMode ? "Line" : "Machine"}</span>
                    <strong style={{minWidth:0,overflow:"hidden",textOverflow:"ellipsis"}}>{machineName}</strong>
                    {machineSeq != null && !zoneMode && (
                      <span style={{fontFamily:"monospace",opacity:.85,flexShrink:0}}>
                        ({machineSeq})
                      </span>
                    )}
                    {hasMenu && <span style={{fontSize:9,opacity:.5,marginLeft:2,flexShrink:0}}>▾</span>}
                  </button>
                  {/* 2026-08-12 — jump to the SUPERVISOR view of this same line.
                      The two screens are the same line seen two ways, and people
                      were re-typing the URL to move between them.  Uses the line
                      NAME so the address bar and tab title stay readable
                      (/Y17-SS/SUPERVISOR); the backend resolves either form. */}
                  <button
                    onClick={() => {
                      const ref = String(line?.line_name || lineId).trim().replace(/\s+/g, "-");
                      window.location.assign(`/${encodeURIComponent(ref)}/SUPERVISOR`);
                    }}
                    title="Switch to the Supervisor dashboard for this line"
                    style={{padding:"3px 8px", borderRadius:99,
                      fontSize:11, fontWeight:800, letterSpacing:".02em",
                      color:"#38bdf8", background:"rgba(56,189,248,.10)",
                      border:"1px solid rgba(56,189,248,.45)", cursor:"pointer",
                      display:"inline-flex", alignItems:"center", gap:5,
                      flexShrink:0, whiteSpace:"nowrap"}}>
                    <strong>Supervisor</strong>
                  </button>
                  {/* 2026-11-14 (operator) — the Control Board page, filtered to
                      THIS line and its production day (?line=&date=). */}
                  {lineId && typeof canAccess === "function" && canAccess("control-board") && (
                    <button
                      onClick={() => navigate(`/control-board?line=${encodeURIComponent(line?.id || lineId)}`
                        + (rt?.record_date ? `&date=${encodeURIComponent(String(rt.record_date).slice(0, 10))}` : ""))}
                      title="Open the Control Board for this line"
                      style={{padding:"3px 8px", borderRadius:99,
                        fontSize:11, fontWeight:800, letterSpacing:".02em",
                        color:"#38bdf8", background:"rgba(56,189,248,.10)",
                        border:"1px solid rgba(56,189,248,.45)", cursor:"pointer",
                        display:"inline-flex", alignItems:"center", gap:5,
                        flexShrink:0, whiteSpace:"nowrap"}}>
                      <strong>Control Board</strong>
                    </button>
                  )}
                  {/* YWD/2UA zone → LINE switcher: hop to any line's fullscreen */}
                  {machineMenuOpen && zoneMode && (
                    <div onClick={() => setMachineMenuOpen(false)}
                         style={{position:"absolute",top:"100%",left:0,marginTop:4,
                           background:bgCard,border:`1px solid ${border}`,borderRadius:8,
                           minWidth:240,maxHeight:320,overflowY:"auto",
                           boxShadow:"0 12px 32px rgba(0,0,0,.55)",
                           zIndex:9999,padding:4}}>
                      {zoneLines.map((l, idx) => {
                        const isCurrent = String(l.id) === String(lineId);
                        return (
                          <div key={l.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              setMachineMenuOpen(false);
                              if (isCurrent) return;
                              // full reload → completely fresh line state.  18-Dec-2026: stay on the same page
                              // (YWD MANAGEMENT = this Control Board View now), as the Loop Pipe switcher does;
                              // it used to open /fullscreen/<id>, the old MANAGEMENT dashboard.
                              const ref = encodeURIComponent(
                                String(l.line_name || l.line_code || l.id).trim().replace(/\s+/g, "-"));
                              const p = window.location.pathname;
                              window.location.assign(
                                p.startsWith("/control-board-view") ? `/control-board-view/${ref}`
                                : p.endsWith("/SUPERVISOR")         ? `/${ref}/SUPERVISOR`
                                : p.endsWith("/MANAGEMENT")         ? `/${ref}/MANAGEMENT`
                                : p.startsWith("/ywd-fullscreen/")  ? `/ywd-fullscreen/${l.id}`
                                :                                      `/fullscreen/${l.id}`);
                            }}
                            style={{padding:"8px 10px",borderRadius:5,fontSize:12,
                              color: isCurrent ? STATUS_CLR["SETUP"] : text,
                              background: isCurrent ? `${STATUS_CLR["SETUP"]}15` : "transparent",
                              cursor: isCurrent ? "default" : "pointer",
                              display:"flex",alignItems:"center",justifyContent:"space-between",gap:8}}
                            onMouseEnter={e => { if(!isCurrent) e.currentTarget.style.background = `${STATUS_CLR["SETUP"]}10`; }}
                            onMouseLeave={e => { if(!isCurrent) e.currentTarget.style.background = "transparent"; }}>
                            <span style={{display:"flex",alignItems:"center",gap:10}}>
                              <span style={{minWidth:24,height:24,display:"inline-flex",
                                alignItems:"center",justifyContent:"center",fontSize:13,fontWeight:900,
                                fontFamily:"monospace",
                                color: isCurrent ? STATUS_CLR["SETUP"] : text,
                                background: isCurrent ? `${STATUS_CLR["SETUP"]}28` : `${border}`,
                                borderRadius:6}}>
                                {idx + 1}
                              </span>
                              <strong>{l.line_name}</strong>
                            </span>
                            {isCurrent && (
                              <span style={{fontSize:9,fontWeight:800,color:STATUS_CLR["SETUP"]}}>
                                ● HERE
                              </span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                  {machineMenuOpen && !zoneMode && machines.length > 0 && (
                    <div onClick={() => setMachineMenuOpen(false)}
                         style={{position:"absolute",top:"100%",left:0,marginTop:4,
                           background:bgCard,border:`1px solid ${border}`,borderRadius:8,
                           minWidth:240,maxHeight:300,overflowY:"auto",
                           boxShadow:"0 12px 32px rgba(0,0,0,.55)",
                           zIndex:9999,padding:4}}>
                      {/* 2026-05-16 — Number-first layout per operator
                          spec: "front me 1 2 3 4 aise aana chahiye"
                          instead of MAIN/SUB badges + trailing (N).
                          Number = machine_seq if admin set it, else
                          falls back to position in the list (1-indexed)
                          so EVERY row always shows a sensible badge.
                          Currently-viewed row stays highlighted SETUP
                          color so operator knows where they are. */}
                      {machines.map((m, idx) => {
                        const isMain    = !m.parent_plc_id;
                        const isCurrent = isMain;     // on Fullscreen.jsx = MAIN view
                        const seqNum    = m.machine_seq != null
                                          ? m.machine_seq
                                          : (idx + 1);
                        return (
                          <div key={m.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              setMachineMenuOpen(false);
                              if (isMain) return;
                              navigate(`/submachine-fullscreen/${m.id}`);
                            }}
                            style={{padding:"8px 10px",borderRadius:5,
                              fontSize:12,
                              color: isCurrent ? STATUS_CLR["SETUP"] : text,
                              background: isCurrent ? `${STATUS_CLR["SETUP"]}15` : "transparent",
                              cursor: isCurrent ? "default" : "pointer",
                              display:"flex",alignItems:"center",justifyContent:"space-between",
                              gap:8}}
                            onMouseEnter={e => { if(!isCurrent) e.currentTarget.style.background = `${STATUS_CLR["SETUP"]}10`; }}
                            onMouseLeave={e => { if(!isCurrent) e.currentTarget.style.background = "transparent"; }}>
                            <span style={{display:"flex",alignItems:"center",gap:10}}>
                              {/* Big leading number — 1, 2, 3 ... */}
                              <span style={{
                                minWidth:24, height:24,
                                display:"inline-flex", alignItems:"center", justifyContent:"center",
                                fontSize:13, fontWeight:900, fontFamily:"monospace",
                                color: isCurrent ? STATUS_CLR["SETUP"] : text,
                                background: isCurrent ? `${STATUS_CLR["SETUP"]}28` : `${border}`,
                                borderRadius:6,
                                letterSpacing:0,
                              }}>
                                {seqNum}
                              </span>
                              <strong>{m.machine_name || m.plc_ip}</strong>
                            </span>
                            {isCurrent && (
                              <span style={{fontSize:9,fontWeight:800,color:STATUS_CLR["SETUP"]}}>
                                ● HERE
                              </span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })()}
            {isOtActive && (
              <span style={{padding:"3px 10px",borderRadius:99,fontSize:11,fontWeight:800,
                color:"#16a34a",background:"rgba(22,163,74,0.15)",border:"1px solid rgba(22,163,74,0.35)",
                animation:"pulse 2s infinite"}}>
                ⏱ OT ACTIVE
              </span>
            )}
          </div>
          <div style={{display:"flex",alignItems:"center",
                       flexWrap:"wrap", rowGap: 4,
                       gap:10}}>
            {/* 2026-05-16 — MODEL NAME (red-box position).
                Moved out of the left cluster to the right cluster per
                operator spec: yellow box now shows machine, red box
                shows the running model.  Model No. is small/muted
                preface; model name strong. */}
            {/* 2026-11-25 (operator) — the model pill moved to the shift timeline,
                beside its RUNNING pill */}
            {/* 2026-11-17 (operator) — "Live" pill removed on the Control Board
                View.  An OFFLINE page still says so (red), since that matters. */}
            {!connected && (
              <span style={{fontSize:11,fontWeight:800,color:STATUS_CLR["BREAKDOWN"],padding:"3px 10px",borderRadius:99,
                background:`${STATUS_CLR["BREAKDOWN"]}10`,border:`1px solid ${STATUS_CLR["BREAKDOWN"]}33`}}>Offline</span>
            )}
            {/* LAN app: Refresh beside the other header buttons (compact, same
                see-through look); the big fixed corner copy (App.jsx) hides
                itself while a slot is mounted. */}
            <LanRefreshSlot tone={D ? "dark" : "light"}
                            style={{height:24,padding:"0 9px",fontSize:11,borderRadius:6,flexShrink:0}} />
            <button onClick={()=>setDark(d=>!d)} style={{padding:"4px 10px",borderRadius:6,
              border:`1px solid ${border}`,background:bgDeep,color:textSub,cursor:"pointer",fontSize:11,fontWeight:700}}>
              {D?"☀ LIGHT":"🌙 DARK"}
            </button>
            {/* Rotate dashboard — toggle layout for vertically-mounted
                screens.  2026-05-18-r8 — Chip displays the CURRENT
                layout (natural mapping): "9:16" while in portrait
                grid, "16:9" while in landscape grid.  Clicking
                toggles to the other layout.  Whether CSS rotation
                gets applied is decided separately by `needsRotation`
                (viewport-vs-layout mismatch).                        */}
            <button
              onClick={() => setRotateTv(r => !r)}
              title={rotateTv ? "Turn back (screen not rotated)" : "Rotate for a vertical TV with a landscape output"}
              style={{padding:"3px 8px",borderRadius:6,
                border:`1px solid ${rotateTv ? "#3b82f6" : border}`,background:bgDeep,
                color:rotateTv ? "#60a5fa" : textSub,cursor:"pointer",
                display:"inline-flex",alignItems:"center",justifyContent:"center",gap:4,
                fontSize:11,fontWeight:700}}>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none"
                stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"
                style={{transform: isPortrait ? "rotate(90deg)" : "none",
                          transition:"transform .25s"}}>
                <rect x="3" y="6" width="18" height="12" rx="2"/>
                <path d="M21 16l-2 2"/>
                <path d="M3 8l2-2"/>
              </svg>
              {rotateTv ? "Rotated" : "Rotate"}
            </button>
            <button onClick={toggleFS}
              title={isFS ? "Exit fullscreen" : "Enter fullscreen"}
              style={{padding:"3px 8px",borderRadius:6,
              border:`1px solid ${border}`,background:bgDeep,color:textSub,cursor:"pointer",
              display:"inline-flex",alignItems:"center",justifyContent:"center"}}>
              {isFS ? (
                // Exit fullscreen — arrows pointing INWARD
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none"
                  stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M9 3v4a2 2 0 0 1-2 2H3"/>
                  <path d="M15 3v4a2 2 0 0 0 2 2h4"/>
                  <path d="M9 21v-4a2 2 0 0 0-2-2H3"/>
                  <path d="M15 21v-4a2 2 0 0 1 2-2h4"/>
                </svg>
              ) : (
                // Enter fullscreen — arrows pointing OUTWARD
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none"
                  stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M3 9V5a2 2 0 0 1 2-2h4"/>
                  <path d="M21 9V5a2 2 0 0 0-2-2h-4"/>
                  <path d="M3 15v4a2 2 0 0 0 2 2h4"/>
                  <path d="M21 15v4a2 2 0 0 1-2 2h-4"/>
                </svg>
              )}
            </button>
          </div>
        </div>
          {/* 2026-11-25 (operator) — the production date as day-month-year with the
              day name ("Wed,25-11-2026"), kept inside the width of the time above:
              9.5 px mono = 14 chars ≈ 80 px under the 16 px time's ≈ 82 px. */}
          <div title="Production date · time now"
               style={{flex:"none", alignSelf:"flex-start", height:36, display:"flex", flexDirection:"column",
                       alignItems:"stretch", justifyContent:"center", gap:1, whiteSpace:"nowrap"}}>
            <span style={{fontFamily:"monospace",fontSize:16,fontWeight:800,color:textSub,letterSpacing:".04em",lineHeight:1,
                          textAlign:"right"}}>{timeStr}</span>
            {(() => {
              const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(rt.record_date || ""));
              const day = m ? new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString("en-GB", { weekday: "short" }) : "";
              // 2026-11-25 (operator) — "Wed,25-11-2026": a comma after the day, no
              // space; 14 chars ≈ 80 px, right-aligned under the time (≈ 82 px)
              return (
                <span style={{textAlign:"right",fontFamily:"monospace",fontSize:9.5,
                              fontWeight:700,color:textMut,letterSpacing:0,lineHeight:1.1}}>
                  {m ? `${day},${m[3]}-${m[2]}-${m[1]}` : "—"}
                </span>
              );
            })()}
          </div>
        </div>

        {/* ── LEFT CONTENT COLUMN ──
            16:9: column flex (KPI top, chart middle, Loss bottom).
            9:16: `display:contents` so its children participate directly
                  in the outer 3×6 grid — operator drew the layout where
                  KPI block, Loss Dist, and Chart card each live in their
                  own row/col of the outer grid (no nested wrapper).      */}
        <div style={{
          ...(isPortrait
            ? { display: "contents" }
            : { display:"flex", flexDirection:"column",
                gap:6, minHeight:0, overflow:"hidden" }),
        }}>

        {/* ── 2. KPI STRIP ──
            16:9: horizontal flex-wrap row of tiles at the top of LEFT CONTENT.
            9:16: KPI block at outer-grid row 2 col 1 — internal CSS grid
                  with 4 columns × 2 sub-rows:
                    sub-row a — OEE | Availability | Performance | Quality
                    sub-row b — Production | Cycle Time | Takt Time | —
                  Production/CT/Takt are LEFT-aligned in row b (the 4th
                  cell of row b is empty, matching operator's spec).      */}
        <div style={{
          gap:6, flexShrink:0,
          ...(isPortrait
            ? {
                display:               "grid",
                // 12-col fine-grain grid so 4 gauges span 3 cols each in
                // row a (4 x 25%) and 3 cards span 4 cols each in row b
                // (3 x 33.3%).  Cards being 33% wide instead of 25%
                // gives the Plan/Actual/OK/NG values enough room to
                // render at large font without overflowing.
                gridTemplateColumns:   "repeat(12, 1fr)",
                // 2026-05-18-r4 — Explicit row heights (was auto).  Row a
                // 90px = gauges, row b 1fr = Production/CT/Takt cards
                // fill the rest of the 205px KPI band.  Each card uses
                // flex column + height:100% so its rows distribute
                // evenly inside the box.
                gridTemplateRows:      "90px 1fr",
                gridColumn:            1,
                gridRow:               2,
                overflow:              "hidden",
                minHeight:             0,
              }
            : { display:"flex", flexWrap:"wrap" }
          ),
        }}>

          {/* Overall OEE — 9:16: row a, cols 1-3 (1/4 width)
              2026-10-31 — "OEE" sits inside the gauge like the other three
              gauges, and the grade pill (EXCELLENT …) sits centred under the
              gauge. It used to sit beside the gauge, where the narrow 9:16
              card clipped it. */}
          <div style={{...card(),
                width: isPortrait ? "auto" : 195,
                flexShrink: 0, display:"flex", flexDirection:"column",
                alignItems:"center", justifyContent:"center",
                padding: "4px 0",
                ...(isPortrait ? { gridColumn: "1 / 4", gridRow: 1 } : {}),
              }}>
            <Gauge value={oee} color={oeeColor(oee)} label="OEE"
                   size={isPortrait ? 70 : 98}
                   textSub={textSub} isMain={true}/>
            <span style={{padding:"1px 7px",borderRadius:99,
              fontSize: isPortrait ? 8 : 10,
              fontWeight:900, letterSpacing:".04em", whiteSpace:"nowrap",
              color:oeeColor(oee),background:`${oeeColor(oee)}18`,border:`1px solid ${oeeColor(oee)}33`,
              // tuck into the empty band under the gauge arc
              marginTop: isPortrait ? -8 : -12}}>{rt.oee_grade||"—"}</span>
          </div>

          {/* Availability / Performance / Quality gauges.
              16:9: 3 individual cards rendered as flex siblings.
              9:16: 3 cards each spanning 3 cols of row a (4-7, 7-10, 10-13)
                    to evenly divide the remaining 9 cols after OEE.       */}
          {[
            { label:"Availability", val:avail, span: "4 / 7"  },
            { label:"Performance",  val:perf,  span: "7 / 10" },
            { label:"Quality",      val:qual,  span: "10 / 13"},
          ].map(g => (
            <div key={g.label} style={{...card(),
                  width: isPortrait ? "auto" : 127,
                  flexShrink: 0, display:"flex",
                  alignItems:"center", justifyContent:"center",
                  padding: isPortrait ? "4px 0" : "4px 0",
                  ...(isPortrait ? { gridColumn: g.span, gridRow: 1 } : {}),
                }}>
              <Gauge value={g.val} color={oeeColor(g.val)} label={g.label}
                     size={isPortrait ? 78 : 105}
                     textSub={textSub}/>
            </div>
          ))}

          {/* Production — 9:16: row b cols 1-4 (1/3 width) */}
          <div style={{...card(),
                width: isPortrait ? "auto" : 170,
                flexShrink: 0,
                // 2026-05-18-r4 — Fill the 1fr row b cell with flex
                // column.  Content inside (Plan / Actual / OK-NG /
                // optional kWh) distributes via space-around so the
                // card never looks "khali" anymore.
                ...(isPortrait ? {
                  gridColumn: "1 / 5", gridRow: 2,
                  display:"flex", flexDirection:"column", minHeight:0,
                } : {}),
              }}>
            <div style={hdr({padding:"4px 10px"})}>
              <span style={lbl9}>Production</span>
              {/* 2026-11-14 (operator): no "Shift A" label here */}
            </div>
            <div style={{
              padding: isPortrait ? "4px 9px" : "4px 10px",
              display:"flex", flexDirection:"column",
              gap: isPortrait ? 2 : 1,
              // Fill remaining card height so the OK/NG row sticks to
              // the bottom and Plan/Actual occupy the rest evenly.
              ...(isPortrait ? { flex: 1, justifyContent: "space-around" } : {}),
            }}>
              {[
                { l:"Plan",   v:tPlan,  c:STATUS_CLR["SETUP"],   big:true },
                { l:"Actual", v:actualShown, c:STATUS_CLR["RUNNING"], big:true },
              ].map(r => (
                <div key={r.l} style={{display:"flex",justifyContent:"space-between",alignItems:"center"}}>
                  <span style={{fontSize: isPortrait ? 10 : 11,
                                  fontWeight:700,color:textSub}}>{r.l}</span>
                  <span style={{fontFamily:"monospace",
                                  fontSize: isPortrait ? 17 : 22,
                                  fontWeight:900,color:r.c}}>{r.v.toLocaleString()}</span>
                </div>
              ))}
              <div style={{borderTop:`1px solid ${border}`,
                            marginTop:2, paddingTop:2,
                            display:"flex", justifyContent:"space-between", alignItems:"center"}}>
                <div style={{display:"flex", gap: isPortrait ? 6 : 10}}>
                  <span style={{fontSize: isPortrait ? 9 : 10,
                                  fontWeight:700,color:textMut}}>
                    OK <span style={{fontFamily:"monospace",
                                       fontSize: isPortrait ? 12 : 14,
                                       fontWeight:900,color:STATUS_CLR["RUNNING"]}}>{okShown}</span>
                  </span>
                  <span style={{fontSize: isPortrait ? 9 : 10,
                                  fontWeight:700,color:textMut}}>
                    Alarm <span style={{fontFamily:"monospace",
                                       fontSize: isPortrait ? 12 : 14,
                                       fontWeight:900,color:STATUS_CLR["BREAKDOWN"]}}>{ngShown}</span>
                  </span>
                </div>
              </div>
              {/* 2026-05-18-r12 — Per Part kWh MOVED to the Takt Time
                  card (operator spec: "ye stats ko tu takt time wale me
                  dal de").  Production card now keeps just Plan / Actual
                  / OK·NG; the energy KPI lives alongside Plan / Actual /
                  Variance in the Takt card below. */}
            </div>
          </div>

          {/* Cycle Time — 9:16: row b cols 5-8 (1/3 width) */}
          <div style={{...card(),
                width: isPortrait ? "auto" : 200,
                flexShrink: 0,
                ...(isPortrait ? {
                  gridColumn: "5 / 9", gridRow: 2,
                  display:"flex", flexDirection:"column", minHeight:0,
                } : {}),
              }}>
            <div style={hdr({padding:"4px 10px"})}><span style={lbl9}>Cycle Time</span></div>
            <div style={{padding: isPortrait ? "4px 9px" : "5px 10px",
                          display:"flex",flexDirection:"column",
                          gap: isPortrait ? 2 : 3,
                          ...(isPortrait ? { flex: 1, justifyContent: "space-around" } : {})}}>
              <div style={{display:"flex",justifyContent:"space-between"}}>
                <span style={{fontSize: isPortrait ? 9 : 10, color:textMut}}>Ideal</span>
                <span style={{fontFamily:"monospace",
                                fontSize: isPortrait ? 11 : 12,
                                fontWeight:800,color:textSub}}>{ideal.toFixed(2)}s</span>{/* 2026-12-22 (operator): 2 decimals */}
              </div>
              <div style={{display:"flex",justifyContent:"space-between",alignItems:"baseline"}}>
                <span style={{fontSize: isPortrait ? 9 : 10, color:textMut}}
                      title="Average cycle time over every cycle (actual part) this shift">
                  {/* 2026-05-18-r13 — Operator spec: "-16 wala jo h vo
                      hta de only avg ct aaye".  Hide the explicit
                      excluded-outlier count; only the clean used-count
                      remains in parentheses.  The breakdown rationale
                      is still surfaced via the hover tooltip above. */}
                  Avg{ctStats.all > 0 ? ` (${ctStats.all})` : ""}
                </span>
                <span style={{fontFamily:"monospace",
                                fontSize: isPortrait ? 13 : 14,
                                fontWeight:900,
                  color:avgCTAll>ideal?STATUS_CLR["BREAKDOWN"]:STATUS_CLR["RUNNING"]}}>{avgCTAll.toFixed(2)}s</span>
              </div>
              <div style={{marginTop:2,borderRadius:5,
                            padding: isPortrait ? "1px 0" : "2px 0",
                background:`${statusColor}14`,border:`1px solid ${statusColor}40`,
                display:"flex",alignItems:"center",justifyContent:"center",
                animation:status==="RUNNING"?"pulse 2s infinite":status==="BREAK"?"pulse 1.4s infinite":"none"}}>
                <span style={{
                  fontSize: isPortrait ? 12 : 15,
                  fontWeight:900,color:statusColor,letterSpacing:".08em"}}>{status}</span>
              </div>
            </div>
          </div>

          {/* ── TAKT TIME ────────────────────────────────────────────
              2026-05-14 — operator redesign: this card is now purely a
              SECONDS view of takt vs actual cycle pace, NOT production
              counts (those live in the OK/NG card above).  Three rows:
                Plan     = rt.planned_takt_seconds (admin-configured
                            customer-demand rhythm).  Falls back to the
                            auto-derived rt.takt_seconds, then to ideal.
                Actual   = avgCT (running mean of all cycles this shift —
                            same value shown in the Cycle Time card).
                Variance = Plan − Actual, in seconds.  Positive ⇒ we're
                            faster than takt (good, green).  Negative ⇒
                            slower than takt (bad, red). */}
          {(() => {
            const takPlan = (rt?.planned_takt_seconds != null && rt.planned_takt_seconds > 0)
              ? Number(rt.planned_takt_seconds)
              : (Number(rt?.takt_seconds) || ideal);
            const takActual = Number(avgCT) || 0;
            const variance  = takPlan - takActual;             // +ve = ahead (good)
            const varColor  = variance >= 0 ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"];
            const actColor  = takActual <= takPlan ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"];
            return (
              <div style={{...card(),
                    width: isPortrait ? "auto" : 200,
                    flexShrink: 0,
                    ...(isPortrait ? {
                      gridColumn: "9 / 13", gridRow: 2,
                      display:"flex", flexDirection:"column", minHeight:0,
                    } : {}),
                  }}>
                <div style={hdr({padding:"4px 10px"})}><span style={lbl9}>Takt Time</span></div>
                <div style={{padding: isPortrait ? "4px 9px" : "5px 10px",
                              display:"flex", flexDirection:"column",
                              gap: isPortrait ? 2 : 3,
                              ...(isPortrait ? { flex: 1, justifyContent: "space-around" } : {})}}>
                  <div style={{display:"flex",justifyContent:"space-between",alignItems:"baseline"}}>
                    <span style={{fontSize: isPortrait ? 9 : 10, color:textMut}}>Plan</span>
                    <span style={{fontFamily:"monospace",
                                    fontSize: isPortrait ? 13 : 14,
                                    fontWeight:900,color:"#60a5fa"}}>
                      {takPlan.toFixed(2)}s
                    </span>
                  </div>
                  <div style={{display:"flex",justifyContent:"space-between",alignItems:"baseline"}}>
                    <span style={{fontSize: isPortrait ? 9 : 10, color:textMut}}>Actual</span>
                    <span style={{fontFamily:"monospace",
                                    fontSize: isPortrait ? 13 : 14,
                                    fontWeight:900,color:actColor}}>
                      {takActual > 0 ? `${takActual.toFixed(2)}s` : "—"}
                    </span>
                  </div>
                  <div style={{borderTop:`1px solid ${border}`,marginTop:2,paddingTop:2,
                    display:"flex",justifyContent:"space-between",alignItems:"center"}}>
                    <span style={{fontSize: isPortrait ? 8 : 9,
                                    fontWeight:700,color:textMut,letterSpacing:".05em",textTransform:"uppercase"}}>Variance</span>
                    <span style={{fontFamily:"monospace",
                                    fontSize: isPortrait ? 12 : 13,
                                    fontWeight:900,color:varColor}}>
                      {takActual > 0
                        ? `${variance >= 0 ? "+" : ""}${variance.toFixed(2)}s`
                        : "—"}
                    </span>
                  </div>
                  {/* 2026-05-18-r12 — Per Part kWh moved here from the
                      Production card (operator spec).  Same theme-aware
                      amber pill design that was used in the Production
                      slot — bright in dark mode, deep amber in light. */}
                  {rt?.energy_per_part != null && rt.energy_per_part > 0 && (
                    // 2026-11-17 (operator: "cut off") — one line: in the 9:16 card the
                    // label and the pill each wrapped onto 2 lines and the row ran
                    // below the card (30 px instead of ~15).
                    <div style={{borderTop:`1px solid ${border}`,marginTop:1,paddingTop:2,
                                 display:"flex",justifyContent:"space-between",alignItems:"center",
                                 gap:4,whiteSpace:"nowrap"}}
                         title="Energy consumed per finished part (admin-configured on Line Master).">
                      <span style={{fontSize: isPortrait ? 8 : 9,
                                    fontWeight:800,
                                    color: D ? "#fbbf24" : "#b45309",
                                    letterSpacing: isPortrait ? ".02em" : ".04em",textTransform:"uppercase"}}>
                        Per Part
                      </span>
                      <span style={{fontFamily:"monospace",
                                    fontSize: isPortrait ? 10 : 12,
                                    fontWeight:900,
                                    color: D ? "#fbbf24" : "#b45309",
                                    padding: isPortrait ? "0 4px" : "1px 7px", borderRadius: 99,   // 2026-11-20: 6 px past the card on the 720 px panel
                                    background: D ? "rgba(251,191,36,0.12)" : "rgba(180,83,9,0.10)",
                                    border: `1px solid ${D ? "rgba(251,191,36,0.35)" : "rgba(180,83,9,0.30)"}`}}>
                        {Number(rt.energy_per_part).toFixed(3)} kWh
                      </span>
                    </div>
                  )}
                </div>
              </div>
            );
          })()}

        </div>

        {/* ── 3. CHART + SIDE PANEL ──
            16:9: own 2-col sub-grid (chart 1fr + Loss Distribution 215px).
            9:16: `display:contents` so the chart card + Loss Distribution
                  card escape this wrapper and participate directly in the
                  outer 3×6 grid:
                    Chart card     → row 3, full width (gridColumn 1/-1)
                    Loss Dist card → row 2, col 2 (operator-drawn center) */}
        <div style={{
          ...(isPortrait
            ? { display: "contents" }
            : { display: "grid",
                gridTemplateColumns: "1fr 215px",
                gap: 6, flex: 1, minHeight: 0 }),
        }}>

          {/* 2026-05-18-r9 — PORTRAIT QUAD PANEL.
              Operator spec from sample.docx: in 9:16 mode the chart
              area shows a 2×2 grid of 4 always-visible mini charts:
                ┌──────────────────┬──────────────────┐
                │ CT Graph (video) │ Weekly Plan vs   │
                │                  │   Actual (daily) │
                ├──────────────────┼──────────────────┤
                │ Monthly Plan vs  │ CT Distribution  │
                │ Actual cumul OK  │  + median CT     │
                └──────────────────┴──────────────────┘
              Bottom rows (timeline + hourly) stay untouched per
              "niche timeline and hourly same rhegi".  In landscape
              the existing single chart-card with toggle stays.  */}
          {/* 2026-05-18-r10 — Quad reorganised to 3-row stack per
              operator's reference photo:
                ┌───────────────────────────────────────────────────┐
                │ Row 1 · CT Graph (Daily) — FULL WIDTH             │
                ├───────────────────────────────────────────────────┤
                │ Row 2 · Weekly Plan vs Actual — FULL WIDTH        │
                ├───────────────────────┬───────────────────────────┤
                │ Row 3a · CT histogram │ Row 3b · Monthly Plan vs  │
                │   + median line       │  Actual (cumulative)      │
                └───────────────────────┴───────────────────────────┘
              Operator quote: "cycle time and weekly graph side by
              side kr dia, aise aana chaihiye upr niche, and last ek
              sath" — so CT and Weekly stack top-to-bottom (each full
              width), and only the bottom row splits 50/50 for the
              Monthly + Histogram pair.                              */}
          {isPortrait && (
            <div style={{
              // 2026-08-07 — was "1 / -1" (full width), which ran the chart
              // panel UNDER the PY / Sensor / PM column and squeezed those
              // tiles into the 205px KPI band alone.  Stopping at column 3
              // lets that column own the full height instead, so the three
              // check tiles are as tall as the chart area and the chart keeps
              // the same right edge as the KPI band above it.
              // 2026-08-10 — this wrapper now holds ONLY the CT graph, so the
              // PY / Sensor / PM column beside it ends exactly where the CT
              // graph ends.  Daily / CT-Distribution / Weekly moved to their
              // own full-width wrapper on the next row (see below), because the
              // operator wants those three to run the full width of the screen.
              // 2026-11-20 — wide screen: `display: contents`, so the CT graph (row 5,
              // left CT_LEFT_PCT %) and the CT distribution (rows 4-5, the rest, beside
              // the narrowed hourly table) sit straight in the page grid.
              ...(vpW < 700
                ? { gridColumn: "1 / -1", gridRow: 5, display: "grid",
                    gridTemplateColumns: "minmax(0,1fr)", gridTemplateRows: "1fr 1fr", gap: 6, minHeight: 0 }
                : { display: "contents" }),
            }}>
              {/* ── Row 1 · CT Graph (full width, click-to-video)
                  2026-05-18-r13 — Full tool strip restored (slider +
                  Min/Max chips + slot filter + NG nav) per operator
                  feedback: "ct wale sare tool nhi aa rhe".  Toggle
                  buttons stay hidden — portrait shows ALL 4 charts at
                  once so a mode switcher is meaningless here.        */}
              <div style={{...card(),
                  ...(vpW < 700 ? { gridColumn: 1, gridRow: 1 }
                                : { gridColumn: "1 / -1", gridRow: 5, justifySelf: "start",
                                    width: `calc(${CT_LEFT_PCT}% - 3px)` }),
                  display:"flex", flexDirection:"column", minHeight:0, overflow:"hidden"}}>
                <div style={hdr({padding:"3px 8px", gap:6, flexWrap:"nowrap"})}>
                  {/* 2026-11-20 — operator: title only "CT Graph", smaller + lighter;
                      the tool strip is smaller and may wrap instead of squeezing
                      the title into 6 lines on the 720 px panel */}
                  <span style={ctTitle}>CT Graph</span>

                  {/* Tool strip — right side of header, compact */}
                  <div style={{display:"flex", alignItems:"center", gap:4,
                               fontSize:8, fontWeight:600, color:textMut,
                               marginLeft:"auto", flexShrink:1, minWidth:0,
                               flexWrap:"wrap", justifyContent:"flex-end", rowGap:2}}>
                    {cmsData.length > 0 && (
                      <>
                        {/* Min / Max chips — click → opens video for that cycle */}
                        {(() => {
                          const _rx  = realCycleExtremes(cmsData, line?.plc_config?.ideal_cycle_time || 15, extremes);
                          const eMin = chipMin || _rx.min;
                          const eMax = chipMax || _rx.max;
                          const fmtT = (iso) => {
                            if (!iso) return "—";
                            try {
                              return new Date(iso).toLocaleTimeString("en-IN",
                                { hour:"2-digit", minute:"2-digit", hour12:false });
                            } catch { return "—"; }
                          };
                          // Plain render function, not a component: a component
                          // declared here is a new type on every render, so React
                          // remounted both chips ~2×/s. On LAN panels the fresh
                          // nodes missed PanelZoom's text scale for up to 1.5 s,
                          // the chips widened, the title wrapped to 3 lines and
                          // the CT graph height jumped (2026-10-31).
                          const chip = (row, color, label) => (
                            <span key={label}
                              onClick={() => row && row.ct_value != null && openCycleVideo(row)}
                              title={row && row.ct_value != null
                                     ? `${label} ${Number(row.ct_value).toFixed(2)}s · ${row.part_code || "—"} @ ${fmtT(row.ts)} · tap for video`
                                     : `${label} cycle — waiting for data`}
                              style={{
                                display:"inline-flex", alignItems:"center", gap:2,
                                padding:"0 4px", borderRadius:99,
                                border:`1px solid ${color}55`,
                                background:`${color}14`,
                                color, fontSize:7.5, fontWeight:700, letterSpacing:".02em", lineHeight:"13px",
                                cursor: row && row.ct_value != null ? "pointer" : "default",
                                whiteSpace:"nowrap",
                              }}>
                              <span style={{textTransform:"uppercase"}}>{label}</span>
                              <span style={{fontFamily:"monospace",fontWeight:900}}>
                                {row && row.ct_value != null ? `${Number(row.ct_value).toFixed(2)}s` : "—"}
                              </span>
                            </span>
                          );
                          return (
                            <>
                              {chip(eMin, STATUS_CLR["RUNNING"],   "Min")}
                              {chip(eMax, STATUS_CLR["BREAKDOWN"], "Max")}
                            </>
                          );
                        })()}

                        {/* Slot filter */}
                        {allSlots.length > 0 && (
                          <select value={cmsSlotFilter}
                            onChange={e => {
                              const label = e.target.value;
                              setCmsSlotFilter(label);
                              if (!label) { setCmsSlotRange(null); }
                              else {
                                const s = allSlots.find(sl => sl.slot_label === label);
                                if (s) setCmsSlotRange({ ssMin: toMin(s.start_time), seMin: toMin(s.end_time) });
                              }
                              setCmsViewStart(null);
                            }}
                            style={{padding:"0 1px",height:14,width:58,borderRadius:3,fontSize:7.5,fontWeight:600,
                              cursor:"pointer",border:`1px solid ${border}`,background:bgDeep,color:textSub,outline:"none"}}>
                            <option value="">All slots</option>
                            {allSlots.map((s, si) => <option key={si} value={s.slot_label}>{s.slot_label}</option>)}
                          </select>
                        )}

                        {/* NG navigator — scroll-only, with inline
                            current-NG label so operator knows which
                            dot they're pointing at without opening a modal. */}
                        <span style={{color:"#ef4444",fontWeight:700,fontSize:8,whiteSpace:"nowrap"}}
                              title={ngTotal !== ngIndices.length
                                       ? `Shift counter: ${ngTotal} · chart dots: ${ngIndices.length}`
                                       : `${ngTotal} Alarm cycles this shift`}>
                          Alarm:{ngTotal}
                        </span>
                        <button disabled={!ngIndices.length} onClick={() => {
                          if (!ngIndices.length) return;
                          const p = (ngNavIdx - 1 + ngIndices.length) % ngIndices.length;
                          setNgNavIdx(p);
                          setCmsViewStart(Math.max(0, ngIndices[p] - Math.floor(CT_WINDOW / 2)));
                        }} style={{padding:"0 3px",borderRadius:3,fontSize:7,fontWeight:900,height:13,
                                   cursor:ngIndices.length?"pointer":"not-allowed",
                                   border:`1px solid ${border}`,background:bgDeep,color:textSub,lineHeight:1}}>▲</button>
                        <span style={{fontWeight:700,color:textSub,minWidth:8,textAlign:"center",fontSize:8}}>
                          {ngIndices.length > 0 ? ngNavIdx+1 : "—"}
                        </span>
                        <button disabled={!ngIndices.length} onClick={() => {
                          if (!ngIndices.length) return;
                          const n = (ngNavIdx + 1) % ngIndices.length;
                          setNgNavIdx(n);
                          setCmsViewStart(Math.max(0, ngIndices[n] - Math.floor(CT_WINDOW / 2)));
                        }} style={{padding:"0 3px",borderRadius:3,fontSize:7,fontWeight:900,height:13,
                                   cursor:ngIndices.length?"pointer":"not-allowed",
                                   border:`1px solid ${border}`,background:bgDeep,color:textSub,lineHeight:1}}>▼</button>
                        {ngIndices.length > 0 && filteredCms[ngIndices[ngNavIdx]] && (
                          <button
                            onClick={() => {
                              const cy = filteredCms[ngIndices[ngNavIdx]];
                              if (cy) openCycleVideo(cy);
                            }}
                            title="Click to open Alarm details + video"
                            style={{fontSize:7.5,marginLeft:2,padding:"0 4px",lineHeight:"13px",whiteSpace:"nowrap",
                                      background:"rgba(239,68,68,0.15)",
                                      border:"1px solid rgba(239,68,68,0.5)",
                                      borderRadius:3,color:"#ef4444",fontWeight:700,
                                      fontFamily:"monospace",cursor:"pointer"}}>
                            #{filteredCms[ngIndices[ngNavIdx]].cycle_seq}
                            {filteredCms[ngIndices[ngNavIdx]].ct_value != null
                              ? ` · ${Number(filteredCms[ngIndices[ngNavIdx]].ct_value).toFixed(1)}s`
                              : ""}
                            <span style={{marginLeft:3,fontSize:7}}>▶</span>
                          </button>
                        )}

                        <span style={{color:textMut,fontSize:8,fontWeight:600,marginLeft:2,whiteSpace:"nowrap"}}>
                          ideal {ideal}s
                        </span>
                      </>
                    )}
                    {(cmsLoading) && <span style={{color:STATUS_CLR["MATERIAL WAIT"],animation:"pulse 1s infinite"}}>…</span>}
                  </div>
                </div>

                {/* Body — canvas + slider (same structure as landscape CT mode) */}
                <div style={{flex:1, position:"relative", minHeight:0, padding:"4px 8px 2px"}}>
                  {/* 2026-10-27 — a combined-machine line (only YRA-SA-6WAY: Mag
                      Weld robot 1 + 2) shows one CT chart per robot here too, as
                      landscape does; portrait drew only the single line chart. */}
                  {comboMembers.length >= 2 && (
                    <div style={{position:"absolute", inset:4, zIndex:6, background:bgCard}}>
                      <CombinedRobotCharts members={comboMembers} shift={shift}
                        token={sessionStorage.getItem("mes_token") || ""}
                        th={{ D, bgDeep, border, text, textSub, textMut,
                              card: { background: bgCard, border: `1px solid ${border}`, borderRadius: 8 } }}
                        onCycleVideo={openRobotVideo} dark={dark} slots={robotSlots}
                        chartReady={!!(chartReady && chartLib)} />
                    </div>
                  )}
                  <div ref={cmsScrollRef} style={{
                      position:"absolute", inset:4,
                      display:"flex", flexDirection:"column"}}>
                    <div style={{flex:1, position:"relative", minHeight:0}}>
                      <canvas ref={cmsChartRef} style={{display:"block", width:"100%", height:"100%"}}/>
                      {/* 2026-05-28 — Top-right legend overlay (CSS-only,
                          no chart logic).  4 chips operator asked for:
                          line-segment (below/above target) + dot (OK/NG). */}
                      <div style={{
                        position:"absolute", top:4, right:6,
                        display:"flex", alignItems:"center",
                        background: D ? "rgba(13,20,32,0.85)" : "rgba(255,255,255,0.92)",
                        border: `1px solid ${border}`,
                        padding:"2px 6px", borderRadius:5, gap:6,
                        fontSize:8, fontWeight:600, letterSpacing:".02em",
                        color: textSub,
                        pointerEvents:"none",
                        userSelect:"none",
                        boxShadow:"0 1px 4px rgba(0,0,0,0.15)",
                        zIndex:5,
                      }}>
                        <span style={{display:"inline-flex", alignItems:"center", gap:4}}>
                          <span style={{display:"inline-block", width:12, height:2,
                                          background: STATUS_CLR["RUNNING"], borderRadius:1}}/>
                          Below Target
                        </span>
                        <span style={{display:"inline-flex", alignItems:"center", gap:4}}>
                          <span style={{display:"inline-block", width:12, height:2,
                                          background: STATUS_CLR["BREAKDOWN"], borderRadius:1}}/>
                          Above Target
                        </span>
                        <span style={{display:"inline-flex", alignItems:"center", gap:4}}>
                          <span style={{display:"inline-block", width:6, height:6,
                                          background: STATUS_CLR["RUNNING"], borderRadius:"50%"}}/>
                          OK
                        </span>
                        <span style={{display:"inline-flex", alignItems:"center", gap:4}}>
                          <span style={{display:"inline-block", width:6, height:6,
                                          background: STATUS_CLR["BREAKDOWN"], borderRadius:"50%"}}/>
                          Alarm
                        </span>
                      </div>
                    </div>
                    {/* Cycle window slider — appears when > CT_WINDOW (25) cycles in shift */}
                    {filteredCms.length > CT_WINDOW && (
                      <div style={{flexShrink:0, padding:"3px 0 0"}}>
                        <input className="cbv-ct-range"
                          type="range" min={0}
                          max={Math.max(0, filteredCms.length - CT_WINDOW)}
                          value={cmsViewStart !== null ? cmsViewStart : Math.max(0, filteredCms.length - CT_WINDOW)}
                          onChange={e => setCmsViewStart(Number(e.target.value))}
                          style={{"--p": (() => { const mx = Math.max(0, filteredCms.length - CT_WINDOW); const v = cmsViewStart !== null ? cmsViewStart : mx; return mx ? `${(v / mx) * 100}%` : "100%"; })()}}
                        />
                        <div style={{display:"flex", justifyContent:"space-between",
                                     fontSize:8, color:textSub, marginTop:0}}>
                          {(() => {
                            // 2026-06-10 — Boundary + window labels all read the
                            // VISIBLE window's edge cycle_seq, so the left/right #
                            // numbers bracket exactly what's on the chart and line
                            // up with the "viewing" range + the total count.
                            // (Earlier the ends showed the whole dataset's first/
                            // last seq, which didn't match the 30-cycle window.)
                            const s = cmsViewStart ?? Math.max(0, filteredCms.length - CT_WINDOW);
                            const e = Math.min(s + CT_WINDOW, filteredCms.length);
                            const startSeq = filteredCms[s]?.cycle_seq;
                            const endSeq   = filteredCms[e - 1]?.cycle_seq;
                            return (<>
                              <span>#{startSeq}</span>
                              <span style={{color:textMut}}>
                                {`${filteredCms.length} · viewing #${startSeq}-#${endSeq}`
                                 + (cmsSlotFilter ? ` [${cmsSlotFilter}]` : "")}
                              </span>
                              <span>#{endSeq}</span>
                            </>);
                          })()}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              </div>

              {/* ── Row 3a · CT histogram with median (left half) ── */}
              <div style={{...card(),
                  ...(vpW < 700 ? { gridColumn: 1, gridRow: 2 }
                                : { gridColumn: "1 / -1", gridRow: "4 / 6", justifySelf: "end",
                                    width: `calc(${100 - CT_LEFT_PCT}% - 3px)` }),
                  display:"flex", flexDirection:"column", minHeight:0, overflow:"hidden",
                  position:"relative"}}>
                <div style={hdr({padding:"3px 8px", gap:6})}>
                  <span style={ctTitle}>CT Distribution · 30 days</span>
                  <span style={{fontSize:8,color:textMut,fontWeight:600,whiteSpace:"nowrap"}}>
                    {ctHistogram?.total_cycles?.toLocaleString() || "—"} cycles
                    {ctHistogram?.peak_bucket != null && (
                      <> · peak <span style={{color:"#fbbf24"}}>
                        {ctHistogram.peak_bucket.toFixed(1)}s</span></>
                    )}
                  </span>
                </div>
                <div style={{flex:1, position:"relative", minHeight:0, padding:"4px 8px 2px"}}>
                  <CtDistributionChart data={ctHistogram} kpi={ctKpi} kpiIdeal={ctIdeal}
                                        lineId={lineId} lineName={line?.line_name}
                                        idealCt={ctIdealNow}
                                        bgDeep={bgDeep}
                                        border={border}
                                        text={text}
                                        textMut={textMut}
                                        textSub={textSub}
                                        D={D}
                                        chartReady={chartReady && chartLib} />
                </div>
              </div>

            </div>
            )}

            {/* Daily / Weekly Plan-vs-Actual band removed (Control Board View). */}

          {/* Landscape chart card — original toggle UI.  Hidden in
              portrait because the CT chart now lives inside the quad
              panel above (top-left cell).                            */}
          {!isPortrait && (
          <div style={{
            ...card(),
            display:"flex", flexDirection:"column", minHeight:0,
          }}>
            <div style={hdr({gap:6,flexWrap:"nowrap"})}>
              {/* Left: mode buttons */}
              <div style={{display:"flex",alignItems:"center",gap:4,flexShrink:0}}>
                {[
                  {id:"ct",label:"Cycle Time"},
                  {id:"weekly",label:"Daily"},
                  {id:"monthly",label:"Weekly"},
                  {id:"yearly",label:"Monthly"},
                  // CT Distribution tab only in landscape — 9:16 has a
                  // dedicated histogram card below the chart card.
                  ...(isPortrait ? [] : [{id:"histogram",label:"CT Distribution"}]),
                ].map(m=>(
                  <button key={m.id} onClick={()=>setChartMode(m.id)}
                    style={{padding:"2px 8px",borderRadius:99,
                      border:`1px solid ${chartMode===m.id?STATUS_CLR["SETUP"]:border}`,
                      background:chartMode===m.id?`${STATUS_CLR["SETUP"]}22`:bgDeep,
                      color:chartMode===m.id?STATUS_CLR["SETUP"]:textSub,
                      fontSize:9,fontWeight:800,cursor:"pointer",letterSpacing:".04em",textTransform:"uppercase"}}>
                    {m.label}
                  </button>
                ))}
                {chartMode === "yearly" && (
                  <select value={selectedFY} onChange={e => setSelectedFY(Number(e.target.value))}
                    style={{padding:"1px 4px",borderRadius:4,fontSize:9,fontWeight:800,
                      color:STATUS_CLR["SETUP"],background:bgDeep,
                      border:`1px solid ${STATUS_CLR["SETUP"]}66`,cursor:"pointer",outline:"none"}}>
                    {fyOptions.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                )}
                {chartTitle && chartMode !== "yearly" && (
                  <span style={{fontSize:9,fontWeight:900,color:STATUS_CLR["SETUP"]}}>{chartTitle}</span>
                )}
              </div>

              {/* Right: slot + NG + legends — all one line */}
              <div style={{display:"flex",alignItems:"center",gap:6,fontSize:9,fontWeight:600,color:textMut,marginLeft:"auto",flexShrink:0}}>
                {chartMode === "ct" && cmsData.length > 0 && (
                  <>
                    {/* ── INLINE MIN / MAX CHIPS ────────────────────────
                        2026-05-15 — moved out of a side card into the
                        chart header to keep KPI strip margins clean.
                        Each chip is clickable → opens the same cycle
                        video modal that the chart dots open. */}
                    {(() => {
                      const _rx  = realCycleExtremes(cmsData, line?.plc_config?.ideal_cycle_time || 15, extremes);
                      const eMin = chipMin || _rx.min;
                      const eMax = chipMax || _rx.max;
                      const fmtT = (iso) => {
                        if (!iso) return "—";
                        try {
                          return new Date(iso).toLocaleTimeString("en-IN",
                            { hour:"2-digit", minute:"2-digit", hour12:false });
                        } catch { return "—"; }
                      };
                      // Plain render function, not a component (see the
                      // portrait strip): avoids remounting the chips each render.
                      const chip = (row, color, label) => (
                        <span key={label}
                          onClick={() => row && row.ct_value != null && openCycleVideo(row)}
                          title={row && row.ct_value != null
                                 ? `${label} ${Number(row.ct_value).toFixed(2)}s · ${row.part_code || "—"} @ ${fmtT(row.ts)} · tap for video`
                                 : `${label} cycle — waiting for data`}
                          style={{
                            display:"inline-flex", alignItems:"center", gap:3,
                            padding:"1px 6px", borderRadius:99,
                            border:`1px solid ${color}55`,
                            background:`${color}14`,
                            color, fontSize:9, fontWeight:800, letterSpacing:".04em",
                            cursor: row && row.ct_value != null ? "pointer" : "default",
                            whiteSpace:"nowrap",
                          }}>
                          <span style={{textTransform:"uppercase"}}>{label}</span>
                          <span style={{fontFamily:"monospace",fontWeight:900}}>
                            {row && row.ct_value != null ? `${Number(row.ct_value).toFixed(2)}s` : "—"}
                          </span>
                          <span style={{color:textMut,fontWeight:700}}>{fmtT(row?.ts)}</span>
                        </span>
                      );
                      return (
                        <>
                          {chip(eMin, STATUS_CLR["RUNNING"],   "Min")}
                          {chip(eMax, STATUS_CLR["BREAKDOWN"], "Max")}
                          <span style={{width:1,height:12,background:border,flexShrink:0}}/>
                        </>
                      );
                    })()}

                    {/* Slot filter */}
                    {allSlots.length > 0 && (
                      <select value={cmsSlotFilter}
                        onChange={e => {
                          const label = e.target.value;
                          setCmsSlotFilter(label);
                          if (!label) { setCmsSlotRange(null); }
                          else {
                            const s = allSlots.find(sl => sl.slot_label === label);
                            if (s) setCmsSlotRange({ ssMin: toMin(s.start_time), seMin: toMin(s.end_time) });
                          }
                          setCmsViewStart(null);
                        }}
                        style={{padding:"1px 4px",borderRadius:3,fontSize:8,fontWeight:700,
                          cursor:"pointer",border:`1px solid ${border}`,background:bgDeep,color:textSub,outline:"none"}}>
                        <option value="">All</option>
                        {allSlots.map((s, si) => <option key={si} value={s.slot_label}>{s.slot_label}</option>)}
                      </select>
                    )}

                    {/* NG navigator — compact, scroll-only with current-NG label */}
                    <span style={{color:"#ef4444",fontWeight:800}}
                          title={ngTotal !== ngIndices.length
                                   ? `Shift counter: ${ngTotal} · chart dots: ${ngIndices.length}`
                                   : `${ngTotal} Alarm cycles this shift`}>
                      Alarm:{ngTotal}
                    </span>
                    <button disabled={!ngIndices.length} onClick={() => {
                      if (!ngIndices.length) return;
                      const p = (ngNavIdx - 1 + ngIndices.length) % ngIndices.length;
                      setNgNavIdx(p);
                      setCmsViewStart(Math.max(0, ngIndices[p] - Math.floor(CT_WINDOW / 2)));
                    }} style={{padding:"0 4px",borderRadius:3,fontSize:9,fontWeight:900,cursor:ngIndices.length?"pointer":"not-allowed",border:`1px solid ${border}`,background:bgDeep,color:textSub,lineHeight:1}}>▲</button>
                    <span style={{fontWeight:700,color:textSub,minWidth:12,textAlign:"center"}}>{ngIndices.length > 0 ? ngNavIdx+1 : "—"}</span>
                    <button disabled={!ngIndices.length} onClick={() => {
                      if (!ngIndices.length) return;
                      const n = (ngNavIdx + 1) % ngIndices.length;
                      setNgNavIdx(n);
                      setCmsViewStart(Math.max(0, ngIndices[n] - Math.floor(CT_WINDOW / 2)));
                    }} style={{padding:"0 4px",borderRadius:3,fontSize:9,fontWeight:900,cursor:ngIndices.length?"pointer":"not-allowed",border:`1px solid ${border}`,background:bgDeep,color:textSub,lineHeight:1}}>▼</button>
                    {ngIndices.length > 0 && filteredCms[ngIndices[ngNavIdx]] && (
                      <button
                        onClick={() => {
                          const cy = filteredCms[ngIndices[ngNavIdx]];
                          if (cy) openCycleVideo(cy);
                        }}
                        title="Click to open Alarm details + video"
                        style={{fontSize:9,marginLeft:4,padding:"1px 6px",
                                  background:"rgba(239,68,68,0.15)",
                                  border:"1px solid rgba(239,68,68,0.5)",
                                  borderRadius:3,color:"#ef4444",fontWeight:700,
                                  fontFamily:"monospace",cursor:"pointer"}}>
                        #{filteredCms[ngIndices[ngNavIdx]].cycle_seq}
                        {filteredCms[ngIndices[ngNavIdx]].ct_value != null
                          ? ` · ${Number(filteredCms[ngIndices[ngNavIdx]].ct_value).toFixed(1)}s`
                          : ""}
                        <span style={{marginLeft:4,fontSize:10}}>▶</span>
                      </button>
                    )}

                    <span style={{width:1,height:12,background:border,flexShrink:0}}/>
                  </>
                )}

                {/* Legends — compact */}
                {chartMode==="ct"
                  ? [{c:STATUS_CLR["RUNNING"],l:"<Ideal"},{c:STATUS_CLR["BREAKDOWN"],l:">Ideal"},{c:"#f59e0b",l:"=Ideal"},{c:"#ef4444",l:"Alarm(!)",f:true}].map(({c,l,f})=>(
                      <span key={l} style={{display:"flex",alignItems:"center",gap:2}}>
                        {f ? <span style={{fontWeight:900,color:c}}>!</span>
                           : <span style={{width:6,height:6,background:c,borderRadius:"50%"}}/>}
                        <span>{l}</span>
                      </span>))
                  : [{c:STATUS_CLR["SETUP"],l:"Plan"},{c:STATUS_CLR["RUNNING"],l:"Act≥Plan"}].map(({c,l})=>(
                      <span key={l} style={{display:"flex",alignItems:"center",gap:2}}>
                        <span style={{width:8,height:8,background:c,borderRadius:2}}/>{l}
                      </span>))}
                {(histLoading || cmsLoading) && <span style={{color:STATUS_CLR["MATERIAL WAIT"],animation:"pulse 1s infinite"}}>…</span>}
              </div>
            </div>
            <div style={{flex:1,position:"relative",minHeight:100,padding:"8px 12px 4px"}}>
              <canvas ref={chartRef} style={{
                // Hide the historical canvas when we're in CT or histogram mode
                display: (chartMode === "ct" || chartMode === "histogram") ? "none" : "block",
                position:"absolute",top:8,left:12,width:"calc(100% - 24px)",height:"calc(100% - 18px)"
              }}/>

              {/* 2026-05-18-r4 — Bar-chart empty/loading state.  Without this
                  the canvas just looks blank when (a) the production_history
                  fetch is in flight and history===null, or (b) the line has
                  no non-GAP records in the lookback window.  Operator
                  complaint: "DAILY WEEKLY MONTHLY KEE BARGRAPH JO SHOW HOTE
                  THE ABHI TKK VOH HTT GYE HAI BLANK SCREEN SHOW HORI HAI".
                  Visible only when (i) we're in a bar-chart mode and
                  (ii) there's nothing to render — the chart canvas itself
                  always sits beneath so a real bar render covers this. */}
              {chartMode !== "ct" && chartMode !== "histogram"
                && (!history || history.length === 0) && (
                <div style={{
                  position:"absolute", inset:0,
                  display:"flex", alignItems:"center", justifyContent:"center",
                  flexDirection:"column", gap:6, color: textMut,
                  pointerEvents:"none",
                }}>
                  <div style={{
                    fontSize: isPortrait ? 12 : 14,
                    fontWeight: 800, letterSpacing:".08em",
                    textTransform:"uppercase",
                  }}>
                    {histLoading ? "Loading…" : "No data in lookback window"}
                  </div>
                  {!histLoading && (
                    <div style={{
                      fontSize: isPortrait ? 9 : 10, color: textMut,
                      fontStyle:"italic",
                    }}>
                      (data populates once a non-GAP shift logs production)
                    </div>
                  )}
                </div>
              )}

              {/* CT-Distribution histogram (last 30 days, 0.1 s buckets).
                  16:9: opens via the "CT Distribution" mode tab.
                  9:16: hidden here — rendered as its own card at row 4 of
                  the outer grid (see <CtDistributionChart …/> below). */}
              {chartMode === "histogram" && !isPortrait && (
                <CtDistributionChart data={ctHistogram} kpi={ctKpi} kpiIdeal={ctIdeal}
                                        lineId={lineId} lineName={line?.line_name}
                                      idealCt={ctIdealNow}
                                      bgDeep={bgDeep}
                                      border={border}
                                      text={text}
                                      textMut={textMut}
                                      textSub={textSub}
                                      D={D}
                                      chartReady={chartReady && chartLib} />
              )}
              {chartMode === "ct" && comboMembers.length >= 2 && (
                <div style={{position:"absolute",top:8,left:12,right:12,bottom:4,zIndex:2,background:bgCard}}>
                  <CombinedRobotCharts members={comboMembers} shift={shift}
                    token={sessionStorage.getItem("mes_token") || ""}
                    th={{ D, bgDeep, border, text, textSub, textMut,
                          card: { background: bgCard, border: `1px solid ${border}`, borderRadius: 8 } }}
                    onCycleVideo={openRobotVideo} dark={dark} slots={robotSlots}
                    chartReady={!!(chartReady && chartLib)} />
                </div>
              )}
              {chartMode === "ct" && (
                <div ref={cmsScrollRef} style={{
                  position:"absolute",top:8,left:12,right:12,bottom:4,
                  display:"flex",flexDirection:"column",
                }}>
                  {/* ECG spike graph — fixed 40-cycle window */}
                  <div style={{flex:1,position:"relative",minHeight:0}}>
                    <canvas ref={cmsChartRef} style={{display:"block"}}/>
                  </div>

                  {/* Slider: visible when > CT_WINDOW (25) cycles in shift */}
                  {filteredCms.length > CT_WINDOW && (
                    <div style={{flexShrink:0,padding:"3px 0 0"}}>
                      <input
                        type="range"
                        min={0}
                        max={Math.max(0, filteredCms.length - CT_WINDOW)}
                        value={cmsViewStart !== null ? cmsViewStart : Math.max(0, filteredCms.length - CT_WINDOW)}
                        onChange={e => setCmsViewStart(Number(e.target.value))}
                        style={{width:"100%",cursor:"pointer",accentColor:STATUS_CLR["RUNNING"],height:3,display:"block"}}
                      />
                      <div style={{display:"flex",justifyContent:"space-between",fontSize:9,color:textSub,marginTop:1}}>
                        {(() => {
                          // 2026-06-10 — see landscape note: ends + window range all
                          // use the visible window's edge cycle_seq so they match.
                          const s = cmsViewStart ?? Math.max(0, filteredCms.length - CT_WINDOW);
                          const e = Math.min(s + CT_WINDOW, filteredCms.length);
                          const startSeq = filteredCms[s]?.cycle_seq;
                          const endSeq   = filteredCms[e - 1]?.cycle_seq;
                          return (<>
                            <span>#{startSeq}</span>
                            <span style={{color:textMut}}>
                              {`${filteredCms.length} cycles (#${startSeq}–#${endSeq})${cmsSlotFilter ? " [" + cmsSlotFilter + "]" : ""}`}
                            </span>
                            <span>#{endSeq}</span>
                          </>);
                        })()}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
          )}{/* end landscape chart card conditional (r9) */}

          {/* Loss Breakdown — click anywhere to open hourly breakup.
              Intentionally NO label/button text in the header — clean
              look, header reads exactly the same as the panel did
              before this feature shipped.  Cursor pointer + subtle
              hover shadow are the only affordance hints. */}
          <div onClick={() => setLossModalOpen(true)}
               style={{...card(), display:"flex", flexDirection:"column", minHeight:0,
                       cursor:"pointer", transition:"box-shadow .15s",
                       // 9:16 — Loss Distribution sits at outer-grid row 2
                       // col 2 (center of the KPI band, between KPI block
                       // on the left and PY/Sensor on the right).
                       ...(isPortrait ? { gridColumn: 2, gridRow: 2 } : {}),
                     }}
               onMouseEnter={e => e.currentTarget.style.boxShadow = `0 0 0 2px ${STATUS_CLR["BREAKDOWN"]}33`}
               onMouseLeave={e => e.currentTarget.style.boxShadow = ""}>
              {/* 2026-11-20 — CBV: one-line title + tighter rows, so all 7 losses fit
                  the 205 px band without a scrollbar (panel 30.20) */}
              {/* 2026-11-22 — title centred (white on the dark theme); the total moved
                  to a "Total" row at the bottom; losses biggest first; each bar is
                  that loss's share of the total loss, and says so ("42%"). */}
              <div style={hdr({justifyContent:"center", ...(isPortrait ? {padding:"5px 8px", gap:6} : {})})}>
                <span style={{...lbl9, ...(isPortrait ? {fontSize:10, letterSpacing:".04em", whiteSpace:"nowrap"} : {}),
                              ...(D ? {color:"#fff"} : {})}}>Loss Distribution</span>
              </div>
              {/* 2026-11-25 (operator, panel 30.20: "neeche khali space") — the rows
                  spread over the card's height (space-between: an overflow still
                  starts at the top and scrolls) */}
              <div style={{flex:1,overflowY:"auto",padding: isPortrait ? "2px 0" : "4px 0",
                           display:"flex",flexDirection:"column",justifyContent:"space-between"}}>
                {[...lossData].sort((a, b) => b.sec - a.sec).map(r => {
                  const pct = totalLoss > 0 ? (r.sec/totalLoss*100) : 0;
                  const pctTxt = r.sec > 0 ? `${pct >= 10 || pct === 0 ? Math.round(pct) : pct.toFixed(1)}%` : "0%";
                  return (
                    <div key={r.key} style={{padding: isPortrait ? "1.5px 10px" : "3px 12px"}}
                         // 2026-12-10 (operator) — Breakdown opens every call of the shift with its slip
                         onClick={r.key === "breakdown" ? (e => { e.stopPropagation(); openBdCalls(); }) : undefined}
                         title={r.key === "breakdown"
                           ? `${r.label}: ${fmtSec(r.sec)} = ${pctTxt} of the total loss. Tap: every breakdown call with its slip`
                           : `${r.label}: ${fmtSec(r.sec)} = ${pctTxt} of the total loss`}>
                      <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",marginBottom: isPortrait ? 1 : 2}}>
                        <div style={{display:"flex",alignItems:"center",gap:6}}>
                          <div style={{width:6,height:6,borderRadius:2,background:r.color,flexShrink:0}}/>
                          {/* 2026-12-02 (operator) — a loss with minutes = white, 0 = light grey */}
                          <span style={{fontSize:11,color:r.sec>0?(D?"#fff":text):(D?"#9ca3af":"#8a94a3"),fontWeight:r.sec>0?700:500}}>{r.label}</span>
                        </div>
                        {/* 2026-12-02 (operator) — 00:00:00 light grey, like its name */}
                        <span style={{fontFamily:"monospace",fontSize:11,fontWeight:800,color:r.sec>0?r.color:(D?"#9ca3af":"#8a94a3"),
                                      ...(r.key === "breakdown" ? {textDecoration:"underline dotted",textUnderlineOffset:2} : {})}}>{fmtSec(r.sec)}</span>
                      </div>
                      {/* the bar = this loss's share of the total; its % sits where the bar ends
                          (on a card-coloured patch, so it reads as the bar's end label) */}
                      <div style={{position:"relative",height:2,background:D?"#141e2e":"#e2e8f0",borderRadius:99}}>
                        <div style={{width:`${pct}%`,height:"100%",background:r.color,borderRadius:99,transition:"width .6s"}}/>
                        {/* 2026-11-25 (operator: "percentage ka size thoda chhota") — the
                            panel draws no text under 8 px, so the 8 px label is scaled to 0.8 */}
                        <span style={{position:"absolute",top:"50%",transform:"translateY(-50%) scale(0.8)",
                                      transformOrigin: pct > 82 ? "right center" : "left center",
                                      ...(pct > 82 ? {right:`${100 - pct}%`} : {left:`${pct}%`}),
                                      padding:"0 3px",background:bgCard,fontFamily:"monospace",fontSize:8,fontWeight:700,
                                      lineHeight:1,whiteSpace:"nowrap",color:r.sec>0?textSub:textMut,opacity:r.sec>0?1:0.55}}>{pctTxt}</span>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",
                           padding: isPortrait ? "3px 10px" : "5px 12px", borderTop:`1px solid ${border}`, background:bgDeep}}
                   title="Total loss of the shift = 100 %">
                <span style={{fontSize:11,fontWeight:800,letterSpacing:".06em",textTransform:"uppercase",color:D?"#fff":textSub}}>Total</span>
                <span style={{fontFamily:"monospace",fontSize:12,fontWeight:900,whiteSpace:"nowrap",
                  color:totalLoss>0?STATUS_CLR["BREAKDOWN"]:(D?"#9ca3af":"#8a94a3")}}>{fmtSec(totalLoss)}</span>
              </div>
            </div>

        </div>
        </div>{/* ── end LEFT CONTENT COLUMN ── */}

        {/* 2026-05-18-r9 — Standalone histogram card REMOVED.
            The CT Distribution histogram now lives in the bottom-right
            cell of the portrait quad panel (above), keeping it always
            visible alongside the CT graph, Weekly, and Monthly views.
            Row 4 of the outer grid is reclaimed; gridTemplateRows was
            shortened from 6 rows to 5 in the parent grid styles.   */}

        {/* ── RIGHT COLUMN — PY STATUS + SENSOR STATUS stacked ──────
            16:9: row 2 col 2 of outer grid (1fr × 285px layout).
            9:16: row 2 col 3 of outer grid (3-col KPI band, far right).
            Flex column splits vertical space evenly so each tile gets ~50%.
            Same UX for both: big tick / warning icon, big status text,
            tap → modal. */}
        <div style={{
          display:"flex",flexDirection:"column",gap:6,minHeight:0,overflow:"hidden",
          // 2026-08-07 — span rows 2→3 (was row 2 only) so PY / Sensor Health
          // / PM Check run the full height beside the KPI band AND the chart
          // panel, instead of being crushed into the 205px band.
          ...(isPortrait ? { gridColumn: 3, gridRow: 2 } : {}),   // Control Board View: KPI band only
        }}>

          {/* ── POKA-YOKE STATUS BUTTON ─────────────────────────────
              2026-05-13 — operator spec: turn the long vertical PY list
              into ONE single button.
                • Green "✓ All Set OK" when every check is passing
                • Red   "⚠ N Failed"   when any check is bypassed
                • Tap   → hourly breakdown modal */}
          {(() => {
            const pyFailedCount = pokaStatus.filter(p => p.is_bypassed).length;
            const pyAllOk       = pokaStatus.length > 0 && pyFailedCount === 0;
            const pyEmpty       = pokaStatus.length === 0;
            const bgGood        = `${STATUS_CLR["RUNNING"]}14`;
            const bgBad         = `${STATUS_CLR["BREAKDOWN"]}22`;
            const bgIdle        = D ? "#141e2e" : "#e2e8f0";
            return (
              <div style={{...card(),flex:1,display:"flex",flexDirection:"column",overflow:"hidden",minHeight:0}}>
                {/* Heading strip so operators can identify the card at a
                    glance — without this the giant ✓ / ⚠ icon dominates
                    and people don't know which check it represents.    */}
                {/* 2026-11-22 (operator) — the "9 checks" beside the title is
                    gone; the button below still says it */}
                <div style={hdr({padding:"4px 10px"})}>
                  <span style={lbl9}>Poka-Yoke</span>
                </div>
                <button
                  onClick={() => setPyModalOpen(true)}
                  disabled={pyEmpty}
                  title={pyEmpty ? "No PY checks for current model"
                                : pyAllOk ? "All poka-yoke checks passing — tap for shift history"
                                          : `${pyFailedCount} check${pyFailedCount!==1?'s':''} failed — tap for detail`}
                  style={{
                    flex:1, width:"100%", border:"none", cursor: pyEmpty ? "default" : "pointer",
                    // 2026-05-18-r4 — Smaller padding + smaller fonts in
                    // portrait so the 185px-wide column doesn't truncate.
                    // Operator: "PY BOX aur sensOR BOX KE ANDAR JO LIKH RHA
                    // USKA SIZE MINMIZE KRR DE BUT CONTANT SAARA UTNE S
                    // BOXES MEIN FIT OFF HONA CHAIYE".
                    padding: isPortrait ? "6px 8px" : "12px 14px",
                    background: pyEmpty ? bgIdle : pyAllOk ? bgGood : bgBad,
                    display:"flex", flexDirection:"column", alignItems:"center", justifyContent:"center",
                    gap: isPortrait ? 3 : 8, transition:"background .15s",
                    color: text,
                    fontFamily:"'Barlow Condensed','Barlow',sans-serif",
                    animation: (!pyEmpty && !pyAllOk) ? "pulse 1.4s infinite" : "none",
                  }}>
                  <div style={{fontSize: isPortrait ? 34 : 56, lineHeight:1,
                    color: pyEmpty ? textMut : pyAllOk ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"]}}>
                    {pyEmpty ? "—" : pyAllOk ? "✓" : "⚠"}
                  </div>
                  <div style={{fontSize: isPortrait ? 14 : 22, fontWeight:900,letterSpacing:".04em",textTransform:"uppercase",
                    textAlign:"center", lineHeight:1.05,
                    color: pyEmpty ? textMut : pyAllOk ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"]}}>
                    {pyEmpty ? "No Checks" : pyAllOk ? "All Set OK" : `${pyFailedCount} Failed`}
                  </div>
                  <div style={{fontSize: isPortrait ? 8 : 11, fontWeight:700,color:textMut,letterSpacing:".05em",textTransform:"uppercase",
                    textAlign:"center", lineHeight:1.1}}>
                    Poka-Yoke {pokaStatus.length>0 && `· ${pokaStatus.length} check${pokaStatus.length!==1?'s':''}`}
                  </div>
                  {/* 2026-11-20 — no "Tap for detail" pill on the Control Board View:
                      the 205 px KPI band clipped it to a sliver (panel 30.20); the
                      whole tile is still the tap target. */}
                  {!pyEmpty && !isPortrait && (
                    <div style={{fontSize: isPortrait ? 8 : 10, color:textMut,fontStyle:"italic",
                      marginTop: isPortrait ? 1 : 2,
                      padding: isPortrait ? "2px 7px" : "3px 10px",
                      borderRadius:99,border:`1px solid ${border}`,background:bgCard,
                      whiteSpace:"nowrap"}}>
                      Tap for detail →
                    </div>
                  )}
                </button>
              </div>
            );
          })()}

          {/* ── SENSOR STATUS BUTTON ────────────────────────────────
              2026-05-13 — same UX as PY card.  X-bit health snapshot
              from collector via /api/poka-yoke/sensor-sweep/<line_id>.
                • Green "✓ All Sensing" — every X-bit is toggling
                • Red   "⚠ N Desensed" — N bits have not toggled for
                                          longer than the stuck-threshold
                • Tap   → modal showing a LOG of stuck periods.
                          When healthy: empty log.
                          When stuck:   PY name + bit + from-to range.
              Button is ALWAYS clickable — even with no snapshot yet,
              tapping shows "no log yet" state instead of doing nothing. */}
          {(() => {
            const entries  = sensorSweep?.entries || [];
            const counts   = sensorSweep?.counts || {};
            const health   = (sensorSweep?.health || "").toUpperCase();
            const stuck    = counts.stuck   ?? entries.filter(s => (s.status||"").toLowerCase()==="stuck").length;
            const unknown  = counts.unknown ?? entries.filter(s => (s.status||"").toLowerCase()==="unknown").length;
            const alive    = counts.alive   ?? entries.filter(s => (s.status||"").toLowerCase()==="alive").length;
            const total    = counts.total   ?? entries.length;

            // Visual mapping straight from health field
            const isCrit  = health === "CRITICAL";
            const isWarn  = health === "WARNING";
            const isOk    = health === "OK";
            const isEmpty = health === "NO_PY" || total === 0;

            const color  = isCrit ? STATUS_CLR["BREAKDOWN"]
                         : isWarn ? STATUS_CLR["MATERIAL_WAIT"]
                         : isOk   ? STATUS_CLR["RUNNING"]
                         :          textMut;
            const bg     = isCrit ? `${STATUS_CLR["BREAKDOWN"]}22`
                         : isWarn ? `${STATUS_CLR["MATERIAL_WAIT"]}18`
                         : isOk   ? `${STATUS_CLR["RUNNING"]}14`
                         :          (D ? "#141e2e" : "#e2e8f0");
            const icon   = isCrit ? "⚠" : isWarn ? "⏳" : isOk ? "✓" : "—";
            const headline = isEmpty ? "No PY Configured"
                           : isCrit  ? `Health Critical · ${stuck} Stuck`
                           : isWarn  ? `Waiting · ${unknown} Unknown`
                           :           "Health OK";
            return (
              <div style={{...card(),flex:1,display:"flex",flexDirection:"column",overflow:"hidden",minHeight:0}}>
                {/* Heading strip — same pattern as the PY card above so
                    operators can tell the cards apart at a glance.     */}
                {/* 2026-11-22 (operator) — the "23/23 alive" beside the title is
                    gone; the button below still says it */}
                <div style={hdr({padding:"4px 10px"})}>
                  <span style={lbl9}>Sensor Health</span>
                </div>
                <button
                  onClick={() => setSensorModalOpen(true)}
                  title={isCrit ? `${stuck} sensor(s) stuck — tap for detail`
                       : isWarn ? `${unknown} sensor(s) awaiting first toggle data`
                       : isOk   ? `All ${total} sensors toggling normally — tap for detail`
                       :          "No PYs configured for current model — tap for detail"}
                  style={{
                    flex:1, width:"100%", border:"none", cursor:"pointer",
                    // 2026-05-18-r4 — Symmetric tighten with PY card above so
                    // the 185-px col fits all content without truncation.
                    padding: isPortrait ? "6px 8px" : "12px 14px",
                    background: bg,
                    display:"flex", flexDirection:"column", alignItems:"center", justifyContent:"center",
                    gap: isPortrait ? 3 : 8, transition:"background .15s",
                    color: text,
                    fontFamily:"'Barlow Condensed','Barlow',sans-serif",
                    animation: isCrit ? "pulse 1.4s infinite" : "none",
                  }}>
                  <div style={{fontSize: isPortrait ? 34 : 56, lineHeight:1, color}}>{icon}</div>
                  <div style={{fontSize: isPortrait ? 13 : 20, fontWeight:900,letterSpacing:".04em",textTransform:"uppercase", color,
                    textAlign:"center", lineHeight:1.05}}>
                    {headline}
                  </div>
                  <div style={{fontSize: isPortrait ? 8 : 11, fontWeight:700,color:textMut,letterSpacing:".05em",textTransform:"uppercase",
                    textAlign:"center", lineHeight:1.1}}>
                    Sensor Health {total > 0 && (isCrit
                      ? `· ${stuck}/${total} stuck`
                      : isWarn
                        ? `· ${unknown}/${total} unknown`
                        : `· ${alive}/${total} alive`)}
                  </div>
                  {!isPortrait && (   /* 2026-11-20 — clipped in the CBV KPI band, see PY tile */
                  <div style={{fontSize: isPortrait ? 8 : 10, color:textMut,fontStyle:"italic",
                    marginTop: isPortrait ? 1 : 2,
                    padding: isPortrait ? "2px 7px" : "3px 10px",
                    borderRadius:99,border:`1px solid ${border}`,background:bgCard,
                    whiteSpace:"nowrap"}}>
                    Tap for detail →
                  </div>
                  )}
                </button>
              </div>
            );
          })()}

          {/* ── 2026-08-07 — RECLINER-ONLY: WELD MONITOR + PM CHECK ───
              Operator asked for two more tiles on the Recliner fullscreen,
              styled exactly like the Poka-Yoke / Sensor Health buttons above.
              SHELLS ONLY for now, per spec ("abhi sirf button bna, no another
              change"): no API call, no modal, no collector/DB touch — the tap
              handler is deliberately empty until the behaviour is specified.
              Gated to Recliner lines because Fullscreen.jsx is shared by every
              line; without the gate these would appear on all of them. */}
          {/* Weld Monitor is Recliner-only (that is where the weld cards are
              wired); PM Check applies to Seat Slider too, since the yearly plan
              covers both zones.  Gated on zone_id rather than the line name —
              names drift, the zone id doesn't.  1 = SEAT SLIDER, 2 = Recliner. */}
          {/* Control Board View: no Weld Monitor / PM Check tiles (not on the board sheet) */}
          {[].concat(false ? [
            ...(line?.zone_id === 2
                 ? [{ key: "weld", icon: "⚡", title: "Weld Monitor", sub: "Weld Monitor" }]
                 : []),
            ...((line?.zone_id === 1 || line?.zone_id === 2)
                 ? [{ key: "pm",   icon: "🛠", title: "PM Check",     sub: "PM Check"     }]
                 : []),
          ] : []).map(b => (
            <div key={b.key} style={{...card(), flex:1, display:"flex",
                                     flexDirection:"column", minHeight:0}}>
              <div style={hdr({padding:"4px 10px"})}>
                <span style={lbl9}>{b.sub}</span>
              </div>
              <button
                onClick={() => { b.key === "weld" ? setWeldOpen(true) : setPmOpen(true); }}
                title={b.key === "weld"
                        ? "Weld current / voltage per machine — tap to open"
                        : "PM due / overdue per machine — tap to open"}
                style={{
                  flex:1, width:"100%", border:"none", cursor:"pointer",
                  padding: isPortrait ? "6px 8px" : "12px 14px",
                  background: bgDeep,
                  display:"flex", flexDirection:"column",
                  alignItems:"center", justifyContent:"center",
                  gap: isPortrait ? 3 : 8, transition:"background .15s",
                  color: text,
                  fontFamily:"'Barlow Condensed','Barlow',sans-serif",
                }}>
                <div style={{fontSize: isPortrait ? 34 : 56, lineHeight:1,
                             color:textMut}}>{b.icon}</div>
                <div style={{fontSize: isPortrait ? 13 : 20, fontWeight:900,
                             letterSpacing:".04em", textTransform:"uppercase",
                             color:textSub, textAlign:"center", lineHeight:1.05}}>
                  {b.title}
                </div>
                <div style={{fontSize: isPortrait ? 8 : 10, color:textMut,
                             fontStyle:"italic",
                             marginTop: isPortrait ? 1 : 2,
                             padding: isPortrait ? "2px 7px" : "3px 10px",
                             borderRadius:99, border:`1px solid ${border}`,
                             background:bgCard, whiteSpace:"nowrap"}}>
                  Tap for detail →
                </div>
              </button>
            </div>
          ))}

        </div>{/* ── end RIGHT COLUMN ── */}

        {/* ── 4. FULL-WIDTH TIMELINE — spans all columns ──
            16:9: row 3 (after chart+side row 2).
            9:16: row 4 of the 5-row outer grid (r9 reduced from 6 to 5
                  rows when the quad panel absorbed the histogram). */}
        <div style={{...card(),gridColumn:"1/-1",
                      padding:"6px 12px",display:"flex",flexDirection:"column",gap:5,
                      ...(isPortrait ? { gridRow: 3 } : {}),   // Control Board View: right under the KPI band
                    }}>

          {/* Header — 27-Nov: on a phone the row wraps (cbv-tlhdr, index.html) */}
          <div className="cbv-tlhdr" style={{display:"flex",justifyContent:"space-between",alignItems:"center"}}>
            <div style={{display:"flex",alignItems:"center",gap:10,minWidth:0}}>
              <span style={{fontSize:12,fontWeight:900,color:D ? "#fff" : STATUS_CLR["RUNNING"],whiteSpace:"nowrap"}}>{shift} SHIFT TIMELINE</span>
              <span style={{fontSize:11,color:textMut}}>{shiftCfg?.start_time?.slice(0,5)} – {shiftCfg?.end_time?.slice(0,5)}</span>
              <div style={{display:"flex",alignItems:"center",gap:5,padding:"2px 9px",borderRadius:99,
                background:`${statusColor}15`,border:`1px solid ${statusColor}33`}}>
                <div style={{width:6,height:6,borderRadius:"50%",background:statusColor,
                  animation:status==="RUNNING"?"pulse 2s infinite":status==="BREAK"?"pulse 1.4s infinite":"none"}}/>
                <span style={{fontSize:10,fontWeight:800,color:statusColor}}>{status}</span>
              </div>
              {/* 2026-11-25 (operator) — the running model, moved here from the header
                  (beside the Refresh button) */}
              {rt.current_model_name && (
                <span title="Model running now"
                      style={{display:"inline-flex",alignItems:"center",gap:5,padding:"2px 9px",borderRadius:99,
                              background:bgDeep,border:`1px solid ${border}`,whiteSpace:"nowrap",minWidth:0,flexShrink:1}}>
                  <span style={{fontSize:9,opacity:.75,textTransform:"uppercase",letterSpacing:".06em",color:textMut}}>
                    Model{rt.current_model_number != null ? ` ${rt.current_model_number}` : ""}
                  </span>
                  <strong style={{fontSize:11,color:text,overflow:"hidden",textOverflow:"ellipsis"}}>
                    {String(rt.current_model_name).replace(/^TYPE-SERIES:\s*/i,"")}
                  </strong>
                </span>
              )}
            </div>
            {/* 2026-11-17 (operator) — Actual / OK / Alarm / Plan removed from the
                timeline header (they are in the Production card and the hourly
                table); only the % done stays. */}
            <div style={{display:"flex",alignItems:"center",gap:14}}>
              <span style={{fontSize:12,fontWeight:900,color:oeeColor(progress)}}>{progress.toFixed(1)}% done</span>
            </div>
          </div>

          {/* THE BAR — status-logged segments, no production math
              2026-11-20 — operator: progress bar a bit thinner (20 → 13 px) */}
          <div style={{position:"relative",height:13,background:D?"#141e2e":"#e2e8f0",borderRadius:4,overflow:"hidden"}}>
            {allSlots.filter(s => !isOtSlot(s)).map((s,i) => {
              const ss    = toMin(s.start_time);
              const se    = toMin(s.end_time);
              const sdur  = se > ss ? se-ss : se+1440-ss;
              const left  = ((ss-sStart+(ss<sStart?1440:0))/sDur)*100;
              const wPct  = (sdur/sDur)*100;
              const ssRel = ss >= sStart ? ss-sStart : ss+1440-sStart;
              const seRel = ssRel + sdur;
              const isFuture  = sElapsed < ssRel;

              // Future slot — dim, uncoloured
              if (isFuture) {
                return (
                  <div key={i} style={{
                    position:"absolute",left:`${left}%`,width:`${wPct-.1}%`,
                    height:"100%",
                    background:D?"rgba(30,41,59,0.3)":"rgba(203,213,225,0.5)",
                    borderRight:`1px solid ${bg}`,
                  }}/>
                );
              }

              // Build segments from status log for this slot's window
              const segs = buildSlotSegments(ssRel, seRel, sdur);

              // No log entries for this slot — show neutral gray (history unknown)
              // We don't assume "all green" because that hides real breakdowns.
              if (!segs || segs.length === 0) {
                return (
                  <div key={i} style={{
                    position:"absolute",left:`${left}%`,width:`${wPct-.1}%`,
                    height:"100%",borderRight:`1px solid ${bg}`,
                    background:D?"rgba(30,41,59,0.3)":"rgba(203,213,225,0.5)",
                  }}/>
                );
              }

              // Render the logged segments absolutely positioned within slot
              return (
                <div key={i} style={{
                  position:"absolute",left:`${left}%`,width:`${wPct-.1}%`,
                  height:"100%",borderRight:`1px solid ${bg}`,overflow:"hidden",
                }}>
                  {segs.map((seg,si) => {
                    const [segStatus, segTimes, segDur] = (seg.tooltip||"").split("  ");
                    return (
                      <div key={si} style={{
                        position:"absolute",
                        left:`${Math.min(seg.startPct,99.9)}%`,
                        width:`${Math.max(0.1, seg.widthPct)}%`,
                        height:"100%",
                        background:`${seg.color}cc`,
                        cursor:"default",
                      }}
                        onMouseEnter={e => setTlTip({
                          x: e.clientX, y: e.clientY,
                          status: segStatus, times: segTimes, dur: segDur, color: seg.color,
                        })}
                        onMouseMove={e => setTlTip(t => t ? {...t, x:e.clientX, y:e.clientY} : t)}
                        onMouseLeave={() => setTlTip(null)}
                      />
                    );
                  })}
                </div>
              );
            })}

            {/* ── OT segment ───────────────────────────────────────
                2026-05-13 — operator spec: when OT is active, the
                shift-timeline bar must extend past shift_end into the
                OT window and paint actual status segments inside it
                (RUNNING / BREAKDOWN / IDLE etc) so the team sees what
                happened during overtime.  Geometry uses the same
                relative-frame as the regular slots (sStart-based,
                sDur-extended).  Status segments reuse buildSlotSegments
                — same status log, same color mapping. */}
            {otActive && shiftCfg?.ot_end_time && (() => {
              const sEndMin   = sEnd;
              const otEndMin  = toMin(shiftCfg.ot_end_time);
              let   otDur     = otEndMin - sEndMin;
              if (otDur <= 0) otDur += 1440;
              const ssRel = sEndMin >= sStart ? sEndMin - sStart : sEndMin + 1440 - sStart;
              const seRel = ssRel + otDur;
              const left  = (ssRel / sDur) * 100;
              const wPct  = (otDur / sDur) * 100;
              const isFuture = sElapsed < ssRel;

              // Future OT window — striped to visually distinguish from
              // regular future slots (admin activated OT but operator
              // hasn't reached that time yet).
              if (isFuture) {
                return (
                  <div key="ot-future" style={{
                    position:"absolute",left:`${left}%`,width:`${wPct-.1}%`,height:"100%",
                    background:`repeating-linear-gradient(45deg, ${D?"rgba(34,197,94,0.18)":"rgba(34,197,94,0.15)"} 0 6px, transparent 6px 12px)`,
                    borderLeft:`1px dashed ${STATUS_CLR["RUNNING"]}66`,
                    borderRight:`1px solid ${bg}`,
                  }} title={`OT window: ${String(Math.floor(sEndMin/60)).padStart(2,'0')}:${String(sEndMin%60).padStart(2,'0')} – ${String(Math.floor(otEndMin/60)).padStart(2,'0')}:${String(otEndMin%60).padStart(2,'0')}`}/>
                );
              }

              // Past/current OT — render status segments from log
              const segs = buildSlotSegments(ssRel, seRel, otDur);
              if (!segs || segs.length === 0) {
                return (
                  <div key="ot-unknown" style={{
                    position:"absolute",left:`${left}%`,width:`${wPct-.1}%`,height:"100%",
                    background:D?"rgba(30,41,59,0.3)":"rgba(203,213,225,0.5)",
                    borderLeft:`1px dashed ${STATUS_CLR["RUNNING"]}66`,
                    borderRight:`1px solid ${bg}`,
                  }} title="OT window — no status events yet"/>
                );
              }
              return (
                <div key="ot-active" style={{
                  position:"absolute",left:`${left}%`,width:`${wPct-.1}%`,height:"100%",
                  borderLeft:`1px dashed ${STATUS_CLR["RUNNING"]}99`,
                  borderRight:`1px solid ${bg}`,
                  overflow:"hidden",
                }} title={`OT window — ${segs.length} status segment${segs.length!==1?'s':''}`}>
                  {segs.map((seg,si) => (
                    <div key={si} style={{
                      position:"absolute",
                      left:`${Math.min(seg.startPct,99.9)}%`,
                      width:`${Math.max(0.2, seg.widthPct)}%`,
                      height:"100%",
                      background:STATUS_CLR[seg.status] || STATUS_CLR["IDLE"],
                    }} title={seg.tooltip || seg.status}/>
                  ))}
                </div>
              );
            })()}

            {/* Now marker */}
            <div style={{position:"absolute",left:`${tlPct}%`,top:0,bottom:0,width:2,background:text,zIndex:4}}>
              <div style={{position:"absolute",top:-2,left:"50%",transform:"translateX(-50%)",
                width:6,height:6,borderRadius:"50%",background:text,border:`1px solid ${bg}`}}/>
            </div>
          </div>

          {/* Hour ticks — 2026-11-22 (operator): at the HOURLY SLOT boundaries
              (18:30, 19:30 … 21:30, 23:05 …, the same slots as the hourly table,
              OT slot included), not every 60 min from the shift start.  No
              parsable slot → the old 60-min ticks. */}
          <div style={{position:"relative",height:12}}>
            {(() => {
              const hm = (m) => { m = ((m % 1440) + 1440) % 1440;
                return `${String(Math.floor(m/60)).padStart(2,"0")}:${String(m%60).padStart(2,"0")}`; };
              const rel = (m) => ((m - sStart) % 1440 + 1440) % 1440;
              const marks = new Map();                 // minutes from shift start → label
              slotData.forEach(sl => {
                const mt = String(sl.label || "").match(/(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})/);
                if (!mt) return;
                const a = (+mt[1]) * 60 + (+mt[2]), b = (+mt[3]) * 60 + (+mt[4]);
                let ra = rel(a), rb = rel(b);
                if (rb === 0 && ra > 0) rb = 1440;      // a slot ending exactly a day later
                if (ra <= sDur) marks.set(ra, hm(a));
                if (rb <= sDur) marks.set(rb, hm(b));
              });
              let ticks = [...marks.entries()].sort((x, y) => x[0] - y[0])
                            .map(([r, label]) => ({ pct: (r / sDur) * 100, label }));
              if (ticks.length < 2) {
                ticks = [];
                for (let i=0; i<=sDur; i+=60) ticks.push({ pct:(i/sDur)*100, label: hm(sStart + i) });
              }
              return ticks.map((t,i) => (
                <span key={i} style={{position:"absolute",left:`${t.pct}%`,
                  transform:"translateX(-50%)",
                  fontSize:9,color:textMut,whiteSpace:"nowrap"}}>{t.label}</span>
              ));
            })()}
          </div>

          {/* Legend */}
          <div style={{display:"flex",gap:14,flexWrap:"wrap"}}>
            {[
              { l:"RUNNING",     c:STATUS_CLR["RUNNING"]       },
              { l:"BREAKDOWN / MAINT", c:STATUS_CLR["BREAKDOWN"] },
              { l:"TOOLROOM",    c:STATUS_CLR["TOOLROOM"]      },
              { l:"QUAL ISSUE",  c:STATUS_CLR["QUALITY ISSUE"] },
              { l:"MATERIAL",    c:STATUS_CLR["MATERIAL WAIT"] },
              { l:"SETUP",       c:STATUS_CLR["SETUP"]         },
              { l:"CHANGE OVER", c:STATUS_CLR["CHANGE OVER"]   },
              { l:"OTHERS",      c:STATUS_CLR["OTHERS"]        },
              { l:"BREAK",       c:STATUS_CLR["BREAK"]         },
            ].map(({l,c}) => (
              <div key={l} style={{display:"flex",alignItems:"center",gap:4}}>
                <div style={{width:10,height:10,background:c,borderRadius:2,flexShrink:0}}/>
                <span style={{fontSize:9,fontWeight:700,color:textMut}}>{l}</span>
              </div>
            ))}
          </div>
        </div>

        {/* ── 5. HOURLY TABLE — spans all columns ──
            16:9: row 4 (last row).  9:16: row 5 (last row of 5 after
                  r9's histogram fold into the quad).                  */}
        <div style={{...card(),gridColumn:"1/-1",overflow:"hidden",display:"flex",flexDirection:"column",
                      ...(isPortrait ? { gridRow: 4 } : {}),   // Control Board View: under the timeline
                      // 2026-11-20 — as wide as the 25-cycle CT graph under it; the CT
                      // distribution fills the space on the right of both
                      ...(vpW >= 700 ? { justifySelf: "start", width: `calc(${CT_LEFT_PCT}% - 3px)` } : {}),
                    }}>
          <div style={{flex:1,overflowX:"auto",overflowY:"hidden"}}>
            <table style={{width:hrTableW,borderCollapse:"collapse",tableLayout:"fixed",
                            minWidth: HR_METRIC_W + HR_TOTAL_W + slotData.length * HR_SLOT_MIN}}>
              <thead>
                <tr style={{background:bgDeep}}>
                  <th style={{padding:"3px 5px",textAlign:"left",fontWeight:800,fontSize:9,lineHeight:1.1,
                    color:textSub,borderRight:`1px solid ${border}`,width:HR_METRIC_W,...hrPin("left", bgDeep)}}>HOUR SLOT</th>
                  {/* 2026-11-22 — the running hour: the whole column is tinted
                      (hrCurBg) instead of a "▶ NOW" tag under its label */}
                  {slotData.map(s => (
                    <th key={s.label} style={{padding:"3px 2px",textAlign:"center",fontWeight:s.isCurrent?800:700,fontSize:9.5,lineHeight:1.15,
                      color:s.isFuture?textMut:text,borderRight:`1px solid ${border}`,
                      ...(s.isCurrent ? { background: hrCurHd, ...hrCurFrame(true, false) } : {}),
                      opacity:s.isFuture?0.4:1}}
                      title={s.isCurrent ? "Running hour" : s.ot ? s.label : undefined}>
                      {s.ot
                        ? <div style={{whiteSpace:"nowrap",overflow:"hidden",textOverflow:"ellipsis"}}>
                            <span style={{color:STATUS_CLR["QUALITY ISSUE"]}}>OT</span> {s.label.replace(/^OT\s*/, "")}
                          </div>
                        : s.label}
                    </th>
                  ))}
                  <th style={{padding:"3px 4px",textAlign:"center",fontWeight:800,fontSize:9.5,
                    color:STATUS_CLR["QUALITY ISSUE"],width:HR_TOTAL_W,...hrPin("right", bgDeep)}}>TOTAL</th>
                </tr>
              </thead>
              <tbody>
                {/* PLAN row — reads directly from collector (rt[prefix_plan]) */}
                <tr style={{borderTop:`1px solid ${border}`}}>
                  <td style={{...hrLbl,color:textMut,...hrPin("left", bgCard)}}>PLAN</td>
                  {slotData.map((s,i) => (
                    <td key={i} style={{...hrCell,fontFamily:"monospace",fontSize:13,fontWeight:800,
                      color:s.isFuture?"rgba(100,100,100,0.3)":s.planDB>0?STATUS_CLR["SETUP"]:textMut,
                      borderRight:`1px solid ${border}`, ...(s.isCurrent ? { background: hrCurBg, ...hrCurFrame(false, false) } : {})}}>
                      {s.planDB}
                    </td>
                  ))}
                  <td style={{...hrCell,borderRight:"none",fontFamily:"monospace",fontSize:15,fontWeight:900,
                    color:STATUS_CLR["QUALITY ISSUE"],...hrPin("right", bgCard)}}>{tPlan}</td>
                </tr>
                {/* OK/NG combined row */}
                <tr style={{borderTop:`1px solid ${border}`}}>
                  <td style={{...hrLbl,fontSize:9,color:textMut,...hrPin("left", bgCard)}}>
                    <span style={{color:STATUS_CLR["RUNNING"]}}>OK</span>/<span style={{color:STATUS_CLR["BREAKDOWN"]}}>Alarm</span>
                  </td>
                  {slotData.map((s,i) => (
                    <td key={i} style={s.isCurrent ? {...hrCell, background:hrCurBg, ...hrCurFrame(false, false)} : hrCell}>
                      <div style={{fontFamily:"monospace",fontSize:11,fontWeight:800,lineHeight:1.1,whiteSpace:"nowrap"}}>
                        <span style={{color:s.isFuture?"rgba(100,100,100,0.3)":s.okDB>0?STATUS_CLR["RUNNING"]:textMut}}>{s.okDB}</span>
                        <span style={{color:textMut,margin:"0 1px"}}>/</span>
                        {/* 2026-05-21 — NG cell clickable: opens modal
                            with table of all NG parts in this slot. */}
                        <span
                          onClick={(s.ngDB > 0 && !s.isFuture)
                                    ? () => setNgListModal({ slot: s.label.replace(/^OT\s*/, ""), date: rtRef.current?.record_date || new Date().toISOString().slice(0,10) })
                                    : undefined}
                          style={{
                            color: s.isFuture ? "rgba(100,100,100,0.3)"
                                              : s.ngDB > 0 ? STATUS_CLR["BREAKDOWN"] : textMut,
                            cursor: (s.ngDB > 0 && !s.isFuture) ? "pointer" : "default",
                            textDecoration: (s.ngDB > 0 && !s.isFuture) ? "underline dotted" : "none",
                            textUnderlineOffset: 2,
                          }}
                          title={(s.ngDB > 0 && !s.isFuture) ? "Click to see Alarm parts" : ""}
                        >
                          {s.ngDB}
                        </span>
                      </div>
                    </td>
                  ))}
                  <td style={{...hrCell,borderRight:"none",...hrPin("right", bgCard)}}>
                    <div style={{fontFamily:"monospace",fontSize:12,fontWeight:900,lineHeight:1.1,whiteSpace:"nowrap"}}>
                      <span style={{color:okShown>0?STATUS_CLR["RUNNING"]:textMut}}>{okShown}</span>
                      <span style={{color:textMut,margin:"0 1px"}}>/</span>
                      <span style={{color:ngShown>0?STATUS_CLR["BREAKDOWN"]:textMut}}>{ngShown}</span>
                    </div>
                  </td>
                </tr>
                {/* TOTAL (OK+NG) row */}
                <tr style={{borderTop:`2px solid ${border}`,background:bgDeep}}>
                  <td style={{...hrLbl,color:textSub,...hrPin("left", bgDeep)}}>ACTUAL</td>
                  {slotData.map((s,i) => (
                    <td key={i} style={s.isCurrent ? {...hrCell, background:hrCurBg, ...hrCurFrame(false, true)} : hrCell}>
                      <div style={{fontFamily:"monospace",fontSize:13,fontWeight:800,lineHeight:1.15,
                        color:s.isFuture?"rgba(100,100,100,0.3)":s.actualDB>0?STATUS_CLR["RUNNING"]:textMut}}>
                        {s.actualDB}
                      </div>
                      {!s.isFuture && (
                        <div style={{fontFamily:"monospace",fontSize:9,marginTop:0,fontWeight:700,lineHeight:1.15,
                          color:s.variance>0?STATUS_CLR["RUNNING"]:s.variance<0?STATUS_CLR["BREAKDOWN"]:textMut}}>
                          ({s.variance>0?"+":""}{s.variance})
                        </div>
                      )}
                    </td>
                  ))}
                  <td style={{...hrCell,borderRight:"none",...hrPin("right", bgDeep)}}>
                    <div style={{fontFamily:"monospace",fontSize:15,fontWeight:900,lineHeight:1.15,
                      color:actualShown>0?STATUS_CLR["RUNNING"]:textMut}}>{actualShown}</div>
                    <div style={{fontFamily:"monospace",fontSize:10,marginTop:0,fontWeight:800,lineHeight:1.15,
                      color:tVar>0?STATUS_CLR["RUNNING"]:tVar<0?STATUS_CLR["BREAKDOWN"]:textMut}}>
                      ({tVar>0?"+":""}{tVar})
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        {/* ── 6. BOARD DOCUMENTS (Control Board View) ── */}
        <ControlBoardViewDocs lineId={lineId} lineName={line?.line_name} zoneId={line?.feature_zone ?? line?.zone_id}
                              lineZoneId={line?.zone_id}
                              recordDate={rt?.record_date} shiftName={rt?.shift_name}
                              idealCt={Number(rt?.cycle_time_plan) || 15}
                              taktSec={(rt?.planned_takt_seconds != null && Number(rt.planned_takt_seconds) > 0)
                                ? Number(rt.planned_takt_seconds)
                                : (Number(rt?.takt_seconds) || Number(rt?.cycle_time_plan) || 15)}
                              narrow={vpW < 700} rotated={needsRotation} onFit={setDocsFit}
                              style={{ gridColumn: "1 / -1", gridRow: 6 }} />

      </div>

      {/* ── Timeline hover tooltip ── */}
      {tlTip && (
        <div style={{
          position:"fixed", left:tlTip.x+12, top:tlTip.y-60,
          pointerEvents:"none", zIndex:9998,
          background: D ? "#0d1420" : "#fff",
          border:`1px solid ${border}`,
          borderRadius:8, padding:"8px 12px",
          boxShadow:"0 8px 24px rgba(0,0,0,0.35)",
          whiteSpace:"nowrap",
          animation:"tlFadeIn .12s ease",
        }}>
          <div style={{fontSize:11,fontWeight:800,color:tlTip.color,letterSpacing:".04em"}}>{tlTip.status}</div>
          <div style={{fontSize:10,color:textSub,marginTop:2}}>{tlTip.times}</div>
          <div style={{fontSize:9,color:textMut,marginTop:1}}>{tlTip.dur}</div>
        </div>
      )}

      {/* ── Video Modal ── */}
      {/* The modal stays mounted as long as there's a cycle loaded OR an
          active PiP window, so that clicking a different cycle just swaps
          the src inside the same <video> element (and therefore the same
          PiP window) instead of creating a new one. When PiP is active but
          the user has closed the modal UI, we hide the overlay with CSS
          rather than unmounting.

          2026-05-19 — REVERTED r17.  Operator wants the popup to be
          ALWAYS landscape (upright on the physical monitor), NOT
          rotated with the dashboard.  overlayPosStyle is now plain
          `position:fixed; inset:0`; React-Portal still escapes the
          rotated dashboard's transform-ancestor, so the popup covers
          the natural viewport without inheriting any CSS rotation. */}
      {videoModal && createPortal((
        <div
          onClick={() => {
            // Close click on the backdrop: if PiP is playing, keep the video
            // mounted (invisible) so the PiP window continues. Otherwise tear down.
            if (pipActive) {
              setShowModalUI(false);
            } else {
              if (videoModal?.video_url) {
                /* blob cleanup no longer needed — video uses streaming URL */
              }
              setVideoModal(null);
              setShowModalUI(false);
            }
          }}
          style={{
            ...overlayPosStyle,
            zIndex:9999,
            background:"rgba(0,0,0,0.82)",
            display: showModalUI ? "flex" : "none",
            alignItems:"center",justifyContent:"center",
          }}
        >
          <div
            onClick={e => e.stopPropagation()}
            style={videoExpanded
              ? {
                  // 2026-05-23 — YouTube-style true fullscreen.
                  // Black background, zero padding, no border — video
                  // owns 100vw × 100vh and the header chrome is hidden
                  // (see header div below: `display:none` when expanded).
                  // Floating expand/× buttons overlay the top-right corner.
                  background: "#000",
                  borderRadius:0, padding:0,
                  width:"100vw", height:"100vh", maxWidth:"none",
                  border:"none",
                  display:"flex", flexDirection:"column",
                  position:"relative",
                }
              : {
                  // 2026-05-27 — NG cycle: red frame so the operator
                  // can tell at a glance whether the modal they just
                  // opened is an NG part.  OK cycle uses the default
                  // border colour (unchanged).
                  background: videoModal?.is_ng
                    ? (D ? "#1a0a0d" : "#fef2f2")
                    : (D ? "#0a0f1a" : "#ffffff"),
                  borderRadius:12,padding:12,
                  maxWidth:820,width:"90vw",
                  maxHeight:"92vh",
                  display:"flex", flexDirection:"column",
                  boxShadow: videoModal?.is_ng
                    ? "0 24px 72px rgba(239,68,68,0.5)"
                    : "0 24px 72px rgba(0,0,0,0.6)",
                  border: videoModal?.is_ng
                    ? `3px solid #ef4444`
                    : `1px solid ${border}`,
                }}
          >
            {/* 2026-05-23 — Header chrome hidden in fullscreen mode so
                only the video is visible (operator complaint: "video ko
                fullscreen krne prr comments hata jaye jaise youtube ka
                fullscreen").  Buttons re-rendered as a floating overlay
                inside the expanded mode below. */}
            <div style={{
              display: videoExpanded ? "none" : "flex",
              justifyContent:"space-between",alignItems:"center",marginBottom:10,flexShrink:0,
            }}>
              <span style={{fontSize:12,fontWeight:800,color:text,letterSpacing:".04em"}}>
                {videoModal._machine_name && (
                  <span style={{color:"#a855f7",marginRight:8}}>{videoModal._machine_name}</span>
                )}
                Part #{videoModal.cycle_seq}
                {videoModal.part_code && (
                  <> {"  |  "}ID: <span style={{fontFamily:"monospace",color:"#3b82f6"}}>{String(videoModal.part_code).replace(/:$/, "")}</span></>
                )}
                {/* 2026-05-27 — Always show the cycle's stored CT (from
                    DB).  Earlier this preferred `_video_duration` from
                    the HTML5 player, but with fragmented-MP4 stream
                    copy the browser reports duration as 2.00 s (size
                    of the first fragment) until the full file buffers
                    — so the header read "2.00s" for every clip even
                    when the video was clearly 9 s long.  The DB CT is
                    the cycle measurement we trust everywhere else
                    (chart, tooltip), so use that here too. */}
                {"  |  "}
                {(() => {
                  const dbCt = Number(videoModal.ct_value) || 0;
                  return dbCt ? `${dbCt.toFixed(2)}s` : "—";
                })()}
                {"  |  "}Ideal: {ideal}s
                {/* 2026-10-21 — no Takt in the Recliner zone's video header (operator) */}
                {!/^\s*recliner\s*$/i.test(zoneName) && rt?.takt_seconds && Math.abs(rt.takt_seconds - ideal) > 0.1 && (
                  <> {"  |  "}Takt: <span style={{ color: "#60a5fa" }}>{Number(rt.takt_seconds).toFixed(2)}s</span></>
                )}
                {"  |  "}{videoModal.ts ? new Date(videoModal.ts).toLocaleTimeString("en-IN",{hour:"2-digit",minute:"2-digit",second:"2-digit"}) : ""}
              </span>
              <div style={{display:"flex",gap:4,alignItems:"center"}}>
                <button
                  onClick={() => setVideoExpanded(v => !v)}
                  title={videoExpanded ? "Minimise video (Esc)" : "Expand video"}
                  style={{
                    background:"transparent",border:`1px solid ${border}`,cursor:"pointer",
                    borderRadius:6,padding:"3px 8px",color:textSub,
                    display:"inline-flex",alignItems:"center",justifyContent:"center",
                  }}
                >
                  {videoExpanded ? (
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none"
                      stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M9 3v4a2 2 0 0 1-2 2H3"/>
                      <path d="M15 3v4a2 2 0 0 0 2 2h4"/>
                      <path d="M9 21v-4a2 2 0 0 0-2-2H3"/>
                      <path d="M15 21v-4a2 2 0 0 1 2-2h4"/>
                    </svg>
                  ) : (
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none"
                      stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M3 9V5a2 2 0 0 1 2-2h4"/>
                      <path d="M21 9V5a2 2 0 0 0-2-2h-4"/>
                      <path d="M3 15v4a2 2 0 0 0 2 2h4"/>
                      <path d="M21 15v4a2 2 0 0 1-2 2h-4"/>
                    </svg>
                  )}
                </button>
                <button
                  onClick={() => {
                    if (pipActive) {
                      // Keep the PiP window alive; just hide the modal chrome
                      setShowModalUI(false);
                    } else {
                      if (videoModal?.video_url) {
                        /* blob cleanup no longer needed — video uses streaming URL */
                      }
                      setVideoModal(null);
                      setShowModalUI(false);
                    }
                  }}
                  style={{
                    background:"transparent",border:"none",cursor:"pointer",
                    fontSize:22,lineHeight:1,color:textSub,padding:"0 4px",
                  }}
                >×</button>
              </div>
            </div>
            {/* 2026-05-23 — Floating control overlay in fullscreen mode.
                Operator wanted YouTube-style true fullscreen: header
                chrome hidden, only the video visible, with collapse +
                close buttons floating over the top-right corner. */}
            {videoExpanded && (
              <div style={{
                position:"absolute", top:14, right:14, zIndex:10,
                display:"flex", gap:8, alignItems:"center",
                background:"rgba(0,0,0,0.55)",
                borderRadius:8, padding:"4px 8px",
                backdropFilter:"blur(4px)",
              }}>
                <button
                  onClick={() => setVideoExpanded(false)}
                  title="Minimise video (Esc)"
                  style={{
                    background:"transparent",border:"1px solid rgba(255,255,255,0.4)",
                    cursor:"pointer", borderRadius:6, padding:"3px 8px",
                    color:"#fff",
                    display:"inline-flex", alignItems:"center", justifyContent:"center",
                  }}
                >
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none"
                    stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M9 3v4a2 2 0 0 1-2 2H3"/>
                    <path d="M15 3v4a2 2 0 0 0 2 2h4"/>
                    <path d="M9 21v-4a2 2 0 0 0-2-2H3"/>
                    <path d="M15 21v-4a2 2 0 0 1 2-2h4"/>
                  </svg>
                </button>
                <button
                  onClick={() => {
                    if (pipActive) {
                      setShowModalUI(false);
                    } else {
                      setVideoModal(null);
                      setShowModalUI(false);
                    }
                    setVideoExpanded(false);
                  }}
                  title="Close video"
                  style={{
                    background:"transparent",border:"none",cursor:"pointer",
                    fontSize:22, lineHeight:1, color:"#fff", padding:"0 6px",
                  }}
                >×</button>
              </div>
            )}
            {/* 2026-05-22 — Scrollable body so video + NG details + comments
                all fit in one 92vh modal even on smaller screens.
                2026-05-23 — In fullscreen mode the body bypasses scroll
                and the panels below the video are hidden (only video
                renders) so the experience matches a YouTube fullscreen. */}
            <div style={{
              flex: 1, minHeight: 0,
              overflowY: videoExpanded ? "hidden" : "auto",
              paddingRight: videoExpanded ? 0 : 4,
              display:"flex", flexDirection:"column",
            }}>
            {videoModal.loading ? (
              <div style={{
                padding:"32px 16px",textAlign:"center",
                color:textSub,fontSize:13,fontWeight:600,
                background:bgDeep,borderRadius:8,
              }}>
                Loading video…
              </div>
            ) : videoModal.video_url ? (
              <>
              <div style={{ position:"relative", width:"100%", lineHeight:0,
                             ...(videoExpanded ? { flex:1, minHeight:0, display:"flex" } : {}) }}>
              <video
                ref={videoElRef}
                autoPlay
                muted
                preload="auto"
                onLoadStart={(e) => { setVideoBuffering(true); _probeSrc(videoModal.video_url, e.currentTarget); }}
                onWaiting={()   => setVideoBuffering(true)}
                onStalled={()   => setVideoBuffering(true)}
                onSeeking={()   => setVideoBuffering(true)}
                onCanPlay={()   => setVideoBuffering(false)}
                onPlaying={(e)  => {
                  setVideoBuffering(false);
                  if (vidTimerRef.current) {
                    // Elapsed time is taken now; only the source label waits
                    // for the probe (see api/timing.js).
                    vidTimerRef.current(vidSrcRef.current || {
                      source: e.currentTarget?.dataset?.clipSource || "render",
                    });
                    vidTimerRef.current = null;
                  }
                  vidWaitStart.current = 0;   // stop the on-screen counter
                }}
                onSeeked={()    => setVideoBuffering(false)}
                onLoadedMetadata={e => {
                  // Stash the video's actual duration so the header can
                  // surface a CT/DB mismatch (see "Part #N | ... s" block
                  // above).  Older collector bug: when an OK pulse was
                  // missed, the next caught pulse stored ct = real * 2/3/4.
                  // The video is extracted on a separate edge so its
                  // duration is the truth.  Showing both teaches the
                  // operator to trust the video.
                  const d = e.target?.duration;
                  if (d && isFinite(d) && d > 0) {
                    setVideoModal(m => m ? { ...m, _video_duration: d } : m);
                  }
                  // 2026-05-28 — Mark metadata loaded so the offset
                  // useEffect can apply seek once both the offset and
                  // the video's duration are known (whichever arrives
                  // last triggers the seek).
                  setVideoModal(m => m ? { ...m, _meta_loaded: true } : m);
                  // 2026-05-27 — Playback rate stays 1.0 (real-time).
                  // The earlier "slow" feeling was actually the
                  // server-side render latency, which is now fixed by
                  // switching NVENC to p1 preset on the backend.
                }}
                onLoadedData={e => { e.target.muted = false; e.target.play().catch(()=>{}); }}
                onClick={e => { e.target.paused ? e.target.play() : e.target.pause(); }}
                controlsList="nofullscreen nodownload"
                onError={e => {
                  // 2026-05-28 — Tightened retry policy.  Operator's
                  // panasonic camera is dying every 10-30 s; with the
                  // old "5 retries × 3 s" loop the same dead cycle
                  // hammered the server 5× in 15 s, flooding the CMS
                  // log with 503/404 spam.  Now: probe the URL via fetch
                  // FIRST so we get the actual HTTP status, branch on it:
                  //   • 503 = camera offline → show that, NO retry
                  //   • 404 = MP4 not yet extracted → 1 retry after 5 s
                  //   • network err / decode = 1 retry after 5 s
                  // Total max 2 hits to server per cycle click, much
                  // gentler on the recorder while it's recovering.
                  const me   = e.target?.error;
                  const code = me?.code;
                  const codeStr = ({1:"ABORTED",2:"NETWORK",3:"DECODE",4:"SRC_NOT_SUPPORTED"}[code]) || `err${code}`;
                  console.warn("[CT-VIDEO] error", { code, codeStr, msg: me?.message, src: e.target?.src });
                  const retries = (videoModal?._retries || 0);
                  const src = videoModal?.video_url;
                  // Probe with HEAD to get real status (browser hides it
                  // from MediaError).  Sets a friendly modal message.
                  if (src && retries === 0) {
                    const _errCtrl = new AbortController();
                    const _errTmo = setTimeout(() => _errCtrl.abort(), 4000);
                    fetch(src, { method: "GET", headers: { Range: "bytes=0-0" }, signal: _errCtrl.signal })
                      .then(r => {
                        clearTimeout(_errTmo);
                        // 2026-06-01 LEAK FIX — release the socket immediately;
                        // we only need r.status, never the body.  The Panasonic
                        // cam drops every 10-30s so this onError probe fires a
                        // lot; un-cancelled bodies were exhausting the 6-per-
                        // origin pool and freezing the live /realtime poll.
                        try { if (r.body) r.body.cancel(); } catch { /* noop */ }
                        if (r.status === 503) {
                          setVideoModal(m => m ? {
                            ...m,
                            video_url: null,
                            error: "📷 Camera offline — feed dropped during this cycle. Try an adjacent cycle.",
                            _lastUrl: m.video_url,
                          } : m);
                        } else if (r.status === 404) {
                          // 2026-06-01 — Older dot: the live rolling-TS clip is
                          // gone (TS wiped at the shift boundary), so the live
                          // /cycle-video cut 404s.  Before retrying the dead
                          // live cut, try the PERMANENT archive clip once
                          // (D:\VideoArchive via mes_video_archive).  Recent
                          // dots still play from the live cut and never reach
                          // here, so this is purely additive — no regression.
                          const arch = videoModal?._archive_url;
                          if (arch && !videoModal?._triedArchive) {
                            setVideoModal(m => m ? { ...m, _triedArchive: true,
                              _lastErr: "404→archive",
                              video_url: arch } : m);
                          } else {
                            // No archive (or already tried) — MP4 might not be
                            // ready yet; one retry after 5 s.
                            setTimeout(() => {
                              setVideoModal(m => m ? { ...m, _retries: 1,
                                _lastErr: "404",
                                video_url: src + "&r=" + Date.now() } : m);
                            }, 5000);
                          }
                        } else {
                          // Other 4xx / 5xx — single retry after 5 s.
                          setTimeout(() => {
                            setVideoModal(m => m ? { ...m, _retries: 1,
                              _lastErr: `HTTP ${r.status}`,
                              video_url: src + "&r=" + Date.now() } : m);
                          }, 5000);
                        }
                      })
                      .catch(() => {
                        clearTimeout(_errTmo);
                        setVideoModal(m => m ? {
                          ...m, video_url: null,
                          error: "Network error reaching camera server",
                          _lastUrl: m.video_url,
                        } : m);
                      });
                  } else {
                    // Second attempt also failed — give up.
                    setVideoModal(m => m ? {
                      ...m,
                      video_url: null,
                      error: code === 4
                        ? "This TV browser can't decode the video (try on a PC)"
                        : code === 3
                          ? "Video file is corrupt or being written — try again"
                          : "📷 Video not available for this cycle (camera was offline?)",
                      _lastUrl: m.video_url,
                    } : m);
                  }
                }}
                onEnterPictureInPicture={() => setPipActive(true)}
                onLeavePictureInPicture={() => {
                  setPipActive(false);
                  // If the user had closed the modal and was relying on PiP
                  // to keep watching, dispose of everything when PiP ends.
                  setVideoModal(m => {
                    if (!showModalUI) {
                      /* blob cleanup no longer needed — video uses streaming URL */
                      return null;
                    }
                    return m;
                  });
                }}
                style={videoExpanded
                  ? { width:"100%", height:"100%", flex:1, minHeight:0, borderRadius:0, background:"#000", display:"block", objectFit:"contain" }
                  : { width:"100%", borderRadius:8, maxHeight:"42vh", background:"#000", display:"block", objectFit:"contain" }}
                src={videoModal.video_url}
              />
              {/* always-visible progress + time (native strip fades out) */}
              <VideoProgressBar videoRef={videoElRef} />
              {/* 2026-05-31 — "Please wait while loading" text card that
                  REPLACES the browser's native round buffering spinner.
                  The transparent full-area overlay lets the bottom
                  controls strip stay visible; the centered opaque card is
                  sized large enough to fully mask the native throbber that
                  renders behind it.  pointerEvents:none so play/seek
                  clicks still reach the video + controls underneath. */}
              {/* 2026-08-11 — same "loading cycle video" cover as the Machine CT
                  modal, so both screens look like one product.  A cycle clip is
                  transcoded out of the camera's rolling .ts on demand, so there
                  is a real wait before the first frame; this shows a calm
                  shimmer + moving bar instead of the old plain text box (and
                  covers the browser's own round spinner).  Indeterminate on
                  purpose: this player autoPlays on the first bytes, so a
                  percentage would barely have time to move.  pointerEvents:none
                  keeps the controls underneath usable. */}
              {videoBuffering && (
                <div style={{
                  position:"absolute", inset:0, zIndex:5, borderRadius:8,
                  display:"flex", flexDirection:"column",
                  alignItems:"center", justifyContent:"center", gap:16,
                  overflow:"hidden", pointerEvents:"none", lineHeight:1.4,
                  background:"radial-gradient(ellipse at center, #161b23 0%, #05070a 100%)",
                }}>
                  <div style={{ position:"absolute", inset:0, overflow:"hidden" }}>
                    <div style={{
                      position:"absolute", top:0, bottom:0, width:"55%",
                      background:"linear-gradient(90deg, transparent 0%, rgba(255,255,255,.055) 50%, transparent 100%)",
                      animation:"wbShimmer 1.7s ease-in-out infinite",
                    }}/>
                  </div>
                  <svg width="44" height="44" viewBox="0 0 24 24" fill="none"
                       stroke="#38bdf8" strokeWidth="1.5" strokeLinecap="round"
                       style={{ animation:"wbBreathe 1.9s ease-in-out infinite" }}>
                    <rect x="2" y="4" width="20" height="16" rx="2.5"/>
                    <path d="M7 4v16M17 4v16"/>
                    <path d="M2 9h5M2 15h5M17 9h5M17 15h5"/>
                  </svg>
                  <div style={{ fontFamily:"'Barlow',sans-serif", fontSize:12,
                                letterSpacing:1.6, textTransform:"uppercase",
                                fontWeight:600, color:"rgba(255,255,255,.7)" }}>
                    Loading cycle video · {vidWait.toFixed(1)}s
                  </div>
                  <div style={{ width:"44%", maxWidth:300, height:4, borderRadius:99,
                                background:"rgba(255,255,255,.10)", overflow:"hidden" }}>
                    <div style={{ height:"100%", width:"38%", borderRadius:99,
                                  background:"#38bdf8",
                                  animation:"wbSlide 1.3s ease-in-out infinite" }}/>
                  </div>
                </div>
              )}
              {/* 2026-05-21 — Big centered play/pause overlay.
                  Video loops automatically (loop attr); operator can
                  tap anywhere on video OR this 96 px target to toggle
                  play/pause.  Modal close = X button or backdrop click. */}
              {/* 2026-05-22 — Center big-play overlay removed per
                  operator request "video pe hover karne pe center me jo
                  aata hai isko hata".  Native controls strip at the
                  bottom + ↺ replay button at top-left cover the
                  play/pause/seek workflow cleanly. */}
              {/* 2026-05-21-r2 — Replay-from-start button.  Operator
                  spec: "replay from beginning ka bhi button aana
                  chahiye".  Top-left corner of the video, always
                  visible so operator can re-watch any cycle instantly
                  without waiting for the natural loop boundary or
                  dragging the native scrubber to 0. */}
              <button
                className="fs-replay"
                title="Replay from start"
                onClick={(e) => {
                  e.stopPropagation();
                  const v = videoElRef.current;
                  if (!v) return;
                  try { v.currentTime = 0; } catch {}
                  v.play().catch(() => {});
                }}
                style={{
                  position:"absolute", top:12, left:12,
                  width:44, height:44, borderRadius:"50%",
                  border:"2px solid rgba(255,255,255,0.7)",
                  background:"rgba(0,0,0,0.55)",
                  color:"#fff", cursor:"pointer",
                  display:"flex", alignItems:"center", justifyContent:"center",
                  pointerEvents:"auto",
                  backdropFilter:"blur(4px)",
                  zIndex:6,
                  transition:"opacity .2s, transform .15s",
                  opacity:0.85,
                }}
                onMouseEnter={(e)=>{ e.currentTarget.style.opacity="1"; e.currentTarget.style.transform="scale(1.08)"; }}
                onMouseLeave={(e)=>{ e.currentTarget.style.opacity="0.85"; e.currentTarget.style.transform="scale(1)"; }}
              >
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none"
                     stroke="currentColor" strokeWidth="2.4"
                     strokeLinecap="round" strokeLinejoin="round">
                  {/* Circular replay arrow */}
                  <path d="M3 12a9 9 0 1 0 3-6.7" />
                  <polyline points="3 4 3 10 9 10" />
                </svg>
              </button>
              </div>
              {/* 2026-05-21 — NG details panel.  Only renders when the
                  current cycle is NG (videoModal.is_ng).  Shows the
                  machine-derived reason (auto from cycle CT + sub-machine
                  logs) AND lets the line leader save their exact remark
                  after physical inspection.  Sits between video and the
                  general comments thread.
                  2026-05-23 — Hidden in fullscreen mode (YouTube style). */}
              {!videoExpanded && videoModal.is_ng && videoModal.part_code && (
                <FsNgDetailsPanel
                  lineId={lineId}
                  partCode={String(videoModal.part_code).replace(/:$/, "")}
                  border={border}
                  text={text}
                  textSub={textSub}
                  textMut={textMut}
                  bgDeep={bgDeep}
                />
              )}
              {/* 2026-05-24 — Process-wise NG remarks panel REMOVED from
                  Fullscreen.  Operator: "main fullscreen me sirf final
                  ki details rkhni h, process wise remarks ka wallboard
                  wale page me dalne ko bola tha".  Panel still lives in
                  WallboardLeft.jsx for sub-machine NG video modal. */}
              {/* 2026-05-21 — Per-cycle Comments panel (same as
                  WallboardLeft).  Fullscreen modal always shows main-PLC
                  (Final Inspection) cycles, so no isMain gate needed —
                  every video here gets a comments thread.  Keyed by
                  part_code so part-code search surfaces the same notes.
                  2026-05-23 — Hidden in fullscreen mode (YouTube style).
                  2026-05-27 — Operator: "remarks ka option sab part me
                  lga".  Removed the `videoModal.part_code` gate so the
                  panel renders for every cycle, even when the scanner
                  hasn't populated a part_code (test pattern, scanner
                  failure, etc.).  Falls back to `cycle_<seq>` as the
                  storage key so each cycle still has a stable address. */}
              {!videoExpanded && (
                <FsCycleCommentsPanel
                  lineId={lineId}
                  machineName={videoModal._machine_name || machines.find(m => !m.parent_plc_id)?.machine_name || "Final Inspection"}
                  /* 2026-06-05 — Key = cycle_seq + the cycle's DATE.  cycle_seq
                     resets every day, so `cycle_<seq>` alone made today's cycle
                     #N show a PAST day's cycle #N notes.  Adding the ts-date
                     (`cycle_<seq>_<YYYY-MM-DD>`) keeps it per-day AND still syncs
                     with the Wallboard (both compute the same key from the same
                     ts).  /wallboard-cycles has no part_code, so this is the
                     shared id.  (Backend untouched, no deletes.) */
                  partCode={videoModal._comment_key
                            || (`cycle_${videoModal.cycle_seq}` + (videoModal.ts ? `_${new Date(videoModal.ts).toISOString().slice(0, 10)}` : ""))}
                  isFallbackKey={true}
                  isNg={!!videoModal.is_ng}
                  border={border}
                  text={text}
                  textSub={textSub}
                  textMut={textMut}
                  /* 2026-09-16 — prefer the CYCLE's own shift: cycle_seq also
                     restarts every shift, so A-shift #10 and B-shift #10 of the
                     same day collided on one thread.  Fall back to the live
                     shift only when the cycle row doesn't carry one. */
                  shift={videoModal.shift_name || displayRt?.shift_name || rt?.shift_name}
                />
              )}
              </>
            ) : (
              <div style={{
                padding:"32px 16px",textAlign:"center",
                color:textSub,fontSize:13,fontWeight:600,
                background:bgDeep,borderRadius:8,
              }}>
                <div>{videoModal.error || "Video not available for this cycle"}</div>
                {/* Diagnostic + fallback for shop-floor TV operators —
                    let them open the raw video URL in a new tab on a PC
                    when the TV browser can't decode it. */}
                {videoModal._lastUrl && (
                  <a href={videoModal._lastUrl} target="_blank" rel="noreferrer"
                     style={{ display:"inline-block", marginTop:10,
                              fontSize:11, color:STATUS_CLR["SETUP"],
                              textDecoration:"underline" }}>
                    Open video URL in new tab
                  </a>
                )}
              </div>
            )}
            </div>{/* end scrollable body */}
          </div>
        </div>
      ), document.body)}

      {/* ── HOURLY LOSS BREAKUP MODAL ──
          Triggered by clicking the Loss Distribution panel.  Renders a
          grid: rows = hourly slots, columns = loss buckets, cells =
          minutes spent in that loss type during that slot.  Plus a
          totals row matching the panel's shift-wide values. */}
      {/* 2026-05-21 — NG LIST MODAL.  Triggered by clicking the NG
          count cell in the slot table.  Renders a table of all NG
          parts in that slot with per-row editable leader remark. */}
      {/* 2026-05-22 — Loss-Remark editor.  Pops up over the Hourly
          Loss Breakup modal when production clicks a loss-time cell. */}
      {lossRemarkModal && (
        <LossRemarkModal
          key={`${lossRemarkModal.slot_label}|${lossRemarkModal.loss_type}`}
          lineId={lineId}
          payload={lossRemarkModal}
          onClose={() => setLossRemarkModal(null)}
          onSwitchSlot={(slotLabel) => {
            // 2026-10-21 — a carried-over call is filled in the hour it started:
            // jump the card to that hour instead of making the user find it.
            const sl = ((lossBreakup && lossBreakup.slots) || []).find(x => x.slot_label === slotLabel);
            setLossRemarkModal(m => m ? { ...m, slot_label: slotLabel,
              loss_secs: sl ? (sl[`loss_${m.loss_type}`] || 0) : m.loss_secs } : m);
          }}
          border={border}
          bgDeep={bgDeep}
          text={text}
          textSub={textSub}
          textMut={textMut}
          overlayPosStyle={overlayPosStyle}
        />
      )}

      {bdCalls && (
        <BreakdownCallsModal
          lineId={lineId}
          lineName={line?.line_name}
          date={bdCalls.date}
          shift={bdCalls.shift}
          end={bdCalls.end}
          onClose={() => setBdCalls(null)}
          border={border}
          bgDeep={bgDeep}
          text={text}
          textSub={textSub}
          textMut={textMut}
          D={D}
          overlayPosStyle={overlayPosStyle}
        />
      )}

      {ngListModal && (
        <NgListModal
          lineId={lineId}
          idealCt={line?.plc_config?.ideal_cycle_time || 15}
          date={ngListModal.date}
          slotLabel={ngListModal.slot}
          onClose={() => setNgListModal(null)}
          onPlayVideo={(row) => openCycleVideo({
            cycle_seq: row.cycle_seq,
            part_code: row.part_code,
            ct_value:  row.ct_value,
            ts:        row.ts,
            is_ng:     true,
          })}
          border={border}
          bgDeep={bgDeep}
          text={text}
          textSub={textSub}
          textMut={textMut}
          overlayPosStyle={overlayPosStyle}
        />
      )}

      {lossModalOpen && (
        <div
          onClick={() => setLossModalOpen(false)}
          style={{
            ...overlayPosStyle, zIndex:9999,
            background:"rgba(0,0,0,.65)", backdropFilter:"blur(3px)",
            // 2026-12-26 (operator, panel 30.20): at the top of the screen, just below the status bar
            display:"flex", alignItems:"flex-start", justifyContent:"center",
            padding:20, paddingTop:"calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 14px)", animation:"fadeIn .15s ease",
          }}
        >
          <div onClick={e => e.stopPropagation()}
               style={{
                 background:bgCard, color:text,
                 border:`1px solid ${border}`, borderRadius:14,
                 padding:"18px 22px", width:"100%", maxWidth:1100,
                 maxHeight:"88vh", display:"flex", flexDirection:"column",
                 boxShadow:"0 24px 70px rgba(0,0,0,.6)",
                 fontFamily:"'Barlow',sans-serif",
               }}>
            <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",marginBottom:14}}>
              <div>
                <div style={{fontSize:9,color:textMut,fontWeight:800,letterSpacing:".1em",textTransform:"uppercase"}}>
                  Hourly Loss Breakup
                </div>
                <div style={{fontSize:18,fontWeight:800,color:text,fontFamily:"'Barlow Condensed',sans-serif"}}>
                  {line?.line_name} · {rt?.shift_name||"—"} Shift · {fmtDate(rt?.record_date)}
                </div>
              </div>
              {/* 2026-12-10 (operator) — every breakdown call of the shift with its slip */}
              <button onClick={openBdCalls}
                      style={{marginLeft:"auto",marginRight:10,background:STATUS_CLR["BREAKDOWN"],border:"none",
                              color:"#fff",fontSize:12,fontWeight:800,padding:"6px 12px",borderRadius:6,
                              cursor:"pointer",letterSpacing:".03em"}}
                      title="Every breakdown call of the shift: its time, lost time, and slip">
                Breakdown calls &amp; slips
              </button>
              <button onClick={() => setLossModalOpen(false)}
                      style={{background:"transparent",border:`1px solid ${border}`,
                              color:textSub,fontSize:18,padding:"4px 12px",
                              borderRadius:6,cursor:"pointer",fontWeight:700}}
                      title="Close">
                ×
              </button>
            </div>

            {lossLoading && !lossBreakup ? (
              <div style={{padding:"48px 0",textAlign:"center",color:textMut,fontStyle:"italic"}}>
                Loading hourly breakup…
              </div>
            ) : !lossBreakup || (lossBreakup.slots||[]).length === 0 ? (
              <div style={{padding:"48px 0",textAlign:"center",color:textMut,fontStyle:"italic"}}>
                No hourly slots configured or no status events for this shift yet.
              </div>
            ) : (
              <div ref={lossWrapRef} style={{flex:1, overflowY:"auto", overflowX:"auto"}}>
                <table ref={lossTblRef} style={{width:"100%",borderCollapse:"collapse",fontSize:12}}>
                  <thead>
                    <tr style={{borderBottom:`2px solid ${border}`}}>
                      <th style={{padding:"8px 8px",textAlign:"left",fontSize:9,fontWeight:800,verticalAlign:"bottom",
                                  letterSpacing:".06em",color:textMut,textTransform:"uppercase",position:"sticky",left:0,background:bgCard,zIndex:1}}>
                        Slot
                      </th>
                      {LOSSES.map(c => (
                        <th key={c.key} style={{padding:"8px 6px",textAlign:"right",fontSize:9,fontWeight:800,lineHeight:1.25,
                                                letterSpacing:".06em",color:c.color,textTransform:"uppercase",verticalAlign:"bottom"}}>
                          {/* a narrow screen wraps "Change Over" / "Speed Loss" onto two lines; the dot stays with the first word */}
                          <span style={{whiteSpace:"nowrap"}}>
                            <span style={{width:6,height:6,borderRadius:2,background:c.color,display:"inline-block",
                                          marginRight:4,verticalAlign:"1px"}}/>
                            {c.label.split(" ")[0]}
                          </span>
                          {c.label.includes(" ") ? " " + c.label.split(" ").slice(1).join(" ") : ""}
                        </th>
                      ))}
                      <th style={{padding:"8px 8px",textAlign:"right",fontSize:9,fontWeight:800,verticalAlign:"bottom",
                                  letterSpacing:".06em",color:textMut,textTransform:"uppercase",whiteSpace:"nowrap"}}>
                        Total
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {lossBreakup.slots.map((s, i) => (
                      <tr key={i} style={{borderBottom:`1px solid ${border}`}}>
                        {/* 2026-05-22 — Removed duplicate small "HH:MM – HH:MM"
                            line below slot_label.  slot_label already encodes
                            the range (e.g. "08:30-09:30") so the second line
                            was visual noise. */}
                        <td style={{padding:"8px 8px",fontWeight:700,color:text,whiteSpace:"nowrap",
                                    position:"sticky",left:0,background:bgCard}}>
                          {s.slot_label}
                        </td>
                        {LOSSES.map(c => {
                          const sec = s[`loss_${c.key}`] || 0;
                          const clickable = sec > 0;
                          return (
                            <td key={c.key}
                                onClick={clickable
                                          ? () => setLossRemarkModal({
                                              date:       lossBreakup.date || new Date().toISOString().slice(0,10),
                                              shift_name: lossBreakup.shift_name || "",
                                              slot_label: s.slot_label,
                                              loss_type:  c.key,
                                              loss_label: c.label,
                                              loss_color: c.color,
                                              loss_secs:  sec,
                                            })
                                          : undefined}
                                title={clickable ? "Click to add/edit remark for this loss" : ""}
                                style={{padding:"8px 6px",textAlign:"right",whiteSpace:"nowrap",
                                         fontFamily:"monospace",
                                         color:sec>0?c.color:textMut,
                                         fontWeight:sec>0?700:400,
                                         cursor: clickable ? "pointer" : "default",
                                         textDecoration: clickable ? "underline dotted" : "none",
                                         textUnderlineOffset: 2}}>
                              {sec>0 ? fmtSec(sec) : "—"}
                            </td>
                          );
                        })}
                        <td style={{padding:"8px 8px",textAlign:"right",whiteSpace:"nowrap",
                                    fontFamily:"monospace",fontWeight:800,
                                    color:s.total_loss>0?STATUS_CLR["BREAKDOWN"]:textMut}}>
                          {s.total_loss>0 ? fmtSec(s.total_loss) : "—"}
                        </td>
                      </tr>
                    ))}
                    {/* Totals row — should match the panel's shift values */}
                    <tr style={{borderTop:`2px solid ${border}`,background:D?"#0a1322":"#f1f5f9"}}>
                      <td style={{padding:"10px 8px",fontWeight:800,color:text,whiteSpace:"nowrap",
                                  position:"sticky",left:0,background:D?"#0a1322":"#f1f5f9"}}>
                        TOTAL
                      </td>
                      {LOSSES.map(c => {
                        const sec = lossBreakup.totals?.[`loss_${c.key}`] || 0;
                        return (
                          <td key={c.key} style={{padding:"10px 6px",textAlign:"right",whiteSpace:"nowrap",
                                                   fontFamily:"monospace",fontWeight:800,
                                                   color:sec>0?c.color:textMut}}>
                            {sec>0 ? fmtSec(sec) : "—"}
                          </td>
                        );
                      })}
                      <td style={{padding:"10px 8px",textAlign:"right",whiteSpace:"nowrap",
                                  fontFamily:"monospace",fontWeight:900,fontSize:13,
                                  color:STATUS_CLR["BREAKDOWN"]}}>
                        {fmtSec(lossBreakup.totals?.total_loss || 0)}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}

          </div>
        </div>
      )}

      {/* ── WELD MONITOR OVERLAY (Recliner) ──────────────────────
          One tile per machine on the line, in machine_seq order, so the
          grid reads like the line itself.  A machine with a weld card in
          mes_weld_master shows its live current (and voltage once a channel
          is wired); the rest are intentionally blank placeholders.
          Read-only view — no writes, no collector/PLC interaction. */}
      {weldOpen && (
        <div onClick={() => setWeldOpen(false)}
             style={{ ...overlayPosStyle, background: "rgba(0,0,0,.72)",
                      zIndex: 4000, display: "flex", alignItems: "center",
                      justifyContent: "center", padding: 18 }}>
          <div onClick={e => e.stopPropagation()}
               style={{ ...card(), width: "min(1500px, 96vw)", maxHeight: "92vh",
                        display: "flex", flexDirection: "column", minHeight: 0 }}>
            <div style={hdr({ padding: "8px 14px" })}>
              <span style={lbl9}>
                Weld Monitor · {line?.line_name || "—"}
              </span>
              <button onClick={() => setWeldOpen(false)}
                      style={{ border: "none", background: "transparent",
                               color: textMut, fontSize: 22, lineHeight: 1,
                               cursor: "pointer", padding: "0 4px" }}>×</button>
            </div>

            <div style={{ padding: "6px 14px", borderBottom: `1px solid ${border}`,
                          fontSize: 10, color: textMut, display: "flex",
                          alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <span>X axis — part count · Current in <b style={{color:"#38bdf8"}}>blue</b>,
                    Voltage in <b style={{color:"#f59e0b"}}>amber</b></span>
              {weldLoading && <span style={{ fontStyle: "italic" }}>loading…</span>}
              {!weldLoading && Object.keys(weldData).length === 0 && (
                <span style={{ fontStyle: "italic" }}>
                  no weld card configured on this line yet
                </span>
              )}
            </div>

            <div style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: 12,
                          display: "grid", gap: 10,
                          gridTemplateColumns: "repeat(auto-fill, minmax(330px, 1fr))" }}>
              {(machines || [])
                .slice()
                .sort((a, b) => (a.machine_seq ?? 999) - (b.machine_seq ?? 999))
                .map(m => (
                  <WeldTile key={m.id}
                            machineName={m.machine_name}
                            payload={weldData[m.machine_name]}
                            chartReady={chartReady && chartLib}
                            D={D} bgDeep={bgDeep} border={border}
                            text={text} textSub={textSub} textMut={textMut} />
                ))}
              {(machines || []).length === 0 && (
                <div style={{ color: textMut, fontSize: 12, padding: 20 }}>
                  No machines configured on this line.
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── PM CHECK OVERLAY ─────────────────────────────────────
          Per-machine PM status straight off the maintenance team's yearly
          plan (maintenance_yearly_pm_shedule), evaluated against today.
          Read-only — the maintenance app owns that table. */}
      {pmOpen && (
        <div onClick={() => setPmOpen(false)}
             style={{ ...overlayPosStyle, background: "rgba(0,0,0,.72)",
                      zIndex: 4000, display: "flex", alignItems: "center",
                      justifyContent: "center", padding: 18 }}>
          <div onClick={e => e.stopPropagation()}
               style={{ ...card(), width: "min(1100px, 96vw)", maxHeight: "92vh",
                        display: "flex", flexDirection: "column", minHeight: 0 }}>
            <div style={hdr({ padding: "8px 14px" })}>
              <span style={lbl9}>
                PM Check · {pmData?.line_name || line?.line_name || "—"}
                {pmData?.financial_year ? ` · FY ${pmData.financial_year}` : ""}
              </span>
              <button onClick={() => setPmOpen(false)}
                      style={{ border: "none", background: "transparent",
                               color: textMut, fontSize: 22, lineHeight: 1,
                               cursor: "pointer", padding: "0 4px" }}>×</button>
            </div>

            <div style={{ padding: "7px 14px", borderBottom: `1px solid ${border}`,
                          fontSize: 11, color: textMut, display: "flex",
                          alignItems: "center", gap: 14, flexWrap: "wrap" }}>
              {pmLoading && <span style={{ fontStyle: "italic" }}>loading…</span>}
              {!pmLoading && pmData && (
                <>
                  <span>As of <b style={{ color: text }}>{pmData.as_of}</b>
                        {" · "}week <b style={{ color: text }}>{pmData.current_week?.label}</b></span>
                  <span style={{ color: "#ef4444", fontWeight: 800 }}>
                    OVERDUE {pmData.counts?.overdue ?? 0}</span>
                  <span style={{ color: "#f59e0b", fontWeight: 800 }}>
                    DUE {pmData.counts?.due ?? 0}</span>
                  <span style={{ color: "#22c55e", fontWeight: 800 }}>
                    OK {pmData.counts?.ok ?? 0}</span>
                  {(pmData.counts?.no_plan ?? 0) > 0 && (
                    <span style={{ fontWeight: 800 }}>NO PLAN {pmData.counts.no_plan}</span>
                  )}
                </>
              )}
              {!pmLoading && !pmData && (
                <span style={{ fontStyle: "italic" }}>PM plan not available for this line.</span>
              )}
            </div>

            <div style={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ background: bgDeep, position: "sticky", top: 0, zIndex: 1 }}>
                    {["Machine", "Freq", "Status", "Next PM", "Plan (this FY)"].map(h => (
                      <th key={h} style={{ padding: "7px 12px", textAlign: "left",
                                           color: textSub, fontWeight: 800, fontSize: 10,
                                           letterSpacing: ".07em", textTransform: "uppercase",
                                           borderBottom: `1px solid ${border}` }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(pmData?.machines || []).map(m => {
                    const clr = m.status === "OVERDUE" ? "#ef4444"
                              : m.status === "DUE"     ? "#f59e0b"
                              : m.status === "OK"      ? "#22c55e" : textMut;
                    return (
                      <tr key={m.machine_id} style={{ borderBottom: `1px solid ${border}` }}>
                        <td style={{ padding: "7px 12px", color: text, fontWeight: 700 }}>
                          {m.machine_name}
                          {m.machine_code && (
                            <span style={{ marginLeft: 8, fontSize: 9, color: textMut,
                                           fontFamily: "monospace" }}>{m.machine_code}</span>
                          )}
                        </td>
                        <td style={{ padding: "7px 12px", color: textSub,
                                     fontFamily: "monospace" }}>{m.frequency || "—"}</td>
                        <td style={{ padding: "7px 12px" }}>
                          <span style={{ color: clr, fontWeight: 900, fontSize: 11,
                                         letterSpacing: ".04em" }}>
                            {m.status}
                            {m.status === "OVERDUE" && m.overdue?.length > 1
                              ? ` ×${m.overdue.length}` : ""}
                          </span>
                          {m.status === "OVERDUE" && m.overdue?.length > 0 && (
                            <span style={{ marginLeft: 7, fontSize: 10, color: textMut }}>
                              since {m.overdue[0].label}
                            </span>
                          )}
                        </td>
                        <td style={{ padding: "7px 12px", color: textSub,
                                     fontFamily: "monospace", whiteSpace: "nowrap" }}>
                          {m.next ? `${m.next.label} · ${m.next.date}` : "—"}
                        </td>
                        <td style={{ padding: "7px 12px", color: textMut, fontSize: 10 }}>
                          {(m.plan || []).length
                            ? m.plan.map(p => (
                                <span key={p.week}
                                      style={{ marginRight: 6, padding: "1px 6px",
                                               borderRadius: 99,
                                               border: `1px solid ${border}`,
                                               color: p.done ? "#22c55e" : textMut }}>
                                  {p.label}{p.done ? " ✓" : ""}
                                </span>
                              ))
                            : "—"}
                        </td>
                      </tr>
                    );
                  })}
                  {!pmLoading && (pmData?.machines || []).length === 0 && (
                    <tr><td colSpan={5} style={{ padding: 20, color: textMut, fontSize: 12 }}>
                      No machines found for this line.
                    </td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* ── POKA-YOKE HOURLY BREAKDOWN MODAL ─────────────────────
          Mirror of the Loss modal — same overlay pattern, same
          slot-rows table.  Cells show every PY failure logged in
          that slot's window today.  No failures = "✓ All set".
          Backdrop / × button closes. */}
      {pyModalOpen && (() => {
        // ── Server already builds episodes scoped to today's shift ──
        // /bypass-episodes returns { episodes, by_slot, slot_summary,
        //   shift_start, shift_end, merge_gap_sec }.
        // Server-side merge consolidates fragments < merge_gap_sec apart
        // (default 60 s) so collector polling noise doesn't paint a
        // 1-min real bypass as 10 tiny rows.
        const todayStr     = pyEvents?.date || rt?.record_date || new Date().toISOString().slice(0,10);
        const serverBySlot = pyEvents?.by_slot || {};
        const slotSummary  = pyEvents?.slot_summary || {};

        // Group events by hourly slot + classify slot relative to NOW
        // so future slots don't masquerade as "✓ All set" (operator
        // feedback 2026-05-16: a 14:05-15:05 row showing All set at
        // 08:35 makes no sense — slot hasn't even started).
        //
        // 2026-05-16 (afternoon) — Operator hit a contradiction: the
        // POKA card on the dashboard showed "⚠ 3 FAILED" but every
        // slot in this modal said "✓ All set".  Root cause: the card
        // reads `pokaStatus` (live `/poka-yoke/live/{lineId}` state
        // — bypassed events in last 8 h) while the modal reads from
        // `pyEvents.events` (historical events log filtered by today's
        // shift window).  When backend filtering differs even slightly
        // (rule_type quirks, timezone, ack flag), the two diverge.
        // Fix: ALSO fold live `pokaStatus` bypasses into the slot they
        // started in (using `last_bypass_at`) so the modal is always
        // consistent with the card.
        const slotsWithEvents = allSlots.map(s => {
          const ssMin     = toMin(s.start_time);
          const seMin     = toMin(s.end_time);
          const slotWraps = seMin <= ssMin;
          const ssRel = ssMin >= sStart ? ssMin - sStart : ssMin + 1440 - sStart;
          const seRel = ssRel + (slotWraps ? seMin + 1440 - ssMin : seMin - ssMin);
          const isFuture  = sElapsed <  ssRel;
          const isCurrent = sElapsed >= ssRel && sElapsed < seRel;

          // Server-built episodes (real py_name + start/end + slot already
          // attributed by /bypass-episodes endpoint).
          const episodes = (serverBySlot[s.slot_label] || []).map(ep => ({
            ...ep,
            key: `${ep.py_no}_${ep.start_at}`,
          }));

          // Fold in LIVE bypassed PYs from `pokaStatus` for the CURRENT
          // slot — these may not be in the server response yet if the
          // collector hasn't flushed to DB.  Skip ones already open in
          // the server episode list.
          if (isCurrent) {
            (pokaStatus || []).forEach(p => {
              if (!p.is_bypassed) return;
              const py_no = p.poka_yoke_no || p.py_no || p.id;
              const alreadyOpen = episodes.some(
                ep => ep.py_no === py_no && ep.end_at == null
              );
              if (alreadyOpen) return;
              const startIso = p.last_bypass_at
                              || p.bypassed_at
                              || new Date().toISOString();
              const ctxName = p.bypass_context?.py_name;
              const py_name = ctxName
                           || p.poka_yoke_name
                           || p.py_name
                           || p.description
                           || py_no
                           || "Unknown PY";
              episodes.push({
                key:       `live_${py_no}`,
                py_no,
                py_name,
                alert:     "CRITICAL",
                start_at:  startIso,
                end_at:    null,
                hit_count: 1,
                live:      true,
                slot:      s.slot_label,
              });
            });
          }

          episodes.sort((a, b) => new Date(a.start_at) - new Date(b.start_at));

          return {
            slot:       s,
            episodes,
            distinctPy: new Set(episodes.map(e => e.py_no)).size,
            total:      episodes.length,
            phase:      isFuture ? "future" : isCurrent ? "current" : "past",
          };
        });

        const shiftFailTotal = slotsWithEvents.reduce((acc,s) => acc + s.total, 0);

        return (
          <div
            onClick={() => setPyModalOpen(false)}
            style={{
              ...overlayPosStyle, zIndex:9999,
              background:"rgba(0,0,0,.65)", backdropFilter:"blur(3px)",
              display:"flex", alignItems:"center", justifyContent:"center",
              padding:20, animation:"fadeIn .15s ease",
            }}
          >
            <div onClick={e => e.stopPropagation()}
                 style={{
                   background:bgCard, color:text,
                   border:`1px solid ${border}`, borderRadius:14,
                   padding:"18px 22px", width:"100%", maxWidth:1100,
                   maxHeight:"88vh", display:"flex", flexDirection:"column",
                   boxShadow:"0 24px 70px rgba(0,0,0,.6)",
                   fontFamily:"'Barlow',sans-serif",
                 }}>
              <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",marginBottom:14}}>
                <div>
                  <div style={{fontSize:9,color:textMut,fontWeight:800,letterSpacing:".1em",textTransform:"uppercase"}}>
                    Hourly Poka-Yoke Failures
                  </div>
                  <div style={{fontSize:18,fontWeight:800,color:text,fontFamily:"'Barlow Condensed',sans-serif"}}>
                    {line?.line_name} · {rt?.shift_name||"—"} Shift · {todayStr}
                  </div>
                  <div style={{fontSize:11,color:textMut,marginTop:2}}>
                    {shiftFailTotal === 0
                      ? <span style={{color:STATUS_CLR["RUNNING"],fontWeight:700}}>✓ Zero failures this shift</span>
                      : <>Total failure events: <strong style={{color:STATUS_CLR["BREAKDOWN"]}}>{shiftFailTotal}</strong></>}
                  </div>
                </div>
                <button onClick={() => setPyModalOpen(false)}
                        style={{background:"transparent",border:`1px solid ${border}`,
                                color:textSub,fontSize:18,padding:"4px 12px",
                                borderRadius:6,cursor:"pointer",fontWeight:700}}
                        title="Close">
                  ×
                </button>
              </div>

              {pyEventsLoading && !pyEvents ? (
                <div style={{padding:"48px 0",textAlign:"center",color:textMut,fontStyle:"italic"}}>
                  Loading hourly events…
                </div>
              ) : slotsWithEvents.length === 0 ? (
                <div style={{padding:"48px 0",textAlign:"center",color:textMut,fontStyle:"italic"}}>
                  No hourly slots configured for this shift.
                </div>
              ) : (
                <div style={{flex:1, overflowY:"auto", overflowX:"auto"}}>
                  <table style={{width:"100%",borderCollapse:"collapse",fontSize:12}}>
                    <thead>
                      <tr style={{borderBottom:`2px solid ${border}`}}>
                        <th style={{padding:"8px 12px",textAlign:"left",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",
                                    position:"sticky",left:0,background:bgCard,zIndex:1,width:160}}>
                          Slot
                        </th>
                        <th style={{padding:"8px 10px",textAlign:"center",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:80}}>
                          Status
                        </th>
                        <th style={{padding:"8px 10px",textAlign:"left",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:STATUS_CLR["BREAKDOWN"],textTransform:"uppercase"}}>
                          Failed Poka-Yoke (read-only)
                        </th>
                        <th style={{padding:"8px 10px",textAlign:"right",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:140}}
                            title="Total bypass downtime in this slot · longest single episode · ongoing count">
                          Slot Analysis
                        </th>
                        <th style={{padding:"8px 12px",textAlign:"right",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:70}}>
                          Episodes
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {slotsWithEvents.map((s,i) => {
                        const clean    = s.total === 0;
                        const isFuture = s.phase === "future";
                        const isCurrent= s.phase === "current";
                        const rowBg = isFuture
                            ? "transparent"
                            : !clean ? `${STATUS_CLR["BREAKDOWN"]}0a`
                            : isCurrent ? `${STATUS_CLR["RUNNING"]}0d`
                            : "transparent";
                        const labelColor = isFuture ? textMut : text;
                        const opacity    = isFuture ? 0.55 : 1;
                        // Format HH:MM:SS for an ISO timestamp
                        const fmtClock = (iso) => {
                          if (!iso) return "—";
                          const t = new Date(iso);
                          if (isNaN(t.getTime())) return "—";
                          return t.toLocaleTimeString("en-IN",
                            {hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"});
                        };
                        // Duration helper "Xm Ys" or "Hh Mm"
                        const fmtDur = (startIso, endIso) => {
                          const start = startIso ? new Date(startIso) : null;
                          const end   = endIso   ? new Date(endIso)   : new Date();
                          if (!start || isNaN(start.getTime())) return "—";
                          const sec = Math.max(0, Math.floor((end - start) / 1000));
                          const h = Math.floor(sec/3600);
                          const m = Math.floor((sec%3600)/60);
                          const sc = sec % 60;
                          if (h > 0) return `${h}h ${m}m`;
                          if (m > 0) return `${m}m ${sc}s`;
                          return `${sc}s`;
                        };
                        return (
                          <tr key={i} style={{borderBottom:`1px solid ${border}`,
                            background: rowBg, opacity, verticalAlign:"top"}}>
                            <td style={{padding:"10px 12px",fontWeight:700,color:labelColor,whiteSpace:"nowrap",
                                        position:"sticky",left:0,background: rowBg === "transparent" ? bgCard : rowBg}}>
                              {s.slot.slot_label}
                              {isCurrent && (
                                <span style={{marginLeft:8,fontSize:9,fontWeight:800,
                                  color:STATUS_CLR["RUNNING"],letterSpacing:".08em"}}>
                                  ● NOW
                                </span>
                              )}
                            </td>
                            <td style={{padding:"10px 10px",textAlign:"center"}}>
                              {isFuture ? (
                                <span style={{fontSize:11,fontWeight:700,color:textMut,fontStyle:"italic"}}>
                                  Not yet
                                </span>
                              ) : clean ? (
                                <span style={{fontSize:11,fontWeight:700,color:STATUS_CLR["RUNNING"]}}>
                                  ✓ {isCurrent ? "All set so far" : "All set"}
                                </span>
                              ) : (
                                <span style={{fontSize:11,fontWeight:800,color:STATUS_CLR["BREAKDOWN"]}}>
                                  ⚠ {s.distinctPy} PY
                                </span>
                              )}
                            </td>
                            <td style={{padding:"10px 10px"}}>
                              {isFuture || clean ? (
                                <span style={{color:textMut,fontStyle:"italic",fontSize:11}}>—</span>
                              ) : (
                                <div style={{display:"flex",flexDirection:"column",gap:4}}>
                                  {s.episodes.map((ep) => {
                                    // SPAN-AWARE view: each episode entry now carries
                                    // slot_segment_from / slot_segment_to which is the
                                    // intersection of the episode with THIS slot's
                                    // window — so a 13:03→ongoing bypass shows in
                                    // 11:30-13:05 as "13:03→13:05 (2m, started here)"
                                    // and ALSO in 14:05-15:05 as
                                    // "14:05→ongoing (since 13:03)".
                                    const segFrom   = ep.slot_segment_from || ep.start_at;
                                    const segTo     = ep.slot_segment_to;
                                    const ongoingNow= ep.ongoing_now || (ep.end_at == null && !ep.ends_here);
                                    const startsHere= ep.starts_here !== false;
                                    const endsHere  = ep.ends_here   === true;
                                    const isOngoing = ep.end_at == null;
                                    const isCritical= ep.alert === "CRITICAL";
                                    const color = ongoingNow || isCritical
                                      ? STATUS_CLR["BREAKDOWN"]
                                      : STATUS_CLR["MATERIAL WAIT"];
                                    const segDur = (() => {
                                      try {
                                        const a = new Date(segFrom);
                                        const b = segTo ? new Date(segTo) : new Date();
                                        const sec = Math.max(0, Math.floor((b - a)/1000));
                                        const m = Math.floor(sec/60);
                                        const sc = sec % 60;
                                        if (m >= 60) {
                                          const h = Math.floor(m/60);
                                          return `${h}h ${m%60}m`;
                                        }
                                        if (m > 0) return `${m}m ${sc}s`;
                                        return `${sc}s`;
                                      } catch { return "—"; }
                                    })();
                                    const stateLabel = ongoingNow ? "ongoing"
                                                      : endsHere   ? fmtClock(ep.end_at)
                                                      : fmtClock(segTo);
                                    return (
                                      <div key={ep.key + "_" + (segFrom || "")}
                                        title={`${ep.py_name}\nThis slot: ${fmtClock(segFrom)} → ${stateLabel} (${segDur})\nFull episode: ${fmtClock(ep.start_at)} → ${isOngoing ? "ongoing" : fmtClock(ep.end_at)}${ep.hit_count > 1 ? `\n${ep.hit_count} raw detections (merged)` : ""}`}
                                        style={{
                                          display:"flex", alignItems:"center", gap:8,
                                          padding:"4px 10px", borderRadius:6,
                                          background: `${color}18`,
                                          border:`1px solid ${color}55`,
                                          fontSize:11, lineHeight:1.3,
                                        }}>
                                        <span style={{fontSize:13}}>{ongoingNow ? "🔴" : "⚠"}</span>
                                        <span style={{fontWeight:800, color, minWidth:140, flexShrink:0}}>
                                          {ep.py_name}
                                        </span>
                                        <span style={{color:textSub, fontFamily:"monospace", fontSize:10.5}}>
                                          {fmtClock(segFrom)}
                                          <span style={{color:textMut, margin:"0 4px"}}>→</span>
                                          {ongoingNow
                                            ? <span style={{color:STATUS_CLR["BREAKDOWN"], fontWeight:800}}>ongoing</span>
                                            : fmtClock(segTo)}
                                        </span>
                                        <span style={{color:textMut, fontSize:10}}>
                                          ({segDur})
                                        </span>
                                        {!startsHere && (
                                          <span style={{color:STATUS_CLR["MATERIAL WAIT"], fontSize:9,
                                            padding:"1px 6px", borderRadius:3,
                                            background:`${STATUS_CLR["MATERIAL WAIT"]}22`,
                                            border:`1px solid ${STATUS_CLR["MATERIAL WAIT"]}44`}}>
                                            since {fmtClock(ep.start_at)}
                                          </span>
                                        )}
                                        {/* Raw detection count (×N) removed per operator
                                            request 2026-05-16 — duration already tells the
                                            story; hit_count was just polling noise. */}
                                      </div>
                                    );
                                  })}
                                </div>
                              )}
                            </td>
                            {/* SLOT ANALYSIS — total bypass downtime + longest episode */}
                            <td style={{padding:"10px 10px", textAlign:"right",
                                        fontFamily:"monospace", fontSize:11}}>
                              {(() => {
                                if (isFuture || clean) {
                                  return <span style={{color:textMut, fontStyle:"italic"}}>—</span>;
                                }
                                const sum = slotSummary[s.slot.slot_label] || {};
                                const totalSec = sum.total_bypass_sec || 0;
                                const longSec  = sum.longest_sec      || 0;
                                const ongoing  = sum.ongoing_count    || 0;
                                const distinct = sum.distinct_py      || 0;
                                const fmtDurShort = (sec) => {
                                  const m = Math.floor(sec/60);
                                  const sc = Math.round(sec % 60);
                                  if (m >= 60) {
                                    const h = Math.floor(m/60);
                                    const mm = m % 60;
                                    return `${h}h ${mm}m`;
                                  }
                                  if (m > 0) return `${m}m ${sc}s`;
                                  return `${sc}s`;
                                };
                                return (
                                  <div style={{display:"flex", flexDirection:"column", gap:2, alignItems:"flex-end"}}>
                                    <div style={{color:STATUS_CLR["BREAKDOWN"], fontWeight:900, fontSize:12}}
                                         title="Total bypass downtime in this slot">
                                      {fmtDurShort(totalSec)}
                                    </div>
                                    <div style={{color:textMut, fontSize:9}}
                                         title="Longest single bypass episode in this slot">
                                      longest {fmtDurShort(longSec)}
                                    </div>
                                    {ongoing > 0 && (
                                      <div style={{color:STATUS_CLR["BREAKDOWN"], fontSize:9, fontWeight:800}}
                                           title="Ongoing bypasses (no PASS recovery yet)">
                                        🔴 {ongoing} ongoing
                                      </div>
                                    )}
                                  </div>
                                );
                              })()}
                            </td>
                            <td style={{padding:"10px 12px",textAlign:"right",
                                        fontFamily:"monospace",fontWeight:800,fontSize:13,
                                        color: isFuture ? textMut
                                             : clean   ? textMut
                                             : STATUS_CLR["BREAKDOWN"]}}>
                              {isFuture ? "—" : clean ? "—" : s.total}
                            </td>
                          </tr>
                        );
                      })}
                      {/* Total row */}
                      <tr style={{borderTop:`2px solid ${border}`,background:D?"#0a1322":"#f1f5f9"}}>
                        <td style={{padding:"10px 12px",fontWeight:800,color:text,whiteSpace:"nowrap",
                                    position:"sticky",left:0,background:D?"#0a1322":"#f1f5f9"}}>
                          TOTAL
                        </td>
                        <td style={{padding:"10px 10px",textAlign:"center"}}/>
                        <td style={{padding:"10px 10px",fontSize:11,color:textMut,fontStyle:"italic"}}>
                          {shiftFailTotal === 0 ? "Zero PY failures this shift" : "Aggregated failures across all slots"}
                        </td>
                        {/* Shift-wide bypass downtime aggregate */}
                        <td style={{padding:"10px 10px",textAlign:"right",
                                    fontFamily:"monospace",fontWeight:900,fontSize:13,
                                    color: STATUS_CLR["BREAKDOWN"]}}>
                          {(() => {
                            const totalSec = Object.values(slotSummary)
                              .reduce((acc, b) => acc + (b.total_bypass_sec || 0), 0);
                            if (totalSec <= 0) return <span style={{color:textMut}}>—</span>;
                            const h = Math.floor(totalSec/3600);
                            const m = Math.floor((totalSec%3600)/60);
                            const sc = Math.round(totalSec % 60);
                            return h > 0 ? `${h}h ${m}m` : m > 0 ? `${m}m ${sc}s` : `${sc}s`;
                          })()}
                        </td>
                        <td style={{padding:"10px 12px",textAlign:"right",
                                    fontFamily:"monospace",fontWeight:900,fontSize:13,
                                    color: shiftFailTotal === 0 ? STATUS_CLR["RUNNING"] : STATUS_CLR["BREAKDOWN"]}}>
                          {shiftFailTotal}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              )}

            </div>
          </div>
        );
      })()}

      {/* ── SENSOR STATUS MODAL — ALL SENSORS for current model ─
          2026-05-13 (v2) — operator updated spec:
            "saare sensors jo uss model mein work krta hai unka
             status dikhe like they are working or not"
          So the modal now shows EVERY sensor configured for the
          currently-running model with a clear green/red status pill.
          Stuck (desensed) rows appear first in red with last-toggle
          time + how long they've been stuck.  Working (sensing) rows
          appear below in green.
          Auto-refreshes every 10 s with the parent's sensor poll. */}
      {sensorModalOpen && (() => {
        const entries = sensorSweep?.entries || [];
        const stuck   = entries.filter(s => (s.status || "").toLowerCase() === "stuck");
        const unknown = entries.filter(s => (s.status || "").toLowerCase() === "unknown");
        const alive   = entries.filter(s => (s.status || "").toLowerCase() === "alive");
        const health  = (sensorSweep?.health || "").toUpperCase();
        const sweptAt = sensorSweep?.swept_at;
        const sweptAtStr = sweptAt
          ? new Date(sweptAt).toLocaleTimeString("en-IN",{hour12:false})
          : "—";
        const nowStr = new Date().toLocaleTimeString("en-IN",{hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"});

        // Format an ISO timestamp into HH:MM:SS + "Xh Ym Zs" duration since then
        const fmtFromTo = (iso) => {
          if (!iso) return null;
          const t = new Date(iso);
          if (isNaN(t.getTime())) return null;
          const nowDt = new Date();
          const diffSec = Math.max(0, Math.floor((nowDt - t) / 1000));
          const time = t.toLocaleTimeString("en-IN",{hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"});
          const h = Math.floor(diffSec/3600);
          const m = Math.floor((diffSec%3600)/60);
          const s = diffSec%60;
          let dur;
          if (h > 0)      dur = `${h}h ${m}m ${s}s`;
          else if (m > 0) dur = `${m}m ${s}s`;
          else            dur = `${s}s`;
          return { time, dur };
        };

        return (
          <div
            onClick={() => setSensorModalOpen(false)}
            style={{
              ...overlayPosStyle, zIndex:9999,
              background:"rgba(0,0,0,.65)", backdropFilter:"blur(3px)",
              display:"flex", alignItems:"center", justifyContent:"center",
              padding:20, animation:"fadeIn .15s ease",
            }}
          >
            <div onClick={e => e.stopPropagation()}
                 style={{
                   background:bgCard, color:text,
                   border:`1px solid ${border}`, borderRadius:14,
                   padding:"18px 22px", width:"100%", maxWidth:1100,
                   maxHeight:"88vh", display:"flex", flexDirection:"column",
                   boxShadow:"0 24px 70px rgba(0,0,0,.6)",
                   fontFamily:"'Barlow',sans-serif",
                 }}>
              <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",marginBottom:14}}>
                <div>
                  <div style={{fontSize:9,color:textMut,fontWeight:800,letterSpacing:".1em",textTransform:"uppercase"}}>
                    Sensor Health — Current Model
                  </div>
                  <div style={{fontSize:18,fontWeight:800,color:text,fontFamily:"'Barlow Condensed',sans-serif"}}>
                    {line?.line_name}
                    {rt?.current_model_name && <span style={{ color:textMut, fontWeight:500 }}> · {rt.current_model_name}</span>}
                    {" · "}{entries.length} sensor{entries.length!==1?'s':''}
                  </div>
                  <div style={{fontSize:11,color:textMut,marginTop:2}}>
                    {entries.length === 0 ? (
                      <span style={{fontStyle:"italic"}}>
                        No Poka-Yokes are configured for the running model. Add one in Maintenance Panel → Poka Yoke.
                      </span>
                    ) : (
                      <span style={{display:"inline-flex", gap:14, flexWrap:"wrap"}}>
                        {alive.length > 0 && (
                          <span><strong style={{color:STATUS_CLR["RUNNING"]}}>✓ {alive.length}</strong> alive</span>
                        )}
                        {stuck.length > 0 && (
                          <span><strong style={{color:STATUS_CLR["BREAKDOWN"]}}>⚠ {stuck.length}</strong> stuck</span>
                        )}
                        {unknown.length > 0 && (
                          <span><strong style={{color:STATUS_CLR["MATERIAL_WAIT"]}}>⏳ {unknown.length}</strong> waiting</span>
                        )}
                        {" — "}
                        <span style={{fontWeight:800,
                                       color: health === "OK"       ? STATUS_CLR["RUNNING"]
                                            : health === "CRITICAL" ? STATUS_CLR["BREAKDOWN"]
                                            : health === "WARNING"  ? STATUS_CLR["MATERIAL_WAIT"]
                                            :                          textMut}}>
                          {health === "OK"       ? "Health OK"
                          : health === "CRITICAL" ? "Health Critical"
                          : health === "WARNING"  ? "Collector warming up"
                          :                          "—"}
                        </span>
                      </span>
                    )}
                  </div>
                  <div style={{fontSize:10,color:textMut,marginTop:1,fontFamily:"monospace"}}>
                    Last snapshot: {sweptAtStr}
                  </div>
                </div>
                <button onClick={() => setSensorModalOpen(false)}
                        style={{background:"transparent",border:`1px solid ${border}`,
                                color:textSub,fontSize:18,padding:"4px 12px",
                                borderRadius:6,cursor:"pointer",fontWeight:700}}
                        title="Close">
                  ×
                </button>
              </div>

              {/* Body — full list of every configured sensor with
                  status pill.  Stuck rows first (red bg), then working
                  rows (default bg) — operator can scan top-to-bottom
                  and act on the red ones first. */}
              {entries.length === 0 ? (
                <div style={{padding:"56px 0",textAlign:"center",color:textMut,fontStyle:"italic"}}>
                  Waiting for sensor sweep from collector…
                  <div style={{fontSize:11,marginTop:8,opacity:.7}}>
                    If this persists for more than ~30 s, restart the MES-Collector cmd window.
                  </div>
                </div>
              ) : (
                <div style={{flex:1, overflowY:"auto", overflowX:"auto"}}>
                  <table style={{width:"100%",borderCollapse:"collapse",fontSize:12}}>
                    <thead>
                      <tr style={{borderBottom:`2px solid ${border}`}}>
                        <th style={{padding:"8px 12px",textAlign:"center",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:115}}>
                          Status
                        </th>
                        <th style={{padding:"8px 12px",textAlign:"left",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:80}}>
                          Bit
                        </th>
                        <th style={{padding:"8px 10px",textAlign:"left",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase"}}>
                          Poka-Yoke
                        </th>
                        <th style={{padding:"8px 10px",textAlign:"center",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:70}}>
                          Value
                        </th>
                        <th style={{padding:"8px 10px",textAlign:"left",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:175}}>
                          Last Toggle
                        </th>
                        <th style={{padding:"8px 12px",textAlign:"right",fontSize:9,fontWeight:800,
                                    letterSpacing:".08em",color:textMut,textTransform:"uppercase",width:110}}>
                          Stuck For
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {/* Stuck first (red), then unknown (amber), then alive (green) */}
                      {[...stuck, ...unknown, ...alive].map((s, i) => {
                        const st = (s.status || "").toLowerCase();
                        const isStuck   = st === "stuck";
                        const isUnknown = st === "unknown";
                        const ft = fmtFromTo(s.last_toggle_at);
                        const accent = isStuck   ? STATUS_CLR["BREAKDOWN"]
                                     : isUnknown ? STATUS_CLR["MATERIAL_WAIT"]
                                     :             STATUS_CLR["RUNNING"];
                        const rowBg  = isStuck ? `${STATUS_CLR["BREAKDOWN"]}0a`
                                     : isUnknown ? `${STATUS_CLR["MATERIAL_WAIT"]}08`
                                     :             "transparent";
                        const pillLabel = isStuck   ? "⚠ Not working"
                                        : isUnknown ? "⏳ Waiting"
                                        :             "✓ Working";
                        return (
                          <tr key={`${s.bit}-${i}`} style={{
                            borderBottom:`1px solid ${border}`,
                            background: rowBg,
                          }}>
                            <td style={{padding:"10px 12px",textAlign:"center"}}>
                              <span style={{
                                display:"inline-flex",alignItems:"center",gap:6,
                                padding:"4px 12px",borderRadius:99,fontSize:11,fontWeight:800,
                                background: `${accent}22`, color: accent,
                                border:`1px solid ${accent}55`,
                                textTransform:"uppercase",letterSpacing:".05em",
                              }}>
                                {pillLabel}
                              </span>
                            </td>
                            <td style={{padding:"10px 12px",fontWeight:800,fontFamily:"monospace",
                                        color: isStuck ? STATUS_CLR["BREAKDOWN"] : text, fontSize:13}}>
                              {s.bit || "—"}
                            </td>
                            <td style={{padding:"10px 10px",fontSize:12,color:text,fontWeight:600}}>
                              {s.poka_yoke_name || s.py_name || s.machine_name || <span style={{color:textMut,fontStyle:"italic"}}>—</span>}
                              {s.py_no && (
                                <span style={{fontSize:9,color:textMut,marginLeft:6,fontFamily:"monospace",
                                  padding:"1px 6px",borderRadius:99,background:bgDeep}}>
                                  {s.py_no}
                                </span>
                              )}
                            </td>
                            <td style={{padding:"10px 10px",textAlign:"center",
                                        fontFamily:"monospace",fontSize:13,fontWeight:900,
                                        color: s.current_value ? STATUS_CLR["RUNNING"] : textMut}}>
                              {s.current_value !== undefined && s.current_value !== null ? String(s.current_value) : "—"}
                            </td>
                            <td style={{padding:"10px 10px",fontFamily:"monospace",fontSize:11,color:textSub}}>
                              {ft ? (
                                <>
                                  <span style={{color: isStuck ? STATUS_CLR["BREAKDOWN"] : text, fontWeight:700}}>
                                    {ft.time}
                                  </span>
                                  {isStuck && <>
                                    <span style={{color:textMut,margin:"0 6px"}}>→</span>
                                    <span style={{color:text,fontWeight:700}}>{nowStr}</span>
                                  </>}
                                </>
                              ) : <span style={{color:textMut,fontStyle:"italic"}}>—</span>}
                            </td>
                            <td style={{padding:"10px 12px",textAlign:"right",
                                        fontFamily:"monospace",fontSize:13,fontWeight:900,
                                        color: isStuck ? STATUS_CLR["BREAKDOWN"] : textMut}}>
                              {isStuck && ft ? ft.dur : "—"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

            </div>
          </div>
        );
      })()}
    </>
  );
}

// ─────────────────────────────────────────────────────────────────
// FsCycleCommentsPanel
// Per-cycle comments panel mounted inside Fullscreen.jsx video modal.
// Mirrors CycleCommentsPanel in WallboardLeft.jsx (same backend, same
// keying by part_code) so notes are consistent across both views.
// ─────────────────────────────────────────────────────────────────
function FsCycleCommentsPanel({ lineId, partCode, machineName, isFallbackKey, isNg, border, text, textSub, textMut, shift }) {
  const [items, setItems]     = useState([]);
  const [draft, setDraft]     = useState("");
  const [loading, setLoading] = useState(false);
  const [posting, setPosting] = useState(false);
  const [error, setError]     = useState("");
  const [savedTick, setSavedTick] = useState(0);
  // 2026-09-15 — Leader attribution: dropdown defaults to the line's
  // shift-assigned leader (set pre-shift by the shift incharge); the operator
  // may override it for THIS comment only. Saved with the comment so reviewers
  // (Comments History) know which line leader the note belongs to.
  const [leaderOpts, setLeaderOpts] = useState([]);
  const [leaderName, setLeaderName] = useState("");
  const token = (typeof window !== "undefined"
                   && sessionStorage.getItem("mes_token")) || "";

  // Load the leader dropdown (default = shift-assigned leader, options = line's leaders)
  useEffect(() => {
    const cDate = (String(partCode).match(/(\d{4}-\d{2}-\d{2})/) || [])[1] || "";
    const qs = new URLSearchParams({ line_id: String(lineId) });
    if (cDate) qs.set("date", cDate);
    if (shift) qs.set("shift", shift);
    fetch(`/api/leaders/for-line?${qs.toString()}`,
          { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(r => r.ok ? r.json() : Promise.reject(`HTTP ${r.status}`))
      .then(d => {
        setLeaderOpts(Array.isArray(d.options) ? d.options : []);
        setLeaderName(d.default || "");   // pre-shift assigned leader
      })
      .catch(() => { setLeaderOpts([]); setLeaderName(""); });
  }, [lineId, partCode, shift, token]);

  useEffect(() => {
    let stopped = false;
    setLoading(true); setError("");
    // Scope the thread to THIS cycle's shift: a cycle number restarts every
    // shift, so A-shift #10 and B-shift #10 of the same day are different
    // cycles and must not share notes (the part_code carries only seq+date).
    const _q = shift ? `?shift=${encodeURIComponent(shift)}` : "";
    fetch(`/api/lines/${lineId}/cycles/${encodeURIComponent(partCode)}/comments${_q}`,
          { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(r => r.ok ? r.json() : Promise.reject(`HTTP ${r.status}`))
      .then(d => { if (!stopped) setItems(Array.isArray(d.comments) ? d.comments : []); })
      .catch(e => { if (!stopped) setError(String(e)); })
      .finally(() => { if (!stopped) setLoading(false); });
    return () => { stopped = true; };
  }, [lineId, partCode, shift, token]);

  const submit = useCallback(async () => {
    const txt = draft.trim();
    if (!txt) return;
    if (!token) { setError("Login required to post comments"); return; }
    setPosting(true); setError("");
    try {
      const r = await fetch(
        `/api/lines/${lineId}/cycles/${encodeURIComponent(partCode)}/comments`,
        {
          method: "POST",
          headers: {
            "Content-Type":  "application/json",
            "Authorization": `Bearer ${token}`,
          },
          // Send the CYCLE's own shift + date (parsed from the part_code
          // `cycle_<seq>_<YYYY-MM-DD>`), not the wall clock — otherwise a note
          // written during B shift about an A-shift cycle gets stamped "B" and
          // surfaces on the wrong cycle.
          body: JSON.stringify({ comment: txt, machine_name: machineName,
                                 leader_name: leaderName || null,
                                 shift: shift || null,
                                 record_date: (String(partCode || "").match(/_(\d{4}-\d{2}-\d{2})$/) || [])[1] || null }),
        }
      );
      if (!r.ok) {
        const msg = await r.text().catch(() => `HTTP ${r.status}`);
        throw new Error(msg.slice(0, 200));
      }
      const row = await r.json();
      setItems(prev => [...prev, {
        id:          row.id,
        comment:     row.comment,
        author:      row.author,
        leader_name: row.leader_name,
        created_at:  row.created_at,
      }]);
      setDraft("");
    } catch (e) {
      setError(e.message || String(e));
    } finally {
      setPosting(false);
    }
  }, [lineId, partCode, draft, token, leaderName, machineName]);

  // 2026-05-27 — NG-aware styling so the panel matches the modal frame
  // colour the operator just opened.  OK cycles keep the default look.
  const panelBg     = isNg ? "rgba(239,68,68,0.06)" : "rgba(255,255,255,0.02)";
  const panelBorder = isNg ? "#ef4444"              : border;
  const titleColor  = isNg ? "#fecaca"              : textSub;
  return (
    <div style={{
      marginTop: 8, padding: 10,
      background: panelBg,
      border: `1px solid ${panelBorder}`, borderRadius: 8,
      fontFamily: "'Barlow',sans-serif",
    }}>
      <div style={{
        fontSize: 11, fontWeight: 700, letterSpacing: ".08em",
        color: titleColor, textTransform: "uppercase", marginBottom: 8,
        display: "flex", justifyContent: "space-between", alignItems: "center",
      }}>
        <span>{isNg ? "⚠ Remarks (Alarm cycle)" : "Remarks"}</span>
        <span style={{ color: textMut, fontSize: 10, fontWeight: 600 }}>
          {isFallbackKey
            ? `cycle #${String(partCode).replace(/^cycle_/, "")}`
            : `part ${partCode}`}
        </span>
      </div>

      {/* Leader attribution — default = the line's shift-assigned leader
          (set pre-shift by the shift incharge); overridable per comment. */}
      <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center",
                    gap: 6, marginBottom: 8 }}>
        <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em",
                       color: textMut, textTransform: "uppercase" }}>Leader</span>
        <select value={leaderName} onChange={e => setLeaderName(e.target.value)}
          title="Line leader this remark is attributed to"
          style={{ padding: "4px 8px", fontSize: 12, background: "#ffffff",
                   color: "#0f172a", border: `1px solid ${border}`, borderRadius: 6,
                   maxWidth: 200 }}>
          <option value="">— select leader —</option>
          {leaderName && !leaderOpts.some(o => o.username === leaderName) && (
            <option value={leaderName}>{leaderName}</option>
          )}
          {leaderOpts.map(o => (
            <option key={o.id} value={o.username}>{o.username}</option>
          ))}
        </select>
      </div>

      {loading ? (
        <div style={{ color: textMut, fontSize: 12, padding: "6px 0" }}>
          Loading…
        </div>
      ) : items.length === 0 ? (
        <div style={{ color: textMut, fontSize: 12, fontStyle: "italic",
                       padding: "6px 0" }}>
          No remarks yet for this cycle.
        </div>
      ) : (
        <div style={{ maxHeight: 160, overflowY: "auto", marginBottom: 8 }}>
          {items.map(c => (
            <div key={c.id} style={{
              padding: "6px 0",
              borderTop: `1px dashed ${border}`,
            }}>
              <div style={{ fontSize: 11, color: textMut, marginBottom: 2 }}>
                <span style={{ color: "#60a5fa", fontWeight: 700 }}>
                  {c.author || "operator"}
                </span>
                <span style={{ margin: "0 6px" }}>·</span>
                {c.created_at ? new Date(c.created_at).toLocaleString("en-GB", {
                  day: "2-digit", month: "short",
                  hour: "2-digit", minute: "2-digit",
                }) : ""}
                {c.leader_name && (
                  <>
                    <span style={{ margin: "0 6px" }}>·</span>
                    <span>Leader: <b style={{ color: "#a5b4fc" }}>{c.leader_name}</b></span>
                  </>
                )}
              </div>
              <div style={{ fontSize: 13, color: text, whiteSpace: "pre-wrap",
                             wordBreak: "break-word" }}>
                {c.comment}
              </div>
            </div>
          ))}
        </div>
      )}

      <div style={{ display: "flex", gap: 6 }}>
        <textarea
          value={draft}
          onChange={e => setDraft(e.target.value)}
          placeholder={isNg ? "Why did this part raise an Alarm? Describe the defect, root cause, action taken…" : "Add a remark about this cycle…"}
          rows={2}
          maxLength={2000}
          style={{
            flex: 1, padding: "6px 8px", fontSize: 13,
            // 2026-05-27 — White textarea + dark text so operator typed
            // content is high-contrast against panel background (matches
            // wallboard side).  Save button below explicitly says SAVE.
            background: "#ffffff",
            color: "#0f172a",
            border: `1px solid ${isNg ? "#ef4444" : border}`,
            borderRadius: 6, resize: "vertical",
            fontFamily: "'Barlow',sans-serif",
          }}
          onKeyDown={e => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
              e.preventDefault();
              submit().then(() => setSavedTick(t => t + 1));
            }
          }}
        />
        <button
          onClick={() => submit().then(() => setSavedTick(t => t + 1))}
          disabled={posting || !draft.trim()}
          style={{
            padding: "0 18px", fontSize: 12, fontWeight: 800,
            background: (posting || !draft.trim())
              ? "rgba(96,165,250,.3)"
              : (isNg ? "#ef4444" : "#16a34a"),
            color: "#fff", border: "none", borderRadius: 6,
            cursor: (posting || !draft.trim()) ? "not-allowed" : "pointer",
            letterSpacing: ".08em",
            minWidth: 78,
          }}>
          {posting ? "Saving…" : "SAVE"}
        </button>
      </div>
      {savedTick > 0 && !posting && !error && (
        <div style={{ marginTop: 6, fontSize: 11, color: "#16a34a", fontWeight: 700 }}>
          ✓ Saved
        </div>
      )}
      {error && (
        <div style={{ marginTop: 6, fontSize: 11, color: "#ef4444" }}>
          {error}
        </div>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────
// FsNgDetailsPanel
// Two-section NG panel inside the video modal:
//   (A) Machine reason — auto-derived from cycle CT vs ideal + any
//       sub-machine bit traces.  Read-only.
//   (B) Leader remark — line leader writes the exact physical reason
//       after inspection.  Editable, UPSERT-style (one remark per
//       part_code, old remarks preserved in audit_trail).
// Keyed by (lineId, partCode) so the same NG entry is reachable
// whether the user navigates by chart click, NG arrow, or part-code
// search later.
// ─────────────────────────────────────────────────────────────────
function FsNgDetailsPanel({ lineId, partCode, border, text, textSub, textMut, bgDeep }) {
  const [data, setData]       = useState(null);
  const [draft, setDraft]     = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving]   = useState(false);
  const [error, setError]     = useState("");
  const [savedAt, setSavedAt] = useState(null);
  const token = (typeof window !== "undefined"
                   && sessionStorage.getItem("mes_token")) || "";

  const reload = useCallback(() => {
    setLoading(true); setError("");
    fetch(`/api/lines/${lineId}/ng-details/${encodeURIComponent(partCode)}`,
          { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(r => r.ok ? r.json() : Promise.reject(`HTTP ${r.status}`))
      .then(d => {
        setData(d);
        setDraft(d?.leader?.leader_remark || "");
      })
      .catch(e => setError(String(e)))
      .finally(() => setLoading(false));
  }, [lineId, partCode, token]);

  useEffect(() => { reload(); }, [reload]);

  const save = useCallback(async () => {
    const txt = draft.trim();
    if (!txt) return;
    if (!token) { setError("Login required to save remark"); return; }
    setSaving(true); setError("");
    try {
      const r = await fetch(
        `/api/lines/${lineId}/ng-details/${encodeURIComponent(partCode)}`,
        {
          method: "POST",
          headers: {
            "Content-Type":  "application/json",
            "Authorization": `Bearer ${token}`,
          },
          body: JSON.stringify({ leader_remark: txt }),
        }
      );
      if (!r.ok) {
        const msg = await r.text().catch(() => `HTTP ${r.status}`);
        throw new Error(msg.slice(0, 200));
      }
      const row = await r.json();
      setData(prev => ({
        ...(prev || {}),
        leader: {
          leader_remark: row.leader_remark,
          entered_by:    row.entered_by,
          audit_trail:   row.audit_trail || [],
          created_at:    row.created_at,
          updated_at:    row.updated_at,
        },
      }));
      setSavedAt(new Date().toLocaleTimeString("en-GB"));
    } catch (e) {
      setError(e.message || String(e));
    } finally {
      setSaving(false);
    }
  }, [lineId, partCode, draft, token]);

  const mr  = data?.machine_reason || {};
  const ldr = data?.leader || {};
  const trail = Array.isArray(ldr.audit_trail) ? ldr.audit_trail : [];

  return (
    <div style={{
      marginTop: 8, padding: 10,
      background: "linear-gradient(180deg, rgba(239,68,68,0.08), rgba(239,68,68,0.02))",
      border: "1px solid rgba(239,68,68,0.4)", borderRadius: 8,
      fontFamily: "'Barlow',sans-serif",
    }}>
      <div style={{
        fontSize: 11, fontWeight: 800, letterSpacing: ".08em",
        color: "#ef4444", textTransform: "uppercase", marginBottom: 10,
        display: "flex", justifyContent: "space-between", alignItems: "center",
      }}>
        <span>⚠ Alarm Part — Details</span>
        <span style={{ color: textMut, fontSize: 10, fontWeight: 600 }}>
          part {partCode}
        </span>
      </div>

      {loading ? (
        <div style={{ color: textMut, fontSize: 12, padding: "6px 0" }}>Loading Alarm details…</div>
      ) : (
        <>
          {/* 2026-05-24 — "Machine-detected reason" section removed.
              Operator: "ye tujhe kisne btya ki ye part itne ct se upr
              gya to ng h, khud se kuch bhi bna rha h kya tu".  Auto-
              guess based on CT vs ideal is meaningless — slow cycle
              isn't always NG.  Only L109 + operator remarks define NG. */}

          {/* ───── Line leader remark (manual, editable) ───── */}
          <div>
            <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em",
                           color: textSub, marginBottom: 4, textTransform: "uppercase",
                           display: "flex", justifyContent: "space-between" }}>
              <span>② Line leader's exact reason</span>
              {ldr.updated_at && (
                <span style={{ color: textMut, fontSize: 10, fontWeight: 600 }}>
                  by <span style={{ color: "#60a5fa" }}>{ldr.entered_by || "—"}</span>
                  · {new Date(ldr.updated_at).toLocaleString("en-GB", {
                      day: "2-digit", month: "short",
                      hour: "2-digit", minute: "2-digit",
                  })}
                </span>
              )}
            </div>
            <div style={{ display: "flex", gap: 6 }}>
              <textarea
                value={draft}
                onChange={e => setDraft(e.target.value)}
                placeholder="Write the exact physical reason (e.g., 'lock bar misalignment caused by jig wear', 'operator missed bolt torque', etc.)"
                rows={3}
                maxLength={2000}
                style={{
                  flex: 1, padding: "6px 8px", fontSize: 13,
                  background: "rgba(255,255,255,0.04)",
                  color: text, border: `1px solid ${border}`,
                  borderRadius: 6, resize: "vertical",
                  fontFamily: "'Barlow',sans-serif",
                }}
                onKeyDown={e => {
                  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                    e.preventDefault();
                    save();
                  }
                }}
              />
              <button
                onClick={save}
                disabled={saving || !draft.trim() || draft === (ldr.leader_remark || "")}
                style={{
                  padding: "0 14px", fontSize: 12, fontWeight: 700,
                  background: (saving || !draft.trim() || draft === (ldr.leader_remark || ""))
                                ? "rgba(239,68,68,.3)" : "#ef4444",
                  color: "#fff", border: "none", borderRadius: 6,
                  cursor: (saving || !draft.trim() || draft === (ldr.leader_remark || ""))
                              ? "not-allowed" : "pointer",
                  letterSpacing: ".04em",
                }}>
                {saving ? "…" : "SAVE"}
              </button>
            </div>
            {savedAt && (
              <div style={{ marginTop: 4, fontSize: 10, color: "#22c55e" }}>
                Saved at {savedAt}
              </div>
            )}
            {/* Edit history */}
            {trail.length > 0 && (
              <details style={{ marginTop: 8 }}>
                <summary style={{
                  cursor: "pointer", fontSize: 10, color: textMut,
                  fontWeight: 700, letterSpacing: ".04em",
                }}>
                  Previous remarks ({trail.length})
                </summary>
                <div style={{ marginTop: 6, maxHeight: 120, overflowY: "auto" }}>
                  {trail.map((t, i) => (
                    <div key={i} style={{
                      fontSize: 11, padding: "4px 0",
                      borderTop: `1px dashed ${border}`, color: textSub,
                    }}>
                      <div style={{ fontSize: 10, color: textMut }}>
                        {t.entered_by || "—"} · replaced {t.replaced_at
                          ? new Date(t.replaced_at).toLocaleString("en-GB", {
                              day: "2-digit", month: "short",
                              hour: "2-digit", minute: "2-digit"})
                          : ""}
                      </div>
                      <div style={{ whiteSpace: "pre-wrap", color: text }}>{t.remark}</div>
                    </div>
                  ))}
                </div>
              </details>
            )}
          </div>
        </>
      )}

      {error && (
        <div style={{ marginTop: 8, fontSize: 11, color: "#ef4444" }}>
          {error}
        </div>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────
// FsNgProcessRemarksPanel (2026-05-24)
// One remark input per process/machine on this line for the current
// NG part.  Each remark saves to mes_ng_process_remarks (UPSERT by
// (part_code, machine_id)).  Quality dashboard pulls the summary.
// ─────────────────────────────────────────────────────────────────
function FsNgProcessRemarksPanel({ lineId, partCode, border, text, textSub, textMut, bgDeep }) {
  const [data,    setData]    = useState(null);  // { machines:[], remarks:[] }
  const [drafts,  setDrafts]  = useState({});    // machine_id -> text
  const [saving,  setSaving]  = useState({});    // machine_id -> bool
  const [savedAt, setSavedAt] = useState({});    // machine_id -> ts
  const [error,   setError]   = useState("");
  const token = (typeof window !== "undefined"
                   && sessionStorage.getItem("mes_token")) || "";

  const load = useCallback(() => {
    setError("");
    fetch(`/api/lines/${lineId}/ng-process-remarks/${encodeURIComponent(partCode)}`)
      .then(r => r.ok ? r.json() : Promise.reject(r.statusText))
      .then(d => {
        setData(d);
        // pre-populate drafts from existing remarks
        const dr = {};
        (d.remarks || []).forEach(r => { dr[r.machine_id] = r.remark_text; });
        setDrafts(dr);
      })
      .catch(e => setError(String(e)));
  }, [lineId, partCode]);

  useEffect(() => { load(); }, [load]);

  const save = (m) => {
    const txt = (drafts[m.id] || "").trim();
    if (!txt) return;
    setSaving(s => ({ ...s, [m.id]: true }));
    fetch(`/api/lines/${lineId}/ng-process-remarks/${encodeURIComponent(partCode)}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        machine_id:   m.id,
        machine_name: m.machine_name,
        remark_text:  txt,
      }),
    })
      .then(r => r.ok ? r.json() : Promise.reject(r.statusText))
      .then(() => { setSavedAt(s => ({ ...s, [m.id]: Date.now() })); load(); })
      .catch(e => setError(String(e)))
      .finally(() => setSaving(s => ({ ...s, [m.id]: false })));
  };

  if (!data) {
    return (
      <div style={{
        marginTop: 10, padding: 10, background: bgDeep,
        border: `1px solid ${border}`, borderRadius: 8,
        color: textMut, fontSize: 11,
      }}>Loading process remarks…</div>
    );
  }

  const machines = data.machines || [];
  const existingByMid = Object.fromEntries(
    (data.remarks || []).map(r => [r.machine_id, r]));

  return (
    <div style={{
      marginTop: 10, padding: 12, background: bgDeep,
      border: `1px solid ${border}`, borderRadius: 8,
    }}>
      <div style={{
        display: "flex", justifyContent: "space-between", alignItems: "center",
        marginBottom: 8, fontSize: 11, fontWeight: 800,
        color: "#f87171", letterSpacing: ".08em",
      }}>
        <span>🛠 PROCESS-WISE ALARM REMARKS</span>
        <span style={{ color: textMut, fontWeight: 600 }}>
          PART {partCode}
        </span>
      </div>
      {error && (
        <div style={{ color: "#f87171", fontSize: 11, marginBottom: 6 }}>
          {error}
        </div>
      )}
      <div style={{ display: "grid", gap: 6 }}>
        {machines.map(m => {
          const ex = existingByMid[m.id];
          const saved = savedAt[m.id];
          return (
            <div key={m.id} style={{
              display: "grid",
              gridTemplateColumns: "160px 1fr auto",
              gap: 8, alignItems: "start",
              padding: "6px 0", borderTop: `1px dashed ${border}`,
            }}>
              <div>
                <div style={{ fontSize: 12, fontWeight: 800, color: text }}>
                  {m.is_main ? "★ " : ""}{m.machine_name}
                </div>
                {ex && (
                  <div style={{ fontSize: 9, color: textMut, marginTop: 2 }}>
                    last: {ex.updated_at
                      ? new Date(ex.updated_at).toLocaleString("en-IN")
                      : "—"}
                  </div>
                )}
              </div>
              <textarea
                value={drafts[m.id] || ""}
                onChange={e => setDrafts(d => ({ ...d, [m.id]: e.target.value }))}
                placeholder={`Remark for ${m.machine_name}…`}
                rows={2}
                style={{
                  width: "100%", boxSizing: "border-box",
                  padding: 6, borderRadius: 6,
                  border: `1px solid ${border}`,
                  background: "transparent", color: text,
                  fontSize: 12, resize: "vertical",
                  fontFamily: "inherit",
                }}
              />
              <button
                onClick={() => save(m)}
                disabled={!!saving[m.id] || !(drafts[m.id] || "").trim()}
                style={{
                  padding: "6px 12px", borderRadius: 6,
                  border: "none", cursor: "pointer",
                  background: saving[m.id] ? "#6b7280"
                              : saved && (Date.now() - saved < 2500) ? "#16a34a"
                              : "#b91c1c",
                  color: "#fff", fontSize: 11, fontWeight: 800,
                  minWidth: 64,
                }}
              >
                {saving[m.id] ? "..." :
                 saved && (Date.now() - saved < 2500) ? "✓ saved" : "SAVE"}
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────
// NgListModal
// Opens when operator clicks the NG count cell in the slot table.
// Renders a table of every NG part in that slot with 4 columns:
//   Part Code | Time | Machine alarm | Leader remark (editable)
// Inline save on each row — no submit-and-reload flow needed.
// ─────────────────────────────────────────────────────────────────
function NgListModal({ lineId, idealCt, date, slotLabel, onClose, onPlayVideo, border, bgDeep, text, textSub, textMut, overlayPosStyle }) {
  const [rows,    setRows]    = useState([]);
  const [loading, setLoading] = useState(true);
  const [error,   setError]   = useState("");
  const [drafts,  setDrafts]  = useState({});     // part_code -> textarea value
  const [saving,  setSaving]  = useState({});     // part_code -> bool
  const token = (typeof window !== "undefined"
                   && sessionStorage.getItem("mes_token")) || "";

  useEffect(() => {
    let stopped = false;
    setLoading(true); setError("");
    const url = `/api/lines/${lineId}/ng-list?date=${encodeURIComponent(date)}&slot_label=${encodeURIComponent(slotLabel)}`;
    fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(r => r.ok ? r.json() : Promise.reject(`HTTP ${r.status}`))
      .then(d => {
        if (stopped) return;
        // 2026-06-18 — register=truth NG list.  The backend /ng-list is now
        // the SINGLE NG filter (keeps every real NG incl. no-barcode scan-fails
        // — the PLC register D102 counts those — and drops only phantom/gap-junk
        // by CT).  So show exactly what it returns; do NOT re-filter on
        // part_code here (that wrongly hid genuine NGs the operator didn't
        // barcode-scan → 5 of 6 NG vanished).  No-barcode rows render labelled.
        const rs = Array.isArray(d.rows) ? d.rows : [];
        setRows(rs);
        const initialDrafts = {};
        rs.forEach(r => {
          const k = String(r.part_code || "").trim();
          if (k && k.toUpperCase() !== "ERROR") initialDrafts[k] = r.leader_remark || "";
        });
        setDrafts(initialDrafts);
      })
      .catch(e => { if (!stopped) setError(String(e)); })
      .finally(() => { if (!stopped) setLoading(false); });
    return () => { stopped = true; };
  }, [lineId, date, slotLabel, token, idealCt]);

  const saveRemark = async (partCode) => {
    const txt = (drafts[partCode] || "").trim();
    if (!txt) return;
    if (!token) { setError("Login required"); return; }
    setSaving(prev => ({ ...prev, [partCode]: true }));
    try {
      const r = await fetch(
        `/api/lines/${lineId}/ng-details/${encodeURIComponent(partCode)}`,
        {
          method: "POST",
          headers: {
            "Content-Type":  "application/json",
            "Authorization": `Bearer ${token}`,
          },
          body: JSON.stringify({ leader_remark: txt }),
        }
      );
      if (!r.ok) {
        const msg = await r.text().catch(() => `HTTP ${r.status}`);
        throw new Error(msg.slice(0, 200));
      }
      const row = await r.json();
      setRows(prev => prev.map(rr =>
        rr.part_code === partCode
          ? { ...rr,
              leader_remark:  row.leader_remark,
              entered_by:     row.entered_by,
              remark_updated: row.updated_at }
          : rr));
    } catch (e) {
      setError(`${partCode}: ${e.message || e}`);
    } finally {
      setSaving(prev => ({ ...prev, [partCode]: false }));
    }
  };

  return (
    <div
      onClick={onClose}
      style={{
        ...overlayPosStyle, zIndex: 9999,
        background: "rgba(0,0,0,.65)", backdropFilter: "blur(3px)",
        display: "flex", alignItems: "center", justifyContent: "center",
        padding: 20, animation: "fadeIn .15s ease",
      }}
    >
      <div onClick={e => e.stopPropagation()}
           style={{
             background: bgDeep, color: text,
             border: `1px solid ${border}`, borderRadius: 10,
             padding: 16, width: "90vw", maxWidth: 1100,
             maxHeight: "85vh", display: "flex", flexDirection: "column",
             fontFamily: "'Barlow',sans-serif",
             boxShadow: "0 20px 60px rgba(0,0,0,.6)",
           }}>
        {/* Header */}
        <div style={{ display: "flex", justifyContent: "space-between",
                       alignItems: "center", marginBottom: 12 }}>
          <div>
            <div style={{ fontSize: 11, color: textMut, fontWeight: 700,
                           letterSpacing: ".08em", textTransform: "uppercase" }}>
              Alarm Parts · {date}
            </div>
            <div style={{ fontSize: 16, fontWeight: 800, color: "#ef4444" }}>
              ⚠ Slot {slotLabel} · {rows.length} Alarm part{rows.length === 1 ? "" : "s"}
            </div>
          </div>
          <button onClick={onClose} style={{
            background: "transparent", border: `1px solid ${border}`,
            color: textSub, padding: "4px 14px", borderRadius: 6,
            fontSize: 16, fontWeight: 700, cursor: "pointer", lineHeight: 1,
          }}>×</button>
        </div>

        {/* Body */}
        <div style={{ flex: 1, overflowY: "auto", minHeight: 0 }}>
          {loading ? (
            <div style={{ padding: 24, textAlign: "center", color: textMut }}>
              Loading Alarm parts…
            </div>
          ) : rows.length === 0 ? (
            <div style={{ padding: 24, textAlign: "center", color: textMut,
                           fontStyle: "italic" }}>
              No Alarm parts recorded in this slot.
            </div>
          ) : (
            <table style={{ width: "100%", borderCollapse: "collapse",
                             fontSize: 12 }}>
              <thead>
                <tr style={{ background: "rgba(239,68,68,0.08)",
                              borderBottom: `2px solid ${border}` }}>
                  <th style={{ padding: "8px 6px", textAlign: "left",
                                fontWeight: 800, fontSize: 10,
                                letterSpacing: ".06em", color: textSub,
                                textTransform: "uppercase" }}>Part Code</th>
                  <th style={{ padding: "8px 6px", textAlign: "left",
                                fontWeight: 800, fontSize: 10, color: textSub,
                                textTransform: "uppercase" }}>Time</th>
                  <th style={{ padding: "8px 6px", textAlign: "center",
                                fontWeight: 800, fontSize: 10, color: textSub,
                                textTransform: "uppercase",
                                width: 60 }}>Video</th>
                  {/* 2026-05-26 — "Machine Alarm" column kept as a
                      placeholder.  Operator will populate it from a
                      future PY-style alarm-name config; auto "CT vs
                      ideal" guess removed because CT has NO relation
                      to NG (a slow cycle is not necessarily NG). */}
                  <th style={{ padding: "8px 6px", textAlign: "left",
                                fontWeight: 800, fontSize: 10, color: textSub,
                                textTransform: "uppercase" }}>Machine Alarm</th>
                  <th style={{ padding: "8px 6px", textAlign: "left",
                                fontWeight: 800, fontSize: 10, color: textSub,
                                textTransform: "uppercase" }}>Line Leader Remark</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, _i) => {
                  const _pc  = String(r.part_code || "").trim();
                  const noPc = !_pc || _pc.toUpperCase() === "ERROR";
                  const dkey = noPc ? `seq:${r.cycle_seq}@${r.ts || _i}` : _pc;
                  const dirty = !noPc && (drafts[dkey] || "") !== (r.leader_remark || "");
                  const sv = !!saving[dkey];
                  return (
                    <tr key={dkey} style={{
                      borderBottom: `1px solid ${border}`,
                      verticalAlign: "top",
                    }}>
                      <td style={{ padding: "8px 6px", fontFamily: "monospace",
                                    fontSize: 11, color: noPc ? "#f59e0b" : "#60a5fa" }}>
                        {noPc ? "⚠ no barcode" : r.part_code}
                        {r.cycle_seq != null && (
                          <div style={{ fontSize: 10, color: textMut, marginTop: 2 }}>
                            #{r.cycle_seq} · {r.ct_value != null ? `${Number(r.ct_value).toFixed(2)}s` : "—"}
                            {noPc && <span style={{ color: "#f59e0b" }}> · scan-fail</span>}
                          </div>
                        )}
                      </td>
                      <td style={{ padding: "8px 6px", fontFamily: "monospace",
                                    fontSize: 11, color: textSub, whiteSpace: "nowrap" }}>
                        {r.ts ? new Date(r.ts).toLocaleTimeString("en-GB") : "—"}
                      </td>
                      <td style={{ padding: "8px 6px", textAlign: "center" }}>
                        <button
                          onClick={() => { if (!noPc && onPlayVideo) onPlayVideo(r); }}
                          disabled={noPc}
                          title={noPc ? "No barcode scanned — no video clip for this Alarm"
                                      : "Open video for this Alarm part"}
                          style={{
                            padding: "4px 8px", fontSize: 14, fontWeight: 700,
                            background: "rgba(96,165,250,0.15)",
                            border: "1px solid rgba(96,165,250,0.5)",
                            color: "#60a5fa", borderRadius: 4,
                            cursor: noPc ? "not-allowed" : "pointer",
                            opacity: noPc ? 0.4 : 1, lineHeight: 1,
                          }}>
                          ▶
                        </button>
                      </td>
                      {/* 2026-05-26 — Machine Alarm cell: empty
                          placeholder until PY-style alarm-name config
                          is wired in.  CT has NO relation to NG so we
                          never auto-fill this from cycle data. */}
                      <td style={{ padding: "8px 6px", fontSize: 11,
                                    color: textMut, lineHeight: 1.4,
                                    fontStyle: "italic" }}>
                        —
                      </td>
                      <td style={{ padding: "8px 6px", minWidth: 280 }}>
                        {noPc ? (
                          <div style={{ fontSize: 11, color: textMut,
                                         fontStyle: "italic", padding: "4px 0" }}>
                            barcode not scanned — log the reason via the cycle comment box
                          </div>
                        ) : (
                        <div style={{ display: "flex", gap: 4 }}>
                          <textarea
                            value={drafts[dkey] || ""}
                            onChange={e => setDrafts(prev => ({
                              ...prev, [dkey]: e.target.value,
                            }))}
                            rows={2}
                            maxLength={2000}
                            placeholder="Type exact reason here…"
                            style={{
                              flex: 1, padding: "4px 6px", fontSize: 12,
                              background: "rgba(255,255,255,0.04)",
                              color: text, border: `1px solid ${border}`,
                              borderRadius: 4, resize: "vertical",
                              fontFamily: "'Barlow',sans-serif",
                            }}
                            onKeyDown={e => {
                              if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                                e.preventDefault();
                                saveRemark(r.part_code);
                              }
                            }}
                          />
                          <button
                            onClick={() => saveRemark(r.part_code)}
                            disabled={!dirty || sv || !(drafts[dkey] || "").trim()}
                            style={{
                              padding: "0 10px", fontSize: 10, fontWeight: 800,
                              background: (!dirty || sv || !(drafts[dkey] || "").trim())
                                            ? "rgba(239,68,68,.3)" : "#ef4444",
                              color: "#fff", border: "none", borderRadius: 4,
                              cursor: (!dirty || sv || !(drafts[dkey] || "").trim())
                                          ? "not-allowed" : "pointer",
                              letterSpacing: ".04em", whiteSpace: "nowrap",
                            }}>
                            {sv ? "…" : "SAVE"}
                          </button>
                        </div>
                        )}
                        {r.entered_by && (
                          <div style={{ fontSize: 9, color: textMut, marginTop: 2 }}>
                            by <span style={{ color: "#60a5fa" }}>{r.entered_by}</span>
                            {r.remark_updated && (
                              <> · {new Date(r.remark_updated).toLocaleString("en-GB", {
                                day: "2-digit", month: "short",
                                hour: "2-digit", minute: "2-digit",
                              })}</>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {error && (
            <div style={{ marginTop: 10, padding: 8, fontSize: 11,
                           color: "#ef4444",
                           background: "rgba(239,68,68,0.1)",
                           border: "1px solid rgba(239,68,68,0.3)",
                           borderRadius: 4 }}>
              {error}
            </div>
          )}
        </div>

        {/* (Loss-remark modal appended at file end after this component) */}
        {/* Footer — Send to Quality button + hint */}
        <div style={{ marginTop: 12, display:"flex",
                       justifyContent:"space-between", alignItems:"center" }}>
          <button
            onClick={async () => {
              if (rows.length === 0) return;
              const proceed = window.confirm(
                `Email ${rows.length} Alarm part${rows.length === 1 ? "" : "s"} `
                + `to Quality team?\n\n`
                + `Top 3 worst-CT videos will be attached.\n`
                + `Slot: ${slotLabel} · Date: ${date}`
              );
              if (!proceed) return;
              try {
                const r = await fetch(
                  `/api/lines/${lineId}/send-ng-mail`,
                  {
                    method: "POST",
                    headers: {
                      "Content-Type":  "application/json",
                      ...(token ? { Authorization: `Bearer ${token}` } : {}),
                    },
                    body: JSON.stringify({
                      date,
                      slot_label:    slotLabel,
                      attach_videos: true,
                    }),
                  }
                );
                if (!r.ok) {
                  const msg = await r.text().catch(() => `HTTP ${r.status}`);
                  throw new Error(msg.slice(0, 300));
                }
                const data = await r.json();
                alert(
                  `Mail sent ✓\n\n`
                  + `To: ${(data.to || []).join(", ")}\n`
                  + `Alarm parts reported: ${data.ng_count}\n`
                  + `Videos attached: ${(data.videos_attached || []).length}\n`
                  + (data.videos_skipped && data.videos_skipped.length
                      ? `Skipped (missing file or size cap): ${data.videos_skipped.length}` : "")
                );
              } catch (e) {
                alert("Mail failed:\n\n" + (e.message || e));
              }
            }}
            disabled={rows.length === 0 || loading}
            style={{
              padding: "6px 14px", fontSize: 12, fontWeight: 800,
              background: rows.length === 0 || loading
                            ? "rgba(34,197,94,.3)" : "#16a34a",
              color: "#fff", border: "none", borderRadius: 6,
              cursor: rows.length === 0 || loading ? "not-allowed" : "pointer",
              letterSpacing: ".04em",
            }}>
            📧 SEND TO QUALITY
          </button>
          <div style={{ fontSize: 10, color: textMut,
                         textAlign: "right", fontStyle: "italic" }}>
            Ctrl/Cmd + Enter to save remark · click outside to close
          </div>
        </div>
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────
// BreakdownCallsModal — 2026-12-10 (operator: "control board me losses dikhata hai, us no par
// click karne par breakdown window with each call and slip generated or not, tabular format,
// full detail").  Every Maintenance / Toolroom andon call of the shift in one table: its window,
// how long it was open, the time the line lost to it, and its breakdown slip — or why there is
// none (Maintenance_DX makes a slip only for a call open >= its Slip Threshold).  Read-only,
// GET /api/andon/shift-calls; refreshed every 30 s while open.
// ─────────────────────────────────────────────────────────────────
function BreakdownCallsModal({ lineId, lineName, date, shift, end, onClose, border, bgDeep, text, textSub, textMut, D, overlayPosStyle }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  const [slipView, setSlipView] = useState(null);
  useEffect(() => {
    if (!lineId || !date || !shift) return;
    let stop = false;
    const qs = new URLSearchParams({ line_id: String(lineId), date, shift, loss_type: "breakdown" });
    if (end) qs.set("end", end);
    const load = () => {
      const t = sessionStorage.getItem("mes_token");
      fetch(`/api/andon/shift-calls?${qs.toString()}`, { headers: t ? { Authorization: `Bearer ${t}` } : {} })
        .then(r => r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)))
        .then(x => { if (!stop) { setD(x); setErr(""); } })
        .catch(e => { if (!stop) setErr(e.message || String(e)); });
    };
    load();
    const iv = setInterval(load, 30000);
    return () => { stop = true; clearInterval(iv); };
  }, [lineId, date, shift, end]);
  const dur = (sec) => {
    const t = Math.max(0, Math.round(sec || 0)), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    return h ? `${h}h ${String(m).padStart(2, "0")}m` : m ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
  };
  const clk = (iso) => (iso ? String(iso).slice(11, 19) : "");
  const dmy = (iso) => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || "")); return m ? `${m[3]}-${m[2]}-${m[1]}` : (iso || ""); };
  const calls = (d && d.calls) || [];
  const sm = (d && d.summary) || {};
  const thr = (d && d.slip_threshold_min) || {};
  const thrTxt = thr.Maintenance != null && thr.Toolroom != null && thr.Maintenance !== thr.Toolroom
    ? `Maintenance ${thr.Maintenance} min, Toolroom ${thr.Toolroom} min` : `${thr.Maintenance ?? 5} min`;
  const GREEN = "#16a34a", AMBER = "#d97706", BLUE = "#2563eb";
  const th = { padding: "7px 8px", textAlign: "left", fontSize: 10, fontWeight: 800, letterSpacing: ".05em",
               textTransform: "uppercase", color: textMut, whiteSpace: "nowrap", position: "sticky", top: 0,
               background: bgDeep, borderBottom: `2px solid ${border}`, zIndex: 1 };
  const td = { padding: "7px 8px", borderBottom: `1px solid ${border}`, verticalAlign: "top", fontSize: 12.5 };
  const chip = (label, val, color) => (
    <div style={{ border: `1px solid ${border}`, borderRadius: 8, padding: "6px 10px", minWidth: 92 }}>
      <div style={{ fontSize: 9.5, fontWeight: 800, letterSpacing: ".06em", textTransform: "uppercase", color: textMut }}>{label}</div>
      <div style={{ fontSize: 16, fontWeight: 800, color: color || text, fontFamily: "'Barlow Condensed',sans-serif" }}>{val}</div>
    </div>
  );
  const slipCell = (c) => {
    const s = c.slip;
    if (c.slip_state === "yes" && s) {
      const sc = s.stage === "COMPLETED" ? GREEN : AMBER;
      return (
        <div style={{ display: "flex", flexDirection: "column", gap: 3, alignItems: "flex-start" }}>
          <span style={{ fontWeight: 800, color: GREEN }}>Yes · Slip #{s.id}</span>
          <span style={{ fontSize: 11, fontWeight: 700, color: sc }}>{s.stage_label}</span>
          <button onClick={() => setSlipView({ src: s.src, id: s.id, stage: s.stage, stage_label: s.stage_label, dept: s.dept })}
                  style={{ padding: "2px 9px", fontSize: 11, fontWeight: 800, cursor: "pointer", background: BLUE,
                           color: "#fff", border: "none", borderRadius: 5 }}>View slip</button>
        </div>
      );
    }
    if (c.slip_state === "open")
      return <span style={{ fontWeight: 700, color: BLUE }}>Call still open — slip at {c.slip_threshold_min} min</span>;
    if (c.slip_state === "missing")
      return <span style={{ fontWeight: 700, color: AMBER }}>No slip found (open {dur(c.full_s)})</span>;
    return (
      <span style={{ fontWeight: 700, color: textSub }}>
        No<span style={{ fontWeight: 500, color: textMut }}> — closed in {dur(c.full_s)} (under {c.slip_threshold_min} min)</span>
      </span>
    );
  };
  const detail = (c) => {
    const s = c.slip;
    const rows = s ? [["Problem", s.problem], ["Observed", s.observed], ["Action", s.action]] : [["Remark", c.remark], ["Action", c.action]];
    const shown = rows.filter(([, v]) => (v || "").trim());
    if (!shown.length) return <span style={{ color: textMut }}>—</span>;
    return shown.map(([k, v]) => (
      <div key={k} style={{ lineHeight: 1.35 }}><span style={{ color: textMut, fontWeight: 700 }}>{k}: </span>{v}</div>
    ));
  };
  return (
    <div onClick={onClose}
         style={{ ...overlayPosStyle, zIndex: 10001, background: "rgba(0,0,0,.7)", backdropFilter: "blur(4px)",
                  display: "flex", alignItems: "center", justifyContent: "center", padding: 16, animation: "fadeIn .15s ease" }}>
      <div onClick={e => e.stopPropagation()}
           style={{ background: bgDeep, color: text, border: `1px solid ${border}`, borderRadius: 12, padding: 16,
                    width: "min(1500px, 98vw)", maxHeight: "90vh", display: "flex", flexDirection: "column",
                    fontFamily: "'Barlow',sans-serif", boxShadow: "0 20px 60px rgba(0,0,0,.6)" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, marginBottom: 10 }}>
          <div>
            <div style={{ fontSize: 10, color: textMut, fontWeight: 800, letterSpacing: ".08em", textTransform: "uppercase" }}>
              Breakdown calls &amp; slips
            </div>
            <div style={{ fontSize: 18, fontWeight: 800, color: STATUS_CLR["BREAKDOWN"], fontFamily: "'Barlow Condensed',sans-serif" }}>
              {lineName || d?.line_name || ""} · {shift} Shift · {dmy(date)}
            </div>
            {d && <div style={{ fontSize: 11, color: textSub, marginTop: 2 }}>Shift window {clk(d.start).slice(0, 5)} – {clk(d.end).slice(0, 5)}</div>}
          </div>
          <button onClick={onClose} title="Close"
                  style={{ background: "transparent", border: `1px solid ${border}`, color: textSub, padding: "4px 12px",
                           borderRadius: 6, fontSize: 18, fontWeight: 700, cursor: "pointer", lineHeight: 1 }}>×</button>
        </div>
        {err && !d && <div style={{ padding: 24, color: "#ef4444" }}>Could not load the calls ({err}).</div>}
        {!d && !err && <div style={{ padding: 32, textAlign: "center", color: textMut, fontStyle: "italic" }}>Loading calls…</div>}
        {d && !d.covered && <div style={{ padding: 24, color: textMut }}>This line has no andon box, so there are no andon calls to list.</div>}
        {d && d.covered && (
          <>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
              {chip("Breakdown calls", sm.calls ?? 0, STATUS_CLR["BREAKDOWN"])}
              {(sm.by_type || []).map(g => chip(g.type, `${g.count} · ${dur(g.lost_s)}`, STATUS_CLR[g.status]))}
              {chip("With slip", sm.with_slip ?? 0, GREEN)}
              {chip("No slip", (sm.calls || 0) - (sm.with_slip || 0), (sm.calls || 0) - (sm.with_slip || 0) ? AMBER : textSub)}
              {chip("Calls open for", dur(sm.open_s))}
              {chip("Line lost", fmtSec(sm.lost_s), STATUS_CLR["BREAKDOWN"])}
            </div>
            <div style={{ fontSize: 11, color: textMut, marginBottom: 8, lineHeight: 1.45 }}>
              A breakdown slip is made only when a call stays open for {thrTxt} or more (Maintenance Slip Threshold).
              Line lost = the time the line made no parts while the call was open (breaks excluded; overlapping calls counted once). It adds up to the Breakdown figure.
            </div>
            {calls.length === 0 ? (
              <div style={{ padding: 24, textAlign: "center", color: textMut }}>No breakdown call in this shift.</div>
            ) : (
              <div style={{ flex: 1, minHeight: 0, overflow: "auto", border: `1px solid ${border}`, borderRadius: 8 }}>
                <table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead>
                    <tr>
                      {["#", "Hour", "Call window", "Open for", "Line lost", "Department", "Machine", "Fault",
                        "Breakdown slip", "Problem / remark / action", "Attended by"].map(h => (
                        <th key={h} style={{ ...th, ...(h === "Open for" || h === "Line lost" ? { textAlign: "right" } : {}) }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {calls.map((c, i) => {
                      const col = STATUS_CLR[c.status] || "#94a3b8";
                      return (
                        <tr key={`${c.type}|${c.machine}|${c.start}`}>
                          <td style={{ ...td, fontWeight: 800 }}>{i + 1}</td>
                          <td style={{ ...td, whiteSpace: "nowrap" }}>{c.start_slot || "—"}</td>
                          <td style={{ ...td, fontFamily: "monospace", whiteSpace: "nowrap" }}>
                            {clk(c.start)} – {c.ongoing ? <span style={{ color: BLUE, fontWeight: 800 }}>open</span> : clk(c.end)}
                          </td>
                          <td style={{ ...td, textAlign: "right", fontFamily: "monospace", whiteSpace: "nowrap" }}>{dur(c.full_s)}</td>
                          <td style={{ ...td, textAlign: "right", fontFamily: "monospace", whiteSpace: "nowrap", fontWeight: 800,
                                       color: c.lost_s > 0 ? STATUS_CLR["BREAKDOWN"] : textMut }}>{dur(c.lost_s)}</td>
                          <td style={{ ...td, whiteSpace: "nowrap" }}>
                            <span style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, background: col, marginRight: 6 }} />
                            <b style={{ color: col }}>{c.type}</b>
                          </td>
                          <td style={{ ...td, whiteSpace: "nowrap" }}>
                            {c.machine || "—"}
                            {c.slip && c.slip.machine_no && c.slip.machine_no !== c.machine &&
                              <div style={{ fontSize: 11, color: textMut }}>slip: {c.slip.machine_no}</div>}
                          </td>
                          <td style={{ ...td, color: c.fault ? text : textMut }}>{c.fault || "—"}</td>
                          <td style={{ ...td, minWidth: 170 }}>{slipCell(c)}</td>
                          <td style={{ ...td, minWidth: 220, maxWidth: 380 }}>{detail(c)}</td>
                          <td style={{ ...td, whiteSpace: "nowrap" }}>{(c.slip && c.slip.attended_by) || c.attended_by || <span style={{ color: textMut }}>—</span>}</td>
                        </tr>
                      );
                    })}
                    <tr style={{ background: D ? "#0a1322" : "#f1f5f9" }}>
                      <td style={{ ...td, fontWeight: 800 }} colSpan={3}>TOTAL · {calls.length} call{calls.length === 1 ? "" : "s"}</td>
                      <td style={{ ...td, textAlign: "right", fontFamily: "monospace", fontWeight: 800 }}>{dur(sm.open_s)}</td>
                      <td style={{ ...td, textAlign: "right", fontFamily: "monospace", fontWeight: 900, color: STATUS_CLR["BREAKDOWN"] }}>{fmtSec(sm.lost_s)}</td>
                      <td style={{ ...td, fontWeight: 700 }} colSpan={3}></td>
                      <td style={{ ...td, fontWeight: 800 }} colSpan={3}>
                        <span style={{ color: GREEN }}>{sm.with_slip || 0} with slip</span>
                        <span style={{ color: textMut }}> · </span>
                        <span style={{ color: (sm.calls || 0) - (sm.with_slip || 0) ? AMBER : textSub }}>{(sm.calls || 0) - (sm.with_slip || 0)} without</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
      {slipView && (
        <div onClick={e => e.stopPropagation()}>
          <Suspense fallback={null}>
            <BreakdownSlipPaper row={slipView} showRetro onClose={() => setSlipView(null)} />
          </Suspense>
        </div>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────
// LossRemarkModal
// Per-cell remark editor for Hourly Loss Breakup.  Production clicks
// a non-zero loss time cell (e.g. "00:06:46" under BREAKDOWN at
// slot 08:30-09:30) → this modal opens with a textarea pre-filled
// with the existing remark.  Type → SAVE → posts to
// /api/lines/{id}/loss-remarks.  UPSERT — one remark per
// (line, date, shift, slot, loss_type); previous remarks preserved
// in audit_trail JSONB.
// ─────────────────────────────────────────────────────────────────
function LossRemarkModal({ lineId, payload, onClose, onSwitchSlot, border, bgDeep, text, textSub, textMut, overlayPosStyle }) {
  const { date, shift_name, slot_label, loss_type, loss_label,
          loss_color, loss_secs } = payload || {};
  const [data,   setData]    = useState(null);
  const [draft,  setDraft]   = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving]  = useState(false);
  const [error,  setError]   = useState("");
  const [savedAt, setSavedAt] = useState(null);
  const token = (typeof window !== "undefined"
                   && sessionStorage.getItem("mes_token")) || "";
  // 2026-10-07 — andon breakup for this slot (operator: "is card me har call
  // ka breakup bhi de de — kitne maintenance ke, kitne time ka").
  const [andon, setAndon] = useState(null);
  useEffect(() => {
    if (!lineId || !date || !slot_label) return;
    let stop = false;
    const qs = new URLSearchParams({ line_id: String(lineId), date, slot: slot_label });
    if (shift_name) qs.set("shift", shift_name);
    // 2026-10-07 (2) — only the CLICKED loss's calls (operator: "breakdown pe
    // click kiya to sirf breakdown ke call, aur har call pe remark").
    if (loss_type) qs.set("loss_type", loss_type);
    fetch(`/api/andon/slot-calls?${qs.toString()}`,
          { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(r => r.ok ? r.json() : null)
      .then(d => {
        if (stop) return;
        setAndon(d);
        const dr = {}, fb = {}, at = {}, mc = {}, sb = {}, ac = {}, ct = {};
        ((d && d.calls) || []).forEach(c => {
          const k = `${c.type}|${c.machine}|${c.start}`;
          // 2026-10-21 — Department is fixed (operator): a breakdown call is its
          // own button's department (Maintenance / Tool Room); an Others call is
          // Production, with an optional Sub Department.
          dr[k] = c.remark || "";
          fb[k] = loss_type === "others" ? "Production" : bdDeptOf(c.type);
          at[k] = c.attended_by || "";
          mc[k] = c.bd_machine || ""; sb[k] = c.sub_dept || ""; ac[k] = c.action || "";
          ct[k] = c.category || "";                              // 2026-12-11 Poka Yoke / Normal Call
        });
        setCallDraft(dr); setCallFb(fb); setCallAt(at); setCallMc(mc); setCallSub(sb); setCallAct(ac); setCallCat(ct);
      })
      .catch(() => { if (!stop) setAndon(null); });
    return () => { stop = true; };
  }, [lineId, date, shift_name, slot_label, loss_type, token]);
  const [callDraft,   setCallDraft]   = useState({});
  const [callFb,      setCallFb]      = useState({});     // Department (breakdown minor rows; API field filled_by)
  const [callAt,      setCallAt]      = useState({});     // "Attended by"
  const [callMc,      setCallMc]      = useState({});     // Machine No. picked by production (bd_machine)
  const [callSub,     setCallSub]     = useState({});     // Sub Department (Others: Maintenance/Tool Room; Breakdown: Production)
  // 2026-10-28 — breakdown row with Sub Department "Production": the action the
  // line's own people took (saved to andon_remarks_history.action).
  const [callAct,     setCallAct]     = useState({});
  // 2026-12-11 (operator) — Category of each call: Poka Yoke / Normal Call (a Poka Yoke one is also kept in
  // energydb py_call_records by the server)
  const [callCat,     setCallCat]     = useState({});
  const [callSaving,  setCallSaving]  = useState(false);
  const [callSavedAt, setCallSavedAt] = useState(null);
  const [slipView,    setSlipView]    = useState(null);   // slip opened with "View slip"
  const callKey  = (c) => `${c.type}|${c.machine}|${c.start}`;
  const callMode = !!(andon && andon.covered && andon.andon_bucket !== false
                      && (andon.calls || []).length > 0);
  // 2026-10-16 — BREAKDOWN: a call that has a breakdown slip shows the slip; the
  // minor ones (no slip) are a table — Time, Duration, Machine No., Department,
  // Attended by, Remarks — and SAVE stays off until every field of every row is
  // filled.
  const isBd = loss_type === "breakdown";
  // 2026-10-21 — Others calls use the same table (Department = Production,
  // plus an optional Sub Department).
  const isOth = loss_type === "others";
  const isTbl = isBd || isOth;
  // A call carried over from an earlier hour is remarked in the hour it
  // started (operator, 16-Oct): shown read-only here, not gated, not saved.
  const minorRows = (isTbl && callMode)
    ? (andon.calls || []).filter(c => !c.slip && !c.ongoing && c.starts_here !== false) : [];
  const t4 = (c) => [callDraft[callKey(c)], callFb[callKey(c)], callAt[callKey(c)], callMc[callKey(c)]]
    .map(v => (v || "").trim());
  const isProd = (c) => isBd && (callSub[callKey(c)] || "") === "Production";
  const actOf  = (c) => (isProd(c) ? (callAct[callKey(c)] || "").trim() : "");
  const rowChanged = (c) => { const [r, f, a, m] = t4(c);
    return r !== (c.remark || "") || f !== (c.filled_by || "") || a !== (c.attended_by || "")
        || m !== (c.bd_machine || "") || (callSub[callKey(c)] || "") !== (c.sub_dept || "")
        || actOf(c) !== (c.action || "") || (callCat[callKey(c)] || "") !== (c.category || ""); };
  // 2026-12-19 (operator): an Others call whose Remarks is a plant event (Open House Meeting / Health Checkup / Blood
  // Donation Camp, the API's event_options) needs no Machine No. and no Category
  const evOpts = (isOth && andon && Array.isArray(andon.event_options)) ? andon.event_options : [];
  const isEvRow = (c) => !!evMatch(evOpts, callDraft[callKey(c)]);
  // 25-Dec (operator): an event row needs only the event — the whole line stops (no Attended by either)
  const minorMissing = minorRows.filter(c => (isEvRow(c) ? t4(c).slice(0, 1) : t4(c)).some(v => !v)
                                             || (isProd(c) && !actOf(c))
                                             || (!isEvRow(c) && !(callCat[callKey(c)] || ""))).length;
  const callChanged = callMode && (isTbl
    ? minorRows.some(rowChanged)
    : (andon.calls || []).some(
        c => (callDraft[callKey(c)] || "").trim() && (callDraft[callKey(c)] || "").trim() !== (c.remark || "")));
  const canSaveCalls = callChanged && !(isTbl && minorMissing > 0);
  // Pick lists: on-duty maintenance staff (Attended by for Maintenance), the
  // Tool Room's own on-duty staff (for Tool Room, 2026-10-17), the line's
  // machines and the zone's line leaders (Attended by for Production).
  const [attendees, setAttendees] = useState([]);
  const [toolAttendees, setToolAttendees] = useState([]);
  const [pickers,   setPickers]   = useState(null);
  const [lineLeaders, setLineLeaders] = useState({ options: [], def: "" });
  const needPickers = isTbl && minorRows.length > 0 && !!token;
  useEffect(() => {
    if (!needPickers) return;
    let stop = false;
    const h = { headers: { Authorization: `Bearer ${token}` } };
    const names = d => (d && Array.isArray(d.people)) ? d.people.map(p => p.name).filter(Boolean) : null;
    fetch("/api/prod-breakdown-slips/attendees", h)
      .then(r => r.ok ? r.json() : null)
      .then(d => { const n = names(d); if (!stop && n) setAttendees(n); })
      .catch(() => {});
    fetch("/api/prod-breakdown-slips/attendees?dept=toolroom", h)
      .then(r => r.ok ? r.json() : null)
      .then(d => { const n = names(d); if (!stop && n) setToolAttendees(n); })
      .catch(() => {});
    fetch(`/api/andon/slot-pickers?line_id=${encodeURIComponent(lineId)}`, h)
      .then(r => r.ok ? r.json() : null)
      .then(d => { if (!stop && d) setPickers(d); })
      .catch(() => {});
    // 2026-10-28 — Sub Department Production: the people of THIS line — the
    // leaders assigned to it, and the one Shift Allocation put on it for this
    // date + shift (pre-filled).  Operator: "us line ke liye jo assign person h".
    const lq = new URLSearchParams({ line_id: String(lineId) });
    if (date) lq.set("date", String(date));
    if (shift_name) lq.set("shift", String(shift_name));
    fetch(`/api/leaders/for-line?${lq.toString()}`, h)
      .then(r => r.ok ? r.json() : null)
      .then(d => { if (!stop && d) setLineLeaders({
        options: (d.options || []).map(o => (typeof o === "string" ? o : (o.username || o.name))).filter(Boolean),
        def: (typeof d.default === "string" ? d.default : (d.default && (d.default.username || d.default.name))) || "",
      }); })
      .catch(() => {});
    return () => { stop = true; };
  }, [needPickers, lineId, token, date, shift_name]);
  const saveCalls = async () => {
    if (!callMode || callSaving || !canSaveCalls) return;
    if (!token) { setError("Login required to save remark"); return; }
    setCallSaving(true); setError("");
    try {
      const items = isTbl
        ? minorRows.filter(rowChanged)
            .map(c => { const [r, f, a, m] = t4(c);
              return { type: c.type, machine: c.machine, start: c.start, remark: r,
                       filled_by: f, attended_by: a, bd_machine: m,
                       sub_dept: isOth ? (callSub[callKey(c)] || "") : (isProd(c) ? "Production" : ""),
                       action: actOf(c), category: callCat[callKey(c)] || "" }; })
        : (andon.calls || [])
        .filter(c => (callDraft[callKey(c)] || "").trim()
                     && (callDraft[callKey(c)] || "").trim() !== (c.remark || ""))
        .map(c => ({ type: c.type, machine: c.machine, start: c.start,
                     remark: callDraft[callKey(c)].trim() }));
      const r = await fetch("/api/andon/call-remarks", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": `Bearer ${token}` },
        body: JSON.stringify({ line_id: lineId, date, slot: slot_label,
                               shift: shift_name || null, loss_type, items }),
      });
      if (!r.ok) throw new Error((await r.text().catch(() => `HTTP ${r.status}`)).slice(0, 200));
      const d = await r.json();
      if (Array.isArray(d.calls)) setAndon(a => ({ ...a, calls: d.calls }));
      setCallSavedAt(new Date().toLocaleTimeString("en-GB"));
    } catch (e) {
      setError(e.message || String(e));
    } finally {
      setCallSaving(false);
    }
  };
  const dur = (sec) => {
    const t = Math.max(0, Math.round(sec || 0));
    const m = Math.floor(t / 60), ss = t % 60;
    return m ? `${m}m ${String(ss).padStart(2, "0")}s` : `${ss}s`;
  };
  const clk = (iso) => iso ? iso.slice(11, 19) : "now";

  // Format seconds → HH:MM:SS for display
  const fmt = (sec) => {
    const s = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60;
    return `${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(ss).padStart(2,"0")}`;
  };

  useEffect(() => {
    let stopped = false;
    setLoading(true); setError("");
    const qs = new URLSearchParams({
      date, shift_name: shift_name || "",
      slot_label, loss_type,
    }).toString();
    fetch(`/api/lines/${lineId}/loss-remarks?${qs}`,
          { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(r => r.ok ? r.json() : Promise.reject(`HTTP ${r.status}`))
      .then(d => {
        if (stopped) return;
        setData(d);
        setDraft(d?.remark || "");
      })
      .catch(e => { if (!stopped) setError(String(e)); })
      .finally(() => { if (!stopped) setLoading(false); });
    return () => { stopped = true; };
  }, [lineId, date, shift_name, slot_label, loss_type, token]);

  // 2026-06-02 — synchronous in-flight guard.  React's `saving` state and the
  // SAVE button's disabled prop both update ASYNC, so a fast double-click /
  // Enter+click can slip save() through TWICE in one tick -> two POSTs -> the
  // backend UPSERT turns the first into a duplicate "Previous remark".  This
  // ref flips synchronously, so the second call is blocked immediately.
  const inFlight = useRef(false);

  const save = useCallback(async () => {
    if (inFlight.current) return;            // already saving -> block re-entry
    const txt = draft.trim();
    if (!txt) return;
    if (!token) { setError("Login required to save remark"); return; }
    // One-time save: identical text is already persisted -> no-op.  This also
    // covers the Ctrl/Cmd+Enter path, which calls save() directly and so
    // bypasses the button's disabled state.
    if (txt === (data?.remark || "")) return;
    inFlight.current = true;
    setSaving(true); setError("");
    try {
      const r = await fetch(
        `/api/lines/${lineId}/loss-remarks`,
        {
          method: "POST",
          headers: {
            "Content-Type":  "application/json",
            "Authorization": `Bearer ${token}`,
          },
          body: JSON.stringify({
            date, shift_name, slot_label, loss_type,
            remark: txt,
          }),
        }
      );
      if (!r.ok) {
        const msg = await r.text().catch(() => `HTTP ${r.status}`);
        throw new Error(msg.slice(0, 200));
      }
      const row = await r.json();
      setData(row);
      setSavedAt(new Date().toLocaleTimeString("en-GB"));
    } catch (e) {
      setError(e.message || String(e));
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  }, [lineId, date, shift_name, slot_label, loss_type, draft, token, data]);

  const trail = Array.isArray(data?.audit_trail) ? data.audit_trail : [];

  return (
    <div
      onClick={onClose}
      style={{
        ...overlayPosStyle, zIndex: 10000,
        background: "rgba(0,0,0,.7)", backdropFilter: "blur(4px)",
        // 2026-12-26 (operator, panel 30.20): at the top of the screen, like the Hourly Loss Breakup
        display: "flex", alignItems: "flex-start", justifyContent: "center",
        padding: 20, paddingTop: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 14px)", animation: "fadeIn .15s ease",
      }}
    >
      <div onClick={e => e.stopPropagation()}
           style={{
             background: bgDeep, color: text,
             border: `1px solid ${border}`, borderRadius: 10,
             // 2026-10-28 — wider when a row is Production (its Action Taken
             // column would otherwise squeeze Remarks and Action, operator)
             // 2026-12-19 — the Others table as wide as the breakdown one (its Remarks pick list was off-screen)
             padding: 16, width: (isTbl && callMode)
               ? (minorRows.some(c => isProd(c)) ? "min(1500px, 98vw)" : "min(1180px, 97vw)")
               : "min(560px, 92vw)",
             maxHeight: "85vh", display: "flex", flexDirection: "column",
             fontFamily: "'Barlow',sans-serif",
             boxShadow: "0 20px 60px rgba(0,0,0,.6)",
           }}>
        <div style={{ display: "flex", justifyContent: "space-between",
                       alignItems: "flex-start", marginBottom: 12 }}>
          <div>
            <div style={{ fontSize: 10, color: textMut, fontWeight: 700,
                           letterSpacing: ".08em", textTransform: "uppercase" }}>
              Loss Remark · {fmtDate(date)}
            </div>
            <div style={{ fontSize: 16, fontWeight: 800,
                           color: loss_color || "#ef4444", marginTop: 2 }}>
              {loss_label || loss_type} · {fmt(loss_secs)}
            </div>
            <div style={{ fontSize: 11, color: textSub, marginTop: 3 }}>
              {shift_name ? `${shift_name} shift · ` : ""}slot {slot_label}
            </div>
          </div>
          <button onClick={onClose} style={{
            background: "transparent", border: `1px solid ${border}`,
            color: textSub, padding: "4px 12px", borderRadius: 6,
            fontSize: 16, fontWeight: 700, cursor: "pointer", lineHeight: 1,
          }}>×</button>
        </div>

        {andon && andon.covered && andon.andon_bucket !== false && (
          <div style={{ marginBottom: 12, border: `1px solid ${border}`, borderRadius: 8,
                        padding: "8px 10px", background: "rgba(255,255,255,0.02)",
                        overflowY: "auto", maxHeight: "52vh" }}>
            <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em",
                           color: textSub, marginBottom: 6, textTransform: "uppercase" }}>
              {(loss_label || loss_type)} andon calls in this slot
            </div>
            {!callMode ? (
              <div style={{ fontSize: 12, color: textMut }}>
                No {(loss_label || loss_type || "").toLowerCase()} andon call in this slot.
              </div>
            ) : (
              <>
                {(andon.by_type || []).map(g => {
                  const c = STATUS_CLR[g.status] || "#94a3b8";
                  return (
                    <div key={g.status} style={{ display: "flex", alignItems: "center", gap: 8,
                                                 fontSize: 12, padding: "2px 0" }}>
                      <span style={{ width: 9, height: 9, borderRadius: 2, background: c, flexShrink: 0 }} />
                      <span style={{ fontWeight: 800, color: c, minWidth: 92 }}>{g.type}</span>
                      <span style={{ color: text, fontWeight: 700 }}>×{g.count}</span>
                      <span style={{ color: textSub }}>· open {dur(g.open_s)}</span>
                      <span style={{ color: textSub }}>· loss <b style={{ color: text }}>{dur(g.lost_s)}</b></span>
                    </div>
                  );
                })}
                {isTbl ? (
                  <BdSlipAndMinor
                    mode={isOth ? "others" : "breakdown"} callSub={callSub} setCallSub={setCallSub}
                    callAct={callAct} setCallAct={setCallAct}
                    callCat={callCat} setCallCat={setCallCat}
                    eventOptions={evOpts}
                    prodOk={(andon.calls || []).some(c => "action" in c)}
                    /* the line's Shift-Allocation leader first, then the zone's leaders
                       (/leaders/for-line falls back to EVERY leader when none is
                       assigned to the line, so its options are not used as the list) */
                    prodLeaders={[...new Set([lineLeaders.def, ...((pickers && pickers.leaders) || [])].filter(Boolean))]}
                    prodDefault={lineLeaders.def}
                    calls={andon.calls || []} callKey={callKey} dur={dur} clk={clk}
                    callDraft={callDraft} setCallDraft={setCallDraft}
                    callAt={callAt} setCallAt={setCallAt}
                    callMc={callMc} setCallMc={setCallMc}
                    machines={(pickers && pickers.machines) || []}
                    leaders={(pickers && pickers.leaders) || []}
                    attendees={attendees} toolAttendees={toolAttendees}
                    onViewSlip={setSlipView} onSave={saveCalls} onOpenSlot={onSwitchSlot}
                    border={border} text={text} textSub={textSub} textMut={textMut} />
                ) : (andon.calls || []).map((cl, i) => {
                  const c = STATUS_CLR[cl.status] || "#94a3b8";
                  const full = Math.round(((cl.end ? Date.parse(cl.end) : Date.now())
                                           - Date.parse(cl.start)) / 1000);
                  const k = callKey(cl);
                  return (
                    <div key={k} style={{ marginTop: 8, borderTop: `1px solid ${border}`, paddingTop: 7 }}>
                      <div style={{ display: "flex", gap: 8, fontSize: 12, color: textSub,
                                    flexWrap: "wrap", alignItems: "baseline", marginBottom: 4 }}>
                        <span style={{ color: text, fontWeight: 800 }}>#{i + 1}</span>
                        <span style={{ fontFamily: "monospace", color: text }}>
                          {clk(cl.start)}–{cl.ongoing ? "open" : clk(cl.end)}
                        </span>
                        <span style={{ color: c, fontWeight: 800 }}>{cl.type}</span>
                        {cl.machine && <span>{cl.machine}</span>}
                        <span>{dur(cl.open_s)}{full - cl.open_s > 1 ? ` of ${dur(full)}` : ""}</span>
                        {cl.fault && <span style={{ color: textMut }}>· {cl.fault}</span>}
                      </div>
                      {cl.starts_here === false ? (
                        // carried over from an earlier hour: remarked in the hour it started
                        <div style={{ fontSize: 12, color: textMut, fontStyle: "italic" }}>
                          Started in the {cl.start_slot || "previous"} hour — add the remark there.
                          {cl.remark && <div style={{ fontStyle: "normal", color: textSub, marginTop: 2 }}>{cl.remark}</div>}
                        </div>
                      ) : (
                      <textarea
                        value={callDraft[k] || ""}
                        onChange={e => { const v = e.target.value; setCallDraft(d => ({ ...d, [k]: v })); }}
                        placeholder={`Remark for this ${cl.type.toLowerCase()} call…`}
                        rows={2}
                        maxLength={2000}
                        style={{
                          width: "100%", padding: "6px 9px", fontSize: 13,
                          background: "rgba(255,255,255,0.04)", color: text,
                          border: `1px solid ${border}`, borderRadius: 6, resize: "vertical",
                          fontFamily: "'Barlow',sans-serif", boxSizing: "border-box",
                        }}
                        onKeyDown={e => {
                          if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); saveCalls(); }
                        }}
                      />
                      )}
                      {cl.remark_by && (
                        <div style={{ fontSize: 10, color: textMut, marginTop: 2 }}>
                          by <span style={{ color: "#60a5fa", fontWeight: 700 }}>{cl.remark_by}</span>
                          {cl.remark_at && <> · {new Date(cl.remark_at).toLocaleString("en-GB", {
                            day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })}</>}
                        </div>
                      )}
                    </div>
                  );
                })}
                <div style={{ marginTop: 10, display: "flex", justifyContent: "space-between",
                              alignItems: "center", gap: 10 }}>
                  <div style={{ fontSize: 10, color: textMut, lineHeight: 1.4 }}>
                    Loss = time the line made no parts while the call was open (breaks excluded).
                    {isTbl && minorMissing > 0 && (
                      <span style={{ display: "block", color: "#f59e0b", fontWeight: 700 }}>
                        Fill every field to save ({minorMissing} {minorMissing === 1 ? "row" : "rows"} incomplete).
                      </span>
                    )}
                    {callSavedAt && <span style={{ marginLeft: 6, color: "#22c55e" }}>✓ saved at {callSavedAt}</span>}
                  </div>
                  {(!isTbl || minorRows.length > 0) && (
                  <button onClick={saveCalls} disabled={callSaving || !canSaveCalls}
                    title={isTbl && minorMissing > 0 ? "Fill Machine No., Attended by and Remarks in every row" : undefined}
                    style={{
                      padding: "6px 16px", fontSize: 12, fontWeight: 800, flexShrink: 0,
                      background: (callSaving || !canSaveCalls) ? "rgba(34,197,94,.3)" : "#16a34a",
                      color: "#fff", border: "none", borderRadius: 6, letterSpacing: ".04em",
                      cursor: (callSaving || !canSaveCalls) ? "not-allowed" : "pointer",
                    }}>
                    {callSaving ? "…" : "SAVE"}
                  </button>
                  )}
                </div>
              </>
            )}
          </div>
        )}

        {callMode ? null : loading ? (
          <div style={{ padding: 24, textAlign: "center", color: textMut }}>
            Loading…
          </div>
        ) : (
          <>
            <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em",
                           color: textSub, marginBottom: 4, textTransform: "uppercase" }}>
              Production team remark
            </div>
            <textarea
              value={draft}
              onChange={e => setDraft(e.target.value)}
              placeholder={`Explain why ${(loss_label || loss_type).toLowerCase()} occurred in this slot…`}
              rows={5}
              maxLength={2000}
              style={{
                width: "100%", padding: "8px 10px", fontSize: 13,
                background: "rgba(255,255,255,0.04)",
                color: text, border: `1px solid ${border}`,
                borderRadius: 6, resize: "vertical",
                fontFamily: "'Barlow',sans-serif",
                boxSizing: "border-box",
              }}
              onKeyDown={e => {
                if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                  e.preventDefault();
                  save();
                }
              }}
            />
            <div style={{ marginTop: 8, display: "flex",
                           justifyContent: "space-between", alignItems: "center" }}>
              <div style={{ fontSize: 10, color: textMut }}>
                {data?.entered_by && (
                  <>by <span style={{ color: "#60a5fa", fontWeight: 700 }}>
                    {data.entered_by}
                  </span>
                  {data.updated_at && (
                    <> · {new Date(data.updated_at).toLocaleString("en-GB", {
                      day: "2-digit", month: "short",
                      hour: "2-digit", minute: "2-digit",
                    })}</>
                  )}</>
                )}
                {savedAt && (
                  <span style={{ marginLeft: 8, color: "#22c55e" }}>
                    ✓ saved at {savedAt}
                  </span>
                )}
              </div>
              <button
                onClick={save}
                disabled={saving || !draft.trim() || draft === (data?.remark || "")}
                style={{
                  padding: "6px 16px", fontSize: 12, fontWeight: 800,
                  background: (saving || !draft.trim() || draft === (data?.remark || ""))
                                ? "rgba(34,197,94,.3)" : "#16a34a",
                  color: "#fff", border: "none", borderRadius: 6,
                  cursor: (saving || !draft.trim() || draft === (data?.remark || ""))
                              ? "not-allowed" : "pointer",
                  letterSpacing: ".04em",
                }}>
                {saving ? "…" : "SAVE"}
              </button>
            </div>
            {trail.length > 0 && (
              <details style={{ marginTop: 10 }}>
                <summary style={{
                  cursor: "pointer", fontSize: 10, color: textMut,
                  fontWeight: 700, letterSpacing: ".04em",
                }}>
                  Previous remarks ({trail.length})
                </summary>
                <div style={{ marginTop: 6, maxHeight: 140, overflowY: "auto" }}>
                  {trail.map((t, i) => (
                    <div key={i} style={{
                      fontSize: 11, padding: "5px 0",
                      borderTop: `1px dashed ${border}`, color: textSub,
                    }}>
                      <div style={{ fontSize: 10, color: textMut }}>
                        {t.entered_by || "—"} · replaced {t.replaced_at
                          ? new Date(t.replaced_at).toLocaleString("en-GB", {
                              day: "2-digit", month: "short",
                              hour: "2-digit", minute: "2-digit"})
                          : ""}
                      </div>
                      <div style={{ whiteSpace: "pre-wrap", color: text }}>{t.remark}</div>
                    </div>
                  ))}
                </div>
              </details>
            )}
          </>
        )}
        {error && (
          <div style={{ marginTop: 8, padding: 6, fontSize: 11,
                         color: "#ef4444",
                         background: "rgba(239,68,68,0.1)",
                         border: "1px solid rgba(239,68,68,0.3)",
                         borderRadius: 4 }}>
            {error}
          </div>
        )}
        <div style={{ marginTop: 10, fontSize: 10, color: textMut,
                       fontStyle: "italic", textAlign: "right" }}>
          Ctrl/Cmd + Enter to save · click outside to close
        </div>
      </div>
      {slipView && (
        // own click scope: closing the slip must not close the remark card too
        <div onClick={e => e.stopPropagation()}>
          <Suspense fallback={null}>
            <BreakdownSlipPaper row={slipView} showRetro onClose={() => setSlipView(null)} />
          </Suspense>
        </div>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────
// BdSlipAndMinor (2026-10-16) — the BREAKDOWN calls of one slot, in the
// Loss Remark card.  A call that has a breakdown slip (Maintenance_DX makes
// one for a call open >= 5 min) shows the slip's key fields and "View slip"
// (the full TBDI/MAINT/F/001 paper).  The minor calls (no slip) are one
// table: # · Start Time · End Time · Total Time · Machine No. · Machine
// Name · Department · Attended by · Remarks (the andon panel's own machine is
// not shown — production picks the real one); the card keeps SAVE off until
// every field of every row is filled.
// Attended by suggests the zone's line leaders when the Department is
// Production, else the maintenance staff on duty.
// ─────────────────────────────────────────────────────────────────
// Department per call type (operator, 16-Oct 15:00): a Maintenance call offers
// Maintenance / Production, a Toolroom call Tool Room / Production; the call's
// own department is the default.
function bdDeptOf(type) { return /tool/i.test(type || "") ? "Tool Room" : "Maintenance"; }

// 2026-12-19 — the event of `opts` that `v` names (case and spaces aside), else "" (the API's others_event rule)
const evMatch = (opts, v) => {
  const q = String(v || "").trim().replace(/\s+/g, " ").toLowerCase();
  return (q && (opts || []).find(e => String(e).toLowerCase() === q)) || "";
};

// NameCombo (2026-10-21) — a name picker that opens as a vertical list on every
// screen.  The Attended-by field was an <input list> + <datalist>, which the
// Android panels show as a one-line keyboard suggestion strip at the bottom of
// the screen (operator).  Typing filters the list; any typed name is kept.  The
// list is position:fixed so the table's scroll box can't clip it, and opens
// upward when there is no room below.
// 2026-12-19 — allOnOpen: a tap opens the WHOLE list (the Others Remarks pick list on a row that already has
// text); typing then filters it as usual.
function NameCombo({ value, onChange, options, placeholder, style, onKeyDown, maxLength, allOnOpen = false }) {
  const inRef = useRef(null);
  const listRef = useRef(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState(null);
  const [typed, setTyped] = useState(false);
  const q = String(value || "").trim().toLowerCase();
  const fq = allOnOpen && !typed ? "" : q;
  const list = (options || []).filter(n => n && (!fq || String(n).toLowerCase().includes(fq)));
  const nRef = useRef(0);
  nRef.current = list.length;
  const place = (n) => {
    const el = inRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const h = Math.min(260, 38 * Math.max(1, n) + 8);
    const below = window.innerHeight - r.bottom;
    const up = below < h + 8 && r.top > below;
    setPos({ left: r.left, width: Math.max(r.width, 190), maxH: h,
             top: up ? Math.max(8, r.top - h - 4) : r.bottom + 4 });
  };
  useEffect(() => {
    if (!open) return;
    const close = (e) => {
      if (listRef.current && listRef.current.contains(e.target)) return;
      // 2026-12-19 — the input's own table scrolled (a tap on a half-hidden box scrolls it into view): the list
      // follows the box instead of closing, so one tap opens it
      const t = e.target;
      if (t && t !== document && typeof t.contains === "function" && inRef.current && t.contains(inRef.current)) {
        place(nRef.current); return;
      }
      setOpen(false);
    };
    const closeNow = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", closeNow);
    return () => { window.removeEventListener("scroll", close, true); window.removeEventListener("resize", closeNow); };
  }, [open]);
  return (
    <>
      <input ref={inRef} value={value || ""} maxLength={maxLength} placeholder={placeholder}
        style={style} autoComplete="off"
        onFocus={() => { setTyped(false); place(allOnOpen ? (options || []).length : list.length); setOpen(true); }}
        onClick={() => { setTyped(false); place(allOnOpen ? (options || []).length : list.length); setOpen(true); }}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onKeyDown={e => { if (e.key === "Escape") setOpen(false); if (onKeyDown) onKeyDown(e); }}
        onChange={e => { setTyped(true); onChange(e.target.value); place(list.length); setOpen(true); }} />
      {open && pos && list.length > 0 && createPortal(
        <div ref={listRef}
          style={{ position: "fixed", left: pos.left, top: pos.top, width: pos.width, maxHeight: pos.maxH,
                   boxSizing: "border-box",
                   overflowY: "auto", zIndex: 100000, background: "#ffffff", color: "#111827",
                   borderRadius: 10, boxShadow: "0 10px 28px rgba(0,0,0,.45)", padding: "4px 0",
                   fontFamily: "'Barlow',sans-serif" }}>
          {list.map(n => (
            <div key={n}
              onPointerDown={e => { e.preventDefault(); onChange(n); setOpen(false); }}
              style={{ padding: "9px 16px", fontSize: 14, cursor: "pointer", whiteSpace: "nowrap",
                       background: String(n).toLowerCase() === q ? "#e0ecff" : "transparent" }}>
              {n}
            </div>
          ))}
        </div>, document.body)}
    </>
  );
}

function BdSlipAndMinor({ calls, callKey, dur, clk, callDraft, setCallDraft,
                          callAt, setCallAt, callMc, setCallMc, machines, leaders, toolAttendees,
                          attendees, onViewSlip, onSave, onOpenSlot, mode = "breakdown",
                          callSub = {}, setCallSub = () => {},
                          callAct = {}, setCallAct = () => {}, prodOk = false,
                          callCat = {}, setCallCat = () => {},
                          prodLeaders = [], prodDefault = "", eventOptions = [],
                          border, text, textSub, textMut }) {
  const oth = mode === "others";
  // 2026-12-19: the plant event a row's Remarks names ("" = an ordinary Others remark)
  const evOf = (k) => (oth ? evMatch(eventOptions, callDraft[k]) : "");
  // 2026-10-28 — breakdown rows: optional Sub Department "Production" -> the
  // line leaders attend and an Action column appears (operator).
  const prodRow = (k) => !oth && (callSub[k] || "") === "Production";
  const num = new Map(calls.map((c, i) => [callKey(c), i + 1]));
  const slipCalls = calls.filter(c => c.slip);
  const minor = calls.filter(c => !c.slip);
  const full = (cl) => cl.end ? Math.round((Date.parse(cl.end) - Date.parse(cl.start)) / 1000) : cl.open_s;
  const durTxt = (cl) => `${dur(cl.open_s)}${full(cl) - cl.open_s > 1 ? ` of ${dur(full(cl))}` : ""}`;
  const STAGE = { COMPLETED: "#22c55e", PENDING_MAINTENANCE: "#f59e0b", PENDING_PRODUCTION: "#ef4444" };
  const inp = {
    width: "100%", padding: "5px 7px", fontSize: 12, boxSizing: "border-box",
    background: "rgba(255,255,255,0.04)", color: text,
    border: `1px solid ${border}`, borderRadius: 5, fontFamily: "'Barlow',sans-serif",
  };
  const miss = (v) => !(v || "").trim();
  const onKey = (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); onSave(); } };
  // 25-Dec: a call's fields are labelled boxes in a wrapping grid (no table, no sideways slider)
  const lab = { fontSize: 10, fontWeight: 800, color: textSub, letterSpacing: ".05em", textTransform: "uppercase",
                marginBottom: 2, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" };
  const fld = { minWidth: 0 };

  return (
    <>
      {slipCalls.map(cl => {
        const s = cl.slip;
        const sc = STAGE[s.stage] || "#94a3b8";
        const line = (label, v) => v ? (
          <div style={{ display: "flex", gap: 6 }}>
            <span style={{ color: textMut, minWidth: 92, flexShrink: 0 }}>{label}</span>
            <span style={{ color: text, whiteSpace: "pre-wrap" }}>{v}</span>
          </div>) : null;
        return (
          <div key={callKey(cl)} style={{ marginTop: 8, borderTop: `1px solid ${border}`, paddingTop: 7 }}>
            <div style={{ display: "flex", gap: 8, fontSize: 12, color: textSub,
                          flexWrap: "wrap", alignItems: "baseline", marginBottom: 5 }}>
              <span style={{ color: text, fontWeight: 800 }}>#{num.get(callKey(cl))}</span>
              <span style={{ fontFamily: "monospace", color: text }}>
                {clk(cl.start)}–{cl.ongoing ? "open" : clk(cl.end)}
              </span>
              <span style={{ color: STATUS_CLR[cl.status] || "#94a3b8", fontWeight: 800 }}>{cl.type}</span>
              <span>{durTxt(cl)}</span>
              {cl.starts_here === false && (
                <span style={{ color: textMut, fontStyle: "italic" }}>· started in the {cl.start_slot || "previous"} hour</span>
              )}
              <span style={{ marginLeft: "auto", display: "flex", gap: 6, alignItems: "center" }}>
                <span style={{ fontSize: 11, fontWeight: 800, color: sc, border: `1px solid ${sc}`,
                               borderRadius: 10, padding: "1px 8px" }}>
                  Slip #{s.id} · {s.stage_label}
                </span>
                <button onClick={() => onViewSlip({ src: s.src, id: s.id, stage: s.stage,
                                                    stage_label: s.stage_label, dept: s.dept })}
                  style={{ padding: "3px 10px", fontSize: 11, fontWeight: 800, cursor: "pointer",
                           background: "#2563eb", color: "#fff", border: "none", borderRadius: 5 }}>
                  View slip
                </button>
              </span>
            </div>
            <div style={{ fontSize: 12, lineHeight: 1.5, padding: "6px 9px", borderRadius: 6,
                          background: "rgba(255,255,255,0.03)", border: `1px solid ${border}` }}>
              {line("Machine", [s.machine_no, s.machine_name].filter(Boolean).join(" · "))}
              {line("Down time", s.down_min != null ? `${s.down_min} min${s.ok_time ? ` (OK ${s.ok_time})` : ""}` : "")}
              {line("Problem", s.problem)}
              {line("Observed", s.observed)}
              {line("Action taken", s.action)}
              {line("Attended by", s.attended_by)}
              {!s.problem && !s.observed && !s.action && (
                <div style={{ color: textMut }}>Production has not filled this slip yet.</div>
              )}
            </div>
          </div>
        );
      })}

      {minor.length > 0 && (
        <div style={{ marginTop: 10, borderTop: slipCalls.length ? `1px solid ${border}` : "none",
                      paddingTop: slipCalls.length ? 8 : 0 }}>
          <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em", color: textSub,
                        marginBottom: 4, textTransform: "uppercase" }}>
            {oth ? "Other loss calls" : "Minor stoppages (no slip)"}
          </div>
          {/* 2026-12-25 (operator: "slider hai jo kabhi kabhi work nahi karta double line kar de ya koi aur better way"):
              each call is a block — its times on one line, its fields in a grid below that wraps to the width
              (two lines on a portrait panel, one on a wide screen), so there is no sideways slider */}
          {/* 25-Dec: Remarks takes 3 grid columns (event dropdown + text box on one line); 2 on a phone */}
          <style>{`.lr-rem { grid-column: span 3; } @media (max-width: 560px) { .lr-rem { grid-column: span 2; } }`}</style>
          <div data-lr-calls style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {minor.map(cl => {
              const k = callKey(cl);
              const by = cl.remark_by ? `Saved by ${cl.remark_by}${cl.remark_at ? " · " + new Date(cl.remark_at)
                .toLocaleString("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : ""}` : undefined;
              const red = (v) => (cl.ongoing || !miss(v)) ? {} : { borderColor: "rgba(245,158,11,.7)" };
              // Machine Name follows the picked number (machine master; the MES
              // fallback list has the name as its number).
              const mPick = machines.find(m => m.machine_no === (callMc[k] || ""));
              const mName = mPick ? (mPick.machine_name || mPick.machine_no) : "";
              // 2026-10-21 — fixed: the button's own department; Others = Production
              const dept = oth ? "Production" : bdDeptOf(cl.type);
              return (
                <div key={k} data-lr-call title={by}
                  style={{ border: `1px solid ${border}`, borderRadius: 8, padding: "7px 10px 9px",
                           background: "rgba(255,255,255,0.02)" }}>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "3px 16px", alignItems: "baseline",
                                fontSize: 12, color: text, marginBottom: 6 }}>
                    <span style={{ fontWeight: 800 }}>#{num.get(k)}</span>
                    <span><span style={lab}>Start </span><b style={{ fontFamily: "monospace" }}>{clk(cl.start)}</b></span>
                    <span><span style={lab}>End </span>
                      <b style={{ fontFamily: "monospace", color: cl.ongoing ? "#f59e0b" : text }}>{cl.ongoing ? "open" : clk(cl.end)}</b></span>
                    <span><span style={lab}>Total </span><b>{dur(full(cl))}</b>
                      {full(cl) - cl.open_s > 1 && <span style={{ fontSize: 10, color: textMut }}> ({dur(cl.open_s)} in this slot)</span>}</span>
                    <span><span style={lab}>Department </span><b>{dept}</b></span>
                  </div>
                  {cl.starts_here === false ? (
                    // carried over from an earlier hour: remarked in the hour it started
                    <div style={{ fontSize: 12, color: textMut }}>
                      <span style={{ fontStyle: "italic" }}>
                        Started in the {cl.start_slot || "previous"} hour — fill it there.
                      </span>
                      {cl.start_slot && onOpenSlot && (
                        <button type="button" onClick={() => onOpenSlot(cl.start_slot)}
                          style={{ marginLeft: 8, padding: "3px 10px", fontSize: 11, fontWeight: 700,
                                   border: "1px solid #3b82f6", borderRadius: 5, background: "transparent",
                                   color: "#60a5fa", cursor: "pointer" }}>
                          Open {cl.start_slot} →
                        </button>
                      )}
                      {(cl.bd_machine || cl.remark) && (
                        <div style={{ color: textSub, marginTop: 2 }}>
                          {[cl.category, cl.bd_machine, cl.filled_by, cl.attended_by, cl.remark].filter(Boolean).join(" · ")}
                        </div>
                      )}
                    </div>
                  ) : cl.ongoing ? (
                    <div style={{ fontSize: 12, color: textMut, fontStyle: "italic" }}>
                      Call still open — fill once it is closed.
                    </div>
                  ) : (
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(120px, 1fr))", gap: "6px 10px" }}>
                      <div style={fld}>
                        <div style={lab}>Category</div>
                        {/* 2026-12-11 (operator): Poka Yoke / Normal Call */}
                        <select data-lr-cat value={callCat[k] || ""} style={{ ...inp, ...red(evOf(k) || callCat[k]) }}
                          onChange={e => { const v = e.target.value; setCallCat(d => ({ ...d, [k]: v })); }}>
                          <option value="">{evOf(k) ? "Not needed" : "Select…"}</option>
                          <option value="Poka Yoke">Poka Yoke</option>
                          <option value="Normal Call">Normal Call</option>
                        </select>
                      </div>
                      <div style={fld}>
                        <div style={lab}>Machine No.</div>
                        {machines.length ? (
                          <select value={callMc[k] || ""} style={{ ...inp, ...red(evOf(k) || callMc[k]) }}
                            onChange={e => { const v = e.target.value; setCallMc(d => ({ ...d, [k]: v })); }}>
                            <option value="">{evOf(k) ? "Not needed" : "Select…"}</option>
                            {machines.map(m => (
                              <option key={m.machine_no} value={m.machine_no}>{m.machine_no}</option>
                            ))}
                            {callMc[k] && !machines.some(m => m.machine_no === callMc[k])
                              && <option value={callMc[k]}>{callMc[k]}</option>}
                          </select>
                        ) : (
                          <input value={callMc[k] || ""} maxLength={80} placeholder={evOf(k) ? "Not needed" : "Machine No."}
                            style={{ ...inp, ...red(evOf(k) || callMc[k]) }} onKeyDown={onKey}
                            onChange={e => { const v = e.target.value; setCallMc(d => ({ ...d, [k]: v })); }} />
                        )}
                      </div>
                      <div style={fld}>
                        <div style={lab}>Machine Name</div>
                        <div style={{ padding: "5px 0", fontSize: 12, lineHeight: 1.3, color: mName ? text : textMut,
                                      overflowWrap: "anywhere" }}>{mName || "—"}</div>
                      </div>
                      <div style={fld}>
                        <div style={lab}>Sub Department</div>
                        {oth ? (
                          <select value={callSub[k] || ""} style={inp}
                            onChange={e => { const v = e.target.value; setCallSub(d => ({ ...d, [k]: v })); }}>
                            <option value="">— (optional)</option>
                            <option value="Maintenance">Maintenance</option>
                            <option value="Tool Room">Tool Room</option>
                          </select>
                        ) : (
                          <select value={callSub[k] || ""} style={inp}
                            onChange={e => { const v = e.target.value; setCallSub(d => ({ ...d, [k]: v }));
                              // Production: the line's allocated leader fills an empty Attended by
                              if (v === "Production" && prodDefault && !(callAt[k] || "").trim())
                                setCallAt(d => ({ ...d, [k]: prodDefault })); }}>
                            <option value="">— (optional)</option>
                            {/* only once the API stores Production + Action (it then
                                returns an `action` field on every call) */}
                            {(prodOk || callSub[k] === "Production")
                              && <option value="Production">Production</option>}
                          </select>
                        )}
                      </div>
                      <div style={fld}>
                        <div style={lab}>Attended by</div>
                        <NameCombo
                        options={prodRow(k) ? prodLeaders : dept === "Production" ? leaders
                                 : dept === "Tool Room" ? (toolAttendees || []) : attendees}
                        value={callAt[k] || ""} maxLength={160}
                        placeholder={evOf(k) ? "Not needed" : (dept === "Production" || prodRow(k)) ? "Line leader" : "Name"}
                        style={{ ...inp, ...red(evOf(k) || callAt[k]) }} onKeyDown={onKey}
                        onChange={v => setCallAt(d => ({ ...d, [k]: v }))} />
                      </div>
                      <div className="lr-rem" style={fld}>
                        <div style={lab}>Remarks / Problem</div>
                        {oth && eventOptions.length ? (
                          <>
                            {/* 2026-12-19 (operator): pick a plant event, or type any other remark.
                                25-Dec (operator: "tap karte hi list open ho jati hai user ko pta nahi chalta type kahan
                                karu"): the event is its own dropdown, the remark its own plain text box below it */}
                            {/* 25-Dec (operator): the dropdown (narrow) and the text box on one line; "Planned event";
                                picking an event clears the fields before it (Category, Machine No., Sub Department,
                                Attended by) - an event needs none of them */}
                            <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                              <select data-lr-evpick value={evOf(k)}
                                style={{ ...inp, ...(evOf(k) ? { flex: "1 1 auto", minWidth: 0, fontWeight: 700, borderColor: "#22c55e" }
                                                           : { flex: "0 0 128px", width: 128, minWidth: 0, ...red(callDraft[k]) }) }}
                                onChange={e => { const v = e.target.value;
                                  setCallDraft(d => ({ ...d, [k]: v }));
                                  if (v) {
                                    setCallCat(d => ({ ...d, [k]: "" })); setCallMc(d => ({ ...d, [k]: "" }));
                                    setCallSub(d => ({ ...d, [k]: "" })); setCallAt(d => ({ ...d, [k]: "" }));
                                  } }}>
                                <option value="">Planned event…</option>
                                {eventOptions.map(ev => <option key={ev} value={ev}>{ev}</option>)}
                              </select>
                              {!evOf(k) && (
                                <input data-lr-remark value={callDraft[k] || ""} maxLength={2000}
                                  placeholder="or type the remark here"
                                  style={{ ...inp, flex: "1 1 auto", minWidth: 0, ...red(callDraft[k]) }}
                                  onKeyDown={onKey}
                                  onChange={e => { const v = e.target.value; setCallDraft(d => ({ ...d, [k]: v })); }} />
                              )}
                            </div>
                            {evOf(k) && (
                              <div data-lr-event style={{ fontSize: 10, fontWeight: 700, color: "#22c55e", marginTop: 3 }}>
                                Whole line stopped · other fields not needed · Hourly Sheet row 32 · out of Track Record time
                              </div>
                            )}
                          </>
                        ) : (
                          <input value={callDraft[k] || ""} maxLength={2000}
                            placeholder="What happened / what was done" style={{ ...inp, ...red(callDraft[k]) }}
                            onKeyDown={onKey}
                            onChange={e => { const v = e.target.value; setCallDraft(d => ({ ...d, [k]: v })); }} />
                        )}
                      </div>
                      {prodRow(k) && (
                        <div style={{ ...fld, gridColumn: "span 2" }}>
                          <div style={lab}>Action Taken</div>
                          <input value={callAct[k] || ""} maxLength={2000}
                          placeholder="Action taken" style={{ ...inp, ...red(callAct[k]) }}
                          onKeyDown={onKey}
                          onChange={e => { const v = e.target.value; setCallAct(d => ({ ...d, [k]: v })); }} />
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </>
  );
}
/* ───────────────────────────────────────────────────────────────────
 * WeldMonitor.jsx   (Quality → Weld Monitor)   2026-06-18
 * ───────────────────────────────────────────────────────────────────
 * Live weld-parameter trends, wallboard-style.  Two sections:
 *   • Robot Welding      — live Weld Current (A) + Weld Voltage (V)
 *   • Projection Welding — placeholder (no data yet)
 *
 * Data: GET /api/weld/live  (polled every 3s), backed by mes_weld_log.
 *
 * 2026-08-03 — real feed + filters.
 *   • The live source is now the robot's current shunt read off the PPI
 *     analog card over Modbus TCP (see Phase2/weld_poller.py); one row per
 *     WELD, so one chart point = one weld.
 *   • X axis is selectable: Weld # · PART COUNT · Time.  Part count is
 *     stamped on every weld from the line's live counter, which is what lets
 *     Quality line a weld up against the part it was made on.
 *   • Filter bar: date · shift · zone · line · machine · station.  Options
 *     come from /api/weld/filters (only combinations that actually exist).
 *   • The spec band per station is configured in Quality Panel → Weld Master.
 *
 * 2026-12-10 — UI refresh (operator: "attractive, colourful"): the page now
 *   has a gradient hero background, a pill tab bar, gradient-topped panel
 *   cards, gradient-filled trend charts and colour-tinted stat chips.  Gas
 *   Flow is the hero card.  PURELY cosmetic — every feed, poll, filter and
 *   calculation below is unchanged.
 */
import { useState, useEffect, useCallback, useRef } from "react";
import { useAuth } from "../context/AuthContext";
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, ReferenceArea,
} from "recharts";
import { LanRefreshSlot } from "../components/LanRefresh";
import { fmtDate } from "../utils/dateFmt";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const api = {
  async get(p, t) {
    const r = await fetch(p, { headers: t ? { Authorization: `Bearer ${t}` } : {} });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  },
};

function num(v, d = 1) { return v == null || isNaN(v) ? "—" : Number(v).toFixed(d); }

/* ── colour palette ───────────────────────────────────────────────────
 * One vivid two-stop gradient per metric, kept tasteful for a shop-floor
 * wallboard.  `stroke` is the trend line, `grad` the card's top strip and
 * the area fill. */
const C = {
  cur:  { stroke: "#2563eb", grad: ["#3b82f6", "#6366f1"], tint: "#2563eb" },
  volt: { stroke: "#ea580c", grad: ["#f59e0b", "#ea580c"], tint: "#ea580c" },
  gas:  { stroke: "#0d9488", grad: ["#14b8a6", "#06b6d4"], tint: "#0d9488" },
};
const PANEL = {
  background: "#fff", border: "1px solid #e8edf3", borderRadius: 16,
  boxShadow: "0 6px 22px rgba(15,23,42,.07)", overflow: "hidden", marginBottom: 20,
};
const TopStrip = ({ grad }) => (
  <div style={{ height: 5, background: `linear-gradient(90deg, ${grad[0]}, ${grad[1]})` }} />
);
const OK_GRN = "#16a34a", OK_RED = "#dc2626";

/* X-axis modes.  `key` is the field on each reading; `label` names the axis
 * in the tooltip.  Part count comes straight from the line counter at the
 * moment the arc dropped, so a gap in it just means the line was idle. */
const X_MODES = [
  { k: "weld_seq",   label: "Weld #",     tip: "Weld #" },
  { k: "part_count", label: "Part Count", tip: "Part" },
  { k: "ts",         label: "Time",       tip: "" },
];

function WeldChart({ title, paramKey, unit, readings, spec, palette, xMode, gid }) {
  const mode = X_MODES.find(m => m.k === xMode) || X_MODES[0];
  const data = readings.map(r => ({
    x: mode.k === "ts"
      ? (r.ts ? new Date(r.ts).toLocaleTimeString("en-GB", { hour12: false }) : "")
      : (r[mode.k] ?? ""),
    v: r[paramKey],
    ng: r.is_ng,
    peak: r.weld_peak_a,
    dur: r.weld_duration_s,
  }));
  const vals = data.map(d => d.v).filter(x => x != null);
  const latest = vals.length ? vals[vals.length - 1] : null;
  const inSpec = latest != null && spec && latest >= spec.min && latest <= spec.max;
  const pad = spec ? (spec.max - spec.min) * 0.6 + 1 : 1;
  const lo = spec ? Math.min(spec.min, ...(vals.length ? vals : [spec.min])) - pad : "auto";
  const hi = spec ? Math.max(spec.max, ...(vals.length ? vals : [spec.max])) + pad : "auto";
  const ngCount = data.filter(d => d.ng).length;
  const stroke = palette.stroke;

  return (
    <div style={PANEL}>
      <TopStrip grad={palette.grad} />
      <div style={{ padding: "16px 20px 18px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end",
                       marginBottom: 12, flexWrap: "wrap", gap: 10 }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span style={{ width: 11, height: 11, borderRadius: 3,
                             background: `linear-gradient(135deg, ${palette.grad[0]}, ${palette.grad[1]})` }} />
              <div style={{ fontSize: 13, fontWeight: 800, letterSpacing: ".05em",
                             textTransform: "uppercase", color: "#334155" }}>{title}</div>
            </div>
            <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 4 }}>
              Spec: {spec ? `${spec.min}–${spec.max} ${unit}` : "—"} · set {spec ? spec.set : "—"}{unit}
              {" · x-axis: "}<b style={{ color: "#475569" }}>{mode.label}</b>
              {ngCount > 0 && <span style={{ color: OK_RED, fontWeight: 700 }}> · {ngCount} out of spec</span>}
            </div>
          </div>
          <div style={{ textAlign: "right" }}>
            <span style={{ fontSize: 36, fontWeight: 800, fontFamily: "monospace",
                            color: latest == null ? "#94a3b8" : inSpec ? OK_GRN : OK_RED, lineHeight: 1 }}>
              {num(latest)}<span style={{ fontSize: 15, marginLeft: 3 }}>{unit}</span>
            </span>
            <div style={{ marginTop: 5 }}>
              <span style={{
                fontSize: 10, fontWeight: 800, padding: "3px 11px", borderRadius: 999,
                letterSpacing: ".04em",
                background: latest == null ? "#f1f5f9" : inSpec ? "rgba(22,163,74,.12)" : "rgba(220,38,38,.12)",
                color: latest == null ? "#64748b" : inSpec ? "#15803d" : "#b91c1c",
              }}>{latest == null ? "NO DATA" : inSpec ? "● IN SPEC" : "● OUT OF SPEC"}</span>
            </div>
          </div>
        </div>
        <ResponsiveContainer width="100%" height={240}>
          <AreaChart data={data} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={stroke} stopOpacity={0.30} />
                <stop offset="100%" stopColor={stroke} stopOpacity={0.02} />
              </linearGradient>
            </defs>
            <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" />
            <XAxis dataKey="x" tick={{ fontSize: 10, fill: "#94a3b8" }} minTickGap={24} />
            <YAxis domain={[lo, hi]} tick={{ fontSize: 10, fill: "#94a3b8" }} width={44}
                   allowDecimals={false} />
            <Tooltip
              formatter={(v, _n, p) => {
                const d = p && p.payload;
                const extra = d && d.peak != null ? `  (peak ${num(d.peak)} A, ${num(d.dur, 2)} s)` : "";
                return [`${num(v)} ${unit}${extra}`, title];
              }}
              labelFormatter={(l) => (mode.tip ? `${mode.tip} ${l}` : String(l))} />
            {spec && (
              <ReferenceArea y1={spec.min} y2={spec.max} fill={OK_GRN} fillOpacity={0.08}
                             ifOverflow="extendDomain" />
            )}
            <Area type="monotone" dataKey="v" stroke={stroke} strokeWidth={2.5}
                  fill={`url(#${gid})`} dot={false} isAnimationActive={false} connectNulls />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

/* 2026-09-21 — gas sensor on the PPI analog card at 192.168.32.52, channel 6
 * (Phase2/gas_poller.py reads it every 2 s into mes_gas_log).  It is its own
 * feed — not tied to a weld, station or the filters above — so the x-axis is
 * time and it shows the last 30 minutes.
 * 2026-09-22 — shown as "Gas Flow" with the sign flipped (operator): the card
 * reports flow as negative, so negative readings display positive and positive
 * readings negative.  Display only — the stored readings are unchanged. */
//  2026-10-05 — the real fix is in mes_weld_master: the gas channel now has
//  scale = -1, so NEW readings are stored the right way up.  Readings logged
//  before that are still negative, and gas flow can never physically be
//  negative, so take the magnitude: old rows and new rows both read correctly
//  and no historical row had to be rewritten.
//  2026-10-06 — plotting is now a rolling average so the pulse train reads as
//  a trend instead of a comb: see GAS_AVG_S / rollingAvg below.
const flip = (v) => (v == null || v === "" || isNaN(Number(v)) ? null : Math.abs(Number(v)));

/* 2026-10-06 — the channel pulses between 0 and ~16 L/min every couple of
 * seconds, so plotting the raw samples drew a solid comb that hid the trend.
 * The plotted line is now a ROLLING AVERAGE: each point is the mean of every
 * reading in the last GAS_AVG_S seconds, which averages the fast on/off pulse
 * down to the flow actually going through the line while keeping the shape of
 * the last 30 min.  The window is measured in TIME, not in samples, so it
 * stays a true 60 s average even when /api/weld/gas decimates a long window
 * down to ~900 points.  The big readout is the SAME average, i.e. the last
 * point on the line, and the raw instantaneous reading sits under it as
 * "now" so a real cut-off is still visible. */
const GAS_AVG_S = 60;
/* 2026-10-06 (2) — operator: machine display reads ~19 L/min, MES showed ~5.6.
 * Two causes.  (a) Units: card ch6 reports (mA - 4) = 0-16, saturating at
 * exactly 16 (= 20 mA = sensor F.S. 20 L/min), so it was ×1.25 low — fixed at
 * the source (Weld Master scale -1.25).  (b) The 60 s average counted the
 * zeros BETWEEN welds, so it showed flow × duty-cycle, not the flow the
 * machine display shows.  The average now uses only gas-ON samples (above
 * GAS_ON_MIN); a window with no gas at all plots 0.
 * The green band is the healthy shielding-gas range for MIG/MAG welding:
 * below ~12 L/min → porosity, above ~20 → turbulence pulls air in. */
const GAS_ON_MIN = 0.5;
const GAS_LO = 12, GAS_HI = 20;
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
      if (v <= GAS_ON_MIN) continue;
      sum += v; n++;
    }
    out.push(n ? sum / n : seen ? 0 : null);
  }
  return out;
}

function GasChart({ token }) {
  const [g, setG] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let alive = true;
    const pull = () => api.get("/api/weld/gas?minutes=30", token)
      .then(r => { if (alive) { setG(r); setErr(""); } })
      .catch(e => { if (alive) setErr(String((e && e.message) || e)); });
    pull();
    const t = setInterval(pull, 3000);
    return () => { alive = false; clearInterval(t); };
  }, [token]);

  const unit = (g && g.unit) || "";
  const series = ((g && g.readings) || []).map(r => ({
    t: r.ts ? new Date(r.ts).getTime() : null,
    x: r.ts ? new Date(r.ts).toLocaleTimeString("en-GB", { hour12: false }) : "",
    v: flip(r.v),
  }));
  const avg = rollingAvg(series, GAS_AVG_S);
  const data = series.map((d, i) => ({ x: d.x, v: avg[i] }));
  const latest = g ? flip(g.latest) : null;
  // 2026-10-06 — the card first showed the instantaneous reading as the big
  // number while the line was the 60 s average, so the two disagreed: a 0.4
  // L/min pulse sample sat next to a line running at ~6 and looked like a bug.
  // The big number is now the average as well — the last point of the line —
  // and the instantaneous reading stays underneath as "now" so an actual
  // cut-off still shows up.
  const avgLatest = avg.length ? avg[avg.length - 1] : null;
  const live = g && g.age_s != null && g.age_s <= 30;
  const badge = latest == null ? "NO DATA" : live ? "LIVE" : "NO NEW DATA";
  const outOfBand = avgLatest != null && avgLatest > 0 && (avgLatest < GAS_LO || avgLatest > GAS_HI);
  const bigColor = avgLatest == null ? "#94a3b8" : outOfBand ? OK_RED : C.gas.stroke;

  return (
    <div style={{ ...PANEL, border: "1px solid #cceee9",
                   boxShadow: "0 10px 30px rgba(13,148,136,.14)" }}>
      <TopStrip grad={C.gas.grad} />
      <div style={{ padding: "18px 22px 20px",
                     background: "linear-gradient(180deg, rgba(20,184,166,.06), rgba(255,255,255,0) 70%)" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end",
                       marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
              <span style={{ fontSize: 20 }}>🔥</span>
              <div style={{ fontSize: 15, fontWeight: 800, letterSpacing: ".03em",
                             color: "#0f766e" }}>Gas Flow
                <span style={{ fontSize: 11, fontWeight: 700, color: "#5eccc2", marginLeft: 7 }}>
                  · CH{(g && g.channel) || 6}</span>
              </div>
            </div>
            <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 5 }}>
              Card {(g && g.card) || "192.168.32.52"} · every {(g && g.every_s) || 2}s · last 30 min
              {" · line: "}<b style={{ color: C.gas.stroke }}>{GAS_AVG_S}s avg (gas on)</b>
              {" · healthy: "}<b style={{ color: OK_GRN }}>{GAS_LO}–{GAS_HI} {unit}</b>
              {latest != null && !live && g.age_s != null &&
                <span style={{ color: "#b45309", fontWeight: 700 }}> · last reading {Math.round(g.age_s / 60)} min ago</span>}
            </div>
          </div>
          <div style={{ textAlign: "right" }}>
            <span style={{ fontSize: 46, fontWeight: 800, fontFamily: "monospace",
                            color: bigColor, lineHeight: 1 }}>
              {num(avgLatest, 2)}<span style={{ fontSize: 17, marginLeft: 4 }}>{unit}</span>
            </span>
            <div style={{ marginTop: 6 }}>
              <span style={{
                fontSize: 10, fontWeight: 800, padding: "3px 12px", borderRadius: 999,
                letterSpacing: ".06em", display: "inline-flex", alignItems: "center", gap: 6,
                background: live ? "rgba(13,148,136,.14)" : "#f1f5f9",
                color: live ? "#0f766e" : "#64748b",
              }}>
                {live && <span style={{ width: 7, height: 7, borderRadius: 999, background: "#0d9488",
                                        boxShadow: "0 0 0 3px rgba(13,148,136,.25)" }} />}
                {badge}
              </span>
            </div>
            {latest != null && (
              <div style={{ fontSize: 10, color: "#94a3b8", marginTop: 5, fontFamily: "monospace" }}>
                now {num(latest, 2)} {unit}
              </div>
            )}
          </div>
        </div>
        {data.length === 0 ? (
          <div style={{ height: 240, display: "flex", alignItems: "center", justifyContent: "center",
                         color: "#94a3b8", fontSize: 13, textAlign: "center" }}>
            {/404/.test(err)
              ? "The gas feed starts after the next MES-API restart."
              : err ? `Gas feed not reachable (${err}).` : "Waiting for gas readings…"}
          </div>
        ) : (
          <ResponsiveContainer width="100%" height={252}>
            <AreaChart data={data} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
              <defs>
                <linearGradient id="gasFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#14b8a6" stopOpacity={0.38} />
                  <stop offset="100%" stopColor="#06b6d4" stopOpacity={0.03} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" />
              <XAxis dataKey="x" tick={{ fontSize: 10, fill: "#94a3b8" }} minTickGap={24} />
              <YAxis domain={[0, (max) => Math.max(GAS_HI + 5, Math.ceil(max || 0))]}
                     tick={{ fontSize: 10, fill: "#94a3b8" }} width={44} />
              <ReferenceArea y1={GAS_LO} y2={GAS_HI} fill={OK_GRN} fillOpacity={0.12}
                             stroke={OK_GRN} strokeOpacity={0.35} strokeDasharray="4 3" ifOverflow="extendDomain" />
              <Tooltip formatter={(v) => [`${num(v, 2)} ${unit}`.trim(), `${GAS_AVG_S}s average (gas on)`]} />
              <Area type="monotone" dataKey="v" stroke={C.gas.stroke} strokeWidth={2.5}
                    fill="url(#gasFill)" dot={false} isAnimationActive={false} connectNulls />
            </AreaChart>
          </ResponsiveContainer>
        )}
      </div>
    </div>
  );
}

const LBL = {
  fontSize: 10, fontWeight: 700, letterSpacing: ".1em",
  textTransform: "uppercase", color: "#64748b",
};
const SEL = {
  padding: "8px 12px", borderRadius: 9, border: "1.5px solid #e2e8f0",
  fontSize: 13, background: "#fff", minWidth: 118, maxWidth: "100%",
  color: "#0f172a", cursor: "pointer",
};

function Field({ label, children }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6, minWidth: 0, maxWidth: "100%" }}>
      <label style={LBL}>{label}</label>
      {children}
    </div>
  );
}

/* 2026-10-13 — per-CYCLE weld current (YMC Recliner RC-01 etc.), by date +
 * shift, like the Y17 air-flow Cycles tab.  Reads /api/weld/current-cycles. */
function CStat({ label, value, color }) {
  const c = color || "#0f172a";
  return (
    <div style={{
      background: `linear-gradient(135deg, ${c}14, ${c}04)`,
      border: `1px solid ${c}2b`, borderRadius: 14, padding: "12px 16px", minWidth: 118,
    }}>
      <div style={{ fontSize: 10, fontWeight: 800, letterSpacing: ".08em",
                     color: c, opacity: .8, textTransform: "uppercase" }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 800, color: c, fontFamily: "monospace",
                     lineHeight: 1.1, marginTop: 3 }}>{value}</div>
    </div>
  );
}
function CurrentCyclesTab({ token }) {
  const [stations, setStations] = useState([]);
  const [station, setStation] = useState("");
  const [date, setDate] = useState("");
  const [shift, setShift] = useState("");
  const [d, setD] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    api.get("/api/weld/master", token)
      .then(r => {
        const s = (r.rows || []).filter(x => String(x.signal || "current").toLowerCase() === "current");
        setStations(s);
        if (!station && s[0]) setStation(s[0].station);
      }).catch(() => {});
  }, [token]);

  // 2026-11-18 — only the newest request may fill the table (a slow older
  // reply must not overwrite a newer date / shift), and a failed load keeps
  // the date list so a date can still be picked.
  const [err, setErr] = useState("");
  const reqId = useRef(0);
  const load = useCallback(() => {
    if (!station) return;
    const my = ++reqId.current;
    setLoading(true);
    setErr("");
    const q = new URLSearchParams({ station });
    if (date) q.set("date", date);
    if (shift) q.set("shift", shift);
    api.get(`/api/weld/current-cycles?${q.toString()}`, token)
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

  const rows = (d && d.rows) || [];
  const dates0 = (d && d.dates) || [];
  const dates = date && !dates0.includes(date) ? [date, ...dates0] : dates0;
  const okCnt = rows.filter(r => !r.is_ng).length;
  const ngCnt = rows.length - okCnt;
  const mean = (key) => { const v = rows.map(r => r[key]).filter(x => x != null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
  const avgCur = mean("cur_avg"), avgCT = mean("ct"), avgGas = mean("gas_avg");

  const TH = { textAlign: "left", padding: "9px 10px", fontSize: 11, fontWeight: 800, color: "#475569",
               borderBottom: "2px solid #e2e8f0", textTransform: "uppercase", whiteSpace: "nowrap",
               background: "#f8fafc" };
  const TD = { padding: "7px 10px", fontSize: 12.5, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };
  const SELc = { padding: "8px 12px", borderRadius: 9, border: "1.5px solid #e2e8f0", fontSize: 13, background: "#fff", maxWidth: "100%", cursor: "pointer" };
  const L = { display: "flex", flexDirection: "column", gap: 6, fontSize: 11, fontWeight: 700, color: "#64748b" };

  if (!stations.length) {
    return <div style={{ ...PANEL, padding: 50, textAlign: "center", color: "#94a3b8", marginBottom: 0 }}>
      No weld-current station configured yet (add one in Quality Panel → Weld Master).</div>;
  }
  return (
    <div>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 16 }}>
        <label style={L}>Station<select style={SELc} value={station} onChange={e => { setStation(e.target.value); setDate(""); setD(null); }}>
          {stations.map(s => <option key={s.id} value={s.station}>{s.station}{s.line_name ? ` — ${s.line_name}` : ""}</option>)}</select></label>
        <label style={L}>Date<select style={SELc} value={date} onChange={e => setDate(e.target.value)}>
          {dates.length === 0 && <option value="">—</option>}
          {dates.map(dt => <option key={dt} value={dt}>{fmtDate(dt)}</option>)}</select></label>
        <label style={L}>Shift<select style={SELc} value={shift} onChange={e => setShift(e.target.value)}>
          <option value="">All</option><option value="A">A</option><option value="B">B</option></select></label>
        <button onClick={load} style={{ padding: "9px 18px", borderRadius: 9, border: "none",
          background: "linear-gradient(135deg,#3b82f6,#6366f1)", color: "#fff", fontWeight: 700, fontSize: 13,
          cursor: "pointer", boxShadow: "0 3px 10px rgba(59,130,246,.3)" }}>Refresh</button>
      </div>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 14 }}>
        <CStat label="Cycles" value={rows.length} color="#475569" />
        <CStat label="OK" value={okCnt} color={OK_GRN} />
        <CStat label="NG" value={ngCnt} color={ngCnt ? OK_RED : "#64748b"} />
        <CStat label="Avg current (A)" value={avgCur == null ? "—" : avgCur.toFixed(0)} color={C.cur.tint} />
        <CStat label="Avg CT (s)" value={avgCT == null ? "—" : avgCT.toFixed(1)} color="#7c3aed" />
        <CStat label="Avg gas" value={avgGas == null ? "—" : avgGas.toFixed(1)} color={C.gas.tint} />
      </div>
      <div style={{ ...PANEL, overflowX: "auto", marginBottom: 0 }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }}>
          <thead><tr>
            <th style={TH}>Time</th><th style={TH}>Part #</th><th style={TH}>Shift</th><th style={TH}>CT (s)</th>
            <th style={TH}>Welds</th><th style={TH}>Cur avg (A)</th><th style={TH}>Peak (A)</th>
            <th style={TH}>Gas avg</th><th style={TH}>Gas max</th><th style={TH}>OK/NG</th>
          </tr></thead>
          <tbody>
            {loading && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={10}>Loading…</td></tr>}
            {!loading && err && <tr><td style={{ ...TD, color: OK_RED, fontWeight: 700 }} colSpan={10}>{err}</td></tr>}
            {!loading && !err && rows.length === 0 && <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={10}>No cycles for this date / shift.</td></tr>}
            {!loading && rows.map((r, i) => (
              <tr key={i} style={{ background: r.is_ng ? "rgba(220,38,38,.05)" : (i % 2 ? "#fbfcfe" : "transparent") }}>
                <td style={{ ...TD, fontFamily: "monospace", whiteSpace: "nowrap" }}>{r.ts ? r.ts.slice(11, 19) : "—"}</td>
                <td style={{ ...TD, fontFamily: "monospace" }}>{r.part == null ? "—" : r.part}</td>
                <td style={TD}>{r.shift || "—"}</td>
                <td style={TD}>{r.ct == null ? "—" : r.ct}</td>
                <td style={TD}>{r.welds}</td>
                <td style={{ ...TD, fontWeight: 700, color: C.cur.tint }}>{r.cur_avg == null ? "—" : r.cur_avg}</td>
                <td style={TD}>{r.peak == null ? "—" : r.peak}</td>
                <td style={{ ...TD, fontWeight: 700, color: C.gas.tint }}>{r.gas_avg == null ? "—" : r.gas_avg}</td>
                <td style={TD}>{r.gas_max == null ? "—" : r.gas_max}</td>
                <td style={TD}>{r.is_ng ? <span style={{ color: OK_RED, fontWeight: 800 }}>NG</span> : <span style={{ color: OK_GRN, fontWeight: 700 }}>OK</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > 0 && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 8 }}>
        Current = welds in each cycle's window (cycle start → end). Newest first, every cycle of the selected date / shift. A date runs 08:30 → 08:30 next morning.</div>}
    </div>
  );
}

export default function WeldMonitor() {
  const { token, theme, user } = useAuth();
  const [tab, setTab] = useState("robot");
  const [station, setStation] = useState("");
  const [xMode, setXMode] = useState("weld_seq");
  // filters — "" means "all"
  const [f, setF] = useState({ date: "", shift: "", zone: "", line_id: "", machine: "" });
  const [opts, setOpts] = useState({ stations: [], zones: [], machines: [], shifts: [], dates: [], lines: [] });
  const [live, setLive] = useState({ readings: [], spec: null, stations: [], station: null });

  useEffect(() => { document.title = "Weld Monitor"; }, []);

  // dropdown options — refreshed occasionally, they change slowly
  useEffect(() => {
    if (tab !== "robot") return;
    const pull = () => api.get("/api/weld/filters?weld_type=robot", token)
      .then(setOpts).catch(() => {});
    pull();
    const t = setInterval(pull, 60000);
    return () => clearInterval(t);
  }, [tab, token]);

  const load = useCallback(() => {
    if (tab !== "robot") return;
    const q = new URLSearchParams({ weld_type: "robot", limit: "200" });
    if (station)   q.set("station", station);
    if (f.date)    q.set("date", f.date);
    if (f.shift)   q.set("shift", f.shift);
    if (f.zone)    q.set("zone", f.zone);
    if (f.line_id) q.set("line_id", f.line_id);
    if (f.machine) q.set("machine", f.machine);
    api.get(`/api/weld/live?${q.toString()}`, token)
      .then(d => { setLive(d); if (!station && d.station) setStation(d.station); })
      .catch(() => {});
  }, [tab, station, f, token]);

  useEffect(() => { load(); const t = setInterval(load, 3000); return () => clearInterval(t); }, [load]);

  // 16-Nov-2026 — zone → line → machine: each list follows the one before it.
  const set = (k, v) => setF(p => ({ ...p, [k]: v,
                                     ...(k === "zone" ? { line_id: "", machine: "" } : {}),
                                     ...(k === "line_id" ? { machine: "" } : {}) }));
  const combos = opts.combos || [];
  const lineOpts = f.zone
    ? (opts.lines || []).filter(l => combos.some(c => c.zone === f.zone && String(c.line_id) === String(l.id)))
    : (opts.lines || []);
  const machineOpts = (f.zone || f.line_id)
    ? [...new Set(combos.filter(c => (!f.zone || c.zone === f.zone)
                                  && (!f.line_id || String(c.line_id) === String(f.line_id)))
                        .map(c => c.machine).filter(Boolean))].sort()
    : (opts.machines || []);
  const clear = () => setF({ date: "", shift: "", zone: "", line_id: "", machine: "" });
  const anyFilter = Object.values(f).some(Boolean);

  const accent = (theme && theme.accent) || "#7c3aed";
  const gradient = (theme && theme.gradient) || "linear-gradient(90deg,#7c3aed,#a855f7,#c084fc)";
  const TABS = [
    { k: "robot",      label: "Robot Welding",      icon: "⚡" },
    { k: "projection", label: "Projection Welding", icon: "🔩" },
    { k: "cycles",     label: "Cycles",             icon: "🔁" },
  ];

  return (
    <div style={{ minHeight: "100vh", fontFamily: "'Barlow',sans-serif", paddingBottom: 60,
                   background: "linear-gradient(180deg,#f6f8fc 0%,#eef2f9 42%,#f6f8fc 100%)" }}>
      {/* Header — PageTopbar look-alike: centred two-tone title + gradient underline,
          LAN Refresh slot on the right (see page-header-format rule). */}
      <div style={{ background: "#fff", borderBottom: "1px solid #e2e8f0", padding: "0 40px 0 88px",
                     height: 60, display: "flex", alignItems: "center", position: "sticky", top: 0, zIndex: 100,
                     boxShadow: "0 1px 3px rgba(0,0,0,.06)" }}>
        <div style={{ position: "absolute", bottom: 0, left: 0, right: 0, height: 2, background: gradient }} />
        <div style={{ position: "absolute", left: "50%", transform: "translateX(-50%)",
                       fontFamily: "'Barlow Condensed',sans-serif", fontSize: 34, fontWeight: 800,
                       color: "#0f172a", letterSpacing: "-.01em", pointerEvents: "none" }}>
          ⚡ Weld <span style={{ color: accent }}>Monitor</span>
        </div>
        {/* 2026-11-22 — LAN app: Refresh here, in the header (renders nothing on the website); the
            "Signed in as" pill is hidden in the LAN app (data-lan-hide) so it cannot run into the title */}
        <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 10, position: "relative", zIndex: 1 }}>
          {user?.username && (
            <div data-lan-hide style={{ fontSize: 12, color: "#64748b" }}>
              Signed in as <b style={{ color: "#0f172a" }}>{user.username}</b>
            </div>
          )}
          <LanRefreshSlot />
        </div>
      </div>

      <div style={{ maxWidth: 1180, margin: "0 auto", padding: "26px 40px 0" }}>
        {/* tabs — pill style, accent gradient on the active one */}
        <div style={{ display: "flex", gap: 8, marginBottom: 22, background: "#fff",
                       borderRadius: 14, border: "1px solid #e8edf3", padding: 6,
                       boxShadow: "0 4px 16px rgba(15,23,42,.05)", flexWrap: "wrap" }}>
          {TABS.map(t => {
            const on = tab === t.k;
            return (
              <button key={t.k} onClick={() => setTab(t.k)} style={{
                flex: "1 1 160px", padding: "11px 18px", fontFamily: "'Barlow',sans-serif",
                fontSize: 14, fontWeight: 700, cursor: "pointer", border: "none", borderRadius: 10,
                display: "flex", alignItems: "center", justifyContent: "center", gap: 8,
                transition: "all .15s",
                background: on ? gradient : "transparent",
                color: on ? "#fff" : "#64748b",
                boxShadow: on ? "0 4px 12px rgba(124,58,237,.28)" : "none",
              }}>
                <span style={{ fontSize: 15 }}>{t.icon}</span>{t.label}
              </button>
            );
          })}
        </div>

        {tab === "robot" && (
          <>
            <div style={{ background: "#fff", border: "1px solid #e8edf3", borderRadius: 14,
                           padding: "16px 18px", marginBottom: 18, display: "flex",
                           gap: 14, alignItems: "flex-end", flexWrap: "wrap",
                           boxShadow: "0 4px 16px rgba(15,23,42,.05)" }}>
              <Field label="Station">
                <select value={station} onChange={e => setStation(e.target.value)} style={SEL}>
                  {(live.stations || []).map(s => <option key={s} value={s}>{s}</option>)}
                  {(!live.stations || !live.stations.length) && <option value="">— none —</option>}
                </select>
              </Field>
              <Field label="Date">
                <select value={f.date} onChange={e => set("date", e.target.value)} style={SEL}>
                  <option value="">All dates</option>
                  {(opts.dates || []).map(d => <option key={d} value={d}>{fmtDate(d)}</option>)}
                </select>
              </Field>
              <Field label="Shift">
                <select value={f.shift} onChange={e => set("shift", e.target.value)} style={SEL}>
                  <option value="">All shifts</option>
                  {(opts.shifts || []).map(s => <option key={s} value={s}>{s}</option>)}
                </select>
              </Field>
              <Field label="Zone">
                <ZoneSelect value={f.zone} onChange={e => set("zone", e.target.value)} style={SEL}>
                  <option value="">All zones</option>
                  {(opts.zones || []).map(z => <option key={z} value={z}>{z}</option>)}
                </ZoneSelect>
              </Field>
              <Field label="Line">
                <select value={f.line_id} onChange={e => set("line_id", e.target.value)} style={SEL} disabled={!f.zone}>
                  <option value="">{f.zone ? "All lines" : "All lines (pick a zone)"}</option>
                  {lineOpts.map(l => <option key={l.id} value={l.id}>{l.line_name || l.line_code}</option>)}
                </select>
              </Field>
              <Field label="Machine">
                <select value={f.machine} onChange={e => set("machine", e.target.value)} style={SEL} disabled={!f.line_id}>
                  <option value="">{f.line_id ? "All machines" : "All (pick a line)"}</option>
                  {machineOpts.map(m => <option key={m} value={m}>{m}</option>)}
                </select>
              </Field>
              <Field label="X-Axis">
                <select value={xMode} onChange={e => setXMode(e.target.value)} style={SEL}>
                  {X_MODES.map(m => <option key={m.k} value={m.k}>{m.label}</option>)}
                </select>
              </Field>
              {anyFilter && (
                <button onClick={clear} style={{
                  padding: "8px 14px", borderRadius: 9, border: "1.5px solid #fecaca",
                  background: "#fef2f2", color: "#b91c1c", fontSize: 12, fontWeight: 700,
                  cursor: "pointer",
                }}>Clear filters</button>
              )}
              <div style={{ fontSize: 12, color: "#94a3b8", marginLeft: "auto", paddingBottom: 8 }}>
                {live.count || 0} welds · live (3s) · last #{live.latest?.weld_seq ?? "—"}
                {live.latest?.part_count != null && ` · part ${live.latest.part_count}`}
              </div>
            </div>

            {(!live.readings || live.readings.length === 0) ? (
              <div style={{ ...PANEL, padding: 60, textAlign: "center", color: "#94a3b8" }}>
                {anyFilter ? "No welds match these filters." : "Waiting for weld readings…"}
              </div>
            ) : (
              <>
                <WeldChart title="Weld Current" paramKey="weld_current" unit="A"
                           readings={live.readings} spec={live.spec?.current} palette={C.cur}
                           xMode={xMode} gid="curFill" />
                <WeldChart title="Weld Voltage" paramKey="weld_voltage" unit="V"
                           readings={live.readings} spec={live.spec?.voltage} palette={C.volt}
                           xMode={xMode} gid="voltFill" />
              </>
            )}
            <GasChart token={token} />
          </>
        )}

        {tab === "projection" && (
          <div style={{ ...PANEL, padding: 60, textAlign: "center", color: "#94a3b8" }}>
            <div style={{ fontSize: 40, marginBottom: 10 }}>🔩</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: "#475569" }}>Projection Welding</div>
            <div style={{ fontSize: 13, marginTop: 6 }}>
              Add a projection-welding station in Quality Panel → Weld Master and its
              live Current / Voltage charts appear here.
            </div>
          </div>
        )}

        {tab === "cycles" && <CurrentCyclesTab token={token} />}
      </div>
    </div>
  );
}

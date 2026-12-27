/**
 * Production → Load Capacity  (11-Dec-2026)
 *
 * Operator: "agar mera loss hai aur maine production bana ke cover kiya hai to uska matlab hai ki capacity improve
 * ho sakti hai us line ki — ek new page bana de Load Capacity ke naam se, jisme har zone / line ka capacity
 * improvement ka data aayega".  Choices: every shift counts; each loss type shown separately; lost time turns into
 * parts at the cycle time the line really ran that shift (/api/reports/load-capacity).
 *
 * Per zone and line: plan, actual, running CT, time lost, the extra parts that time could have made (per loss type
 * and in total), capacity = actual + extra, and the improvement %.  A line opens into its shifts.  The server fills
 * its day cache in steps; the page shows the progress and asks again until the numbers are ready.
 */
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import DateInput from "../components/DateInput";
import { fmtDate } from "../utils/dateFmt";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

const th = { padding: "8px 9px", fontWeight: 800, color: "#334155", whiteSpace: "nowrap", textAlign: "right",
             background: "#f1f5f9", borderBottom: "1px solid #e2e8f0", position: "sticky", top: 0, zIndex: 1, fontSize: 12 };
const td = { padding: "7px 9px", borderBottom: "1px solid #f1f5f9", textAlign: "right", whiteSpace: "nowrap",
             fontVariantNumeric: "tabular-nums" };
const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 14, marginBottom: 14 };
const lbl = { fontSize: 11, fontWeight: 800, color: "#475569", display: "block", marginBottom: 4, letterSpacing: ".04em" };
const inp = { padding: "7px 10px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: 13, background: "#fff",
              boxSizing: "border-box", height: 36 };
const btn = (bg, fg = "#fff") => ({ padding: "7px 14px", borderRadius: 8, border: "none", background: bg, color: fg,
                                    fontWeight: 800, fontSize: 13, cursor: "pointer", height: 36 });
const BLUE = "#2563eb";

const n0 = (v) => (v == null ? "—" : Number(v).toLocaleString("en-IN"));
const hm = (s) => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
                    return h ? `${h} h ${String(m).padStart(2, "0")} m` : `${m} m`; };
const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
function prodDay() {                       // production day: 08:30 → 08:30
  const d = new Date();
  if (d.getHours() < 8 || (d.getHours() === 8 && d.getMinutes() < 30)) d.setDate(d.getDate() - 1);
  return d;
}

function Tile({ label, value, sub, tone }) {
  return (
    <div style={{ ...card, marginBottom: 0, padding: "12px 14px", minWidth: 150, flex: "1 1 150px" }}>
      <div style={{ fontSize: 11, fontWeight: 800, color: "#64748b", letterSpacing: ".05em", textTransform: "uppercase" }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 900, color: tone || "#0f172a", marginTop: 4, fontVariantNumeric: "tabular-nums" }}>{value}</div>
      {sub ? <div style={{ fontSize: 12, color: "#64748b", marginTop: 2 }}>{sub}</div> : null}
    </div>
  );
}

/* extra parts of one loss type, with the lost time under it; the line's biggest one in bold */
function KindCell({ parts, secs, top }) {
  if (!secs) return <td style={{ ...td, color: "#cbd5e1" }}>—</td>;
  return (
    <td style={td} title={`${hm(secs)} lost → about ${n0(parts)} parts`}>
      <div style={{ fontWeight: top ? 900 : 600, color: top ? BLUE : "#0f172a" }}>{n0(parts)}</div>
      <div style={{ fontSize: 10.5, color: "#94a3b8" }}>{hm(secs)}</div>
    </td>
  );
}

function PctBar({ pct, max }) {
  if (pct == null) return <span style={{ color: "#94a3b8" }}>—</span>;
  const w = max > 0 ? Math.max(2, Math.round((pct / max) * 70)) : 0;
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, justifyContent: "flex-end" }}>
      <span style={{ display: "inline-block", width: 70, height: 8, background: "#eef2f7", borderRadius: 4, overflow: "hidden" }}>
        <span style={{ display: "block", width: w, height: 8, background: BLUE, borderRadius: 4 }} />
      </span>
      <b style={{ minWidth: 44, textAlign: "right" }}>+{pct}%</b>
    </span>
  );
}

function Row({ r, kinds, maxPct, open, onToggle, level }) {
  const top = kinds.reduce((a, k) => (r.extra[k] > (r.extra[a] || 0) ? k : a), kinds[0]);
  const isZone = level === "zone";
  return (
    <tr data-lc-row={r.line_name || r.zone} onClick={onToggle}
        style={{ cursor: onToggle ? "pointer" : "default", background: isZone ? "#f8fafc" : open ? "#eff6ff" : "#fff" }}>
      <td style={{ ...td, textAlign: "left", fontWeight: 800, color: isZone ? "#1e3a8a" : "#0f172a", position: "sticky", left: 0,
                   background: isZone ? "#f8fafc" : open ? "#eff6ff" : "#fff", zIndex: 1 }}>
        {onToggle ? <span style={{ color: "#94a3b8", marginRight: 6 }}>{open ? "▾" : "▸"}</span> : null}
        {isZone ? r.zone : r.line_name}
      </td>
      <td style={td}>{r.shifts}</td>
      <td style={td}><span title="Shifts where the plan was met">{r.plan_met} / {r.shifts}</span></td>
      <td style={td}>{n0(r.plan)}</td>
      <td style={{ ...td, fontWeight: 700 }}>{n0(r.actual)}</td>
      <td style={td}>{r.running_ct != null ? `${r.running_ct} s` : "—"}</td>
      <td style={td}>{hm(r.loss_total)}</td>
      {kinds.map(k => <KindCell key={k} parts={r.extra[k]} secs={r.loss[k]} top={k === top && r.extra[k] > 0} />)}
      <td style={{ ...td, fontWeight: 900, color: BLUE }}>{n0(r.extra_total)}</td>
      <td style={{ ...td, fontWeight: 700 }}>{n0(r.capacity)}</td>
      <td style={td}><PctBar pct={r.improve_pct} max={maxPct} /></td>
    </tr>
  );
}

function Detail({ line, kinds, maxPct }) {
  return line.detail.slice().reverse().map((d, i) => {
    if (d.ran === false) {                       // under 10 % of the plan: the line was not run (left out of the totals)
      return (
        <tr key={i} data-lc-shift data-lc-notrun style={{ background: "#fbfdff", color: "#94a3b8" }}>
          <td style={{ ...td, textAlign: "left", paddingLeft: 30, position: "sticky", left: 0, background: "#fbfdff", zIndex: 1 }}>
            {fmtDate(d.date)} · {d.shift}
          </td>
          <td style={td} />
          <td style={td}><span title="Fewer OK parts than 10 % of the plan: the line was not run this shift, so it is left out of every total"
                               style={{ background: "#f1f5f9", color: "#64748b", borderRadius: 99, padding: "1px 8px", fontSize: 11, fontWeight: 800 }}>NOT RUN</span></td>
          <td style={td}>{n0(d.plan)}</td>
          <td style={td}>{n0(d.actual)}</td>
          <td style={td} colSpan={kinds.length + 5}>
            <span style={{ fontSize: 11.5 }}>under 10 % of the plan: not counted ({hm(d.loss_total)} booked as loss)</span>
          </td>
        </tr>
      );
    }
    const top = kinds.reduce((a, k) => (d.extra[k] > (d.extra[a] || 0) ? k : a), kinds[0]);
    return (
      <tr key={i} data-lc-shift style={{ background: "#fbfdff" }}>
        <td style={{ ...td, textAlign: "left", paddingLeft: 30, color: "#475569", position: "sticky", left: 0, background: "#fbfdff", zIndex: 1 }}>
          {fmtDate(d.date)} · {d.shift}
        </td>
        <td style={td} />
        <td style={td}>
          {d.plan_met ? <span style={{ background: "#dcfce7", color: "#15803d", borderRadius: 99, padding: "1px 8px", fontSize: 11, fontWeight: 800 }}>MET</span>
                      : <span style={{ color: "#94a3b8", fontSize: 11 }}>not met</span>}
        </td>
        <td style={td}>{n0(d.plan)}</td>
        <td style={{ ...td, fontWeight: 700 }}>{n0(d.actual)}</td>
        <td style={td}>{d.running_ct != null ? `${d.running_ct} s` : "—"}</td>
        <td style={td}>{hm(d.loss_total)}</td>
        {kinds.map(k => <KindCell key={k} parts={d.extra[k]} secs={d.loss[k]} top={k === top && d.extra[k] > 0} />)}
        <td style={{ ...td, fontWeight: 900, color: BLUE }}>{n0(d.extra_total)}</td>
        <td style={td}>{n0(d.capacity)}</td>
        <td style={td}><PctBar pct={d.improve_pct} max={maxPct} /></td>
      </tr>
    );
  });
}

export default function LoadCapacity() {
  const { token } = useAuth();
  const today = prodDay();
  const weekAgo = new Date(today); weekAgo.setDate(weekAgo.getDate() - 6);
  const [from, setFrom] = useState(ymd(weekAgo));
  const [to, setTo] = useState(ymd(today));
  const [zone, setZone] = useState("");
  const [lineId, setLineId] = useState("");
  const [shift, setShift] = useState("ALL");
  const [data, setData] = useState(null);
  const [picks, setPicks] = useState({ zones: [], lines: [] });
  const [prog, setProg] = useState(null);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState({});
  const seq = useRef(0);

  const load = async () => {
    if (!from || !to) return;
    const my = ++seq.current;
    setLoading(true); setErr(null); setProg(null);
    const q = new URLSearchParams({ date_from: from, date_to: to, shift });
    if (zone) q.set("zone", zone);
    if (lineId) q.set("line_id", lineId);
    try {
      for (let round = 0; round < 40; round++) {
        const r = await api.get(`/api/reports/load-capacity?${q}`, token);
        if (my !== seq.current) return;
        if (r.pending_days) { setProg({ done: r.done_days, of: r.days }); continue; }
        setData(r); setProg(null);
        if (r.picks) setPicks(r.picks);
        break;
      }
    } catch (e) {
      if (my === seq.current) setErr(e?.message || "Could not load");
    } finally {
      if (my === seq.current) setLoading(false);
    }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [from, to, zone, lineId, shift]);

  const kinds = data?.kinds || [];
  const T = data?.totals;
  const zLines = useMemo(() => picks.lines.filter(l => !zone || l.zone === zone), [picks, zone]);
  const maxPct = useMemo(() => Math.max(0, ...(data?.zones || []).flatMap(z => z.lines.map(l => l.improve_pct || 0))), [data]);
  const lostKinds = T ? kinds.filter(k => (T.loss[k] || 0) > 0).sort((a, b) => T.extra[b] - T.extra[a]) : [];

  return (
    <div style={{ background: "#f8fafc", minHeight: "100%" }}>
      <PageTopbar leading="Load" accent="Capacity" />
      <div style={{ padding: "16px 18px", maxWidth: 1700, margin: "0 auto" }}>
        <div style={{ fontSize: 12.5, color: "#475569", marginBottom: 12, lineHeight: 1.5 }}>
          Time a line lost in a shift could have made more parts at the speed the line really ran. <b>Extra parts</b> =
          time lost ÷ that shift's running cycle time; <b>capacity</b> = actual + extra parts. Every shift counts, each
          loss type is shown on its own (the same losses as Historical → Losses). A shift that made less than 10 % of its
          plan was not run and is left out. Production day 08:30 → 08:30.
        </div>

        <div style={{ ...card, display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}>
          <div><span style={lbl}>FROM</span><DateInput value={from} onChange={e => setFrom(e.target.value)} style={{ ...inp, width: 150 }} /></div>
          <div><span style={lbl}>TO</span><DateInput value={to} onChange={e => setTo(e.target.value)} style={{ ...inp, width: 150 }} /></div>
          <div><span style={lbl}>ZONE</span>
            <ZoneSelect data-lc-zone value={zone} onChange={e => { setZone(e.target.value); setLineId(""); }} style={{ ...inp, width: 170 }}>
              <option value="">All zones</option>
              {picks.zones.map(z => <option key={z} value={z}>{z}</option>)}
            </ZoneSelect></div>
          <div><span style={lbl}>LINE</span>
            <select data-lc-line value={lineId} onChange={e => setLineId(e.target.value)} style={{ ...inp, width: 170 }}>
              <option value="">All lines</option>
              {zLines.map(l => <option key={l.id} value={l.id}>{l.line_name}</option>)}
            </select></div>
          <div><span style={lbl}>SHIFT</span>
            <select data-lc-shiftsel value={shift} onChange={e => setShift(e.target.value)} style={{ ...inp, width: 110 }}>
              <option value="ALL">Both</option><option value="A">A</option><option value="B">B</option>
            </select></div>
          <button onClick={load} style={btn("#1e3a8a")}>{loading ? "Loading…" : "Show"}</button>
          {prog && (
            <div data-lc-progress style={{ flex: "1 1 220px", minWidth: 200 }}>
              <div style={{ fontSize: 12, color: "#475569", marginBottom: 4 }}>Preparing the loss data: {prog.done} of {prog.of} days</div>
              <div style={{ height: 8, background: "#e2e8f0", borderRadius: 4, overflow: "hidden" }}>
                <div style={{ width: `${Math.round((prog.done / Math.max(1, prog.of)) * 100)}%`, height: 8, background: BLUE }} />
              </div>
            </div>
          )}
        </div>

        {err && <div style={{ ...card, color: "#b91c1c", fontWeight: 700 }}>{err}</div>}

        {T && (
          <div data-lc-tiles style={{ display: "flex", gap: 12, flexWrap: "wrap", marginBottom: 14 }}>
            <Tile label="Actual parts" value={n0(T.actual)} sub={`plan ${n0(T.plan)} · plan met in ${T.plan_met} of ${T.shifts} shifts run`} />
            <Tile label="Time lost" value={hm(T.loss_total)} sub={lostKinds.length ? `most: ${lostKinds[0]}` : ""} />
            <Tile label="Extra parts possible" value={n0(T.extra_total)} tone={BLUE} sub="at each shift's running CT" />
            <Tile label="Capacity" value={n0(T.capacity)} sub="actual + extra" />
            <Tile label="Improvement" value={T.improve_pct != null ? `+${T.improve_pct}%` : "—"} tone={BLUE} sub={`${fmtDate(data.date_from)} → ${fmtDate(data.date_to)}`} />
          </div>
        )}

        {data && (
          <div style={card}>
            <div style={{ overflowX: "auto", maxHeight: "70vh", overflowY: "auto", border: "1px solid #e2e8f0", borderRadius: 10 }}>
              <table data-lc-table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                <thead><tr>
                  <th style={{ ...th, textAlign: "left", left: 0, zIndex: 3 }}>Zone / line</th>
                  <th style={th}>Shifts</th><th style={th}>Plan met</th><th style={th}>Plan</th><th style={th}>Actual</th>
                  <th style={th}>Running CT</th><th style={th}>Time lost</th>
                  {kinds.map(k => <th key={k} style={th} title={`Extra parts the ${k} time could have made`}>{k}</th>)}
                  <th style={{ ...th, color: BLUE }}>Extra parts</th><th style={th}>Capacity</th><th style={th}>Improvement</th>
                </tr></thead>
                <tbody>
                  {(data.zones || []).map(z => (
                    <Fragment key={z.zone}>
                      <Row r={z} kinds={kinds} maxPct={maxPct} level="zone" />
                      {z.lines.map(l => (
                        <Fragment key={l.line_id}>
                          <Row r={l} kinds={kinds} maxPct={maxPct} open={!!open[l.line_id]}
                               onToggle={() => setOpen(o => ({ ...o, [l.line_id]: !o[l.line_id] }))} />
                          {open[l.line_id] && <Detail line={l} kinds={kinds} maxPct={maxPct} />}
                        </Fragment>
                      ))}
                    </Fragment>
                  ))}
                  {!(data.zones || []).length && (
                    <tr><td style={{ ...td, textAlign: "left", color: "#64748b", padding: 18 }} colSpan={10 + kinds.length}>No shift in this period.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 8 }}>
              Tap a line for its shifts. Each loss column = the extra parts that loss's time could have made (time lost
              under it); the biggest one of a row is in blue. Running CT = average of the shift's cycles up to 2 × ideal CT
              (a longer cycle holds a stop, already counted as a loss).
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

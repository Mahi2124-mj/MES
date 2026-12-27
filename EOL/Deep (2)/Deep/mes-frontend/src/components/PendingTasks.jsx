/**
 * Supervisor dashboard → "Pending Tasks" (2026-11-19).
 * Everything still open on the Control Board side (/api/control-board/pending-tasks):
 * 4M Change Control, Operator Visualization, Change Information Note, Breakdown
 * Slip and Retro Check — one tile per sheet with its count, Zone / Line filters
 * (opens on the dashboard's own line), and a list where every task opens its
 * sheet in a new tab.
 */
import { useEffect, useMemo, useState } from "react";
import axios from "axios";
import ZoneSelect from "./ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed

export const PT_CATS = {
  // 2026-11-28 (operator): a sheet an approver rejected comes back here (the zone panels are the initiators)
  rejected: { icon: "↩", label: "Rejected · to correct" },
  "4m":  { icon: "🔁", label: "4M Change Control" },
  ops:   { icon: "👁", label: "Operator Visualization" },
  cin:   { icon: "📝", label: "Change Information Note" },
  slip:  { icon: "🧯", label: "Breakdown Slip" },
  retro: { icon: "🔍", label: "Retro Check" },
};

// 2026-11-19 (operator): one sober colour per sheet, the same on its tile, its group
// heading and its rows.  Validated categorical palette (fixed order, dark + light
// steps); the name is always shown next to the colour, so colour is never alone.
const PT_COLOR = {
  rejected: { d: "#e5484d", l: "#dc2626" },   // red: the status colour for "sent back", always with its label
  "4m":  { d: "#3987e5", l: "#2a78d6" },   // blue
  ops:   { d: "#d95926", l: "#eb6834" },   // orange
  cin:   { d: "#199e70", l: "#1baf7a" },   // teal
  slip:  { d: "#c98500", l: "#eda100" },   // amber
  retro: { d: "#d55181", l: "#e87ba4" },   // rose
};
export const ptColor = (k, dark) => (PT_COLOR[k] ? PT_COLOR[k][dark ? "d" : "l"] : "#64748b");
const tint = (hex, a) => hex + Math.round(a * 255).toString(16).padStart(2, "0");
const Dot = ({ c }) => <span style={{ display: "inline-block", width: 9, height: 9, borderRadius: 3, background: c, marginRight: 6, verticalAlign: "middle" }} />;

const auth = () => {
  const t = (typeof window !== "undefined" && sessionStorage.getItem("mes_token")) || "";
  return t ? { Authorization: `Bearer ${t}` } : {};
};
// 2026-12-10 — `maxAge` (ms): a background poll may reuse an answer (or a request in flight) that is
// younger, so the Supervisor pill and the 4M box on one screen share one request.  The list itself
// always asks fresh (no maxAge).
const _ptCache = new Map();
export function fetchPendingTasks({ lineId, zoneId, maxAge = 0 } = {}) {
  const q = new URLSearchParams();
  if (lineId) q.set("line_id", lineId);
  if (zoneId) q.set("zone_id", zoneId);
  const key = q.toString(), hit = _ptCache.get(key), now = Date.now();
  if (maxAge > 0 && hit && now - hit.at < maxAge) return hit.p;
  const p = axios.get(`/api/control-board/pending-tasks?${key}`, { headers: auth(), timeout: 30000 })
    .then(r => r.data);
  _ptCache.set(key, { at: now, p });
  p.catch(() => { if (_ptCache.get(key)?.p === p) _ptCache.delete(key); });
  return p;
}

// 2026-11-19 (operator: "open button pe wo hi line selected mile") — Open lands on the
// task itself: 4M / Operator sheets on the task's line and day (Control Board reads
// ?line=&date=), a slip or its retro check opened directly (?slip=<src>:<id>).
export function taskLink(it) {
  if (it.cat === "rejected") return String(it.link || "/");   // 28-Nov: the server's link lands on the sheet itself
  const [path, qs] = String(it.link || "/").split("?");
  const p = new URLSearchParams(qs || "");
  if (it.cat === "4m" || it.cat === "ops") {
    if (it.line_id) p.set("line", String(it.line_id));
    if (it.date) p.set("date", String(it.date).slice(0, 10));
  } else if ((it.cat === "slip" || it.cat === "retro") && it.ref) {
    p.set("slip", String(it.ref));
  }
  const q = p.toString();
  return q ? `${path}?${q}` : path;
}

const dm = (d) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(d || ""));
  return m ? `${m[3]}-${m[2]}` : "";
};

export default function PendingTasks({ lineId, onClose, theme, only }) {
  // 2026-12-10 — `only` = one category (the 4M pending box): its tile alone, no switching
  const { D, card, text, textMut, textSub, border, badClr, warnClr } = theme;
  const [lineSel, setLineSel] = useState(lineId ? String(lineId) : "");
  const [zoneSel, setZoneSel] = useState("");
  const [cat, _setCat] = useState(only || "");
  const setCat = (v) => _setCat(only || v);
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [opts, setOpts] = useState({ lines: [], zones: [] });

  const load = () => {
    setBusy(true); setErr("");
    fetchPendingTasks({ lineId: lineSel || undefined, zoneId: !lineSel && zoneSel ? zoneSel : undefined })
      .then(r => {
        setData(r);
        if (r.lines?.length) setOpts({ lines: r.lines, zones: r.zones || [] });
      })
      .catch(e => setErr(e?.response?.data?.detail || e?.message || "Could not load the pending tasks"))
      .finally(() => setBusy(false));
  };
  useEffect(() => { load(); }, [lineSel, zoneSel]);          // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const t = setInterval(load, 60000); return () => clearInterval(t); },
            [lineSel, zoneSel]);                            // eslint-disable-line react-hooks/exhaustive-deps
  // the dashboard's line decides the zone shown first
  useEffect(() => {
    if (!zoneSel && lineSel && opts.lines.length) {
      const l = opts.lines.find(x => String(x.id) === String(lineSel));
      if (l?.zone_id) setZoneSel(String(l.zone_id));
    }
  }, [opts.lines]);                                          // eslint-disable-line react-hooks/exhaustive-deps

  const zoneLines = useMemo(() => opts.lines.filter(l => !zoneSel || String(l.zone_id) === String(zoneSel))
    .sort((a, b) => String(a.line_name).localeCompare(String(b.line_name))), [opts.lines, zoneSel]);
  const items = data?.items || [];
  const shown = cat ? items.filter(i => i.cat === cat) : items;
  const manyLines = !lineSel;
  const groups = [];
  for (const it of shown) {
    let g = groups.find(x => x.cat === it.cat);
    if (!g) { g = { cat: it.cat, items: [] }; groups.push(g); }
    g.items.push(it);
  }
  const lineName = opts.lines.find(l => String(l.id) === String(lineSel))?.line_name;
  const sel = { background: D ? "#0b1424" : "#fff", color: text, border: `1px solid ${border}`, borderRadius: 8,
                padding: "6px 10px", fontSize: 13, fontFamily: "inherit", minWidth: 150 };

  return (
    <div onClick={onClose}
         style={{ position: "fixed", inset: 0, background: "rgba(2,6,23,.6)", zIndex: 10050,
                  display: "flex", alignItems: "flex-start", justifyContent: "center",
                  padding: "5vh 12px", overflowY: "auto",
                  fontFamily: "'Barlow', 'Segoe UI', Roboto, Arial, sans-serif" }}>
      <div onClick={e => e.stopPropagation()}
           style={{ width: "100%", maxWidth: 920, background: card, color: text, border: `1px solid ${border}`,
                    borderRadius: 12, boxShadow: "0 20px 60px rgba(0,0,0,.5)", overflow: "hidden" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "12px 16px",
                      borderBottom: `1px solid ${border}`, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 16 }}>Pending Tasks{only ? ` · ${PT_CATS[only]?.label || only}` : ""}</strong>
          <span style={{ fontSize: 12, color: textMut }}>
            Control Board · {lineSel ? lineName || "" : zoneSel ? `${(opts.zones.find(z => String(z[0]) === String(zoneSel)) || [])[1] || ""} zone` : "all lines"}
            {data ? ` · ${only ? (data.items || []).filter(i => i.cat === only).length : data.total} open` : ""}
          </span>
          <span style={{ marginLeft: "auto", fontSize: 11, color: textMut }}>
            {busy ? "Updating…" : data?.generated_at ? `Updated ${String(data.generated_at).slice(11, 16)}` : ""}
          </span>
          <button onClick={onClose} title="Close"
            style={{ border: "none", background: "transparent", color: textMut, fontSize: 22, cursor: "pointer", lineHeight: 1 }}>×</button>
        </div>

        {/* filters: the dashboard's line first; change zone / line to look wider */}
        <div style={{ display: "flex", gap: 10, padding: "10px 16px", flexWrap: "wrap", alignItems: "center",
                      borderBottom: `1px solid ${border}` }}>
          <label style={{ fontSize: 11, fontWeight: 800, color: textMut, letterSpacing: ".06em" }}>ZONE</label>
          <ZoneSelect id="pt-zone" value={zoneSel} style={sel}
                  onChange={e => { setZoneSel(e.target.value); setLineSel(""); setCat(""); }}>
            <option value="">All zones</option>
            {opts.zones.map(z => <option key={z[0]} value={z[0]}>{String(z[1])}</option>)}
          </ZoneSelect>
          <label style={{ fontSize: 11, fontWeight: 800, color: textMut, letterSpacing: ".06em" }}>LINE</label>
          <select id="pt-line" value={lineSel} style={sel} onChange={e => { setLineSel(e.target.value); setCat(""); }}>
            <option value="">All lines{zoneSel ? " of the zone" : ""}</option>
            {zoneLines.map(l => <option key={l.id} value={l.id}>{l.line_name}</option>)}
          </select>
          {String(lineSel) !== String(lineId || "") && lineId && (
            <button onClick={() => { setLineSel(String(lineId)); setZoneSel(""); setCat(""); }}
              style={{ ...sel, minWidth: 0, cursor: "pointer", fontWeight: 700 }}>Back to this line</button>
          )}
        </div>

        {/* one tile per sheet */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(128px, 1fr))", gap: 8, padding: "12px 16px" }}>
          {!only && <button onClick={() => setCat("")}
            style={{ textAlign: "left", cursor: "pointer", borderRadius: 10, padding: "10px 12px", fontFamily: "inherit",
                     background: !cat ? (D ? "#13233f" : "#eff6ff") : "transparent", color: text,
                     border: `1.5px solid ${!cat ? "#3b82f6" : border}` }}>
            <div style={{ fontSize: 12, color: textSub, fontWeight: 700 }}>All tasks</div>
            <div style={{ fontSize: 24, fontWeight: 800, color: data?.total ? badClr : textMut }}>{data ? data.total : "…"}</div>
          </button>}
          {(data?.categories || Object.keys(PT_CATS).map(k => ({ key: k, count: null }))).filter(c => !only || c.key === only).map(c => {
            const on = cat === c.key, meta = PT_CATS[c.key] || { icon: "", label: c.key };
            const col = ptColor(c.key, D);
            return (
              <button key={c.key} onClick={() => setCat(on ? "" : c.key)}
                style={{ textAlign: "left", cursor: "pointer", borderRadius: 10, padding: "10px 12px", fontFamily: "inherit",
                         background: tint(col, on ? 0.2 : 0.08), color: text,
                         border: `1.5px solid ${on ? col : tint(col, 0.35)}`, borderLeft: `5px solid ${col}`,
                         opacity: c.count === 0 ? 0.65 : 1 }}>
                <div style={{ fontSize: 12, color: textSub, fontWeight: 700 }}>{meta.icon} {meta.label}</div>
                <div style={{ fontSize: 24, fontWeight: 800, color: c.count ? col : textMut }}>
                  {c.count == null ? "…" : c.count}
                </div>
              </button>
            );
          })}
        </div>

        {err && <div style={{ padding: "4px 16px 12px", color: badClr, fontSize: 13, fontWeight: 700 }}>{err}</div>}
        {data?.errors?.length > 0 && (
          <div style={{ padding: "0 16px 10px", color: warnClr, fontSize: 12 }}>Not all sources answered: {data.errors.join(" · ")}</div>
        )}
        {data && shown.length === 0 && (
          <div style={{ padding: "6px 16px 18px", color: textMut, fontSize: 13 }}>Nothing pending here. 👍</div>
        )}

        <div style={{ maxHeight: "56vh", overflowY: "auto" }}>
          {groups.map(g => { const col = ptColor(g.cat, D); return (
            <div key={g.cat}>
              <div style={{ padding: "8px 16px 8px 12px", fontSize: 11, fontWeight: 800, letterSpacing: ".06em", color: textSub,
                            background: tint(col, D ? 0.16 : 0.12), borderLeft: `5px solid ${col}`, textTransform: "uppercase" }}>
                <Dot c={col} />{PT_CATS[g.cat]?.icon} {PT_CATS[g.cat]?.label || g.cat} · {g.items.length}
              </div>
              {g.items.map((it, i) => (
                <div key={`${g.cat}-${it.ref || i}-${it.line_id}-${i}`}
                     style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", padding: "9px 16px 9px 13px",
                              borderTop: `1px solid ${border}`, borderLeft: `3px solid ${tint(col, 0.6)}`, fontSize: 13 }}>
                  <div style={{ flex: "1 1 320px", minWidth: 0 }}>
                    <div style={{ fontWeight: 700 }}>
                      {manyLines && <span style={{ color: textSub }}>{it.line_name} · </span>}
                      {it.title}
                    </div>
                    <div style={{ color: textMut, fontSize: 12.5, marginTop: 2 }}>{it.detail}</div>
                  </div>
                  <span style={{ color: textSub, fontSize: 12, whiteSpace: "nowrap" }}>
                    {dm(it.date)}{it.shift ? ` · ${it.shift}` : ""}
                  </span>
                  <span style={{ fontSize: 11, fontWeight: 800, padding: "2px 9px", borderRadius: 99, whiteSpace: "nowrap",
                                 border: `1px solid ${border}`, color: it.who === "Quality" ? "#a78bfa" : textSub }}>
                    {it.who}
                  </span>
                  {it.state === "locked" && (
                    <span style={{ fontSize: 11, fontWeight: 800, color: badClr, border: `1px solid ${badClr}55`,
                                   borderRadius: 99, padding: "2px 8px", whiteSpace: "nowrap" }}>🔒 Locked</span>
                  )}
                  <button onClick={() => window.open(taskLink(it), "_blank")}
                    style={{ fontSize: 12, fontWeight: 800, padding: "5px 12px", borderRadius: 8, cursor: "pointer",
                             background: "#2563eb", color: "#fff", border: "1px solid #2563eb", whiteSpace: "nowrap" }}>
                    Open ↗
                  </button>
                </div>
              ))}
            </div>
          ); })}
        </div>
        <div style={{ padding: "8px 16px", borderTop: `1px solid ${border}`, fontSize: 11.5, color: textMut }}>
          Today = the line's production day (08:30 → 08:30). Each task opens its sheet in a new tab.
        </div>
      </div>
    </div>
  );
}

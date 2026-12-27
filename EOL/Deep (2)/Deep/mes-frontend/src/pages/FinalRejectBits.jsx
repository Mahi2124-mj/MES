/**
 * Quality → Final Reject Bits  (4-Dec-2026)
 *
 * Operator: "seat slider final mai jo load cell ng and redbin locked part ka fault hai uski bits ka
 * ek page bna de taki use yahin se monitor aur control kr sku".
 *
 * Each Seat Slider Final has two reject bits, held by the line's collector:
 *   Load Cell NG  (L230) — the part failed Semi-Auto
 *   Red Bin lock  (L240) — the part is LOCKED in the Red Bin portal
 * The bit goes ON when such a part reaches Final and stays ON until the Final counts that part.
 * This page shows, per line, both bits (ON now / OFF), today's holds and how the Final ended them
 * (counted NG = rejected, counted OK = passed), the list of holds, and lets admin / plant head /
 * quality in-charge switch a check on or off or change its bit (/api/quality/final-bits).
 *
 * 10-Dec-2026 (operator: "bypass bit dalne ka option bhi taki if koi user vha se manual bypass kre to
 * yha bypass show ho, sab view + change"): each check may have a BYPASS bit on the Final, switched on by
 * hand at the machine.  The collector only reads it; this page shows BYPASS ON / OFF, the bypass
 * periods, and which held parts went through while it was ON.  The Red Bin bit and both bypass bits can
 * also be set in Admin → Machines on the Final machine.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import DateInput from "../components/DateInput";
import { fmtDate, fmtDateTime } from "../utils/dateFmt";

const KINDS = [
  { key: "load_cell", label: "Load Cell NG", sub: "failed at Semi-Auto", def: "L230" },
  { key: "red_bin",   label: "Red Bin lock", sub: "locked in the Red Bin portal", def: "L240" },
];
const KIND_LABEL = { load_cell: "Load Cell NG", red_bin: "Red Bin lock",
                     load_cell_bypass: "Load Cell bypass bit", red_bin_bypass: "Red Bin bypass bit" };
const BYPASS_RE = /^(X|Y|M|L|B|F|SM|SB)[0-9A-F]{1,6}$/;
const dur = (s) => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
                     return h ? `${h} h ${m} min` : m ? `${m} min` : `${s} s`; };
const RESULT = {
  rejected: { text: "REJECTED", tone: "green", tip: "The Final counted this part NG" },
  passed:   { text: "PASSED",   tone: "red",   tip: "The Final counted this part OK while the bit was ON" },
  nocount:  { text: "NO COUNT", tone: "grey",  tip: "No Final count within 60 s (or in the shift gap)" },
  holding:  { text: "HOLDING",  tone: "amber", tip: "The bit is ON now, waiting for the Final's count" },
};
const REASON = {
  "NG count": "Final counted NG", "OK count": "Final counted OK", "next part at Final": "next part came",
  "another part checked": "next part checked", "check switched off": "check switched off",
};

const th = { padding: "9px 10px", fontWeight: 800, color: "#334155", whiteSpace: "nowrap", textAlign: "left",
             background: "#f1f5f9", borderBottom: "1px solid #e2e8f0", position: "sticky", top: 0, zIndex: 1 };
const td = { padding: "8px 10px", borderBottom: "1px solid #f1f5f9", verticalAlign: "top" };
const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 14, marginBottom: 14 };
const mono = { fontFamily: "monospace", fontWeight: 800 };
const lbl = { fontSize: 11, fontWeight: 800, color: "#475569", display: "block", marginBottom: 4, letterSpacing: ".04em" };
const inp = { padding: "7px 10px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: 13, background: "#fff",
              boxSizing: "border-box", height: 36 };
const btn = (bg, fg = "#fff") => ({ padding: "7px 14px", borderRadius: 8, border: "none", background: bg, color: fg,
                                    fontWeight: 800, fontSize: 13, cursor: "pointer", height: 36 });

function Badge({ text, tone, title }) {
  const t = { red: ["#fee2e2", "#b91c1c"], green: ["#dcfce7", "#15803d"], amber: ["#fef3c7", "#b45309"],
              grey: ["#f1f5f9", "#475569"], blue: ["#dbeafe", "#1d4ed8"] }[tone] || ["#f1f5f9", "#475569"];
  return (
    <span title={title} style={{ background: t[0], color: t[1], padding: "2px 8px", borderRadius: 999, fontSize: 11,
                                 fontWeight: 800, letterSpacing: ".03em", whiteSpace: "nowrap" }}>{text}</span>
  );
}

function Msg({ kind, children }) {
  const c = kind === "error" ? ["#fef2f2", "#fecaca", "#b91c1c"] : kind === "ok" ? ["#f0fdf4", "#bbf7d0", "#15803d"]
                             : ["#f0f9ff", "#bae6fd", "#0369a1"];
  return (
    <div style={{ background: c[0], border: `1px solid ${c[1]}`, color: c[2], borderRadius: 10, padding: "9px 12px",
                  fontSize: 13, fontWeight: 600, marginBottom: 12 }}>{children}</div>
  );
}

const timeOf = (s) => (s ? String(s).slice(11, 19) : "");

/* one check (Load Cell NG / Red Bin) of one line, in the status table */
function CheckCell({ line, kind, c, canEdit, onEdit }) {
  if (!line.set_up) {
    return <span style={{ color: "#94a3b8", fontSize: 12 }}>Not set up on this Final</span>;
  }
  const t = c.today || {};
  return (
    <div data-fb-cell={`${line.line_id}-${kind}`} style={{ display: "flex", flexDirection: "column", gap: 5, minWidth: 210 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        {c.enabled
          ? <span style={{ ...mono, fontSize: 13, color: "#0f172a" }}>{c.bit}</span>
          : <Badge text="CHECK OFF" tone="grey" title="This check is switched off: such parts are not held at Final" />}
        {c.enabled && (c.state === "ON"
          ? <Badge text={`ON · ${String(c.holding_part || "").slice(-10)}`} tone="amber"
                   title={`Held since ${fmtDateTime(c.holding_since, { sec: true })} for part ${c.holding_part}`} />
          : <Badge text="OFF" tone="grey" title="Bit not held now" />)}
        {canEdit && (
          <button data-fb-edit={`${line.line_id}-${kind}`} onClick={() => onEdit(line, kind)}
                  style={{ ...btn("#e2e8f0", "#1e293b"), height: 26, padding: "2px 10px", fontSize: 12 }}>Change</button>
        )}
      </div>
      <div style={{ fontSize: 12, color: "#475569" }}>
        {t.holds
          ? <>Today {t.holds} held · <span style={{ color: "#15803d", fontWeight: 700 }}>{t.rejected} rejected</span>
              {" · "}<span style={{ color: t.passed ? "#b91c1c" : "#475569", fontWeight: t.passed ? 800 : 400 }}>{t.passed} passed</span>
              {t.nocount ? ` · ${t.nocount} no count` : ""}
              {t.in_bypass ? <span style={{ color: "#b91c1c", fontWeight: 800 }}>{` · ${t.in_bypass} while bypassed`}</span> : ""}</>
          : <span style={{ color: "#94a3b8" }}>No part held today</span>}
      </div>
      <BypassLine b={c.bypass} />
    </div>
  );
}

/* the bypass bit of one check: none / waiting for the collector / OFF / BYPASS ON */
function BypassLine({ b }) {
  if (!b) return null;
  if (!b.bit) return <div data-fb-bypass="none" style={{ fontSize: 11.5, color: "#94a3b8" }}>No bypass bit</div>;
  const today = b.today?.periods
    ? <span style={{ color: "#b91c1c" }}>{` · bypassed ${b.today.periods}× today (${dur(b.today.seconds)})`}</span> : null;
  if (b.state === "ON") {
    return (
      <div data-fb-bypass="on" style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11.5 }}>
        <Badge text={`BYPASS ON · ${b.bit}`} tone="red" title="Switched on by hand at the machine: this check is bypassed on the Final" />
        <span style={{ color: "#b91c1c", fontWeight: 700 }}>since {fmtDateTime(b.since)}</span>
        {!b.fresh && <span style={{ color: "#b45309" }}>(not read since {fmtDateTime(b.read_at, { sec: true })})</span>}
      </div>
    );
  }
  if (b.state === "OFF") {
    return (
      <div data-fb-bypass="off" style={{ fontSize: 11.5, color: "#475569" }}>
        Bypass <span style={{ ...mono, fontSize: 11.5 }}>{b.bit}</span>: <span style={{ color: "#15803d", fontWeight: 700 }}>off</span>
        {!b.fresh && <span style={{ color: "#b45309" }}>{` (not read since ${fmtDateTime(b.read_at, { sec: true })})`}</span>}
        {today}
      </div>
    );
  }
  return (
    <div data-fb-bypass="waiting" style={{ fontSize: 11.5, color: "#b45309" }}
         title="The Final's collector reads this bit once it has the 10-Dec update (within 30 s of a change)">
      Bypass <span style={{ ...mono, fontSize: 11.5 }}>{b.bit}</span>: not read yet{today}
    </div>
  );
}

function EditDialog({ edit, onClose, onSaved, token }) {
  const [enabled, setEnabled] = useState(edit.enabled);
  const [bit, setBit] = useState(edit.bit || edit.last_bit || "");
  const [bp, setBp] = useState(edit.bypass_bit || "");
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState(null);
  const k = KINDS.find(x => x.key === edit.kind);
  const turningOff = edit.enabled && !enabled;
  const bitOk = /^[A-Za-z]{1,2}[0-9A-Fa-f]{1,6}$/.test(bit.trim());
  const bpVal = bp.trim().toUpperCase();
  const bpOk = !bpVal || BYPASS_RE.test(bpVal);
  const bpChanged = bpVal !== (edit.bypass_bit || "");
  const changed = enabled !== edit.enabled || (enabled && bit.trim().toUpperCase() !== (edit.bit || "")) || bpChanged;
  const when = edit.kind === "red_bin" || edit.applied
    ? "The Final's collector picks this up within 30 seconds."
    : "This line's collector reads this setting when it next restarts.";
  const save = async () => {
    setSaving(true); setErr(null);
    try {
      await api.post("/api/quality/final-bits/config",
                     { line_id: edit.line_id, kind: edit.kind, enabled, bit: bit.trim().toUpperCase(), bypass_bit: bpVal }, token);
      onSaved(`${edit.line_name}: ${k.label} ${enabled ? `ON on ${bit.trim().toUpperCase()}` : "switched OFF"}`
              + `, bypass bit ${bpVal || "none"}. ${when}`);
    } catch (e) {
      setErr(e?.message || "Not saved");
    } finally { setSaving(false); }
  };
  return (
    <div data-fb-dialog style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,.45)", zIndex: 1000,
                                 display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }}
         onClick={e => { if (e.target === e.currentTarget && !saving) onClose(); }}>
      <div style={{ background: "#fff", borderRadius: 14, padding: 20, width: "100%", maxWidth: 440,
                    boxShadow: "0 20px 50px rgba(0,0,0,.25)" }}>
        <div style={{ fontSize: 17, fontWeight: 900, color: "#0f172a", marginBottom: 2 }}>{k.label} · {edit.line_name}</div>
        <div style={{ fontSize: 12, color: "#64748b", marginBottom: 14 }}>
          Holds a part that {k.sub}, until the Final counts it.
        </div>
        <span style={lbl}>CHECK</span>
        <div style={{ display: "flex", gap: 8, marginBottom: 14 }}>
          {[true, false].map(v => (
            <button key={String(v)} data-fb-en={v ? "on" : "off"} onClick={() => setEnabled(v)}
                    style={{ ...btn(enabled === v ? (v ? "#15803d" : "#475569") : "#f1f5f9", enabled === v ? "#fff" : "#334155"),
                             flex: 1, border: "1px solid #e2e8f0" }}>
              {v ? "ON" : "OFF"}
            </button>
          ))}
        </div>
        {enabled && (
          <>
            <label style={lbl} htmlFor="fb-bit">BIT ON THE FINAL PLC</label>
            <input id="fb-bit" data-fb-bit value={bit} maxLength={8} onChange={e => setBit(e.target.value.toUpperCase())}
                   placeholder={k.def} style={{ ...inp, width: 140, ...mono, marginBottom: 6 }} />
            {!bitOk && bit && <div style={{ fontSize: 12, color: "#b91c1c", marginBottom: 6 }}>Enter a bit such as {k.def} or M500.</div>}
          </>
        )}
        <label style={lbl} htmlFor="fb-bp">BYPASS BIT ON THE FINAL PLC (optional)</label>
        <input id="fb-bp" data-fb-bp value={bp} maxLength={8} onChange={e => setBp(e.target.value.toUpperCase())}
               placeholder="none" style={{ ...inp, width: 140, ...mono, marginBottom: 4 }} />
        <div style={{ fontSize: 11.5, color: "#64748b", marginBottom: 10 }}>
          The bit that is ON when someone bypasses this check at the machine. MES only reads it and shows
          BYPASS here. Blank = no bypass bit.
        </div>
        {!bpOk && <div style={{ fontSize: 12, color: "#b91c1c", marginBottom: 6 }}>Enter a bit device such as L300, M500 or X20.</div>}
        {turningOff && (
          <Msg kind="error">With this check OFF, a part that {k.sub} is not held at the {edit.line_name} Final.</Msg>
        )}
        <div style={{ fontSize: 12, color: "#64748b", margin: "6px 0 12px" }}>{when}</div>
        {err && <Msg kind="error">{err}</Msg>}
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
          <button onClick={onClose} disabled={saving} style={btn("#e2e8f0", "#334155")}>Cancel</button>
          <button data-fb-save onClick={save} disabled={saving || !changed || (enabled && !bitOk) || !bpOk}
                  style={{ ...btn(turningOff ? "#b91c1c" : "#1e3a8a"), opacity: saving || !changed || (enabled && !bitOk) || !bpOk ? .5 : 1 }}>
            {saving ? "Saving…" : turningOff ? "Switch OFF" : "Save"}
          </button>
        </div>
      </div>
    </div>
  );
}

function EventsSection({ token, lines, prodDate, tick }) {
  const [from, setFrom] = useState(prodDate || "");
  const [to, setTo] = useState(prodDate || "");
  const [lineId, setLineId] = useState("");
  const [kind, setKind] = useState("all");
  const [result, setResult] = useState("all");
  const [part, setPart] = useState("");
  const [byp, setByp] = useState("all");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const first = useRef(true);
  const seq = useRef(0);          // only the newest request may fill the table
  useEffect(() => { if (prodDate && first.current) { first.current = false; setFrom(prodDate); setTo(prodDate); } }, [prodDate]);
  const load = async () => {
    if (!from || !to) return;
    const my = ++seq.current;
    setLoading(true);
    const q = new URLSearchParams({ date_from: from, date_to: to, kind, result, bypass: byp });
    if (lineId) q.set("line_id", lineId);
    if (part.trim()) q.set("part_code", part.trim());
    let r;
    try { r = await api.get(`/api/quality/final-bits/events?${q}`, token); }
    catch (e) { r = { rows: [], error: e?.message || "Could not load" }; }
    if (my !== seq.current) return;           // a newer filter is already loading
    setData(r);
    setLoading(false);
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [from, to, lineId, kind, result, byp, tick]);
  const rows = data?.rows || [];
  const sum = useMemo(() => {
    const s = { rejected: 0, passed: 0, nocount: 0, holding: 0 };
    rows.forEach(r => { s[r.result] = (s[r.result] || 0) + 1; });
    return s;
  }, [rows]);
  return (
    <div style={card}>
      <div style={{ display: "flex", alignItems: "baseline", gap: 10, marginBottom: 10, flexWrap: "wrap" }}>
        <div style={{ fontSize: 15, fontWeight: 900, color: "#0f172a" }}>Parts held at Final</div>
        <div style={{ fontSize: 12, color: "#64748b" }}>production day 08:30 → 08:30</div>
      </div>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 12 }}>
        <div><span style={lbl}>FROM</span><DateInput value={from} onChange={e => setFrom(e.target.value)} style={{ ...inp, width: 150 }} /></div>
        <div><span style={lbl}>TO</span><DateInput value={to} onChange={e => setTo(e.target.value)} style={{ ...inp, width: 150 }} /></div>
        <div><span style={lbl}>LINE</span>
          <select data-fb-line value={lineId} onChange={e => setLineId(e.target.value)} style={{ ...inp, width: 140 }}>
            <option value="">All lines</option>
            {lines.filter(l => l.set_up).map(l => <option key={l.line_id} value={l.line_id}>{l.line_name}</option>)}
          </select></div>
        <div><span style={lbl}>CHECK</span>
          <select data-fb-kind value={kind} onChange={e => setKind(e.target.value)} style={{ ...inp, width: 150 }}>
            <option value="all">Both</option><option value="load_cell">Load Cell NG</option><option value="red_bin">Red Bin lock</option>
          </select></div>
        <div><span style={lbl}>FINAL RESULT</span>
          <select data-fb-result value={result} onChange={e => setResult(e.target.value)} style={{ ...inp, width: 150 }}>
            <option value="all">All</option><option value="rejected">Rejected</option><option value="passed">Passed</option>
            <option value="nocount">No count</option><option value="holding">Holding now</option>
          </select></div>
        <div><span style={lbl}>BYPASS</span>
          <select data-fb-byp value={byp} onChange={e => setByp(e.target.value)} style={{ ...inp, width: 150 }}>
            <option value="all">All</option><option value="yes">While bypassed</option><option value="no">Not bypassed</option>
          </select></div>
        <div><span style={lbl}>PART CODE</span>
          <input value={part} onChange={e => setPart(e.target.value)} onKeyDown={e => { if (e.key === "Enter") load(); }}
                 placeholder="any part of the code" style={{ ...inp, width: 190 }} /></div>
        <button onClick={load} style={btn("#1e3a8a")}>{loading ? "Loading…" : "Show"}</button>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10, fontSize: 12 }}>
        <Badge text={`${rows.length} held`} tone="blue" />
        <Badge text={`${sum.rejected} rejected`} tone="green" />
        <Badge text={`${sum.passed} passed`} tone={sum.passed ? "red" : "grey"} />
        {sum.nocount ? <Badge text={`${sum.nocount} no count`} tone="grey" /> : null}
        {sum.holding ? <Badge text={`${sum.holding} holding`} tone="amber" /> : null}
      </div>
      {data?.error && <Msg kind="error">{data.error}</Msg>}
      <div style={{ maxHeight: 520, overflow: "auto", border: "1px solid #e2e8f0", borderRadius: 10 }}>
        <table data-fb-events style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead><tr>
            <th style={th}>Time</th><th style={th}>Line</th><th style={th}>Check</th><th style={th}>Part code</th>
            <th style={th}>Bit</th><th style={th}>Final result</th><th style={th}>Final count</th><th style={th}>Detail</th>
          </tr></thead>
          <tbody>
            {rows.map((r, i) => {
              const R = RESULT[r.result] || RESULT.nocount;
              return (
                <tr key={i}>
                  <td style={{ ...td, whiteSpace: "nowrap" }}>{fmtDateTime(r.ts, { sec: true })}</td>
                  <td style={{ ...td, fontWeight: 700 }}>{r.line_name}</td>
                  <td style={td}>{KIND_LABEL[r.kind]}</td>
                  <td style={{ ...td, ...mono, fontWeight: 600, fontSize: 12 }}>{r.part_code}</td>
                  <td style={{ ...td, ...mono }}>{r.bit || "—"}{r.bit_written === false
                    ? <span title="The collector could not write the bit (PLC not connected)" style={{ color: "#b91c1c", marginLeft: 4 }}>not written</span> : null}</td>
                  <td style={td}><div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                    <Badge text={R.text} tone={R.tone} title={R.tip} />
                    {r.bypass && <Badge text="BYPASSED" tone="red" title="This check was bypassed at the machine when the part was held" />}
                  </div></td>
                  <td style={{ ...td, whiteSpace: "nowrap", color: "#475569" }}>
                    {r.count_at ? `${r.count_at} (+${r.count_after_s}s)` : "—"}
                  </td>
                  <td style={{ ...td, color: "#64748b", fontSize: 12 }}>
                    {r.release_reason ? `Released: ${REASON[r.release_reason] || r.release_reason}` : ""}
                    {r.kind === "load_cell" && r.semi_ng_at ? `${r.release_reason ? " · " : ""}NG at Semi-Auto ${fmtDateTime(r.semi_ng_at)}` : ""}
                    {r.kind === "red_bin" && r.red_bin_number ? `${r.release_reason ? " · " : ""}Red Bin ${r.red_bin_number}` : ""}
                    {r.note ? ` · ${r.note}` : ""}
                  </td>
                </tr>
              );
            })}
            {!rows.length && (
              <tr><td style={{ ...td, color: "#64748b", padding: 18 }} colSpan={8}>
                {loading ? "Loading…" : "No part was held at Final in this period."}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
      {data?.truncated && <div style={{ fontSize: 12, color: "#b45309", marginTop: 6 }}>Only the newest 5,000 are shown — narrow the dates.</div>}
    </div>
  );
}

function BypassSection({ token, lines, prodDate, tick }) {
  const [from, setFrom] = useState(prodDate || "");
  const [to, setTo] = useState(prodDate || "");
  const [lineId, setLineId] = useState("");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const first = useRef(true);
  const seq = useRef(0);
  useEffect(() => { if (prodDate && first.current) { first.current = false; setFrom(prodDate); setTo(prodDate); } }, [prodDate]);
  const load = async () => {
    if (!from || !to) return;
    const my = ++seq.current;
    setLoading(true);
    const q = new URLSearchParams({ date_from: from, date_to: to });
    if (lineId) q.set("line_id", lineId);
    let r;
    try { r = await api.get(`/api/quality/final-bits/bypass?${q}`, token); }
    catch (e) { r = { rows: [], error: e?.message || "Could not load" }; }
    if (my !== seq.current) return;
    setData(r);
    setLoading(false);
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [from, to, lineId, tick]);
  const rows = data?.rows || [];
  const END = { OFF: "switched off at the machine", UNSET: "bypass bit changed on this page" };
  return (
    <div style={card} data-fb-bypass-section>
      <div style={{ display: "flex", alignItems: "baseline", gap: 10, marginBottom: 10, flexWrap: "wrap" }}>
        <div style={{ fontSize: 15, fontWeight: 900, color: "#0f172a" }}>Bypassed at the machine</div>
        <div style={{ fontSize: 12, color: "#64748b" }}>when a bypass bit was ON · production day 08:30 → 08:30</div>
      </div>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 12 }}>
        <div><span style={lbl}>FROM</span><DateInput value={from} onChange={e => setFrom(e.target.value)} style={{ ...inp, width: 150 }} /></div>
        <div><span style={lbl}>TO</span><DateInput value={to} onChange={e => setTo(e.target.value)} style={{ ...inp, width: 150 }} /></div>
        <div><span style={lbl}>LINE</span>
          <select value={lineId} onChange={e => setLineId(e.target.value)} style={{ ...inp, width: 140 }}>
            <option value="">All lines</option>
            {lines.filter(l => l.set_up).map(l => <option key={l.line_id} value={l.line_id}>{l.line_name}</option>)}
          </select></div>
        <button onClick={load} style={btn("#1e3a8a")}>{loading ? "Loading…" : "Show"}</button>
      </div>
      {data?.error && <Msg kind="error">{data.error}</Msg>}
      <div style={{ maxHeight: 420, overflow: "auto", border: "1px solid #e2e8f0", borderRadius: 10 }}>
        <table data-fb-bypass-table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead><tr>
            <th style={th}>Line</th><th style={th}>Check</th><th style={th}>Bit</th><th style={th}>Bypass ON</th>
            <th style={th}>Bypass OFF</th><th style={th}>Duration</th><th style={th}>Parts held meanwhile</th>
          </tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td style={{ ...td, fontWeight: 700 }}>{r.line_name}</td>
                <td style={td}>{KIND_LABEL[r.kind] || r.kind}</td>
                <td style={{ ...td, ...mono }}>{r.bit}</td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>{fmtDateTime(r.on_at, { sec: true })}</td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>
                  {r.ongoing
                    ? <><Badge text="STILL ON" tone="red" />{r.read_at ? <div style={{ fontSize: 11, color: "#64748b", marginTop: 3 }}>last read {fmtDateTime(r.read_at, { sec: true })}</div> : null}</>
                    : <>{fmtDateTime(r.off_at, { sec: true })}<div style={{ fontSize: 11, color: "#64748b" }}>{END[r.end] || r.end}</div></>}
                </td>
                <td style={{ ...td, whiteSpace: "nowrap" }}>{dur(r.seconds)}</td>
                <td style={{ ...td, fontSize: 12, color: "#475569" }}>
                  {r.holds
                    ? <span title={r.parts.map(p => `${fmtDateTime(p.ts, { sec: true })}  ${p.part_code}  ${(RESULT[p.result] || RESULT.nocount).text}`).join("\n")}>
                        {r.holds} held · <span style={{ color: r.passed ? "#b91c1c" : "#475569", fontWeight: r.passed ? 800 : 400 }}>{r.passed} passed</span>
                        {" · "}{r.rejected} rejected
                        <div style={{ ...mono, fontWeight: 600, fontSize: 11, color: "#64748b" }}>{r.parts.slice(0, 3).map(p => p.part_code).join(", ")}{r.parts.length > 3 ? " …" : ""}</div>
                      </span>
                    : <span style={{ color: "#94a3b8" }}>none</span>}
                </td>
              </tr>
            ))}
            {!rows.length && (
              <tr><td style={{ ...td, color: "#64748b", padding: 18 }} colSpan={7}>
                {loading ? "Loading…" : "No bypass in this period."}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ChangesSection({ token, tick }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState(null);
  useEffect(() => {
    if (!open) return;
    api.get("/api/quality/final-bits/changes", token).then(r => setRows(r.rows || [])).catch(() => setRows([]));
  }, [open, tick, token]);
  return (
    <div style={card}>
      <button onClick={() => setOpen(!open)} style={{ ...btn("#fff", "#1e293b"), border: "1px solid #e2e8f0" }}>
        {open ? "▾" : "▸"} Setting changes
      </button>
      {open && (
        <div style={{ marginTop: 10, maxHeight: 300, overflow: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
            <thead><tr><th style={th}>When</th><th style={th}>Line</th><th style={th}>Check</th><th style={th}>Before</th><th style={th}>After</th><th style={th}>By</th></tr></thead>
            <tbody>
              {(rows || []).map((r, i) => (
                <tr key={i}>
                  <td style={{ ...td, whiteSpace: "nowrap" }}>{fmtDateTime(r.ts, { sec: true })}</td>
                  <td style={{ ...td, fontWeight: 700 }}>{r.line_name}</td>
                  <td style={td}>{KIND_LABEL[r.kind] || r.kind}</td>
                  <td style={{ ...td, ...mono }}>{String(r.kind).endsWith("_bypass") ? (r.old_bit || "none") : r.old_enabled ? r.old_bit : "OFF"}</td>
                  <td style={{ ...td, ...mono }}>{String(r.kind).endsWith("_bypass") ? (r.bit || "none") : r.enabled ? r.bit : "OFF"}</td>
                  <td style={td}>{r.changed_by}</td>
                </tr>
              ))}
              {rows && !rows.length && <tr><td style={{ ...td, color: "#64748b" }} colSpan={6}>No changes made from this page yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export default function FinalRejectBits() {
  const { token } = useAuth();
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [edit, setEdit] = useState(null);
  const [okMsg, setOkMsg] = useState(null);
  const [tick, setTick] = useState(0);
  // a phone: the Final PLC column goes, so the two bit columns fit
  const [narrow, setNarrow] = useState(() => window.innerWidth < 700);
  useEffect(() => { const f = () => setNarrow(window.innerWidth < 700); window.addEventListener("resize", f); return () => window.removeEventListener("resize", f); }, []);
  const load = async () => {
    try { setData(await api.get("/api/quality/final-bits/lines", token)); setErr(null); }
    catch (e) {
      setErr(/not found|404/i.test(e?.message || "")
        ? "This page is installed but its server side is not active yet. It starts working after the next MES server restart."
        : (e?.message || "Could not load"));
    }
  };
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); },
            // eslint-disable-next-line react-hooks/exhaustive-deps
            []);
  const lines = data?.lines || [];
  const canEdit = !!data?.can_edit;
  const bypassedNow = lines.flatMap(l => KINDS.filter(k => l.checks[k.key]?.bypass?.state === "ON")
    .map(k => ({ line: l.line_name, kind: k.key, bit: l.checks[k.key].bypass.bit, since: l.checks[k.key].bypass.since })));
  const onEdit = (line, kind) => {
    const c = line.checks[kind];
    setOkMsg(null);
    setEdit({ line_id: line.line_id, line_name: line.line_name, kind, enabled: c.enabled, bit: c.bit,
              last_bit: c.last_bit, applied: c.applied, bypass_bit: c.bypass?.bit || "" });
  };
  return (
    <div style={{ background: "#f8fafc", minHeight: "100%" }}>
      <PageTopbar leading="Final Reject" accent="Bits" />
      <div style={{ padding: narrow ? "12px 10px" : "16px 22px", maxWidth: 1500, margin: "0 auto" }}>
        <div style={{ fontSize: 12.5, color: "#475569", marginBottom: 12, lineHeight: 1.5 }}>
          Seat Slider Final: a part that failed the <b>Load Cell</b> check at Semi-Auto, or is <b>locked in the Red Bin
          portal</b>, switches its bit ON when it reaches Final. MES keeps the bit ON until the Final counts that part:
          counted NG = <span style={{ color: "#15803d", fontWeight: 700 }}>rejected</span>, counted OK =
          <span style={{ color: "#b91c1c", fontWeight: 700 }}> passed</span> (that Final's ladder does not use the bit).
          A <b>bypass bit</b> is read from the Final: when someone bypasses a check at the machine it shows
          <span style={{ color: "#b91c1c", fontWeight: 700 }}> BYPASS ON</span> here.
          {data ? <> Production day {fmtDate(data.prod_date)} · updated {timeOf(data.fetched_at)}</> : null}
        </div>
        {err && <Msg kind="error">{err}</Msg>}
        {bypassedNow.length > 0 && (
          <div data-fb-banner style={{ background: "#fef2f2", border: "1px solid #fca5a5", color: "#991b1b", borderRadius: 10,
                                       padding: "10px 12px", fontSize: 13, fontWeight: 700, marginBottom: 12 }}>
            Bypassed at the machine now:{" "}
            {bypassedNow.map((x, i) => (
              <span key={i}>{i ? " · " : ""}{x.line} {KIND_LABEL[x.kind]} ({x.bit}) since {fmtDateTime(x.since)}</span>
            ))}
          </div>
        )}
        {okMsg && <Msg kind="ok">{okMsg}</Msg>}
        <div style={card}>
          <div style={{ overflowX: "auto" }}>
            <table data-fb-lines style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
              <thead><tr>
                <th style={th}>Line</th>{!narrow && <th style={th}>Final PLC</th>}
                {KINDS.map(k => <th key={k.key} style={th}>{k.label} <span style={{ fontWeight: 600, color: "#64748b" }}>({k.sub})</span></th>)}
                <th style={th}>Last part at Final</th>
              </tr></thead>
              <tbody>
                {lines.map(l => (
                  <tr key={l.line_id} data-fb-row={l.line_name}>
                    <td style={{ ...td, fontWeight: 800, whiteSpace: "nowrap" }}>{l.line_name}</td>
                    {!narrow && <td style={{ ...td, color: "#475569", fontSize: 12 }}>
                      {l.final_machine || "—"}{l.final_ip ? <div style={{ color: "#94a3b8" }}>{l.final_ip}{l.fetch_bit ? ` · part at Final ${l.fetch_bit}` : ""}</div> : null}
                    </td>}
                    {KINDS.map(k => (
                      <td key={k.key} style={td}>
                        <CheckCell line={l} kind={k.key} c={l.checks[k.key]} canEdit={canEdit && l.set_up} onEdit={onEdit} />
                      </td>
                    ))}
                    <td style={{ ...td, whiteSpace: "nowrap", color: "#475569" }}>{l.last_count_at ? timeOf(l.last_count_at) : "—"}</td>
                  </tr>
                ))}
                {data && !lines.length && <tr><td style={{ ...td, color: "#64748b" }} colSpan={5}>No Seat Slider Final found.</td></tr>}
              </tbody>
            </table>
          </div>
          {!canEdit && data && (
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 8 }}>
              Only admin, plant head and quality in-charge can switch a check or change its bits.
            </div>
          )}
        </div>
        <EventsSection token={token} lines={lines} prodDate={data?.prod_date} tick={tick} />
        <BypassSection token={token} lines={lines} prodDate={data?.prod_date} tick={tick} />
        <ChangesSection token={token} tick={tick} />
      </div>
      {edit && <EditDialog edit={edit} token={token} onClose={() => setEdit(null)}
                           onSaved={m => { setEdit(null); setOkMsg(m); setTick(t => t + 1); load(); }} />}
    </div>
  );
}

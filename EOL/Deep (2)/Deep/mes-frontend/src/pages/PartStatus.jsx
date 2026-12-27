/**
 * Quality → Part Status (2026-12-04)
 *
 * Operator: "ek tab bana de jisme part code daal ke part ka status check kiya ja sake ki wo
 * NG hai ya OK ya Red Bin locked ya load cell NG". One part code in, one verdict out, worked out
 * on the server (routers/part_status.py) the way the Final collector decides:
 *   - locked in the Red Bin portal        → the Final rejects it (Red Bin bit, L240)
 *   - latest Semi-Auto (load cell) NG      → the Final rejects it (L230); a re-test OK clears it
 * plus the Semi-Auto tests with their load-cell readings and what happened at the Final.
 * Read-only, one call, no export buttons.
 */
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import { fmtDateTime } from "../utils/dateFmt";

const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12,
               padding: 14, marginBottom: 14 };
const h3 = { margin: "0 0 10px", fontSize: 14, fontWeight: 800, color: "#0f172a" };
const th = { padding: "8px 10px", fontWeight: 800, fontSize: 11.5, color: "#334155",
             whiteSpace: "nowrap", textAlign: "left", background: "#f1f5f9",
             borderBottom: "1px solid #e2e8f0" };
const td = { padding: "7px 10px", fontSize: 12.5, whiteSpace: "nowrap",
             borderBottom: "1px solid #f1f5f9", verticalAlign: "top" };
const muted = { fontSize: 12, color: "#64748b" };
const mono = { fontFamily: "monospace", fontWeight: 700 };
const table = { borderCollapse: "collapse", width: "100%" };

const TONES = {
  red:   { bg: "#fef2f2", bd: "#fca5a5", fg: "#b91c1c" },
  amber: { bg: "#fffbeb", bd: "#fcd34d", fg: "#b45309" },
  green: { bg: "#f0fdf4", bd: "#86efac", fg: "#15803d" },
  grey:  { bg: "#f8fafc", bd: "#cbd5e1", fg: "#475569" },
};

function Badge({ text, tone }) {
  const t = TONES[tone] || TONES.grey;
  return (
    <span style={{ background: t.bg, color: t.fg, border: `1px solid ${t.bd}`, padding: "1px 8px",
                   borderRadius: 999, fontSize: 11, fontWeight: 800, letterSpacing: ".03em" }}>
      {text}
    </span>
  );
}

const dt = (v) => (v ? fmtDateTime(v, { sec: true }) : "—");
const norm = (s) => String(s || "").replace(/\s+/g, "").toUpperCase();

/* Load-cell readings of one capture: the non-zero values, the highest one in bold. */
function Readings({ values }) {
  const vals = (Array.isArray(values) ? values : [])
    .map((v) => ({ label: String(v?.label ?? ""), val: Number(v?.scaled ?? v?.raw) }))
    .filter((v) => Number.isFinite(v.val) && v.val !== 0);
  if (!vals.length) return <span style={muted}>—</span>;
  let max = vals[0];
  for (const v of vals) if (v.val > max.val) max = v;
  return (
    <span>
      <b>{max.val}</b> <span style={muted}>(reading {max.label})</span>
      <div style={{ ...muted, fontSize: 11, marginTop: 2, whiteSpace: "normal", minWidth: 220 }}>
        {vals.map((v, i) => (
          <span key={i} style={{ marginRight: 8, fontWeight: v === max ? 800 : 400,
                                 color: v === max ? "#0f172a" : undefined }}>
            {v.label}: {v.val}
          </span>
        ))}
      </div>
    </span>
  );
}

function verdictView(r) {
  const last = r.last_semi;
  const where = (x) => x?.machine_name || x?.line_name || "";
  const n = (kind) => (r.events || []).filter((e) => e.kind === kind && e.sent);
  const lines = [];
  let tone, title;
  switch (r.verdict) {
    case "REDBIN_LOCKED": {
      tone = "red"; title = "RED BIN LOCKED";
      const l = r.lock || {};
      lines.push(`Locked in Red Bin ${l.red_bin_number || ""} (${l.record_status || "—"}) since ${dt(l.locked_at)}.`);
      lines.push("The Final rejects this part (L240) until Quality unlocks it in the Red Bin portal.");
      if (last) lines.push(`Semi-Auto: last test ${last.result} at ${dt(last.ts)}.`);
      const rj = n("REDBIN_REJECT");
      if (rj.length) lines.push(`Rejected at the Final ${rj.length} time${rj.length > 1 ? "s" : ""}, last at ${dt(rj[rj.length - 1].ts)}.`);
      break;
    }
    case "SEMI_NG": {
      tone = "red"; title = "SEMI-AUTO NG (LOAD CELL)";
      lines.push(`Last Semi-Auto test: NG at ${dt(last.ts)} on ${where(last)}.`);
      lines.push("The Final rejects this part (L230) until it passes a re-test at Semi-Auto.");
      const rj = n("LOADCELL_REJECT");
      if (rj.length) lines.push(`Rejected at the Final ${rj.length} time${rj.length > 1 ? "s" : ""}, last at ${dt(rj[rj.length - 1].ts)}.`);
      break;
    }
    case "OK":
      tone = "green"; title = "OK";
      lines.push(`Last Semi-Auto test: OK at ${dt(last.ts)} on ${where(last)}.`
                 + (r.semi_had_ng ? " It was NG earlier and passed the re-test." : ""));
      if (r.lock) lines.push(`Red Bin ${r.lock.red_bin_number || ""}: unlocked${r.lock.unlocked_at ? ` at ${dt(r.lock.unlocked_at)}` : ""}.`);
      break;
    case "NO_SEMI":
      tone = "amber"; title = "NO SEMI-AUTO TEST";
      lines.push("MES has no Semi-Auto result for this code (or this line has no Semi-Auto in MES).");
      if (r.lock) lines.push(`Red Bin ${r.lock.red_bin_number || ""}: unlocked${r.lock.unlocked_at ? ` at ${dt(r.lock.unlocked_at)}` : ""}.`);
      break;
    default:
      tone = "grey"; title = "NOT FOUND";
      lines.push("No record of this part code in MES or in the Red Bin portal. Check the code.");
  }
  if (r.lock_error) lines.push("The Red Bin portal could not be read, so the lock status is unknown.");
  return { tone, title, lines };
}

function eventView(e) {
  if (e.kind === "COUNT") {
    return { text: `Counted ${e.result}${e.code_may_lag ? " *" : ""}`, tone: e.result === "NG" ? "red" : "green" };
  }
  const what = e.kind === "REDBIN_REJECT" ? "Red Bin reject" : "Load cell NG reject";
  return e.sent
    ? { text: `${what} sent (${e.bit || "bit"})`, tone: "red" }
    : { text: `${what} NOT sent (Final PLC offline)`, tone: "amber" };
}

export default function PartStatus() {
  const { token } = useAuth();
  const [params, setParams] = useSearchParams();
  const [code, setCode] = useState(() => params.get("code") || "");
  const [res, setRes] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const inputRef = useRef(null);
  const reqRef = useRef(0);

  const check = async (raw) => {
    const q = norm(raw ?? code);
    if (!q) { setError("Enter a part code."); return; }
    setCode(q); setError("");
    setParams((prev) => { const s = new URLSearchParams(prev); s.set("code", q); return s; }, { replace: true });
    const my = ++reqRef.current;
    setLoading(true); setRes(null);
    try {
      const r = await api.get(`/api/quality/part-status?code=${encodeURIComponent(q)}`, token);
      if (my !== reqRef.current) return;          // a newer check started meanwhile
      setRes(r);
      setTimeout(() => { try { inputRef.current?.select(); } catch { /* */ } }, 0);
    } catch (e) {
      if (my === reqRef.current) setError(`Could not check the part: ${e?.message || "error"}`);
    } finally {
      if (my === reqRef.current) setLoading(false);
    }
  };

  useEffect(() => {
    const p = params.get("code");
    if (p) check(p);
    else setTimeout(() => inputRef.current?.focus(), 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const v = res && verdictView(res);
  const t = v && TONES[v.tone];
  const lock = res?.lock;
  const events = res?.events || [];
  const lagNote = events.some((e) => e.code_may_lag);

  return (
    <div style={{ padding: "18px 22px 30px", color: "#0f172a", maxWidth: 1100, margin: "0 auto",
                  boxSizing: "border-box" }}>
      <PageTopbar leading="Part" accent="Status" />

      <div style={{ ...card, marginTop: 14, display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <div style={{ flex: "1 1 260px", minWidth: 0 }}>
          <label style={{ fontSize: 11, fontWeight: 800, color: "#475569", letterSpacing: ".04em" }}>PART CODE</label>
          <input ref={inputRef} value={code}
            onChange={(e) => setCode(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") check(); }}
            placeholder="Scan or type the part code"
            autoComplete="off" spellCheck={false}
            style={{ width: "100%", boxSizing: "border-box", marginTop: 4, padding: "9px 11px", fontSize: 14,
                     border: "1px solid #cbd5e1", borderRadius: 8, fontFamily: "monospace", height: 40 }} />
        </div>
        <button onClick={() => check()} disabled={loading}
          style={{ padding: "0 22px", height: 40, fontSize: 13, fontWeight: 800, border: "none",
                   borderRadius: 8, background: "#2563eb", color: "#fff", cursor: loading ? "wait" : "pointer" }}>
          {loading ? "Checking…" : "Check"}
        </button>
      </div>

      {error && (
        <div style={{ ...card, background: TONES.red.bg, borderColor: TONES.red.bd, color: TONES.red.fg,
                      fontWeight: 700, fontSize: 13 }}>{error}</div>
      )}

      {v && (
        <div style={{ ...card, background: t.bg, border: `2px solid ${t.bd}`, padding: "16px 18px" }}>
          <div style={{ ...mono, fontSize: 12.5, color: "#334155", wordBreak: "break-all" }}>{res.part_code}</div>
          <div style={{ fontSize: 26, fontWeight: 900, color: t.fg, letterSpacing: ".02em", margin: "4px 0 6px" }}>
            {v.title}
          </div>
          {v.lines.map((l, i) => (
            <div key={i} style={{ fontSize: 13.5, color: "#1e293b", lineHeight: 1.5 }}>{l}</div>
          ))}
          <div style={{ ...muted, fontSize: 11, marginTop: 6 }}>Checked at {dt(res.checked_at)}</div>
        </div>
      )}

      {res && res.verdict !== "NOT_FOUND" && (
        <>
          <div style={card}>
            <h3 style={h3}>Red Bin</h3>
            {res.lock_error && <div style={{ ...muted, color: TONES.amber.fg }}>The Red Bin portal could not be read.</div>}
            {!res.lock_error && !lock && <div style={muted}>Not in the Red Bin portal.</div>}
            {lock && (
              <div style={{ overflowX: "auto" }}>
                <table style={table}>
                  <thead><tr>
                    <th style={th}>Status</th><th style={th}>Red Bin</th><th style={th}>Record</th>
                    <th style={th}>Part</th><th style={th}>Locked</th><th style={th}>Unlocked</th>
                  </tr></thead>
                  <tbody><tr>
                    <td style={td}><Badge text={lock.status} tone={lock.status === "LOCKED" ? "red" : "green"} /></td>
                    <td style={{ ...td, ...mono }}>{lock.red_bin_number || "—"}</td>
                    <td style={td}>{lock.record_status || "—"}</td>
                    <td style={td}>{lock.part_name || "—"}</td>
                    <td style={td}>{dt(lock.locked_at)}</td>
                    <td style={td}>{lock.unlocked_at ? dt(lock.unlocked_at) : "—"}</td>
                  </tr></tbody>
                </table>
              </div>
            )}
          </div>

          <div style={card}>
            <h3 style={h3}>Semi-Auto tests (load cell)</h3>
            {!res.semi.length && !res.extra_loads.length && <div style={muted}>No Semi-Auto test with this code.</div>}
            {!!res.semi.length && (
              <div style={{ overflowX: "auto" }}>
                <table style={table}>
                  <thead><tr>
                    <th style={th}>#</th><th style={th}>Time</th><th style={th}>Machine</th>
                    <th style={th}>Result</th><th style={th}>Highest reading</th>
                  </tr></thead>
                  <tbody>
                    {res.semi.map((s, i) => (
                      <tr key={i}>
                        <td style={td}>{i + 1}</td>
                        <td style={td}>{dt(s.ts)}</td>
                        <td style={td}>{s.machine_name || s.line_name}</td>
                        <td style={td}><Badge text={s.result || "—"} tone={s.result === "NG" ? "red" : s.result === "OK" ? "green" : "grey"} /></td>
                        <td style={td}><Readings values={s.readings} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {!!res.extra_loads.length && (
              <div style={{ overflowX: "auto", marginTop: 10 }}>
                <div style={{ ...muted, marginBottom: 6 }}>Load-cell captures with no OK/NG result:</div>
                <table style={table}>
                  <thead><tr><th style={th}>Time</th><th style={th}>Machine</th><th style={th}>Highest reading</th></tr></thead>
                  <tbody>
                    {res.extra_loads.map((l, i) => (
                      <tr key={i}>
                        <td style={td}>{dt(l.ts)}</td>
                        <td style={td}>{l.machine_name || "—"}</td>
                        <td style={td}><Readings values={l.readings} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div style={card}>
            <h3 style={h3}>Final</h3>
            {!events.length && <div style={muted}>Not seen at the Final yet.</div>}
            {!!events.length && (
              <div style={{ overflowX: "auto" }}>
                <table style={table}>
                  <thead><tr><th style={th}>Time</th><th style={th}>Line</th><th style={th}>Event</th></tr></thead>
                  <tbody>
                    {events.map((e, i) => {
                      const ev = eventView(e);
                      return (
                        <tr key={i}>
                          <td style={td}>{dt(e.ts)}</td>
                          <td style={td}>{e.line_name || "—"}</td>
                          <td style={td}><Badge text={ev.text} tone={ev.tone} /></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {lagNote && (
              <div style={{ ...muted, fontSize: 11, marginTop: 8 }}>
                * On this line the Final count is sometimes saved with the previous part's code.
                The reject signals are always for this part.
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}

/**
 * Breakdown Slip page → "Retro check" tab (2026-11-19).
 * Every slip maintenance / tool room have CLOSED gets its retro check (the
 * slip's back side): production fills it and sends it to Quality, Quality
 * signs it.  Three lists: Production to fill · With Quality · Signed.
 * 25-Nov: production signs (line leader) and sends to the line's in-charge, who
 * approves and sends it to Quality — fourth list "With In-charge".
 * A row opens the slip on its back side (BreakdownSlipPaper, retroEdit).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import BreakdownSlipPaper, { RT_LABEL } from "./BreakdownSlipPaper";
import ZoneLineChips from "./ZoneLineChips";
import { useZoneLine } from "../utils/zoneLine";
import { fmtDateTime } from "../utils/dateFmt";

const BUCKETS = [
  { key: "production", label: "Production to fill" },
  { key: "incharge", label: "With In-charge" },
  { key: "quality", label: "With Quality for sign" },
  { key: "done", label: "Signed (last 60 days)" },
];
const SRC_TXT = { "AUTO-MAINT": "Maintenance", "AUTO-TOOLROOM": "Tool Room", MANUAL: "Manual slip" };
const CHIP = {
  pending: ["#fef3c7", "#b45309"], draft: ["#fef3c7", "#b45309"], returned: ["#fee2e2", "#b91c1c"],
  incharge: ["#ede9fe", "#6d28d9"], approved: ["#ccfbf1", "#0f766e"],
  submitted: ["#dbeafe", "#1d4ed8"], signed: ["#dcfce7", "#15803d"],
};
const rowZone = (r) => r.zone, rowLine = (r) => r.line;
// 18-Dec-2026 (operator): when the retro check was received (the slip closed) and, until Quality signs,
// how long ago — after the shift, in a sober colour
const RECV = { background: "#edf2f8", color: "#35577a", border: "1px solid #d6e0ec", borderRadius: 999,
               padding: "0 8px", fontWeight: 600, whiteSpace: "nowrap" };
const since = (iso, now) => {
  const t = Date.parse(String(iso || ""));
  if (!Number.isFinite(t)) return "";
  const m = Math.max(0, Math.floor((now - t) / 60000));
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ${String(m % 60).padStart(2, "0")} min ago`;
  return `${Math.floor(h / 24)} d ${h % 24} h ago`;
};
const dmy = (s) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s || ""));
  return m ? `${m[3]}-${m[2]}-${m[1]}` : "";
};

export default function RetroCheckList({ token, active, onInfo, openKey = "" }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [bucket, setBucket] = useState(null);
  const [view, setView] = useState(null);
  // "… ago" runs on the server's clock: now = this PC's time + (server − PC) at the last load, every 30 s
  const [clock, setClock] = useState({ now: 0, skew: 0 });
  useEffect(() => {
    const t = setInterval(() => setClock((c) => ({ ...c, now: Date.now() })), 30000);
    return () => clearInterval(t);
  }, []);

  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/bd-retro/list?state=all", token);
      const pc = Date.now(), sn = Date.parse(String(r?.now || ""));
      setClock({ now: pc, skew: Number.isFinite(sn) ? sn - pc : 0 });
      setData(r); setErr("");
      if (onInfo) onInfo({ counts: r.counts, can_fill: r.can_fill, can_sign: r.can_sign });
    } catch (e) {
      setErr(e?.message || "Could not load the retro checks");
    }
  }, [token, onInfo]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const t = setInterval(load, active ? 20000 : 60000);
    return () => clearInterval(t);
  }, [load, active]);


  // Quality starts on its own list, production on theirs
  const cur = bucket || (data && data.can_sign && !data.can_fill ? "quality" : "production");
  const inBucket = useMemo(() => (data?.rows || []).filter((r) => r.bucket === cur), [data, cur]);
  // 2026-11-26 (operator): ZONE / LINE chips like the Breakdown slips tab (within the picked list)
  const zf = useZoneLine(inBucket, rowZone, rowLine);
  const shown = inBucket.filter(zf.match);
  const zpick = zf.pick;

  // ?slip=<src>:<id> from Pending Tasks → open that slip's retro check once
  const openDone = useRef(false);
  useEffect(() => {
    if (openDone.current || !openKey || !data) return;
    openDone.current = true;
    const r = (data.rows || []).find((x) => x.key === openKey);
    if (r) { setBucket(r.bucket); zpick(r.zone, r.line); setView(r); }
  }, [openKey, data, zpick]);

  return (
    <div style={{ marginTop: 10 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", margin: "6px 0 10px" }}>
        {BUCKETS.map((b) => (
          <button key={b.key} onClick={() => { setBucket(b.key); zf.pick("", ""); }} style={pill(cur === b.key)}>
            {b.label} <span style={badge(cur === b.key, b.key)}>{data ? data.counts[b.key] : "…"}</span>
          </button>
        ))}
        <button onClick={load} style={{ ...ghost, marginLeft: "auto" }}>↻ Refresh</button>
      </div>
      <div style={{ fontSize: 12.5, color: "#64748b", margin: "0 0 10px" }}>
        The back side of every breakdown slip closed by maintenance / tool room
        {data?.from ? ` (from ${dmy(data.from)})` : ""}: production fills the retro check, picks OK / NG, signs
        (line leader) and sends it to the line&apos;s in-charge; the in-charge approves and sends it to Quality; once
        Quality signs, it is saved with the slip and printed as page 2 of its PDF.
      </div>
      <ZoneLineChips f={zf} />
      <div style={{ border: "1px solid #e5e7eb", borderRadius: 14, background: "#fff", overflow: "hidden", maxWidth: 900 }}>
        {err && <div style={{ padding: 16, color: "#b91c1c", fontWeight: 700 }}>{err}</div>}
        {!data && !err && <div style={{ padding: 16, color: "#94a3b8" }}>Loading…</div>}
        {data && shown.length === 0 && (
          <div style={{ padding: 16, color: "#94a3b8" }}>
            {cur === "production" ? "No retro check to fill. 👍" : cur === "incharge" ? "Nothing with the in-charges."
              : cur === "quality" ? "Nothing waiting for Quality's sign." : "No signed retro check yet."}
          </div>
        )}
        {shown.map((r) => {
          const c = CHIP[r.retro_status] || ["#f1f5f9", "#475569"];
          return (
            <div key={r.key} onClick={() => setView(r)}
                 style={{ padding: "12px 14px", borderTop: "1px solid #eef2f7", cursor: "pointer",
                          borderLeft: `4px solid ${r.src === "AUTO-TOOLROOM" ? "#b45309" : r.src === "MANUAL" ? "#7c3aed" : "#0e7490"}` }}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                <b style={{ fontSize: 14 }}>#{r.id} · {r.line} <span style={{ color: "#94a3b8", fontWeight: 500 }}>· {r.machine_no || "—"}</span></b>
                <span style={{ background: c[0], color: c[1], borderRadius: 999, padding: "2px 10px", fontSize: 12, fontWeight: 800 }}>
                  {RT_LABEL[r.retro_status] || r.retro_status}
                </span>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 5, fontSize: 12, color: "#475569" }}>
                <span style={{ fontWeight: 700 }}>{SRC_TXT[r.src] || r.src}</span>
                <span>· {r.zone}</span>
                {r.machine_name && <span>· {r.machine_name}</span>}
                <span>· B/D {dmy(r.bd_start_date || r.slip_date)} {String(r.bd_start_time || "").slice(0, 5)}</span>
                {r.shift && <span>· shift {r.shift}</span>}
                {r.received_at && (
                  <span style={RECV} data-rt-received="" title="When the retro check came to production (the slip was closed)">
                    Received {fmtDateTime(r.received_at)}
                    {r.bucket !== "done" && clock.now > 0 && <> · <b>{since(r.received_at, clock.now + clock.skew)}</b></>}
                  </span>
                )}
                {["submitted", "incharge", "approved"].includes(r.retro_status) && r.prod_by && <span>· sent by {r.prod_by}</span>}
                {r.retro_status === "signed" && r.qa_name && <span>· signed by {r.qa_name}</span>}
              </div>
              {r.retro_status === "returned" && r.return_note && (
                <div style={{ marginTop: 5, fontSize: 12, color: "#b91c1c", fontWeight: 600 }}>Rejected by {String(r.return_by || "Quality").toUpperCase()}: {r.return_note}</div>
              )}
            </div>
          );
        })}
      </div>
      {view && (
        <BreakdownSlipPaper row={view} showRetro retroEdit startSide="back" onRetroChange={load}
                            onClose={() => setView(null)} />
      )}
    </div>
  );
}

const pill = (on, small) => ({
  background: on ? "#2563eb" : "#fff", color: on ? "#fff" : "#334155",
  border: `1px solid ${on ? "#2563eb" : "#cbd5e1"}`, borderRadius: 999, padding: small ? "5px 12px" : "7px 16px",
  fontSize: small ? 13 : 14, fontWeight: 600, cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 8,
});
const badge = (on, key) => ({
  background: on ? "#fff" : (key === "done" ? "#dcfce7" : "#fee2e2"), color: on ? "#1d4ed8" : (key === "done" ? "#15803d" : "#b91c1c"),
  borderRadius: 999, padding: "0 8px", fontSize: 12, fontWeight: 800, lineHeight: "20px", minWidth: 20, textAlign: "center",
});
const ghost = { background: "#fff", color: "#2563eb", border: "1px solid #bfdbfe", borderRadius: 8,
  padding: "8px 14px", fontSize: 13, cursor: "pointer", fontWeight: 600 };

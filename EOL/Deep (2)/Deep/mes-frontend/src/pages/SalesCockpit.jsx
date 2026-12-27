// pages/SalesCockpit.jsx — the TBDI Sales & Capacity Cockpit inside the MES (Production menu).
// 2026-12-02 (operator): "sales wala MES me ek tab bana ke add kar de, production wale me";
// nothing else in the MES or CMS changes.
// The cockpit is its own app on this server (tbdi.service): :5757 = full app (upload, edit, masters),
// :5758 = view only (Forecast Report, Manpower Gauges, Dispatch & Manpower). This page frames it from
// the same host the MES was opened on. Full access to this page = the full app; read = view only.
import { useEffect, useState } from "react";
import PageTopbar from "../components/PageTopbar";
import { useAuth } from "../context/AuthContext";

const FULL_PORT = 5757;
const VIEW_PORT = 5758;
const PING_TIMEOUT_MS = 8000;

export default function SalesCockpit() {
  const { canWrite } = useAuth();
  const full = canWrite("sales-cockpit");
  const host = window.location.hostname;
  const origin = `http://${host}:${full ? FULL_PORT : VIEW_PORT}`;
  const src = full ? `${origin}/` : `${origin}/report`;
  // An https MES page cannot frame the http cockpit (mixed content): offer the new-tab link only.
  const secure = window.location.protocol === "https:";
  const [state, setState] = useState(secure ? "secure" : "checking");   // checking | ok | down | secure

  useEffect(() => {
    if (secure) return undefined;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), PING_TIMEOUT_MS);
    fetch(`${origin}/api/ping`, { mode: "no-cors", cache: "no-store", signal: ctl.signal })
      .then(() => setState("ok"))
      .catch(() => setState("down"))
      .finally(() => clearTimeout(timer));
    return () => { clearTimeout(timer); ctl.abort(); };
  }, [origin, secure]);

  const box = { margin: "40px auto", maxWidth: 620, padding: "22px 26px", borderRadius: 12,
                border: "1px solid #e2e8f0", background: "#fff", color: "#334155", fontSize: 14, lineHeight: 1.55 };

  return (
    <div style={{ padding: "18px 22px 12px", color: "#0f172a" }}>
      <PageTopbar leading="Sales" accent="Cockpit" />
      <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap",
                    margin: "10px 0 8px", fontSize: 12.5, color: "#64748b" }}>
        <span>
          {full ? "Sales forecast, FN plans, capacity and manpower — full app (upload, edit, masters)."
                : "Sales forecast, Manpower Gauges and Dispatch & Manpower — view only."}
        </span>
        <a href={src} target="_blank" rel="noopener noreferrer"
           style={{ marginLeft: "auto", color: "#2563eb", fontWeight: 700, textDecoration: "none" }}>
          Open in new tab ↗
        </a>
      </div>
      {state === "down" && (
        <div style={box}>
          <div style={{ fontWeight: 800, color: "#b91c1c", marginBottom: 6 }}>Sales Cockpit is not reachable from this device</div>
          The cockpit answers on port {full ? FULL_PORT : VIEW_PORT} of the MES server ({host}). Check that the
          service is running and that the port is open in the server firewall, then reload this page.
        </div>
      )}
      {state === "secure" && (
        <div style={box}>
          <div style={{ fontWeight: 800, marginBottom: 6 }}>Open the Sales Cockpit in a new tab</div>
          This MES page is on a secure (https) address, which cannot show the cockpit inside it.
          Use “Open in new tab” above.
        </div>
      )}
      {(state === "checking" || state === "ok") && (
        <iframe title="Sales Cockpit" src={src}
          style={{ width: "100%", height: "calc(100vh - 150px)", minHeight: 480,
                   border: "1px solid #e2e8f0", borderRadius: 12, background: "#fff" }} />
      )}
    </div>
  );
}

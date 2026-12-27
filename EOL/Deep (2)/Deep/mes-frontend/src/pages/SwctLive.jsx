// pages/SwctLive.jsx — SWCT Live for YNC-SS Seat Track inside the MES (Production menu). 2026-12-02.
// Operator: "production wale tab me add kar de, YNC ke liye live kar de, SWCT ke element track kar,
// har cycle ka aana chahiye". The timing runs as its own read-only service on this server
// (swct-live.service, :7490): it follows the CMS recordings of cameras SS-04 / SS-05 and the PLC cycle
// table. This page frames it and hands it the MES login with postMessage (never in the URL).
//
// 2026-12-04 (operator: "new window me jana padta hai, ab ye na karna pade"): the MES is opened as
// https://mes.local, and an https page may not frame http://<host>:7490, so this tab only offered
// "Open in new tab". The MES web server now passes /swct/ through to the service (serve_prod.py), so
// the page is framed from the MES's own address — on https, on the LAN IP and over Tailscale alike.
// If /swct/ is not there (older web server), it falls back to the direct :7490 address as before.
import { useEffect, useRef, useState } from "react";
import PageTopbar from "../components/PageTopbar";
import { useAuth } from "../context/AuthContext";

const PORT = 7490;
const PROXY = "/swct/";            // same address as the MES (serve_prod.py -> :7490)
const PING_TIMEOUT_MS = 6000;

async function ping(url, opts) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), PING_TIMEOUT_MS);
  try { return await fetch(url, { cache: "no-store", ...opts, signal: ctl.signal }); }
  finally { clearTimeout(timer); }
}

// 2026-12-02: view="pareto" opens the Pareto tab (loss vs SWCT per element) — menu item "SWCT Pareto (YNC)".
export default function SwctLive({ view }) {
  const hash = view === "pareto" ? "#pareto" : "";
  const { token } = useAuth();
  const host = window.location.hostname;
  const secure = window.location.protocol === "https:";
  const direct = `http://${host}:${PORT}`;
  const [mode, setMode] = useState("checking");   // checking | proxy | direct | down | secure
  const origin = mode === "proxy" ? window.location.origin : direct;
  const base = mode === "proxy" ? PROXY : direct + "/";
  const frame = useRef(null);

  useEffect(() => {
    let live = true;
    (async () => {
      try {   // the SWCT service answers {"ok":true}; an older web server answers the MES index.html instead
        const r = await ping(PROXY + "api/ping");
        const d = r.ok && (r.headers.get("content-type") || "").includes("json") ? await r.json() : null;
        if (d && d.ok) { if (live) setMode("proxy"); return; }
      } catch { /* fall back to the direct address */ }
      if (secure) { if (live) setMode("secure"); return; }
      try { await ping(`${direct}/api/ping`, { mode: "no-cors" }); if (live) setMode("direct"); }
      catch { if (live) setMode("down"); }
    })();
    return () => { live = false; };
  }, [direct, secure]);

  // The framed page asks for the login; answer only that frame, only to its own origin.
  useEffect(() => {
    const send = () => {
      const w = frame.current && frame.current.contentWindow;
      if (w && token) w.postMessage({ type: "mes-token", token }, origin);
    };
    const onMsg = (e) => {
      if (e.origin === origin && e.data && e.data.type === "swct-need-token"
          && frame.current && e.source === frame.current.contentWindow) send();
    };
    window.addEventListener("message", onMsg);
    const el = frame.current;
    if (el) el.addEventListener("load", send);
    return () => { window.removeEventListener("message", onMsg); if (el) el.removeEventListener("load", send); };
  }, [origin, token, mode]);

  const box = { margin: "40px auto", maxWidth: 620, padding: "22px 26px", borderRadius: 12,
                border: "1px solid #e2e8f0", background: "#fff", color: "#334155", fontSize: 14, lineHeight: 1.55 };
  const framed = mode === "proxy" || mode === "direct";

  return (
    <div style={{ padding: "18px 22px 12px", color: "#0f172a" }}>
      <PageTopbar leading="SWCT" accent={view === "pareto" ? "Pareto" : "Live"} />
      <div style={{ display: "flex", justifyContent: "flex-end", margin: "6px 0 6px", fontSize: 12.5, minHeight: 18 }}>
        {(framed || mode === "secure") && (
          <a href={base + hash} target="_blank" rel="noopener noreferrer"
             style={{ color: "#2563eb", fontWeight: 700, textDecoration: "none" }}>
            Open in new tab ↗
          </a>
        )}
      </div>
      {mode === "down" && (
        <div style={box}>
          <div style={{ fontWeight: 800, color: "#b91c1c", marginBottom: 6 }}>SWCT service not reachable</div>
          Server {host}, port {PORT}. Check the swct-live service and the firewall, then reload.
        </div>
      )}
      {mode === "secure" && (
        <div style={box}>
          <div style={{ fontWeight: 800, marginBottom: 6 }}>Open in a new tab</div>
          This page cannot be shown inside an https address. Use “Open in new tab” above.
        </div>
      )}
      {framed && (
        <iframe ref={frame} title="SWCT Live" src={base + hash}
          style={{ width: "100%", height: "calc(100vh - 128px)", minHeight: 480,
                   border: "1px solid #e2e8f0", borderRadius: 12, background: "#fff" }} />
      )}
    </div>
  );
}

// PeffSheet.jsx  (/peff-sheet)  2026-09-07
// ───────────────────────────────────────────────────────────────────────
// Hosts the standalone PEFF hourly-production check-sheet inside the MES.
// The sheet is a fully self-contained HTML document (its own CSS / JS / SVG
// form + html2canvas/jsPDF export), so it runs cleanest in an <iframe> that
// isolates its scripts and styles from the React app. Because the file is
// served from the MES origin (public/peff-sheet.html → /peff-sheet.html), its
// own JS can later call the MES /api/* directly (same-origin) to auto-fill the
// fields for a chosen line / shift / date.
import { useEffect, useRef } from "react";
import PageTopbar from "../components/PageTopbar";
import { useSignPadHost } from "../components/SignPad";

export default function PeffSheet() {
  const frame = useRef(null);
  // 28-Nov-2026 (operator) — the header's Refresh reloads only the sheet's data (same line,
  // shift and date; typed entries are saved first), not the whole page.  The sheet answers
  // through window.peffReloadData; until it has loaded, Refresh reloads the page as before.
  useEffect(() => {
    const own = () => {
      const w = frame.current && frame.current.contentWindow;
      let fn = null;
      try { fn = w && w.peffReloadData; } catch { fn = null; }
      if (typeof fn === "function") return fn();
      window.location.reload();
      return undefined;
    };
    window.__mesPageRefresh = own;
    return () => { if (window.__mesPageRefresh === own) delete window.__mesPageRefresh; };
  }, []);
  // 2026-12-05 (operator): "checked by sign ke liye bhi signature box bana de OJT jaise" — the sheet's
  // CHECKED BY box opens the OJT sign pad here, over the whole page (on the panels the sheet behind it
  // is not drawn while signing).  The sheet calls window.__mesSignPad({title, who}) and gets the PNG
  // data URL, or null when the pad is closed; it saves the sign itself (PUT /api/peff-approval/direct-sign).
  const signPad = useSignPadHost();         // components/SignPad.jsx (shared with the Management page's Hourly viewer)
  return (
    // 2026-11-23 — vh-fill (index.html): the visible height on a phone browser, so the
    // sheet's bottom buttons are not under the address bar
    <div className="vh-fill" style={{ display: "flex", flexDirection: "column",
                  background: "#fff", minHeight: 0 }}>
      <PageTopbar leading="Hourly Monitoring" accent="Sheet" />
      {/* 2026-11-23 — a notification (Hourly Sheet for approval) opens
          /peff-sheet?line_id=&date=&shift=: the sheet opens on that line */}
      <iframe
        ref={frame}
        src={"/peff-sheet.html" + (/[?&]line_id=\d+/.test(window.location.search) ? window.location.search : "")}
        title="Hourly Monitoring Sheet"
        style={{ flex: 1, width: "100%", border: "none", minHeight: 0 }}
      />
      {signPad}
    </div>
  );
}

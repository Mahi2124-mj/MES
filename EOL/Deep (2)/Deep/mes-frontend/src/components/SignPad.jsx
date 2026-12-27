/**
 * SignPad — sign on the screen (2026-11-27).
 *
 * Operator: "jo operator ka sign wala input hai usme click karte hi screen pe bada
 * input box open ho usme sign kare toh save ho jaye sign screen se hi".  A big
 * drawing box over the page: sign with a finger, pen or mouse, then Save.  The
 * result is a PNG (dark ink on a transparent sheet, cropped to the ink, at most
 * 480 × 160 px) handed to onSave as a data URL.  Used by the OJT sheet's
 * Signature cells (components/OjtRecords.jsx).
 * 2026-11-27 (operator: "sign smooth nahi hai, straight line and angles, letter poora likhne ke baad
 * visible hota hai"): on the 4K panel (IR touch, 3× pixels) every stroke repainted a 2019 × 1144 canvas,
 * frames fell to ~117 ms and the page got ~14 touch points a second, ~110 ms late.  Now the canvas is
 * drawn at ≤ 1.25× (the saved picture is ≤ 480 × 160 anyway), with a low-latency ("desynchronized")
 * context, at most one draw per frame, and the points are joined by smooth curves, not straight lines.
 * 2026-11-27 (later; operator: "CIN ke saath attach OJT me operator sign karte hai toh sign box me lag feel
 * hota hai"): inside the MES app (Android WebView) every bit of ink made Android redraw the whole 4K screen
 * with the page under the dimmed backdrop, so drawing fell to ~45 fps (frames of 33 ms) and touches came
 * ~25 ms late.  While the box is open the page behind it is now hidden (html.mes-signing, nothing is
 * re-laid out, so it comes back as it was) and the backdrop is solid: measured on panel 30.20 in the app,
 * 60 fps while drawing, touches ~18 ms late and ~50% more touch points a second.
 * 2026-11-27 (later; operator: "CIN & OJT page ke blank OJT format me sign bahut smooth hai, CIN ke saath
 * attached OJT me bhi waisa kar de"): the attached OJT opens inside the CIN window, whose backdrop blurs
 * (backdrop-filter) — the pad, inside it, made the panel re-blur the whole 4K screen for every bit of ink:
 * 28 fps, touches ~35 ms late, ~23 points a second.  While signing every blur (and the dark-theme filter)
 * is switched off; nothing behind is shown anyway.  Measured in the app: 59 fps, ~18 ms, ~48 points/s,
 * the same as the blank form.
 */
import { useEffect, useRef, useState } from "react";
import { approveMode } from "../utils/signMode";

const INK = "#0f172a";
const OUT_W = 480, OUT_H = 160, PAD = 10;
const MAX_SCALE = 1.25;                 // canvas pixels per CSS pixel (was the device's 3×)
const HIDE_CSS = "html.mes-signing body *{visibility:hidden !important}"
  + "html.mes-signing [data-signpad],html.mes-signing [data-signpad] *{visibility:visible !important}"
  + "html.mes-signing *{backdrop-filter:none !important;-webkit-backdrop-filter:none !important}"
  + "html.mes-signing.mes-dark{filter:none !important}";
let hideCss = null, openPads = 0;
// the page behind the box is not drawn while signing (see the note above)
function hidePage(on) {
  if (typeof document === "undefined") return;
  if (!hideCss) { hideCss = document.createElement("style"); hideCss.setAttribute("data-signpad-css", ""); hideCss.textContent = HIDE_CSS; document.head.appendChild(hideCss); }
  openPads = Math.max(0, openPads + (on ? 1 : -1));
  document.documentElement.classList.toggle("mes-signing", openPads > 0);
}

// crop the drawing to its ink, scale it into OUT_W × OUT_H, PNG data URL
function exportInk(cv) {
  const ctx = cv.getContext("2d");
  const { width: w, height: h } = cv;
  const px = ctx.getImageData(0, 0, w, h).data;
  let x0 = w, y0 = h, x1 = -1, y1 = -1;
  for (let y = 0; y < h; y += 2) {
    for (let x = 0; x < w; x += 2) {
      if (px[(y * w + x) * 4 + 3] > 20) {
        if (x < x0) x0 = x; if (x > x1) x1 = x;
        if (y < y0) y0 = y; if (y > y1) y1 = y;
      }
    }
  }
  if (x1 < 0) return "";
  x0 = Math.max(0, x0 - PAD); y0 = Math.max(0, y0 - PAD);
  x1 = Math.min(w - 1, x1 + PAD); y1 = Math.min(h - 1, y1 + PAD);
  const cw = x1 - x0 + 1, ch = y1 - y0 + 1;
  const k = Math.min(1, OUT_W / cw, OUT_H / ch);
  const out = document.createElement("canvas");
  out.width = Math.max(1, Math.round(cw * k)); out.height = Math.max(1, Math.round(ch * k));
  const o = out.getContext("2d");
  o.imageSmoothingQuality = "high";
  o.drawImage(cv, x0, y0, cw, ch, 0, 0, out.width, out.height);
  return out.toDataURL("image/png");
}

// 2026-12-05 — the Hourly Sheet (public/peff-sheet.html, a same-origin iframe) asks the MES page around it for
// this pad to sign CHECKED BY: window.__mesSignPad({title, who}) → Promise<PNG data URL | null> (null = closed).
// A page that shows the sheet (PeffSheet.jsx; the Management page's Hourly viewer) calls useSignPadHost(on) and
// renders what it returns.  Without a host the sheet's box only shows.
export function useSignPadHost(on = true) {
  const [pad, setPad] = useState(null);
  const res = useRef(null);
  useEffect(() => {
    if (!on) return undefined;
    const host = (o) => new Promise((resolve) => {
      if (res.current) res.current(null);                  // a second request closes the first
      res.current = resolve;
      setPad({ title: String((o && o.title) || "Sign"), who: String((o && o.who) || "").slice(0, 120) });
    });
    window.__mesSignPad = host;
    // 2026-12-16 (operator): in a browser the sheet shows ✓ Approve in CHECKED BY instead of the pad (utils/signMode.js)
    window.__mesSignApprove = approveMode();
    return () => {
      if (window.__mesSignPad === host) { delete window.__mesSignPad; delete window.__mesSignApprove; }
      if (res.current) { res.current(null); res.current = null; }
      setPad(null);
    };
  }, [on]);
  const done = (img) => {
    const r = res.current;
    res.current = null;
    setPad(null);
    if (r) r(img || null);
  };
  return pad ? <SignPad title={pad.title} who={pad.who} onSave={(u) => done(u)} onClose={() => done(null)} /> : null;
}

export default function SignPad({ title = "Sign here", who = "", onSave, onClose }) {
  const ref = useRef(null);
  const ctxRef = useRef(null);
  // the stroke being drawn: its points, how many are drawn, the last curve end, the frame request
  const st = useRef({ id: null, pts: [], drawn: 0, mid: null, raf: 0 });
  const [empty, setEmpty] = useState(true);

  const setup = () => {
    const cv = ref.current; if (!cv) return;
    const r = cv.getBoundingClientRect(), k = Math.min(window.devicePixelRatio || 1, MAX_SCALE);
    cv.width = Math.max(1, Math.round(r.width * k)); cv.height = Math.max(1, Math.round(r.height * k));
    let ctx = ctxRef.current;
    if (!ctx) {
      try { ctx = cv.getContext("2d", { desynchronized: true }); } catch { ctx = null; }
      ctx = ctx || cv.getContext("2d"); ctxRef.current = ctx;
    }
    ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.strokeStyle = INK; ctx.fillStyle = INK;
    ctx.lineWidth = Math.max(2.2, 2.6 * k);
  };
  useEffect(() => {
    setup();
    hidePage(true);
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    const onResize = () => { setup(); setEmpty(true); };   // a rotated panel / phone: a fresh box
    window.addEventListener("resize", onResize);
    window.addEventListener("keydown", onKey);
    return () => { hidePage(false); window.removeEventListener("resize", onResize); window.removeEventListener("keydown", onKey); };
  }, []);                               // eslint-disable-line react-hooks/exhaustive-deps

  const at = (e) => {
    const cv = ref.current, r = cv.getBoundingClientRect();
    return { x: (e.clientX - r.left) * (cv.width / r.width), y: (e.clientY - r.top) * (cv.height / r.height) };
  };
  // draw the new points of the stroke as smooth curves: each point is the control point of a curve
  // between the midpoints of its two segments (so the line bends, it never shows a corner)
  const flush = () => {
    const s = st.current, ctx = ctxRef.current, P = s.pts;
    s.raf = 0;
    if (!ctx || P.length < 2 || s.drawn >= P.length) return;
    let m = s.mid || P[0];
    ctx.beginPath(); ctx.moveTo(m.x, m.y);
    for (let i = Math.max(1, s.drawn); i < P.length; i++) {
      const a = P[i - 1], b = P[i], nm = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      ctx.quadraticCurveTo(a.x, a.y, nm.x, nm.y); m = nm;
    }
    ctx.stroke();
    s.mid = m; s.drawn = P.length;
  };
  const down = (e) => {
    e.preventDefault();
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* old browser */ }
    const p = at(e), ctx = ctxRef.current;
    st.current = { id: e.pointerId, pts: [p], drawn: 1, mid: p, raf: 0 };
    ctx.beginPath(); ctx.arc(p.x, p.y, ctx.lineWidth / 2, 0, Math.PI * 2); ctx.fill();   // a dot counts too
    if (empty) setEmpty(false);
  };
  const move = (e) => {
    const s = st.current; if (s.id == null || s.id !== e.pointerId) return;
    e.preventDefault();
    // every point the browser has (a fast stroke can pack several into one event)
    const list = (typeof e.getCoalescedEvents === "function" && e.getCoalescedEvents()) || [];
    (list.length ? list : [e]).forEach(x => s.pts.push(at(x)));
    if (!s.raf) s.raf = requestAnimationFrame(flush);           // at most one draw per frame
  };
  const up = (e) => {
    const s = st.current; if (s.id == null || s.id !== e.pointerId) return;
    if (s.raf) { cancelAnimationFrame(s.raf); s.raf = 0; }
    flush();
    const ctx = ctxRef.current, last = s.pts[s.pts.length - 1];
    if (ctx && s.mid && last && s.pts.length > 1) { ctx.beginPath(); ctx.moveTo(s.mid.x, s.mid.y); ctx.lineTo(last.x, last.y); ctx.stroke(); }
    st.current = { id: null, pts: [], drawn: 0, mid: null, raf: 0 };
  };
  const clear = () => { const cv = ref.current; ctxRef.current.clearRect(0, 0, cv.width, cv.height); setEmpty(true); };
  const save = () => { const url = exportInk(ref.current); if (url) onSave(url); };

  return (
    <div role="dialog" aria-label={title} data-signpad
         style={{ position: "fixed", inset: 0, zIndex: 10800, background: "#334155", display: "flex",
                  // 2026-11-27 (operator: "signature box thoda neeche khulta hai, upar shift kar de"): near the top
                  alignItems: "flex-start", justifyContent: "center", padding: "max(16px, 4vh) 12px 12px", overflowY: "auto" }}>
      <div style={{ width: "min(960px, 100%)", background: "#fff", borderRadius: 14, padding: 16,
                    boxShadow: "0 20px 60px rgba(0,0,0,.35)", fontFamily: "'Barlow', system-ui, sans-serif" }}>
        <div style={{ display: "flex", alignItems: "baseline", gap: 10, marginBottom: 10, flexWrap: "wrap" }}>
          <div style={{ fontSize: 20, fontWeight: 800, color: "#0f172a" }}>✍️ {title}</div>
          {who && <div style={{ fontSize: 15, fontWeight: 700, color: "#475569" }}>{who}</div>}
        </div>
        <div style={{ position: "relative" }}>
          <canvas ref={ref} data-mes-draw="1" onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
                  style={{ display: "block", width: "100%", height: "min(420px, 55vh)", background: "#fff",
                           border: "2px dashed #94a3b8", borderRadius: 12, touchAction: "none", cursor: "crosshair",
                           userSelect: "none", willChange: "transform" }} />
          <div aria-hidden="true" style={{ position: "absolute", left: "8%", right: "8%", bottom: "26%",
                                           borderBottom: "1.5px solid #cbd5e1", pointerEvents: "none" }} />
          {empty && <div aria-hidden="true" style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center",
                                                     justifyContent: "center", color: "#94a3b8", fontSize: 18,
                                                     fontWeight: 600, pointerEvents: "none" }}>Sign inside this box</div>}
        </div>
        <div style={{ display: "flex", gap: 10, marginTop: 12, justifyContent: "flex-end", flexWrap: "wrap" }}>
          <button type="button" onClick={clear} disabled={empty}
                  style={{ padding: "11px 18px", borderRadius: 10, border: "1px solid #cbd5e1", background: "#f8fafc",
                           color: "#334155", fontSize: 15, fontWeight: 700, cursor: empty ? "not-allowed" : "pointer" }}>
            Clear</button>
          <button type="button" onClick={onClose}
                  style={{ padding: "11px 18px", borderRadius: 10, border: "1px solid #cbd5e1", background: "#fff",
                           color: "#334155", fontSize: 15, fontWeight: 700, cursor: "pointer" }}>Cancel</button>
          <button type="button" onClick={save} disabled={empty} data-signpad-save
                  style={{ padding: "11px 26px", borderRadius: 10, border: "none",
                           background: empty ? "#cbd5e1" : "linear-gradient(135deg,#1e40af,#2563eb)", color: "#fff",
                           fontSize: 15, fontWeight: 800, cursor: empty ? "not-allowed" : "pointer" }}>Save sign</button>
        </div>
      </div>
    </div>
  );
}

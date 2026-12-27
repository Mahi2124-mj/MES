// components/CinReminder.jsx — CIN reminder pop-up (2026-12-13, operator)
//
// "jo okay qty hai wo shift end me auto fill ho jaye, ng qty user fill karega, agar wo fill nahi karta hai toh
// next day CIN popup ke sath usko remind kara de according to monitoring days … monitoring day complete hone ke
// baad again popup se remind kara user ko quality ko send karne ke liye".
//
// Shown by App.jsx (CinReminderHost) only on the Supervisor, Management and Control Board pages (operator's
// choice) and only to production logins.  It asks GET /api/control-board/cin/reminders (the line of the screen,
// or every line of the login on the Control Board) every 5 minutes and, when a ● / □ note needs the NG qty of an
// earlier day or its monitoring is over (Send to Quality), opens that note's sheet in a pop-up with the reminder
// on top.  "Later (1 h)" or the sheet's ✕ hides it for an hour (this device, this login).
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../api/client";
import { usePanelFit } from "../utils/panelFit";

const CinSheet = lazy(() => import("../pages/ControlBoard").then(m => ({
  default: function CinSheetDoc(p) {
    return <m.SheetDoc sheet={m.CIN_SHEET} n={0} variants={m.CIN_VARIANTS} {...p} />;
  },
})));

const POLL_MS = 5 * 60 * 1000;
const LATER_MS = 60 * 60 * 1000;
const laterKey = u => "cin-remind-later:" + String(u || "");
function laterUntil(u) {
  try { return Number(localStorage.getItem(laterKey(u)) || 0) || 0; } catch { return 0; }
}
function setLater(u, t) {
  try { localStorage.setItem(laterKey(u), String(t)); } catch { /* this visit only */ }
}

const KIND = {
  fill: { bg: "#fffbeb", bd: "#f59e0b", fg: "#b45309" },
  send: { bg: "#f0fdf4", bd: "#22c55e", fg: "#15803d" },
};

export default function CinReminder({ scope }) {
  const { token, user } = useAuth();
  const panelFit = usePanelFit();
  const who = user?.username || user?.id || "";
  const [lineId, setLineId] = useState(null);         // null = resolving, 0 = every line of the login, -1 = unknown
  const [items, setItems] = useState([]);
  const [cur, setCur] = useState(null);               // the note shown (id)
  const [later, setLaterState] = useState(() => laterUntil(who));
  const [now, setNow] = useState(() => Date.now());
  const savedT = useRef(null);

  // the screen's line (a Supervisor / Management address names it), or every line on the Control Board
  useEffect(() => {
    let stop = false;
    if (scope?.all) { setLineId(0); return undefined; }
    const ref = String(scope?.ref || "");
    if (/^\d+$/.test(ref)) { setLineId(Number(ref)); return undefined; }
    setLineId(null);
    fetch(`/api/lines/resolve-ref/${encodeURIComponent(ref)}`)
      .then(r => (r.ok ? r.json() : null))
      .then(j => { if (!stop) setLineId(j && j.line_id ? Number(j.line_id) : -1); })
      .catch(() => { if (!stop) setLineId(-1); });
    return () => { stop = true; };
  }, [scope?.all, scope?.ref]);

  const load = useCallback(async (fresh = false) => {
    if (lineId == null || lineId < 0 || !token) return;
    try {
      const q = [lineId ? `line_id=${lineId}` : "", fresh ? "fresh=1" : ""].filter(Boolean).join("&");
      const j = await api.get(`/api/control-board/cin/reminders${q ? "?" + q : ""}`, token);
      setItems(Array.isArray(j?.items) ? j.items : []);
    } catch { /* network / restart: keep what is shown, ask again later */ }
  }, [lineId, token]);

  useEffect(() => {
    load(false);
    const t = setInterval(() => load(false), POLL_MS);
    return () => clearInterval(t);
  }, [load]);

  // "Later" runs out: show again (a timer, so a screen nobody touches still reminds)
  useEffect(() => {
    const left = later - Date.now();
    if (left <= 0) return undefined;
    const t = setTimeout(() => { setNow(Date.now()); load(true); }, left + 1000);
    return () => clearTimeout(t);
  }, [later, load]);

  useEffect(() => {
    if (!items.length) { setCur(null); return; }
    if (cur == null || !items.some(x => x.id === cur)) setCur(items[0].id);
  }, [items, cur]);

  useEffect(() => () => clearTimeout(savedT.current), []);

  const snooze = useCallback(() => {
    const t = Date.now() + LATER_MS;
    setLater(who, t);
    setLaterState(t);
  }, [who]);

  const onSaved = useCallback(() => {
    clearTimeout(savedT.current);
    savedT.current = setTimeout(() => load(true), 1500);
  }, [load]);

  const open = items.length > 0 && Math.max(now, Date.now()) >= later;
  if (!open || cur == null) return null;
  const i = Math.max(0, items.findIndex(x => x.id === cur));
  const it = items[i];
  const k = KIND[it.kind] || KIND.fill;
  const go = d => setCur(items[(i + d + items.length) % items.length].id);
  const btn = { border: "1px solid #cbd5e1", background: "#fff", color: "#0f172a", borderRadius: 10,
                padding: "8px 14px", fontSize: 14, fontWeight: 700, cursor: "pointer", whiteSpace: "nowrap",
                fontFamily: "inherit" };

  return (
    <div role="dialog" aria-label="Change Information Note reminder" data-cin-reminder
         style={{ position: "fixed", inset: 0, zIndex: 10500, background: "rgba(15,23,42,.55)",
                  backdropFilter: "blur(2px)", overflowY: "auto",
                  fontFamily: "'Barlow', 'Segoe UI', Roboto, Arial, sans-serif",
                  padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 16px) 12px 16px" }}>
      <div style={{ maxWidth: 1180, margin: "0 auto" }}>
        <div data-cin-reminder-card
             style={{ background: k.bg, border: `2px solid ${k.bd}`, borderRadius: 14, padding: "12px 16px",
                      marginBottom: 10, display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap",
                      boxShadow: "0 8px 24px rgba(15,23,42,.25)" }}>
          <span aria-hidden style={{ fontSize: 24 }}>🔔</span>
          <div style={{ flex: "1 1 420px", minWidth: 0 }}>
            <div style={{ fontSize: 12, fontWeight: 800, letterSpacing: ".05em", color: k.fg }}>
              CIN REMINDER{items.length > 1 ? ` · ${i + 1} OF ${items.length}` : ""}
            </div>
            <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", overflowWrap: "anywhere" }}>
              {it.no} · {it.line_name} · {it.label}{it.who ? ` · ${it.who}` : ""}
            </div>
            <div data-cin-reminder-text style={{ fontSize: 14, fontWeight: 700, color: k.fg, overflowWrap: "anywhere" }}>
              {it.text}
            </div>
            {it.kind === "fill" && (
              <div style={{ fontSize: 12, fontWeight: 600, color: "#475569" }}>
                In the note below: DATEWISE DETAILED STATUS OF OK / NG QTY (scroll down).
              </div>
            )}
          </div>
          {items.length > 1 && (
            <div style={{ display: "flex", gap: 6 }}>
              <button type="button" style={btn} onClick={() => go(-1)} aria-label="Previous note">‹</button>
              <button type="button" style={btn} onClick={() => go(1)} aria-label="Next note">›</button>
            </div>
          )}
          <button type="button" style={btn} onClick={snooze} data-cin-reminder-later>Later (1 h)</button>
        </div>
        <Suspense fallback={<div style={{ background: "#fff", borderRadius: 14, padding: 24, textAlign: "center",
                                          color: "#64748b", fontSize: 14 }}>Opening the note…</div>}>
          <CinSheet key={it.id} token={token} cinId={Number(it.id)} panelFit={panelFit}
                    onClose={snooze} onCinSaved={onSaved} />
        </Suspense>
      </div>
    </div>
  );
}

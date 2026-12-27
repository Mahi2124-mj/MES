// components/OitsReminder.jsx — OITS reminder pop-up (2026-12-23, operator)
//
// "reminder ata rahe control board and supervisor page pe jaise cin ka aata hai": the open issues of the OITS
// (Open Issues Tracking Sheet, Control Board Sheet 14) — Status not GREEN or Date Closed empty — from the day after
// Date Opened, overdue first.  Shown by App.jsx (OitsReminderHost) on the Control Board (every line of the login) and
// the Supervisor page (its line), to production logins.  Asks GET /api/control-board/oits/reminders every 5 minutes;
// opens the issue's sheet (its line and month) below the reminder.  "Later (1 h)" or the sheet's ✕ hides it for an
// hour (this device, this login).  Sits under the CIN reminder when both are due.
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../api/client";
import { usePanelFit } from "../utils/panelFit";

const OitsSheet = lazy(() => import("../pages/ControlBoard").then(m => ({
  default: function OitsSheetDoc(p) {
    const sheet = m.ALL.find(s => s.key === "oits");
    return <m.SheetDoc sheet={sheet} n={m.ALL.indexOf(sheet) + 1} variants={m.DOCS.oits} {...p} />;
  },
})));

const POLL_MS = 5 * 60 * 1000;
const LATER_MS = 60 * 60 * 1000;
const laterKey = u => "oits-remind-later:" + String(u || "");
function laterUntil(u) {
  try { return Number(localStorage.getItem(laterKey(u)) || 0) || 0; } catch { return 0; }
}
function setLater(u, t) {
  try { localStorage.setItem(laterKey(u), String(t)); } catch { /* this visit only */ }
}
const NOOP = () => {};

export default function OitsReminder({ scope }) {
  const { token, user } = useAuth();
  const panelFit = usePanelFit();
  const who = user?.username || user?.id || "";
  const [lineId, setLineId] = useState(null);         // null = resolving, 0 = every line of the login, -1 = unknown
  const [items, setItems] = useState([]);
  const [cur, setCur] = useState(null);               // the issue shown (id)
  const [later, setLaterState] = useState(() => laterUntil(who));
  const [now, setNow] = useState(() => Date.now());
  const savedT = useRef(null);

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

  const load = useCallback(async () => {
    if (lineId == null || lineId < 0 || !token) return;
    try {
      const j = await api.get(`/api/control-board/oits/reminders${lineId ? `?line_id=${lineId}` : ""}`, token);
      setItems(Array.isArray(j?.items) ? j.items : []);
    } catch { /* network / restart: keep what is shown, ask again later */ }
  }, [lineId, token]);

  useEffect(() => {
    load();
    const t = setInterval(load, POLL_MS);
    return () => clearInterval(t);
  }, [load]);

  useEffect(() => {
    const left = later - Date.now();
    if (left <= 0) return undefined;
    const t = setTimeout(() => { setNow(Date.now()); load(); }, left + 1000);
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

  // a box saved on the sheet: ask again (a closed issue leaves the list; the last one closes the pop-up)
  const onChanged = useCallback(() => {
    clearTimeout(savedT.current);
    savedT.current = setTimeout(load, 2500);
  }, [load]);

  const open = items.length > 0 && Math.max(now, Date.now()) >= later;
  if (!open || cur == null) return null;
  const i = Math.max(0, items.findIndex(x => x.id === cur));
  const it = items[i];
  const go = d => setCur(items[(i + d + items.length) % items.length].id);
  const btn = { border: "1px solid #cbd5e1", background: "#fff", color: "#0f172a", borderRadius: 10,
                padding: "8px 14px", fontSize: 14, fontWeight: 700, cursor: "pointer", whiteSpace: "nowrap",
                fontFamily: "inherit" };
  const bd = it.overdue ? "#ef4444" : "#f59e0b", fg = it.overdue ? "#b91c1c" : "#b45309";
  const docData = { "line-month": { lines: [{ line_id: it.line_id, line_name: it.line_name, zone_name: "" }],
                                    line_id: it.line_id, month: it.month } };
  const extra = [it.process && `Process: ${it.process}`, it.pic && `Person in charge: ${it.pic}`,
                 it.opened && `Opened ${it.opened}`, it.due && `Due ${it.due}${it.overdue ? " (overdue)" : ""}`]
    .filter(Boolean).join(" · ");

  return (
    <div role="dialog" aria-label="OITS reminder" data-oits-reminder
         style={{ position: "fixed", inset: 0, zIndex: 10400, background: "rgba(15,23,42,.55)",
                  backdropFilter: "blur(2px)", overflowY: "auto",
                  fontFamily: "'Barlow', 'Segoe UI', Roboto, Arial, sans-serif",
                  padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 16px) 12px 16px" }}>
      <div style={{ maxWidth: 1540, margin: "0 auto" }}>
        <div data-oits-reminder-card
             style={{ background: it.overdue ? "#fef2f2" : "#fffbeb", border: `2px solid ${bd}`, borderRadius: 14,
                      padding: "12px 16px", marginBottom: 10, display: "flex", gap: 12, alignItems: "center",
                      flexWrap: "wrap", boxShadow: "0 8px 24px rgba(15,23,42,.25)" }}>
          <span aria-hidden style={{ fontSize: 24 }}>🔔</span>
          <div style={{ flex: "1 1 420px", minWidth: 0 }}>
            <div style={{ fontSize: 12, fontWeight: 800, letterSpacing: ".05em", color: fg }}>
              OITS · OPEN ISSUE{items.length > 1 ? ` · ${i + 1} OF ${items.length}` : ""}
            </div>
            <div style={{ fontSize: 15, fontWeight: 800, color: "#0f172a", overflowWrap: "anywhere" }}>
              {it.line_name} · {it.month_text} · S.No. {it.row} · {it.issue}
            </div>
            <div data-oits-reminder-text style={{ fontSize: 14, fontWeight: 700, color: fg, overflowWrap: "anywhere" }}>
              {it.why}{extra ? ` · ${extra}` : ""}
            </div>
            <div style={{ fontSize: 12, fontWeight: 600, color: "#475569" }}>
              Close it on the sheet below: Status GREEN + Date Closed.
            </div>
          </div>
          {items.length > 1 && (
            <div style={{ display: "flex", gap: 6 }}>
              <button type="button" style={btn} onClick={() => go(-1)} aria-label="Previous issue">‹</button>
              <button type="button" style={btn} onClick={() => go(1)} aria-label="Next issue">›</button>
            </div>
          )}
          <button type="button" style={btn} onClick={snooze} data-oits-reminder-later>Later (1 h)</button>
        </div>
        <Suspense fallback={<div style={{ background: "#fff", borderRadius: 14, padding: 24, textAlign: "center",
                                          color: "#64748b", fontSize: 14 }}>Opening the sheet…</div>}>
          <OitsSheet key={`${it.line_id}:${it.month}`} token={token} docData={docData} onDataSelect={NOOP}
                     zoneName="" fileTag={`${it.line_name} - ${it.month_text}`} panelFit={panelFit}
                     onClose={snooze} onCellsSaved={onChanged} />
        </Suspense>
      </div>
    </div>
  );
}

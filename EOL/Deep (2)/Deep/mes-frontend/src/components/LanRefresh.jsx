// LAN panel app only (getApkInfo().isLan) — the Refresh button.
//
// 2026-11-03 — the button was one fixed copy in the top-right corner of every
// page, so it sat on top of whatever a page keeps there (the Dashboard search
// box and zone filter, "Last fetched", the "Signed in as" pill).  Pages with a
// header now give it a place inside that header with <LanRefreshSlot />, in
// line with the header's own controls.  The fixed corner copy (App.jsx) shows
// only on pages that offer no slot, e.g. the TV walls, whose headers were laid
// out around it.  On the website a slot renders nothing.
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { getApkInfo } from "../api/appVersion";

let slotCount = 0;
const subs = new Set();
const subscribe = (fn) => { subs.add(fn); return () => subs.delete(fn); };
const emit = () => subs.forEach((fn) => fn());

/** Number of header slots mounted right now (0 = use the fixed corner copy). */
export const useLanRefreshSlots = () => useSyncExternalStore(subscribe, () => slotCount);

const isLanApp = () => { try { return getApkInfo().isLan; } catch { return false; } };

// 2026-11-22 (operator: "thoda transparent … jaise baki buttons … colour thoda
// accha") — a see-through blue button like the pages' own header buttons, in
// place of the solid slate block.  Two tones, picked from the colour of what
// the button sits on (the first ancestor with a background): sky blue on a
// dark header, deeper blue on a light one.  `tone` forces one ("dark"/"light").
const TONES = {
  dark:  { background: "rgba(56,189,248,0.12)", border: "1px solid rgba(56,189,248,0.45)", color: "#7dd3fc" },
  light: { background: "rgba(37,99,235,0.08)",  border: "1px solid rgba(37,99,235,0.35)",  color: "#1d4ed8" },
};
function bgIsDark(el) {
  for (let p = el && el.parentElement; p; p = p.parentElement) {
    const m = (getComputedStyle(p).backgroundColor || "").match(/rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?/);
    if (!m || (m[4] !== undefined && Number(m[4]) < 0.5)) continue;
    return (0.2126 * m[1] + 0.7152 * m[2] + 0.0722 * m[3]) < 128;
  }
  return false;
}

export function LanRefreshBtn({ style, tone }) {
  const [spin, setSpin] = useState(false);
  const [auto, setAuto] = useState("light");
  // read the background once the button is in the page (a ref callback, not an effect)
  const ref = useCallback((el) => { if (el && !tone) setAuto(bgIsDark(el) ? "dark" : "light"); }, [tone]);
  const t = TONES[tone || auto] || TONES.light;
  return (
    <button
      ref={ref}
      onClick={() => {
        // 28-Nov-2026 (operator) — a page can refresh only its own data instead of the
        // whole app (the Hourly Sheet: just the sheet's numbers).  It sets
        // window.__mesPageRefresh while it is open; everything else still reloads.
        const own = window.__mesPageRefresh;
        setSpin(true);
        if (typeof own === "function") {
          Promise.resolve().then(own).catch(() => {}).finally(() => setSpin(false));
          return;
        }
        try { window.location.reload(); } catch {}
      }}
      title="Refresh"
      aria-label="Refresh"
      style={{
        height: 30, padding: "0 12px", borderRadius: 8,
        ...t,
        fontFamily: "inherit", fontSize: 13, fontWeight: 700, letterSpacing: ".02em", lineHeight: 1,
        cursor: "pointer", whiteSpace: "nowrap", flexShrink: 0,
        display: "flex", alignItems: "center", justifyContent: "center", gap: 5,
        ...style,
      }}>
      {/* drawn icon, not the "↻" character: some page fonts render that as a dot */}
      <svg aria-hidden="true" width="1.05em" height="1.05em" viewBox="0 0 24 24" fill="none" stroke="currentColor"
           strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }}>
        <path d="M20 12a8 8 0 1 1-2.34-5.66" />
        <path d="M20 4v5h-5" />
      </svg>
      {spin ? "Refreshing…" : "Refresh"}
    </button>
  );
}

/** Place for the Refresh button inside a page header (LAN app only). */
export function LanRefreshSlot({ style, tone }) {
  const lan = isLanApp();
  useEffect(() => {
    if (!lan) return undefined;
    slotCount += 1; emit();
    return () => { slotCount -= 1; emit(); };
  }, [lan]);
  return lan ? <LanRefreshBtn style={style} tone={tone} /> : null;
}

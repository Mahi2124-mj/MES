/**
 * ThemePopup — the menu's Theme pop-up (2026-11-27).
 *
 * Operator: "theme ka button setting se bahar nikal kar main menu me inbox ke neeche rakh de aur
 * uspar tap karne par popup khule jisme teeno button ho … theme change only user ke device par
 * honi chahiye okay aur by default light theme hi rahni chahiye".  Three buttons: Light (the
 * default), Dark, System default.  The choice is kept on this device only (utils/theme.js).
 * Opened from components/SlideNav.jsx.  It carries mes-theme-keep: it shows its own colours in
 * either theme.
 */
import { useEffect } from "react";
import { THEME_CHOICES, useThemeChoice } from "../utils/theme";

export default function ThemePopup({ onClose, accent = "#2563eb" }) {
  const [pref, choose, sysDark] = useThemeChoice();
  const dark = pref === "dark" || (pref === "system" && sysDark);
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div data-theme-popup onClick={onClose}
         style={{ position: "fixed", inset: 0, zIndex: 10950, background: "rgba(2,6,23,.55)", display: "flex",
                  alignItems: "center", justifyContent: "center", padding: 16 }}>
      <div className="mes-theme-keep" role="dialog" aria-label="Theme" onClick={e => e.stopPropagation()}
           style={{ width: "min(380px, 100%)", borderRadius: 16, padding: 18, fontFamily: "'Barlow', system-ui, sans-serif",
                    background: dark ? "#1b1e24" : "#ffffff", color: dark ? "#e5e7eb" : "#0f172a",
                    border: `1px solid ${dark ? "#2f343c" : "#e2e8f0"}`, boxShadow: "0 24px 60px rgba(0,0,0,.35)" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 4 }}>
          <span aria-hidden="true" style={{ fontSize: 20 }}>🌓</span>
          <b style={{ fontSize: 17, flex: 1 }}>Theme</b>
          <button type="button" aria-label="Close" onClick={onClose}
                  style={{ width: 32, height: 32, borderRadius: 8, border: "none", cursor: "pointer", fontSize: 16,
                           background: dark ? "#2a2f37" : "#f1f5f9", color: dark ? "#cbd5e1" : "#475569" }}>✕</button>
        </div>
        <div style={{ fontSize: 12.5, color: dark ? "#94a3b8" : "#64748b", marginBottom: 14 }}>
          Changes this device only. Other PCs, phones and panels keep their own.
        </div>
        <div role="radiogroup" aria-label="Theme" style={{ display: "grid", gap: 10 }}>
          {THEME_CHOICES.map(c => {
            const on = pref === c.key;
            return (
              <button key={c.key} type="button" role="radio" aria-checked={on} data-theme-choice={c.key}
                      onClick={() => { choose(c.key); onClose(); }}
                      style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 14px", borderRadius: 12,
                               cursor: "pointer", textAlign: "left", fontFamily: "inherit",
                               background: on ? (dark ? "#1e2a44" : "#eff6ff") : (dark ? "#22262d" : "#f8fafc"),
                               border: `2px solid ${on ? accent : (dark ? "#2f343c" : "#e2e8f0")}`,
                               color: dark ? "#e5e7eb" : "#0f172a" }}>
                <span aria-hidden="true" style={{ fontSize: 24, width: 30, textAlign: "center" }}>{c.icon}</span>
                <span style={{ flex: 1, minWidth: 0 }}>
                  <span style={{ display: "block", fontSize: 15, fontWeight: 700 }}>{c.label}</span>
                  <span style={{ display: "block", fontSize: 12, color: dark ? "#94a3b8" : "#64748b", marginTop: 2 }}>
                    {c.key === "system" ? `${c.note} (now ${sysDark ? "dark" : "light"})` : c.note}</span>
                </span>
                {on && <span aria-hidden="true" style={{ width: 22, height: 22, borderRadius: 99, background: accent, color: "#fff",
                                                         fontSize: 13, display: "inline-flex", alignItems: "center", justifyContent: "center" }}>✓</span>}
              </button>
            );
          })}
        </div>
        <div style={{ fontSize: 11.5, color: dark ? "#94a3b8" : "#94a3b8", marginTop: 12 }}>
          Pages that are already dark (TV wallboards, Supervisor, Management, Control Board View, Bin Filling) look the same in every theme. Printing and Save PDF stay light.
        </div>
      </div>
    </div>
  );
}

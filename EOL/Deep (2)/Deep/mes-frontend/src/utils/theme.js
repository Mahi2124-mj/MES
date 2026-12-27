// utils/theme.js — the theme (2026-11-26; 2026-11-27).
//
// Operator 26-Nov: "theme ka option … system default, light and dark".  27-Nov: "theme ka button
// setting se bahar nikal kar main menu me inbox ke neeche rakh de, uspar tap karne par popup khule
// jisme teeno button ho … theme change only user ke device par honi chahiye … by default light
// theme hi rahni chahiye".  The choice lives in index.html (window.__mesTheme), because it has to
// run before the first paint; it is kept per device (localStorage "mes-theme": "light" |
// "dark" | "system"; nothing stored = Light).  The menu's Theme pop-up (components/ThemePopup.jsx)
// sets it, App.jsx re-applies it on every page change, and utils/darkMode.js draws the dark one.
import { useEffect, useState } from "react";
import { syncDarkMode } from "./darkMode";

const T = () => (typeof window !== "undefined" && window.__mesTheme) || null;
const CHANGED = "mes-theme-change";

export const THEME_CHOICES = [
  { key: "light",  label: "Light",          icon: "☀️", note: "Always light (default)" },
  { key: "dark",   label: "Dark",           icon: "🌙", note: "Always dark" },
  { key: "system", label: "System default", icon: "🖥️", note: "Follows this device's light / dark setting" },
];

export function themePref() { const t = T(); return t ? t.pref() : "light"; }
export function applyTheme() { const t = T(); if (t) t.apply(); syncDarkMode(); }

// [choice, setChoice, deviceIsDark] — deviceIsDark follows the device setting live.
export function useThemeChoice() {
  const [pref, setPref] = useState(themePref);
  const [sysDark, setSysDark] = useState(() => { const t = T(); return t ? t.systemDark() : false; });
  useEffect(() => {
    const t = T(), mq = t && t.mq;
    const onSys = () => setSysDark(!!(mq && mq.matches));
    const onStore = (e) => { if (!e || e.type === CHANGED || e.key === "mes-theme") setPref(themePref()); };
    try { if (mq) { if (mq.addEventListener) mq.addEventListener("change", onSys); else mq.addListener(onSys); } } catch { /* old browser */ }
    window.addEventListener("storage", onStore);           // another tab of this device
    window.addEventListener(CHANGED, onStore);             // this tab (the menu's label, the pop-up)
    return () => {
      try { if (mq) { if (mq.removeEventListener) mq.removeEventListener("change", onSys); else mq.removeListener(onSys); } } catch { /* old browser */ }
      window.removeEventListener("storage", onStore);
      window.removeEventListener(CHANGED, onStore);
    };
  }, []);
  const choose = (v) => {
    const t = T(); if (t) t.set(v);
    syncDarkMode(); setPref(themePref());
    try { window.dispatchEvent(new Event(CHANGED)); } catch { /* old browser */ }
  };
  return [pref, choose, sysDark];
}

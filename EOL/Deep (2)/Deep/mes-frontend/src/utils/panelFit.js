// utils/panelFit.js — 2026-11-21 (operator, panel 192.168.30.20): "saare sheets is
// panel ke according screen fit honi chahiye … stretch ya contract na ho aur
// scrolling na ho, only panel ke liye".
// 2026-11-21 later: "sabhi zone ke panel par kar de … only seat slider, recliner,
// ywd, sub assy, loop pipe zone ke panel par hi".
//
// The sheet fit-to-screen layout is used ONLY on a zone panel:
//   * the LAN app (html.mes-lan, set by App.jsx), and
//   * a portrait screen, and
//   * the panel's login covers a line of SEAT_SLIDER, RECLINER, SUB_ASSEMBLY or
//     LOOP_PIPE (/api/lines/ = the lines this login may see; YWD lines sit in
//     the Seat Slider / Recliner zones, so the "ywd" login qualifies).  A login
//     that sees only TWO_UA lines does not.
// The website, landscape screens and other panels are unchanged.
// Per-device override (localStorage "mes_panel_fit"), set once by opening
//   /control-board?panelfit=1     always on (e.g. 30.20, logged in as admin)
//   /control-board?panelfit=0     always off
//   /control-board?panelfit=auto  back to the zone rule
import { useEffect, useState } from "react";

const KEY = "mes_panel_fit";
const ZONE_KEY = "mes_panel_fit_zone";       // sessionStorage: {t: token tail, ok}
const EVT = "mes-panelfit";
const FIT_ZONES = ["SEAT_SLIDER", "RECLINER", "SUB_ASSEMBLY", "LOOP_PIPE"];

(function readUrlSwitch() {
  try {
    const v = new URLSearchParams(window.location.search).get("panelfit");
    if (v === "1" || v === "0") window.localStorage.setItem(KEY, v);
    else if (v === "auto") window.localStorage.removeItem(KEY);
  } catch { /* storage blocked */ }
})();

const tokenTail = () => {
  try { return String(window.sessionStorage.getItem("mes_token") || "").slice(-16); } catch { return ""; }
};

// Zone answer for the current login: true / false, null = not known yet.
let zone = null;
let zoneTok = "";
let zoneBusy = false;
try {
  const c = JSON.parse(window.sessionStorage.getItem(ZONE_KEY) || "null");
  if (c && typeof c.ok === "boolean" && c.t) { zone = c.ok; zoneTok = c.t; }
} catch { /* none cached */ }

function baseOn() {
  return document.documentElement.classList.contains("mes-lan")
    && window.innerHeight > window.innerWidth;
}

function zoneOk() {
  const t = tokenTail();
  return t && t === zoneTok ? zone : null;
}

// Look the zone up once per login (LAN portrait screens only).
function ensureZone() {
  try {
    if (!baseOn() || zoneBusy || zoneOk() !== null) return;
    const ov = window.localStorage.getItem(KEY);
    if (ov === "1" || ov === "0") return;
    const tok = window.sessionStorage.getItem("mes_token");
    if (!tok) return;
    zoneBusy = true;
    fetch("/api/lines/", { headers: { Authorization: "Bearer " + tok } })
      .then(r => (r.ok ? r.json() : null))
      .then(ls => {
        if (!Array.isArray(ls)) return;
        // 2026-11-25: the FEATURE zone — YWD_SS / YWD_RC now sit in zone YWD
        // (maintenance master) but still count as Seat Slider / Recliner, so
        // the ywd panel keeps the fit and a TWO_UA-only login still does not
        zone = ls.some(l => FIT_ZONES.includes(String((l && (l.feature_zone_name || l.zone_name)) || "").toUpperCase()));
        zoneTok = String(tok).slice(-16);
        try { window.sessionStorage.setItem(ZONE_KEY, JSON.stringify({ t: zoneTok, ok: zone })); } catch { /* ignore */ }
        window.dispatchEvent(new Event(EVT));
      })
      .catch(() => { /* try again on the next check */ })
      .finally(() => { zoneBusy = false; });
  } catch { zoneBusy = false; }
}

export function panelFitOn() {
  try {
    if (!baseOn()) return false;
    const ov = window.localStorage.getItem(KEY);
    if (ov === "1") return true;
    if (ov === "0") return false;
    return zoneOk() === true;
  } catch {
    return false;
  }
}

// React hook: follows resize, App's html.mes-lan (set after mount) and the zone lookup.
export function usePanelFit() {
  const [on, setOn] = useState(panelFitOn);
  useEffect(() => {
    const upd = () => { ensureZone(); setOn(panelFitOn()); };
    upd();
    const t = setTimeout(upd, 500);
    window.addEventListener("resize", upd);
    window.addEventListener(EVT, upd);
    return () => {
      clearTimeout(t);
      window.removeEventListener("resize", upd);
      window.removeEventListener(EVT, upd);
    };
  }, []);
  return on;
}

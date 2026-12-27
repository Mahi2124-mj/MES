// IdleRedirect.jsx — Admin → Admin → Idle Page Redirect.  29-Nov-2026.
//
// A screen nobody has touched for the set minutes goes back to a chosen page
// (e.g. a panel left on the Hourly Sheet returns to its dashboard).  The rule
// comes from /api/idle-redirect (Phase2/routers/idle_redirect.py), read on
// sign-in and every 5 minutes.  Before the page changes, a notice counts down;
// any touch, key, wheel or mouse move cancels it.
//
// It never acts:
//   • on /login, on the target page itself, on excluded pages, and on the TV
//     wall dashboards (setting);
//   • while a box with text in it has the cursor (setting), so nothing typed is lost;
//   • while a video is playing (setting);
//   • while a page says it is busy: window.__mesIdleBusy() returns true.
// Same-origin iframes (the Hourly Sheet) count as part of the page: a touch
// inside them is activity, and their boxes and videos are checked too.
// With the rule OFF (or not for this screen) nothing runs at all.
import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { getApkInfo } from "../api/appVersion";
import { NAV_ITEMS } from "./SlideNav";

const POLL_MS = 5 * 60 * 1000;
const CFG_KEY = "mes_idle_cfg";
// No "scroll": pages scroll themselves (auto-scrolling lists) and that is not a person.
const EVENTS = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "input"];

export const isWallPath = (p) => {
  p = p || "";
  return p.endsWith("/MANAGEMENT") || p.endsWith("/SUPERVISOR") || p.startsWith("/fullscreen/") ||
         p.startsWith("/ywd-fullscreen/") || p.startsWith("/wallboard/left/") ||
         p.startsWith("/submachine-fullscreen/");
};

export const normPath = (p) => {
  const s = String(p || "").split(/[?#]/)[0].replace(/\/+$/, "");
  return s || "/";
};

/** Menu pages that can be picked as a target or an exception. */
export function idlePages() {
  const out = [];
  for (const g of NAV_ITEMS) {
    for (const it of g.items || []) {
      if (it.path && !it.external) out.push({ key: it.key, label: it.label, path: it.path, section: g.section });
    }
  }
  return out;
}

export function pageLabel(path) {
  const p = normPath(path);
  if (p === "/") return "Home page";
  const pg = idlePages().find(x => normPath(x.path) === p);
  if (pg) return pg.label;
  const seg = p.split("/").filter(Boolean).map(s => { try { return decodeURIComponent(s); } catch { return s; } });
  if (p.endsWith("/MANAGEMENT")) return `${seg[0]} · Management`;
  if (p.endsWith("/SUPERVISOR")) return `${seg[0]} · Supervisor`;
  if (p.startsWith("/fullscreen/")) return `${seg[1]} · Fullscreen`;
  return p;
}

const TEXT_TYPES = new Set(["text", "number", "search", "tel", "email", "url", "password", "date", "time",
                            "datetime-local", "month", "week"]);

// A box with text in it has the cursor (also inside a same-origin iframe).
function typingIn(doc) {
  try {
    let el = doc.activeElement;
    for (let i = 0; i < 3 && el && el.tagName === "IFRAME"; i++) {
      const d = el.contentDocument;
      if (!d) return false;
      el = d.activeElement;
    }
    if (!el) return false;
    if (el.isContentEditable) return (el.textContent || "").trim() !== "";
    if (el.tagName === "TEXTAREA") return String(el.value || "").trim() !== "";
    if (el.tagName === "INPUT" && TEXT_TYPES.has(String(el.type || "text").toLowerCase())) {
      return String(el.value || "").trim() !== "";
    }
  } catch { /* cross-origin or gone */ }
  return false;
}

function frameDocs(doc) {
  const out = [];
  try {
    for (const f of doc.querySelectorAll("iframe")) {
      let d = null;
      try { d = f.contentDocument; } catch { d = null; }
      if (d) out.push(d);
    }
  } catch { /* ignore */ }
  return out;
}

function videoPlaying(doc) {
  try {
    for (const d of [doc, ...frameDocs(doc)]) {
      for (const v of d.querySelectorAll("video")) {
        if (!v.paused && !v.ended && v.readyState > 2) return true;
      }
    }
  } catch { /* ignore */ }
  return false;
}

function pageBusy(doc) {
  try {
    for (const d of [doc, ...frameDocs(doc)]) {
      const w = d.defaultView;
      if (w && typeof w.__mesIdleBusy === "function" && w.__mesIdleBusy()) return true;
    }
  } catch { /* ignore */ }
  return false;
}

const BTN = { border: "none", borderRadius: 9, padding: "9px 16px", fontSize: 14, fontWeight: 700,
              cursor: "pointer", fontFamily: "inherit", whiteSpace: "nowrap" };

function Notice({ n, onStay, onGo }) {
  const pct = n.total ? Math.max(0, Math.min(100, (n.left / n.total) * 100)) : 0;
  return (
    <div className="mes-theme-keep" role="alertdialog" aria-live="assertive" data-idle-notice=""
         style={{ position: "fixed", left: "50%", bottom: 24, transform: "translateX(-50%)",
                  zIndex: 2147483600, background: "#0f172a", color: "#fff", borderRadius: 14,
                  boxShadow: "0 12px 40px rgba(0,0,0,.35)", padding: "14px 18px 16px",
                  width: "max-content", maxWidth: "calc(100vw - 32px)", boxSizing: "border-box",
                  fontFamily: "'Barlow', system-ui, sans-serif", overflow: "hidden" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
        <div style={{ fontSize: 15, lineHeight: 1.35 }}>
          <div style={{ fontWeight: 800 }}>
            {n.preview ? "Preview · " : ""}No activity on this screen
          </div>
          <div style={{ color: "#cbd5e1" }}>
            Opening <b style={{ color: "#fff" }}>{n.label}</b> in{" "}
            <b style={{ color: "#fbbf24", fontVariantNumeric: "tabular-nums" }}>{n.left} s</b>
            {n.preview ? " (preview: the page will not change)" : ""}
          </div>
        </div>
        <div style={{ display: "flex", gap: 8, marginLeft: "auto" }}>
          <button type="button" onClick={onStay} style={{ ...BTN, background: "#2563eb", color: "#fff" }}>
            Stay on this page
          </button>
          <button type="button" onClick={onGo}
                  style={{ ...BTN, background: "transparent", color: "#e2e8f0", border: "1px solid #475569" }}>
            {n.preview ? "Close" : "Go now"}
          </button>
        </div>
      </div>
      <div style={{ position: "absolute", left: 0, bottom: 0, height: 3, width: `${pct}%`,
                    background: "#fbbf24", transition: "width 1s linear" }} />
    </div>
  );
}

export default function IdleRedirect({ homePath = "/" }) {
  const { token, user, canAccess, API = "" } = useAuth() || {};
  const nav = useNavigate();
  const loc = useLocation();
  const [cfg, setCfg] = useState(() => {
    try { const j = JSON.parse(sessionStorage.getItem(CFG_KEY) || "null"); return (j && j.settings) || null; }
    catch { return null; }
  });
  const [notice, setNotice] = useState(null);     // { dest, label, until, left, total }
  const [preview, setPreview] = useState(null);   // { label, left, total, preview: true }
  const last = useRef(Date.now());
  const noticeRef = useRef(null);
  noticeRef.current = notice;
  const panelHome = useRef(undefined);            // undefined = not asked yet, null = no mapping
  const cfgStr = useRef(cfg ? JSON.stringify(cfg) : "");

  const lan = (() => { try { return getApkInfo().isLan; } catch { return false; } })();

  const keep = useCallback((s) => {
    const str = JSON.stringify(s || null);
    if (str === cfgStr.current) return;           // unchanged → no re-arm
    cfgStr.current = str;
    setCfg(s || null);
    try { sessionStorage.setItem(CFG_KEY, JSON.stringify({ settings: s || null })); } catch { /* ignore */ }
  }, []);

  // ── the rule: on sign-in, every 5 min, and at once after a save on this screen
  const load = useCallback(async () => {
    if (!token) return;
    try {
      const r = await fetch(`${API}/api/idle-redirect`, { headers: { Authorization: `Bearer ${token}` },
                                                          cache: "no-store" });
      if (!r.ok) return;                          // before the API has the route: stays off
      const j = await r.json();
      if (j && j.settings) keep(j.settings);
    } catch { /* offline: keep the last rule */ }
  }, [token, API, keep]);

  useEffect(() => {
    if (!token || !user) return undefined;
    load();
    const iv = setInterval(load, POLL_MS);
    const onCfg = (e) => { if (e && e.detail && e.detail.settings) keep(e.detail.settings); else load(); };
    window.addEventListener("mes-idle-cfg", onCfg);
    return () => { clearInterval(iv); window.removeEventListener("mes-idle-cfg", onCfg); };
  }, [token, user, load, keep]);

  const exempt = !!(cfg && user && (cfg.exempt_users || [])
    .some(u => String(u).toLowerCase() === String(user.username || "").toLowerCase()));
  const scopeOk = !!cfg && (cfg.apply_on === "both" || (cfg.apply_on === "web" ? !lan : lan));
  const active = !!(cfg && cfg.enabled && token && user && scopeOk && !exempt);

  // A LAN panel mapped in Panel Displays goes to its own dashboard (asked once).
  useEffect(() => {
    if (!active || !lan || !cfg.panel_home || panelHome.current !== undefined || !token) return;
    panelHome.current = null;
    (async () => {
      try {
        const r = await fetch(`${API}/api/panel/auto-open`, { headers: { Authorization: `Bearer ${token}` } });
        if (!r.ok) return;
        const j = await r.json();
        panelHome.current = j && j.path ? String(j.path) : null;
      } catch { /* no mapping */ }
    })();
  }, [active, lan, cfg, token, API]);

  // Moving to another page is activity.
  useEffect(() => {
    last.current = Date.now();
    if (noticeRef.current) setNotice(null);
  }, [loc.pathname]);

  const destFor = useCallback(() => {
    if (!cfg) return null;
    let dest = normPath(cfg.target || "/dashboard");
    if (lan && cfg.panel_home && typeof panelHome.current === "string") dest = normPath(panelHome.current);
    const pg = idlePages().find(p => normPath(p.path) === dest);
    try { if (pg && canAccess && !canAccess(pg.key)) dest = "/"; } catch { /* ignore */ }
    if (dest === "/") dest = homePath ? normPath(homePath) : null;   // each login's first page
    return dest;
  }, [cfg, lan, canAccess, homePath]);

  const blocked = useCallback((path, dest) => {
    const p = normPath(path);
    if (p === "/" || p === "/login" || p === dest) return true;
    if (cfg.skip_walls && isWallPath(p)) return true;
    for (const x of cfg.exclude_paths || []) {
      const e = normPath(x);
      if (p === e || p.startsWith(e === "/" ? "/" : e + "/")) return true;
    }
    return false;
  }, [cfg]);

  const go = useCallback((dest) => {
    setNotice(null);
    last.current = Date.now();
    if (!dest || normPath(window.location.pathname) === dest) return;
    try { nav(dest); } catch { window.location.assign(dest); }
  }, [nav]);

  // Latest helpers for the timer without re-arming it on every render.
  const fns = useRef({});
  fns.current = { destFor, blocked, go };

  // ── activity + the once-a-second check (only while the rule applies here)
  useEffect(() => {
    if (!active) { setNotice(null); return undefined; }
    const _d = () => fns.current.destFor();
    const _b = (p, d) => fns.current.blocked(p, d);
    const _g = (d) => fns.current.go(d);
    const bump = (e) => {
      last.current = Date.now();
      const t = e && e.target;
      if (t && t.closest && t.closest("[data-idle-notice]")) return;   // its own buttons
      if (noticeRef.current) setNotice(null);
    };
    const opts = { capture: true, passive: true };
    EVENTS.forEach(t => window.addEventListener(t, bump, opts));
    const attached = new WeakSet();
    const attachFrames = () => {
      for (const d of frameDocs(document)) {
        if (attached.has(d)) continue;
        attached.add(d);
        EVENTS.forEach(t => d.addEventListener(t, bump, opts));
      }
    };
    const tick = () => {
      attachFrames();
      const n = noticeRef.current;
      const now = Date.now();
      if (n) {
        if (_b(window.location.pathname, n.dest)) { setNotice(null); return; }
        const left = Math.ceil((n.until - now) / 1000);
        if (left <= 0) { _g(n.dest); return; }
        if (left !== n.left) setNotice({ ...n, left });
        return;
      }
      if (now - last.current < (Number(cfg.idle_minutes) || 10) * 60000) return;
      const dest = _d();
      if (!dest || _b(window.location.pathname, dest)) return;
      if ((cfg.skip_typing && typingIn(document)) || (cfg.skip_video && videoPlaying(document)) ||
          pageBusy(document)) return;
      const warn = Number(cfg.warn_seconds) || 0;
      if (!warn) { _g(dest); return; }
      setNotice({ dest, label: pageLabel(dest), until: now + warn * 1000, left: warn, total: warn });
    };
    attachFrames();
    const iv = setInterval(tick, 1000);
    return () => {
      clearInterval(iv);
      EVENTS.forEach(t => window.removeEventListener(t, bump, opts));
      for (const d of frameDocs(document)) EVENTS.forEach(t => d.removeEventListener(t, bump, opts));
    };
  }, [active, cfg]);   // eslint-disable-line react-hooks/exhaustive-deps

  // ── Preview from the Admin page: the notice only, the page never changes
  useEffect(() => {
    const onPrev = (e) => {
      const d = (e && e.detail) || {};
      const total = Math.max(3, Math.min(120, Number(d.seconds) || 10));
      setPreview({ preview: true, label: d.label || pageLabel(d.target || "/dashboard"), left: total, total });
    };
    window.addEventListener("mes-idle-preview", onPrev);
    return () => window.removeEventListener("mes-idle-preview", onPrev);
  }, []);
  useEffect(() => {
    if (!preview) return undefined;
    const t = setTimeout(() => setPreview(p => (p && p.left > 1 ? { ...p, left: p.left - 1 } : null)), 1000);
    return () => clearTimeout(t);
  }, [preview]);

  const n = notice || preview;
  if (!n) return null;
  return (
    <Notice n={n}
            onStay={() => { last.current = Date.now(); setNotice(null); setPreview(null); }}
            onGo={() => { if (n.preview) setPreview(null); else go(n.dest); }} />
  );
}

import { useState, useRef, useEffect, useMemo } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import axios from "axios";
import { useAuth } from "../context/AuthContext";
import { NAV_ITEMS } from "./SlideNav";

// 2026-10-11 — page/module name suggestions in the assistant input.  The slide
// nav's NAV_ITEMS carry the exact paths; the pages the nav injects per-role
// (maintenance / weld / quality) aren't in that static list, so they're added
// here (their route is always "/" + key).  Each entry is filtered through
// canAccess(key) at render, so a user only ever sees pages they can open.
const EXTRA_PAGES = [
  { key: "weld-monitor",          label: "Weld Monitor" },
  { key: "maintenance-poka-yoke", label: "Maintenance Poka Yoke" },
  { key: "maintenance-air-flow",  label: "Air Flow" },
  { key: "maintenance-predictive", label: "Predictive Maintenance" },
  { key: "quality-dashboard",     label: "Quality Dashboard" },
  { key: "quality-deviations",    label: "Quality Deviation" },
  { key: "video-coverage",        label: "Video Coverage" },
  { key: "meeting-videos",        label: "Local Meeting Video" },
  { key: "py-bypass",             label: "PY Bypass" },
  { key: "sa-fi-history",         label: "SA / FI History" },
  { key: "redbin-lock",           label: "Red Bin Lock" },
  { key: "final-reject-bits",     label: "Final Reject Bits" },
  { key: "line-rejection",        label: "Line Rejection" },
  { key: "logs",                  label: "Log Viewer" },
].map(p => ({ ...p, path: "/" + p.key }));

const ALL_PAGES = (() => {
  const out = [], seen = new Set();
  const add = (it) => {
    if (!it || !it.path || !it.key || seen.has(it.path)) return;
    seen.add(it.path);
    out.push({ key: it.key, label: it.label, path: it.path, icon: it.iconImg ? null : it.icon });
  };
  for (const sec of (NAV_ITEMS || [])) (sec.items || []).forEach(add);
  EXTRA_PAGES.forEach(add);
  return out;
})();

// ───────────────────────────────────────────────────────────────────────
// AIAssistant — floating production-data chatbot.
// 2026-09-14 — Simplified: removed all decorative animations (particle canvas,
// rocket loader, typing effect, floating/scanline/glow effects) per operator
// request, and made the panel RESPONSIVE so it never overflows the screen on
// the phone app (was a fixed 400px wide panel → horizontal overflow < ~424px).
// Backend is the offline DB chatbot at /api/ai/chat (no external LLM).
// ───────────────────────────────────────────────────────────────────────

// Draggable floating button: size, where its position is remembered, and a
// clamp that keeps it fully on screen (also after a resize / rotation).
const BTN_SIZE = 54;
// 4-Dec-2026 (operator) — the robot picture on the button and in the panel header (transparent PNG)
const BOT_ICON = "/chatbot-icon.png";
// 4-Dec-2026 (operator: the suggested set) — the robot floats (outer layer), leans on hover / squeezes on
// tap (inner layer, so both work at once), blinks (eyelids over the eyes, in % of the picture) and the
// online dot pulses.  Transform / opacity only; hover only where a mouse can hover (a tap on a panel
// does not leave it leaning); everything stops with the device's "reduce motion" setting.
const BOT_ANIM_CSS = `
@keyframes aiBotFloat{0%,100%{transform:translateY(0)}50%{transform:translateY(-4px)}}
@keyframes aiBotBlink{0%,90%,100%{transform:scaleY(0)}93%{transform:scaleY(1)}96%{transform:scaleY(0)}}
@keyframes aiBotPing{0%{transform:scale(1);opacity:.55}80%,100%{transform:scale(2.6);opacity:0}}
.ai-bot-float{position:absolute;inset:0;animation:aiBotFloat 3.2s ease-in-out infinite;will-change:transform}
.ai-bot-tilt{position:absolute;inset:0;transform-origin:50% 90%;transition:transform .18s cubic-bezier(.2,.8,.2,1)}
.ai-bot-lid{position:absolute;background:#202427;border-radius:50%;transform:scaleY(0);transform-origin:50% 0;animation:aiBotBlink 4.5s ease-in-out infinite}
.ai-bot-lid.l{left:36.62%;top:24.62%;width:12.4%;height:14.2%}
.ai-bot-lid.r{left:51.68%;top:25.55%;width:12.6%;height:14.2%}
.ai-bot-dot::after{content:"";position:absolute;inset:-2px;border-radius:50%;background:#22c55e;opacity:0;animation:aiBotPing 2s cubic-bezier(0,0,.2,1) infinite}
@media (hover:hover){.ai-bot-btn:hover .ai-bot-tilt{transform:translateY(-3px) rotate(-6deg) scale(1.06)}}
.ai-bot-btn:active .ai-bot-tilt{transform:scale(.9);transition-duration:.08s}
@media (prefers-reduced-motion:reduce){.ai-bot-btn *,.ai-bot-btn *::after{animation:none!important;transition:none!important}}
.ai-msg{position:relative}
.ai-msg-u::after{content:"";position:absolute;top:0;right:-7px;border-style:solid;border-width:0 0 9px 8px;border-color:transparent transparent transparent ${"#cdebff"}}
.ai-msg-a::before{content:"";position:absolute;top:0;left:-7px;border-style:solid;border-width:0 8px 9px 0;border-color:transparent ${"#ffffff"} transparent transparent;filter:drop-shadow(-1px 1px 0 rgba(0,0,0,.06))}
@keyframes aiDot{0%,60%,100%{transform:translateY(0);opacity:.45}30%{transform:translateY(-3px);opacity:1}}
.ai-typing span{display:inline-block;width:7px;height:7px;margin:0 2px;border-radius:50%;background:#94a3b8;animation:aiDot 1.2s ease-in-out infinite}
.ai-typing span:nth-child(2){animation-delay:.15s}.ai-typing span:nth-child(3){animation-delay:.3s}
@media (prefers-reduced-motion:reduce){.ai-typing span{animation:none}}
@keyframes aiMic{0%{transform:scale(1);opacity:.5}100%{transform:scale(1.7);opacity:0}}
.ai-mic-on::after{content:"";position:absolute;inset:0;border-radius:50%;background:#ef4444;animation:aiMic 1.1s ease-out infinite;z-index:-1}
@media (prefers-reduced-motion:reduce){.ai-mic-on::after{animation:none}}
`;
const BTN_POS_KEY = "mes_ai_btn_pos";
// 2026-11-03 — the LAN app zooms every page to 90 % (html zoom, App.jsx
// PanelZoom).  left/top are then in zoomed px while innerWidth is screen px,
// so the clamp stopped the button ~10 % short of the right and bottom edges.
// Work in the page's own (zoomed) px: screen size / zoom.  Zoom 1 on the web.
const pageZoom = () => {
  try { return parseFloat(getComputedStyle(document.documentElement).zoom) || 1; } catch { return 1; }
};
const viewSize = () => { const z = pageZoom(); return { w: window.innerWidth / z, h: window.innerHeight / z }; };
const clampBtn = (p) => {
  const { w, h } = viewSize();
  return {
    x: Math.min(Math.max(4, p.x), Math.max(4, w - BTN_SIZE - 4)),
    y: Math.min(Math.max(4, p.y), Math.max(4, h - BTN_SIZE - 4)),
  };
};
// 4-Dec-2026 (operator: "chat box drag bhi ho jaye") — the chat panel itself can be moved by its header;
// its place is kept per browser.  No saved place = next to the button (panelAnchor), as before.
const PANEL_POS_KEY = "mes_ai_panel_pos";
const clampPanel = (p, pw, ph) => {
  const { w, h } = viewSize();
  const W = pw || Math.min(400, w - 32), H = ph || Math.min(560, h - 88);
  return {
    x: Math.min(Math.max(4, p.x), Math.max(4, w - W - 4)),
    y: Math.min(Math.max(4, p.y), Math.max(4, h - H - 4)),
  };
};
// The chat panel opens on the button's side of the screen (left/right,
// top/bottom), so moving the button also moves where the chat covers the
// page.  No saved position = the original bottom-right corner.
const panelAnchor = (p) => {
  if (!p) return { bottom: 16, right: 16 };
  const { w, h } = viewSize();
  const pw = Math.min(400, w - 32), ph = Math.min(560, h - 88);
  const out = {};
  if (p.x + BTN_SIZE / 2 < w / 2) out.left  = Math.max(16, Math.min(p.x, w - 16 - pw));
  else                            out.right = Math.max(16, Math.min(w - p.x - BTN_SIZE, w - 16 - pw));
  if (p.y + BTN_SIZE / 2 < h / 2) out.top    = Math.max(16, Math.min(p.y, h - 16 - ph));
  else                            out.bottom = Math.max(16, Math.min(h - p.y - BTN_SIZE, h - 16 - ph));
  return out;
};

const api = axios.create({ baseURL: "" });
api.interceptors.request.use(cfg => {
  const t = sessionStorage.getItem("mes_token");
  if (t) cfg.headers.Authorization = `Bearer ${t}`;
  return cfg;
});
// 401 → wipe session + bounce to /login.  EXCEPT on the native Android app with
// a saved session, where a stray 401 (esp. from this always-mounted chatbot) is
// a transient blip, not a real logout — swallow it and let the boot /me probe be
// the real validity gate, so the operator is never bounced to the password screen.
function _appHasSavedSession() {
  try {
    if (!document.documentElement.classList.contains("cap-android")) return false;
    const raw = localStorage.getItem("mes_auth_persist");
    return !!(raw && JSON.parse(raw)?.mes_token);
  } catch { return false; }
}
api.interceptors.response.use(r => r, err => {
  if (err?.response?.status === 401 && !_appHasSavedSession()) {
    try {
      ["mes_token","mes_username","user_role","user_id","user_dept_slug"]
        .forEach(k => sessionStorage.removeItem(k));
    } catch {}
    if (window.location.pathname !== "/login") window.location.replace("/login");
  }
  return Promise.reject(err);
});

// Per-user key — session only (clears on refresh, persists on page switch)
const getStorageKey = () => {
  const uid = sessionStorage.getItem("user_id") || "guest";
  return `mes_ai_chat_session_${uid}`;
};

const QUICK_PROMPTS = [
  "Today's OEE summary",
  "How many faults today?",
  "How many open PY bypass cases?",
  "Which line is stopped right now?",
  "Which line had the most breakdown this week?",
  "Open the fault history page",
];

const WELCOME = {
  role: "assistant",
  content: "Hi — I can read your plant data.\nAsk about production, OEE, NG, losses, faults, PY bypass, cameras or comments — per line, zone, day, week or month.\nI can also open a page: \"fault history kholo\".",
  id: "init",
  welcome: true,
};

// 2026-10-09 — the assistant is on every page (mounted once in App.jsx) and
// opens with that page's own questions.  `key` also goes to the backend so a
// question with no subject ("aaj kitne aaye?") is read as being about this
// page's data.  First match wins; anything else gets the general set.
const PAGE_INFO = [
  { test: p => p.startsWith("/fault-history"), key: "fault-history", title: "Fault History",
    prompts: ["How many faults today?", "Which fault came the most today?", "Which machine had the most faults this week?",
              "Which line had the most faults yesterday?"] },
  { test: p => p.startsWith("/py-bypass"), key: "py-bypass", title: "PY Bypass",
    prompts: ["How many open PY bypass cases?", "How many bypasses yesterday?", "Which line had the most bypasses this week?"] },
  { test: p => p.startsWith("/video-coverage") || p.startsWith("/cms"), key: "video-coverage", title: "Video Coverage",
    prompts: ["How many cameras are hung right now?", "Which line has hung cameras?", "How many cameras are online right now?"] },
  { test: p => p.startsWith("/comments-history"), key: "comments-history", title: "Comments History",
    prompts: ["How many comments were written today?", "Which line had the most comments yesterday?", "How many comments this week?"] },
  { test: p => p.startsWith("/shift-compile"), key: "shift-compile", title: "Shift Compile",
    prompts: ["Today's production, shift A vs B", "Which line had the most NG in shift B yesterday?", "Which line is stopped right now?"] },
  { test: p => p.startsWith("/historical"), key: "historical", title: "Historical",
    prompts: ["Yesterday's plant production", "Which line had the most breakdown this week?", "Which line had the lowest OEE last week?",
              "Total production this month"] },
  { test: p => p.startsWith("/quality") || p.startsWith("/sa-fi") || p.startsWith("/redbin"), key: "quality", title: "Quality",
    prompts: ["How many NG in the plant today?", "Which line had the most NG yesterday?", "Which line has the most NG this week?", "How many open PY bypass cases?"] },
  { test: p => p.startsWith("/maintenance") || p.startsWith("/prod-breakdown") || p.startsWith("/andon"), key: "maintenance", title: "Maintenance",
    prompts: ["Which line had the most breakdown today?", "How many faults today?", "Which line is stopped right now?",
              "Which machine had the most faults this week?"] },
  { test: p => p.startsWith("/dashboard") || p === "/" || p.startsWith("/department"), key: "dashboard", title: "Dashboard",
    prompts: ["Today's OEE summary", "Which line has the most production today?", "Which line is stopped right now?",
              "Which line has the lowest OEE today?", "Today's total production of the plant"] },
];
const GENERAL = { key: "", title: "", prompts: QUICK_PROMPTS };
const pageInfoFor = (path) => PAGE_INFO.find(i => i.test(path || "")) || GENERAL;

// Not on the TV wall dashboards (they run unattended on the panels and must
// stay as they are) or before sign-in.
// 2026-10-10 — operator wants the assistant on the MANAGEMENT wall
// (/:line/MANAGEMENT), so that path is NO LONGER excluded.  The other
// unattended walls (SUPERVISOR, plain /fullscreen/, wallboard, submachine)
// stay excluded.
const NO_ASSISTANT = p => p === "/login" || /\/SUPERVISOR$/i.test(p) ||
  p.startsWith("/fullscreen/") || p.startsWith("/ywd-fullscreen/") ||
  p.startsWith("/wallboard/") || p.startsWith("/submachine-fullscreen/");

// ── Colors ─────────────────────────────────────────────────────────────────
// 4-Dec-2026 (operator): off-white chat background, sky-blue chat bubbles like WhatsApp
// (was the dark theme: bg #0b1220, panel #0e1524, user #1e40af).
const C = {
  bg:      "#f7f5f0",   // chat area (off-white)
  panel:   "#ffffff",   // header, prompt strip, input bar
  border:  "#e4e0d8",
  userBg:  "#cdebff",   // my question (sky blue)
  aiBg:    "#ffffff",   // the assistant's answer
  text:    "#1f2937",
  textDim: "#6b7280",
  accent:  "#0ea5e9",   // sky blue: send button, links
};
// 4-Dec-2026 (operator: "last question searched up down arrow key se") — the questions asked on this
// device, newest last (max 50): ↑ / ↓ in the empty box step through them.
const QHIST_KEY = "mes_ai_qhist";
const QHIST_MAX = 50;
const readQHist = () => {
  try { const a = JSON.parse(localStorage.getItem(QHIST_KEY) || "[]"); return Array.isArray(a) ? a.filter(x => typeof x === "string") : []; }
  catch { return []; }
};
const pushQHist = (q) => {
  try {
    const a = readQHist().filter(x => x !== q);
    a.push(q);
    localStorage.setItem(QHIST_KEY, JSON.stringify(a.slice(-QHIST_MAX)));
  } catch { /* storage blocked: the session's own questions are still used */ }
};
// 4-Dec-2026 — the greeting (GET /api/ai/greeting): "🙏 Good evening, Seat Slider team! Welcome." /
// "…, Sanjeev ji!", one line on the login's own lines right now, then "How can I help you today?".
const partOfDay = () => {
  const h = new Date().getHours();
  return h >= 4 && h < 12 ? "Good morning" : h >= 12 && h < 17 ? "Good afternoon" : "Good evening";
};
const lineStatusText = (g) => {
  const L = g && g.lines;
  if (!L || !L.total) return "";
  if (g.shift === "GAP") return "No shift is running right now (shift change).";
  const run = L.running.length, stop = L.stopped || [], brk = L.on_break.length, off = L.no_shift.length;
  if (L.total === 1) {
    const one = run ? `${L.running[0]} is running.` : stop.length ? `${stop[0].line} is stopped (${stop[0].status}).`
              : brk ? `${L.on_break[0]} is on break.` : `${L.no_shift[0]} is not running this shift.`;
    return one;
  }
  if (run === L.total) return `All ${L.total} of your lines are running.`;
  const names = stop.slice(0, 4).map(x => `${x.line} – ${x.status}`).join(", ") + (stop.length > 4 ? `, +${stop.length - 4} more` : "");
  return `Your ${L.total} lines right now: ${run} running`
    + (stop.length ? `, ${stop.length} stopped (${names})` : "")
    + (brk ? `, ${brk} on break` : "")
    + (off ? `, ${off} not in this shift` : "") + ".";
};
const greetingText = (g, pageTitle) => {
  const who = g && g.name ? `, ${g.name}` : "";
  const st = lineStatusText(g);
  return `🙏 ${partOfDay()}${who}! Welcome.\n`
    + (st ? st + "\n" : "")
    + "How can I help you today?\n\n"
    + (pageTitle ? `You're on ${pageTitle}. ` : "")
    + "Tap a question below or type your own. I can read production, OEE, NG, losses, faults, "
    + "PY bypass, cameras and comments, and open any page (\"Open the fault history page\").";
};
// 4-Dec-2026 (operator: voice) — asking by voice = the browser's speech recognition (Chrome / Edge; needs a
// secure page, https://mes.local, and internet: the browser converts speech online).  Reading aloud =
// speechSynthesis (the device's own voices).  Where neither exists (LAN panel app) the buttons stay hidden.
const SpeechRec = typeof window !== "undefined" ? (window.SpeechRecognition || window.webkitSpeechRecognition || null) : null;
const canSpeak = () => {
  try { return "speechSynthesis" in window && typeof window.SpeechSynthesisUtterance === "function"; } catch { return false; }
};
// an answer as it should sound: codes letter by letter, "·" tables as "line: value", H:MM:SS as minutes
const speakable = (text) => {
  const rows = String(text || "").split("\n").map(l => l.trim()).filter(Boolean)
    .filter(l => !/^line name\b/i.test(l));
  const said = rows.slice(0, 9).map(l => l
    .replace(/[\u{1F300}-\u{1FAFF}\u2600-\u27BF\u2190-\u21FF]/gu, "")
    .replace(/_/g, " ")
    .replace(/\s*·\s*/g, ": ").replace(/\s+—\s+/g, ", ").replace(/\|/g, ", ")
    .replace(/\b(\d+):(\d{2}):(\d{2})\b/g, (_, h, m, sec) =>
      (+h ? `${+h} hours ` : "") + `${+m} minutes` + (!+h && +sec ? ` ${+sec} seconds` : ""))
    .replace(/\b([A-Z]{2,5})\b/g, w => w.split("").join(" "))
    .replace(/(\d)%/g, "$1 percent"));
  if (rows.length > 9) said.push(`and ${rows.length - 9} more`);
  return said.map(r => r.trim()).filter(Boolean).map(r => (/[.?!]$/.test(r) ? r : r + ".")).join(" ");
};
const pickVoice = () => {
  try {
    const vs = window.speechSynthesis.getVoices() || [];
    return vs.find(v => /en[-_]IN/i.test(v.lang)) || vs.find(v => /^en[-_]GB/i.test(v.lang))
        || vs.find(v => /^en/i.test(v.lang)) || null;
  } catch { return null; }
};
// the panel / phone app (Capacitor WebView) has no browser speech recognition: no 🎤 there
const IN_APP = (() => {
  try { const c = window.Capacitor; return !!(c && (c.isNativePlatform ? c.isNativePlatform() : c.platform && c.platform !== "web")); }
  catch { return false; }
})();
const TAILNET_HTTPS = "https://server-thinksystem-st650-v3.tailb7c0d7.ts.net:8443";
// Browsers allow the microphone only on a secure (https) page: say what works where the page was opened
const insecureVoiceMsg = () => {
  const h = (window.location && window.location.hostname) || "";
  const tailscale = /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(h) || /\.ts\.net$/i.test(h);
  if (tailscale)
    return `The microphone works only on a secure page. Over Tailscale open ${TAILNET_HTTPS}, `
      + `or in Edge / Chrome open edge://flags (chrome://flags), find "Insecure origins treated as secure", `
      + `add ${window.location.origin} and relaunch.`;
  return "The microphone works only on a secure page. Open MES at https://mes.local (plant network) and allow the microphone.";
};
const VOICE_ERR = {
  "not-allowed": "The microphone is not allowed for this site. Click the lock / ⓘ icon in the address bar, allow the microphone, then tap 🎤 again.",
  "service-not-allowed": "Voice input is blocked here. Open MES at https://mes.local in Chrome or Edge.",
  "network": "Voice input needs internet (the browser converts speech to text online).",
  "no-speech": "I didn't hear anything. Tap 🎤 and speak again.",
  "audio-capture": "No microphone found on this device.",
};
const msgTime = (m) => {
  const t = parseInt(String(m.id || ""), 10);
  if (!t || t < 1e12) return "";
  const d = new Date(t);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};

// The per-page <AIAssistant /> tags that 19 pages still carry render nothing:
// the one global instance (App.jsx, `global`) covers every page.
export default function AIAssistant({ global = false, pageContext = {} }) {
  const loc = useLocation();
  if (!global || NO_ASSISTANT(loc.pathname)) return null;
  return <AssistantPanel pageContext={pageContext} path={loc.pathname} />;
}

function AssistantPanel({ pageContext = {}, path = "" }) {
  const navigate = useNavigate();
  const { canAccess } = useAuth();
  const [greet, setGreet] = useState(null);       // 4-Dec-2026: GET /api/ai/greeting
  const [listening, setListening] = useState(false);   // 4-Dec-2026: voice
  const [speaking, setSpeaking] = useState(false);
  const recRef = useRef(null);
  const speak = (text) => {
    if (!canSpeak()) return;
    try {
      window.speechSynthesis.cancel();
      const u = new window.SpeechSynthesisUtterance(speakable(text));
      const v = pickVoice();
      if (v) { u.voice = v; u.lang = v.lang; } else u.lang = "en-IN";
      u.rate = 1;
      u.onend = () => setSpeaking(false);
      u.onerror = () => setSpeaking(false);
      setSpeaking(true);
      window.speechSynthesis.speak(u);
    } catch { setSpeaking(false); }
  };
  const stopSpeaking = () => { try { window.speechSynthesis.cancel(); } catch { /* */ } setSpeaking(false); };
  const info = pageInfoFor(path);
  const [messages, setMessages] = useState(() => {
    try {
      const s = sessionStorage.getItem(getStorageKey());
      if (s) { const p = JSON.parse(s); if (p?.length) return p; }
    } catch {}
    return [WELCOME];
  });

  const [open, setOpen]     = useState(false);
  const [input, setInput]   = useState("");
  const [histIdx, setHistIdx] = useState(-1);   // -1 = not stepping through the question history
  const histDraft = useRef("");
  const [thinking, setThink] = useState(false);
  const [error, setError]   = useState("");
  const [lineNames, setLineNames] = useState([]);
  const bottomRef = useRef(null);
  const inputRef  = useRef(null);
  const panelRef  = useRef(null);

  // 2026-10-14 — the floating button can be dragged anywhere (it was covering
  // the TOTAL column); the spot is remembered per browser.  null = default
  // bottom-right corner.
  const [btnPos, setBtnPos] = useState(() => {
    try {
      const p = JSON.parse(localStorage.getItem(BTN_POS_KEY) || "null");
      if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) return clampBtn(p);
    } catch {}
    return null;
  });
  const drag = useRef(null);
  const justDragged = useRef(false);
  const [panelPos, setPanelPos] = useState(() => {
    try {
      const p = JSON.parse(localStorage.getItem(PANEL_POS_KEY) || "null");
      if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) return clampPanel(p);
    } catch {}
    return null;
  });
  const pdrag = useRef(null);
  useEffect(() => {
    const onResize = () => setPanelPos(p => {
      if (!p) return p;
      const el = panelRef.current;
      return clampPanel(p, el ? el.offsetWidth : 0, el ? el.offsetHeight : 0);
    });
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  const onHeadDown = (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    if (e.target.closest && e.target.closest("button")) return;      // ↺ / ✕ stay buttons
    const el = panelRef.current;
    if (!el) return;
    // pointer and rect in screen px; left/top in page px (the LAN app zooms the page) — as the button
    const r = el.getBoundingClientRect();
    const s = (r.width / (el.offsetWidth || r.width)) || 1;
    pdrag.current = { sx: e.clientX, sy: e.clientY, ox: r.left / s, oy: r.top / s, s,
                      pw: el.offsetWidth, ph: el.offsetHeight, moved: false };
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch {}
  };
  const onHeadMove = (e) => {
    const d = pdrag.current;
    if (!d) return;
    const dx = e.clientX - d.sx, dy = e.clientY - d.sy;
    if (!d.moved && Math.hypot(dx, dy) < 5) return;
    d.moved = true;
    setPanelPos(clampPanel({ x: d.ox + dx / d.s, y: d.oy + dy / d.s }, d.pw, d.ph));
  };
  const onHeadUp = () => {
    const d = pdrag.current;
    pdrag.current = null;
    if (!d?.moved) return;
    setPanelPos(p => {
      try { if (p) localStorage.setItem(PANEL_POS_KEY, JSON.stringify(p)); } catch {}
      return p;
    });
  };
  const onHeadReset = (e) => {
    if (e.target.closest && e.target.closest("button")) return;
    setPanelPos(null);
    try { localStorage.removeItem(PANEL_POS_KEY); } catch {}
  };
  useEffect(() => {
    const onResize = () => setBtnPos(p => (p ? clampBtn(p) : p));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  const onBtnDown = (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    // Pointer and rect are in screen px; s = screen px per page px (the zoom).
    const r = e.currentTarget.getBoundingClientRect();
    const s = (r.width / BTN_SIZE) || 1;
    drag.current = { sx: e.clientX, sy: e.clientY, ox: r.left / s, oy: r.top / s, s, moved: false };
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch {}
  };
  const onBtnMove = (e) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.sx, dy = e.clientY - d.sy;
    if (!d.moved && Math.hypot(dx, dy) < 6) return;
    d.moved = true;
    setBtnPos(clampBtn({ x: d.ox + dx / d.s, y: d.oy + dy / d.s }));
  };
  const onBtnUp = () => {
    const d = drag.current;
    drag.current = null;
    if (!d?.moved) return;
    justDragged.current = true;
    setBtnPos(p => {
      try { if (p) localStorage.setItem(BTN_POS_KEY, JSON.stringify(p)); } catch {}
      return p;
    });
  };

  // Line names power the autocomplete suggestions (e.g. "YSD-SS OEE today").
  useEffect(() => {
    let alive = true;
    api.get("/api/lines")
      .then(r => { if (alive) setLineNames((Array.isArray(r.data) ? r.data : []).map(l => l.line_name).filter(Boolean)); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  // ── Autocomplete: suggest the rest of the query as the user types ────────
  const SUGGESTIONS = useMemo(() => {
    const generic = [
      "Today's OEE summary", "Lowest efficiency line", "Highest production today",
      "Total loss time today", "Compare shifts A vs B", "Poka yoke alerts",
      "NG parts this shift", "Aaj kitne fault aaye", "Open PY bypass kitne hain",
      "Kaun si line abhi band hai", "Abhi kitne camera hung hain",
      "Is hafte sabse zyada breakdown kis line par", "Is mahine total production kitna",
      "Fault history page kholo",
    ];
    const per = [];
    for (const n of lineNames) {
      per.push(`${n} production today`, `${n} OEE today`, `${n} NG today`,
               `${n} loss today`, `${n} production yesterday shift A`);
    }
    return [...info.prompts, ...generic, ...per];
  }, [lineNames, info]);

  // Best completion for the current text (prefix match, case-insensitive; the
  // tightest — shortest — match wins so the ghost stays short).
  const suggestion = useMemo(() => {
    const q = input;
    if (!q.trim()) return "";
    const ql = q.toLowerCase();
    const hits = SUGGESTIONS
      .filter(s => s.toLowerCase().startsWith(ql) && s.toLowerCase() !== ql)
      .sort((a, b) => a.length - b.length);
    return hits[0] || "";
  }, [input, SUGGESTIONS]);
  const ghost = suggestion ? suggestion.slice(input.length) : "";
  const acceptSuggestion = () => {
    if (!suggestion) return;
    setInput(suggestion);
    setTimeout(() => inputRef.current?.focus(), 0);
  };

  // ── Page / module name suggestions: type a name, pick it, the page opens ──
  const myPages = useMemo(() => ALL_PAGES.filter(p => canAccess(p.key)), [canAccess]);
  const pageMatches = useMemo(() => {
    const q = input.trim().toLowerCase();
    if (!q) return [];
    const starts = [], contains = [];
    for (const p of myPages) {
      const l = (p.label || "").toLowerCase();
      if (l.startsWith(q) || (p.key || "").toLowerCase().startsWith(q)) starts.push(p);
      else if (l.includes(q)) contains.push(p);
    }
    return [...starts, ...contains].slice(0, 6);
  }, [input, myPages]);
  const [pageIdx, setPageIdx] = useState(-1);
  useEffect(() => { setPageIdx(-1); }, [input]);
  const openPage = (p) => {
    if (!p || !canAccess(p.key)) return;
    setInput("");
    setOpen(false);
    setTimeout(() => navigate(p.path), 0);
  };

  // Close on outside click
  useEffect(() => {
    if (!open) return;
    const handler = (e) => {
      if (panelRef.current && !panelRef.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  useEffect(() => {
    try { sessionStorage.setItem(getStorageKey(), JSON.stringify(messages)); } catch {}
  }, [messages]);

  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: "smooth" }); }, [messages, thinking]);
  useEffect(() => { if (open) setTimeout(() => inputRef.current?.focus(), 120); }, [open]);
  // the greeting and the line status, fresh every time the chat opens
  useEffect(() => {
    if (!open) return;
    let alive = true;
    api.get("/api/ai/greeting", { timeout: 8000 })
      .then(r => { if (alive && r && r.data && typeof r.data === "object") setGreet(r.data); })
      .catch(() => {});
    return () => { alive = false; };
  }, [open]);

  const send = async (text, opts = {}) => {
    const msg = (text || input).trim();
    if (!msg || thinking) return;
    pushQHist(msg);
    setHistIdx(-1);
    setInput("");
    setError("");
    setMessages(p => [...p, { role: "user", content: msg, id: Date.now() + "u" }]);
    setThink(true);
    try {
      const res = await api.post("/api/ai/chat", {
        message: msg,
        context: { ...pageContext, page: info.key, page_title: info.title, path },
        history: messages.slice(-10).map(m => ({ role: m.role, content: m.content })),
      });
      // 2026-10-08 — the assistant can open a page ("fault history kholo").
      // It only goes there if this user may see that page; the key is the
      // same one SlideNav checks.
      let reply = res.data?.reply || "No answer.";
      const act = res.data?.action;
      if (act?.navigate) {
        if (!act.page_key || canAccess(act.page_key)) {
          setTimeout(() => { setOpen(false); navigate(act.navigate); }, 500);
        } else {
          reply = "You don't have access to that page.";
        }
      }
      setMessages(p => [...p, { role: "assistant", content: reply, id: Date.now() + "a" }]);
      if (opts.voice) speak(reply);                // asked by voice: the answer is read aloud
    } catch (e) {
      setMessages(p => [...p, { role: "assistant", content: "Connection error. Please try again.", id: Date.now() + "e" }]);
      setError(e.message);
    } finally {
      setThink(false);
    }
  };

  const clear = () => setMessages([{ ...WELCOME, id: Date.now() + "c" }]);

  // 🎤 — listen once; what was heard goes into the box as it comes and is sent when the speaker stops
  const startVoice = () => {
    if (listening) { try { recRef.current && recRef.current.stop(); } catch { /* */ } return; }
    if (!SpeechRec) { setError("Voice input is not available in this browser. Use Chrome or Edge."); return; }
    if (typeof window !== "undefined" && window.isSecureContext === false) { setError(insecureVoiceMsg()); return; }
    stopSpeaking();
    setError("");
    let heard = "";
    try {
      const r = new SpeechRec();
      r.lang = "en-IN"; r.interimResults = true; r.continuous = false; r.maxAlternatives = 1;
      r.onresult = (e) => {
        let interim = "";
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const t = e.results[i][0].transcript;
          if (e.results[i].isFinal) heard += t; else interim += t;
        }
        setInput((heard + interim).trim());
      };
      r.onerror = (e) => {
        setListening(false);
        if (e.error === "not-allowed" && window.isSecureContext === false) setError(insecureVoiceMsg());
        else if (VOICE_ERR[e.error]) setError(VOICE_ERR[e.error]);
      };
      r.onend = () => {
        setListening(false); recRef.current = null;
        const q = heard.trim();
        if (q) send(q, { voice: true });
      };
      recRef.current = r;
      r.start();
      setListening(true);
    } catch { setListening(false); setError("Voice input could not start. Tap 🎤 again."); }
  };
  // closing the chat stops listening and speaking
  useEffect(() => {
    if (open) return;
    try { recRef.current && recRef.current.abort(); } catch { /* */ }
    try { if (canSpeak()) window.speechSynthesis.cancel(); } catch { /* */ }
    setListening(false); setSpeaking(false);
  }, [open]);
  useEffect(() => {        // some browsers load their voices late
    try { if (canSpeak()) window.speechSynthesis.getVoices(); } catch { /* */ }
  }, []);

  return (
    <>
      <style>{`@keyframes aiSpin{to{transform:rotate(360deg)}}` + BOT_ANIM_CSS}</style>

      {/* Floating button */}
      {!open && (
        <button
          onClick={() => { if (justDragged.current) { justDragged.current = false; return; } setOpen(true); }}
          onPointerDown={onBtnDown} onPointerMove={onBtnMove}
          onPointerUp={onBtnUp} onPointerCancel={() => { drag.current = null; }}
          className="ai-bot-btn" title="Assistant (drag to move)" style={{
          position: "fixed", zIndex: 10000,
          ...(btnPos ? { left: btnPos.x, top: btnPos.y } : { bottom: 20, right: 20 }),
          width: BTN_SIZE, height: BTN_SIZE, padding: 0,
          background: "transparent", border: "none",
          cursor: "grab", outline: "none", touchAction: "none",
          display: "flex", alignItems: "center", justifyContent: "center",
        }}>
          {/* 4-Dec-2026 (operator): the robot picture, no background; a soft shadow keeps it
              visible on light and dark pages.  Animated: see BOT_ANIM_CSS. */}
          <span className="ai-bot-float" aria-hidden="true" style={{ pointerEvents: "none" }}>
            <span className="ai-bot-tilt">
              <img src={BOT_ICON} alt="" draggable={false} style={{
                width: "100%", height: "100%", objectFit: "contain", display: "block",
                pointerEvents: "none", userSelect: "none",
                filter: "drop-shadow(0 3px 6px rgba(0,0,0,.35))",
              }} />
              <span className="ai-bot-lid l" />
              <span className="ai-bot-lid r" />
            </span>
            <span className="ai-bot-dot" style={{
              position: "absolute", top: 3, right: 3,
              width: 9, height: 9, borderRadius: "50%", boxSizing: "border-box",
              background: "#22c55e", border: "2px solid #fff",
            }} />
          </span>
        </button>
      )}

      {/* Panel — responsive width/height so it never overflows the screen */}
      {open && (
        <div ref={panelRef} style={{
          position: "fixed", zIndex: 10000,
          ...(panelPos ? { left: panelPos.x, top: panelPos.y } : panelAnchor(btnPos)),
          width: "min(400px, calc(100vw - 32px))",
          height: "min(560px, calc(100dvh - 88px))",
          maxWidth: "calc(100vw - 32px)", maxHeight: "calc(100dvh - 88px)",
          background: C.bg, borderRadius: 16,
          border: `1px solid ${C.border}`,
          boxShadow: "0 18px 48px rgba(15,23,42,.22)",
          display: "flex", flexDirection: "column", overflow: "hidden",
          fontFamily: "system-ui, sans-serif",
        }}>

          {/* Header — drag it to move the chat; double-click = default place */}
          <div onPointerDown={onHeadDown} onPointerMove={onHeadMove} onPointerUp={onHeadUp}
               onPointerCancel={() => { pdrag.current = null; }} onDoubleClick={onHeadReset}
               title="Drag to move · double-click to put it back"
               style={{
            padding: "12px 14px",
            borderBottom: `1px solid ${C.border}`,
            display: "flex", alignItems: "center", justifyContent: "space-between",
            background: C.panel, flexShrink: 0,
            cursor: "grab", touchAction: "none", userSelect: "none",
          }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
              <img src={BOT_ICON} alt="" draggable={false}
                   style={{ width: 30, height: 30, objectFit: "contain", flexShrink: 0 }} />
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: 14, fontWeight: 700, color: C.text }}>MES Assistant</div>
                <div style={{ fontSize: 10, color: "#22c55e", fontWeight: 600 }}>
                  {thinking ? "Analyzing…" : listening ? "Listening…" : speaking ? "Speaking…" : "Online"}
                </div>
              </div>
            </div>
            <div style={{ display: "flex", gap: 6 }}>
              {[...(speaking ? [{ i: "⏹", t: "Stop speaking", a: stopSpeaking }] : []),
                { i: "↺", t: "Clear", a: clear }, { i: "✕", t: "Close", a: () => setOpen(false) }].map(b => (
                <button key={b.t} title={b.t} onClick={b.a} style={{
                  width: 30, height: 30, borderRadius: 8,
                  background: "transparent", border: `1px solid ${C.border}`,
                  cursor: "pointer", color: C.textDim, fontSize: 14,
                  display: "flex", alignItems: "center", justifyContent: "center",
                }}>{b.i}</button>
              ))}
            </div>
          </div>

          {/* Messages */}
          <div style={{ flex: 1, overflowY: "auto", overflowX: "hidden", padding: "12px 12px", minHeight: 0, background: C.bg }}>
            {messages.map(m => {
              const isUser = m.role === "user";
              const shown = (m.welcome || m.content === WELCOME.content)
                ? (greet ? greetingText(greet, info.title)
                         : (info.title ? `You're on ${info.title}. Tap a question below or type your own.\n` : "") + m.content)
                : m.content;
              return (
                <div key={m.id} style={{
                  display: "flex", justifyContent: isUser ? "flex-end" : "flex-start",
                  marginBottom: 8, padding: isUser ? "0 8px 0 0" : "0 0 0 8px",
                }}>
                  {/* 4-Dec-2026: WhatsApp-like bubble — tail at the top corner, time bottom-right.
                      Answers keep the fixed-width font so their number tables stay lined up. */}
                  <div className={`ai-msg ${isUser ? "ai-msg-u" : "ai-msg-a"}`} style={{
                    maxWidth: "85%",
                    padding: "7px 10px 6px",
                    borderRadius: isUser ? "10px 0 10px 10px" : "0 10px 10px 10px",
                    background: isUser ? C.userBg : C.aiBg,
                    color: isUser ? "#0b2540" : C.text,
                    fontSize: isUser || m.welcome ? 13 : 12.5, lineHeight: 1.5,
                    fontFamily: isUser || m.welcome ? "system-ui, sans-serif" : "'JetBrains Mono', ui-monospace, monospace",
                    boxShadow: "0 1px 1px rgba(0,0,0,.08)",
                    whiteSpace: "pre-wrap", wordBreak: "break-word",
                  }}>{shown}
                    {msgTime(m) && (
                      <span style={{ float: "right", margin: "6px 0 -2px 10px", fontSize: 10, lineHeight: 1,
                                     color: isUser ? "#4b6b88" : "#94a3b8", fontFamily: "system-ui, sans-serif" }}>
                        {msgTime(m)}
                      </span>
                    )}
                    {!isUser && canSpeak() && (
                      <button type="button" title="Read aloud" aria-label="Read aloud" onClick={() => speak(shown)}
                              data-ai-speak="1" style={{
                        float: "right", margin: "2px 0 -4px 8px", padding: 0, width: 20, height: 18,
                        background: "transparent", border: "none", cursor: "pointer", fontSize: 12, lineHeight: 1,
                        color: "#0ea5e9", opacity: .8,
                      }}>🔊</button>
                    )}
                  </div>
                </div>
              );
            })}
            {thinking && (
              <div style={{ display: "flex", justifyContent: "flex-start", marginBottom: 8, padding: "0 0 0 8px" }}>
                <div className="ai-msg ai-msg-a ai-typing" title="Analyzing…" style={{
                  padding: "10px 12px", borderRadius: "0 10px 10px 10px", background: C.aiBg,
                  boxShadow: "0 1px 1px rgba(0,0,0,.08)", lineHeight: 0,
                }}><span /><span /><span /></div>
              </div>
            )}
            {error && (
              <div style={{ margin: "6px 0", padding: "7px 10px", borderRadius: 8,
                background: "#fef2f2", border: "1px solid #fecaca", fontSize: 11, color: "#b91c1c" }}>
                {error}
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {/* Quick prompts (only on the welcome screen) */}
          {messages.length <= 2 && (
            <div style={{ padding: "8px 12px", borderTop: `1px solid ${C.border}`, background: C.panel, flexShrink: 0 }}>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {[...new Set([...((greet && greet.lines && greet.lines.total && greet.suggest) || []).slice(0, 3),
                              ...info.prompts])].slice(0, 7).map(q => (
                  <button key={q} onClick={() => send(q)} style={{
                    background: "#f0f9ff", border: "1px solid #bae6fd", borderRadius: 99,
                    padding: "5px 10px", fontSize: 11, color: "#0369a1", cursor: "pointer",
                  }}>{q}</button>
                ))}
              </div>
            </div>
          )}

          {/* Input */}
          <div style={{ padding: "8px 10px", borderTop: `1px solid ${C.border}`, background: "#f0f2f5", flexShrink: 0 }}>
            {/* Page / module name suggestions — click to open, ↑/↓ then Enter to pick */}
            {pageMatches.length > 0 && (
              <div style={{ marginBottom: 8, borderRadius: 10, overflow: "hidden",
                            border: `1px solid ${C.border}`, background: C.bg }}>
                <div style={{ padding: "5px 10px", fontSize: 10, fontWeight: 700, color: C.textDim,
                              textTransform: "uppercase", letterSpacing: ".05em" }}>Open page</div>
                {pageMatches.map((p, i) => (
                  <div key={p.path}
                       onMouseDown={e => { e.preventDefault(); openPage(p); }}
                       onMouseEnter={() => setPageIdx(i)}
                       style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer",
                                padding: "8px 10px", fontSize: 12.5, color: C.text,
                                background: i === pageIdx ? "#e0f2fe" : "transparent",
                                borderTop: `1px solid ${C.border}` }}>
                    <span style={{ fontSize: 14, flexShrink: 0 }}>{p.icon && !/^\//.test(p.icon) ? p.icon : "📄"}</span>
                    <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{p.label}</span>
                    <span style={{ fontSize: 10, fontWeight: 700, color: C.accent, flexShrink: 0 }}>Open ↵</span>
                  </div>
                ))}
              </div>
            )}
            {/* Autocomplete hint — tap to complete (touch), or press Tab */}
            {ghost && (
              <div onClick={acceptSuggestion} style={{
                marginBottom: 8, padding: "6px 10px", borderRadius: 8, cursor: "pointer",
                background: C.aiBg, border: `1px dashed ${C.border}`,
                fontSize: 11.5, color: C.textDim, display: "flex", alignItems: "center", gap: 8,
                whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis",
              }}>
                <span style={{ fontSize: 10, fontWeight: 700, color: C.accent, flexShrink: 0 }}>⇥ Tab</span>
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", color: C.text }}>{suggestion}</span>
              </div>
            )}
            <div style={{ display: "flex", gap: 8, alignItems: "flex-end" }}>
              {/* Ghost overlay + transparent textarea share identical text metrics
                  so the gray continuation lines up right after the typed text. */}
              <div style={{ flex: 1, position: "relative", background: "#ffffff",
                            border: `1px solid ${C.border}`, borderRadius: 20, overflow: "hidden" }}>
                {ghost && (
                  <div aria-hidden style={{
                    position: "absolute", inset: 0, padding: "9px 14px",
                    fontSize: 12.5, fontFamily: "system-ui, sans-serif", lineHeight: 1.5,
                    whiteSpace: "pre-wrap", wordBreak: "break-word",
                    color: "transparent", pointerEvents: "none", overflow: "hidden",
                  }}>
                    {input}<span style={{ color: C.textDim, opacity: .8 }}>{ghost}</span>
                  </div>
                )}
                <textarea
                  ref={inputRef}
                  value={input}
                  onChange={e => { setInput(e.target.value); if (histIdx >= 0) setHistIdx(-1); }}
                  onKeyDown={e => {
                    // 4-Dec-2026 — ↑ / ↓ step through the questions asked before (empty box, or while
                    // stepping); ↓ past the newest gives back what was being typed.
                    if ((e.key === "ArrowUp" || e.key === "ArrowDown") && !e.shiftKey && !e.altKey &&
                        (histIdx >= 0 || (e.key === "ArrowUp" && !input.trim()))) {
                      const qs = readQHist();
                      const list = qs.length ? qs : messages.filter(x => x.role === "user").map(x => x.content);
                      if (list.length) {
                        e.preventDefault();
                        let i = histIdx;
                        if (e.key === "ArrowUp") {
                          if (i < 0) { histDraft.current = input; i = list.length - 1; } else i = Math.max(0, i - 1);
                        } else {
                          i = i + 1;
                          if (i >= list.length) { setHistIdx(-1); setInput(histDraft.current || ""); return; }
                        }
                        setHistIdx(i);
                        setInput(list[i]);
                        const el = e.target;
                        setTimeout(() => { try { el.selectionStart = el.selectionEnd = el.value.length; } catch { /* */ } }, 0);
                        return;
                      }
                    }
                    if (pageMatches.length) {
                      if (e.key === "ArrowDown") { e.preventDefault(); setPageIdx(i => Math.min(i + 1, pageMatches.length - 1)); return; }
                      if (e.key === "ArrowUp")   { e.preventDefault(); setPageIdx(i => Math.max(i - 1, -1)); return; }
                      if (e.key === "Enter" && !e.shiftKey && pageIdx >= 0) { e.preventDefault(); openPage(pageMatches[pageIdx]); return; }
                    }
                    if (ghost && (e.key === "Tab" ||
                        (e.key === "ArrowRight" && e.target.selectionStart === input.length && e.target.selectionEnd === input.length))) {
                      e.preventDefault(); acceptSuggestion(); return;
                    }
                    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
                  }}
                  placeholder="Ask here…  (↑ last question)"
                  rows={1}
                  style={{
                    position: "relative", display: "block", width: "100%", resize: "none",
                    padding: "9px 14px", background: "transparent", border: "none",
                    fontSize: 12.5, color: C.text, outline: "none", lineHeight: 1.5,
                    fontFamily: "system-ui, sans-serif", boxSizing: "border-box", maxHeight: 90,
                  }}
                />
              </div>
              {SpeechRec && !IN_APP && (
                <button type="button" onClick={startVoice} disabled={thinking} data-ai-mic="1"
                        className={listening ? "ai-mic-on" : ""}
                        title={listening ? "Listening… tap to stop" : "Ask by voice (the answer is read aloud)"}
                        aria-label="Ask by voice"
                        style={{
                          width: 40, height: 40, borderRadius: "50%", flexShrink: 0, position: "relative", zIndex: 0,
                          background: listening ? "#ef4444" : "#e0f2fe", color: listening ? "#fff" : "#0369a1",
                          border: "none", cursor: thinking ? "not-allowed" : "pointer", fontSize: 17,
                          display: "flex", alignItems: "center", justifyContent: "center",
                        }}>🎤</button>
              )}
              <button
                onClick={() => send()}
                disabled={thinking || !input.trim()}
                title="Send"
                style={{
                  width: 40, height: 40, borderRadius: "50%", flexShrink: 0,
                  background: thinking || !input.trim() ? "#bfe3f6" : C.accent,
                  border: "none",
                  cursor: thinking || !input.trim() ? "not-allowed" : "pointer",
                  color: "#fff", fontSize: 17,
                  display: "flex", alignItems: "center", justifyContent: "center",
                }}
              >➤</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

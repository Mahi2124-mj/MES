import { useEffect, useState, lazy, Suspense } from "react";
import { BrowserRouter, Routes, Route, Navigate, useLocation, useNavigate, useParams } from "react-router-dom";
import { applyTheme } from "./utils/theme";
import { record as recordTiming, setTimingToken } from "./api/timing";
import { AuthProvider, useAuth } from "./context/AuthContext";
import UpdateBanner from "./components/UpdateBanner";
// 2026-10-09 — one assistant for every page (lazy: keeps the first load small)
const AIAssistant = lazy(() => import("./components/AIAssistant"));
// 2026-12-13 (operator): CIN reminder pop-up (Supervisor / Management / Control Board pages) — see CinReminderHost
const CinReminder = lazy(() => import("./components/CinReminder"));
// 2026-12-23 (operator): OITS open-issue reminder (Control Board / Supervisor pages) — see OitsReminderHost
const OitsReminder = lazy(() => import("./components/OitsReminder"));
import Layout from "./components/Layout";

// Pages
import Login      from "./pages/Login";
const Dashboard = lazy(() => import("./pages/Dashboard"));
const MaintenancePokaYoke = lazy(() => import("./pages/MaintenancePokaYoke"));
const AirFlow = lazy(() => import("./pages/AirFlow"));  // 2026-10-10 Maintenance → Air Flow (chart + master)
const PredictiveMaintenance = lazy(() => import("./pages/PredictiveMaintenance"));
const RobotTeachPage = lazy(() => import("./pages/RobotTeachPage"));   // 2026-12-12 Maintenance → Robot Teach Log
const MeetingVideos = lazy(() => import("./pages/MeetingVideos"));  // 2026-11-13 Local Meeting Video (cycle clips saved from the Supervisor wall, 10 days)  // 2026-11-12 Maintenance → Predictive Maintenance (Predictive Module :1006)
const ProcessGraphs = lazy(() => import("./pages/ProcessGraphs"));
const QualityDashboard = lazy(() => import("./pages/QualityDashboard"));
const WeldMonitor = lazy(() => import("./pages/WeldMonitor"));
const QualityDeviations = lazy(() => import("./pages/QualityDeviations"));
const SaFiQualityHistory = lazy(() => import("./pages/SaFiQualityHistory"));
const RedBinLock = lazy(() => import("./pages/RedBinLock"));
const FinalRejectBits = lazy(() => import("./pages/FinalRejectBits"));
const PartStatus = lazy(() => import("./pages/PartStatus"));
// 2026-11-11 — Line Rejection: Red Bin portal rejections zone/line-wise (read-only)
const LineRejection = lazy(() => import("./pages/LineRejection"));
const RedBinEntry = lazy(() => import("./pages/RedBinEntry"));   // 2026-12-16 Red Bin Entry (the portal's Rejection Entry form)
const CmsPortal = lazy(() => import("./pages/CmsPortal"));
const CommentsHistory = lazy(() => import("./pages/CommentsHistory"));
const ControlBoard = lazy(() => import("./pages/ControlBoard"));
// 2026-11-07 — Control Board View: live line dashboard + board documents (pilot YNC-SS)
const ControlBoardView = lazy(() => import("./pages/ControlBoardView"));
// 2026-12-23 (operator) — Thin Rec management dashboard (Control Board View layout, no line in MES yet)
const ThinRecView = lazy(() => import("./pages/ThinRecView"));
const ChangeInfoNote = lazy(() => import("./pages/ChangeInfoNote"));   // 2026-11-14 Change Information Note
const AwaitingApproval = lazy(() => import("./pages/AwaitingApproval")); // 2026-11-23 Hourly Sheet approval (shift in-charge)
const ManpowerData = lazy(() => import("./pages/ManpowerData"));       // 2026-11-14 Manpower Data (CE / FTE / contract list)
const HrmsAttendance = lazy(() => import("./pages/HrmsAttendance"));   // 2026-12-03 HRMS Attendance (Savvy HRMS API, In / Out, not-sent list)
const Historical = lazy(() => import("./pages/Historical"));
const LoadCapacity = lazy(() => import("./pages/LoadCapacity"));   // 2026-12-11 Production -> Load Capacity
const Audit = lazy(() => import("./pages/Audit"));
const WaitingTime = lazy(() => import("./pages/WaitingTime"));
const Settings = lazy(() => import("./pages/Settings"));
const AdminPanel = lazy(() => import("./pages/AdminPanel"));
const ProductionAdminPanel = lazy(() => import("./pages/AdminPanel").then(m => ({ default: m.ProductionAdminPanel })));
const MaintenanceAdminPanel = lazy(() => import("./pages/AdminPanel").then(m => ({ default: m.MaintenanceAdminPanel })));
const QualityAdminPanel = lazy(() => import("./pages/AdminPanel").then(m => ({ default: m.QualityAdminPanel })));
const NetworkPanel = lazy(() => import("./pages/NetworkPanel"));
const DepartmentPanel = lazy(() => import("./pages/DepartmentPanel"));
const Fullscreen = lazy(() => import("./pages/Fullscreen"));
const FullscreenYWD = lazy(() => import("./pages/FullscreenYWD"));
const SubmachineFullscreen = lazy(() => import("./pages/SubmachineFullscreen"));
const WallboardLeft = lazy(() => import("./pages/WallboardLeft"));
const ShiftAllocation = lazy(() => import("./pages/ShiftAllocation"));
const ShiftCompile = lazy(() => import("./pages/ShiftCompile"));
const OperatorMaster = lazy(() => import("./pages/OperatorMaster"));
const MyTeam = lazy(() => import("./pages/MyTeam"));
const AndonHistory = lazy(() => import("./pages/AndonHistory"));
const PlantOverview = lazy(() => import("./pages/PlantOverview"));  // 2026-10-08 HOD / Plant Head
const ProdBreakdownSlip = lazy(() => import("./pages/ProdBreakdownSlip"));
const MyEscalations = lazy(() => import("./pages/MyEscalations"));
const EscalationAdmin = lazy(() => import("./pages/EscalationAdmin"));
const DeviceRegistry = lazy(() => import("./pages/DeviceRegistry"));
const StorePage = lazy(() => import("./pages/StorePage"));
const DispatchPage = lazy(() => import("./pages/DispatchPage"));
const ShiftCalculator = lazy(() => import("./pages/ShiftCalculator"));
const SalesCockpit = lazy(() => import("./pages/SalesCockpit"));      // 2026-12-02 the Sales Cockpit (tbdi.service) in the MES
const SwctLive = lazy(() => import("./pages/SwctLive"));              // 2026-12-02 SWCT Live — YNC-SS Seat Track (swct-live.service :7490)
const KanbanPage = lazy(() => import("./pages/KanbanPage"));
const AnythingWrongPage = lazy(() => import("./pages/AnythingWrongPage"));
const HeijunkaPage = lazy(() => import("./pages/HeijunkaPage"));
const FiveSPage = lazy(() => import("./pages/FiveSPage"));
const PDCAPage = lazy(() => import("./pages/PDCAPage"));
const SixSigmaPage = lazy(() => import("./pages/SixSigmaPage"));
const BinFillingPage = lazy(() => import("./pages/BinFillingPage"));
const PeffSheet = lazy(() => import("./pages/PeffSheet"));
const LogViewer = lazy(() => import("./pages/LogViewer"));
const DbStructure = lazy(() => import("./pages/DbStructure"));  // 2026-10-29 Admin → DB Structure (tree + live)
const MachineMap = lazy(() => import("./pages/MachineMap"));  // 2026-10-29 MES vs Maintenance machine names/numbers (read-only)
const VideoCoverage = lazy(() => import("./pages/VideoCoverage"));
const PyBypass = lazy(() => import("./pages/PyBypass"));
const FaultHistory = lazy(() => import("./pages/FaultHistory"));
import { getApkInfo } from "./api/appVersion";
import { LanRefreshBtn, useLanRefreshSlots } from "./components/LanRefresh";
import { hasUnsavedWork, safeReload } from "./utils/safeReload";
// 2026-11-29 — Admin → Admin → Idle Page Redirect: an idle screen goes back to the chosen page
import IdleRedirect from "./components/IdleRedirect";

// ─── Dashboard switch ──────────────────────────────────────────────────────
// `/dashboard` shows different pages based on the logged-in user:
//   • Maintenance department user → Production Dashboard (MaintenanceDashboard removed 16-Nov-2026)
//   • everyone else (admin, plant_head, zone, operator, other dept users)
//     → the regular Production Dashboard
//
// SlideNav still labels the entry as just "Dashboard" — the dispatch is
// transparent so the URL is the same for every user.
function DashboardForUser() {
  const { user } = useAuth();
  // 16-Nov-2026 — the Maintenance Dashboard page was removed (operator); the
  // maintenance department now gets the regular Production Dashboard here.
  if (user?.role === "department" && user?.departmentSlug === "quality") {
    return <QualityDashboard />;
  }
  return <Dashboard />;
}

// ─── Protected Route ───────────────────────────────────────────────────────
// Redirects to /login if not authenticated
// Redirects to /dashboard if role doesn't have access to the page
//
// `bare` prop: skip <Layout> wrapper (no slide-nav).  Used for the
// shop-floor TV views (/fullscreen, /submachine-fullscreen) — they need
// the entire viewport for the dashboard, no chrome.  Auth check still
// runs the same way; only the layout wrapping differs.
// 2026-08-11 — page-open timing.  Measured from the route changing to the
// first paint after it, which is what the user experiences as "the page
// opened".  requestAnimationFrame fires after the browser has painted, so this
// includes React's render, not just the router swap.  Feeds the Waiting Time
// page; failures are silent by design.
function PageTiming() {
  const loc = useLocation();
  const { token, user } = useAuth();

  // Keep the telemetry module's copy of the token in step with the session, so
  // beacons can be attributed to a person (see api/timing.js).
  useEffect(() => { setTimingToken(token); }, [token, user?.username]);

  useEffect(() => {
    const t0 = performance.now();
    let raf2 = 0;
    const raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => {
        recordTiming("page", loc.pathname, performance.now() - t0);
      });
    });
    // 2026-08-14 — DWELL: how long this route stayed open.  The cleanup runs on
    // every route change and on unmount, which is exactly "the user left this
    // page".  A tab closed outright is covered by the pagehide flush in
    // timing.js.  Measured from mount, not from first paint, because the
    // question being answered is "how long were they on this screen".
    const opened = performance.now();
    const here = loc.pathname;
    return () => {
      cancelAnimationFrame(raf1); cancelAnimationFrame(raf2);
      recordTiming("dwell", here, performance.now() - opened);
    };
  }, [loc.pathname]);
  return null;
}

// ── Native-app notifications (2026-09-06) ───────────────────────────────
// The installed Android app's WebView can't do Web Push (no Notification /
// PushManager API), so while logged in on the native app we POLL the server
// inbox (/api/push/pending) and fire a LOCAL notification for each new alert
// (escalations etc.). Works while the app is open or backgrounded. Browser /
// PWA keep using Web Push and skip this. Renders nothing.
function NotifyPoller() {
  const { token } = useAuth();
  useEffect(() => {
    if (!token) return;
    const cap = typeof window !== "undefined" && window.Capacitor;
    const isNative = cap && cap.isNativePlatform && cap.isNativePlatform();
    if (!isNative) return;                    // browser / PWA → Web Push instead

    // 2026-09-06 — apk v2.0.8+ ships a native foreground service (AlertService)
    // that keeps polling + posting notifications even when the app is CLOSED,
    // which the JS poller below can't (Android suspends off-screen timers). On
    // those builds we HAND OFF to it entirely — the service is the single inbox
    // consumer (no duplicate notifications), so the JS loop must NOT run. We
    // gate on the running apk version (not on the plugin proxy) so the hand-off
    // is reliable; the service is also started natively from MainActivity, and
    // this NB.start() is a best-effort nudge for the fresh-login-mid-session
    // case + the one-time battery-optimisation exemption.
    const verGte = (a, b) => {
      const pa = String(a || "0").split("."), pb = String(b || "0").split(".");
      for (let i = 0; i < 3; i++) {
        const d = (parseInt(pa[i], 10) || 0) - (parseInt(pb[i], 10) || 0);
        if (d) return d > 0;
      }
      return true;
    };
    const av = getApkInfo().version;
    if (av && verGte(av, "2.0.8")) {
      const NB = cap.Plugins && cap.Plugins.NotifBg;
      if (NB && NB.start) {
        (async () => {
          try { await NB.start(); } catch {}
          try {
            if (!localStorage.getItem("mes_batt_asked")) {
              await NB.requestBatteryExemption();
              try { localStorage.setItem("mes_batt_asked", "1"); } catch {}
            }
          } catch {}
        })();
      }
      return;                                  // native service owns alerts
    }

    // ---- Fallback (older apk without the service): JS poller — only fires
    //      while the app is open/backgrounded. ----
    const LN = cap.Plugins && cap.Plugins.LocalNotifications;
    if (!LN) return;

    let stop = false, since = 0, seq = (Date.now() % 1000000) + 1, tapSub = null;
    (async () => {
      try { await LN.requestPermissions(); } catch {}
      try {
        await LN.createChannel({
          id: "mes-alerts", name: "MES Alerts",
          description: "Alarm and escalation alerts",
          importance: 5, visibility: 1, vibration: true,
        });
      } catch {}
      try {
        tapSub = await LN.addListener("localNotificationActionPerformed", (a) => {
          const url = a && a.notification && a.notification.extra && a.notification.extra.url;
          if (url) { try { window.location.href = url; } catch {} }
        });
      } catch {}
    })();

    const poll = async () => {
      try {
        const r = await fetch(`/api/push/pending?since=${since}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!r.ok) return;
        const j = await r.json();
        if (j && j.now) since = j.now;        // advance baseline (no backlog)
        for (const it of (j && j.items) || []) {
          seq = (seq % 2000000000) + 1;
          try {
            await LN.schedule({ notifications: [{
              id: seq,
              title: it.title || "TBDI MES",
              body:  it.body  || "",
              channelId: "mes-alerts",
              extra: { url: it.url || "/my-escalations" },
            }]});
          } catch {}
        }
      } catch {}
    };
    poll();                                   // baseline call: sets `since`
    const iv = setInterval(() => { if (!stop) poll(); }, 45000);
    return () => {
      stop = true; clearInterval(iv);
      try { tapSub && tapSub.remove && tapSub.remove(); } catch {}
    };
  }, [token]);
  return null;
}

// LAN panel (65") ONLY: zoom the two shop-floor wall dashboards — Management
// (/:line/MANAGEMENT, /fullscreen) and Supervisor (/:line/SUPERVISOR,
// /wallboard/left) — to 90% so they fit the big screen better. Uses `zoom` (NOT
// transform) so sticky headers / fixed modals aren't broken — a transform
// re-anchors position:fixed and clipped the layout when tried globally.
// 2026-10-31 — every OTHER page in the LAN app now runs at a plain 90 % zoom
// too (operator: "poore app me 90%"). Non-LAN devices (site, phone app) stay
// at 100 %.
// 21-Nov-2026 — Control Board View 2 was removed (operator); a screen or
// bookmark still on its URL opens Control Board View for the same line.
function CbView2Removed() {
  const { lineId } = useParams();
  return <Navigate to={lineId ? `/control-board-view/${lineId}` : "/control-board-view"} replace />;
}

// 30-Nov-2026 (operator: "control board view page ka format, setting, layout and everything … management
// wala dashboard … only seat slider zone me") — the MANAGEMENT address of a SEAT_SLIDER line (zone_id 1)
// opens the Control Board View page, with its own format, settings and layout.  Every other zone keeps the
// MANAGEMENT dashboard (Fullscreen.jsx, not changed).  The zone is looked up from the line and remembered
// per address, so the right page opens at once next time (and PanelZoom below can read it).
const MGMT_CBV_ZONES = new Set([1, 2, 3, 6, 7]);  // 4-Dec-2026 (operator): + RECLINER (zone 2), as Seat Slider
// 9-Dec-2026 (operator: "Sub assembly aur loop pipe me bhi management dashboard ko control board view ke
// jaisa kar de jaisa seat slider me kiya tha"): + LOOP_PIPE (zone 6) and SUB_ASSEMBLY (zone 7).
// 18-Dec-2026 (operator: "Ywd zone me bhi management dashboard ko control board view page jaisa kar de jaisa
// baki zone me kiya hai"): + YWD (zone 3: YWD_SS, YWD_RC, TWO_UA_GEAR_LIFT, TWO_UA_REC).  Every zone now opens
// the Control Board View, so a first visit that cannot read the zone (API down) opens it too.
const mgmtViewKey = (ref) => "mgmt_view_" + String(ref || "").trim().toUpperCase();
function mgmtCachedView(ref) { try { return localStorage.getItem(mgmtViewKey(ref)) || ""; } catch { return ""; } }
function ManagementView() {
  const { lineId } = useParams();
  const [view, setView] = useState(() => mgmtCachedView(lineId));
  useEffect(() => {
    let stop = false;
    (async () => {
      let v = "";
      try {
        let id = String(lineId || "");
        if (!/^\d+$/.test(id)) {
          const r = await fetch(`/api/lines/resolve-ref/${encodeURIComponent(id)}`);
          const j = r.ok ? await r.json() : null;
          id = j && j.line_id ? String(j.line_id) : "";
        }
        if (id) {
          const r2 = await fetch(`/api/lines/${id}`);
          const l = r2.ok ? await r2.json() : null;
          if (l && l.zone_id != null) v = MGMT_CBV_ZONES.has(Number(l.zone_id)) ? "cbv" : "fs";
        }
      } catch { /* network: keep what was remembered */ }
      if (stop) return;
      if (!v) v = mgmtCachedView(lineId) || "cbv";
      try { localStorage.setItem(mgmtViewKey(lineId), v); } catch { /* this visit only */ }
      setView(v);
      try { window.dispatchEvent(new Event("mes-mgmt-view")); } catch { /* old browser */ }
    })();
    return () => { stop = true; };
  }, [lineId]);
  if (view === "cbv") return <ControlBoardView />;
  if (view === "fs") return <Fullscreen />;
  return <div style={{ minHeight: "100vh", background: "#0b1220" }} />;
}

// 2026-11-26 — Settings → Theme: the dark theme is re-applied on every page change,
// so the pages already drawn dark (TV wallboards, Supervisor / Management …, the
// KEEP list in index.html) keep their own colours.
function ThemeRoute() {
  const { pathname } = useLocation();
  useEffect(() => { applyTheme(); }, [pathname]);
  return null;
}

function PanelZoom() {
  const { pathname } = useLocation();
  const [mgmtTick, setMgmtTick] = useState(0);        // 30-Nov-2026: ManagementView picked its page
  useEffect(() => {
    const f = () => setMgmtTick(t => t + 1);
    window.addEventListener("mes-mgmt-view", f);
    return () => window.removeEventListener("mes-mgmt-view", f);
  }, []);
  useEffect(() => {
    const isWallPath = (p) => (p || "").endsWith("/MANAGEMENT") || (p || "").endsWith("/SUPERVISOR") ||
                       (p || "").startsWith("/fullscreen/") || (p || "").startsWith("/ywd-fullscreen/") ||
                       (p || "").startsWith("/wallboard/left/");
    // 30-Nov-2026 — a Seat Slider MANAGEMENT address shows the Control Board View: same zoom as that page
    let mgmtCbv = false;
    try {
      const seg = (pathname || "").split("/");
      mgmtCbv = seg.length === 3 && seg[2] === "MANAGEMENT" && mgmtCachedView(decodeURIComponent(seg[1])) === "cbv";
    } catch { /* bad address */ }
    let lan = false; try { lan = getApkInfo().isLan; } catch {}
    const wall = lan && isWallPath(pathname) && !mgmtCbv;
    // 2026-11-03 — html.mes-lan scopes LAN-app-only CSS (index.html) so a
    // panel layout fix never changes the website.
    try { document.documentElement.classList.toggle("mes-lan", lan); } catch {}

    // 2026-09-13 — LAN wall: render TEXT at 90% only (layout untouched → the grid
    // still fills the panel, so NO bottom gap — unlike a page-zoom which shrank the
    // whole 100vh grid). Only elements that set their OWN font-size are scaled;
    // children with no own size inherit the already-scaled value from their nearest
    // scaled ancestor, so nothing compounds. The original size is cached in
    // data-fs0 so repeated passes (for late/newly-mounted nodes) never re-scale.
    const TEXT_SCALE = 0.9;
    const PAGE_ZOOM  = 0.9;   // non-wall pages in the LAN app
    // Under zoom a 100vh page ends 10 % short of the screen; paint the strip
    // below it with the page's own background colour.
    const pageBg = (root) => {
      for (const el of root.children) {
        const cs = getComputedStyle(el);
        if (cs.position === "fixed" || cs.position === "absolute" || cs.display === "none") continue;
        const c = cs.backgroundColor;
        if (c && c !== "transparent" && c !== "rgba(0, 0, 0, 0)") return c;
      }
      return "";
    };
    const scaleText = () => {
      if (!wall) return;
      const root = document.getElementById("root");
      if (!root) return;
      const nodes = root.querySelectorAll("*");
      for (let i = 0; i < nodes.length; i++) {
        const el = nodes[i];
        if (el.dataset.fs0 === undefined) {
          const own = el.style && el.style.fontSize;   // own inline size only
          if (!own || own.indexOf("var(") !== -1) continue;
          const base = parseFloat(own);
          if (!base) continue;
          el.dataset.fs0 = String(base);
        }
        const base = parseFloat(el.dataset.fs0);
        if (base) el.style.setProperty("font-size", (base * TEXT_SCALE).toFixed(2) + "px", "important");
      }
    };

    const apply = () => {
      if (wall) scaleText();   // shrink text first so the fit measure sees it
      let z = "";
      try {
        if (wall) {
          // 2026-09-13 — FIT the wall to the panel (fill, no black gap). A fixed
          // 0.8/0.9 shrank the 100vh grid and left dead space at the bottom; here
          // we measure and scale down ONLY if the content actually overflows,
          // else zoom 1 = full fill. Works for both 9:16 and 16:9 orientations.
          document.documentElement.style.zoom = "";
          const vw = window.innerWidth, vh = window.innerHeight;
          const root = document.getElementById("root");
          const cw = Math.max(root ? root.scrollWidth : 0, document.documentElement.scrollWidth, vw);
          const ch = Math.max(root ? root.scrollHeight : 0, document.documentElement.scrollHeight, vh);
          let fit = Math.min(vw / (cw || vw), vh / (ch || vh));
          if (!isFinite(fit) || fit <= 0) fit = 1;
          fit = Math.max(0.7, Math.min(1, fit));
          z = fit >= 0.999 ? "" : String(Number(fit.toFixed(3)));
        } else if (lan) {
          z = String(PAGE_ZOOM);
        }
      } catch {}
      try {
        document.documentElement.style.zoom = z;
        // --mes-zinv = 1 / zoom keeps the status-bar offsets (index.html,
        // SlideNav, Refresh button) equal to the real bar under zoom.
        if (z) document.documentElement.style.setProperty("--mes-zinv", String(1 / parseFloat(z)));
        else document.documentElement.style.removeProperty("--mes-zinv");
        // Paint the whole background stack dark on the wall so any sub-pixel gap
        // between the dark tiles blends in (no thin white dashes). Other LAN
        // pages: the page's own colour, and #root stretched to the full screen.
        const root = document.getElementById("root");
        const pageZoomed = !wall && lan;
        const paint = wall ? "#0b1220" : (pageZoomed && root ? pageBg(root) : "");
        document.documentElement.style.background = paint;
        if (document.body) document.body.style.background = paint;
        if (root) {
          root.style.background = paint;
          root.style.minHeight = wall ? "100vh" : (pageZoomed ? `calc(100vh / ${PAGE_ZOOM})` : "");
        }
      } catch {}
    };

    apply();
    // Re-fit after the async charts have laid out (the grid height can settle late).
    const t1 = setTimeout(apply, 900);
    const t2 = setTimeout(apply, 2200);
    // Catch late / newly-mounted wall elements (modals, dropdowns, chart labels).
    const iv = wall ? setInterval(scaleText, 1500) : null;
    window.addEventListener("resize", apply);
    return () => { clearTimeout(t1); clearTimeout(t2); if (iv) clearInterval(iv); window.removeEventListener("resize", apply); };
  }, [pathname, mgmtTick]);
  return null;
}

// LAN panel only: on first load, jump straight to the dashboard mapped to this
// panel's IP (Admin → Production → Panel Displays).  Fires once per session and
// only from the default landing, so the user can still navigate away freely.
function PanelAutoOpen() {
  const { token, user, API } = useAuth();
  const nav = useNavigate();
  const loc = useLocation();
  useEffect(() => {
    if (!user || !token) return;
    let isLan = false; try { isLan = getApkInfo().isLan; } catch {}
    if (!isLan) return;
    try { if (sessionStorage.getItem("mes_panel_autoopened")) return; } catch {}
    if (loc.pathname !== "/" && loc.pathname !== "/dashboard") return;
    (async () => {
      try {
        const r = await fetch(`${API}/api/panel/auto-open`, { headers: { Authorization: `Bearer ${token}` } });
        if (!r.ok) return;
        const j = await r.json();
        try { sessionStorage.setItem("mes_panel_autoopened", "1"); } catch {}
        if (j && j.path && j.path !== loc.pathname) nav(j.path, { replace: true });
      } catch {}
    })();
  }, [user, token, loc.pathname]);   // eslint-disable-line
  return null;
}

// LAN panel auto-LOGIN: if this panel's IP is mapped with an auto-login user
// (Admin → Panel Displays), the server mints a token for that display account
// keyed by the panel IP, so the wall signs in and opens its dashboard with NO
// manual password — and re-recovers automatically after an API restart (which
// invalidates the persisted session). No password is stored or sent.
function PanelAutoLogin() {
  const { token, user, loading, loginWithToken, API } = useAuth();
  const nav = useNavigate();
  const loc = useLocation();
  useEffect(() => {
    if (loading || token || user) return;          // wait for boot; skip if signed in
    let isLan = false; try { isLan = getApkInfo().isLan; } catch {}
    if (!isLan) return;
    if (loc.pathname !== "/" && loc.pathname !== "/login") return;
    try { if (sessionStorage.getItem("mes_panel_autologin_tried")) return; } catch {}
    try { sessionStorage.setItem("mes_panel_autologin_tried", "1"); } catch {}
    (async () => {
      try {
        const r = await fetch(`${API}/api/panel/auto-login`);
        if (!r.ok) return;
        const j = await r.json();
        if (j && j.token) {
          const ok = await loginWithToken(j.token);
          if (ok) nav(j.path || "/dashboard", { replace: true });
        }
      } catch {}
    })();
  }, [loading, token, user, loc.pathname]);   // eslint-disable-line
  return null;
}

// LAN panel (65") only: a small always-on Refresh button. The app is a
// WebView (no browser reload), so if the panel ever loses the LAN link and the
// live data freezes, there was no way to force a reload — this gives one.
// 2026-11-03 — pages with a header show it inside the header (LanRefreshSlot,
// components/LanRefresh.jsx); this fixed corner copy is only for pages with no
// slot (the TV walls: below the status bar, in line with their first row).
function LanRefreshButton() {
  const slots = useLanRefreshSlots();
  const { isLan } = getApkInfo();
  if (!isLan || slots > 0) return null;
  return (
    <LanRefreshBtn style={{
      position: "fixed", right: 14, top: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 14px)",
      zIndex: 2147483000,
    }} />
  );
}

// LAN panel (65") only: a watchdog that auto-reloads the kiosk if live data
// freezes. It reloads ONLY when the app had been working (a server response
// arrived at least once) and then went silent for 2 min — so a genuinely
// unreachable server (cold start, never connected) never triggers a reload
// loop. Handles occasional factory-WiFi blips on an unattended screen.
function LanWatchdog() {
  const { isLan } = getApkInfo();
  useEffect(() => {
    if (!isLan) return;
    const STALE_MS = 120000;
    // 2026-12-07 — (1) "stale" now means the page IS asking the server and getting nothing back for 2 min; a page
    // that simply makes no calls (an operator filling a form) used to count as frozen and was reloaded, wiping the
    // typing.  (2) it reloads only once the server answers again (a reload against a dead server only shows an
    // error page), (3) through safeReload: never over unsaved work, no blink (utils/safeReload.js).
    const iv = setInterval(() => {
      try {
        const last = window.__mesLastApiOk, tried = window.__mesLastApiTry || 0;
        const t = Date.now();
        if (last && (t - last) > STALE_MS && tried > last && (t - tried) < 60000 && !hasUnsavedWork()) {
          fetch(`/?_v=${t}`, { cache: "no-store" })
            .then((r) => { if (r.ok) safeReload(); })
            .catch(() => {});
        }
      } catch {}
    }, 30000);
    return () => clearInterval(iv);
  }, [isLan]);
  return null;
}

// 2026-09-16 — Landing pages, in the order we'd rather drop a user on.  Once an
// admin grants ANY page to a user that grant list becomes their COMPLETE
// allowlist (see canAccess), so a restricted account often has NO dashboard
// access — and the old "denied → go to /dashboard" rule then bounced
// /dashboard back to /dashboard forever and the screen stayed BLANK (operator:
// "ss wali id pe blank screen"). Landing on the first page the user CAN open
// fixes it for every restricted account, not just that one.
const LANDING_PAGES = [
  ["dashboard",            "/dashboard"],
  ["maintenance-poka-yoke","/maintenance-poka-yoke"],   // was maintenance-dashboard (removed 16-Nov-2026)
  ["historical",           "/historical"],
  ["shift-compile",        "/shift-compile"],
  ["prod-breakdown-slip",  "/prod-breakdown-slip"],
  ["comments-history",     "/comments-history"],
  ["shift-allocation",     "/shift-allocation"],
  ["anything-wrong",       "/anything-wrong"],
  ["my-escalations",       "/my-escalations"],
  ["operators",            "/operators"],
];
function useFirstAllowedPath() {
  // 2026-12-22: canAccessBase — the Old Breakdown Slip tab (open to every login) never makes Historical a home page
  const { canAccess, canAccessBase } = useAuth();
  const can = canAccessBase || canAccess;
  for (const [key, path] of LANDING_PAGES) {
    try { if (can(key)) return path; } catch { /* ignore */ }
  }
  return null;               // nothing at all → caller shows a message, never loops
}

// 2026-11-29 — idle screens go back to the page set in Admin → Idle Page Redirect.
// "Home page" there means each login's first allowed page, worked out here.
function IdleRedirectHost() {
  const home = useFirstAllowedPath();
  return <IdleRedirect homePath={home} />;
}

function NoAccessScreen() {
  const { user, logout } = useAuth();
  return (
    <div style={{ height: "100vh", display: "flex", alignItems: "center",
                  justifyContent: "center", background: "#f8fafc", padding: 24 }}>
      <div style={{ textAlign: "center", maxWidth: 460 }}>
        <div style={{ fontSize: 40, marginBottom: 10 }}>🔒</div>
        <div style={{ fontSize: 18, fontWeight: 800, color: "#0f172a" }}>No pages assigned</div>
        <div style={{ fontSize: 13.5, color: "#64748b", marginTop: 8, lineHeight: 1.6 }}>
          Your account{user?.username ? ` (${user.username})` : ""} does not have access to any
          page yet. Ask an administrator to grant access in
          <b> Admin → Users → Access</b>.
        </div>
        <button onClick={() => { try { logout && logout(); } catch {} }}
                style={{ marginTop: 18, background: "#1e40af", color: "#fff", border: "none",
                         borderRadius: 8, padding: "9px 20px", fontSize: 13,
                         fontWeight: 700, cursor: "pointer" }}>
          Sign out
        </button>
      </div>
    </div>
  );
}

function Protected({ children, requiredAccess, bare = false }) {
  const { token, loading, canAccess } = useAuth();
  const location = useLocation();
  const firstAllowed = useFirstAllowedPath();

  if (loading) return (
    <div style={{
      height: "100vh", display: "flex", alignItems: "center", justifyContent: "center",
      background: "#f8fafc", color: "#64748b", fontSize: 14,
    }}>
      <div style={{ textAlign: "center" }}>
        <div className="spinner" style={{
          width: 32, height: 32, borderRadius: "50%",
          border: "3px solid #e2e8f0", borderTopColor: "#1e40af",
          animation: "spin 0.6s linear infinite",
          margin: "0 auto 12px",
        }} />
        Loading…
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg) } }`}</style>
    </div>
  );

  if (!token) return <Navigate to="/login" state={{ from: location }} replace />;

  if (requiredAccess && !canAccess(requiredAccess)) {
    // Send them to the first page they CAN open. Never redirect to the path we
    // are already on — that is what produced the blank-screen redirect loop.
    if (!firstAllowed) return <NoAccessScreen />;
    if (firstAllowed === location.pathname) return <NoAccessScreen />;
    return <Navigate to={firstAllowed} replace />;
  }

  return bare ? children : <Layout>{children}</Layout>;
}

// ─── Root redirect ──────────────────────────────────────────────────────────
// Every authenticated user lands on /dashboard.  The Dashboard route
// itself is a switch (DashboardForUser) — Maintenance department users
// see the Production Dashboard too (MaintenanceDashboard removed 16-Nov-2026) — the regular
// Production Dashboard.  The "Maintenance Panel" (read-only PY) is
// reachable from the slide-nav, not as the default landing page.
function RootRedirect() {
  const { token, loading } = useAuth();
  const firstAllowed = useFirstAllowedPath();
  if (loading) return null;
  if (!token) return <Navigate to="/login" replace />;
  // Restricted accounts may have no dashboard grant — land them on their first
  // allowed page instead of a route that will just bounce them back.
  if (!firstAllowed) return <NoAccessScreen />;
  return <Navigate to={firstAllowed} replace />;
}

// 2026-10-09 — operator: "assistant har page pe hona chahiye".  ONE instance
// here, on every signed-in page, instead of one per page (19 pages had their
// own and the rest had none).  It reads the route itself to offer that page's
// questions; the TV wall dashboards and /login are left out (see AIAssistant).
function GlobalAssistant() {
  const { token, user } = useAuth();
  if (!token || !user) return null;
  return <Suspense fallback={null}><AIAssistant global /></Suspense>;
}

// 2026-12-13 (operator): "ng qty … fill nahi karta hai toh next day CIN popup ke sath usko remind kara de …
// monitoring day complete hone ke baad again popup se remind kara user ko quality ko send karne ke liye" —
// the CIN reminder pop-up, only on the Supervisor, Management and Control Board pages (operator's choice) and
// only for production logins (the server answers the others with no reminders too).  The pages themselves
// are not changed; the pop-up's code loads only there.
const CIN_REMIND_ROLES = new Set(["operator", "leader", "shift_incharge", "section_incharge", "production_incharge", "production"]);
function cinRemindScope(pathname) {
  const p = String(pathname || "");
  if (/^\/control-board\/?$/.test(p)) return { all: true };
  let m = p.match(/^\/([^/]+)\/(SUPERVISOR|MANAGEMENT)\/?$/);
  if (m) return { ref: decodeURIComponent(m[1]) };
  m = p.match(/^\/(?:wallboard\/left|fullscreen|ywd-fullscreen)\/([^/]+)\/?$/);
  if (m) return { ref: decodeURIComponent(m[1]) };
  return null;
}
function CinReminderHost() {
  const { token, user } = useAuth();
  const { pathname } = useLocation();
  const scope = cinRemindScope(pathname);
  if (!token || !user || !scope || !CIN_REMIND_ROLES.has(user.role)) return null;
  return <Suspense fallback={null}><CinReminder scope={scope} /></Suspense>;
}

// 2026-12-23 (operator: "reminder ata rahe control board and supervisor page pe jaise cin ka aata hai") — the OITS
// open-issue reminder, on the Control Board (every line of the login) and the Supervisor page (its line) only, for the
// same logins as the CIN reminder.  The pages themselves are not changed.
function oitsRemindScope(pathname) {
  const p = String(pathname || "");
  if (/^\/control-board\/?$/.test(p)) return { all: true };
  const m = p.match(/^\/([^/]+)\/SUPERVISOR\/?$/);
  return m ? { ref: decodeURIComponent(m[1]) } : null;
}
function OitsReminderHost() {
  const { token, user } = useAuth();
  const { pathname } = useLocation();
  const scope = oitsRemindScope(pathname);
  if (!token || !user || !scope || !CIN_REMIND_ROLES.has(user.role)) return null;
  return <Suspense fallback={null}><OitsReminder scope={scope} /></Suspense>;
}

// ─── App ────────────────────────────────────────────────────────────────────
function AppRoutes() {
  return (
    <>
    {/* Records page-open time for the Waiting Time page.  Sits beside <Routes>
        (not inside it — Routes only accepts Route children) and renders null. */}
    <PageTiming />
    <NotifyPoller />
    <ThemeRoute />
    <PanelZoom />
    <PanelAutoLogin />
    <PanelAutoOpen />
    <LanRefreshButton />
    <LanWatchdog />
    <IdleRedirectHost />
    <UpdateBanner />
    <GlobalAssistant />
    <CinReminderHost />
    <OitsReminderHost />
    <Suspense fallback={
      <div className="mes-theme-keep" style={{ position: "fixed", inset: 0, background: "#0f172a", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 9998 }}>
        <div style={{ width: 44, height: 44, borderRadius: "50%", border: "4px solid rgba(255,255,255,.2)", borderTopColor: "#3b82f6", animation: "mesBootSpin .9s linear infinite" }} />
      </div>
    }>
    <Routes>
      {/* Public */}
      <Route path="/login" element={<Login />} />

      {/* Root → smart redirect */}
      <Route path="/" element={<RootRedirect />} />

      {/* All roles — content varies by user (see DashboardForUser) */}
      <Route path="/dashboard" element={
        <Protected requiredAccess="dashboard"><DashboardForUser /></Protected>
      } />

      {/* Fullscreen + Submachine views — also require auth.
          Earlier these were unprotected so a freshly-opened browser
          tab could hit the URL and bombard the backend with 401s.
          Now they redirect to /login if no session token exists. */}
      <Route path="/fullscreen/:lineId" element={
        <Protected bare><Fullscreen /></Protected>
      } />
      {/* 2026-07-16 — model-aware fullscreen (UI-only, YWD-SS): plan/estimation
          follow the operator-selected model (INR vs OTR different CT). */}
      <Route path="/ywd-fullscreen/:lineId" element={
        <Protected bare><FullscreenYWD /></Protected>
      } />
      <Route path="/submachine-fullscreen/:subId" element={
        <Protected bare><SubmachineFullscreen /></Protected>
      } />

      {/* 65" shop-floor wall TV — multi-machine CT (left dashboard).
          RIGHT (summary) was folded into Fullscreen.jsx as the CT
          Distribution toggle, so the standalone page was deleted. */}
      <Route path="/wallboard/left/:lineId" element={
        <Protected bare><WallboardLeft /></Protected>
      } />

      {/* 2026-08-11 — SHORT, READABLE URLs for the two shop-floor screens:
              /Y17-SS/SUPERVISOR   and   /Y17-SS/MANAGEMENT
          The line name comes straight from the URL, so the address bar says
          which line AND which screen — the long /wallboard/left/<id> form was
          unreadable on a TV or in a shared link.

          Safe next to the fixed routes above and below: the second segment is
          a LITERAL, so "/admin/production" can never match "/:lineId/SUPERVISOR"
          — React Router ranks a static segment above a dynamic one.  The old
          paths are deliberately kept so every existing wall display, bookmark
          and numeric link keeps working untouched. */}
      <Route path="/:lineId/SUPERVISOR" element={
        <Protected bare><WallboardLeft /></Protected>
      } />
      <Route path="/:lineId/MANAGEMENT" element={
        <Protected bare><ManagementView /></Protected>
      } />

      {/* Production + Admin */}
      <Route path="/historical" element={
        <Protected requiredAccess="historical"><Historical /></Protected>
      } />
      {/* 2026-12-11 — Load Capacity: the parts each line's lost time could have made (capacity improvement) */}
      <Route path="/load-capacity" element={
        <Protected requiredAccess="load-capacity"><LoadCapacity /></Protected>
      } />
      {/* 2026-09-07 — PEFF hourly-production check-sheet, hosted in an iframe. */}
      <Route path="/peff-sheet" element={
        <Protected requiredAccess="peff-sheet"><PeffSheet /></Protected>
      } />
      {/* 2026-08-11 — admin-only wait-time telemetry (page + video open times) */}
      <Route path="/waiting-time" element={
        <Protected requiredAccess="waiting-time"><WaitingTime /></Protected>
      } />
      <Route path="/audit" element={
        <Protected requiredAccess="audit"><Audit /></Protected>
      } />

      {/* 2026-08-24 — /import page removed; export moved to Historical → Hourly Report. */}
      <Route path="/settings" element={
      <Protected requiredAccess="settings"><Settings /></Protected>
      } />

      {/* Per-department config panels.  Each is its own page; the slide
          nav routes directly here.  Access is gated by canAccess() —
          admin/plant_head get full write; production user / dept users
          get read-only (handled inside the panel via the readOnly prop
          which is derived from !isAdmin in each wrapper). */}
      <Route path="/admin/production" element={
        <Protected requiredAccess="admin-production"><ProductionAdminPanel /></Protected>
      } />
      <Route path="/admin/maintenance" element={
        <Protected requiredAccess="admin-maintenance"><MaintenanceAdminPanel /></Protected>
      } />
      <Route path="/admin/quality" element={
        <Protected requiredAccess="admin-quality"><QualityAdminPanel /></Protected>
      } />
      {/* /admin = Admin Core (System Map / Departments / Users) — strictly
          admin-only.  Department or production users hitting this URL
          get bounced to their own dashboard. */}
      <Route path="/admin" element={
        <Protected requiredAccess="admin"><AdminPanel /></Protected>
      } />
      <Route path="/admin/*" element={
        <Protected requiredAccess="admin"><AdminPanel /></Protected>
      } />

      {/* Network Panel — dedicated switch-network monitor (admin-only). */}
      <Route path="/network" element={
        <Protected requiredAccess="admin"><NetworkPanel standalone /></Protected>
      } />
        <Route path="/logs" element={<Protected requiredAccess="logs"><LogViewer /></Protected>} />
        <Route path="/db-structure" element={<Protected requiredAccess="db-structure"><DbStructure /></Protected>} />
        <Route path="/machine-map" element={<Protected requiredAccess="machine-map"><MachineMap /></Protected>} />
        {/* 2026-10-09 — CMS web app inside the MES, admin role only */}
        <Route path="/cms-portal" element={<Protected requiredAccess="cms-portal"><CmsPortal /></Protected>} />
        <Route path="/video-coverage" element={<Protected requiredAccess="video-coverage"><VideoCoverage /></Protected>} />
        <Route path="/meeting-videos" element={<Protected requiredAccess="meeting-videos"><MeetingVideos /></Protected>} />
        <Route path="/py-bypass" element={<Protected requiredAccess="py-bypass"><PyBypass /></Protected>} />
        {/* 2026-09-27 — faults recorded from the bits assigned in Fault Config */}
        <Route path="/fault-history" element={<Protected requiredAccess="fault-history"><FaultHistory /></Protected>} />

      {/* Department user — landing page for their assigned dept.
          Admin can also reach this URL — DepartmentPanel renders the
          Maintenance read-only Poka Yoke view for them. */}
      <Route path="/department-panel" element={
        <Protected requiredAccess="department-panel"><DepartmentPanel /></Protected>
      } />

      {/* Admin direct entry to the Maintenance Dashboard (the /dashboard
          route is role-aware and shows the Production Dashboard for admin —
          this gives them a separate slide-nav entry to view ANDON / history
          / stats for the Maintenance team). */}
      {/* 16-Nov-2026 — page removed (operator); old links land on the Dashboard */}
      <Route path="/maintenance-dashboard" element={<Navigate to="/dashboard" replace />} />

      {/* Maintenance Historical Data — full slip archive + zone/line/
          machine roll-up of MTTR / MTBF / LTTR.  Reachable by Maintenance
          dept users and admin. */}
      {/* 16-Nov-2026 — page removed (operator); old links land on the Dashboard */}
      <Route path="/maintenance-historical" element={<Navigate to="/dashboard" replace />} />

      {/* Maintenance Daily Log Book — fillable + printable 1:1 replica of
          the paper form (TBDI / MAINT. / F / 008).  Saved per date+shift. */}
      {/* 16-Nov-2026 — page removed (operator); old links land on the Dashboard */}
      <Route path="/maintenance-logbook" element={<Navigate to="/dashboard" replace />} />

      {/* Preventive Maintenance check sheets — zone → machine → fill sheet,
          dashboard, admin point editing.  DB-backed (/api/pm/*). */}
      {/* 16-Nov-2026 — page removed (operator); old links land on the Dashboard */}
      <Route path="/maintenance-pm" element={<Navigate to="/dashboard" replace />} />

      {/* Maintenance CAPA — auto-detected threshold breaches + 8D-style
          Corrective / Preventive Action filings. */}
      {/* 16-Nov-2026 — page removed (operator); old links land on the Dashboard */}
      <Route path="/maintenance-capa" element={<Navigate to="/dashboard" replace />} />

      {/* Maintenance Deviations — standalone page for the Maintenance dept
          to RAISE deviation requests + track their status (PENDING_QA →
          APPROVED / REJECTED / EXTENDED / CLOSED).  The submitted form
          lands on Quality's queue (/quality-deviations) where QA Head
          approves, rejects, or extends it.  The Quality Dashboard
          (/quality-dashboard) also fires a toast on new requests. */}
      {/* 16-Nov-2026 — page removed (operator); old links land on the Dashboard */}
      <Route path="/maintenance-deviations" element={<Navigate to="/dashboard" replace />} />

      {/* Process Graphs — per-machine bar charts (actual vs target)
          for each configured process.  Reachable by everyone who can
          see the dashboard. */}
      <Route path="/process-graphs" element={
        <Protected requiredAccess="process-graphs"><ProcessGraphs /></Protected>
      } />

      {/* Shift Allocation — Section Incharge has predefined per-process
          skill requirements + slots.  Operators punch via the badge widget
          on the Dashboard.  Within the per-line deadline window, the Shift
          Supervisor opens this page and allocates the punched-in pool to
          the process slots.  Skill mismatches fire instant emails to
          Quality + Section Incharge.  Unallocated slots after the deadline
          fire a popup banner on Quality + Section Incharge dashboards. */}
      <Route path="/shift-allocation" element={
        <Protected requiredAccess="shift-allocation"><ShiftAllocation /></Protected>
      } />
      <Route path="/andon-history" element={
        <Protected requiredAccess="andon-history"><AndonHistory /></Protected>
      } />
      <Route path="/line-rejection" element={
        <Protected requiredAccess="line-rejection"><LineRejection /></Protected>
      } />
      <Route path="/redbin-entry" element={
        <Protected requiredAccess="redbin-entry"><RedBinEntry /></Protected>
      } />
      <Route path="/prod-breakdown-slip" element={
        <Protected requiredAccess="prod-breakdown-slip"><ProdBreakdownSlip /></Protected>
      } />
      <Route path="/shift-compile" element={
        <Protected requiredAccess="shift-compile"><ShiftCompile /></Protected>
      } />
      <Route path="/plant-overview" element={
        <Protected requiredAccess="plant-overview"><PlantOverview /></Protected>
      } />
      <Route path="/sales-cockpit" element={
        <Protected requiredAccess="sales-cockpit"><SalesCockpit /></Protected>
      } />
      <Route path="/swct-live" element={
        <Protected requiredAccess="swct-live"><SwctLive /></Protected>
      } />
      <Route path="/swct-pareto" element={
        <Protected requiredAccess="swct-pareto"><SwctLive view="pareto" /></Protected>
      } />
      <Route path="/operators" element={
        <Protected requiredAccess="operators"><OperatorMaster /></Protected>
      } />
      <Route path="/my-team" element={
        <Protected requiredAccess="my-team"><MyTeam /></Protected>
      } />
      <Route path="/my-escalations" element={
        <Protected requiredAccess="my-escalations"><MyEscalations /></Protected>
      } />
      <Route path="/escalation-admin" element={
        <Protected requiredAccess="escalation-admin"><EscalationAdmin /></Protected>
      } />
      <Route path="/device-registry" element={
        <Protected requiredAccess="device-registry"><DeviceRegistry /></Protected>
      } />

      {/* Store + Dispatch — material master, GRN/issue, FG lots, truck loads */}
      <Route path="/store" element={
        <Protected requiredAccess="store"><StorePage /></Protected>
      } />
      <Route path="/dispatch" element={
        <Protected requiredAccess="dispatch"><DispatchPage /></Protected>
      } />

      {/* Shift Calculator — production planning tool */}
      <Route path="/shift-calculator" element={
        <Protected requiredAccess="shift-calculator"><ShiftCalculator /></Protected>
      } />

      {/* 2026-05-14 — Kanban Dispatch + Heijunka hidden for all users;
          pages still WIP and operator will complete them later.  Both
          SlideNav entries are commented out in components/SlideNav.jsx.
          Routes here are stubbed to /dashboard so any stale URL (admin
          bookmark, deep link) lands somewhere useful instead of a
          blank page or a half-built screen. */}
      <Route path="/kanban" element={<Navigate to="/dashboard" replace />} />

      {/* TPS Anything-Wrong consolidated alert board */}
      <Route path="/anything-wrong" element={
        <Protected requiredAccess="anything-wrong"><AnythingWrongPage /></Protected>
      } />

      <Route path="/heijunka" element={<Navigate to="/dashboard" replace />} />

      {/* TPS 5S daily audit */}
      <Route path="/5s" element={
        <Protected requiredAccess="five-s"><FiveSPage /></Protected>
      } />

      {/* TPS PDCA/A3 problem-solving tracker */}
      <Route path="/pdca" element={
        <Protected requiredAccess="pdca"><PDCAPage /></Protected>
      } />

      {/* 6 Sigma — Ball Guide (Seat Slider) dual-camera clip review + 40-day retention */}
      <Route path="/six-sigma" element={
        <Protected><SixSigmaPage /></Protected>
      } />

      {/* Bin Filling — embeds the standalone BinVision app via the /api/binfilling proxy */}
      <Route path="/bin-filling" element={
        <Protected><BinFillingPage /></Protected>
      } />

      {/* Maintenance Poka Yoke — full technical drill-down (Zone →
          Line → Model → PY table with bit / machine / expected).
          Maintenance team owns the actual fix so they get every
          detail; Quality side stays simple (counts + bypass list). */}
      <Route path="/maintenance-poka-yoke" element={
        <Protected requiredAccess="maintenance-poka-yoke"><MaintenancePokaYoke /></Protected>
      } />
      <Route path="/maintenance-air-flow" element={
        <Protected requiredAccess="maintenance-air-flow"><AirFlow /></Protected>
      } />
      <Route path="/maintenance-predictive" element={
        <Protected requiredAccess="maintenance-predictive"><PredictiveMaintenance /></Protected>
      } />
      {/* 2026-12-12 — robot teach-mode count + biometric teaching person (also Historical Data → Robot Teach Log) */}
      <Route path="/maintenance-robot-teach" element={
        <Protected requiredAccess="maintenance-robot-teach"><RobotTeachPage /></Protected>
      } />

      {/* Quality Dashboard — zone-tile health view.  Each zone tile rolls
          up its lines' PY pass/fail; click to expand and see lines with
          hover tooltips of every PY's bypass status.  Toast pops up on
          a fresh deviation request. */}
      <Route path="/quality-dashboard" element={
        <Protected requiredAccess="quality-dashboard"><QualityDashboard /></Protected>
      } />

      {/* Quality Deviation — Maintenance-raised deviation approvals +
          4M Change Notes.  Reachable from the dashboard's pending
          banner / deviation toast as well as the slide-nav. */}
      <Route path="/quality-deviations" element={
        <Protected requiredAccess="quality-deviations"><QualityDeviations /></Protected>
      } />

      {/* 2026-08-19 — Semi-Auto ↔ Final Inspection quality trace (SEAT SLIDER):
          continuous OK/NG history for both stations, filterable + Excel export.
          Shares the quality-dashboard permission so the QA roles that already
          see quality data get it without a new access key to hand out. */}
      <Route path="/sa-fi-history" element={
        <Protected requiredAccess="quality-dashboard"><SaFiQualityHistory /></Protected>
      } />

      {/* 2026-10-07 — Red Bin Lock: parts locked in the Red Bin portal are
          rejected at Final; locked list, restrictions, per-line bit master. */}
      <Route path="/redbin-lock" element={
        <Protected requiredAccess="quality-dashboard"><RedBinLock /></Protected>
      } />

      {/* 2026-12-04 — Final Reject Bits: Seat Slider Final Load Cell NG (L230) and Red Bin
          lock (L240) bits — ON now, holds and the Final's result, switch on/off / change bit. */}
      <Route path="/final-reject-bits" element={
        <Protected requiredAccess="final-reject-bits"><FinalRejectBits /></Protected>
      } />

      {/* 2026-12-04 — Part Status: one part code -> OK / Semi-Auto (load cell) NG / Red Bin locked,
          and what the Final did.  Own page key so it can be granted to any login. */}
      <Route path="/part-status" element={
        <Protected requiredAccess="part-status"><PartStatus /></Protected>
      } />

      {/* 2026-06-18 — Weld Monitor (Quality): live robot weld current/voltage. */}
      <Route path="/weld-monitor" element={
        <Protected requiredAccess="quality-dashboard"><WeldMonitor /></Protected>
      } />

      {/* 2026-05-27 — Comments History (combined cycle comments +
          NG process remarks).
          2026-08-08 — now gated on the "comments-history" page key, the same
          key SlideNav already filters the nav item on.  Without this the URL
          stayed open to every logged-in user, so setting "No Access" in Page
          Permissions had no effect — the toggle would have lied. */}
      <Route path="/comments-history" element={
        <Protected requiredAccess="comments-history"><CommentsHistory /></Protected>
      } />

      {/* 2026-11-04 — Control Board: the line-side board documents (UI demo). */}
      <Route path="/control-board" element={
        <Protected requiredAccess="control-board"><ControlBoard /></Protected>
      } />
      {/* 2026-11-07 — Control Board View (operator's "Rev. Control Board View"
          sheet): one line's live dashboard merged with its board documents.
          Pilot on YNC-SS (the default when the URL names no line). */}
      <Route path="/control-board-view" element={
        <Protected bare requiredAccess="control-board-view"><ControlBoardView /></Protected>
      } />
      <Route path="/control-board-view/:lineId" element={
        <Protected bare requiredAccess="control-board-view"><ControlBoardView /></Protected>
      } />
      {/* 2026-12-23 (operator) — Thin Rec: the Control Board View layout for the Thin Recliner line,
          without the Final CT graph and the TAKT Balance Chart, plus 8 station tiles.  Same permission. */}
      <Route path="/thin-rec" element={
        <Protected bare requiredAccess="control-board-view"><ThinRecView /></Protected>
      } />
      {/* 21-Nov-2026 — Control Board View 2 removed (operator); old links open View 1 */}
      <Route path="/control-board-view-2" element={<CbView2Removed />} />
      <Route path="/control-board-view-2/:lineId" element={<CbView2Removed />} />
      {/* 2026-11-14 — Change Information Note (operator's CIN format, main menu) */}
      <Route path="/change-info-note" element={
        <Protected requiredAccess="change-info-note"><ChangeInfoNote /></Protected>
      } />
      <Route path="/awaiting-approval" element={
        <Protected requiredAccess="awaiting-approval"><AwaitingApproval /></Protected>
      } />
      <Route path="/manpower-data" element={
        <Protected requiredAccess="manpower-data"><ManpowerData /></Protected>
      } />
      <Route path="/hrms-attendance" element={
        <Protected requiredAccess="hrms-attendance"><HrmsAttendance /></Protected>
      } />

      {/* Catch-all */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </Suspense>
    </>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </AuthProvider>
  );
}

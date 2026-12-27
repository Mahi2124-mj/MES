import { useState, useEffect, useRef } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { versionStatus } from "../api/appVersion";
import ThemePopup from "./ThemePopup";
import { THEME_CHOICES, useThemeChoice } from "../utils/theme";
import { setPlant } from "../utils/plant";
import { hasUnsavedWork } from "../utils/safeReload";

// 2026-11-27 (operator): "theme ka button setting se bahar nikal kar main menu me inbox ke neeche rakh
// de aur uspar tap karne par popup khule jisme teeno button ho".  Every role sees it; it sits right
// under Inbox (or at the end of the first section when there is no Inbox) and opens ThemePopup.
const THEME_ITEM = { key: "theme", label: "Theme", icon: "🌓", action: "theme" };

// Static nav structure.  The Department Panel item is injected
// dynamically below because its label depends on the logged-in
// department user's department name.
// Static nav structure.  The "Department" / "Maintenance" sections are
// injected dynamically below depending on the logged-in user's role.
//
// "Production" gathers the Production-side flow: live dashboard + the
// historical record browser + bulk Excel import/export.  The old
// "Overview" + "Data" sections were merged into this single Production
// section so the slide-nav reads as a clean role-grouped list.
export const NAV_ITEMS = [
  {
    section: "Production",
    items: [
      { key: "dashboard",        label: "Dashboard",        icon: "/dashboard-icon.png",     iconImg: true, path: "/dashboard" },
      { key: "historical",       label: "Historical Data",  icon: "/historical-icon.png",    iconImg: true, path: "/historical" },
      // 2026-12-11 — Load Capacity: lost time -> extra parts per zone / line
      { key: "load-capacity",    label: "Load Capacity",    icon: "📈",                      path: "/load-capacity" },
      { key: "peff-sheet",       label: "Hourly Sheet",     icon: "📄",                      path: "/peff-sheet" },
      { key: "process-graphs",   label: "Process Graphs",   icon: "📊",                      path: "/process-graphs" },
      { key: "shift-allocation", label: "Shift Allocation", icon: "👥",                      path: "/shift-allocation" },
      { key: "shift-compile",    label: "Shift Compile",    icon: "🗂",                       path: "/shift-compile" },
      { key: "plant-overview",   label: "Plant Overview",   icon: "🏭",                      path: "/plant-overview" },
      // 2026-12-02 — the Sales Cockpit (sales forecast, FN plans, capacity, manpower)
      { key: "sales-cockpit",    label: "Sales Cockpit",    icon: "💹",                      path: "/sales-cockpit" },
      // 2026-12-02 — SWCT Live: YNC-SS Seat Track, every cycle element by element (camera + PLC)
      { key: "swct-live",        label: "SWCT Live (YNC)",  icon: "⏱",                       path: "/swct-live" },
      // 2026-12-02 — SWCT Pareto: which element loses the most time against SWCT (YNC-SS Seat Track)
      { key: "swct-pareto",      label: "SWCT Pareto (YNC)", icon: "📊",                      path: "/swct-pareto" },
      { key: "shift-calculator", label: "Shift Calculator", icon: "🧮",                      path: "/shift-calculator" },
      { key: "operators",        label: "Employee Master",  icon: "🪪",                      path: "/operators" },
      // 2026-11-14 — every employee (staff / FTE / contract) in one editable list
      { key: "manpower-data",    label: "Manpower Data",    icon: "📋",                      path: "/manpower-data" },
      // 2026-12-03 — HRMS Attendance: In / Out and status from the HRMS API, and who the API does not send
      { key: "hrms-attendance",  label: "HRMS Attendance",  icon: "🕘",                      path: "/hrms-attendance" },
      // 2026-05-14 — Kanban Dispatch + Heijunka Schedule hidden for all
      // users; pages still WIP, will re-enable after the operator flow
      // is finalised.  Routes also disabled in App.jsx so URL access
      // doesn't bypass this.
      // { key: "kanban",           label: "Kanban Dispatch",  icon: "🎴",                      path: "/kanban" },
      { key: "anything-wrong",   label: "Anything Wrong?",  icon: "🚨",                      path: "/anything-wrong" },
      // { key: "heijunka",         label: "Heijunka Schedule",icon: "🌊",                      path: "/heijunka" },
      { key: "five-s",           label: "5S Audit",         icon: "✨",                      path: "/5s" },
      { key: "pdca",             label: "PDCA / A3",        icon: "📈",                      path: "/pdca" },
      { key: "six-sigma",        label: "6 Sigma",          icon: "🎯",                      path: "/six-sigma" },
      { key: "bin-filling",      label: "Bin Filling",      icon: "🪣",                      path: "/bin-filling" },
      // 2026-08-08 — Comments History lives in the BASE list now.  It used to
      // exist only inside the admin block and the quality-department block, so
      // granting "comments-history" to any other role (e.g. a production user)
      // saved the permission but the link was never built for them — the
      // toggle looked broken.  Every item here is still filtered through
      // canAccess(item.key) below, so only users who actually hold the
      // permission see it.
      { key: "comments-history", label: "Comments History", icon: "💬",                      path: "/comments-history" },
      //  2026-12-04 — Part Status (part code -> OK / load cell NG / Red Bin locked).  In the base list
      //  so a grant works for any role; admins see it in their Quality section instead.
      { key: "part-status",      label: "Part Status",      icon: "🔎",                      path: "/part-status" },
      { key: "andon-history",    label: "Andon History",    icon: "🚦",                      path: "/andon-history" },
      //  2026-09-27 — operator: Fault History belongs to PRODUCTION, not Admin.
      { key: "fault-history",    label: "Fault History",    icon: "⚠",                       path: "/fault-history" },
      //  2026-11-12 — Line Rejection moved off the menu into Control Board →
      //  Back side (operator); /line-rejection itself still works.
      //  2026-12-16 — Red Bin Entry: the Red Bin portal's Rejection Entry form, saved into Red Bin.
      { key: "redbin-entry",     label: "Red Bin Entry",    icon: "🟥",                      path: "/redbin-entry" },
      { key: "prod-breakdown-slip", label: "Breakdown Slip", icon: "🧯",                   path: "/prod-breakdown-slip" },
      { key: "control-board",    label: "Control Board",    icon: "🗒",                       path: "/control-board" },
      { key: "control-board-view", label: "Control Board View", icon: "🖥",                   path: "/control-board-view" },
      // 2026-12-23 (operator) — Thin Rec management dashboard; shown to whoever may open Control Board View
      { key: "thin-rec", perm: "control-board-view", label: "Thin Rec", icon: "🖥",          path: "/thin-rec" },
      // 2026-11-14 — the operator's Change Information Note format (entries not saved)
      { key: "change-info-note", label: "CIN & OJT", icon: "📝",               path: "/change-info-note" },
      // 2026-11-23 — Hourly Sheets waiting for the shift in-charge's approval (zone-wise)
      { key: "awaiting-approval", label: "Awaiting Approval", icon: "✅",                    path: "/awaiting-approval" },
      // 2026-11-13 — cycle videos a supervisor saved for the line meeting (10 days)
      { key: "meeting-videos",   label: "Local Meeting Video", icon: "🎬",                    path: "/meeting-videos" },
      { key: "my-escalations",   label: "Inbox",            icon: "🔔",                      path: "/my-escalations" },
      { key: "my-team",          label: "My Team",          icon: "👤",                      path: "/my-team" },
      // 2026-08-24 — standalone Import/Export page removed; the EXPORT moved
      // into Historical → Hourly Report tab (import dropped).
    ],
  },
  {
    section: "Store / Dispatch",
    items: [
      { key: "store",    label: "Store",    icon: "📦", path: "/store" },
      { key: "dispatch", label: "Dispatch", icon: "🚚", path: "/dispatch" },
    ],
  },
  {
    section: "System",
    items: [
      { key: "audit",    label: "Audit Log", icon: "/audit-icon.png",    iconImg: true, path: "/audit" },
      { key: "waiting-time", label: "Waiting Time", icon: "⏱", path: "/waiting-time" },
      { key: "escalation-admin", label: "Escalation Setup", icon: "🧭", path: "/escalation-admin" },
      { key: "settings", label: "Settings",  icon: "/settings-icon.png", iconImg: true, path: "/settings" },
    ],
  },
  {
    section: "Admin",
    adminOnly: true,
    items: [
      // Each panel is its own dedicated route — the user picks which
      // department's config they want from the slide nav up front
      // instead of navigating into AdminPanel and then choosing a
      // section tab.  Same colour cues as the per-department dashboards
      // (green Production / red Maintenance / yellow Quality / blue Admin).
      { key: "admin-production",  label: "Production Panel",  icon: "🏭", path: "/admin/production"  },
      { key: "admin-maintenance", label: "Maintenance Panel", icon: "🛠", path: "/admin/maintenance" },
      { key: "admin-quality",     label: "Quality Panel",     icon: "✓", path: "/admin/quality"     },
      { key: "admin",             label: "Admin Panel",       icon: "/admin-icon.png", iconImg: true, path: "/admin" },
      { key: "network",           label: "Network Panel",     icon: "🖧", path: "/network" },
      { key: "logs",              label: "Log Viewer",        icon: "📜", path: "/logs" },
      { key: "db-structure",      label: "DB Structure",      icon: "🗄", path: "/db-structure" },
      { key: "machine-map",       label: "Machine Map",       icon: "🗺", path: "/machine-map" },
      { key: "cms-portal",        label: "CMS (Cameras)",     icon: "🎥", path: "/cms-portal" },
      { key: "video-coverage",    label: "Video Coverage",    icon: "🎞", path: "/video-coverage" },
      { key: "py-bypass",         label: "PY Bypass",         icon: "🛡", path: "/py-bypass" },
      { key: "device-registry",   label: "Device Registry",   icon: "📟", path: "/device-registry" },
      // Opens the static /download.html (APK + QR + install steps) in a new
      // tab. `external` items bypass canAccess and use window.open instead of
      // the React router, since /download.html is a served file, not a route.
      { key: "install-app",       label: "Install App",       icon: "📱", external: true, url: "/download.html" },
    ],
  },
];

// the menu with Theme right under Inbox (or at the end of the first section without an Inbox)
function withTheme(groups) {
  const out = groups.map(g => ({ ...g, items: [...g.items] }));
  const g = out.find(x => x.items.some(i => i.key === "my-escalations")) || out[0];
  if (!g) return out;
  const at = g.items.findIndex(i => i.key === "my-escalations");
  g.items.splice(at >= 0 ? at + 1 : g.items.length, 0, THEME_ITEM);
  return out;
}

export default function SlideNav({ hideTrigger = false, raise = false }) {
  const [open, setOpen] = useState(false);
  const { user, token, logout, canAccess, isAdmin, isDepartment, isProduction, theme } = useAuth();
  const [themeOpen, setThemeOpen] = useState(false);
  const [themeNow] = useThemeChoice();
  const [escCount, setEscCount] = useState(0);   // pending escalations at my level (reminder badge)
  const navigate  = useNavigate();
  const location  = useLocation();
  const panelRef  = useRef(null);

  // Build a per-render copy of NAV_ITEMS that injects extra sections
  // depending on the role:
  //
  //   admin / plant_head : a "Maintenance" section is added so the
  //                         admin can jump directly to the Maintenance
  //                         Dashboard / Historical Data / CAPA without
  //                         having to log in as a maintenance user.
  //
  //   department user    : a "{DeptName}" section is added with the
  //                         pages relevant to that department.  For
  //                         maintenance it carries the Panel + Historical
  //                         + CAPA items.
  //
  //   anyone else        : the static NAV_ITEMS as-is.
  const navItems = withTheme((() => {
    if (isAdmin) {
      // Reuse the SAME PNG icons Production uses so the two Dashboard /
      // Historical entries read symmetrically — the role-based theme
      // (red for maintenance dept, blue for admin) handles the visual
      // distinction; the icons themselves stay consistent.
      const adminMaint = {
        section: "Maintenance",
        items: [
          { key: "maintenance-poka-yoke",   label: "Poka Yoke",             icon: "🔍",                   path: "/maintenance-poka-yoke" },
          { key: "maintenance-air-flow",    label: "Air Flow",              icon: "💨",                   path: "/maintenance-air-flow" },
          { key: "maintenance-predictive",  label: "Predictive Maintenance", icon: "📡",                  path: "/maintenance-predictive" },
          { key: "maintenance-robot-teach", label: "Robot Teach Log",        icon: "🤖",                  path: "/maintenance-robot-teach" },
        ],
      };
      const adminQual = {
        section: "Quality",
        items: [
          { key: "quality-dashboard",   label: "Quality Dashboard", icon: "/dashboard-icon.png", iconImg: true, path: "/quality-dashboard" },
          { key: "quality-deviations",  label: "Quality Deviation", icon: "⚠",                   path: "/quality-deviations" },
          { key: "sa-fi-history",       label: "SA / FI History",   icon: "🧾",                  path: "/sa-fi-history" },
          { key: "redbin-lock",         label: "Red Bin Lock",      icon: "🔒",                  path: "/redbin-lock" },
          { key: "final-reject-bits",   label: "Final Reject Bits", icon: "🚦",                  path: "/final-reject-bits" },
          { key: "part-status",         label: "Part Status",       icon: "🔎",                  path: "/part-status" },
          { key: "weld-monitor",        label: "Weld Monitor",      icon: "⚡",                   path: "/weld-monitor" },
          // comments-history moved to the base NAV_ITEMS (see there) so every
          // role can surface it via Page Permissions; admin now picks it up
          // from the Production block instead of a duplicate entry here.
        ],
      };
      const adminProd = { ...NAV_ITEMS[0], items: NAV_ITEMS[0].items.filter((i) => i.key !== "part-status") };
      return [adminProd, adminMaint, adminQual, ...NAV_ITEMS.slice(1)];
    }

    // Production user (role='production', not a department) — gets the
    // standard Production-side pages plus a read-only "Production Panel"
    // entry that opens /admin/production with their green theme.
    if (isProduction) {
      const prodPanel = {
        section: "Production Config",
        items: [
          { key: "admin-production", label: "Production Panel", icon: "🏭", path: "/admin/production" },
        ],
      };
      // Inject the panel link right after the standard Production block
      // so it reads as: Production / Production Config / System.
      return [NAV_ITEMS[0], prodPanel, ...NAV_ITEMS.slice(1)];
    }

    if (!isDepartment || !user?.departmentName) return NAV_ITEMS;
    const slug = (user?.departmentSlug || "").toLowerCase();

    // Standard two-section layout for every department, mirroring the
    // role='production' layout in the screenshot:
    //
    //   <DEPT>          ← work pages (Dashboard, Historical, CAPA…)
    //     Dashboard
    //     <slug-specific work entries>
    //
    //   <DEPT> CONFIG   ← read-only config panel (mirrors AdminPanel)
    //     <Dept> Panel
    //
    //   SYSTEM          ← Settings only (Audit Log is admin-only now)
    //     Settings
    //
    // Production dept users (slug='production') get the static
    // NAV_ITEMS[0] "Production" block instead of a custom work
    // section, since that block already has Dashboard + Historical
    // Data + Import/Export — exactly what they need.
    const slugToAdminPath = {
      maintenance: "/admin/maintenance",
      quality:     "/admin/quality",
      production:  "/admin/production",
    };
    const panelPath = slugToAdminPath[slug] || "/department-panel";
    const panelKey  = slug ? `admin-${slug}` : "department-panel";
    const panelIcon = slug === "production"  ? "🏭"
                    : slug === "maintenance" ? "🛠"
                    : slug === "quality"     ? "✓"
                    : "🛠";

    const isProductionDept = slug === "production";

    // ── Work section ────────────────────────────────────────────
    let workSection;
    if (isProductionDept) {
      // Production dept reuses the static Production block.
      workSection = NAV_ITEMS[0];
    } else {
      const workItems = [{
        key:     "dashboard",
        label:   "Dashboard",
        icon:    "/dashboard-icon.png",
        iconImg: true,
        path:    "/dashboard",
      }];
      if (slug === "maintenance") {
        workItems.push({
          key:    "maintenance-poka-yoke",
          label:  "Poka Yoke",
          icon:   "🔍",
          path:   "/maintenance-poka-yoke",
        });
        workItems.push({
          key:    "maintenance-air-flow",
          label:  "Air Flow",
          icon:   "💨",
          path:   "/maintenance-air-flow",
        });
        workItems.push({
          key:    "maintenance-predictive",
          label:  "Predictive Maintenance",
          icon:   "📡",
          path:   "/maintenance-predictive",
        });
        workItems.push({                       // 2026-12-12
          key:    "maintenance-robot-teach",
          label:  "Robot Teach Log",
          icon:   "🤖",
          path:   "/maintenance-robot-teach",
        });
      }
      if (slug === "quality") {
        // Quality dept user: Dashboard already routes to the new
        // zone-tile QualityDashboard via DashboardForUser. Add a
        // direct entry to the Deviation queue (paperwork side).
        workItems.push({
          key:   "quality-deviations",
          label: "Quality Deviation",
          icon:  "⚠",
          path:  "/quality-deviations",
        });
        // 2026-06-18 — Weld Monitor (live robot weld current/voltage)
        workItems.push({
          key:   "weld-monitor",
          label: "Weld Monitor",
          icon:  "⚡",
          path:  "/weld-monitor",
        });
        // 2026-10-07 — Red Bin Lock (locked parts rejected at Final)
        workItems.push({
          key:   "redbin-lock",
          label: "Red Bin Lock",
          icon:  "🔒",
          path:  "/redbin-lock",
        });
        // 2026-12-04 — Final Reject Bits (SS Final Load Cell NG / Red Bin bits)
        workItems.push({
          key:   "final-reject-bits",
          label: "Final Reject Bits",
          icon:  "🚦",
          path:  "/final-reject-bits",
        });
        // 2026-12-04 — Part Status (part code -> OK / load cell NG / Red Bin locked)
        workItems.push({
          key:   "part-status",
          label: "Part Status",
          icon:  "🔎",
          path:  "/part-status",
        });
        // 2026-11-12 — Line Rejection now opens from Control Board → Back side.
        // 2026-05-27 — Comments History (per-cycle + NG remarks
        // unified audit log).  Quality team's review tool.
        workItems.push({
          key:   "comments-history",
          label: "Comments History",
          icon:  "💬",
          path:  "/comments-history",
        });
        // Shift Allocation — Quality needs read-access to inspect when
        // a manpower alert pops up on their dashboard banner.
        workItems.push({
          key:   "shift-allocation",
          label: "Shift Allocation",
          icon:  "👥",
          path:  "/shift-allocation",
        });
      }
      // Future dept work items go here as the workflow lands.
      workSection = { section: user.departmentName, items: workItems };
    }

    // ── Config section ──────────────────────────────────────────
    const configSection = {
      section: `${user.departmentName} Config`,
      items: [{
        key:    panelKey,
        label:  `${user.departmentName} Panel`,
        icon:   panelIcon,
        path:   panelPath,
      }],
    };

    return [workSection, configSection, ...NAV_ITEMS.slice(1)];
  })());

  // Close on outside click
  useEffect(() => {
    function handler(e) {
      if (open && panelRef.current && !panelRef.current.contains(e.target)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  // Close on Escape
  useEffect(() => {
    function handler(e) { if (e.key === "Escape") setOpen(false); }
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, []);

  // Allow any page to open the menu by dispatching window event
  // "tbdi:open-nav".  Used by the header-logo click on the bare SUPERVISOR /
  // MANAGEMENT per-line views, which render <SlideNav/> without <Layout>.
  useEffect(() => {
    const openNav = () => setOpen(true);
    window.addEventListener("tbdi:open-nav", openNav);
    return () => window.removeEventListener("tbdi:open-nav", openNav);
  }, []);

  // Unread-notification count (badge on the Inbox item). 2026-09-15 — the page
  // is now a notifications inbox, so the badge counts unread inbox items.
  useEffect(() => {
    if (!user || !token || !canAccess("my-escalations")) { setEscCount(0); return; }
    let alive = true;
    const tick = () => {
      fetch("/api/push/inbox", { headers: { Authorization: `Bearer ${token}` } })
        .then(r => r.ok ? r.json() : {})
        .then(d => { if (alive) setEscCount(Number(d && d.unread) || 0); })
        .catch(() => {});
    };
    tick();
    const t = setInterval(tick, 60000);
    return () => { alive = false; clearInterval(t); };
  }, [user, token]);

  const go = (path) => { navigate(path); setOpen(false); };

  const isActive = (path) => {
    // The four /admin/* panels each get their own slide-nav row, so we
    // need *exact* path matches there — otherwise "/admin/production"
    // would also light up the bare "Admin Panel" row (since it
    // startsWith "/admin").
    if (path === "/admin")                   return location.pathname === "/admin";
    if (path === "/admin/production")        return location.pathname === "/admin/production";
    if (path === "/admin/maintenance")       return location.pathname === "/admin/maintenance";
    if (path === "/admin/quality")           return location.pathname === "/admin/quality";
    if (path === "/department-panel")        return location.pathname.startsWith("/department-panel");
    if (path === "/maintenance-poka-yoke")   return location.pathname.startsWith("/maintenance-poka-yoke");
    if (path === "/process-graphs")          return location.pathname.startsWith("/process-graphs");
    if (path === "/quality-dashboard")       return location.pathname.startsWith("/quality-dashboard");
    if (path === "/quality-deviations")      return location.pathname.startsWith("/quality-deviations");
    if (path === "/comments-history")        return location.pathname.startsWith("/comments-history");
    return location.pathname === path;
  };

  // 2026-12-21 — two plants: keep the pick (utils/plant.js) and reload so every page and list loads that plant.
  const switchPlant = (id, el) => {
    if (String(id) === String(user?.plantId || 1)) return;
    try { el && el.blur(); } catch { /* ignore */ }      // the switch itself is not unsaved work
    if (hasUnsavedWork() && !window.confirm("This page may have unsaved changes. Switch plant anyway?")) {
      if (el) el.value = String(user?.plantId || 1);
      return;
    }
    setPlant(id);
    window.location.reload();
  };

  const roleLabel = () => {
   if (!user) return "";
   if (user.role === "admin")      return "Administrator";
   if (user.role === "plant_head") return "Plant Head";
   if (user.role === "department") return user.departmentName
                                            ? `${user.departmentName} Department`
                                            : "Department";
   if (user.role === "production") return "Production User";
   if (user.role === "operator")   return "Operator";
   return user.role;
  };

  return (
    <>
      {/* ── Floating Logo Button ── */}
      <button
        onClick={() => setOpen(o => !o)}
        style={{
          display: (open || hideTrigger) ? "none" : "flex",
          position: "fixed",
          // + var(--cap-sat) so the trigger clears the Android status bar on the
          // installed app (the bar overlays the WebView there); 0 on web.
          top: "calc(13px + var(--cap-sat, 0px) * var(--mes-zinv, 1))",
          left: 30,
          width: 45,
          height: 45,
          borderRadius: "40%",
          border: "none",
          padding: 0,
          cursor: "pointer",
          zIndex: raise ? 2002 : 1000,
          boxShadow: open
            ? `0 0 0 3px ${theme.accent}, 0 8px 32px rgba(0,0,0,0.2)`
            : "0 2px 12px rgba(0,0,0,0.15)",
          transition: "box-shadow 0.2s ease, transform 0.2s ease",
          transform: open ? "scale(1.08)" : "scale(1)",
          overflow: "hidden",
          background: "#ffffff",
        }}
        aria-label="Toggle navigation"
      >
        <img
          src="/logo.jpg"
          alt=""
          style={{ width: "100%", height: "100%", objectFit: "contain" }}
          onError={e => { e.target.style.display = "none"; }}
        />
      </button>

      {/* ── Backdrop ── */}
      {open && (
        <div
          onClick={() => setOpen(false)}
          style={{
            position: "fixed", inset: 0,
            background: "rgba(0,0,0,0.4)",
            backdropFilter: "blur(2px)",
            zIndex: raise ? 2000 : 998,
            animation: "fadeIn 0.15s ease",
          }}
        />
      )}

      {/* ── Slide Panel ── */}
      <div
        ref={panelRef}
        style={{
          position: "fixed",
          top: 0,
          left: 0,
          width: 260,
          // 2026-11-23 (operator, phone browser) — pinned to the top AND bottom of the
          // screen: 100vh is the height WITHOUT the browser's address bar, so with the
          // bar showing the drawer's foot (Web app · Sign out) sat below the screen
          bottom: 0,
          background: "var(--bg-secondary, #ffffff)",
          borderRight: "1px solid var(--border, #e2e8f0)",
          boxShadow: "4px 0 32px rgba(0,0,0,0.15)",
          zIndex: raise ? 2001 : 999,
          display: "flex",
          flexDirection: "column",
          transform: open ? "translateX(0)" : "translateX(-100%)",
          transition: "transform 0.28s cubic-bezier(0.16,1,0.3,1)",
        }}
      >
        {/* Header */}
        <div style={{
          // + var(--cap-sat) so the drawer header (logo + org name) sits below
          // the Android status bar on the installed app; 0 on web.
          padding: "calc(24px + var(--cap-sat, 0px) * var(--mes-zinv, 1)) 20px 16px",
          borderBottom: "1px solid var(--border, #e2e8f0)",
          background: `linear-gradient(135deg, ${theme.accentDark}, ${theme.accent})`,
          flexShrink: 0,
        }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 16 }}>
            <div style={{
              width: 45, height: 45, borderRadius: 10,
              background: "rgba(255,255,255,0.15)",
              border: "1px solid rgba(255,255,255,0.25)",
              overflow: "hidden", flexShrink: 0,
              display: "flex", alignItems: "center", justifyContent: "center",
            }}>
              <img src="/logo.jpg" alt="logo"
                style={{ width: "100%", height: "100%", objectFit: "contain" }}
                onError={e => { e.target.style.display="none"; }}
              />
            </div>
            <div>
              <div style={{ fontSize: 14, fontWeight: 700, color: "#fff" }}>Toyota Boshoku</div>
              <div style={{ fontSize: 10, color: "rgba(255,255,255,0.65)", lineHeight: 1.4 }}>
                Device India
              </div>
            </div>
          </div>

          {/* User info */}
          <div style={{
            background: "rgba(255,255,255,0.1)",
            borderRadius: 8,
            padding: "10px 12px",
            display: "flex", alignItems: "center", gap: 10,
          }}>
            <div style={{
              width: 32, height: 32, borderRadius: "50%",
              background: "rgba(255,255,255,0.2)",
              display: "flex", alignItems: "center", justifyContent: "center",
              fontSize: 13, fontWeight: 700, color: "#fff", flexShrink: 0,
            }}>
              {user?.username?.[0]?.toUpperCase() || "?"}
            </div>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13, fontWeight: 600, color: "#fff", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {user?.username || "—"}
              </div>
              <div style={{ fontSize: 10, color: "rgba(255,255,255,0.6)" }}>
                {roleLabel()}
              </div>
            </div>
          </div>
          {/* 2026-12-21 — two plants: admin / plant head switch the plant here; other logins see theirs. */}
          {Array.isArray(user?.plants) && user.plants.length > 1 && (
            <div style={{ marginTop: 8, display: "flex", alignItems: "center", gap: 8 }}>
              <span style={{ fontSize: 10, fontWeight: 700, color: "rgba(255,255,255,0.65)", letterSpacing: ".06em" }}>PLANT</span>
              {user.canSwitchPlant ? (
                <select data-no-unsaved="" value={user.plantId || 1} onChange={e => switchPlant(e.target.value, e.target)}
                        style={{ flex: 1, padding: "5px 8px", borderRadius: 6, border: "1px solid rgba(255,255,255,0.35)",
                                 background: "rgba(255,255,255,0.14)", color: "#fff", fontSize: 12, fontWeight: 700 }}>
                  {user.plants.map(p => <option key={p.id} value={p.id} style={{ color: "#0f172a" }}>{p.name}</option>)}
                </select>
              ) : (
                <span style={{ fontSize: 12, fontWeight: 700, color: "#fff" }}>{user.plantName}</span>
              )}
            </div>
          )}
        </div>

        {/* Nav items */}
        <div style={{ flex: 1, overflowY: "auto", padding: "12px 0" }}>
          {navItems.map(group => {
            // Hide admin section from non-admins (plant_head is admin-equivalent).
            if (group.adminOnly && !isAdmin) return null;

            // Filter items by role
            const visibleItems = group.items.filter(item => item.external || item.action || canAccess(item.perm || item.key));
            if (visibleItems.length === 0) return null;

            return (
              <div key={group.section}>
                <div style={{
                  padding: "12px 20px 6px",
                  fontSize: 10, fontWeight: 700,
                  letterSpacing: "0.1em",
                  textTransform: "uppercase",
                  color: "var(--text-muted, #64748b)",
                }}>
                  {group.section}
                </div>
                {visibleItems.map(item => {
                  const active = isActive(item.path);
                  return (
                    <button
                      key={item.key}
                      data-nav={item.key}
                      onClick={() => item.action === "theme" ? (setOpen(false), setThemeOpen(true))
                        : item.external ? (window.open(item.url, "_blank", "noopener"), setOpen(false)) : go(item.path)}
                      style={{
                        display: "flex", alignItems: "center", gap: 12,
                        width: "calc(100% - 24px)",
                        margin: "2px 12px",
                        padding: "10px 16px",
                        borderRadius: 8,
                        border: active ? `1px solid ${theme.soft.replace(/\.0?\d+\)/, '.25)')}` : "1px solid transparent",
                        background: active ? theme.soft : "transparent",
                        color: active ? theme.accentDark : "var(--text-secondary, #334155)",
                        cursor: "pointer",
                        fontSize: 13, fontWeight: active ? 600 : 500,
                        textAlign: "left",
                        transition: "all 0.12s ease",
                      }}
                      onMouseEnter={e => {
                        if (!active) {
                          e.currentTarget.style.background = "var(--bg-primary, #f8fafc)";
                          e.currentTarget.style.color = "var(--text-primary, #0f172a)";
                        }
                      }}
                      onMouseLeave={e => {
                        if (!active) {
                          e.currentTarget.style.background = "transparent";
                          e.currentTarget.style.color = "var(--text-secondary, #334155)";
                        }
                      }}
                    >
                      <span style={{ width: 20, height: 20, textAlign: "center", fontSize: 15, flexShrink: 0, display:"inline-flex", alignItems:"center", justifyContent:"center" }}>
                        {item.iconImg
                          ? <img src={item.icon} alt="" style={{ width:18, height:18, objectFit:"contain" }}/>
                          : item.icon}
                      </span>
                      {item.label}
                      {item.key === "my-escalations" && escCount > 0 && (
                        <span style={{ marginLeft: "auto", minWidth: 18, height: 18, padding: "0 5px",
                                       borderRadius: 9, background: "#dc2626", color: "#fff",
                                       fontSize: 11, fontWeight: 800, display: "inline-flex",
                                       alignItems: "center", justifyContent: "center" }}>{escCount}</span>
                      )}
                      {item.action === "theme" && (
                        <span data-theme-now style={{ marginLeft: "auto", fontSize: 11, fontWeight: 600, color: "var(--text-muted, #64748b)" }}>
                          {(THEME_CHOICES.find(c => c.key === themeNow) || THEME_CHOICES[0]).label}</span>
                      )}
                      {active && item.key !== "my-escalations" && (
                        <span style={{
                          marginLeft: "auto",
                          width: 6, height: 6, borderRadius: "50%",
                          background: theme.accentDark, flexShrink: 0,
                        }} />
                      )}
                    </button>
                  );
                })}
                <div style={{ height: 1, background: "var(--border, #e2e8f0)", margin: "8px 16px" }} />
              </div>
            );
          })}
        </div>

        {/* Footer — app version status + Sign out */}
        <div style={{
          padding: "12px 16px 24px",
          borderTop: "1px solid var(--border, #e2e8f0)",
          flexShrink: 0,
        }}>
          {(() => {
            const vs = versionStatus();
            const outdated = vs.isApk && !vs.ok;
            return (
              <button
                onClick={() => outdated && (window.open("/download.html", "_blank", "noopener"), setOpen(false))}
                title={vs.isApk ? `${vs.label} · ${vs.detail}` : undefined}
                style={{
                  width: "100%", padding: "8px 12px", marginBottom: 8,
                  display: "flex", alignItems: "center", gap: 8,
                  background: "transparent", border: "1px solid var(--border, #e2e8f0)",
                  borderRadius: 8, cursor: outdated ? "pointer" : "default",
                  color: "var(--text-muted, #64748b)", fontSize: 12, fontWeight: 600,
                  textAlign: "left",
                }}
              >
                <span style={{ fontSize: 13 }}>{vs.ok ? "🟢" : "🟠"}</span>
                <span style={{ color: "var(--text-secondary, #334155)" }}>{vs.label}</span>
                <span style={{ marginLeft: "auto", color: vs.ok ? "#059669" : "#d97706", fontWeight: 700 }}>
                  {vs.detail}
                </span>
              </button>
            );
          })()}
          <button
            onClick={logout}
            style={{
              width: "100%", padding: "10px 16px",
              display: "flex", alignItems: "center", gap: 10,
              background: "rgba(220,38,38,0.06)",
              border: "1px solid rgba(220,38,38,0.2)",
              borderRadius: 8, cursor: "pointer",
              color: "#dc2626", fontSize: 13, fontWeight: 500,
              transition: "all 0.12s",
            }}
            onMouseEnter={e => e.currentTarget.style.background = "rgba(220,38,38,0.12)"}
            onMouseLeave={e => e.currentTarget.style.background = "rgba(220,38,38,0.06)"}
          >
            <span style={{ fontSize: 15 }}>↩</span>
            Sign out
          </button>
        </div>
      </div>

      {themeOpen && <ThemePopup accent={theme.accent} onClose={() => setThemeOpen(false)} />}

      <style>{`
        @keyframes fadeIn { from { opacity:0 } to { opacity:1 } }
      `}</style>
    </>
  );
}

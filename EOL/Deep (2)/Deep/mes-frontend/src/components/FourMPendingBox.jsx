/**
 * 4M pending button  (10-Dec-2026)
 *
 * Operator: "every main dashboard me if any process is pending in 4m change … ek small box popup based button
 * jo sidha leke jaega un pending ki list me, only 4m changes processes" → MANAGEMENT + SUPERVISOR.
 * Then (photo of the panel): "itna niche mt kr, 4m change sheet k upr lga de, colour white background k sath
 * jaise bakio ki theme h, and if no alerts to button bhi na dikhaye".
 *
 *   FourMSheetBtn — Control Board View: on the 4M Change tile, in the sheet's header just left of the LINE /
 *                   MONTH / YEAR boxes; white, styled as the tiles' "Hourly ›" / "Layout ›".
 *   FourMPill     — SUPERVISOR / Fullscreen (no 4M tile there): a header pill beside the other header pills.
 *
 * Both are shown only while the line has pending 4M Change Control items (the Pending Tasks rule: today's red
 * circles still missing Product / Action / Quality Result / Status, /api/control-board/pending-tasks) and open
 * the Pending Tasks list with 4M Change Control only.  The list is drawn into the page's rotated wrapper when
 * there is one (a vertically mounted TV), else into <body>; its clicks never reach the tile under it.
 */
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import PendingTasks, { fetchPendingTasks, ptColor } from "./PendingTasks";
import SheetHeaderBtn from "./SheetHeaderBtn";   // 2026-12-18 — one style / fit for every button on a sheet

const THEME = {
  dark:  { D: true,  card: "#0f1729", text: "#e2e8f0", textMut: "#64748b", textSub: "#94a3b8",
           border: "rgba(255,255,255,.06)", badClr: "#ef4444", warnClr: "#f97316" },
  light: { D: false, card: "#ffffff", text: "#0f172a", textMut: "#94a3b8", textSub: "#475569",
           border: "rgba(0,0,0,.08)", badClr: "#ef4444", warnClr: "#f97316" },
};

/** pending 4M items of the line (polled every 60 s; shares a recent answer with the Supervisor pill) */
function useFourMPending(lineId) {
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!lineId) { setN(0); return undefined; }
    let alive = true;
    const load = () => fetchPendingTasks({ lineId, maxAge: 30000 })
      .then(r => { if (alive) setN((r?.items || []).filter(i => i.cat === "4m").length); })
      .catch(() => { /* keep the last count on a transient error */ });
    load();
    const t = setInterval(load, 60000);
    return () => { alive = false; clearInterval(t); };
  }, [lineId]);
  return n;
}

/** the 4M-only list, drawn into the nearest rotated ancestor (or <body>) */
function FourMList({ lineId, dark, from, onClose }) {
  let host = document.body;
  for (let e = from && from.parentElement; e && e !== document.body; e = e.parentElement) {
    const t = getComputedStyle(e).transform;
    if (t && t !== "none") { host = e; break; }
  }
  return createPortal(
    <div data-4m-list onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}>
      <PendingTasks lineId={lineId} only="4m" onClose={onClose} theme={dark ? THEME.dark : THEME.light} />
    </div>, host);
}

// 4m-change-control-sheet.html?thumb=1 at its own width (1690 px, measured 10-Dec): the title cell runs x 191-1295
// (row 1 "TOYOTA BOSHOKU DEVICE INDIA PVT. LTD." y 25-71, text to x 998; row 2 "4M CHANGE CONTROL SHEET" y 71-113,
// text to x 871); the LINE / MONTH / YEAR boxes start at x 1295.  The tile draws the sheet at width / 1690.
// 18-12: centred on header rows 1-2 (y 25-113) like "Skill Matrix ›" at the other end of the same header, from the
// row-1 title's end (x ~1020 on the panel WebView -> 1025) to the LINE / MONTH / YEAR boxes (x 1295); scaled to fit.
const M4_HDR = { boxLeft: 1295, titleEnd: 1025, top: 25, bottom: 113 };

export function FourMSheetBtn({ lineId, sheetW = 1690 }) {
  const n = useFourMPending(lineId);
  const [open, setOpen] = useState(null);      // the tapped button (the list finds its rotated ancestor from it)
  const dark = (() => { try { return localStorage.getItem("cbv_theme") !== "light"; } catch { return true; } })();
  const list = open && <FourMList lineId={lineId} dark={dark} from={open} onClose={() => setOpen(null)} />;
  if (!lineId || n <= 0) return list || null;
  const col = ptColor("4m", false);
  return (
    <>
      <SheetHeaderBtn sheetW={sheetW || 1690} anchor="right" data-4m-btn
                      box={{ x0: M4_HDR.titleEnd, x1: M4_HDR.boxLeft, y0: M4_HDR.top, y1: M4_HDR.bottom }}
                      title={`${n} 4M Change item(s) pending on this line today: open the list`}
                      onClick={e => setOpen(e.currentTarget)}>
        4M pending<span style={{ color: col, fontWeight: 800 }}>{n}</span> ›
      </SheetHeaderBtn>
      {list}
    </>
  );
}

export function FourMPill({ lineId, dark = true, style }) {
  const n = useFourMPending(lineId);
  const ref = useRef(null);
  const [open, setOpen] = useState(false);
  const col = ptColor("4m", dark);
  return (
    <>
      {lineId && n > 0 && (
        <button ref={ref} type="button" data-4m-pill onClick={() => setOpen(true)}
                title={`${n} 4M Change item(s) pending on this line today: open the list`}
                style={{ fontSize: 11, fontWeight: 800, padding: "3px 10px", borderRadius: 99, cursor: "pointer",
                         whiteSpace: "nowrap", background: `${col}18`, border: `1px solid ${col}66`, color: col,
                         display: "inline-flex", alignItems: "center", gap: 6, ...style }}>
          <span style={{ fontSize: 9, opacity: .85, textTransform: "uppercase", letterSpacing: ".06em" }}>4M pending</span>
          <strong style={{ fontSize: 13 }}>{n}</strong>
        </button>
      )}
      {open && <FourMList lineId={lineId} dark={dark} from={ref.current} onClose={() => setOpen(false)} />}
    </>
  );
}

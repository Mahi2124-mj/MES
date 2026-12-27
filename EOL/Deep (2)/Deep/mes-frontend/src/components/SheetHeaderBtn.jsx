// 2026-12-18 (operator, photo of panel 192.168.30.20: "Skill matrix button ki position sahi kar upar kar de thoda …
// alignment … font size bhi adjust kar taki poora name show ho and bilkul light sober sa colour de de jo bhi button
// control board sheets par lage hai un par") — ONE button for everything drawn on a Control Board sheet tile
// (Track Record "Hourly ›", 4M Change "4M pending N ›" and "Skill Matrix N ›").
//  * Colour: light, sober blue-grey (SHEET_BTN), the same on every sheet.
//  * Place: a blank part of the sheet's header, given as a box in the sheet's own pixels at its drawn width `sheetW`
//    (the tile draws the sheet from its top-left at tile width / sheetW).  The button is centred on the box's height
//    and sits at its left (anchor "left") or right edge.
//  * Size: the full label always.  When the box is smaller than the button (the 720-px panels draw a 1690-px sheet
//    at 0.23, the header rows are ~20 px), the whole button is scaled down (transform) until it fits — a font-size
//    change would stop at the panel WebView's 8 px floor and spill into the next row.
import { useEffect, useRef, useState } from "react";

const SHEET_BTN = { background: "#eaf1f8", border: "1px solid #bfd0e3", color: "#2c4a6b",
                           boxShadow: "0 1px 2px rgba(30,58,95,.14)" };

export default function SheetHeaderBtn({ sheetW, box, anchor = "left", title, onClick, children, minScale = 0.4, ...rest }) {
  const ref = useRef(null);
  const [w, setW] = useState(0);              // the tile's inner width (CSS px)
  const [nat, setNat] = useState(null);       // the button's own size before scaling [w, h]
  // the tile's width and the button's own size (offsetWidth / offsetHeight ignore the transform; the observer
  // fires again when the label changes size, e.g. a new count)
  useEffect(() => {
    const b = ref.current, el = b && b.parentElement;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const upd = () => {
      setW(el.clientWidth);
      setNat(o => (o && o[0] === b.offsetWidth && o[1] === b.offsetHeight ? o : [b.offsetWidth, b.offsetHeight]));
    };
    upd();
    const ro = new ResizeObserver(upd);
    ro.observe(el);
    ro.observe(b);
    return () => ro.disconnect();
  }, []);
  const s = w > 0 ? Math.min(1, w / (sheetW || 1690)) : 0;
  const x0 = box.x0 * s, x1 = box.x1 * s, y0 = box.y0 * s, y1 = box.y1 * s;
  const roomW = x1 - x0 - 8, roomH = y1 - y0 - 2;                 // 4 px clear each side, 1 px top / bottom
  const kFit = s > 0 && nat ? Math.min(1, roomW / nat[0], roomH / nat[1]) : 1;
  const k = Math.max(minScale, kFit);
  const k2 = Math.round(k * 1000) / 1000;
  const pos = anchor === "right"
    ? { right: Math.round((w - x1 + 4) * 10) / 10, transformOrigin: "right center" }
    : { left: Math.round((x0 + 4) * 10) / 10, transformOrigin: "left center" };
  return (
    <button ref={ref} type="button" title={title}
            data-sheet-btn data-scale={k2} data-fits={kFit >= minScale ? "1" : "0"}
            onClick={e => { e.stopPropagation(); if (onClick) onClick(e); }}
            onKeyDown={e => e.stopPropagation()}
            {...rest}
            style={{ position: "absolute", top: Math.round(((y0 + y1) / 2) * 10) / 10, ...pos,
                     transform: `translateY(-50%) scale(${k2})`, visibility: s > 0 && nat ? "visible" : "hidden",
                     zIndex: 2, ...SHEET_BTN, borderRadius: 6, fontSize: 11, fontWeight: 700, padding: "3px 8px",
                     lineHeight: 1.25, whiteSpace: "nowrap", cursor: "pointer", fontFamily: "inherit",
                     display: "inline-flex", alignItems: "center", gap: 4 }}>
      {children}
    </button>
  );
}

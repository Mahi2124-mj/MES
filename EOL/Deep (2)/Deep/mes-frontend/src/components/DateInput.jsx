import { useRef } from "react";
import { fmtDate, fmtDateTime } from "../utils/dateFmt";

/**
 * DateInput — 1-Dec-2026 (operator: every date in MES as day-month-year).
 * A drop-in for <input type="date"> (and type="datetime-local"): the box shows the
 * date as DD-MM-YYYY (DD-MM-YYYY HH:MM), whatever language the device is set to —
 * the plain browser picker showed MM/DD/YYYY on English-US panels and PCs.
 *
 * The real date input lies on top of the box, see-through, so a tap opens the device's
 * own calendar and onChange still receives e.target.value as "YYYY-MM-DD" — the pages
 * keep their state and API calls unchanged.  Layout props of `style` (width, flex,
 * margins, grid placement) go to the outer box so the page's layout stays the same.
 */
const OUTER_KEYS = ["width", "minWidth", "maxWidth", "flex", "flexGrow", "flexShrink", "flexBasis",
  "margin", "marginLeft", "marginRight", "marginTop", "marginBottom", "alignSelf", "justifySelf",
  "gridColumn", "gridRow", "gridArea", "order"];

export default function DateInput({ type = "date", value, style, className, disabled, placeholder, ...rest }) {
  const ref = useRef(null);
  const outer = { position: "relative", display: "inline-block", verticalAlign: "middle" };
  const box = {};
  Object.entries(style || {}).forEach(([k, v]) => { (OUTER_KEYS.includes(k) ? outer : box)[k] = v; });
  box.width = "100%";            // the box fills the wrapper; the wrapper takes the page's sizing
  box.minWidth = 0;
  const timed = type === "datetime-local";
  const shown = value ? (timed ? fmtDateTime(value) : fmtDate(value)) : "";
  const open = (e) => {
    try { if (!disabled && ref.current && typeof ref.current.showPicker === "function") ref.current.showPicker(); } catch { /* old browser: its own icon opens it */ }
    if (rest.onClick) rest.onClick(e);
  };
  return (
    <span data-date-input="" style={outer}>
      <input type="text" readOnly tabIndex={-1} aria-hidden="true" value={shown}
             placeholder={placeholder || (timed ? "dd-mm-yyyy hh:mm" : "dd-mm-yyyy")}
             size={timed ? 16 : 11} className={className} disabled={disabled}
             style={{ ...box, boxSizing: "border-box", paddingRight: 28, cursor: disabled ? "default" : "pointer" }} />
      <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
           style={{ position: "absolute", right: 9, top: "50%", transform: "translateY(-50%)", opacity: disabled ? 0.35 : 0.6,
                    pointerEvents: "none", color: box.color || "#475569" }}>
        <rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18M8 3v4M16 3v4" />
      </svg>
      <input ref={ref} {...rest} type={type} value={value ?? ""} disabled={disabled} onClick={open}
             style={{ position: "absolute", inset: 0, width: "100%", height: "100%", margin: 0, padding: 0, border: 0,
                      opacity: 0, cursor: disabled ? "default" : "pointer", boxSizing: "border-box" }} />
    </span>
  );
}

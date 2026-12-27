import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

/**
 * ZONE / LINE chips with a count on each (2026-10-08 on the Breakdown slips tab;
 * shared 2026-11-26, operator: "Awaiting Approval page pe zone ka aisa filter laga de
 * aur breakdown slip page pe retro wale tab me bhi same laga de").
 * Built from the listed items themselves, so a chip appears only where something
 * is listed.  Zone / line names are compared in one form (capitals, "_" for spaces
 * and dashes) because MES and maintenance spell some names differently.
 *
 * State: useZoneLine in utils/zoneLine.js.
 * 2026-11-26 (operator): zone / line names show exactly as the machine master has them
 * (YRA_RC, SEAT_SLIDER) — never rewritten ("_" to "-" or a space) for display.
 *
 * 2026-12-01 (operator: "button me smooth transition, switch ho tb swipe type, ek page pe
 * only"): `slide` makes the blue pill glide from the old chip to the new one.  On by default
 * since 1-Dec ("sab pages pe kr do"); slide={false} gives the old still chips.
 *
 * 2026-12-03 (operator: "awaiting approval page pe shift ka filter"): optional `shift`
 * = { value: "" | "A" | "B", pick(v), counts: { all, A, B } } adds a SHIFT row under LINE.
 * Pages that do not pass it are unchanged.
 */
export default function ZoneLineChips({ f, style, slide = true, shift = null }) {
  if (!f || !f.total) return null;
  const sh = shift && ((shift.counts || {}).A || (shift.counts || {}).B) ? shift : null;
  const Row = slide ? SlideRow : PlainRow;
  return (
    <div style={style}>
      <div style={lab}>ZONE</div>
      <Row active={f.zone || ""} style={{ marginBottom: 12 }}>
        <button type="button" data-chip-key="" onClick={() => f.pickZone("")} style={pill(!f.zone, slide)} aria-pressed={!f.zone}>
          All <span style={badge(!f.zone, slide)}>{f.total}</span>
        </button>
        {f.groups.map(z => (
          <button type="button" key={z.name} data-chip-key={z.name} onClick={() => f.pickZone(z.name)}
                  style={pill(f.zone === z.name, slide)} aria-pressed={f.zone === z.name}>
            {z.name} <span style={badge(f.zone === z.name, slide)}>{z.count}</span>
          </button>
        ))}
      </Row>
      <div style={lab}>LINE</div>
      <Row active={f.line || ""} style={{ marginBottom: sh ? 12 : 14 }}>
        <button type="button" data-chip-key="" onClick={() => f.pickLine("")} style={pill(!f.line, slide)} aria-pressed={!f.line}>
          All lines <span style={badge(!f.line, slide)}>{f.zoneCount}</span>
        </button>
        {f.lineChoices.map(([l, n]) => (
          <button type="button" key={l} data-chip-key={l} onClick={() => f.pickLine(l)}
                  style={pill(f.line === l, slide)} aria-pressed={f.line === l}>
            {l} <span style={badge(f.line === l, slide)}>{n}</span>
          </button>
        ))}
      </Row>
      {sh && <>
        <div style={lab}>SHIFT</div>
        <Row active={sh.value || ""} style={{ marginBottom: 14 }}>
          <button type="button" data-chip-key="" onClick={() => sh.pick("")} style={pill(!sh.value, slide)} aria-pressed={!sh.value}>
            All shifts <span style={badge(!sh.value, slide)}>{sh.counts.all}</span>
          </button>
          {["A", "B"].map(s => (
            <button type="button" key={s} data-chip-key={s} onClick={() => sh.pick(s)}
                    style={pill(sh.value === s, slide)} aria-pressed={sh.value === s}>
              {s} shift <span style={badge(sh.value === s, slide)}>{sh.counts[s] || 0}</span>
            </button>
          ))}
        </Row>
      </>}
    </div>
  );
}

function PlainRow({ children, style }) {
  return <div style={{ display: "flex", gap: 8, flexWrap: "wrap", ...style }}>{children}</div>;
}

// One row of chips with a blue pill underneath that moves to the picked chip.  The pill is
// measured from the chip itself (offsetLeft/Top/Width/Height), so wrapped rows, a resize
// or a changed list of chips all land it in the right place.  Only transform / size are
// animated (cheap on the panels); no animation on the first draw or with reduced motion.
const EASE = "cubic-bezier(.22,.61,.36,1)", MS = 320;
function SlideRow({ active, children, style }) {
  const box = useRef(null);
  const [hl, setHl] = useState(null);
  const [anim, setAnim] = useState(false);
  const measure = useCallback(() => {
    const el = box.current && [...box.current.children].find(c => c.dataset && c.dataset.chipKey === active);
    const next = el ? { x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight } : null;
    setHl(p => (p && next && p.x === next.x && p.y === next.y && p.w === next.w && p.h === next.h) || (!p && !next) ? p : next);
  }, [active]);
  useLayoutEffect(measure);                       // after every render: chips may have changed
  useEffect(() => {
    let raf = 0;
    if (!reducedMotion()) raf = requestAnimationFrame(() => raf = requestAnimationFrame(() => setAnim(true)));
    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(() => measure()) : null;
    if (ro && box.current) ro.observe(box.current);
    return () => { cancelAnimationFrame(raf); if (ro) ro.disconnect(); };
  }, [measure]);
  return (
    <div ref={box} data-chip-row="" style={{ position: "relative", display: "flex", gap: 8, flexWrap: "wrap", ...style }}>
      {hl && (
        <div aria-hidden="true" data-chip-hl="" style={{
          position: "absolute", left: 0, top: 0, width: hl.w, height: hl.h, borderRadius: 999,
          background: ON_BG, boxShadow: "0 4px 12px rgba(37,99,235,.28)", pointerEvents: "none", zIndex: 1,
          transform: `translate(${hl.x}px, ${hl.y}px)`, willChange: "transform",
          transition: anim ? `transform ${MS}ms ${EASE}, width ${MS}ms ${EASE}, height ${MS}ms ${EASE}` : "none",
        }} />
      )}
      {children}
    </div>
  );
}
function reducedMotion() {
  try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; }
}

// the look of the Breakdown slips tab (like Shift Compile); the count badge is red
const ON_BG = "#2563eb";
// Only the chip being picked fades (its text / badge) while the pill arrives; the chip being
// left changes at once — the pill still covers it and uncovers it as it moves away.
const FADE = `color ${MS}ms ${EASE}, background-color ${MS}ms ${EASE}`;
const lab = { fontSize: 12, fontWeight: 700, color: "#64748b", margin: "6px 0 6px" };
// slide: the picked chip is see-through and sits above the moving pill; the others stay below it
const pill = (on, slide) => ({ background: on ? (slide ? "transparent" : ON_BG) : "#fff", color: on ? "#fff" : "#334155",
  border: `1px solid ${on ? (slide ? "transparent" : ON_BG) : "#cbd5e1"}`, borderRadius: 999, padding: "7px 16px",
  fontSize: 14, fontWeight: 600, cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 8,
  fontFamily: "inherit",
  ...(slide ? { position: "relative", zIndex: on ? 2 : 0, transition: on ? `color ${MS}ms ${EASE}` : "none" } : {}) });
const badge = (on, slide) => ({ background: on ? "#fff" : "#fee2e2", color: on ? "#1d4ed8" : "#b91c1c",
  borderRadius: 999, padding: "0 8px", fontSize: 12, fontWeight: 800, lineHeight: "20px", minWidth: 20,
  textAlign: "center", ...(slide ? { transition: on ? FADE : "none" } : {}) });

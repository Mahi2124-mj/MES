/**
 * slideGroups.js — 1-Dec-2026 (operator: "button me smooth transition, swipe type …
 * sab pages pe sab buttons pe kr do").
 *
 * When a tap moves the "picked" colour from one button of a row to another (tabs,
 * filters, Form / List, zone pickers …), a pill of that colour slides from the old
 * button to the new one; after ~0.3 s the page is exactly as React drew it.
 *
 * Nothing is changed when:
 *  - the row has no single coloured ("picked") button before AND after the tap, or the
 *    tapped button is not the one picked afterwards (Save / Cancel rows, toolbars);
 *  - the page is a live wall / management view (SKIP_PATH);
 *  - the row is inside [data-no-slide] or is a ZoneLineChips row (its own pill);
 *  - the device asks for reduced motion.
 * The pill lives in the row only while it moves; the picked button's own colours are
 * hidden for that time with !important inline values that are put back afterwards.
 */
const SKIP_PATH = /\/(MANAGEMENT|SUPERVISOR)(\/|$)|^\/(fullscreen|ywd-fullscreen|submachine-fullscreen|control-board-view|thin-rec|wallboard)(\/|$)/i;
const MS = 300, EASE = "cubic-bezier(.22,.61,.36,1)";
const CLICKABLE = 'button, [role="tab"], [role="button"]';
const NONE_BG = "rgba(0, 0, 0, 0)|none";
let pending = null;
const flights = new WeakMap();           // row -> cleanup of the pill still moving in it

function visible(el) { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }

function rowOf(btn) {
  const p = btn.parentElement;
  if (!p || p.closest("[data-no-slide], [data-chip-row]")) return null;
  const items = [...p.children].filter(k => k.tagName === btn.tagName && visible(k));
  return items.length >= 2 && items.length <= 40 && items.includes(btn) ? { row: p, items } : null;
}

function look(el) {
  const cs = getComputedStyle(el);
  return { key: `${cs.backgroundColor}|${cs.backgroundImage}`, bg: cs.backgroundColor, img: cs.backgroundImage,
           radius: cs.borderRadius, bw: cs.borderTopWidth, bc: cs.borderTopColor, shadow: cs.boxShadow, color: cs.color };
}

function lum(rgb) {
  const m = /rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?/.exec(rgb || "");
  if (!m) return 1;
  if (m[4] !== undefined && Number(m[4]) < 0.15) return 1;                 // see-through counts as light
  return (0.2126 * m[1] + 0.7152 * m[2] + 0.0722 * m[3]) / 255;
}

// the one item whose background differs from the rest (ties: the lighter look is "not picked")
function picked(looks) {
  const n = {};
  looks.forEach(l => { n[l.key] = (n[l.key] || 0) + 1; });
  const keys = Object.keys(n);
  if (keys.length !== 2) return -1;
  let [a, b] = keys;
  if (n[a] === n[b]) { if (lum(looks.find(l => l.key === a).bg) < lum(looks.find(l => l.key === b).bg)) [a, b] = [b, a]; }
  else if (n[a] < n[b]) [a, b] = [b, a];
  // a = the common (not picked) look, b = the picked one
  if (n[b] !== 1 || b === NONE_BG) return -1;
  return looks.findIndex(l => l.key === b);
}

function hold(el, props) {                 // set !important inline values; returns the undo
  const saved = props.map(([p]) => [p, el.style.getPropertyValue(p), el.style.getPropertyPriority(p)]);
  props.forEach(([p, v]) => el.style.setProperty(p, v, "important"));
  return () => saved.forEach(([p, v, pr]) => {
    if (el.style.getPropertyPriority(p) !== "important") return;         // React has set it since: keep React's
    if (v) el.style.setProperty(p, v, pr); else el.style.removeProperty(p);
  });
}

// true = finished (slid or gave up); false = the page has not drawn the new pick yet
function fly(p) {
  const { btn, row, items, oldIdx, oldLook, oldRect, textBefore } = p;
  if (!btn.isConnected || !row.isConnected) return true;
  if (items.some(el => !el.isConnected)) return true;
  // read the colours the buttons are going to (their own CSS fade, if any, jumps to its
  // end; the moving pill takes its place)
  const snap = items.map(el => hold(el, [["transition", "none"]]));
  const now = items.map(look);
  snap.forEach(u => u());
  const newIdx = picked(now);
  if (newIdx === oldIdx || newIdx < 0) return false;           // not redrawn yet (deferred render)
  if (items[newIdx] !== btn) return true;
  const to = now[newIdx];
  const from = items[oldIdx].isConnected ? items[oldIdx].getBoundingClientRect() : oldRect;
  const dest = btn.getBoundingClientRect();
  if (!from.width || !dest.width) return true;
  const prev = flights.get(row); if (prev) prev();

  const pill = document.createElement("div");
  pill.setAttribute("aria-hidden", "true");
  pill.setAttribute("data-slide-pill", "");
  Object.assign(pill.style, {
    position: "absolute", left: "0px", top: "0px", margin: "0", padding: "0", pointerEvents: "none", zIndex: "1",
    boxSizing: "border-box", width: `${from.width}px`, height: `${from.height}px`,
    background: oldLook.bg, backgroundImage: to.img !== "none" ? to.img : "none",
    borderRadius: to.radius, border: `${to.bw} solid ${to.bc}`, boxShadow: to.shadow,
    transition: "none", willChange: "transform",
  });
  row.appendChild(pill);
  const o = pill.getBoundingClientRect();                       // where left/top 0 lands
  pill.style.transform = `translate(${from.left - o.left}px, ${from.top - o.top}px)`;
  const undo = hold(btn, [
    ["background-color", "transparent"], ["background-image", "none"], ["border-color", "transparent"],
    ["box-shadow", "none"], ["color", textBefore], ["transition", `color ${MS}ms ${EASE}`],
    ...(getComputedStyle(btn).position === "static" ? [["position", "relative"]] : []), ["z-index", "2"],
  ]);
  void pill.offsetWidth;                                         // start from the old place
  pill.style.transition = `transform ${MS}ms ${EASE}, width ${MS}ms ${EASE}, height ${MS}ms ${EASE}, background-color ${MS}ms ${EASE}, border-radius ${MS}ms ${EASE}`;
  pill.style.transform = `translate(${dest.left - o.left}px, ${dest.top - o.top}px)`;
  pill.style.width = `${dest.width}px`;
  pill.style.height = `${dest.height}px`;
  pill.style.background = to.bg;
  if (to.img !== "none") pill.style.backgroundImage = to.img;
  btn.style.setProperty("color", to.color, "important");         // text fades in with the pill
  let done = false;
  const end = () => { if (done) return; done = true; clearTimeout(t); pill.remove(); undo(); flights.delete(row); };
  const t = setTimeout(end, MS + 60);
  flights.set(row, end);
  return true;
}

function reduced() {
  try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; }
}

export function installSlideGroups() {
  if (typeof window === "undefined" || window.__mesSlideGroups) return;
  window.__mesSlideGroups = true;
  document.addEventListener("pointerdown", (e) => {
    pending = null;
    try {
      if (e.button !== 0 || SKIP_PATH.test(window.location.pathname) || reduced()) return;
      const btn = e.target && e.target.closest ? e.target.closest(CLICKABLE) : null;
      if (!btn || btn.disabled || btn.getAttribute("aria-disabled") === "true") return;
      const g = rowOf(btn);
      if (!g) return;
      const looks = g.items.map(look);
      const oldIdx = picked(looks);
      if (oldIdx < 0 || g.items[oldIdx] === btn) return;
      pending = { ...g, btn, oldIdx, oldLook: looks[oldIdx], oldRect: g.items[oldIdx].getBoundingClientRect(),
                  textBefore: looks[g.items.indexOf(btn)].color, at: Date.now() };
    } catch { pending = null; }
  }, true);
  // after React has handled the click (its listener sits on the root, below window)
  window.addEventListener("click", (e) => {
    const p = pending; pending = null;
    if (!p || Date.now() - p.at > 1500 || !(e.target && p.btn.contains(e.target))) return;
    // some pages draw the new pick a few frames later (router / transition updates):
    // look again each frame for up to ~0.5 s, always before the frame is painted
    let tries = 0;
    const step = () => { let fin = true; try { fin = fly(p); } catch { /* never break a click */ }
                         if (!fin && ++tries < 30) requestAnimationFrame(step); };
    requestAnimationFrame(step);
  });
}

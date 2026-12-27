// utils/darkMode.js — the dark theme, drawn colour by colour (2026-11-27).
//
// Operator: "dark theme pe kaam kar kyonki usme colour achche se matchup nahi ho rahe hai aur
// kisi kisi jagah par colour invert ho rahe hai".  The first dark theme (26-Nov) turned the
// whole page into a negative with one CSS filter: blue buttons and red badges came out pale with
// black writing, dark parts (the chat button, the menu header) came out light, and photos /
// emoji had to be turned back.  Now each element keeps its own colours unless they are light:
//   • a light background (white, light grey, pale tints) becomes a dark one of the same hue;
//   • dark writing on a dark background becomes light writing of the same hue;
//   • light borders become dark grey, black lines become grey;
//   • coloured and dark backgrounds (buttons, badges, headers) stay exactly as they are,
//     with their own writing; photos, emoji and video are never touched.
// The new colours are shared CSS classes (mdk<N>, one per colour) added to the elements, inside
// @media screen — so printing stays light — and re-done for every element React adds or
// restyles (MutationObserver, before the browser paints).  Runs only while <html> has
// "mes-dark" (index.html: this device chose Dark, and the page is not one already drawn dark).
// Everything inside .mes-theme-keep / [data-signpad] / [data-picnote] keeps its true colours.

const PRE = "mdk";                                   // our class prefix
const NT = "mdk-nt";                                 // "no transition" while colours change
const SKIP = new Set(["IMG", "VIDEO", "CANVAS", "IFRAME", "SCRIPT", "STYLE", "LINK", "META", "BR", "PICTURE",
                      "SOURCE", "OBJECT", "EMBED", "NOSCRIPT", "TEMPLATE", "HEAD", "TITLE", "AUDIO", "WBR"]);
const KEEP = ".mes-theme-keep,[data-signpad],[data-picnote],#mes-boot";
const PAINT = new Set(["text", "tspan", "textPath", "path", "line", "rect", "circle", "ellipse", "polyline", "polygon"]);
// what an element sits on: y = its luminance, kept = an original dark / coloured surface (a button,
// a header): inside one nothing is changed but light backgrounds
const PAGE = { y: 0.007, kept: false };              // the dark page (#121316) (surface() below)
const ctxMap = new WeakMap();                        // element -> the surface its children sit on

let active = false, mo = null, media = null, headMo = null;
const classOf = new Map();                           // "prop|value" -> class
const ntWait = new Set();                            // elements carrying NT until the next frames
const stat = { runs: 0, els: 0, ms: 0, maxMs: 0 };   // window.__mesDarkStat: how much work it does
if (typeof window !== "undefined") window.__mesDarkStat = stat;

// ── colours ──────────────────────────────────────────────────────────────────
function rgba(s) {
  if (!s || s === "transparent") return null;
  let m = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:\s*[,/]\s*([\d.]+)(%?))?\s*\)$/.exec(s);
  if (m) return [+m[1], +m[2], +m[3], m[4] == null ? 1 : (m[5] ? +m[4] / 100 : +m[4])];
  m = /^color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)$/.exec(s);
  if (m) return [m[1] * 255, m[2] * 255, m[3] * 255, m[4] == null ? 1 : +m[4]];
  return null;
}
const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
const chroma = (c) => (Math.max(c[0], c[1], c[2]) - Math.min(c[0], c[1], c[2])) / 255;   // 0 grey … 1 pure colour
const lum = (c) => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
function hsl([r, g, b]) {
  r /= 255; g /= 255; b /= 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
  if (!d) return [0, 0, l];
  const s = d / (1 - Math.abs(2 * l - 1));
  const h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [(h * 60 + 360) % 360, Math.min(1, s), l];
}
function rgbOf(h, s, l, a) {
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(((h / 60) % 2) - 1)), m = l - c / 2;
  const [r, g, b] = h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x] : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x];
  const R = Math.round((r + m) * 255), G = Math.round((g + m) * 255), B = Math.round((b + m) * 255);
  return a >= 0.999 ? `rgb(${R}, ${G}, ${B})` : `rgba(${R}, ${G}, ${B}, ${Math.round(a * 1000) / 1000})`;
}
// a light background -> a dark one of the same hue (white #121212 … light grey #2b2f36); others stay
function darkBg(c) {
  if (lum(c) < 0.45) return null;
  const [h, s, l] = hsl(c);
  const k = chroma(c) > 0.35 ? 0.5 : 0.9;             // a strong light colour (yellow, lime) a bit lighter
  return rgbOf(h, Math.min(s, l > 0.85 ? 0.45 : 0.6), 0.07 + (1 - l) * k, c[3]);
}
// dark writing on a dark background -> light writing of the same hue
function lightText(c, ctx) {
  if (ctx >= 0.2 || lum(c) >= 0.35) return null;
  const [h, s, l] = hsl(c);
  return chroma(c) < 0.2 ? rgbOf(h, Math.min(s, 0.12), 0.95 - l * 0.55, c[3])     // near-black / slate: light grey
                         : rgbOf(h, Math.min(s, 0.85), Math.max(l, 0.66), c[3]);  // a colour: the same, lighter
}
// a light border -> dark grey; a black / very dark line on the dark page -> grey
function darkBorder(c, ctx) {
  const y = lum(c);
  if (y >= 0.45) { const [h, s, l] = hsl(c); return rgbOf(h, Math.min(s, 0.3), 0.16 + (1 - l) * 0.5, c[3]); }
  if (y < 0.05 && ctx < 0.2) return rgbOf(0, 0, 0.42, c[3]);
  return null;
}
const mapGradient = (g) => g.replace(/rgba?\([^)]*\)/g, (m) => { const c = rgba(m); return (c && darkBg(c)) || m; });

// ── classes ──────────────────────────────────────────────────────────────────
function cls(prop, val) {
  const k = prop + "|" + val;
  let c = classOf.get(k);
  if (!c) {
    c = PRE + classOf.size.toString(36);
    classOf.set(k, c);
    newRules.push(`html.mes-dark .${c}{${prop}:${val} !important}`);
  }
  return c;
}
// new rules go into the sheet together, just before they are used: a rule added while reading
// would make the browser work out every element's style again for the next read
const newRules = [];
function flushRules() {
  newRules.forEach(r => { try { media.insertRule(r, media.cssRules.length); } catch { /* bad value */ } });
  newRules.length = 0;
}
const ours = (el) => Array.from(el.classList).filter(c => c.startsWith(PRE));
function clearOurs(el) { const o = ours(el); if (o.length) el.classList.remove(...o); }

// ── one element: the classes it needs (reads only) ──────────────────────────
const NONE = "rgba(0, 0, 0, 0)";
const parsed = new Map();                            // colour string -> [r, g, b, a] (they repeat a lot)
function col(s) {
  let c = parsed.get(s);
  if (c === undefined) { c = rgba(s); if (parsed.size > 4000) parsed.clear(); parsed.set(s, c); }
  return c;
}
// the same colour on the same kind of surface always gives the same answer: remember it
const memo = new Map();
function remember(key, make) {
  let v = memo.get(key);
  if (v === undefined) { v = make(); if (memo.size > 6000) memo.clear(); memo.set(key, v); }
  return v;
}
const surfaces = new Map();                          // one surface object per colour (so "same" is ===)
function surface(y, kept) {
  const k = (kept ? "k" : "m") + Math.round(y * 1000);
  let o = surfaces.get(k);
  if (!o) { o = { y, kept }; surfaces.set(k, o); }
  return o;
}
const dk = (ctx) => (ctx.kept ? "k" : ctx.y < 0.2 ? "d" : "l");
function bgPlan(bs, ctx) {                           // -> [class | "", inner surface | null]
  return remember("b" + dk(ctx) + bs, () => {
    const bg = col(bs);
    if (!bg || bg[3] <= 0.03) return ["", null];
    const solid = bg[3] >= 0.5;
    if (!solid && ctx.kept) return ["", null];       // a see-through tint inside a button stays
    const v = darkBg(bg);
    return [v ? cls("background-color", v) : "", solid ? (v ? surface(lum(col(v)), false) : surface(lum(bg), true)) : null];
  });
}
function gradPlan(gi, solid, ctx) {
  return remember("g" + (solid ? 1 : 0) + dk(ctx) + gi, () => {
    if (!solid && ctx.kept) return ["", null];
    const v = mapGradient(gi);
    let inner = null;
    if (!solid) {
      const shown = (v.match(/rgba?\([^)]*\)/g) || []).map(col).filter(c => c && c[3] >= 0.5);
      if (shown.length) inner = surface(shown.reduce((a, c) => a + lum(c), 0) / shown.length, v === gi);
    }
    return [v !== gi ? cls("background-image", v) : "", inner];
  });
}
const textPlan = (cstr, inner) => remember("t" + dk(inner) + cstr, () => {
  const c = col(cstr); const v = c && lightText(c, inner.y); return v ? cls("color", v) : "";
});
const borderPlan = (bstr, ctx) => remember("r" + dk(ctx) + bstr, () => {
  const c = col(bstr); return c && c[3] > 0.03 ? darkBorder(c, ctx.y) : null;
});
const SIDES = ["Top", "Right", "Bottom", "Left"], SIDE_NAMES = ["top", "right", "bottom", "left"];
function decide(el, cs, ctx) {
  const out = [];
  let inner = ctx;
  if (el.namespaceURI === "http://www.w3.org/2000/svg") {
    if (!ctx.kept && PAINT.has(el.localName)) {
      const fs = cs.fill, ss = cs.stroke;
      const fc = remember("f" + dk(ctx) + fs, () => {
        const f = col(fs); if (!f || f[3] <= 0.03) return "";
        const y = lum(f), v = y >= 0.6 ? darkBg(f) : (y < 0.2 ? lightText(f, ctx.y) : null);
        return v ? cls("fill", v) : "";
      });
      const sc = remember("s" + dk(ctx) + ss, () => {
        const s = col(ss); if (!s || s[3] <= 0.03) return "";
        const y = lum(s), v = y >= 0.6 ? darkBorder(s, ctx.y) : (y < 0.1 && ctx.y < 0.2 ? rgbOf(0, 0, 0.55, s[3]) : null);
        return v ? cls("stroke", v) : "";
      });
      if (fc) out.push(fc);
      if (sc) out.push(sc);
    }
    return [out, ctx];
  }
  const bs = cs.backgroundColor;
  let solid = false;
  if (bs !== NONE) {
    const [c, s] = bgPlan(bs, ctx);
    if (c) out.push(c);
    if (s) { inner = s; solid = true; }
  }
  const gi = cs.backgroundImage;
  if (gi !== "none" && gi.includes("gradient")) {
    const [c, s] = gradPlan(gi, solid, ctx);
    if (c) out.push(c);
    if (s) inner = s;
  }
  if (!inner.kept) { const c = textPlan(cs.color, inner); if (c) out.push(c); }
  if (!ctx.kept && cs.borderWidth !== "0px") {
    const sides = SIDES.map(sd => (parseFloat(cs[`border${sd}Width`]) > 0 ? borderPlan(cs[`border${sd}Color`], ctx) : null));
    if (sides[0] && sides.every(x => x === sides[0])) out.push(cls("border-color", sides[0]));
    else sides.forEach((v, i) => { if (v) out.push(cls(`border-${SIDE_NAMES[i]}-color`, v)); });
  }
  return [out, inner];
}

// the surface an element sits on (its nearest ancestor with a solid background, as shown now)
function ctxOf(el) {
  for (let p = el.parentElement; p && p !== document.documentElement && p !== document.body; p = p.parentElement) {
    const known = ctxMap.get(p);
    if (known) return known;
    const bg = col(getComputedStyle(p).backgroundColor);
    if (bg && bg[3] >= 0.5) return surface(lum(bg), lum(bg) < 0.45 && !hasOurs(p));
  }
  return PAGE;
}
const keepEl = (el) => el.id === "mes-boot" || el.hasAttribute("data-signpad") || el.hasAttribute("data-picnote")
  || (el.classList && el.classList.contains("mes-theme-keep"));
const hasOurs = (el) => { const c = el.getAttribute("class"); return !!c && c.includes(PRE); };

// ── subtrees: our classes off, read, write — a big page in slices ───────────
// Rows of a big table are styled alike: an element whose tag, classes, inline style, the few
// attributes that colour things, place among its siblings (first / last / odd) and parent are
// the same as one already read gets the same answer without reading its style again.
const ATTRS = ["fill", "stroke", "color", "bgcolor", "disabled", "data-delete", "aria-selected", "aria-checked",
               "aria-pressed", "aria-current", "type", "selected", "open", "data-active", "data-on", "data-state"];
const HIDDEN = { hidden: true };
// one cache for the page (rows come in many small batches): key -> answer, key -> id, element -> id.
// Emptied when the page's style sheets change (a new screen's CSS) and when dark mode starts.
const seen = new Map(), ids = new Map(), elId = new WeakMap();
let nid = 0;
function forget() { seen.clear(); ids.clear(); memo.clear(); }
function idOf(key) { let i = ids.get(key); if (!i) { i = ++nid; ids.set(key, i); } return i; }
const placeOf = (el) => { let i = 0; for (let s = el.previousElementSibling; s; s = s.previousElementSibling) i++; return i; };
// the id of an element's whole line of ancestors (for the first element of a batch)
function chainOf(el) {
  if (!el || el === document.documentElement) return 0;
  const k = elId.get(el);
  if (k) return k;
  const i = idOf(keyOf(el, chainOf(el.parentElement), placeOf(el), !el.nextElementSibling));
  elId.set(el, i);
  return i;
}
function keyOf(el, pid, idx, last) {
  let k = pid + "|" + el.tagName + "|" + (el.getAttribute("class") || "") + "|" + (el.getAttribute("style") || "") + "|"
        + (idx & 1) + (idx === 0 ? "f" : "") + (last ? "l" : "");
  if (el.attributes.length > 1) for (const a of ATTRS) { const v = el.getAttribute(a); if (v !== null) k += "|" + a + "=" + v; }
  return k;
}
const jobs = [];                                     // [{ stack: [[el, ctx, pid, idx, last]], plan }]
let slicing = false;
function run(roots) {
  const t0 = performance.now();
  roots.forEach(r => {
    if (!r.isConnected || (r.closest && r.closest(KEEP))) return;
    // what we drew before in this subtree comes off first (no colour transition meanwhile)
    const old = hasOurs(r) ? [r] : [];
    r.querySelectorAll(`[class*="${PRE}"]`).forEach(e => old.push(e));
    old.forEach(e => { clearOurs(e); e.classList.add(NT); ntWait.add(e); });
    jobs.push({ stack: [[r, ctxOf(r), chainOf(r.parentElement), placeOf(r), !r.nextElementSibling]], plan: [] });
  });
  pump(t0, 40);                                      // most pages: all of it before the next paint
}
function pump(t0, limit) {
  let n = 0;
  while (jobs.length) {
    const job = jobs[0];
    while (job.stack.length) {
      const [el, ctx, pid, idx, last] = job.stack.pop();
      if (!el.isConnected || SKIP.has(el.tagName) || keepEl(el)) continue;
      n++;
      const key = keyOf(el, pid, idx, last);
      const id = idOf(key);
      elId.set(el, id);
      let hit = seen.get(key);
      if (!hit) {
        const cs = getComputedStyle(el);
        // hidden: done when it is shown (a class / style change)
        hit = cs.display === "none" ? HIDDEN : (() => {
          const [add, inner] = decide(el, cs, ctx);
          // only an element that animates its colours needs "no transition" while they change
          return { add, inner, nt: add.length > 0 && cs.transitionDuration !== "0s" };
        })();
        if (seen.size > 30000) seen.clear();
        seen.set(key, hit);
      }
      if (hit === HIDDEN) continue;
      const inner = el === document.body ? PAGE : hit.inner;   // the page itself is the dark page
      if (hit.add.length) job.plan.push([el, hit.add, hit.nt]);
      if (inner !== ctx) ctxMap.set(el, inner); else ctxMap.delete(el);
      let i = el.childElementCount;
      for (let c = el.lastElementChild; c; c = c.previousElementSibling) { i--; job.stack.push([c, inner, id, i, c === el.lastElementChild]); }
      // out of time: the first slice of a job is drawn now (the top of the page); the rest is only
      // read in later slices and drawn at the end, so reading never waits for a fresh style pass
      if ((n & 127) === 0 && performance.now() - t0 > limit) {
        if (!job.first) { job.first = true; write(job); }
        slice(); account(t0, n); return;
      }
    }
    write(job); jobs.shift();
  }
  account(t0, n);
}
function write(job) {
  flushRules();
  job.plan.forEach(([el, add, nt]) => {
    if (hasOurs(el)) clearOurs(el);                    // a later pass over the same element wins
    if (nt) { el.classList.add(NT, ...add); ntWait.add(el); } else el.classList.add(...add);
  });
  job.plan = [];
  requestAnimationFrame(() => requestAnimationFrame(dropNt));
}
function slice() {
  if (slicing) return;
  slicing = true;
  setTimeout(() => {
    slicing = false;
    if (!active) { jobs.length = 0; return; }
    try { pump(performance.now(), 12); } catch (e) { console.warn("[dark]", e); jobs.length = 0; }
    if (mo) mo.takeRecords();                        // our own writes: nothing to redo
  }, 0);
}
function account(t0, n) {
  const ms = performance.now() - t0;
  stat.runs++; stat.els += n; stat.ms += ms; stat.maxMs = Math.max(stat.maxMs, ms);
}
function dropNt() {
  if (!ntWait.size) return;
  ntWait.forEach(e => { if (e.classList) { e.classList.remove(NT); if (!e.getAttribute("class")) e.removeAttribute("class"); } });
  ntWait.clear();
  if (mo) mo.takeRecords();                          // our own class changes: nothing to redo
}

function onMutate(records) {
  if (!active) return;
  const roots = new Set();
  for (const r of records) {
    if (r.type === "childList") r.addedNodes.forEach(n => { if (n.nodeType === 1) roots.add(n); });
    else if (r.target.nodeType === 1) roots.add(r.target);
  }
  // a root inside another root is done with it
  const list = Array.from(roots).filter(n => {
    for (let p = n.parentElement; p; p = p.parentElement) if (roots.has(p)) return false;
    return true;
  });
  try { run(list); } catch (e) { console.warn("[dark]", e); }
  mo.takeRecords();                                  // drop the records our own writes made
}

function start() {
  if (active || !document.body) return;
  active = true;
  let st = document.getElementById("mes-dk-rules");
  if (!st) {
    st = document.createElement("style"); st.id = "mes-dk-rules";
    st.textContent = `@media screen{html.mes-dark .${NT},html.mes-dark .${NT}::before,html.mes-dark .${NT}::after{transition:none !important}}`;
    document.head.appendChild(st);
  }
  media = st.sheet.cssRules[0];                      // a restart keeps the rules made before
  forget();
  if (!headMo) {
    headMo = new MutationObserver((rs) => { if (rs.some(r => !(r.target === st || st.contains(r.target)))) forget(); });
    headMo.observe(document.head, { childList: true, subtree: true, characterData: true });
  }
  mo = new MutationObserver(onMutate);
  try { run([document.body]); } catch (e) { console.warn("[dark]", e); }
  mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["style", "class"] });
}
function stop() {
  if (!active) return;
  active = false;
  if (mo) { mo.disconnect(); mo = null; }
  document.querySelectorAll(`[class*="${PRE}"]`).forEach(e => { clearOurs(e); e.classList.remove(NT); });
  ntWait.clear();
  jobs.length = 0;
}

// on / off with html.mes-dark
export function syncDarkMode() {
  if (typeof document === "undefined") return;
  if (document.documentElement.classList.contains("mes-dark")) start(); else stop();
}

if (typeof document !== "undefined") {
  new MutationObserver(syncDarkMode).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  if (document.body) syncDarkMode();
  else document.addEventListener("DOMContentLoaded", syncDarkMode, { once: true });
}

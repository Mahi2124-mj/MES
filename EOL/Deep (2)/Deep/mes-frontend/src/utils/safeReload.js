// 2026-12-07 — SAFE, SMOOTH RELOAD (operator: "jab system me kuchh update hota toh panel screen blink hoti hai aur
// jo page open tha uspar koi work unsaved tha toh wo sab remove ho jata hai … smooth refresh ho background me aur
// open page par koi effect na pade").
//
// Two things went wrong when a screen reloaded itself (new build, LAN watchdog):
//   1. unsaved work was lost: the reload only waited for "no text box focused + 60 s untouched", so a half-filled
//      form, a drawn signature or an unsaved Shift Allocation was wiped once the operator stepped away;
//   2. the screen blinked: html/body are #0f172a (navy) in index.html, so a light page went navy, then blank, then
//      came back piece by piece.
// Now every automatic reload goes through safeReload():
//   * it never runs while the page has unsaved work (typed text, a ticked box, a drawn signature, a drag-and-drop,
//     a changed drop-down, a playing video, or a page that says so through window.__mesUnsaved()); that work counts
//     as saved once a save request succeeds after it, and as left once the operator moves to another page;
//   * it keeps the last picture on screen ("freeze frame", see index.html) while the new version loads underneath,
//     then fades it out — same page, same scroll position, same background colour.
// Pages need nothing for this; window.__mesUnsaved is optional for a page that knows better.

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);
// Requests the app sends by itself (no operator action) must never count as "saved".
const BACKGROUND_RE = /\/api\/(auth\/|ping|devices\/checkin|ui-timing|push\/|notifications\/seen)/;
const SAVE_GESTURE_MS = 20000;      // a save counts only if the operator touched the page shortly before it
const SELECT_TTL_MS = 15 * 60000;   // a changed drop-down alone (often a filter) stops blocking after 15 min idle
const FREEZE_KEY = "mes_freeze";
const FREEZE_MAX_CHARS = 3_000_000;

let hard = false;          // typed / ticked / drawn / dropped since the last save or page change
let soft = false;          // only a drop-down changed
let lastGesture = 0;       // last pointer / key from the operator
let lastEdit = 0;          // last edit of any kind
let installed = false;

const now = () => Date.now();

function searchLike(el) {
  const t = (el.getAttribute("type") || "text").toLowerCase();
  if (t === "search" || t === "date" || t === "month" || t === "time" || t === "range" || t === "color") return true;
  const s = `${el.getAttribute("placeholder") || ""} ${el.getAttribute("aria-label") || ""} ${el.getAttribute("name") || ""}`;
  return /search|filter|find|dd-mm|yyyy/i.test(s) || !!el.closest?.("[role=search],[data-no-unsaved]");
}

function onEdit(e) {
  const el = e.target;
  if (!el || !el.tagName) return;
  if (el.closest?.("[data-no-unsaved]")) return;
  const tag = el.tagName;
  if (tag === "TEXTAREA" || el.isContentEditable) { hard = true; lastEdit = now(); return; }
  if (tag === "SELECT") { soft = true; lastEdit = now(); return; }
  if (tag === "INPUT") {
    if (el.readOnly || searchLike(el)) return;
    const t = (el.getAttribute("type") || "text").toLowerCase();
    if (t === "button" || t === "submit" || t === "reset" || t === "hidden" || t === "file") return;
    hard = true; lastEdit = now();
  }
}

function onPointer(e) {
  lastGesture = now();
  const el = e.target;
  if (el && el.closest?.("[data-mes-draw]")) { hard = true; lastEdit = now(); }   // signature pads
}

function onDrop() { hard = true; lastEdit = now(); }

/** The work on this page is saved (a save request succeeded) or left (another page). */
export function markClean() { hard = false; soft = false; }

function watchDoc(doc) {
  if (!doc || doc.__mesUnsavedWatched) return;
  try {
    doc.__mesUnsavedWatched = true;
    doc.addEventListener("input", onEdit, true);
    doc.addEventListener("change", onEdit, true);
    doc.addEventListener("pointerdown", onPointer, { capture: true, passive: true });
    doc.addEventListener("keydown", () => { lastGesture = now(); }, { capture: true, passive: true });
    doc.addEventListener("drop", onDrop, true);
  } catch { /* cross-origin frame */ }
}

function focusedField(doc, depth = 0) {
  try {
    const a = doc.activeElement;
    if (!a) return false;
    if (a.tagName === "IFRAME" && depth < 2) {
      try { return focusedField(a.contentDocument, depth + 1); } catch { return true; }   // can't see inside: assume busy
    }
    return a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT" || a.isContentEditable;
  } catch { return false; }
}

function mediaPlaying() {
  try {
    for (const v of document.querySelectorAll("video, audio")) {
      if (!v.paused && !v.ended && v.readyState > 2) return true;
    }
  } catch { /* ignore */ }
  return false;
}

/** True while an automatic reload would cost the operator something. */
export function hasUnsavedWork() {
  if (hard) return true;
  if (soft && now() - lastEdit < SELECT_TTL_MS) return true;
  if (focusedField(document)) return true;
  if (mediaPlaying()) return true;
  try { if (typeof window.__mesUnsaved === "function" && window.__mesUnsaved()) return true; } catch { /* ignore */ }
  return false;
}

/** Milliseconds since the operator last touched the page. */
export const idleMs = () => now() - Math.max(lastGesture, lastEdit);

function pageBackground() {
  try {
    for (const el of [document.body, document.documentElement]) {
      const c = getComputedStyle(el).backgroundColor;
      if (c && !/rgba\(0, 0, 0, 0\)|transparent/.test(c)) return c;
    }
  } catch { /* ignore */ }
  return "";
}

// The page as it is on screen, without scripts, frames, media or ids (the new app mounts on #root).
function snapshot() {
  const clone = document.body.cloneNode(true);
  clone.querySelectorAll("script, iframe, video, audio, object, embed, noscript, #mes-freeze").forEach(n => n.remove());
  // canvases come out blank in a clone: carry small ones over as pictures
  const live = document.body.querySelectorAll("canvas");
  const copies = clone.querySelectorAll("canvas");
  copies.forEach((c, i) => {
    const src = live[i];
    let img = null;
    try {
      if (src && src.width * src.height <= 1_500_000) {
        img = document.createElement("img");
        img.src = src.toDataURL("image/webp", 0.7);
        img.style.cssText = src.style.cssText;
        img.width = src.clientWidth; img.height = src.clientHeight;
      }
    } catch { img = null; }       // tainted canvas
    if (img) c.replaceWith(img); else c.remove();
  });
  clone.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
  clone.querySelectorAll("[autofocus]").forEach(n => n.removeAttribute("autofocus"));
  return clone.innerHTML;
}

/**
 * Reload the page without losing anything and without a blink.  Returns false (and does nothing) while the page
 * has unsaved work.  `to` = URL to load instead of reloading (a page change).
 */
export function safeReload({ to = null, freeze = true } = {}) {
  if (!to && hasUnsavedWork()) return false;
  const state = { at: now(), path: to ? null : location.pathname + location.search, bg: pageBackground(),
                  sx: scrollX, sy: scrollY, w: document.documentElement.clientWidth, html: "" };
  if (freeze && !to) {
    try {
      const h = snapshot();
      if (h.length <= FREEZE_MAX_CHARS) state.html = h;
    } catch { /* keep the colour hand-off at least */ }
  }
  try { sessionStorage.setItem(FREEZE_KEY, JSON.stringify(state)); }
  catch {
    try { state.html = ""; sessionStorage.setItem(FREEZE_KEY, JSON.stringify(state)); } catch { /* ignore */ }
  }
  if (to) location.assign(to); else location.reload();
  return true;
}

/** Start watching for unsaved work (once, at boot). */
export function installUnsavedTracker() {
  if (installed) return;
  installed = true;
  // read-only handle for support / tests: window.__mesSafeReload.hasUnsavedWork()
  try { window.__mesSafeReload = { hasUnsavedWork, idleMs, safeReload }; } catch { /* ignore */ }
  watchDoc(document);
  // same-origin frames (the Hourly Sheet, PEFF sheets) get the same watch when they load
  window.addEventListener("load", (e) => {
    const t = e.target;
    if (t && t.tagName === "IFRAME") { try { watchDoc(t.contentDocument); } catch { /* cross-origin */ } }
  }, true);
  // a save the operator asked for clears the page's unsaved work
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    let url = "";
    try { url = String((input && input.url) || input || ""); } catch { url = ""; }
    const api = url.includes("/api/");
    if (api) { try { window.__mesLastApiTry = now(); } catch { /* ignore */ } }   // LAN watchdog (App.jsx)
    const res = await nativeFetch(input, init);
    try {
      if (api && res.ok) window.__mesLastApiOk = now();
      const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      if (res.ok && MUTATING.has(method) && !BACKGROUND_RE.test(url) && now() - lastGesture < SAVE_GESTURE_MS) {
        markClean();
      }
    } catch { /* ignore */ }
    return res;
  };
  // moving to another page leaves the old page's work behind on purpose
  let path = location.pathname;
  const changed = () => { if (location.pathname !== path) { path = location.pathname; markClean(); } };
  for (const k of ["pushState", "replaceState"]) {
    const orig = history[k].bind(history);
    history[k] = function (...args) { const r = orig(...args); changed(); window.dispatchEvent(new Event("mes:navigate")); return r; };
  }
  window.addEventListener("popstate", () => { changed(); window.dispatchEvent(new Event("mes:navigate")); });
}

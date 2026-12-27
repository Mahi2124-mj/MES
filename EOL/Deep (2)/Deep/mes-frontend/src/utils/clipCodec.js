// 2026-12-07 — H.265 CLIP FALLBACK.  Copy-mode clips keep the camera's own format, and most cameras record
// H.265.  A browser without H.265 support (many PCs) cannot show those clips and the players only retried
// the same URL.  This file, installed once at boot, makes every clip player work on such a device without
// touching the players:
//   * a device that cannot play H.265 (canPlayType) gets `h264=1` added to every clip URL it loads — the
//     server then sends an H.264 copy (routers/clip_archive.py h264_version, made once and cached);
//   * a device that says it can, but fails to decode a clip that does exist (checked with a 1-byte
//     request, so a missing clip / 404 never counts), is remembered (localStorage) and switched the same way;
//   * a device that plays H.265 is not affected at all (URLs unchanged).
// Only the clip endpoints are touched: /api/lines/{id}/cycle-video, /api/submachines/{id}/cycle-video,
// /api/clip-archive/video.

const CLIP_RE = /\/api\/(lines\/\d+\/cycle-video|submachines\/\d+\/cycle-video|clip-archive\/video)(\?|$)/;
const HAS_FLAG_RE = /[?&]h264=1(&|$)/;
const BAD_KEY = "mes_hevc_bad";

let hevc = null;            // null = not checked yet

function detect() {
  try { if (localStorage.getItem(BAD_KEY) === "1") return false; } catch { /* storage blocked */ }
  try {
    const v = document.createElement("video");
    const a = v.canPlayType('video/mp4; codecs="hvc1.1.6.L120.90"');
    const b = v.canPlayType('video/mp4; codecs="hev1.1.6.L120.90"');
    return !!(a || b);
  } catch { return false; }
}

export function hevcPlayable() {
  if (hevc === null) hevc = detect();
  return hevc;
}

/** The URL a clip player should load on this device. */
export function clipUrl(u) {
  try {
    if (typeof u !== "string" || !CLIP_RE.test(u) || HAS_FLAG_RE.test(u) || hevcPlayable()) return u;
    return u + (u.includes("?") ? "&" : "?") + "h264=1";
  } catch { return u; }
}

let installed = false;

export function installClipCodecFallback() {
  if (installed) return;
  installed = true;
  try { window.__mesClipCodec = { hevcPlayable, clipUrl }; } catch { /* ignore */ }
  // every way a player sets a source: video.src = …, <source src>, setAttribute("src", …)
  const patch = (proto) => {
    try {
      const d = Object.getOwnPropertyDescriptor(proto, "src");
      if (!d || !d.set || !d.configurable) return;
      Object.defineProperty(proto, "src", {
        configurable: true, enumerable: d.enumerable, get: d.get,
        set(v) { d.set.call(this, clipUrl(v)); },
      });
    } catch { /* leave the browser's own */ }
  };
  patch(HTMLMediaElement.prototype);
  patch(HTMLSourceElement.prototype);
  try {
    const setAttr = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function (name, value) {
      if ((this instanceof HTMLMediaElement || this instanceof HTMLSourceElement)
          && String(name).toLowerCase() === "src") value = clipUrl(String(value));
      return setAttr.call(this, name, value);
    };
  } catch { /* ignore */ }
  // a clip that exists but does not decode here → H.264 from now on (this device)
  document.addEventListener("error", (e) => {
    const el = e.target && e.target.tagName === "SOURCE" ? e.target.parentElement : e.target;
    if (!el || !(el instanceof HTMLMediaElement)) return;
    const src = el.currentSrc || el.getAttribute("src") || "";
    if (!CLIP_RE.test(src) || HAS_FLAG_RE.test(src)) return;
    const code = el.error ? el.error.code : 0;
    if (code && code !== 3 && code !== 4) return;            // 3 = decode, 4 = not supported
    const ctl = typeof AbortController !== "undefined" ? new AbortController() : null;
    fetch(src, { headers: { Range: "bytes=0-0" }, cache: "no-store", signal: ctl ? ctl.signal : undefined })
      .then((r) => {
        const ct = (r.headers.get("content-type") || "").toLowerCase();
        try { ctl && ctl.abort(); } catch { /* ignore */ }
        if ((r.status === 200 || r.status === 206) && ct.includes("video")) {
          try { localStorage.setItem(BAD_KEY, "1"); } catch { /* ignore */ }
          hevc = false;
          try { el.src = clipUrl(src); el.load(); } catch { /* element gone */ }
        }
      })
      .catch(() => { /* offline / aborted: leave it */ });
  }, true);
}

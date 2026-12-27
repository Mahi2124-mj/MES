/**
 * RichText — the OJT training details with BOLD, colour and pictures (2026-11-27).
 *
 * Operator: "slider zone ki OJT me images bhi hai toh image bhi insert honi chahiye, and kuch
 * kuch font/heading bold hai toh usko bold and colour change ka option bhi de de standard data
 * ke OJT tab me".  RichEditor = a writing box with a small bar (Bold, Underline, colours,
 * Picture, Clear format); RichView shows it.  The details are kept as simple HTML; older
 * plain-text details stay plain text and show as before.
 *
 * Only an allow-list survives (the server applies the same list, routers/ojt_records.py
 * rich_html): b / i / u, colour, lists, tables, and pictures stored by Standard Data
 * (/api/standard-data/ojt-image/<key>).  Scripts, links, events and outside pictures are dropped,
 * also from pasted Word / Excel text.  A picture is shrunk here (longest side 1400 px) before
 * it is sent.  Used by Standard Data → OJT (pages/StandardDataPage.jsx) and the OJT sheet
 * (components/OjtRecords.jsx).
 * 2026-11-27 (later, operator): "picture ko free hand resize karne ka option, picture ke edge ya corner ko
 * click karke".  A picked picture gets 8 handles (corners and edges); dragging one sets the picture's
 * width (it keeps its shape), live, between 40 px and the width of the box.
 * 2026-11-27 (later): "picture pe kuchh likhna chahoon toh text box insert karke likh sakoon, text box ka
 * colour bhi change ho, aur jo position standard data OJT me set karoon CIN ke saath attached format me wahi
 * dikhe, user usko hila na de".  "T Text on picture" (PicNote) opens the picked picture large: add text
 * boxes, type, drag them by their ✥ handle, pick the text and box colours and the size.  Apply draws the
 * text INTO the picture (a new stored picture), so it shows exactly there everywhere and nobody can move
 * it.  The original picture and the boxes ride along in the JPEG's comment segment, so the text can be
 * edited again later from Standard Data.  Pictures cannot be dragged around inside the text.
 * 2026-11-27 (later, operator): "height width ratio lock hai usko unlock kar de, picture ki position ko freeze mat
 * kar, jahan chahu wahan set kar sakoon; text box ka size freely adjustable; text colour me white; font size +/−
 * ki range badha de".  Edge handles stretch the width or the height alone, corners both: a new shape is drawn
 * into the picture from its original (note "ar"), so it looks the same everywhere.  ✥ in the middle of a picked
 * picture drags it to any place in the text (a red line shows where it lands); Left / Centre / Right put it on
 * its own line.  On the picture: ⤡ sizes a text box (never smaller than its text), white text and a black box,
 * and the size runs from 8 to 300 in steps of 10 % (A− / A+) or by the slider.
 * 2026-11-27 (later, operator): "is types ke kuchh symbol bhi add karne hai picture pe, editor me picture pe border ka
 * option, aur picture abhi bhi fixed position par hi jaa rahi hai, thoda sa left ya right nahi ho rahi".  On the picture:
 * ✓ ✗ ◯ ▭ and arrows (drawn in like the text, any colour, size and thickness).  The picture row of the bar: a border
 * (colour, thin / medium / thick, drawn into the picture) and ◀ ▶.  ✥ dragged sideways slides the picture freely along
 * its line (a gap on its left, "margin-left: N %", kept by the server too); dragged up or down it moves to another place.
 */
import { useEffect, useRef, useState } from "react";

const TAGS = new Set(["B", "STRONG", "I", "EM", "U", "BR", "DIV", "P", "SPAN", "FONT", "UL", "OL", "LI", "IMG",
                      "TABLE", "THEAD", "TBODY", "TR", "TD", "TH"]);
const VOID = new Set(["BR", "IMG"]);
const DROP = new Set(["SCRIPT", "STYLE", "HEAD", "TITLE", "XML", "TEMPLATE", "IFRAME", "OBJECT", "SVG", "MATH",
                      "NOSCRIPT", "TEXTAREA", "SELECT", "BUTTON", "FRAMESET", "APPLET"]);
const COLOR = /^(#[0-9a-f]{3,8}|rgba?\(\s*[\d.]+%?\s*,\s*[\d.]+%?\s*,\s*[\d.]+%?\s*(,\s*[\d.]+\s*)?\)|[a-z]{3,20})$/i;
const DECO = /^(underline|line-through|none)( (underline|line-through))?$/i;
const STYLE = { color: COLOR, "background-color": COLOR, "font-weight": /^(bold|bolder|normal|[1-9]00)$/i,
                "font-style": /^(italic|normal)$/i, "text-decoration": DECO, "text-decoration-line": DECO,
                "text-align": /^(left|right|center|justify)$/i };
const IMG_RE = /^\/api\/standard-data\/ojt-image\/[0-9a-f]{32}$/;
const IMG_GAP = /^(\d{1,2}(\.\d{1,2})?)%$/;                // a picture's gap on its left, a share of the line
const RICH_RE = /<(b|strong|i|em|u|br|div|p|span|font|img|ul|ol|li|table)\b/i;
const isRich = (s) => RICH_RE.test(String(s || ""));
const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const escA = (s) => esc(s).replace(/"/g, "&quot;");

function attrsOf(t, n) {
  const out = {};
  if (t === "IMG") {
    const src = (n.getAttribute("src") || "").trim();
    if (!IMG_RE.test(src)) return null;
    out.src = src; out.alt = (n.getAttribute("alt") || "").slice(0, 80);
    const w = (n.getAttribute("width") || "").trim();
    if (/^\d+$/.test(w) && +w >= 8 && +w <= 2000) out.width = w;
    (n.getAttribute("style") || "").split(";").forEach(part => {
      const i = part.indexOf(":"); if (i < 0) return;
      const k = part.slice(0, i).trim().toLowerCase(), v = part.slice(i + 1).trim(), m = IMG_GAP.exec(v);
      if (k === "margin-left" && m && +m[1] <= 95) out.style = `margin-left: ${v}`;
    });
    return out;
  }
  if (t === "FONT") { const c = (n.getAttribute("color") || "").trim(); if (COLOR.test(c)) out.color = c; }
  if (t === "TD" || t === "TH") {
    ["colspan", "rowspan"].forEach(k => { const v = (n.getAttribute(k) || "").trim(); if (/^\d+$/.test(v) && +v >= 1 && +v <= 50) out[k] = v; });
  }
  const keep = [];
  (n.getAttribute("style") || "").split(";").forEach(part => {
    const i = part.indexOf(":"); if (i < 0) return;
    const k = part.slice(0, i).trim().toLowerCase(), v = part.slice(i + 1).trim();
    if (STYLE[k] && STYLE[k].test(v)) keep.push(`${k}: ${v}`);
  });
  if (keep.length) out.style = keep.join("; ");
  return out;
}
function walk(node, out) {
  node.childNodes.forEach(n => {
    if (n.nodeType === 3) { out.push(esc(n.nodeValue)); return; }
    if (n.nodeType !== 1) return;
    const t = n.tagName.toUpperCase();
    if (DROP.has(t)) return;
    if (!TAGS.has(t)) { walk(n, out); return; }
    const a = attrsOf(t, n);
    if (a === null) return;
    const tl = t.toLowerCase();
    out.push("<" + tl + Object.entries(a).map(([k, v]) => ` ${k}="${escA(v)}"`).join("") + ">");
    if (!VOID.has(t)) { walk(n, out); out.push(`</${tl}>`); }
  });
}
// the allow-listed HTML of any HTML
function sanitize(html) {
  try {
    const doc = new DOMParser().parseFromString(String(html || ""), "text/html");
    const out = []; walk(doc.body, out); return out.join("");
  } catch { return esc(String(html || "")); }
}
// details as editor HTML: formatted details cleaned, plain text with its line breaks
const toHtml = (v) => (isRich(v) ? sanitize(v) : esc(String(v || "")).replace(/\n/g, "<br>"));
const isBlank = (el) => !el.querySelector("img") && !String(el.textContent || "").replace(/\s+/g, "");

const CSS = `
  .rt-view { line-height:1.55; overflow-wrap:anywhere; }
  .rt-view img, .rt-edit img { max-width:100%; height:auto; vertical-align:top; margin:4px 0; }
  .rt-view table, .rt-edit table { border-collapse:collapse; margin:4px 0; }
  .rt-view td, .rt-view th, .rt-edit td, .rt-edit th { border:1px solid #94a3b8; padding:3px 6px; vertical-align:top; }
  .rt-view ul, .rt-view ol, .rt-edit ul, .rt-edit ol { margin:2px 0; padding-left:26px; }
  .rt-view p, .rt-edit p { margin:0; }
  .rt-wrap { position:relative; }
  .rt-bar { display:flex; flex-wrap:wrap; align-items:center; gap:4px; padding:4px; margin-bottom:4px; background:#f1f5f9;
            border:1px solid #cbd5e1; border-radius:8px; font-family:'Barlow', system-ui, sans-serif; }
  .rt-wrap.rt-onfocus .rt-bar { display:none; }
  .rt-wrap.rt-onfocus:focus-within .rt-bar, .rt-wrap.rt-onfocus.rt-busy .rt-bar { display:flex; }
  .rt-btn { min-width:34px; height:34px; padding:0 10px; border:1px solid #cbd5e1; border-radius:6px; background:#fff; color:#0f172a;
            font-size:15px; font-weight:700; cursor:pointer; font-family:inherit; display:inline-flex; align-items:center; justify-content:center; gap:4px; }
  .rt-btn:hover { background:#eff6ff; border-color:#93c5fd; }
  .rt-btn:disabled { opacity:.5; cursor:not-allowed; }
  .rt-sw { width:26px; height:26px; min-width:26px; padding:0; border-radius:50%; border:2px solid #fff; box-shadow:0 0 0 1px #94a3b8; cursor:pointer; }
  .rt-sep { width:1px; height:24px; background:#cbd5e1; margin:0 3px; }
  .rt-msg { font-size:12px; font-weight:700; color:#475569; padding:0 4px; }
  .rt-msg.rt-err { color:#b91c1c; }
  .rt-edit { outline:none; overflow-wrap:anywhere; cursor:text; }
  .rt-edit:empty::before { content:attr(data-placeholder); color:#94a3b8; }
  .rt-edit img.rt-picked { outline:3px solid #2563eb; outline-offset:2px; }
  .rt-frame { position:absolute; pointer-events:none; z-index:2; }
  .rt-h { position:absolute; width:18px; height:18px; margin:-9px 0 0 -9px; box-sizing:border-box; background:#fff;
          border:2.5px solid #2563eb; border-radius:4px; pointer-events:auto; touch-action:none; }
  .rt-h::after { content:""; position:absolute; inset:-12px; }
  .rt-h-nw { left:0; top:0; cursor:nwse-resize; } .rt-h-n { left:50%; top:0; cursor:ns-resize; }
  .rt-h-ne { left:100%; top:0; cursor:nesw-resize; } .rt-h-e { left:100%; top:50%; cursor:ew-resize; }
  .rt-h-se { left:100%; top:100%; cursor:nwse-resize; } .rt-h-s { left:50%; top:100%; cursor:ns-resize; }
  .rt-h-sw { left:0; top:100%; cursor:nesw-resize; } .rt-h-w { left:0; top:50%; cursor:ew-resize; }
  .rt-edit img { -webkit-user-drag:none; }
  .pn-ov { position:fixed; inset:0; z-index:10850; background:rgba(15,23,42,.72); display:flex; align-items:flex-start;
           justify-content:center; padding:max(12px, 3vh) 10px 10px; overflow:auto; }
  .pn-card { background:#fff; border-radius:12px; padding:12px; max-width:min(1060px, 100%); box-sizing:border-box;
             box-shadow:0 20px 60px rgba(0,0,0,.35); font-family:'Barlow', system-ui, sans-serif; }
  .pn-bar { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-bottom:10px; }
  .pn-lbl { font-size:12px; font-weight:800; color:#475569; text-transform:uppercase; letter-spacing:.03em; margin-left:4px; }
  .pn-sw { width:28px; height:28px; min-width:28px; padding:0; border-radius:6px; border:2px solid #fff; box-shadow:0 0 0 1px #94a3b8; cursor:pointer;
           font-size:11px; font-weight:800; color:#64748b; }
  .pn-sw.on { box-shadow:0 0 0 3px #2563eb; }
  .pn-stagewrap { overflow:auto; text-align:center; }
  .pn-stage { position:relative; display:inline-block; line-height:0; margin:18px 18px 8px; user-select:none; }
  .pn-stage > img { display:block; max-width:min(980px, calc(100vw - 80px)); max-height:62vh; width:auto; height:auto; -webkit-user-drag:none; }
  .pn-box { position:absolute; min-width:max-content; min-height:max-content; font-family:Arial, Helvetica, sans-serif; font-weight:700; line-height:1.25; padding:.2em .4em;
            border-style:solid; white-space:pre; box-sizing:border-box; cursor:text; user-select:text; text-align:left; }
  .pn-box.on { outline:2px dashed #2563eb; outline-offset:4px; }
  .pn-text { outline:none; min-width:.6em; min-height:1em; }
  .pn-grip, .pn-del { position:absolute; top:-17px; width:30px; height:30px; border-radius:50%; color:#fff; font:700 15px/30px system-ui, sans-serif;
                      text-align:center; padding:0; border:none; touch-action:none; z-index:1; }
  .pn-grip { left:-17px; background:#2563eb; cursor:move; }
  .pn-del { right:-17px; background:#c30010; cursor:pointer; }
  .pn-rs { position:absolute; right:-17px; bottom:-17px; width:30px; height:30px; border-radius:50%; background:#0f766e; color:#fff;
            font:700 16px/30px system-ui, sans-serif; text-align:center; cursor:nwse-resize; touch-action:none; z-index:1; }
  .rt-mv { position:absolute; left:50%; top:50%; width:42px; height:42px; margin:-21px 0 0 -21px; border-radius:50%;
           background:rgba(37,99,235,.92); color:#fff; font:700 21px/42px system-ui, sans-serif; text-align:center;
           pointer-events:auto; touch-action:none; cursor:move; box-shadow:0 2px 8px rgba(0,0,0,.3); }
  .rt-frame.rt-moving { visibility:hidden; }
  .rt-caret { position:absolute; width:3px; background:#dc2626; border-radius:2px; pointer-events:none; z-index:3; }
  .pn-err { color:#b91c1c; font-size:13px; font-weight:700; }
  .rt-picrow { flex-basis:100%; display:flex; flex-wrap:wrap; align-items:center; gap:4px; padding-top:4px; border-top:1px dashed #cbd5e1; }
  .rt-sw.on { box-shadow:0 0 0 3px #2563eb; }
  .rt-sel { height:34px; border:1px solid #cbd5e1; border-radius:6px; background:#fff; font:700 13px 'Barlow', system-ui, sans-serif; padding:0 6px; }
  .pn-sym { position:absolute; cursor:move; touch-action:none; }
  .pn-sym.on { outline:2px dashed #2563eb; outline-offset:3px; }
  .pn-sym > canvas { display:block; pointer-events:none; }
  .pn-symbtn { min-width:36px; font-size:18px; padding:0 6px; }
  .pn-frame { position:absolute; inset:0; pointer-events:none; box-sizing:border-box; }
  .rt-size { position:absolute; left:0; top:100%; margin-top:14px; background:#2563eb; color:#fff; font:700 12px/1 'Barlow', system-ui, sans-serif;
             padding:4px 7px; border-radius:5px; white-space:nowrap; }
  @media print { .rt-bar { display:none !important; } }
`;
let cssDone = false;
function injectCss() {
  if (cssDone || typeof document === "undefined") return;
  const s = document.createElement("style"); s.setAttribute("data-richtext", ""); s.textContent = CSS;
  document.head.appendChild(s); cssDone = true;
}

export function RichView({ value, className = "", style }) {
  injectCss();
  if (!isRich(value)) return <div className={"rt-view " + className} style={{ whiteSpace: "pre-wrap", ...style }}>{value}</div>;
  return <div className={"rt-view " + className} style={style} dangerouslySetInnerHTML={{ __html: sanitize(value) }} />;
}

const COLOURS = [["Black", "#000000"], ["Red", "#dc2626"], ["Blue", "#1d4ed8"], ["Green", "#15803d"],
                 ["Orange", "#ea580c"], ["Purple", "#7c3aed"]];
const SIZES = [["S", 260], ["M", 480], ["L", 0]];
const HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
const MIN_W = 40, MAX_W = 2000;

// a picture file -> a data URL: longest side 1400 px, PNG kept when small, else JPEG
async function shrink(file, max = 1400) {
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(new Error("Not a picture")); i.src = url; });
    const k = Math.min(1, max / Math.max(img.naturalWidth || 1, img.naturalHeight || 1));
    const c = document.createElement("canvas");
    c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
    const ctx = c.getContext("2d");
    if (file.type === "image/png") {
      ctx.drawImage(img, 0, 0, c.width, c.height);
      const d = c.toDataURL("image/png");
      if (d.length < 700000) return d;
    }
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, c.width, c.height); ctx.drawImage(img, 0, 0, c.width, c.height);
    let q = 0.85, d = c.toDataURL("image/jpeg", q);
    while (d.length > 1900000 && q > 0.4) { q -= 0.15; d = c.toDataURL("image/jpeg", q); }
    return d;
  } finally { URL.revokeObjectURL(url); }
}

// ── text on a picture (PicNote) and the picture's own shape ─────────────────────
// A picture MES made (text drawn in, or its shape changed) is a JPEG whose comment segment
// carries {base, ar, boxes}: the original picture, the shape (width / height, null = its own)
// and the text boxes.  Every new version is drawn again from the original, so nothing blurs.
const NOTE_TAG = "OJTNOTE:";
const TEXT_COLOURS = [...COLOURS, ["Yellow", "#facc15"], ["White", "#ffffff"]];
// symbols: kind, button, name, colour, first size (share of the picture width), thickness
const SYMBOLS = [["tick", "✓", "Tick", "#15803d", 0.16, 0.022], ["cross", "✗", "Cross", "#dc2626", 0.16, 0.022],
                 ["ring", "◯", "Circle", "#dc2626", 0.2, 0.008], ["rect", "▭", "Rectangle", "#dc2626", 0.24, 0.008],
                 ["ar", "→", "Arrow right", "#facc15", 0.2, 0], ["al", "←", "Arrow left", "#facc15", 0.2, 0],
                 ["au", "↑", "Arrow up", "#facc15", 0.2, 0], ["ad", "↓", "Arrow down", "#facc15", 0.2, 0]];
const KINDS = new Set(["t", ...SYMBOLS.map(x => x[0])]);
const isArrow = (k) => /^a[rlud]$/.test(k);
const BORDERS = [["None", ""], ["Black", "#000000"], ["Red", "#dc2626"], ["Green", "#15803d"], ["Blue", "#1d4ed8"], ["Yellow", "#facc15"]];
const THICK = [["Thin", 2], ["Medium", 4], ["Thick", 7]];        // on screen, at the picture's size then
const BOX_COLOURS = [["None", ""], ["White", "#ffffff"], ["Yellow", "#fef08a"], ["Green", "#bbf7d0"], ["Blue", "#bfdbfe"],
                     ["Pink", "#fecdd3"], ["Black", "#000000"]];
const S_MIN = 0.008, S_MAX = 0.3;                         // font size as a share of the picture width
const L_MIN = 0.002;                                      // a symbol's line, the thinnest
const OUT_MAX = 1400;                                     // longest side of a drawn picture
const HEX = /^#[0-9a-f]{6}$/i;
const clamp = (v, a, b) => Math.min(b, Math.max(a, Number(v) || 0));
const cleanBox = (b) => {
  const k = KINDS.has(b.k) ? b.k : "t", sym = k !== "t";
  return { k, x: clamp(b.x, 0, 1), y: clamp(b.y, 0, 1), s: clamp(b.s, sym ? L_MIN : S_MIN, S_MAX) || 0.05,
           w: clamp(b.w, sym ? 0.01 : 0, 1), h: clamp(b.h, sym ? 0.01 : 0, 1),
           t: sym ? "" : String(b.t || "").slice(0, 300), c: HEX.test(b.c) ? b.c : "#dc2626", bg: !sym && HEX.test(b.bg) ? b.bg : "" };
};
const cleanBd = (d) => (d && HEX.test(d.c) && Number(d.w) > 0 ? { c: d.c, w: clamp(d.w, 0.0005, 0.08) } : null);
const kept = (b) => b.k !== "t" || b.t.trim();            // an empty text box is dropped, a symbol never
const cleanAr = (v) => { const n = Number(v); return n > 0.05 && n < 20 ? n : null; };
function withNote(dataUrl, note) {
  const bin = atob(dataUrl.split(",")[1] || "");
  const src = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) src[i] = bin.charCodeAt(i);
  const txt = new TextEncoder().encode(NOTE_TAG + JSON.stringify(note));
  if (src[0] !== 0xFF || src[1] !== 0xD8 || txt.length > 65000) return dataUrl;
  const seg = new Uint8Array(4 + txt.length), len = txt.length + 2;
  seg[0] = 0xFF; seg[1] = 0xFE; seg[2] = len >> 8; seg[3] = len & 255; seg.set(txt, 4);
  const out = new Uint8Array(src.length + seg.length);
  out.set(src.subarray(0, 2), 0); out.set(seg, 2); out.set(src.subarray(2), 2 + seg.length);
  let s = "";
  for (let i = 0; i < out.length; i += 0x8000) s += String.fromCharCode.apply(null, out.subarray(i, i + 0x8000));
  return "data:image/jpeg;base64," + btoa(s);
}
async function readNote(url) {
  try {
    const b = new Uint8Array(await (await fetch(url)).arrayBuffer());
    if (b[0] !== 0xFF || b[1] !== 0xD8) return null;
    for (let i = 2; i + 4 < b.length && b[i] === 0xFF;) {
      const m = b[i + 1], len = (b[i + 2] << 8) | b[i + 3];
      if (m === 0xDA) break;                                    // the picture data starts: no note
      if (m === 0xFE) {
        const t = new TextDecoder().decode(b.subarray(i + 4, i + 2 + len));
        if (t.startsWith(NOTE_TAG)) {
          const n = JSON.parse(t.slice(NOTE_TAG.length));
          if (n && IMG_RE.test(String(n.base || "")) && Array.isArray(n.boxes))
            return { base: n.base, ar: cleanAr(n.ar), boxes: n.boxes.slice(0, 40).map(cleanBox), bd: cleanBd(n.bd) };
        }
      }
      i += 2 + len;
    }
  } catch { /* not a picture of ours */ }
  return null;
}
const loadImg = (src) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(new Error("The picture did not load")); i.src = src; });
// the size a text box takes on a picture W wide: fs and padding from its share, at least its text
function boxGeo(ctx, b, W, H) {
  const fs = b.s * W, lines = b.t.replace(/\n+$/, "").split("\n");
  ctx.font = `bold ${fs}px Arial, Helvetica, sans-serif`;
  const padX = 0.4 * fs, padY = 0.2 * fs, lh = 1.25 * fs, bw = Math.max(2 * W / 1000, 0.08 * fs);
  const tw = Math.max(...lines.map(l => ctx.measureText(l).width));
  return { fs, lines, padX, padY, lh, bw, x: b.x * W, y: b.y * H,
           w: Math.max(tw + 2 * padX + 2 * bw, b.w * W), h: Math.max(lines.length * lh + 2 * padY + 2 * bw, b.h * H) };
}
// a symbol in the box x, y, w, h of a picture W wide (the same drawing on screen and in the picture)
function drawSym(ctx, b, x, y, w, h, W) {
  ctx.save(); ctx.lineCap = "round"; ctx.lineJoin = "round";
  const m = Math.min(w, h), dark = "rgba(0,0,0,.8)";
  if (b.k === "ring" || b.k === "rect") {
    const t = clamp(b.s * W, 1, m / 2.5);
    ctx.lineWidth = t; ctx.strokeStyle = b.c;
    if (b.k === "ring") {
      ctx.beginPath(); ctx.ellipse(x + w / 2, y + h / 2, Math.max(0.5, w / 2 - t / 2), Math.max(0.5, h / 2 - t / 2), 0, 0, Math.PI * 2); ctx.stroke();
    } else { ctx.lineJoin = "miter"; ctx.strokeRect(x + t / 2, y + t / 2, Math.max(0, w - t), Math.max(0, h - t)); }
  } else if (b.k === "tick" || b.k === "cross") {
    const t = clamp(b.s * W, 1, m / 3), o = Math.max(1, t * 0.2), p = t / 2 + o, path = new Path2D();
    if (b.k === "tick") { path.moveTo(x + p, y + h * 0.55); path.lineTo(x + w * 0.38, y + h - p); path.lineTo(x + w - p, y + p); }
    else { path.moveTo(x + p, y + p); path.lineTo(x + w - p, y + h - p); path.moveTo(x + w - p, y + p); path.lineTo(x + p, y + h - p); }
    ctx.strokeStyle = dark; ctx.lineWidth = t + 2 * o; ctx.stroke(path);
    ctx.strokeStyle = b.c; ctx.lineWidth = t; ctx.stroke(path);
  } else if (isArrow(b.k)) {                                   // drawn pointing right, turned
    const v = b.k === "au" || b.k === "ad", L = v ? h : w, B = v ? w : h;
    if (b.k === "ar") ctx.translate(x, y);
    else if (b.k === "al") { ctx.translate(x + w, y + h); ctx.rotate(Math.PI); }
    else if (b.k === "ad") { ctx.translate(x + w, y); ctx.rotate(Math.PI / 2); }
    else { ctx.translate(x, y + h); ctx.rotate(-Math.PI / 2); }
    const o = Math.max(1, Math.min(L, B) * 0.035), e = o / 2, hx = L * 0.55, sh = B * 0.2, path = new Path2D();
    path.moveTo(e, B / 2 - sh); path.lineTo(hx, B / 2 - sh); path.lineTo(hx, e); path.lineTo(L - e, B / 2);
    path.lineTo(hx, B - e); path.lineTo(hx, B / 2 + sh); path.lineTo(e, B / 2 + sh); path.closePath();
    ctx.fillStyle = b.c; ctx.fill(path); ctx.lineJoin = "miter"; ctx.lineWidth = o; ctx.strokeStyle = dark; ctx.stroke(path);
  }
  ctx.restore();
}
// draw base (in shape ar) + the text boxes and symbols + the border bd; a JPEG data URL carrying the note
async function compose(base, boxes, ar, bd = null) {
  const im = await loadImg(base);
  let W = im.naturalWidth, H = ar ? W / ar : im.naturalHeight;
  const k = Math.min(1, OUT_MAX / Math.max(W, H)); W = Math.max(1, Math.round(W * k)); H = Math.max(1, Math.round(H * k));
  const c = document.createElement("canvas"); c.width = W; c.height = H;
  const ctx = c.getContext("2d");
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H); ctx.drawImage(im, 0, 0, W, H);
  const keep = boxes.filter(kept);
  for (const b of keep) {
    if (b.k !== "t") { drawSym(ctx, b, b.x * W, b.y * H, b.w * W, b.h * H, W); continue; }
    const g = boxGeo(ctx, b, W, H);
    if (b.bg) {
      ctx.fillStyle = b.bg; ctx.fillRect(g.x, g.y, g.w, g.h);
      ctx.lineWidth = g.bw; ctx.strokeStyle = b.c; ctx.strokeRect(g.x + g.bw / 2, g.y + g.bw / 2, g.w - g.bw, g.h - g.bw);
    }
    ctx.fillStyle = b.c; ctx.textBaseline = "middle";
    g.lines.forEach((l, i) => ctx.fillText(l, g.x + g.bw + g.padX, g.y + g.bw + g.padY + g.lh * (i + 0.5)));
  }
  const frame = cleanBd(bd);
  if (frame) {
    const t = Math.max(1, frame.w * W);
    ctx.lineWidth = t; ctx.strokeStyle = frame.c; ctx.lineJoin = "miter"; ctx.strokeRect(t / 2, t / 2, W - t, H - t);
  }
  let q = 0.9, d = c.toDataURL("image/jpeg", q);
  while (d.length > 1800000 && q > 0.45) { q -= 0.15; d = c.toDataURL("image/jpeg", q); }
  return withNote(d, { v: 3, base, ar: ar || null, bd: frame,
                       boxes: keep.map(({ k, x, y, s, w, h, t, c: col, bg }) => ({ k, x, y, s, w, h, t, c: col, bg })) });
}
// a symbol on the PicNote stage, drawn by drawSym
function SymView({ b, w, h, W }) {
  const ref = useRef(null);
  useEffect(() => {
    const c = ref.current; if (!c) return;
    const r = window.devicePixelRatio || 1;
    c.width = Math.max(1, Math.round(w * r)); c.height = Math.max(1, Math.round(h * r));
    const ctx = c.getContext("2d"); ctx.setTransform(r, 0, 0, r, 0, 0); ctx.clearRect(0, 0, w, h);
    drawSym(ctx, b, 0, 0, w, h, W);
  }, [b, w, h, W]);
  return <canvas ref={ref} style={{ width: w, height: h }} />;
}

function PicNote({ src, onImage, onDone, onClose }) {
  const [base, setBase] = useState(null);
  const [ar, setAr] = useState(null);                // the picture's shape (null = its own)
  const [bd, setBd] = useState(null);               // its border (kept as it is; set from the bar)
  const [boxes, setBoxes] = useState(null);         // [{id, k, x, y, s, w, h, t, c, bg}] — shares of the picture
  const [sel, setSel] = useState(null);
  const [dim, setDim] = useState(null);             // the picture's size on screen
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const stage = useRef(null), img = useRef(null), texts = useRef({}), els = useRef({}), mv = useRef(null), nextId = useRef(1);
  useEffect(() => {
    let alive = true;
    readNote(src).then(n => {
      if (!alive) return;
      setBase(n ? n.base : src); setAr(n ? n.ar : null); setBd(n ? n.bd : null);
      setBoxes((n ? n.boxes : []).map(b => ({ ...b, id: nextId.current++ })));
    });
    return () => { alive = false; };
  }, [src]);
  // the picture on screen, in its shape, fitted to the window
  const measure = () => {
    const i = img.current; if (!i || !i.naturalWidth) return;
    const r = ar || i.naturalWidth / i.naturalHeight;
    const maxW = Math.min(980, window.innerWidth - 80), maxH = window.innerHeight * 0.62;
    const w = Math.max(40, Math.min(maxW, Math.max(i.naturalWidth, 600), maxH * r));
    setDim({ w, h: w / r });
  };
  useEffect(() => { window.addEventListener("resize", measure); return () => window.removeEventListener("resize", measure); });
  const upd = (id, p) => setBoxes(bs => bs.map(b => (b.id === id ? { ...b, ...p } : b)));
  const cur = (boxes || []).find(b => b.id === sel) || null;
  const sym = !!cur && cur.k !== "t";
  const addBox = () => {
    const id = nextId.current++;
    setBoxes(bs => [...bs, { id, k: "t", x: 0.08, y: 0.08, s: 0.05, w: 0, h: 0, t: "Text", c: "#dc2626", bg: "#ffffff" }]);
    setSel(id);
    requestAnimationFrame(() => {                   // type straight away: the word "Text" selected
      const el = texts.current[id]; if (!el) return;
      el.focus(); const r = document.createRange(); r.selectNodeContents(el);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    });
  };
  // a symbol in the middle of the picture: square on screen (arrows 1.6 : 1)
  const addSym = ([k, , , c, size, s]) => {
    if (!dim) return;
    const id = nextId.current++, q = dim.w / dim.h;
    let w = size, h = size * q;
    if (k === "ar" || k === "al") h = size * q / 1.6;
    if (k === "au" || k === "ad") w = size / 1.6;
    if (h > 0.9) { w = w * 0.9 / h; h = 0.9; }
    const off = (((boxes || []).filter(b => b.k !== "t").length % 6) - 2.5) * 0.06;   // not on top of the last one
    setBoxes(bs => [...bs, { id, k, x: clamp(0.5 - w / 2 + off, 0, 1 - w), y: clamp(0.5 - h / 2 + off, 0, 1 - h), s: s || 0.01, w, h, t: "", c, bg: "" }]);
    setSel(id);
  };
  const delBox = (id) => { delete texts.current[id]; delete els.current[id]; setBoxes(bs => bs.filter(b => b.id !== id)); setSel(null); };
  const sMin = sym ? L_MIN : S_MIN;
  const setSize = (s) => cur && upd(cur.id, { s: clamp(Math.round(s * 1000) / 1000, sMin, S_MAX) });
  // ✥ (or a symbol itself) moves; ⤡ sets the width / height (a text box never smaller than its text)
  const startDrag = (e, b, kind) => {
    e.preventDefault(); e.stopPropagation();
    setSel(b.id);
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* old browser */ }
    const el = els.current[b.id], st = stage.current;
    const z = (st.offsetWidth && st.getBoundingClientRect().width / st.offsetWidth) || 1;
    mv.current = { kind, id: b.id, pid: e.pointerId, x: e.clientX, y: e.clientY, bx: b.x, by: b.y, z, sym: b.k !== "t",
                   bw: el ? el.offsetWidth : 0, bh: el ? el.offsetHeight : 0 };
  };
  const doDrag = (e) => {
    const m = mv.current; if (!m || m.pid !== e.pointerId || !dim) return;
    e.preventDefault();
    const dx = (e.clientX - m.x) / m.z, dy = (e.clientY - m.y) / m.z, mn = m.sym ? 0.02 : 0;
    if (m.kind === "move") upd(m.id, { x: clamp(m.bx + dx / dim.w, 0, Math.max(0, 1 - m.bw / dim.w)), y: clamp(m.by + dy / dim.h, 0, Math.max(0, 1 - m.bh / dim.h)) });
    else upd(m.id, { w: clamp((m.bw + dx) / dim.w, mn, 1 - m.bx), h: clamp((m.bh + dy) / dim.h, mn, 1 - m.by) });
  };
  const endDrag = (e) => { const m = mv.current; if (m && m.pid === e.pointerId) mv.current = null; };
  const apply = async () => {
    const keep = (boxes || []).filter(kept);
    if (!keep.length && !ar && !bd) { onDone(base !== src ? base : null); return; }   // nothing drawn, own shape: the plain picture
    setBusy(true); setErr("");
    try {
      const url = await onImage(await compose(base, keep, ar, bd));
      if (!IMG_RE.test(String(url || ""))) throw new Error("Picture not saved");
      onDone(url);
    } catch (e) { setErr(String((e && e.message) || "Picture not saved").slice(0, 120)); }
    finally { setBusy(false); }
  };
  const sz = cur ? Math.round(cur.s * 1000) : 50;
  const noTap = (e) => e.preventDefault();
  const handles = (b) => <>
    <span className="pn-grip" data-pn-grip title="Drag to move" onPointerDown={e => startDrag(e, b, "move")}
          onPointerMove={doDrag} onPointerUp={endDrag} onPointerCancel={endDrag}>✥</span>
    <button type="button" className="pn-del" data-pn-del title="Remove it" onPointerDown={e => e.stopPropagation()} onClick={() => delBox(b.id)}>✕</button>
    <span className="pn-rs" data-pn-resize title="Drag to change the size" onPointerDown={e => startDrag(e, b, "size")}
          onPointerMove={doDrag} onPointerUp={endDrag} onPointerCancel={endDrag}>⤡</span>
  </>;
  return (
    <div className="pn-ov" role="dialog" aria-label="Text and symbols on picture" data-picnote>
      <div className="pn-card">
        <div className="pn-bar">
          <b style={{ fontSize: 17, color: "#0f172a", marginRight: 6 }}>T Text &amp; symbols</b>
          <button type="button" className="rt-btn" data-pn="add" onClick={addBox} disabled={!dim}>+ Text box</button>
          <span className="pn-lbl">Symbol</span>
          {SYMBOLS.map(x => (
            <button key={x[0]} type="button" className="rt-btn pn-symbtn" title={`Add: ${x[2]}`} data-pn={`sym-${x[0]}`}
                    style={{ color: x[3] === "#facc15" ? "#a16207" : x[3] }} onMouseDown={noTap} onClick={() => addSym(x)} disabled={!dim}>{x[1]}</button>
          ))}
        </div>
        <div className="pn-bar">
          <span className="pn-lbl" style={{ marginLeft: 0 }}>Colour</span>
          {TEXT_COLOURS.map(([n, c]) => (
            <button key={c} type="button" className={"pn-sw" + (cur && cur.c === c ? " on" : "")} title={n} data-pn={`text-${n.toLowerCase()}`}
                    style={{ background: c }} disabled={!cur} onMouseDown={noTap} onClick={() => cur && upd(cur.id, { c })} />
          ))}
          <span className="pn-lbl">Box</span>
          {BOX_COLOURS.map(([n, c]) => (
            <button key={n} type="button" className={"pn-sw" + (cur && !sym && cur.bg === c ? " on" : "")} title={`${n} box`} data-pn={`box-${n.toLowerCase()}`}
                    style={{ background: c || "#fff" }} disabled={!cur || sym} onMouseDown={noTap} onClick={() => cur && upd(cur.id, { bg: c })}>{c ? "" : "∅"}</button>
          ))}
          <span className="pn-lbl">{sym ? "Line" : "Size"}</span>
          <button type="button" className="rt-btn" data-pn="smaller" disabled={!cur || isArrow(cur.k) || cur.s <= sMin} onMouseDown={noTap}
                  onClick={() => cur && setSize(cur.s / 1.1)}>A−</button>
          <input type="range" min={sMin * 1000} max={S_MAX * 1000} step="1" value={sz} disabled={!cur || isArrow(cur.k)} data-pn="size" aria-label="Size"
                 onChange={e => setSize(Number(e.target.value) / 1000)} style={{ width: 130 }} />
          <button type="button" className="rt-btn" data-pn="bigger" disabled={!cur || isArrow(cur.k) || cur.s >= S_MAX} onMouseDown={noTap}
                  onClick={() => cur && setSize(cur.s * 1.1)}>A+</button>
          <span className="rt-msg" data-pn="size-value" style={{ minWidth: 28 }}>{cur && !isArrow(cur.k) ? sz : ""}</span>
        </div>
        <div style={{ fontSize: 12, color: "#64748b", marginBottom: 4 }}>
          Tap a text box to write in it. Drag ✥ (or a symbol itself) to move it and ⤡ to change its size. Everything is fixed into the picture when you press Apply.</div>
        <div className="pn-stagewrap">
          <div className="pn-stage" ref={stage} onPointerDown={e => { if (e.target === img.current) setSel(null); }}>
            {base && <img ref={img} src={base} alt="" draggable={false} onLoad={measure}
                          style={dim ? { width: dim.w, height: dim.h, maxWidth: "none", maxHeight: "none", objectFit: "fill" } : undefined} />}
            {dim && bd && <div className="pn-frame" data-pn-frame style={{ border: `${Math.max(1, bd.w * dim.w)}px solid ${bd.c}` }} />}
            {dim && (boxes || []).map(b => (b.k !== "t" ? (
              <div key={b.id} className={"pn-sym" + (sel === b.id ? " on" : "")} data-pn-sym={b.k}
                   ref={el => { if (el) els.current[b.id] = el; }}
                   style={{ left: b.x * dim.w, top: b.y * dim.h, width: b.w * dim.w, height: b.h * dim.h }}
                   onPointerDown={e => startDrag(e, b, "move")} onPointerMove={doDrag} onPointerUp={endDrag} onPointerCancel={endDrag}>
                <SymView b={b} w={b.w * dim.w} h={b.h * dim.h} W={dim.w} />
                {sel === b.id && handles(b)}
              </div>
            ) : (
              <div key={b.id} className={"pn-box" + (sel === b.id ? " on" : "")} data-pn-box={b.id}
                   ref={el => { if (el) els.current[b.id] = el; }}
                   style={{ left: b.x * dim.w, top: b.y * dim.h, fontSize: b.s * dim.w, color: b.c,
                            width: b.w ? b.w * dim.w : undefined, height: b.h ? b.h * dim.h : undefined,
                            background: b.bg || "transparent", borderColor: b.bg ? b.c : "transparent",
                            borderWidth: Math.max(2 * dim.w / 1000, 0.08 * b.s * dim.w) }}
                   onPointerDown={() => setSel(b.id)}>
                <div className="pn-text" contentEditable="plaintext-only" suppressContentEditableWarning spellCheck={false}
                     ref={el => { if (el && texts.current[b.id] !== el) { texts.current[b.id] = el; el.textContent = b.t; } }}
                     onInput={e => upd(b.id, { t: e.currentTarget.innerText })} />
                {sel === b.id && handles(b)}
              </div>
            )))}
          </div>
        </div>
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
          {err && <span className="pn-err">{err}</span>}
          <button type="button" className="rt-btn" onClick={onClose} disabled={busy}>Cancel</button>
          <button type="button" className="rt-btn" data-pn="apply" onClick={apply} disabled={busy || !boxes}
                  style={{ background: "#16a34a", borderColor: "#16a34a", color: "#fff", padding: "0 18px" }}>
            {busy ? "Saving…" : "✓ Apply"}</button>
        </div>
      </div>
    </div>
  );
}

/**
 * value / onChange(html): the details ("" when empty).  onImage(dataUrl) -> Promise<url> stores a
 * picture (omit it: no Picture button).  bar "always" | "focus" (the bar shows while writing) |
 * "none" (no bar: the words can be changed, the formatting stays as it came).  lineWidth: the line of the
 * page the details are printed on (the OJT sheet), so a border's thickness is set for the picture's size there.
 */
export function RichEditor({ value, onChange, onImage, placeholder = "", className = "", style, bar = "always", lineWidth = 0 }) {
  injectCss();
  const ref = useRef(null);
  const last = useRef(null);                       // the value this box last loaded or reported
  const shown = useRef("");                        // the box's HTML at that time (no change = no report)
  const range = useRef(null);                      // the caret / selection inside the box
  const file = useRef(null);
  const [msg, setMsg] = useState({ text: "", err: false });
  const [busy, setBusy] = useState(false);
  const [pic, setPic] = useState(null);            // a picked picture (size / remove)
  const wrapRef = useRef(null);
  const [box, setBox] = useState(null);            // the picked picture's place in this box (its handles)
  const drag = useRef(null);                       // a handle being dragged
  const [noteFor, setNoteFor] = useState(null);    // the picture whose text is being written (PicNote)
  const [moving, setMoving] = useState(false);     // ✥ dragging the picked picture
  const [caret, setCaret] = useState(null);        // where it would land
  const [picBd, setPicBd] = useState(null);        // the picked picture's border {c, w}
  const [bdPx, setBdPx] = useState(4);             // the border thickness to draw (on screen)

  useEffect(() => {
    const el = ref.current;
    if (!el || value === last.current) return;
    el.innerHTML = toHtml(value); last.current = value; shown.current = isBlank(el) ? "" : el.innerHTML; setPic(null);
  }, [value]);
  // where the picked picture sits, in the box's own (layout) pixels, so a zoomed page still lines up
  const place = (img) => {
    const wrap = wrapRef.current;
    if (!img || !wrap || !ref.current || !ref.current.contains(img)) { setBox(null); return; }
    let x = 0, y = 0, n = img;
    while (n && n !== wrap) { x += n.offsetLeft; y += n.offsetTop; n = n.offsetParent; }
    if (n !== wrap) {                              // an odd layout: from the screen boxes
      const a = img.getBoundingClientRect(), b = wrap.getBoundingClientRect(), z = (wrap.offsetWidth && b.width / wrap.offsetWidth) || 1;
      x = (a.left - b.left) / z; y = (a.top - b.top) / z;
    }
    setBox({ x, y, w: img.offsetWidth, h: img.offsetHeight });
  };
  useEffect(() => {
    let alive = true;
    setPicBd(null);
    if (pic) readNote(pic.getAttribute("src")).then(n => {
      if (!alive || !n || !n.bd) return;
      setPicBd(n.bd);
      const px = n.bd.w * refW(pic);
      if (px) setBdPx(THICK.reduce((a, t) => (Math.abs(t[1] - px) < Math.abs(a - px) ? t[1] : a), 4));
    });
    return () => { alive = false; };
  }, [pic]);
  useEffect(() => {
    if (!pic) return undefined;
    const again = () => place(pic);
    const raf = requestAnimationFrame(again);
    window.addEventListener("resize", again);
    pic.addEventListener("load", again);
    return () => { cancelAnimationFrame(raf); window.removeEventListener("resize", again); pic.removeEventListener("load", again); };
  }, [pic]);
  useEffect(() => {
    const keep = () => {
      const s = window.getSelection(), el = ref.current;
      if (el && s && s.rangeCount && el.contains(s.anchorNode)) range.current = s.getRangeAt(0).cloneRange();
    };
    document.addEventListener("selectionchange", keep);
    return () => document.removeEventListener("selectionchange", keep);
  }, []);

  const unpick = (el, but = null) => el.querySelectorAll("img.rt-picked").forEach(i => {
    if (i === but) return;
    i.classList.remove("rt-picked"); if (!i.classList.length) i.removeAttribute("class");
  });
  const emit = () => {
    const el = ref.current; if (!el) return;
    unpick(el);
    const v = isBlank(el) ? "" : el.innerHTML;
    if (pic && el.contains(pic)) { pic.classList.add("rt-picked"); place(pic); }
    else if (pic) setPic(null);                    // the picked picture was deleted
    if (v === shown.current) return;               // nothing changed
    shown.current = v; last.current = v; onChange(v);
  };
  const restore = () => {
    const el = ref.current; if (!el) return;
    el.focus({ preventScroll: true });
    const s = window.getSelection();
    if (range.current && el.contains(range.current.startContainer)) { s.removeAllRanges(); s.addRange(range.current); return; }
    const r = document.createRange(); r.selectNodeContents(el); r.collapse(false); s.removeAllRanges(); s.addRange(r);
  };
  const exec = (cmd, arg = null) => {
    restore();
    try { document.execCommand("styleWithCSS", false, false); } catch { /* old browser */ }
    document.execCommand(cmd, false, arg);
    emit();
  };
  const keepFocus = (e) => e.preventDefault();     // a bar tap keeps the caret in the box

  const addPicture = async (f) => {
    if (!f || !onImage) return;
    if (!/^image\/(png|jpeg|webp|gif|bmp)$/i.test(f.type || "")) { setMsg({ text: "Pick a picture (JPG / PNG)", err: true }); return; }
    setBusy(true); setMsg({ text: "Adding picture…", err: false });
    try {
      const data = await shrink(f);
      const url = await onImage(data);
      if (!IMG_RE.test(String(url || ""))) throw new Error("Picture not saved");
      restore();
      document.execCommand("insertHTML", false, `<img src="${url}" alt=""><br>`);
      emit(); setMsg({ text: "", err: false });
    } catch (e) {
      setMsg({ text: String((e && e.message) || "Picture not saved").slice(0, 120), err: true });
    } finally { setBusy(false); }
  };
  const onPaste = (e) => {
    const cd = e.clipboardData; if (!cd) return;
    const html = cd.getData("text/html");
    const pics = Array.from(cd.files || []).filter(f => /^image\//.test(f.type));
    e.preventDefault();
    if (!html && pics.length) { if (onImage) pics.forEach(addPicture); return; }
    if (html) document.execCommand("insertHTML", false, sanitize(html));
    else document.execCommand("insertText", false, cd.getData("text/plain"));
    emit();
  };
  const onDrop = (e) => {
    const pics = Array.from((e.dataTransfer && e.dataTransfer.files) || []).filter(f => /^image\//.test(f.type));
    if (!pics.length) return;
    e.preventDefault();
    if (onImage) pics.forEach(addPicture);
  };
  // a tap on a picture picks it (pointerup: Chrome sends no click for a picture in an editable box)
  const onClick = (e) => {
    if (bar === "none") return;                    // the OJT sheet: no picture tools
    const t = e.target;
    unpick(ref.current, t);
    if (t && t.tagName === "IMG") { t.classList.add("rt-picked"); setPic(t); } else setPic(null);
  };
  const sizePic = (w) => {
    if (!pic) return;
    if (w) pic.setAttribute("width", String(w)); else pic.removeAttribute("width");
    emit();
  };
  // drag a corner / edge: free shape — e / w the width alone, n / s the height alone, corners both
  const startDrag = (e, d) => {
    if (!pic || busy) return;
    e.preventDefault(); e.stopPropagation();
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* old browser */ }
    const ed = ref.current, cs = getComputedStyle(ed);
    const room = ed.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
    const r = pic.getBoundingClientRect();
    drag.current = { id: e.pointerId, d, x: e.clientX, y: e.clientY, w: pic.offsetWidth, h: pic.offsetHeight,
                     zoom: (pic.offsetWidth && r.width / pic.offsetWidth) || 1, max: Math.max(MIN_W, Math.min(MAX_W, Math.floor(room))) };
  };
  const moveDrag = (e) => {
    const g = drag.current; if (!g || g.id !== e.pointerId || !pic) return;
    e.preventDefault();
    const dx = (e.clientX - g.x) / g.zoom, dy = (e.clientY - g.y) / g.zoom;
    let w = g.w, h = g.h;
    if (g.d.includes("e")) w = g.w + dx; else if (g.d.includes("w")) w = g.w - dx;
    if (g.d.includes("s")) h = g.h + dy; else if (g.d.includes("n")) h = g.h - dy;
    g.nw = Math.round(clamp(w, MIN_W, g.max)); g.nh = Math.round(clamp(h, MIN_W, MAX_W));
    Object.assign(pic.style, { width: g.nw + "px", height: g.nh + "px", maxWidth: "none", objectFit: "fill" });
    place(pic);
  };
  const unstyle = (im) => {
    Object.assign(im.style, { width: "", height: "", maxWidth: "", objectFit: "", opacity: "" });
    if (!im.getAttribute("style")) im.removeAttribute("style");
  };
  const endDrag = async (e) => {
    const g = drag.current; if (!g || g.id !== e.pointerId) return;
    drag.current = null;
    const im = pic; if (!im || g.nw == null) return;
    const was = g.w / g.h, now = g.nw / g.nh;
    if (!onImage || Math.abs(now / was - 1) < 0.02) {           // the same shape: only the width
      unstyle(im); im.setAttribute("width", String(g.nw)); emit(); place(im); return;
    }
    // a new shape: drawn again from the original picture (with its text) and stored
    setBusy(true); setMsg({ text: "Saving the picture's new shape…", err: false });
    try {
      const src = im.getAttribute("src"), n = await readNote(src);
      const url = await onImage(await compose(n ? n.base : src, n ? n.boxes : [], now, n ? n.bd : null));
      if (!IMG_RE.test(String(url || ""))) throw new Error("Picture not saved");
      await loadImg(url).catch(() => {});                          // no flash when it swaps
      im.setAttribute("src", url); im.setAttribute("width", String(g.nw)); unstyle(im);
      emit(); requestAnimationFrame(() => place(im)); setMsg({ text: "", err: false });
    } catch (er) {
      unstyle(im); place(im);
      setMsg({ text: String((er && er.message) || "Picture not saved").slice(0, 120), err: true });
    } finally { setBusy(false); }
  };
  // the picture's width where it is printed: its own width (or natural size) within the page's line
  const refW = (im) => {
    const a = Number(im.getAttribute("width")) || im.naturalWidth || im.offsetWidth || 400;
    return lineWidth ? Math.min(a, lineWidth) : (im.offsetWidth || a);
  };
  // the picture's gap on its left (a share of its line)
  const gapOf = (im) => { const m = IMG_GAP.exec((im.style.marginLeft || "").trim()); return m ? +m[1] : 0; };
  const setGap = (im, pct) => {
    const v = Math.round(clamp(pct, 0, 95) * 10) / 10;
    im.style.marginLeft = v >= 0.1 ? `${v}%` : "";
    if (!im.getAttribute("style")) im.removeAttribute("style");
  };
  const zoomOf = () => { const w = wrapRef.current; return (w && w.offsetWidth && w.getBoundingClientRect().width / w.offsetWidth) || 1; };
  // ready to slide sideways: k = how far the picture moves for a gap change (a centred line moves it half),
  // room = its line's width, max = the gap that puts it at the line's right end.  A picture alone on a
  // centred / right line is first put on a left line with the same place, so it follows the finger.
  const slideSetup = (im) => {
    const ed = ref.current, z = zoomOf();
    let blk = im.parentElement;
    while (blk && blk !== ed && getComputedStyle(blk).display.startsWith("inline")) blk = blk.parentElement;
    if (!blk) blk = ed;
    const cs = getComputedStyle(blk);
    const padL = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.borderLeftWidth) || 0);
    const room = Math.max(1, blk.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0));
    const rel = () => {
      const a = im.getBoundingClientRect(), b = blk.getBoundingClientRect();
      return { l: (a.left - b.left) / z - padL, r: (a.right - b.left) / z - padL };
    };
    const al = cs.textAlign, alone = blk !== ed && im.parentElement === blk
      && Array.from(blk.childNodes).every(n => n === im || n.nodeName === "BR" || (n.nodeType === 3 && !n.nodeValue.trim()));
    let k = 1;
    if (/center|right|end/.test(al)) {
      if (alone || /right|end/.test(al)) {
        const l = rel().l;
        blk.style.textAlign = ""; if (!blk.getAttribute("style")) blk.removeAttribute("style");
        if (alone) setGap(im, (l / room) * 100);
      } else k = 2;
    }
    const start = gapOf(im);
    return { k, room, start, max: Math.max(start, Math.min(95, start + Math.max(0, room - rel().r) * k / room * 100)) };
  };
  // ◀ ▶: 1 % of the line each press
  const nudge = (dir) => {
    if (!pic || busy) return;
    const g = slideSetup(pic);
    setGap(pic, clamp(g.start + dir * g.k, 0, g.max));
    emit(); requestAnimationFrame(() => place(pic));
  };
  // ✥: dragged sideways along its own line the picture slides freely; dragged up or down it goes to
  // any place in the text (a red line shows where it lands)
  const caretAt = (x, y, im) => {
    let r = null;
    if (document.caretRangeFromPoint) r = document.caretRangeFromPoint(x, y);
    else if (document.caretPositionFromPoint) {
      const p = document.caretPositionFromPoint(x, y);
      if (p) { r = document.createRange(); r.setStart(p.offsetNode, p.offset); r.collapse(true); }
    }
    if (!r || !ref.current || !ref.current.contains(r.startContainer) || r.startContainer === im) return null;
    return r;
  };
  const startMove = (e) => {
    if (!pic || busy) return;
    e.preventDefault(); e.stopPropagation();
    const im = pic, wrap = wrapRef.current, z = zoomOf();
    const r0 = im.getBoundingClientRect(), x0 = e.clientX, top = r0.top - 10, bot = r0.bottom + 10;
    let at = null, sl = null, sliding = true;
    setMoving(true);
    const mv = (ev) => {
      ev.preventDefault();
      if (ev.clientY >= top && ev.clientY <= bot) {                // along its own line: slide
        sliding = true; at = null; setCaret(null); im.style.opacity = "0.85";
        if (!sl && Math.abs(ev.clientX - x0) < 3) return;
        if (!sl) sl = slideSetup(im);
        setGap(im, clamp(sl.start + ((ev.clientX - x0) / z) * sl.k / sl.room * 100, 0, sl.max));
        return;
      }
      sliding = false; im.style.opacity = "0.4";
      if (sl) setGap(im, sl.start);
      at = caretAt(ev.clientX, ev.clientY, im);
      if (!at) { setCaret(null); return; }
      const rr = at.getClientRects()[0], wb = wrap.getBoundingClientRect();
      setCaret(rr ? { x: (rr.left - wb.left) / z, y: (rr.top - wb.top) / z, h: Math.max(16, rr.height / z) }
                  : { x: (ev.clientX - wb.left) / z, y: (ev.clientY - wb.top) / z - 10, h: 20 });
    };
    const up = () => {
      window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); window.removeEventListener("pointercancel", up);
      unstyle(im); setMoving(false); setCaret(null);
      if (sliding) { if (sl) emit(); }
      else if (at && ref.current && ref.current.contains(at.startContainer)) { im.remove(); at.insertNode(im); emit(); }
      // the release lands on the text and would un-pick the picture: it stays picked
      if (ref.current && ref.current.contains(im)) { unpick(ref.current, im); im.classList.add("rt-picked"); setPic(im); }
      requestAnimationFrame(() => place(im));
    };
    window.addEventListener("pointermove", mv, { passive: false });
    window.addEventListener("pointerup", up); window.addEventListener("pointercancel", up);
  };
  // a border drawn into the picture (colour "" = none), thickness px as it shows now
  const setBorder = async (c, px) => {
    const im = pic; if (!im || !onImage || busy) return;
    setBusy(true); setMsg({ text: "Saving the border…", err: false });
    try {
      const src = im.getAttribute("src"), n = await readNote(src);
      if (!c && !(n && n.bd)) { setMsg({ text: "", err: false }); return; }      // no border, none wanted
      const base = n ? n.base : src, boxes = n ? n.boxes : [], ar = n ? n.ar : null;
      const bd = c ? { c, w: clamp(px / Math.max(1, refW(im)), 0.0005, 0.08) } : null;
      const url = !bd && !boxes.length && !ar ? base : await onImage(await compose(base, boxes, ar, bd));
      if (!IMG_RE.test(String(url || ""))) throw new Error("Picture not saved");
      await loadImg(url).catch(() => {});
      if (ref.current && ref.current.contains(im)) { im.setAttribute("src", url); emit(); requestAnimationFrame(() => place(im)); }
      setPicBd(cleanBd(bd)); setMsg({ text: "", err: false });
    } catch (er) {
      setMsg({ text: String((er && er.message) || "Picture not saved").slice(0, 120), err: true });
    } finally { setBusy(false); }
  };
  // Left / Centre / Right: the picture on a line of its own, placed that way
  const alignPic = (a) => {
    if (!pic) return;
    let blk = pic.parentElement;
    const alone = blk && blk !== ref.current && /^(DIV|P)$/.test(blk.tagName)
      && Array.from(blk.childNodes).every(n => n === pic || n.nodeName === "BR" || (n.nodeType === 3 && !n.nodeValue.trim()));
    if (!alone) {
      const d = document.createElement("div");
      pic.parentNode.insertBefore(d, pic); d.appendChild(pic);
      if (d.nextSibling && d.nextSibling.nodeName === "BR") d.nextSibling.remove();
      blk = d;
    }
    blk.style.textAlign = a === "left" ? "" : a;
    if (!blk.getAttribute("style")) blk.removeAttribute("style");
    setGap(pic, 0);
    emit(); requestAnimationFrame(() => place(pic));
  };
  const removePic = () => {
    if (!pic) return;
    const next = pic.nextSibling;
    pic.remove();
    if (next && next.nodeName === "BR") next.remove();
    setPic(null); emit();
  };

  return (
    <div ref={wrapRef} className={"rt-wrap" + (bar === "focus" ? " rt-onfocus" : "") + (busy || pic ? " rt-busy" : "")}>
      {bar !== "none" && <div className="rt-bar" data-rt-bar onMouseDown={keepFocus}>
        <button type="button" className="rt-btn" title="Bold" data-rt="bold" onClick={() => exec("bold")}><b>B</b></button>
        <button type="button" className="rt-btn" title="Underline" data-rt="underline" onClick={() => exec("underline")}><u>U</u></button>
        <span className="rt-sep" />
        {COLOURS.map(([n, c]) => (
          <button key={c} type="button" className="rt-sw" title={`${n} text`} aria-label={`${n} text`} data-rt={`colour-${n.toLowerCase()}`}
                  style={{ background: c }} onClick={() => exec("foreColor", c)} />
        ))}
        <span className="rt-sep" />
        {onImage && <>
          <button type="button" className="rt-btn" title="Insert a picture" data-rt="picture" disabled={busy}
                  onClick={() => { restore(); if (file.current) file.current.click(); }}>🖼 Picture</button>
          <input ref={file} type="file" accept="image/*" style={{ display: "none" }}
                 onChange={e => { const f = e.target.files && e.target.files[0]; e.target.value = ""; addPicture(f); }} />
        </>}
        <button type="button" className="rt-btn" title="Clear bold / colour of the selected text" data-rt="clear"
                onClick={() => exec("removeFormat")}>Tx</button>
        {msg.text && <span className={"rt-msg" + (msg.err ? " rt-err" : "")}>{msg.text}</span>}
        {pic && <div className="rt-picrow" data-rt-picrow>
          <span className="rt-msg">Picture size</span>
          {SIZES.map(([n, w]) => <button key={n} type="button" className="rt-btn" data-rt={`size-${n}`} onClick={() => sizePic(w)}>{n}</button>)}
          <span className="rt-msg">Place</span>
          {[["left", "⇤ Left"], ["center", "↔ Centre"], ["right", "Right ⇥"]].map(([a, l]) => (
            <button key={a} type="button" className="rt-btn" data-rt={`align-${a}`} title={`Picture on its own line, ${a}`} onClick={() => alignPic(a)}>{l}</button>
          ))}
          <button type="button" className="rt-btn" data-rt="nudge-left" title="A little to the left" disabled={busy} onClick={() => nudge(-1)}>◀</button>
          <button type="button" className="rt-btn" data-rt="nudge-right" title="A little to the right" disabled={busy} onClick={() => nudge(1)}>▶</button>
          {onImage && <>
            <span className="rt-sep" />
            <span className="rt-msg">Border</span>
            {BORDERS.map(([n, c]) => (
              <button key={n} type="button" className={"rt-sw" + ((picBd ? picBd.c === c : !c) ? " on" : "")} title={`${n} border`}
                      data-rt={`border-${n.toLowerCase()}`} disabled={busy} style={{ background: c || "#fff", color: "#64748b", fontSize: 12 }}
                      onClick={() => setBorder(c, bdPx)}>{c ? "" : "∅"}</button>
            ))}
            <select className="rt-sel" data-rt="border-thick" value={bdPx} disabled={busy} aria-label="Border thickness"
                    onChange={e => { const px = Number(e.target.value); setBdPx(px); if (picBd) setBorder(picBd.c, px); }}>
              {THICK.map(([n, px]) => <option key={n} value={px}>{n}</option>)}
            </select>
            <span className="rt-sep" />
            <button type="button" className="rt-btn" data-rt="pic-text" title="Write or put symbols on this picture"
                    onClick={() => setNoteFor(pic)}>T Text &amp; symbols</button>
          </>}
          <button type="button" className="rt-btn" data-rt="remove-picture" onClick={removePic}>✕ Remove picture</button>
        </div>}
      </div>}
      <div ref={ref} className={"rt-edit rt-view " + className} style={style} contentEditable suppressContentEditableWarning
           role="textbox" aria-multiline="true" data-placeholder={placeholder}
           onInput={emit} onBlur={emit} onPaste={onPaste} onDrop={onDrop} onPointerUp={onClick}
           onDragStart={e => { if (e.target && e.target.tagName === "IMG") e.preventDefault(); }} />
      {noteFor && onImage && (
        <PicNote src={noteFor.getAttribute("src")} onImage={onImage} onClose={() => setNoteFor(null)}
                 onDone={(url) => {
                   const im = noteFor; setNoteFor(null);
                   if (url && ref.current && ref.current.contains(im)) { im.setAttribute("src", url); emit(); requestAnimationFrame(() => place(im)); }
                 }} />
      )}
      {pic && box && bar !== "none" && (
        <div className={"rt-frame" + (moving ? " rt-moving" : "")} data-rt-frame style={{ left: box.x, top: box.y, width: box.w, height: box.h }}>
          <span className="rt-mv" data-rt-move title="Drag to move the picture" onPointerDown={startMove}>✥</span>
          {HANDLES.map(d => (
            <span key={d} className={`rt-h rt-h-${d}`} data-rt-handle={d} title="Drag to resize the picture"
                  onPointerDown={e => startDrag(e, d)} onPointerMove={moveDrag} onPointerUp={endDrag} onPointerCancel={endDrag} />
          ))}
          <span className="rt-size">{Math.round(box.w)} × {Math.round(box.h)}</span>
        </div>
      )}
      {caret && <div className="rt-caret" data-rt-caret style={{ left: caret.x - 1, top: caret.y, height: caret.h }} />}
    </div>
  );
}

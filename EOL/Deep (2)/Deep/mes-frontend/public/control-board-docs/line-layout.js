/* line-layout.js — every Line Layout page (Standard Data → Line Layout), served with it by routers/line_layouts.py.
 * 26-12-2026 (operator: "company name box me only company name hi aaye and uploaded dated box me only line name jis bhi
 * line ka mai layout open karu uska name … bottom me jo legend symbol hai wo unka size chhota kar aur single line me kar
 * de" + Edit: "texts in the drawing" and "boxes move karne ka option bhi de").
 *   Header: the company box shows the company name only; the right box keeps "As on" (from the Excel file) and shows
 *           the line the page is opened for (?line=…) instead of the upload date.
 *   Legend: small symbols, one line, shrunk to the page width when needed.
 *   Edits:  window.__LL.edits = { m: { shape no: [dx, dy] }, t: { text no: [lines] } } on top of the drawing (the
 *           drawing itself never changes).  Shapes / texts are numbered in page order.
 *   Editor (#lledit=1, the Standard Data Edit window): drag a box to move it, arrow keys move the picked box,
 *           double-click a text to change it.  Every change is posted to the window around it ("ll-edits"); it
 *           answers "ll-undo" / "ll-reset".  The Edit window saves the edits.
 */
(function () {
  if (window.__llDone) return;
  window.__llDone = true;
  var NS = "http://www.w3.org/2000/svg";
  var EDIT = /[#&]lledit=1(?:&|$)/.test(location.hash || "");
  var line = "";
  try { line = (new URLSearchParams(location.search).get("line") || "").trim().slice(0, 60); } catch (e) { /* old browser */ }

  var st = document.createElement("style");
  st.textContent =
    ".head .ttl{display:flex;flex-direction:column;justify-content:center}.head .ttl .s{display:none}" +
    ".head .meta .ll-line{font-size:16px;letter-spacing:.3px}" +
    ".legend{overflow:hidden}.lg{flex-wrap:nowrap!important;gap:4px 14px!important;padding:4px 10px!important;" +
    "font-size:11px!important;white-space:nowrap}" +
    ".lg-title{padding-right:10px!important;margin-right:0!important}.lg-item{gap:5px!important}" +
    ".lg-item svg{height:13px!important;width:auto!important}.lg-item img{height:14px!important;width:auto!important}" +
    (EDIT ? ".ll-ed .frame svg{-webkit-user-select:none;user-select:none}.ll-ed .frame svg image{-webkit-user-drag:none}" +
            ".ll-ed [contenteditable]{-webkit-user-select:text;user-select:text}.ll-ed .ll-s{cursor:move}.ll-ed .ll-s:hover{filter:drop-shadow(0 0 2px #2563eb)}" +
            ".ll-ed .ll-sel{filter:drop-shadow(0 0 2px #f59e0b) drop-shadow(0 0 2px #f59e0b)}" +
            ".ll-ed [contenteditable]{outline:2px solid #2563eb;outline-offset:-2px;cursor:text;background:rgba(255,255,255,.92)}" : "");
  document.head.appendChild(st);

  // ── header ──
  var meta = document.querySelectorAll(".head .meta > div");
  if (meta.length > 1) {
    meta[1].textContent = line || " ";
    meta[1].className = "ll-line";
  }

  // ── legend on one line ──
  function fitLegend() {
    var lg = document.querySelector(".legend .lg");
    if (!lg) return;
    lg.style.zoom = "";
    var have = lg.clientWidth, need = lg.scrollWidth;
    if (have > 0 && need > have + 1) lg.style.zoom = String(Math.max(0.5, Math.floor(have / need * 1000) / 1000));
  }
  fitLegend();
  window.addEventListener("resize", fitLegend);
  window.addEventListener("load", fitLegend);

  // ── shapes and texts ──
  var svg = document.querySelector(".frame svg");
  if (!svg || svg.getAttribute("data-ll") === "1") return;   // a PDF copy of an already set page
  svg.setAttribute("data-ll", "1");
  var GEOM = { path: 1, rect: 1, ellipse: 1, circle: 1, polygon: 1, polyline: 1, line: 1, image: 1 };
  function kind(g) {
    var c = g.firstElementChild;
    if (!c) return null;
    if (c.localName === "foreignObject") return g.children.length === 1 ? "text" : null;
    for (var i = 0; i < g.children.length; i++) {
      var n = g.children[i].localName;
      if (n === "g" || n === "foreignObject") return null;
    }
    return GEOM[c.localName] ? "shape" : null;
  }
  // one box = a shape and its own text (the converter draws them as two neighbours)
  var shapes = [];
  [].slice.call(svg.querySelectorAll("g")).forEach(function (g) {
    if (g.closest("defs") || g.closest(".op-no")) return;
    var p = g.parentNode;
    if (p && p.classList && p.classList.contains("ll-s")) return;
    var k = kind(g);
    if (!k) return;
    var w = document.createElementNS(NS, "g");
    w.setAttribute("class", "ll-s");
    p.insertBefore(w, g);
    w.appendChild(g);
    if (k === "shape") {
      var nx = w.nextElementSibling;
      if (nx && nx.localName === "g" && kind(nx) === "text") w.appendChild(nx);
    }
    shapes.push(w);
  });
  shapes.forEach(function (w, i) { w.setAttribute("data-sid", String(i)); });
  var texts = [].slice.call(svg.querySelectorAll("foreignObject")).map(function (fo, i) {
    var b = fo.firstElementChild;
    if (b && b.style.display !== "flex" && b.firstElementChild && b.firstElementChild.style.display === "flex") b = b.firstElementChild;
    fo.setAttribute("data-tid", String(i));
    return { fo: fo, box: b, orig: b ? b.innerHTML : "" };
  });
  function linesOf(box) {
    var s = String(box.innerText || "").replace(/​/g, "").replace(/\r/g, "");
    var a = s.split("\n");
    if (a.length > 1 && a[a.length - 1] === "") a.pop();
    return a.slice(0, 40);
  }
  texts.forEach(function (x) { x.lines0 = x.box ? linesOf(x.box) : []; });

  function setLines(x, lines) {      // the lines, each in the style of the original line at its place
    var box = x.box;
    box.innerHTML = x.orig;
    if (!lines) return;
    var paras = [].slice.call(box.children);
    var frag = document.createDocumentFragment();
    lines.forEach(function (ln, i) {
      var p = paras.length ? paras[Math.min(i, paras.length - 1)] : null;
      var np = p ? p.cloneNode(false) : document.createElement("div");
      var s0 = p && p.querySelector("span");
      var ns = s0 ? s0.cloneNode(false) : document.createElement("span");
      ns.textContent = ln === "" ? "​" : ln;
      np.appendChild(ns);
      frag.appendChild(np);
    });
    while (box.firstChild) box.removeChild(box.firstChild);
    box.appendChild(frag);
  }

  function clean(e) {
    var out = { m: {}, t: {} };
    if (!e || typeof e !== "object") return out;
    Object.keys(e.m || {}).forEach(function (k) {
      var v = e.m[k];
      if (shapes[+k] && v && isFinite(v[0]) && isFinite(v[1])) out.m[k] = [+v[0], +v[1]];
    });
    Object.keys(e.t || {}).forEach(function (k) {
      if (texts[+k] && texts[+k].box && Array.isArray(e.t[k])) out.t[k] = e.t[k].map(String);
    });
    return out;
  }
  var edits = clean(window.__LL && window.__LL.edits);
  var vb0 = (svg.getAttribute("viewBox") || "").split(/[\s,]+/).map(Number);

  function fitView() {     // a box moved past the edge: the page grows to keep it in view
    if (vb0.length !== 4 || vb0.some(isNaN)) return;
    var x0 = vb0[0], y0 = vb0[1], x1 = vb0[0] + vb0[2], y1 = vb0[1] + vb0[3];
    try {
      var b = svg.getBBox();
      if (b.width > 0 && b.height > 0) {
        x0 = Math.min(x0, b.x - 8); y0 = Math.min(y0, b.y - 8);
        x1 = Math.max(x1, b.x + b.width + 8); y1 = Math.max(y1, b.y + b.height + 8);
      }
    } catch (e) { /* not drawn yet */ }
    var w = x1 - x0, h = y1 - y0;
    svg.setAttribute("viewBox", [x0, y0, w, h].map(function (v) { return v.toFixed(1); }).join(" "));
    svg.setAttribute("width", w.toFixed(0));
    svg.setAttribute("height", h.toFixed(0));
    var bg = svg.querySelector(":scope > rect");
    if (bg) { bg.setAttribute("x", x0); bg.setAttribute("y", y0); bg.setAttribute("width", w); bg.setAttribute("height", h); }
  }
  function place(w, d) {
    if (d && (Math.abs(d[0]) >= 0.05 || Math.abs(d[1]) >= 0.05)) w.setAttribute("transform", "translate(" + d[0] + " " + d[1] + ")");
    else w.removeAttribute("transform");
  }
  function applyAll() {
    shapes.forEach(function (w, i) { place(w, edits.m[i]); });
    texts.forEach(function (x, i) { if (x.box) setLines(x, edits.t[i] || null); });
    fitView();
  }
  if (Object.keys(edits.m).length || Object.keys(edits.t).length) applyAll();
  if (!EDIT) return;

  // ── editor ──
  document.documentElement.classList.add("ll-ed");
  var hist = [], sel = null, drag = null, editing = null;
  function count() { return Object.keys(edits.m).length + Object.keys(edits.t).length; }
  function tell() {
    try { window.parent.postMessage({ type: "ll-edits", edits: edits, n: count(), undo: hist.length }, "*"); } catch (e) { /* gone */ }
  }
  function remember() { hist.push(JSON.stringify(edits)); if (hist.length > 200) hist.shift(); }
  function pick(w) {
    if (sel) sel.classList.remove("ll-sel");
    sel = w;
    if (sel) sel.classList.add("ll-sel");
  }
  function pt(e, el) {
    var m = el.getScreenCTM();
    if (!m) return null;
    var p = svg.createSVGPoint();
    p.x = e.clientX; p.y = e.clientY;
    return p.matrixTransform(m.inverse());
  }
  svg.addEventListener("pointerdown", function (e) {
    if (e.button !== 0 || (e.target.closest && e.target.closest("[contenteditable]"))) return;
    var w = e.target.closest ? e.target.closest(".ll-s") : null;
    if (editing) endText(true);
    pick(w);
    if (!w) return;
    var p0 = pt(e, w.parentNode);
    if (!p0) return;
    var sid = w.getAttribute("data-sid"), d0 = edits.m[sid] || [0, 0];
    drag = { w: w, sid: sid, p0: p0, d0: d0, d: d0, moved: false, id: e.pointerId };
    try { window.focus(); } catch (x) { /* fine */ }     // arrow keys reach this page (no preventDefault: double-click must still come)
  });
  svg.addEventListener("dragstart", function (e) { e.preventDefault(); });
  svg.addEventListener("pointermove", function (e) {
    if (!drag || e.pointerId !== drag.id) return;
    var p = pt(e, drag.w.parentNode);
    if (!p) return;
    var dx = drag.d0[0] + (p.x - drag.p0.x), dy = drag.d0[1] + (p.y - drag.p0.y);
    if (!drag.moved && Math.abs(p.x - drag.p0.x) < 1.5 && Math.abs(p.y - drag.p0.y) < 1.5) return;
    // capture only once it really moves: a captured press sends its (double-)click to the drawing, not the box
    if (!drag.moved) { try { svg.setPointerCapture(e.pointerId); } catch (x) { /* fine */ } }
    drag.moved = true;
    drag.d = [Math.round(dx * 10) / 10, Math.round(dy * 10) / 10];
    place(drag.w, drag.d);
  });
  function dropDrag() {
    if (!drag) return;
    var g = drag;
    drag = null;
    if (!g.moved) return;
    remember();
    if (Math.abs(g.d[0]) < 0.05 && Math.abs(g.d[1]) < 0.05) delete edits.m[g.sid]; else edits.m[g.sid] = g.d;
    fitView();
    tell();
  }
  svg.addEventListener("pointerup", dropDrag);
  svg.addEventListener("pointercancel", dropDrag);

  var nudgeT = null;
  document.addEventListener("keydown", function (e) {
    if (editing) {
      if (e.key === "Escape") { e.preventDefault(); endText(false); }
      return;
    }
    if (!sel) return;
    var k = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!k) return;
    e.preventDefault();
    var sid = sel.getAttribute("data-sid"), d = edits.m[sid] || [0, 0], s = e.shiftKey ? 10 : 1;
    if (!nudgeT) remember();             // one undo step for a run of key presses
    clearTimeout(nudgeT);
    nudgeT = setTimeout(function () { nudgeT = null; }, 700);
    var nd = [Math.round((d[0] + k[0] * s) * 10) / 10, Math.round((d[1] + k[1] * s) * 10) / 10];
    if (Math.abs(nd[0]) < 0.05 && Math.abs(nd[1]) < 0.05) delete edits.m[sid]; else edits.m[sid] = nd;
    place(sel, edits.m[sid]);
    fitView();
    tell();
  });

  // texts: double-click, type, click outside (or Enter for a new line, Esc = keep the old text)
  function endText(keep) {
    var x = editing;
    if (!x) return;
    editing = null;
    var tid = x.fo.getAttribute("data-tid"), lines = linesOf(x.box);
    x.box.removeAttribute("contenteditable");
    if (!keep) { setLines(x, edits.t[tid] || null); return; }
    var was = JSON.stringify(edits.t[tid] || x.lines0), now = JSON.stringify(lines);
    if (was === now) { setLines(x, edits.t[tid] || null); return; }
    remember();
    if (now === JSON.stringify(x.lines0)) delete edits.t[tid]; else edits.t[tid] = lines;
    setLines(x, edits.t[tid] || null);
    tell();
  }
  svg.addEventListener("dblclick", function (e) {
    var fo = null;                         // anywhere on a box: its own text
    if (e.target.closest) {
      fo = e.target.closest("foreignObject");
      var bw = fo ? null : e.target.closest(".ll-s");
      if (bw) fo = bw.querySelector("foreignObject");
    }
    var x = fo ? texts[+fo.getAttribute("data-tid")] : null;
    if (!x || !x.box || editing === x) return;
    if (editing) endText(true);
    editing = x;
    try { x.box.contentEditable = "plaintext-only"; } catch (er) { x.box.contentEditable = "true"; }
    if (x.box.contentEditable !== "plaintext-only") x.box.contentEditable = "true";
    x.box.focus();
    try {
      var r = document.createRange(); r.selectNodeContents(x.box);
      var s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    } catch (er) { /* caret only */ }
    x.box.addEventListener("blur", function onBlur() { x.box.removeEventListener("blur", onBlur); if (editing === x) endText(true); });
    x.box.addEventListener("paste", function (ev) {     // plain text only
      ev.preventDefault();
      var t = (ev.clipboardData && ev.clipboardData.getData("text/plain")) || "";
      document.execCommand("insertText", false, t);
    });
  });

  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data) return;
    if (editing) endText(true);
    if (e.data.type === "ll-undo" && hist.length) {
      edits = clean(JSON.parse(hist.pop()));
      applyAll(); pick(null); tell();
    } else if (e.data.type === "ll-reset" && count()) {
      remember(); edits = { m: {}, t: {} };
      applyAll(); pick(null); tell();
    } else if (e.data.type === "ll-ask") {
      tell();
    }
  });
  tell();
})();

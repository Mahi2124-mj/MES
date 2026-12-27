/* MES Control Board: "Save PDF" — the sheet saved straight to the device.
 *
 * 2026-11-06.  Every Control Board document (operator sheets + line layouts)
 * loads this file (copied next to them by install_sheets.py /
 * xlsx_layout_to_html.py, with cb-pdf-render.js which does the drawing).
 *
 * Inside the Control Board the sheet is a sandboxed frame: it may not start a
 * download, and html2canvas cannot work there (it copies the page into its own
 * frame, which the sandbox blocks).  So the sheet sends the page a SNAPSHOT
 * ({type:"cb-pdf-snapshot", html, name, own}); the Control Board draws it in a
 * hidden script-less frame, makes the PDF and saves it.  Opened on its own,
 * the sheet does the same in its own hidden frame and saves the PDF itself.
 *
 * The snapshot is static HTML: no scripts, no fit-to-frame zoom, canvases as
 * images, and every input / dropdown / text box replaced by plain text in a box
 * of the same size and font, centred like the browser shows it.  (html2canvas
 * guesses where text inside an <input> goes, and the guess depends on the
 * screen's fonts: on one laptop all values printed low and cut off.  Plain
 * text is placed by the browser's own layout, the same on every screen.)
 *
 * The page asks for it with {type:"cb-pdf-request"} (its own Save PDF button).
 * window.cbPdfName() (optional, set by a sheet) names the file, e.g. the Track
 * Record Sheet adds its line and month.
 */

/* 2026-11-17 (operator) — TILE mode for the Control Board View document tiles
 * on the management wall (the tile opens the sheet with ?thumb=1): only the
 * sheet itself — no toolbar row (title, MES note, Save PDF, Print), no dropdown
 * arrows — and the Track Record Sheet's values a little bigger and darker so
 * they read on the wall.  Without ?thumb=1 (Control Board page, the tile's
 * full-size viewer, the sheet opened on its own) nothing here runs. */
(function () {
  if (!/[?&]thumb=1(?:&|$)/.test(location.search)) return;
  var d = document.documentElement;
  d.classList.add("cb-thumb");
  if (/track-record-sheet/i.test(location.pathname)) d.classList.add("cb-thumb-track");
  if (/defect-recording-sheet/i.test(location.pathname)) d.classList.add("cb-thumb-defect");
  var st = document.createElement("style");
  st.textContent =
    "html.cb-thumb .toolbar{display:none!important}" +
    "html.cb-thumb select{-webkit-appearance:none!important;-moz-appearance:none!important;" +
      "appearance:none!important;background-image:none!important}" +
    "html.cb-thumb select::-ms-expand{display:none}" +
    "html.cb-thumb-track .cell-input{font-size:13px!important;font-weight:700!important;color:#000!important;" +
      "-webkit-text-fill-color:#000}" +
    "html.cb-thumb-track table.excel-sheet td{color:#000}" +
    "html.cb-thumb-track .param-label{font-size:12px!important;font-weight:600!important}" +
    // Defect Recording Sheet (both variants), same idea as the Track sheet
    "html.cb-thumb-defect .cell-input{font-size:13px!important;font-weight:700!important;color:#000!important;" +
      "-webkit-text-fill-color:#000}" +
    "html.cb-thumb-defect .left-input{font-size:12px!important}" +
    "html.cb-thumb-defect table td{color:#000;font-weight:600}";
  (document.head || d).appendChild(st);
})();

/* 2026-11-22 (operator) — ONE Save PDF and ONE Print.  Inside the MES sheet
 * frame (SheetDoc puts #cbh=1 in the frame address) the MES header already has
 * Save PDF and Print, so the sheet's own two buttons are hidden; the header's
 * Print asks the sheet to print itself ({type:"cb-print-request"}, below).
 * Opened on its own (no #cbh=1), the sheet keeps its buttons as before.  Other
 * toolbar buttons (Submit to Quality, dropdowns) are not touched. */
(function () {
  if (!/[#&]cbh=1(?:&|$)/.test(location.hash || "")) return;
  var d = document.documentElement;
  d.classList.add("cb-hosted");
  var st = document.createElement("style");
  st.textContent = 'html.cb-hosted .toolbar button.cb-pdf-btn,' +
                   'html.cb-hosted .toolbar button[onclick="window.print()"]{display:none!important}' +
                   'html.cb-hosted .toolbar.cb-mirrored{display:none!important}';
  (document.head || d).appendChild(st);
})();

/* 2026-11-22 (operator: "is wale hisse ki kya zaroorat hai, jo information hai wo
 * upar bhi hai … sabhi sheets me kar dena") — inside the MES frame (#cbh=1) the
 * sheet's own top row (.toolbar) is not shown.  Its title is the MES header's
 * already; what else it holds is sent up to the header ({type:"cb-bar"}) and
 * shown there:
 *   info  — hints and MES notes ("1st Click = Green …", "48 4M change(s) pending"),
 *           with their own colour;
 *   tools — its buttons and dropdowns ("Clear filter", "Select Process"), which
 *           the header shows and hands back ({type:"cb-bar-act", id, value}).
 * It is sent again whenever the row changes (a MutationObserver), and on
 * {type:"cb-bar-get"}.  The row is left out of Save PDF and Print anyway
 * (cb-pdf-render.js skips .toolbar).  A sheet that does this itself (the Change
 * Information Note: html.cb-ownbar) is left alone. */
(function () {
  if (!/[#&]cbh=1(?:&|$)/.test(location.hash || "")) return;
  if (!(window.parent && window.parent !== window)) return;
  function start() {
    var d = document.documentElement, tb = document.querySelector(".toolbar");
    if (!tb || d.classList.contains("cb-ownbar")) return;
    tb.classList.add("cb-mirrored");
    var els = [], last = "", timer = null;
    function shown(e) {                       // its own display, not the hidden row's
      for (; e && e !== tb; e = e.parentElement) {
        if (e.hidden || getComputedStyle(e).display === "none") return false;
      }
      return true;
    }
    function txt(e) { return (e.textContent || "").replace(/\s+/g, " ").trim(); }
    function labelOf(sel) {
      var l = sel.id ? document.querySelector('label[for="' + sel.id + '"]') : null;
      var p = sel.previousElementSibling;
      if (!l && p && p.tagName === "LABEL") l = p;
      return l ? txt(l) : "";
    }
    function collect() {
      var info = [], tools = [], titled = false;
      els = [];
      (function walk(n) {
        [].slice.call(n.childNodes).forEach(function (e) {
          if (e.nodeType === 3) {               // loose text in the row
            var s = (e.textContent || "").replace(/\s+/g, " ").trim();
            if (s && s !== "|") info.push({ text: s, color: getComputedStyle(n).color });
            return;
          }
          if (e.nodeType !== 1) return;
          var tag = e.tagName;
          if (tag === "SCRIPT" || tag === "STYLE" || !shown(e)) return;
          if (!titled && (tag === "STRONG" || /^H[1-6]$/.test(tag))) { titled = true; return; }   // = the header's title
          if (tag === "BUTTON") {
            var t = txt(e);
            if (t) { els.push(e); tools.push({ id: els.length - 1, kind: "button", text: t, title: e.title || "", disabled: !!e.disabled }); }
            return;
          }
          if (tag === "SELECT") {
            els.push(e);
            tools.push({ id: els.length - 1, kind: "select", label: labelOf(e), value: e.value, disabled: !!e.disabled,
                         options: [].map.call(e.options, function (o) { return { value: o.value, text: o.text }; }) });
            return;
          }
          if (tag === "LABEL" || tag === "INPUT" || tag === "TEXTAREA") return;
          if (tag === "DIV" || e.querySelector("button, select")) { walk(e); return; }
          var s2 = txt(e);
          if (s2) info.push({ text: s2, color: getComputedStyle(e).color });
        });
      })(tb);
      return { info: info, tools: tools };
    }
    function post() {
      timer = null;
      var b = collect(), s = JSON.stringify(b);
      if (s === last) return;
      last = s;
      try { window.parent.postMessage({ type: "cb-bar", info: b.info, tools: b.tools }, "*"); } catch (x) { /* gone */ }
    }
    function soon() { if (!timer) timer = setTimeout(post, 80); }
    try {
      new MutationObserver(soon).observe(tb, { subtree: true, childList: true, characterData: true, attributes: true });
    } catch (x) { /* very old browser: sent once */ }
    window.addEventListener("message", function (e) {
      if (e.source !== window.parent || !e.data) return;
      if (e.data.type === "cb-bar-act") {
        var el = els[e.data.id];
        if (!el) return;
        if (el.tagName === "SELECT") {
          el.value = String(e.data.value);
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
        } else el.click();
        soon();
      } else if (e.data.type === "cb-bar-get") { last = ""; soon(); }
    });
    post();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

/* 2026-11-17 — fit zoom straight from the frame address (#cbz=0.45): applied
 * the moment the sheet is parsed, before its data is filled in, and reported
 * to the page at once ("cb-zoom-ok") so the page shows the frame already at
 * its fitted size.  Waiting for the frame's load event + a "cb-zoom" message
 * took 1-2.5 s on the wall panels (operator: "size bada rehta hai, 1-2 sec
 * baad fit hoti hai").  Later "cb-zoom" messages still apply as before. */
(function () {
  var m = /[#&]cbz=([0-9.]+)/.exec(location.hash || "");
  if (!m || !(window.CSS && CSS.supports && CSS.supports("zoom", "0.5"))) return;
  var z = Number(m[1]);
  if (!(z > 0 && z <= 1)) return;
  document.documentElement.style.zoom = (z === 1) ? "" : String(z);
  try { if (window.parent && window.parent !== window) window.parent.postMessage({ type: "cb-zoom-ok", zoom: z }, "*"); } catch (x) {}
})();

/* 2026-11-25 (operator: "format number … appear karwa de aur future me jo bhi number
 * add karoon wo apne aap appear hone chahiye") — the sheet's format number from
 * Admin → Standard Data → Format Number.  The MES page posts it in
 * ({type:"cb-format", text}; "" = none set) on load and whenever it changes.  It is
 * printed under the sheet, centred (as the Hourly Sheet prints its own FORMAT NO.
 * line): a bottom caption of the sheet's main table (the last table directly in the sheet box), so it moves
 * with the table and is part of the sheet in Save PDF and Print.  A sheet with no
 * such table (line layouts) gets it as the last line of the sheet box.  Kept in
 * place if the sheet rebuilds its table.
 * 2026-12-14 (operator: "Skill Matrix ke format number ko bhi sabse neeche kar jaise baki sheets me hai"): a sheet
 * whose sign rows sit UNDER its table (Skill Matrix: PREPARED / CHECKED / APPROVED BY) sets data-cb-format-last on
 * <html>; its line is then the last line of the sheet box, under those signs.  Other sheets: unchanged. */
(function () {
  if (!(window.parent && window.parent !== window)) return;
  var text = "", t = null;
  var CSS = "caption-side:bottom;text-align:center;padding:5px 2px 0;margin:0;border:0;background:transparent;" +
            "font-family:Arial,Helvetica,sans-serif;font-size:12px;font-weight:700;font-style:normal;" +
            "color:#000;letter-spacing:0;line-height:1.3;white-space:nowrap;text-transform:none";
  function host() {
    var b = document.body;
    for (var e = b && b.firstElementChild; e; e = e.nextElementSibling) {
      if (/^(SCRIPT|STYLE|LINK|TEMPLATE|NOSCRIPT)$/.test(e.tagName) || e.classList.contains("toolbar")) continue;
      return e;
    }
    return null;
  }
  function place() {
    t = null;
    var h = host(), want = null, kids, i;
    var last = document.documentElement.hasAttribute("data-cb-format-last");
    if (h && text) {
      kids = h.children;
      if (!last) for (i = kids.length - 1; i >= 0; i--) if (kids[i].tagName === "TABLE") { want = kids[i]; break; }
      if (!want) want = h;
    }
    var old = document.querySelectorAll(".cb-format-no");
    for (i = 0; i < old.length; i++) {
      var o = old[i];
      if (want && o.parentNode === want && o.textContent === text && i === old.length - 1
          && (!last || o === want.lastElementChild)) return;   // already right
      o.parentNode.removeChild(o);
    }
    if (!want) return;
    var el = document.createElement(want.tagName === "TABLE" ? "caption" : "div");
    el.className = "cb-format-no";
    el.setAttribute("style", CSS + (want.tagName === "TABLE" ? "" : ";display:block"));
    el.textContent = text;
    if (want.tagName === "TABLE") want.insertBefore(el, want.firstChild);
    else want.appendChild(el);
  }
  function soon() { if (!t) t = setTimeout(place, 50); }
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-format") return;
    text = String(e.data.text == null ? "" : e.data.text).replace(/\s+/g, " ").trim().slice(0, 200);
    soon();
  });
  // a sheet that rebuilds its table (data filled in) loses the caption: put it back
  function watch() {
    try {
      new MutationObserver(function () {
        if (text && !document.querySelector(".cb-format-no")) soon();
      }).observe(document.body, { childList: true, subtree: true });
    } catch (x) { /* very old browser */ }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watch);
  else watch();
})();

/* 2026-11-17 — the sheet's drawn height (after the fit zoom), posted to the page
 * as {type:"cb-size", h} so a viewer can make the frame exactly as tall as the
 * sheet (Control Board View: Operator Status Sheet 2 sat at the bottom, cut off,
 * under an almost empty Sheet 1 frame).  Pages that do not ask simply ignore it. */
(function () {
  if (!(window.parent && window.parent !== window)) return;
  var last = -1, t = null;
  function report() {
    t = null;
    var b = document.body;
    if (!b) return;
    var h = Math.ceil(b.getBoundingClientRect().bottom);
    if (h > 0 && Math.abs(h - last) > 1) {
      last = h;
      try { window.parent.postMessage({ type: "cb-size", h: h }, "*"); } catch (x) {}
    }
  }
  function soon(ms) { if (t) clearTimeout(t); t = setTimeout(report, ms); }
  window.addEventListener("message", function (e) {
    if (e.source === window.parent && e.data && e.data.type === "cb-zoom") soon(40);   // after the zoom is applied
  });
  window.addEventListener("load", function () { soon(0); });
  window.addEventListener("resize", function () { soon(120); });
  try { new ResizeObserver(function () { soon(80); }).observe(document.body); } catch (x) {}
  soon(0);
})();

(function () {
  var inFrame = window.parent && window.parent !== window, busy = false;

  function today() {
    var d = new Date(), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate());
  }
  function ownName() {
    try { return typeof window.cbPdfName === "function" ? (window.cbPdfName() || "") : ""; } catch (x) { return ""; }
  }
  function fileName() {
    var n = ownName() || (String(document.title || "Control Board").split(" - TOYOTA")[0] + " " + today());
    return n.replace(/[\\/:*?"<>|]+/g, "-").replace(/\s+/g, " ").trim() + ".pdf";
  }

  var JUSTIFY = { left: "flex-start", start: "flex-start", right: "flex-end", end: "flex-end", center: "center", justify: "flex-start" };
  // a plain-text box standing in for a form control: same size, font, colour, padding
  function textBox(x, text) {
    var cs = getComputedStyle(x), r = x.getBoundingClientRect(), d = document.createElement("div");
    d.className = x.className;
    var multi = x.tagName === "TEXTAREA", inl = /^inline/.test(cs.display);
    var st = [   // inline controls (Operator Status "MONTH :- [Nov 2026]") stay on the label's line
      "display:" + (cs.display === "none" ? "none" : (multi ? (inl ? "inline-block" : "block") : (inl ? "inline-flex" : "flex"))),
      "align-items:center", "justify-content:" + (JUSTIFY[cs.textAlign] || "center"),
      "box-sizing:border-box", "width:" + r.width + "px", "height:" + r.height + "px",
      "min-height:0", "margin:" + cs.margin, "padding:" + cs.padding,
      "border-style:" + cs.borderStyle, "border-width:" + cs.borderWidth, "border-color:" + cs.borderColor,
      "background:" + cs.backgroundColor, "color:" + cs.color,
      "font-family:" + cs.fontFamily, "font-size:" + cs.fontSize, "font-weight:" + cs.fontWeight,
      "font-style:" + cs.fontStyle, "letter-spacing:" + cs.letterSpacing,
      "line-height:1.15", "text-align:" + cs.textAlign, "overflow:hidden",
      "white-space:" + (multi ? "pre-wrap" : "nowrap"), "vertical-align:" + cs.verticalAlign
    ];
    if (cs.position !== "static") st.push("position:" + cs.position, "top:" + cs.top, "left:" + cs.left, "right:" + cs.right, "bottom:" + cs.bottom);
    d.setAttribute("style", st.join(";"));
    d.textContent = text;
    return d;
  }

  function snapshot() {
    var root = document.documentElement, zoom = root.style.zoom;
    root.style.zoom = "";                                 // measure at the sheet's own size (no repaint in between)
    // 2026-11-10 — screen-only states (today's column, a date filter that hides
    // rows) are dropped for the PDF: off while measuring + cloning, back after
    var scr = [].slice.call(document.querySelectorAll(".cb-screen"));
    scr.forEach(function (e) { e.classList.remove("cb-screen"); });
    try {
      var cl = root.cloneNode(true);
      var a = root.querySelectorAll("input, textarea, select, canvas");
      var b = cl.querySelectorAll("input, textarea, select, canvas");
      for (var i = 0; i < a.length && i < b.length; i++) {
        var x = a[i], y = b[i], tag = x.tagName, rep = null;
        if (tag === "CANVAS") {
          rep = document.createElement("img");
          try { rep.src = x.toDataURL("image/png"); } catch (e) { /* tainted: leave blank */ }
          rep.className = x.className;
          rep.setAttribute("style", (x.getAttribute("style") || "") + ";width:" + x.width + "px;height:" + x.height + "px");
          rep.setAttribute("width", x.width); rep.setAttribute("height", x.height);
        } else if (tag === "SELECT") {
          var o = x.options[x.selectedIndex];
          rep = textBox(x, o && o.value !== "" ? o.text : "");
        } else if (tag === "TEXTAREA") {
          rep = textBox(x, x.value);
        } else if (x.type === "checkbox" || x.type === "radio") {
          if (x.checked) y.setAttribute("checked", ""); else y.removeAttribute("checked");
        } else if (x.type !== "hidden" && x.type !== "button" && x.type !== "submit" && x.type !== "file") {
          rep = textBox(x, x.value);
        }
        if (rep) y.parentNode.replaceChild(rep, y);
      }
      [].slice.call(cl.querySelectorAll("script")).forEach(function (s) { s.parentNode.removeChild(s); });
      cl.style.zoom = "";
      var head = cl.querySelector("head");
      if (head) { var base = document.createElement("base"); base.href = location.href; head.insertBefore(base, head.firstChild); }
      return "<!DOCTYPE html>\n" + cl.outerHTML;
    } finally {
      scr.forEach(function (e) { e.classList.add("cb-screen"); });
      root.style.zoom = zoom;
    }
  }

  function btns(on) {
    [].slice.call(document.querySelectorAll("button.cb-pdf-btn")).forEach(function (b) {
      if (on) { b.disabled = true; b.dataset.t = b.textContent; b.textContent = "Saving PDF…"; }
      else { b.disabled = false; b.textContent = b.dataset.t || "Save PDF"; }
    });
  }
  function loadRender() {
    if (window.cbPdf) return Promise.resolve();
    return new Promise(function (res, rej) {
      var s = document.createElement("script");
      s.src = "cb-pdf-render.js?v=__RENDER_V__"; s.onload = res;   // version filled in when installed
      s.onerror = function () { rej(new Error("Could not load cb-pdf-render.js")); };
      document.head.appendChild(s);
    });
  }
  // opened on its own: draw the snapshot in a hidden script-less frame, save
  function saveHere() {
    busy = true; btns(true);
    var html = snapshot(), fr = null;
    loadRender().then(function () {
      fr = document.createElement("iframe");
      fr.setAttribute("sandbox", "allow-same-origin");
      fr.style.cssText = "position:fixed;left:-30000px;top:0;width:2000px;height:3000px;border:0;";
      var loaded = new Promise(function (res) { fr.onload = res; });
      fr.srcdoc = html; document.body.appendChild(fr);
      return loaded;
    }).then(function () { return window.cbPdf.render(fr.contentDocument, fileName().replace(/\.pdf$/, "")); })
      .then(function (buf) {
        var url = URL.createObjectURL(new Blob([buf], { type: "application/pdf" }));
        var a = document.createElement("a");
        a.href = url; a.download = fileName(); a.style.display = "none";
        document.body.appendChild(a); a.click();
        setTimeout(function () { URL.revokeObjectURL(url); a.parentNode && a.parentNode.removeChild(a); }, 4000);
      })
      .catch(function (e) { alert("PDF not saved: " + (e.message || e)); })
      .then(function () { if (fr && fr.parentNode) fr.parentNode.removeChild(fr); busy = false; btns(false); });
  }

  window.cbSavePdf = function () {
    if (busy) return;
    if (!inFrame) { saveHere(); return; }
    try { window.parent.postMessage({ type: "cb-pdf-snapshot", html: snapshot(), name: fileName(), own: !!ownName() }, "*"); }
    catch (e) { try { window.parent.postMessage({ type: "cb-pdf-status", state: "error", error: String(e.message || e) }, "*"); } catch (x) { /* gone */ } }
  };

  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data) return;
    if (e.data.type === "cb-pdf-request") window.cbSavePdf();
    // 2026-11-22 — the MES header's Print (the sheet's own Print is hidden there)
    else if (e.data.type === "cb-print-request") { try { window.print(); } catch (x) { /* no print here */ } }
  });
})();
